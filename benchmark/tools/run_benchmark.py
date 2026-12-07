#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["nibabel>=5.2", "numpy", "pillow", "scipy"]
# ///
"""Run antsRegistration_affine_SyN.sh over cohort pairs and score every registration.

Usage:
  benchmark/tools/run_benchmark.py --label NAME [--tier smoke|core|full] [--split tune|test|all]
      [--direction both|fwd|rev] [--species S ...] [--dataset D ...] [--type T ...] [--pairs P00001 ...]
      [--jobs N] [--threads T] [--extra-args "..."] [--no-suggested-args] [--use-masks]
      [--method wrapper|syn-script] [--ants-bin DIR] [--wrapper PATH]
      [--compare BASELINE_LABEL] [--compare-only]
      [--score-only] [--montage-only] [--no-montage] [--rerun] [--keep]
      [--allow-mixed-provenance] [-d DATA_DIR]

Methods:
  wrapper     antsRegistration_affine_SyN.sh (this repository) with each pair's
              suggested_args, plus --extra-args.
  syn-script  ANTs' antsRegistrationSyN.sh as a reference baseline: -t r for pairs whose
              suggested args are rigid + --skip-nonlinear, otherwise its default -t s;
              --use-masks -> -x fixed,moving; multispectral partners -> extra -f/-m;
              --extra-args are passed to the script.
Pin the ANTs build with --ants-bin (e.g. /opt/ANTs-2.6.5.post276-g8fccbd2/bin): it is put
first on PATH for the registration and all scoring tools, and recorded in run.json.

Tiers are nested: smoke < core (= smoke + core rows) < full. --split defaults to
`tune`: look at `test` only to confirm a change, not to choose it.

Results go to DATA_DIR/results/<label>/:
  <pair_id>/            wrapper log, transforms, qc_slices.png (warp fields deleted unless --keep)
  results.tsv           one row per pair: status, runtime, metric, value, identity
                        baseline, delta (signed so that positive = better), Jacobian
                        folding, NMI vs identity NMI
  summary.tsv           medians per species x pair type x metric
  tmpl_groups.tsv       template-mediated agreement per (template, truth set, split)
  montage.png           visual QC contact sheet (warped moving + red fixed mask/foreground
                        contour + cyan fixed internal edges; plus montage_<species>.png)
  metrics_summary.png   aggregate multi-metric + runtime + Jacobian dashboard for this run
  comparison.png        head-to-head comparison dashboard vs --compare baseline run
  run.json              arguments, repo commit, wrapper sha256, ANTs version

Scoring (eval column of pairs.tsv):
  dice / sparse_dice    warp moving labels to fixed (GenericLabel); mean Dice over labels
                        present in the fixed labels (sparse: inside the evaluated-sections
                        mask only). Several label sets: mean over sets.
  mask_dice             Dice of warped moving brain mask vs fixed brain mask.
  tre                   fixed landmarks mapped into moving space; mean error (mm) against
                        the moving landmarks (labels matched by name).
  tmpl_dice / tmpl_tre  subject truth warped into template space; agreement with the
                        other same-split subjects on that template (pairwise Dice, or
                        distance to the leave-one-out landmark centroid).
  scanner_space         mean |displacement| (mm) of the composite transform inside the
                        fixed foreground; the identity is the reference (0).
  every pair            runtime, failure, fraction of foreground voxels with Jacobian
                        determinant <= 0 (SyN warp), and four complementary foreground
                        image similarity metrics (after vs identity before registration):
                          - nmi:     Normalized Mutual Information (global multi-modal PDF)
                          - ncc:     Local 5x5x5 Neighborhood Cross-Correlation |r|
                          - ngf:     Normalized Gradient Field (3D boundary normal alignment)
                          - grad_cc: 3D Gradient-Magnitude Pearson Correlation (edge overlap)
Landmark files (.fcsv) are RAS; ANTs points are LPS. Conversions happen here.
"""
import argparse
import concurrent.futures as cf
import contextlib
import csv
import datetime
import hashlib
import itertools
import json
import os
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import threading
import time
import uuid
from collections import defaultdict
from pathlib import Path

import nibabel as nib
import numpy as np
from PIL import Image, ImageDraw
from scipy.ndimage import (
    binary_closing,
    binary_erosion,
    binary_fill_holes,
    gaussian_filter,
    gaussian_gradient_magnitude,
    uniform_filter,
)
from scipy.ndimage import label as cc_label

REPO = Path(__file__).resolve().parents[2]
TIERS = {"smoke": {"smoke"}, "core": {"smoke", "core"}, "full": {"smoke", "core", "full"}}
HIGHER_BETTER = {"dice": True, "sparse_dice": True, "mask_dice": True, "tmpl_dice": True,
                 "tre": False, "tmpl_tre": False, "scanner_space": False}
SIM_METRICS = ("nmi", "ncc", "ngf", "grad_cc")
RESULT_COLUMNS = [
    "pair_id", "direction", "tier", "split", "species", "dataset_id", "pair_type", "eval",
    "status", "runtime_s", "metric", "value", "baseline", "delta",
    "inv_cons_mm", "jac_neg_frac", "jac_min",
    "nmi", "nmi_identity",
    "ncc", "ncc_identity",
    "ngf", "ngf_identity",
    "grad_cc", "grad_cc_identity",
    "moving", "fixed", "notes",
]


# ------------------------------------------------------------------ helpers --

_ACTIVE_PROCS_LOCK = threading.Lock()
_ACTIVE_PROCS = set()
_ABORT_EVENT = threading.Event()


def _filter_log_text(text):
    return "".join(
        line for line in text.splitlines(True)
        if "HDF5-DIAG" not in line and not line.startswith("  #0")
        and "major:" not in line and "minor:" not in line
    )


def _kill_process_group(proc, sig):
    """Send ``sig`` to ``proc`` and every descendant in its session/process group."""
    if os.name == "posix":
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, sig)
    else:
        with contextlib.suppress(OSError):
            proc.kill() if sig == signal.SIGKILL else proc.terminate()


def _terminate_process_group(proc, grace_s=5.0):
    """Terminate the subprocess and every descendant in its session/process group."""
    _kill_process_group(proc, signal.SIGTERM)
    try:
        return proc.communicate(timeout=grace_s)
    except subprocess.TimeoutExpired:
        _kill_process_group(proc, signal.SIGKILL)
        return proc.communicate()


def _terminate_all_active_procs(grace_s=2.0):
    """Signal all live session-isolated child process groups (e.g. on Ctrl-C/SIGTERM/SIGHUP)."""
    _ABORT_EVENT.set()
    with _ACTIVE_PROCS_LOCK:
        procs = list(_ACTIVE_PROCS)
    for proc in procs:
        if proc.poll() is None:
            _kill_process_group(proc, signal.SIGTERM)
    deadline = time.monotonic() + grace_s
    while time.monotonic() < deadline:
        if all(proc.poll() is not None for proc in procs):
            break
        time.sleep(0.05)
    for proc in procs:
        if proc.poll() is None:
            _kill_process_group(proc, signal.SIGKILL)


def sh(cmd, log=None, env=None, timeout=None):
    if _ABORT_EVENT.is_set():
        raise KeyboardInterrupt("benchmark aborted")
    cmd_s = [str(c) for c in cmd]
    proc = subprocess.Popen(
        cmd_s,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        start_new_session=(os.name == "posix"),
    )
    with _ACTIVE_PROCS_LOCK:
        if _ABORT_EVENT.is_set():
            _terminate_process_group(proc, grace_s=1.0)
            raise KeyboardInterrupt("benchmark aborted")
        _ACTIVE_PROCS.add(proc)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        out_part, err_part = _terminate_process_group(proc)
        if log is not None:
            with open(log, "a") as f:
                f.write("$ " + shlex.join(cmd_s) + "\n")
                f.write(_filter_log_text((out_part or "") + (err_part or "")))
                f.write(f"[timeout after {timeout}s; terminated process group {proc.pid}]\n")
        raise
    except BaseException:
        _terminate_process_group(proc)
        raise
    finally:
        with _ACTIVE_PROCS_LOCK:
            _ACTIVE_PROCS.discard(proc)
    if _ABORT_EVENT.is_set():
        raise KeyboardInterrupt("benchmark aborted")
    if log is not None:
        with open(log, "a") as f:
            f.write("$ " + shlex.join(cmd_s) + "\n")
            f.write(_filter_log_text((stdout or "") + (stderr or "")))
    if proc.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed ({proc.returncode}); see {log}")
    return stdout or ""


def nifti_path(path):
    """Return a 3D NIfTI path for nibabel and ANTs 3D scoring tools; non-NIfTI formats and 4D (nt>1)
    volumes (e.g. r_multirat sub-0104708 2-echo T2w, where antsRegistration -d 3 reads volume 0
    but antsApplyTransforms -d 3 exits 1) are cached as 3D volume-0 NIfTIs in CACHE_DIR."""
    path = Path(path)
    if not path.name.endswith((".nii", ".nii.gz")):
        CACHE_DIR.mkdir(parents=True, exist_ok=True)  # never write into raw/
        cache = CACHE_DIR / (hashlib.sha1(str(path).encode()).hexdigest()[:12] + f"-{path.name}.nii.gz")
        if not cache.exists():
            tmp = cache.with_name(f".{cache.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp.nii.gz")
            try:
                subprocess.run(["ConvertImage", "3", str(path), str(tmp)], check=True,
                               capture_output=True)
                os.replace(tmp, cache)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
        path = cache
    img = nib.load(str(path))
    if len(img.shape) > 3 and any(s > 1 for s in img.shape[3:]):
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache3d = CACHE_DIR / (hashlib.sha1(str(path).encode()).hexdigest()[:12] + f"-3d-{path.name}")
        if not cache3d.name.endswith((".nii", ".nii.gz")):
            cache3d = cache3d.with_name(cache3d.name + ".nii.gz")
        if not cache3d.exists():
            tmp = cache3d.with_name(f".{cache3d.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp.nii.gz")
            try:
                arr = np.asanyarray(img.dataobj)
                while arr.ndim > 3:
                    arr = arr[..., 0]
                hdr = img.header.copy()
                hdr.set_data_shape(arr.shape[:3])
                nib.Nifti1Image(arr, img.affine, hdr).to_filename(str(tmp))
                os.replace(tmp, cache3d)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
        path = cache3d
    return path


def load(path):
    """Array of an image; formats nibabel cannot read (NRRD, ...) go through ITK."""
    return np.asanyarray(nib.load(str(nifti_path(path))).dataobj)


def load_canonical_3d(path):
    """Load 3D array and voxel spacings (mm/header units) in closest canonical RAS orientation."""
    img = nib.funcs.squeeze_image(nib.load(str(nifti_path(path))))
    with contextlib.suppress(Exception):  # non-orthonormal sform fallback
        img = nib.as_closest_canonical(img)
    arr = np.asanyarray(img.dataobj).squeeze()
    if arr.ndim > 3:
        arr = arr[..., 0]
    zooms = tuple(float(abs(z)) if z else 1.0 for z in img.header.get_zooms()[:3])
    return arr.astype(np.float32), zooms


def _auto_foreground_threshold(f_arr, pos_pct=10.0):
    """Foreground threshold handling both standard [0, max] scans and negative-shifted / Z-scored /
    CT scans (e.g. r_multirat stored in [-0.5, +0.44] where 99% of voxels including brain are < 0)."""
    fin = f_arr[np.isfinite(f_arr)]
    if fin.size == 0 or float(np.ptp(fin)) == 0.0:
        return 0.0
    p1, p995 = np.percentile(fin, [1.0, 99.5])
    nz_pos = fin[fin > 0]
    if p1 < -1e-5 or nz_pos.size < 0.05 * fin.size:
        if p995 <= p1:
            return float(p1)
        clipped = np.clip(fin, p1, p995)
        hist, edges = np.histogram(clipped, bins=128)
        centers = 0.5 * (edges[:-1] + edges[1:])
        w1 = np.cumsum(hist).astype(np.float64)
        w2 = w1[-1] - w1
        s_all = float(np.sum(hist * centers))
        c_sum = np.cumsum(hist * centers).astype(np.float64)
        valid = (w1[:-1] > 0) & (w2[:-1] > 0)
        if not np.any(valid):
            return float(p1)
        m1 = c_sum[:-1][valid] / w1[:-1][valid]
        m2 = (s_all - c_sum[:-1][valid]) / w2[:-1][valid]
        var_between = w1[:-1][valid] * w2[:-1][valid] * (m1 - m2) ** 2
        return float(centers[:-1][valid][int(np.argmax(var_between))])
    return float(np.percentile(nz_pos, pos_pct)) if nz_pos.size else 0.0


def _moving_bg_fill(moving_path):
    """Background fill value for Linear antsApplyTransforms: 0.0 for non-negative scans, or P_1
    when intensities are shifted negative (preventing bright 0.0 out-of-FOV wedges on [-0.5, 0.5] scans)."""
    arr = load(moving_path).squeeze()
    fin = arr[np.isfinite(arr)]
    if fin.size == 0:
        return 0.0
    p1 = float(np.percentile(fin, 1.0))
    return p1 if p1 < -1e-5 else 0.0


def render_pair_strip(fixed_path, warped_path, mask_path, out_png, panel_px=192):
    """Render 3 orthogonal (sagittal, coronal, axial) slices of warped moving image with
    physical aspect ratio preserved, overlaid with red fixed outer boundary and cyan fixed
    internal anatomical edges."""
    f_arr, zooms = load_canonical_3d(fixed_path)
    w_arr, _ = load_canonical_3d(warped_path)
    if f_arr.shape != w_arr.shape or f_arr.ndim != 3:
        return

    if mask_path and Path(mask_path).exists():
        m_arr, _ = load_canonical_3d(mask_path)
        fg = _threshold_mask_array(m_arr)
    else:
        thr = _auto_foreground_threshold(f_arr, pos_pct=15.0)
        fg = np.isfinite(f_arr) & (f_arr > thr)
        if np.any(fg):
            labs, nlab = cc_label(fg)
            if nlab > 1:
                counts = np.bincount(labs.ravel())
                counts[0] = 0
                fg = labs == int(np.argmax(counts))
            fg = binary_fill_holes(binary_closing(fg, iterations=2))

    sx, sy, sz = f_arr.shape
    if np.any(fg):
        coords = np.argwhere(fg)
        lo_i, hi_i = coords.min(axis=0), coords.max(axis=0)
        cx, cy, cz = ((lo_i + hi_i) // 2).tolist()
    else:
        cx, cy, cz = sx // 2, sy // 2, sz // 2
    cx = int(np.clip(cx, max(0, int(0.15 * sx)), max(0, sx - 1 - int(0.15 * sx))))
    cy = int(np.clip(cy, max(0, int(0.15 * sy)), max(0, sy - 1 - int(0.15 * sy))))
    cz = int(np.clip(cz, max(0, int(0.15 * sz)), max(0, sz - 1 - int(0.15 * sz))))

    w_fin = w_arr[np.isfinite(w_arr)]
    w_bg = float(np.percentile(w_fin, 1.0)) if w_fin.size else 0.0
    w_valid = w_arr[fg] if np.any(fg) else w_fin
    if w_bg < -1e-5:
        w_nz = w_valid[w_valid > w_bg + 1e-6] if w_valid.size else w_valid
        if w_nz.size < 20:
            w_nz = w_fin[w_fin > w_bg + 1e-6]
    else:
        w_nz = w_valid[w_valid != 0] if w_valid.size else w_valid
        if w_nz.size < 20:
            w_nz = w_fin[w_fin != 0]
    if w_nz.size >= 20 and np.ptp(w_nz) > 0:
        vmin, vmax = np.percentile(w_nz, [1.0, 99.5])
    else:
        vmin, vmax = 0.0, 1.0
    vmax = max(float(vmax), float(vmin) + 1e-6)

    f_valid = f_arr[fg] if np.any(fg) else f_arr[np.isfinite(f_arr)]
    if f_valid.size >= 20 and np.ptp(f_valid) > 0:
        fmin, fmax = np.percentile(f_valid, [1.0, 99.5])
    else:
        fmin, fmax = 0.0, 1.0
    fmax = max(float(fmax), float(fmin) + 1e-6)

    zx, zy, zz = zooms
    # Each tuple: (warped_2d, fixed_2d, fg_2d, row_sp, col_sp) after rot90 (rows=vertical, cols=horizontal)
    planes = [
        (np.rot90(w_arr[cx, :, :]), np.rot90(f_arr[cx, :, :]), np.rot90(fg[cx, :, :]), zz, zy),
        (np.rot90(w_arr[:, cy, :]), np.rot90(f_arr[:, cy, :]), np.rot90(fg[:, cy, :]), zz, zx),
        (np.rot90(w_arr[:, :, cz]), np.rot90(f_arr[:, :, cz]), np.rot90(fg[:, :, cz]), zy, zx),
    ]

    strip = Image.new("RGB", (panel_px * 3, panel_px), (14, 14, 14))
    pad = 4
    box = panel_px - 2 * pad
    for pidx, (wsl, fsl, msl, rsp, csp) in enumerate(planes):
        phys_h = max(wsl.shape[0] * rsp, 1e-6)
        phys_w = max(wsl.shape[1] * csp, 1e-6)
        scale = min(box / phys_w, box / phys_h)
        tw = max(8, min(box, round(phys_w * scale)))
        th = max(8, min(box, round(phys_h * scale)))

        wg = np.clip((np.nan_to_num(wsl, nan=vmin) - vmin) / (vmax - vmin) * 255.0, 0, 255).astype(np.uint8)
        fg_norm = np.clip((np.nan_to_num(fsl, nan=fmin) - fmin) / (fmax - fmin) * 255.0, 0, 255).astype(np.uint8)
        mg_u8 = (msl.astype(np.uint8) * 255)

        w_res = np.asarray(Image.fromarray(wg).resize((tw, th), Image.Resampling.BILINEAR))
        f_res = np.asarray(Image.fromarray(fg_norm).resize((tw, th), Image.Resampling.BILINEAR)).astype(np.float32)
        m_res = np.asarray(Image.fromarray(mg_u8).resize((tw, th), Image.Resampling.NEAREST)) > 127

        rgb = np.stack([w_res, w_res, w_res], axis=-1)
        if np.any(m_res):
            outer_edge = m_res ^ binary_erosion(m_res, iterations=1)
            inner_reg = binary_erosion(m_res, iterations=2)
            if np.any(inner_reg):
                gmag = gaussian_gradient_magnitude(f_res, sigma=1.0)
                gthr = float(np.percentile(gmag[inner_reg], 88))
                if gthr > 0:
                    inner_edge = inner_reg & (gmag >= gthr)
                    rgb[inner_edge] = [45, 225, 255]  # cyan: fixed internal edges
            rgb[outer_edge] = [255, 65, 65]            # red: fixed foreground/mask contour

        ox = pidx * panel_px + (panel_px - tw) // 2
        oy = (panel_px - th) // 2
        strip.paste(Image.fromarray(rgb), (ox, oy))

    strip.save(out_png)


def produced_transforms(base):
    """Return transform filenames currently present on disk for a registration prefix."""
    names = []
    for suffix in ("0GenericAffine.mat", "1Warp.nii.gz", "1InverseWarp.nii.gz"):
        p = Path(f"{base}{suffix}")
        if p.exists():
            names.append(p.name)
    return names


def expected_transforms_for_pair(d, done_info=None, row_info=None):
    """Return the transform filenames required to score or preview a pair.
    Uses explicit 'transforms' recorded in DONE when available; for legacy runs whose
    DONE predates transform tracking, infers nonlinear warps from jac_min/jac_neg_frac."""
    if done_info and isinstance(done_info.get("transforms"), list):
        return list(done_info["transforms"])
    if row_info is None:
        rc = d / "row.json"
        if rc.exists():
            with contextlib.suppress(Exception):
                row_info = json.loads(rc.read_text())
    if row_info and (row_info.get("jac_min") not in ("", None)
                     or row_info.get("jac_neg_frac") not in ("", None)):
        return ["reg_0GenericAffine.mat", "reg_1Warp.nii.gz", "reg_1InverseWarp.nii.gz"]
    return None


def transforms(base, expected=None):
    """Forward list maps fixed-space points into moving space, i.e. it is the list for
    warping the moving image into fixed space. Inverse list maps moving -> fixed points.
    When ``expected`` is provided, raises RuntimeError if any required transform is missing."""
    base = Path(base)
    if expected is not None:
        missing = [name for name in expected if not (base.parent / name).exists()]
        if missing:
            raise RuntimeError(
                f"required transform(s) missing ({', '.join(missing)}); "
                "re-run with --keep to retain warp fields"
            )
    aff, warp, inv = (Path(f"{base}0GenericAffine.mat"), Path(f"{base}1Warp.nii.gz"),
                      Path(f"{base}1InverseWarp.nii.gz"))
    if not aff.exists():
        return None, None, None
    if warp.exists() != inv.exists():
        raise RuntimeError("incomplete nonlinear transform pair on disk (1Warp/1InverseWarp mismatch)")
    fwd = ([str(warp)] if warp.exists() else []) + [str(aff)]
    invl = [f"[{aff},1]"] + ([str(inv)] if inv.exists() else [])
    return fwd, invl, (warp if warp.exists() else None)


def resample(src, ref, tlist, interp, out, log, default_val=None):
    cmd = ["antsApplyTransforms", "-d", "3", "-i", src, "-r", ref, "-n", interp]
    # Place -f <val> before -o <out>: in antsCommandLineParser.cxx (L170-187), a trailing negative
    # value in (-1, 0) at the end of argv is re-visited by the outer loop where substr(1,2) == "0.".
    if default_val is not None and default_val != 0.0:
        cmd += ["-f", str(default_val)]
    cmd += ["-o", out]
    for t in tlist or []:
        cmd += ["-t", t]
    sh(cmd, log)
    return out


def dice_labels(a, b, region=None, symmetric=False):
    """Mean Dice over non-zero labels.
    When symmetric=False (direct scoring), averages over labels present in b (fixed truth);
    when symmetric=True (peer comparison), averages over the union of labels in a and b."""
    if region is not None:
        a, b = a[region], b[region]
    if symmetric:
        labs = [l for l in np.union1d(np.unique(a), np.unique(b)) if l != 0]
    else:
        labs = [l for l in np.unique(b) if l != 0]
    if not labs:
        return float("nan")
    ds = []
    for l in labs:
        x, y = a == l, b == l
        s = x.sum() + y.sum()
        ds.append(2.0 * np.logical_and(x, y).sum() / s if s else float("nan"))
    return float(np.nanmean(ds))


def similarity_metrics(moving_arr, fixed_arr, region, zooms=(1.0, 1.0, 1.0), bins=64):
    """Compute four complementary foreground similarity metrics (all higher = better):
      - nmi:     Winsorized 64-bin Normalized Mutual Information in [1, 2]
      - ncc:     Variance-regularized 5x5x5 Local Neighborhood Cross-Correlation |r| in [0, 1]
      - ngf:     Normalized Gradient Field 3D boundary normal alignment in [0, 1]
      - grad_cc: 3D physical-space Gaussian gradient-magnitude correlation in [-1, 1]
    Crops to the foreground bounding box (+3 vox margin) and integer-strides ultra-large grids
    (>16M bbox voxels, e.g. 77M-268M rodent atlases) so peak RAM stays <350 MB per worker.
    """
    nan4 = (float("nan"), float("nan"), float("nan"), float("nan"))
    if moving_arr.shape != fixed_arr.shape or moving_arr.ndim != 3 or not np.any(region):
        return nan4

    coords = np.argwhere(region)
    lo = np.maximum(coords.min(axis=0) - 3, 0)
    hi = np.minimum(coords.max(axis=0) + 4, moving_arr.shape)
    sl = tuple(slice(int(lo[d]), int(hi[d])) for d in range(3))

    a_raw = moving_arr[sl]
    b_raw = fixed_arr[sl]
    reg = region[sl]

    bbox_vox = int(a_raw.size)
    if bbox_vox > 16_000_000:
        st = int(np.ceil((bbox_vox / 16_000_000.0) ** (1.0 / 3.0)))
        a_raw = a_raw[::st, ::st, ::st]
        b_raw = b_raw[::st, ::st, ::st]
        reg = reg[::st, ::st, ::st]
        zooms = tuple(float(z) * st for z in zooms[:3])
    else:
        zooms = tuple(float(z) if z else 1.0 for z in zooms[:3])

    valid = reg & np.isfinite(a_raw) & np.isfinite(b_raw)
    if int(valid.sum()) < 20:
        return nan4

    av = a_raw[valid].astype(np.float32, copy=False)
    bv = b_raw[valid].astype(np.float32, copy=False)
    if float(np.ptp(av)) == 0.0 or float(np.ptp(bv)) == 0.0:
        return nan4

    alo, ahi = np.percentile(av, [0.5, 99.5])
    blo, bhi = np.percentile(bv, [0.5, 99.5])
    if ahi <= alo:
        alo, ahi = float(av.min()), float(av.max())
    if bhi <= blo:
        blo, bhi = float(bv.min()), float(bv.max())

    a = np.clip((np.nan_to_num(a_raw, nan=alo).astype(np.float32) - alo) / (ahi - alo), 0.0, 1.0)
    b = np.clip((np.nan_to_num(b_raw, nan=blo).astype(np.float32) - blo) / (bhi - blo), 0.0, 1.0)

    # 1. Normalized Mutual Information (NMI)
    h, _, _ = np.histogram2d(a[valid], b[valid], bins=bins, range=[[0.0, 1.0], [0.0, 1.0]])
    h_sum = h.sum()
    if h_sum > 0:
        p = h / h_sum
        px, py = p.sum(1), p.sum(0)
        ent = lambda q: -float(np.sum(q[q > 0] * np.log(q[q > 0])))
        ep = ent(p)
        nmi_val = (ent(px) + ent(py)) / ep if ep > 0 else float("nan")
    else:
        nmi_val = float("nan")

    # 2. Local 5x5x5 Neighborhood Cross-Correlation magnitude |r| (variance-regularized)
    ma = uniform_filter(a, size=5)
    mb = uniform_filter(b, size=5)
    va = np.maximum(uniform_filter(a * a, size=5) - ma * ma, 0.0)
    vb = np.maximum(uniform_filter(b * b, size=5) - mb * mb, 0.0)
    cab = uniform_filter(a * b, size=5) - ma * mb
    eps_v = 4e-4  # (0.02)^2 in [0, 1]-normalized intensity units
    ncc_val = float(np.mean(
        np.abs(cab[valid]) / np.sqrt((va[valid] + eps_v) * (vb[valid] + eps_v)),
        dtype=np.float64,
    ))
    del ma, mb, va, vb, cab

    # 3 & 4. Physical-space 3D Gaussian gradients -> NGF and Gradient-Magnitude Correlation
    d_min = min(zooms)
    sigmas = tuple(float(np.clip(1.5 * d_min / max(z, 1e-6), 0.5, 4.0)) for z in zooms)
    as_ = gaussian_filter(a, sigma=sigmas)
    bs_ = gaussian_filter(b, sigma=sigmas)
    ga0, ga1, ga2 = np.gradient(as_, *zooms)
    gb0, gb1, gb2 = np.gradient(bs_, *zooms)
    del as_, bs_

    ga0v, ga1v, ga2v = ga0[valid], ga1[valid], ga2[valid]
    gb0v, gb1v, gb2v = gb0[valid], gb1[valid], gb2[valid]
    del ga0, ga1, ga2, gb0, gb1, gb2

    ga2_m = ga0v * ga0v + ga1v * ga1v + ga2v * ga2v
    gb2_m = gb0v * gb0v + gb1v * gb1v + gb2v * gb2v
    dot = ga0v * gb0v + ga1v * gb1v + ga2v * gb2v

    eta_a2 = float(np.median(ga2_m)) + 1e-12
    eta_b2 = float(np.median(gb2_m)) + 1e-12
    ngf_val = float(np.mean(
        (dot.astype(np.float64) ** 2) / ((ga2_m.astype(np.float64) + eta_a2) * (gb2_m.astype(np.float64) + eta_b2))
    ))

    ga_mag = np.sqrt(ga2_m, dtype=np.float32)
    gb_mag = np.sqrt(gb2_m, dtype=np.float32)
    if float(np.std(ga_mag)) > 1e-8 and float(np.std(gb_mag)) > 1e-8:
        grad_cc_val = float(np.corrcoef(ga_mag, gb_mag)[0, 1])
    else:
        grad_cc_val = float("nan")

    return nmi_val, ncc_val, ngf_val, grad_cc_val


def _threshold_mask_array(arr):
    """Convert a mask array to boolean, thresholding soft [0, 1] probability masks (e.g. madi@700) at 0.5."""
    if np.issubdtype(arr.dtype, np.floating):
        mn, mx = float(np.nanmin(arr)), float(np.nanmax(arr))
        if mn >= -1e-6 and mx <= 1.0 + 1e-6:
            return arr >= 0.5
    return arr > 0


def binary_mask(mask_path):
    return _threshold_mask_array(load(mask_path).squeeze())


def write_binary_mask(mask_path, out_path):
    """Write a discrete uint8 {0, 1} NIfTI mask so GenericLabel never runs 1M+ distance transforms
    when a dataset's 'brain_mask' is actually a continuous [0, 1] probability map."""
    img = nib.funcs.squeeze_image(nib.load(str(nifti_path(mask_path))))
    arr = _threshold_mask_array(np.asanyarray(img.dataobj)).astype(np.uint8)
    hdr = img.header.copy()
    hdr.set_data_dtype(np.uint8)
    hdr["scl_slope"] = 1.0
    hdr["scl_inter"] = 0.0
    nib.Nifti1Image(arr, img.affine, hdr).to_filename(str(out_path))
    return out_path


def foreground(fixed_path, mask_path):
    if mask_path and Path(mask_path).exists():
        return binary_mask(mask_path)
    f = load(fixed_path).squeeze().astype(float)
    thr = _auto_foreground_threshold(f, pos_pct=10.0)
    fg = np.isfinite(f) & (f > thr)
    if np.any(fg):
        labs, nlab = cc_label(fg)
        if nlab > 1:
            counts = np.bincount(labs.ravel())
            counts[0] = 0
            fg = labs == int(np.argmax(counts))
        fg = binary_fill_holes(binary_closing(fg, iterations=1))
    return fg


def read_fcsv(path):
    pts = {}
    with open(path) as f:
        for line in f:
            if line.startswith("#") or not line.strip():
                continue
            c = line.rstrip("\n").split(",")
            pts[c[11] or c[0]] = (float(c[1]), float(c[2]), float(c[3]))
    return pts  # RAS


def map_points(pts, tlist, work, tag, log):
    """pts: {label: RAS xyz}. Returns {label: RAS xyz} after antsApplyTransformsToPoints."""
    labels = list(pts)
    src, dst = work / f"pts_{tag}_in.csv", work / f"pts_{tag}_out.csv"
    with open(src, "w") as f:
        f.write("x,y,z,t\n")
        for l in labels:
            x, y, z = pts[l]
            f.write(f"{-x},{-y},{z},0\n")  # RAS -> LPS
    cmd = ["antsApplyTransformsToPoints", "-d", "3", "-i", src, "-o", dst]
    for t in tlist:
        cmd += ["-t", t]
    sh(cmd, log)
    with open(dst) as f:
        rows = list(csv.DictReader(f))
    return {l: (-float(r["x"]), -float(r["y"]), float(r["z"])) for l, r in zip(labels, rows)}


def tre(a, b):
    common = sorted(a.keys() & b.keys())
    if not common:
        return float("nan")
    return float(np.mean([np.linalg.norm(np.subtract(a[k], b[k])) for k in common]))


def _unit_scale_mm(img_path):
    """Header coordinate units per physical mm (1000.0 for um-header NRRDs like Allen CCF, else 1.0)."""
    img = nib.funcs.squeeze_image(nib.load(str(nifti_path(img_path))))
    sz = np.array(img.shape[:3], dtype=float)
    zm = np.array([abs(float(z)) if z else 1.0 for z in img.header.get_zooms()[:3]])
    gm_fov = float(np.prod(sz * zm) ** (1.0 / 3.0))
    return 1000.0 if gm_fov > 1000.0 else 1.0


def sample_fg_ras(img_path, mask_path=None, region=None, n_pts=250):
    """Deterministically sample up to n_pts foreground voxels in RAS coordinates for inverse consistency."""
    img = nib.funcs.squeeze_image(nib.load(str(nifti_path(img_path))))
    fg = region if region is not None else foreground(img_path, mask_path)
    coords = np.argwhere(fg)
    if coords.size == 0:
        coords = np.argwhere(np.ones(img.shape[:3], dtype=bool))
    seed = int(hashlib.sha1(str(Path(img_path).resolve()).encode()).hexdigest()[:12], 16)
    rng = np.random.default_rng(seed)
    if len(coords) > n_pts:
        idx = np.sort(rng.choice(len(coords), size=n_pts, replace=False))
        coords = coords[idx]
    hom = np.column_stack([coords.astype(np.float64), np.ones(len(coords), dtype=np.float64)])
    ras = (img.affine @ hom.T).T[:, :3]
    return {f"p{i}": (float(x), float(y), float(z)) for i, (x, y, z) in enumerate(ras)}


def reverse_pair(p):
    """Swap moving <-> fixed (images, multispectral partners, masks, and ground truth) to test
    both directions of registration under asymmetric virtual fixed grids and linear stages."""
    r = dict(p)
    r["pair_id"] = f"{p['pair_id']}_rev"
    r["direction"] = "rev"
    r["moving"], r["fixed"] = p["fixed"], p["moving"]
    r["moving_path"], r["fixed_path"] = p["fixed_path"], p["moving_path"]
    r["moving_extra"], r["fixed_extra"] = p["fixed_extra"], p["moving_extra"]
    r["moving_mask"], r["fixed_mask"] = p["fixed_mask"], p["moving_mask"]
    r["moving_gt"], r["fixed_gt"] = p["fixed_gt"], p["moving_gt"]
    return r


# --------------------------------------------------------------- per pair ---

def build_command(p, data, base, a):
    if a.method == "syn-script":
        sugg = p["suggested_args"] if not a.no_suggested_args else ""
        ttype = "r" if ("--skip-nonlinear" in sugg and "rigid" in sugg) else "s"
        cmd = [Path(a.ants_bin) / "antsRegistrationSyN.sh", "-d", "3",
               "-f", data / p["fixed_path"], "-m", data / p["moving_path"],
               "-o", base, "-t", ttype, "-n", str(a.threads)]
        if p["moving_extra"]:
            for m, f in zip(p["moving_extra"].split(","), p["fixed_extra"].split(",")):
                cmd += ["-f", data / IMAGE_PATH[f], "-m", data / IMAGE_PATH[m]]
        if a.use_masks and p["moving_mask"] and p["fixed_mask"]:
            cmd += ["-x", f"{data / p['fixed_mask']},{data / p['moving_mask']}"]
        return cmd + shlex.split(a.extra_args or "")
    cmd = [a.wrapper]
    if not a.no_suggested_args and p["suggested_args"]:
        cmd += shlex.split(p["suggested_args"])
    cmd += shlex.split(a.extra_args or "")
    if a.use_masks and p["moving_mask"] and p["fixed_mask"]:
        cmd += ["--moving-mask", data / p["moving_mask"], "--fixed-mask", data / p["fixed_mask"]]
    if p["moving_extra"]:
        for m, f in zip(p["moving_extra"].split(","), p["fixed_extra"].split(",")):
            cmd += ["--moving", data / IMAGE_PATH[m], "--fixed", data / IMAGE_PATH[f]]
    cmd += ["-c", data / p["moving_path"], data / p["fixed_path"], base]
    return cmd


def run_pair(p, data, out, a, exec_meta=None):
    d = out / p["pair_id"]
    d.mkdir(parents=True, exist_ok=True)
    base = d / "reg_"
    log = d / "wrapper.log"
    row = {k: p.get(k, "") for k in RESULT_COLUMNS}
    row.update(direction=p.get("direction", "fwd"), status="", runtime_s="",
               metric=p["eval"].split(":")[0], notes=p["notes"])
    done = d / "DONE"
    row_cache = d / "row.json"
    ic_cache = d / "ic_pts.json"
    if not a.score_only and not a.rerun and done.exists() and row_cache.exists():
        with contextlib.suppress(Exception):
            cached = json.loads(row_cache.read_text())
            if cached.get("status") == "ok" and all(k in cached for k in ("nmi", "ncc", "ngf", "grad_cc")):
                for k, v in row.items():
                    cached.setdefault(k, v)
                # Backfill ic_pts.json only when all produced transforms are still present on disk
                if not ic_cache.exists():
                    done_info = json.loads(done.read_text())
                    expected = expected_transforms_for_pair(d, done_info, row_info=cached)
                    with contextlib.suppress(Exception):
                        fwd_c, invl_c, _ = transforms(base, expected=expected)
                        if fwd_c is not None:
                            _write_ic_points(p, data, d, fwd_c, invl_c, None)
                return cached, False

    need_run = (not a.score_only) and (a.rerun or not done.exists() or not row_cache.exists())
    if need_run:
        for f in (list(d.glob("reg_*")) + list(d.glob("warpedgt_*.nii.gz"))
                  + list(d.glob("identgt_*.nii.gz"))
                  + [done, row_cache, ic_cache, d / "qc_slices.png", d / "tpl_points.json"]):
            f.unlink(missing_ok=True)
        for td_old in list(d.glob(".antsRegistration_affine_SyN*")) + [d / "_tmp"]:
            if td_old.is_dir():
                shutil.rmtree(td_old, ignore_errors=True)
        pair_tmp = d / "_tmp"
        pair_tmp.mkdir(parents=True, exist_ok=True)
        log.write_text("")
        env = dict(os.environ, ITK_GLOBAL_DEFAULT_NUMBER_OF_THREADS=str(a.threads), TMPDIR=str(pair_tmp))
        cmd = build_command(p, data, base, a)
        t0 = time.time()
        try:
            sh(cmd, log, env=env, timeout=a.timeout)
            done_payload = {
                "runtime_s": round(time.time() - t0, 1),
                "transforms": produced_transforms(base),
            }
            if exec_meta is not None:
                done_payload["provenance"] = {
                    "started": exec_meta["started"],
                    "repo_commit": exec_meta["repo_commit"],
                    "repo_dirty": exec_meta["repo_dirty"],
                    "method": exec_meta["method"],
                    "wrapper_sha256": exec_meta["wrapper_sha256"],
                    "ants_bin": exec_meta["ants_bin"],
                    "ants_version": exec_meta["ants_version"],
                    "cmd": [str(c) for c in cmd],
                }
            done.write_text(json.dumps(done_payload, indent=2))
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            row.update(status="fail", runtime_s=round(time.time() - t0, 1), notes=str(e))
            return row, True
        finally:
            shutil.rmtree(pair_tmp, ignore_errors=True)
    if not done.exists():
        row["status"] = "not_run"
        return row, need_run
    done_info = json.loads(done.read_text())
    row["runtime_s"] = done_info["runtime_s"]
    expected_xfms = expected_transforms_for_pair(d, done_info)
    # In --score-only mode, if required transforms were pruned (default without --keep) and a valid
    # cached 'ok' row.json already exists, preserve that cached row instead of replacing good rows
    # in results.tsv with score_error (while still refusing to silently fall back to affine-only).
    if a.score_only and expected_xfms is not None:
        missing_xfms = [name for name in expected_xfms if not (d / name).exists()]
        if missing_xfms and row_cache.exists():
            with contextlib.suppress(Exception):
                cached = json.loads(row_cache.read_text())
                if cached.get("status") == "ok" and all(k in cached for k in ("nmi", "ncc", "ngf", "grad_cc")):
                    for k, v in row.items():
                        cached.setdefault(k, v)
                    print(
                        f"[score-only] {p['pair_id']}: required transform(s) missing ({', '.join(missing_xfms)}); "
                        "preserving cached ok row from row.json",
                        file=sys.stderr, flush=True,
                    )
                    return cached, False
    try:
        score(p, data, d, base, row, render_qc=not a.no_montage, expected_xfms=expected_xfms)
        row["status"] = "ok"
        row_cache.write_text(json.dumps(row))
    except Exception as e:  # noqa: BLE001 - scoring failure is a result, not a crash
        row.update(status="score_error", notes=f"{type(e).__name__}: {e}")
    if not a.keep:
        cleanup = list(d.glob("tmp_*"))
        if not a.score_only:
            cleanup += list(d.glob("reg_1*Warp.nii.gz")) + list(d.glob("reg_*Warped.nii.gz"))
        for f in cleanup:
            f.unlink(missing_ok=True)
    return row, need_run


def _write_ic_points(p, data, d, fwd, invl, log):
    """Map deterministic foreground points in both spaces so aggregate() can compute exact
    bidirectional inverse consistency error (mm) without retaining multi-GB 1Warp files."""
    fixed = data / p["fixed_path"]
    fmask = data / p["fixed_mask"] if p["fixed_mask"] else None
    moving = data / p["moving_path"]
    mmask = data / p["moving_mask"] if p["moving_mask"] else None
    pts_fix = sample_fg_ras(fixed, fmask)
    pts_mov = sample_fg_ras(moving, mmask)
    fix_to_mov = map_points(pts_fix, fwd, d, "ic_f2m", log)
    mov_to_fix = map_points(pts_mov, invl, d, "ic_m2f", log)
    for f_csv in d.glob("pts_ic_*.csv"):
        f_csv.unlink(missing_ok=True)
    if p.get("direction", "fwd") == "rev":
        payload = {"F0_to_M0": mov_to_fix, "M0_to_F0": fix_to_mov}
    else:
        payload = {"F0_to_M0": fix_to_mov, "M0_to_F0": mov_to_fix}
    (d / "ic_pts.json").write_text(json.dumps(payload))


def score(p, data, d, base, row, render_qc=True, expected_xfms=None):
    log = d / "score.log"
    log.write_text("")
    fwd, invl, warp = transforms(base, expected=expected_xfms)
    if fwd is None:
        raise RuntimeError("no transform written")
    fixed = data / p["fixed_path"]
    fix_3d = nifti_path(fixed)
    mov_3d = nifti_path(data / p["moving_path"])
    fmask = data / p["fixed_mask"] if p["fixed_mask"] else None
    region = foreground(fix_3d, fmask)

    ic_file = d / "ic_pts.json"
    try:
        _write_ic_points(p, data, d, fwd, invl, log)
    except Exception as e:  # noqa: BLE001
        ic_file.unlink(missing_ok=True)
        with open(log, "a") as lf:
            lf.write(f"[ic_pts warning] {type(e).__name__}: {e}\n")

    # Foreground image similarity metrics before (identity) vs after registration on the fixed grid.
    bg_fill = _moving_bg_fill(mov_3d)
    resample(mov_3d, fix_3d, fwd, "Linear", d / "tmp_warped.nii.gz", log, default_val=bg_fill)
    resample(mov_3d, fix_3d, [], "Linear", d / "tmp_ident.nii.gz", log, default_val=bg_fill)
    fx_img = nib.funcs.squeeze_image(nib.load(str(fix_3d)))
    fx = np.asanyarray(fx_img.dataobj).squeeze()
    fx_zooms = tuple(float(abs(z)) if z else 1.0 for z in fx_img.header.get_zooms()[:3])

    w_sim = similarity_metrics(load(d / "tmp_warped.nii.gz").squeeze(), fx, region, fx_zooms)
    i_sim = similarity_metrics(load(d / "tmp_ident.nii.gz").squeeze(), fx, region, fx_zooms)
    for k_sim, w_v, i_v in zip(SIM_METRICS, w_sim, i_sim):
        row[k_sim] = round(w_v, 4)
        row[f"{k_sim}_identity"] = round(i_v, 4)
    if render_qc:
        qc_png = d / "qc_slices.png"
        try:
            render_pair_strip(fix_3d, d / "tmp_warped.nii.gz", fmask, qc_png)
        except Exception as e:  # noqa: BLE001 - visual QC should never abort metric scoring
            qc_png.unlink(missing_ok=True)
            with open(log, "a") as lf:
                lf.write(f"[qc_slices warning] {type(e).__name__}: {e}\n")

    if warp is not None:
        sh(["CreateJacobianDeterminantImage", "3", warp, d / "tmp_jac.nii.gz", "0", "0"], log)
        jac = load(d / "tmp_jac.nii.gz").squeeze()
        r = region if region.shape == jac.shape else np.ones(jac.shape, bool)
        row["jac_neg_frac"] = round(float((jac[r] <= 0).mean()), 6)
        row["jac_min"] = round(float(jac[r].min()), 4)

    kind = row["metric"]
    if kind in ("dice", "sparse_dice", "tmpl_dice"):
        if kind == "tmpl_dice" and not p["moving_gt"] and p["fixed_gt"]:
            # Reversed template pair (template -> subject): warp subject labels (fixed_gt)
            # into template (moving) space via the registration's inverse transform chain.
            tpl_ref = mov_3d
            for i, fg_rel in enumerate(p["fixed_gt"].split(",")):
                resample(data / fg_rel, tpl_ref, invl, "GenericLabel", d / f"warpedgt_{i}.nii.gz", log)
                resample(data / fg_rel, tpl_ref, [], "GenericLabel", d / f"identgt_{i}.nii.gz", log)
        else:
            movs, fixs = p["moving_gt"].split(","), p["fixed_gt"].split(",") if p["fixed_gt"] else []
            vals, base_vals = [], []
            for i, mg in enumerate(movs):
                w = resample(data / mg, fix_3d, fwd, "GenericLabel", d / f"warpedgt_{i}.nii.gz", log)
                b = resample(data / mg, fix_3d, [], "GenericLabel", d / f"identgt_{i}.nii.gz", log)
                if kind == "tmpl_dice":
                    continue  # scored across subjects in aggregate()
                fg = load(data / fixs[i]).squeeze()
                reg = None
                if kind == "sparse_dice":
                    reg = load(data / fixs[i].replace("_merged_imghdr", "_merged_mask_imghdr")).squeeze() > 0
                vals.append(dice_labels(load(w).squeeze(), fg, reg))
                base_vals.append(dice_labels(load(b).squeeze(), fg, reg))
            if kind != "tmpl_dice":
                row["value"], row["baseline"] = round(float(np.mean(vals)), 4), round(float(np.mean(base_vals)), 4)
    elif kind == "mask_dice":
        src_bmask = write_binary_mask(data / p["moving_gt"], d / "tmp_src_bmask.nii.gz")
        w = resample(src_bmask, fix_3d, fwd, "GenericLabel", d / "tmp_wmask.nii.gz", log)
        b = resample(src_bmask, fix_3d, [], "GenericLabel", d / "tmp_imask.nii.gz", log)
        fm = binary_mask(data / p["fixed_gt"])
        row["value"] = round(dice_labels((load(w).squeeze() > 0).astype(int), fm.astype(int)), 4)
        row["baseline"] = round(dice_labels((load(b).squeeze() > 0).astype(int), fm.astype(int)), 4)
    elif kind == "tre":
        mp, fp = read_fcsv(data / p["moving_gt"]), read_fcsv(data / p["fixed_gt"])
        mapped = map_points(fp, fwd, d, "fixed2moving", log)
        row["value"], row["baseline"] = round(tre(mapped, mp), 3), round(tre(fp, mp), 3)
    elif kind == "tmpl_tre":
        if not p["moving_gt"] and p["fixed_gt"]:
            fp = read_fcsv(data / p["fixed_gt"])
            mapped = map_points(fp, fwd, d, "fixed2tpl", log)
            (d / "tpl_points.json").write_text(json.dumps({"reg": mapped, "identity": fp}))
        else:
            mp = read_fcsv(data / p["moving_gt"])
            mapped = map_points(mp, invl, d, "moving2tpl", log)
            (d / "tpl_points.json").write_text(json.dumps({"reg": mapped, "identity": mp}))
    elif kind == "scanner_space":
        disp_path = d / "tmp_disp.nii.gz"
        sh(["antsApplyTransforms", "-d", "3", "-r", fix_3d, "-o", f"[{disp_path},1]"]
           + [x for t in fwd for x in ("-t", t)], log)
        # Load the NIfTI displacement field directly so all 3 vector components survive
        # (load()/nifti_path() collapses dimensions > 3 to [..., 0]).
        disp = np.asanyarray(nib.load(str(disp_path)).dataobj)
        if disp.ndim == 5 and disp.shape[3] == 1:
            disp = disp[:, :, :, 0, :]
        if disp.ndim != 4 or disp.shape[-1] != 3:
            raise RuntimeError(f"unexpected displacement field shape: {disp.shape}")
        mag = np.linalg.norm(disp, axis=-1)
        r = region if region.shape == mag.shape else np.ones(mag.shape, bool)
        row["value"], row["baseline"] = round(float(mag[r].mean()), 3), 0.0
    if row.get("value") not in ("", None) and row.get("baseline") not in ("", None):
        sign = 1 if HIGHER_BETTER[kind] else -1
        row["delta"] = round(sign * (float(row["value"]) - float(row["baseline"])), 4)


# -------------------------------------------------------------- aggregate ---

def aggregate(rows, pairs, out, data):
    """Template-mediated scores (per direction) and bidirectional inverse consistency error (mm)."""
    by_id = {p["pair_id"]: p for p in pairs}
    for r in rows:
        r.setdefault("direction", "rev" if str(r.get("pair_id", "")).endswith("_rev") else "fwd")
        r.setdefault("inv_cons_mm", "")

    rows_by_id = {r["pair_id"]: r for r in rows}
    for pid, r in rows_by_id.items():
        if pid.endswith("_rev") or r["status"] != "ok":
            continue
        r_rev = rows_by_id.get(f"{pid}_rev")
        if not r_rev or r_rev["status"] != "ok" or pid not in by_id:
            continue
        ic_f = out / pid / "ic_pts.json"
        ic_r = out / f"{pid}_rev" / "ic_pts.json"
        if ic_f.exists() and ic_r.exists():
            with contextlib.suppress(Exception):
                pf = by_id[pid]
                df = json.loads(ic_f.read_text())
                dr = json.loads(ic_r.read_text())
                d_m0 = tre(df["F0_to_M0"], dr["F0_to_M0"]) / _unit_scale_mm(data / pf["moving_path"])
                d_f0 = tre(df["M0_to_F0"], dr["M0_to_F0"]) / _unit_scale_mm(data / pf["fixed_path"])
                if not (np.isnan(d_m0) or np.isnan(d_f0)):
                    ic_mm = round(0.5 * (d_m0 + d_f0), 3)
                    r["inv_cons_mm"] = ic_mm
                    r_rev["inv_cons_mm"] = ic_mm

    groups = defaultdict(list)
    for r in rows:
        if r["status"] == "ok" and r["metric"] in ("tmpl_dice", "tmpl_tre") and r["pair_id"] in by_id:
            p = by_id[r["pair_id"]]
            dir_k = p.get("direction", "fwd")
            tpl = p["moving"] if (dir_k == "rev" and not p["moving_gt"]) else p["fixed"]
            groups[(r["metric"], dir_k, tpl, p["eval"], p["split"])].append(r)
    lines = []
    for (kind, dir_k, tpl, ev, split), rs in sorted(groups.items()):
        if len(rs) < 2:
            continue
        if kind == "tmpl_dice":
            p0 = by_id[rs[0]["pair_id"]]
            gt_rel = p0["moving_gt"] or p0["fixed_gt"]
            nsets = len(gt_rel.split(","))
            rs_sorted = sorted(rs, key=lambda r: r["pair_id"])
            for which, prefix in (("value", "warpedgt"), ("baseline", "identgt")):
                imgs = {r["pair_id"]: [load(out / r["pair_id"] / f"{prefix}_{i}.nii.gz").squeeze()
                                       for i in range(nsets)] for r in rs_sorted}
                per = defaultdict(list)
                for x, y in itertools.combinations(imgs, 2):
                    v = float(np.nanmean([dice_labels(a, b, symmetric=True)
                                          for a, b in zip(imgs[x], imgs[y])]))
                    per[x].append(v)
                    per[y].append(v)
                for r in rs_sorted:
                    r[which] = round(float(np.mean(per[r["pair_id"]])), 4)
        else:
            pts = {r["pair_id"]: json.loads((out / r["pair_id"] / "tpl_points.json").read_text())
                   for r in rs}
            for which, key in (("value", "reg"), ("baseline", "identity")):
                for r in rs:
                    mine = pts[r["pair_id"]][key]
                    others = [pts[o][key] for o in pts if o != r["pair_id"]]
                    dists = []
                    for lab, xyz in mine.items():
                        oth = [o[lab] for o in others if lab in o]
                        if oth:
                            dists.append(np.linalg.norm(np.subtract(xyz, np.mean(oth, axis=0))))
                    r[which] = round(float(np.mean(dists)), 3) if dists else ""
        for r in rs:
            if r["value"] != "" and r["baseline"] != "":
                sign = 1 if HIGHER_BETTER[kind] else -1
                r["delta"] = round(sign * (float(r["value"]) - float(r["baseline"])), 4)
        vals = [float(r["value"]) for r in rs if r["value"] != ""]
        bas = [float(r["baseline"]) for r in rs if r["baseline"] != ""]
        lines.append([kind, dir_k, tpl, ev, split, len(rs), round(statistics.mean(vals), 4) if vals else "",
                      round(statistics.mean(bas), 4) if bas else ""])
    with open(out / "tmpl_groups.tsv", "w") as f:
        f.write("metric\tdirection\ttemplate\teval\tsplit\tn_subjects\tmean_value\tmean_identity\n")
        f.writelines("\t".join(map(str, line)) + "\n" for line in lines)


def summarize(rows, out):
    g = defaultdict(list)
    for r in rows:
        g[(r["species"], r["pair_type"], r["metric"])].append(r)
    med = lambda xs: round(statistics.median(xs), 4) if xs else ""
    num = lambda rs, k: [float(r[k]) for r in rs if r["status"] == "ok" and r.get(k) not in ("", None, "nan", "NaN")
                         and not np.isnan(float(r[k]))]
    with open(out / "summary.tsv", "w") as f:
        f.write("species\tpair_type\tmetric\tn\tn_fail\tmedian_value\tmedian_identity\t"
                "median_delta\tn_worse_than_identity\t"
                "median_nmi\tmedian_nmi_identity\t"
                "median_ncc\tmedian_ncc_identity\t"
                "median_ngf\tmedian_ngf_identity\t"
                "median_grad_cc\tmedian_grad_cc_identity\t"
                "median_runtime_s\tmedian_jac_neg_frac\n")
        for (sp, pt, m), rs in sorted(g.items()):
            deltas = num(rs, "delta")
            f.write("\t".join(map(str, [
                sp, pt, m, len(rs), sum(r["status"] in ("fail", "score_error") for r in rs),
                med(num(rs, "value")), med(num(rs, "baseline")), med(deltas),
                sum(x < 0 for x in deltas),
                med(num(rs, "nmi")), med(num(rs, "nmi_identity")),
                med(num(rs, "ncc")), med(num(rs, "ncc_identity")),
                med(num(rs, "ngf")), med(num(rs, "ngf_identity")),
                med(num(rs, "grad_cc")), med(num(rs, "grad_cc_identity")),
                med(num(rs, "runtime_s")),
                med(num(rs, "jac_neg_frac"))])) + "\n")


def _tile_color(r):
    if r["status"] != "ok":
        return (255, 90, 90)
    nmi_s = str(r.get("nmi", ""))
    if nmi_s in ("", "nan", "NaN"):
        return (255, 90, 90)
    jac_neg = float(r["jac_neg_frac"]) if r.get("jac_neg_frac") not in ("", None) else 0.0
    if jac_neg > 0.001:
        return (255, 90, 90)
    metric = r.get("metric", "")
    if metric == "scanner_space" and r.get("value") not in ("", None):
        v = float(r["value"])
        return (255, 90, 90) if v > 10.0 else ((255, 210, 90) if v > 5.0 else (140, 255, 145))
    if r.get("delta") not in ("", None):
        d = float(r["delta"])
        if (metric in ("tre", "tmpl_tre") and d < -1.0) or (metric not in ("tre", "tmpl_tre") and d < -0.05):
            return (255, 90, 90)
        if d < -0.002:
            return (255, 210, 90)
    elif metric == "none":
        # Flag unlabeled pairs if structural similarity (NGF / NCC) degraded vs identity
        try:
            if (r.get("ngf") not in ("", None, "nan")
                    and r.get("ngf_identity") not in ("", None, "nan")
                    and float(r["ngf"]) < float(r["ngf_identity"]) - 0.03):
                return (255, 210, 90)
        except ValueError:
            pass
    if jac_neg > 0:
        return (255, 210, 90)
    return (140, 255, 145)


def _fmt_sim(r, k, nd=3):
    v = r.get(k, "")
    iv = r.get(f"{k}_identity", "")
    if v in ("", None):
        return ""
    try:
        vs = f"{float(v):.{nd}f}" if str(v) not in ("nan", "NaN") else "nan"
    except ValueError:
        vs = str(v)
    if iv in ("", None):
        return vs
    try:
        ivs = f"{float(iv):.{nd}f}" if str(iv) not in ("nan", "NaN") else "nan"
    except ValueError:
        ivs = str(iv)
    return f"{vs}({ivs})"


def _landscape_cols(n_items, cell_w, cell_h, target_ar=16.0 / 9.0):
    """Choose grid column count so (cols * cell_w) / (rows * cell_h) is landscape (~16:9)
    and never tall/portrait, minimizing display scaling on widescreen monitors."""
    if n_items <= 1:
        return 1
    best_c, best_err = n_items, float("inf")
    for c in range(1, n_items + 1):
        r = (n_items + c - 1) // c
        ar = (c * cell_w) / max(r * cell_h, 1)
        # Penalize portrait layouts (ar < 1.15) heavily so sheets stay landscape
        err = abs(np.log(ar / target_ar)) + (2.0 if ar < 1.15 else 0.0)
        if err < best_err:
            best_err, best_c = err, c
    return best_c


def _save_montage_sheet(rows_subset, out_dir, out_png, cols=None, panel_px=192):
    if not rows_subset:
        return
    strip_w, strip_h = panel_px * 3, panel_px
    hdr_h = 46
    cell_w, cell_h = strip_w + 8, strip_h + hdr_h + 6
    if cols is None:
        cols = _landscape_cols(len(rows_subset), cell_w, cell_h)
    else:
        cols = min(cols, max(1, len(rows_subset)))
    nrows = (len(rows_subset) + cols - 1) // cols
    canvas = Image.new("RGB", (cols * cell_w, nrows * cell_h), (10, 10, 10))
    draw = ImageDraw.Draw(canvas)

    for idx, r in enumerate(rows_subset):
        gx, gy = (idx % cols) * cell_w, (idx // cols) * cell_h
        color = _tile_color(r)
        j_part = f" | jfold={r['jac_neg_frac']}" if r.get("jac_neg_frac") not in ("", None) else ""
        ic_part = f" | ic={r['inv_cons_mm']}mm" if r.get("inv_cons_mm") not in ("", None) else ""
        line1 = f"{r['pair_id']} | {r['species']} {r['dataset_id']} ({r['pair_type']}) | {r['status']} {r['runtime_s']}s{j_part}{ic_part}"
        m = r.get("metric", "none")
        if r.get("value") not in ("", None):
            d_str = f" d={float(r['delta']):+.3f}" if r.get("delta") not in ("", None) else ""
            b_str = f"id={r['baseline']}" if r.get("baseline") not in ("", None) else ""
            line2 = f"{m}={r['value']} ({b_str}{d_str})"
        else:
            line2 = f"eval={m}"

        sim_parts = []
        for lbl, k in (("NMI", "nmi"), ("NCC", "ncc"), ("NGF", "ngf"), ("gCC", "grad_cc")):
            s = _fmt_sim(r, k, nd=3)
            if s:
                sim_parts.append(f"{lbl}={s}")
        line3 = " ".join(sim_parts)

        draw.text((gx + 5, gy + 2), line1[:92], fill=color)
        draw.text((gx + 5, gy + 16), line2[:92], fill=(225, 225, 225))
        draw.text((gx + 5, gy + 30), line3[:92], fill=(175, 215, 245))

        sp_png = out_dir / r["pair_id"] / "qc_slices.png"
        if sp_png.exists():
            with Image.open(sp_png) as im:
                canvas.paste(im.convert("RGB"), (gx + 4, gy + hdr_h))
        else:
            draw.rectangle([gx + 4, gy + hdr_h, gx + 4 + strip_w, gy + hdr_h + strip_h], outline=(70, 70, 70))
            draw.text((gx + 16, gy + hdr_h + strip_h // 2 - 6),
                      f"No slice preview ({r['status']}: {str(r.get('notes', ''))[:60]})", fill=(200, 120, 120))

    canvas.save(out_png)


def ensure_missing_strips(rows, pairs_by_id, data, out):
    """Backfill qc_slices.png for already-scored pairs (e.g. --montage-only on older runs)
    only when all produced transforms are still present on disk."""
    for r in rows:
        pid = r["pair_id"]
        d = out / pid
        sp_png = d / "qc_slices.png"
        if sp_png.exists() or pid not in pairs_by_id:
            continue
        p = pairs_by_id[pid]
        done_info = None
        done_path = d / "DONE"
        if done_path.exists():
            with contextlib.suppress(Exception):
                done_info = json.loads(done_path.read_text())
        expected = expected_transforms_for_pair(d, done_info, row_info=r)
        try:
            fwd, _, _ = transforms(d / "reg_", expected=expected)
        except RuntimeError as e:
            print(f"[montage warning] skipping {pid}: {e}", file=sys.stderr)
            continue
        if fwd is None:
            continue
        fix_3d = nifti_path(data / p["fixed_path"])
        mov_3d = nifti_path(data / p["moving_path"])
        fmask = data / p["fixed_mask"] if p["fixed_mask"] else None
        tmp_w = d / "tmp_montage_warped.nii.gz"
        try:
            with contextlib.suppress(Exception):
                bg_fill = _moving_bg_fill(mov_3d)
                resample(mov_3d, fix_3d, fwd, "Linear", tmp_w, None, default_val=bg_fill)
                render_pair_strip(fix_3d, tmp_w, fmask, sp_png)
        finally:
            tmp_w.unlink(missing_ok=True)


def _paginate_balanced(items, max_per_sheet):
    if len(items) <= max_per_sheet:
        return [items]
    n_pages = (len(items) + max_per_sheet - 1) // max_per_sheet
    chunk_sz = (len(items) + n_pages - 1) // n_pages
    return [items[i:i + chunk_sz] for i in range(0, len(items), chunk_sz)]


def write_montages(rows, out, max_per_sheet=36):
    """Write landscape-oriented (~16:9) master montage.png (paginated cleanly if >max_per_sheet)
    and per-species montages."""
    ordered = sorted(rows, key=lambda r: (r["species"], r["pair_type"], r["pair_id"]))
    if not ordered:
        return []
    # Clean stale page files when re-rendering with updated pagination
    for old_p in out.glob("montage*_p*.png"):
        old_p.unlink(missing_ok=True)
    written = []
    pages = _paginate_balanced(ordered, max_per_sheet)
    for page_i, chunk in enumerate(pages, 1):
        p = out / ("montage.png" if page_i == 1 else f"montage_p{page_i}.png")
        _save_montage_sheet(chunk, out, p)
        written.append(p)

    by_sp = defaultdict(list)
    for r in ordered:
        by_sp[r["species"]].append(r)
    if len(by_sp) > 1:
        for sp, srows in sorted(by_sp.items()):
            sp_pages = _paginate_balanced(srows, max_per_sheet)
            for page_i, chunk in enumerate(sp_pages, 1):
                suffix = "" if page_i == 1 else f"_p{page_i}"
                p = out / f"montage_{sp}{suffix}.png"
                _save_montage_sheet(chunk, out, p)
                written.append(p)
    return written


# ------------------------------------------------------------------- main ---

IMAGE_PATH = {}
CACHE_DIR = Path("/nonexistent")


def _provenance_signature(meta):
    args_d = meta.get("args") or {}
    return {
        "method": meta.get("method"),
        "wrapper_sha256": meta.get("wrapper_sha256"),
        "ants_version": meta.get("ants_version"),
        "extra_args": args_d.get("extra_args", ""),
        "no_suggested_args": bool(args_d.get("no_suggested_args", False)),
        "use_masks": bool(args_d.get("use_masks", False)),
    }


def _provenance_diffs(prev_meta, cur_meta):
    prev_sig = _provenance_signature(prev_meta)
    cur_sig = _provenance_signature(cur_meta)
    return [k for k in prev_sig if prev_sig[k] != cur_sig[k]]


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-d", "--data-dir", default=os.environ.get(
        "ANTSREG_BENCH_DIR", str(Path.home() / "data" / "antsreg-benchmark")))
    ap.add_argument("--label", required=True, help="name of this run (results/<label>/)")
    ap.add_argument("--tier", choices=list(TIERS), default="smoke")
    ap.add_argument("--split", choices=["tune", "test", "all"], default="tune")
    ap.add_argument("--direction", choices=["both", "fwd", "rev"], default="both",
                    help="test canonical moving->fixed (fwd), swapped fixed->moving (rev), or both (default: both)")
    ap.add_argument("--species", nargs="*")
    ap.add_argument("--dataset", nargs="*")
    ap.add_argument("--type", nargs="*", dest="ptype")
    ap.add_argument("--pairs", nargs="*")
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--threads", type=int, default=0, help="ITK threads per job (default nproc/jobs)")
    ap.add_argument("--timeout", type=float, default=6 * 3600, help="seconds per registration")
    ap.add_argument("--method", choices=["wrapper", "syn-script"], default="wrapper")
    ap.add_argument("--ants-bin", help="ANTs bin directory to use (default: antsRegistration on PATH)")
    ap.add_argument("--wrapper", default=str(REPO / "antsRegistration_affine_SyN.sh"))
    ap.add_argument("--extra-args", default="", help="appended to every wrapper call")
    ap.add_argument("--no-suggested-args", action="store_true")
    ap.add_argument("--use-masks", action="store_true", help="pass brain masks when both exist")
    ap.add_argument("--compare", help="baseline run label/dir to plot aggregate metric comparison against")
    ap.add_argument("--compare-only", action="store_true",
                    help="generate aggregate metric visualizations from existing results.tsv, run nothing")
    ap.add_argument("--score-only", action="store_true", help="score existing outputs, run nothing")
    ap.add_argument("--montage-only", action="store_true",
                    help="render montage PNGs from existing results.tsv and transforms, run nothing")
    ap.add_argument("--no-montage", action="store_true", help="skip visual QC montage generation")
    ap.add_argument("--rerun", action="store_true", help="rerun pairs that already have outputs")
    ap.add_argument("--keep", action="store_true", help="keep warp fields and temporaries")
    ap.add_argument("--allow-mixed-provenance", action="store_true",
                    help="allow reusing an existing label when wrapper/ANTs/registration args differ from run.json")
    a = ap.parse_args()
    data = Path(a.data_dir).expanduser().resolve()
    out = data / "results" / a.label

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import plot_benchmark

    if a.compare_only:
        out.mkdir(parents=True, exist_ok=True)
        plot_benchmark.render_single_run(out, out / "metrics_summary.png")
        if a.compare:
            bdir = plot_benchmark._resolve_dir(a.compare, data / "results")
            plot_benchmark.render_comparison(bdir, out, out / "comparison.png",
                                             out / f"comparison_vs_{bdir.name}.tsv")
            print(f"[plot] wrote {out / 'metrics_summary.png'} and {out / 'comparison.png'}")
        else:
            print(f"[plot] wrote {out / 'metrics_summary.png'}")
        return
    a.threads = a.threads or max(1, (os.cpu_count() or 1) // a.jobs)
    if a.ants_bin:
        os.environ["PATH"] = str(Path(a.ants_bin).resolve()) + os.pathsep + os.environ["PATH"]
    found = shutil.which("antsRegistration")
    if found is None:
        sys.exit("antsRegistration not found: pass --ants-bin or put ANTs on PATH")
    a.ants_bin = str(Path(found).resolve().parent)

    for tool in ("antsApplyTransforms", "antsApplyTransformsToPoints",
                 "CreateJacobianDeterminantImage", "antsRegistration"):
        if shutil.which(tool) is None:
            sys.exit(f"{tool} (ANTs) not on PATH")
    global CACHE_DIR
    CACHE_DIR = data / "work" / "_nifti_cache"
    with open(data / "images.tsv") as f:
        IMAGE_PATH.update({r["image_id"]: r["path"] for r in csv.DictReader(f, delimiter="\t")})
    with open(data / "pairs.tsv") as f:
        fwd_allp = []
        for p in csv.DictReader(f, delimiter="\t"):
            if p["pair_type"] == "header":
                continue
            p["direction"] = "fwd"
            fwd_allp.append(p)
    allp = []
    for p in fwd_allp:
        allp.append(p)
        allp.append(reverse_pair(p))
    explicit_rev = bool(a.pairs and any(x.endswith("_rev") for x in a.pairs))
    sel = [p for p in allp
           if p["tier"] in TIERS[a.tier]
           and (a.split == "all" or p["split"] == a.split)
           and (a.direction == "both" or p["direction"] == a.direction)
           and (not a.species or p["species"] in a.species)
           and (not a.dataset or p["dataset_id"] in a.dataset)
           and (not a.ptype or p["pair_type"] in a.ptype)
           and (not a.pairs or p["pair_id"] in a.pairs
                or (not explicit_rev and p["pair_id"].removesuffix("_rev") in a.pairs))]
    if not sel:
        sys.exit("no pairs selected")
    out.mkdir(parents=True, exist_ok=True)
    run_tmp = out / "_tmp"
    run_tmp.mkdir(parents=True, exist_ok=True)
    os.environ["TMPDIR"] = str(run_tmp)
    res = out / "results.tsv"
    if a.montage_only:
        if not res.exists():
            sys.exit(f"{res} does not exist; run or --score-only first")
        with open(res) as f:
            rows = list(csv.DictReader(f, delimiter="\t"))
        pairs_by_id = {p["pair_id"]: p for p in allp}
        ensure_missing_strips(rows, pairs_by_id, data, out)
        montages = write_montages(rows, out)
        plot_benchmark.render_single_run(out, out / "metrics_summary.png")
        if a.compare:
            bdir = plot_benchmark._resolve_dir(a.compare, data / "results")
            if (bdir / "results.tsv").exists():
                plot_benchmark.render_comparison(bdir, out, out / "comparison.png",
                                                 out / f"comparison_vs_{bdir.name}.tsv")
        shutil.rmtree(run_tmp, ignore_errors=True)
        print(f"[montage] wrote {len(montages)} montage image(s) -> {out / 'montage.png'}")
        return

    git = lambda *c: subprocess.run(["git", "-C", str(REPO), *c], check=False, capture_output=True,
                                    text=True).stdout.strip()
    ver = subprocess.run(["antsRegistration", "--version"], check=False, capture_output=True, text=True).stdout
    exec_meta = {
        "started": datetime.datetime.now().isoformat(timespec="seconds"),
        "mode": "score_only" if a.score_only else ("rerun" if a.rerun else "run"),
        "args": vars(a), "n_pairs": len(sel),
        "repo_commit": git("rev-parse", "HEAD"),
        "repo_dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
        "method": a.method,
        "wrapper_sha256": (hashlib.sha256(Path(a.wrapper).read_bytes()).hexdigest()
                           if a.method == "wrapper" else None),
        "ants_bin": a.ants_bin,
        "ants_version": ver.strip().splitlines()[0] if ver else "",
    }
    run_json_path = out / "run.json"
    prev_run = None
    if run_json_path.exists():
        with contextlib.suppress(Exception):
            prev_run = json.loads(run_json_path.read_text())

    existing_res_ids = set()
    if res.exists():
        with open(res) as f:
            existing_res_ids = {r["pair_id"] for r in csv.DictReader(f, delimiter="\t")}
    existing_done_ids = {p_d.parent.name for p_d in out.glob("*/DONE")}
    sel_ids = {p["pair_id"] for p in sel}
    kept_outside_sel = (existing_res_ids | existing_done_ids) - sel_ids
    full_replacement = (not a.score_only) and a.rerun and (not kept_outside_sel)

    if prev_run is not None and not a.score_only:
        diffs = _provenance_diffs(prev_run, exec_meta)
        if diffs and not full_replacement and not a.allow_mixed_provenance:
            shutil.rmtree(run_tmp, ignore_errors=True)
            sys.exit(
                f"label '{a.label}' already exists with different provenance ({', '.join(diffs)}); "
                "use a new --label, rerun all pairs, pass --score-only, or pass --allow-mixed-provenance"
            )

    # For a new label or full replacement, write top-level run.json immediately so in-flight runs
    # record their provenance; otherwise preserve existing top-level provenance and append history.
    if prev_run is None and not a.score_only:
        run_doc = dict(exec_meta)
        run_doc["executions"] = [dict(exec_meta)]
        run_json_path.write_text(json.dumps(run_doc, indent=2))
    elif prev_run is not None and full_replacement:
        prior = list(prev_run.get("executions", []))
        if not prior:
            prior = [{k: v for k, v in prev_run.items() if k != "executions"}]
        run_doc = dict(exec_meta)
        run_doc["executions"] = prior + [dict(exec_meta)]
        run_json_path.write_text(json.dumps(run_doc, indent=2))
    else:
        run_doc = dict(prev_run) if prev_run is not None else dict(exec_meta)
        if "executions" not in run_doc:
            run_doc["executions"] = [{k: v for k, v in run_doc.items() if k != "executions"}]
        if prev_run is not None and not a.score_only and _provenance_diffs(prev_run, exec_meta):
            run_doc["mixed_provenance"] = True
        run_doc["executions"].append(dict(exec_meta))

    print(f"[run] {a.method}: {len(sel)} pairs -> {out} ({a.jobs} jobs x {a.threads} threads; "
          f"ANTs {a.ants_bin})", flush=True)

    rows = []
    executed_ids = []
    reused_ids = []
    _ABORT_EVENT.clear()
    interrupted_sig = []
    prev_handlers = {}

    def _on_signal(signum, _frame):
        interrupted_sig.append(signum)
        _ABORT_EVENT.set()
        raise KeyboardInterrupt(f"interrupted by signal {signum}")

    handled_sigs = [s for s in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", None)) if s is not None]
    for sig in handled_sigs:
        prev_handlers[sig] = signal.signal(sig, _on_signal)

    ex = cf.ThreadPoolExecutor(a.jobs)
    try:
        futs = {ex.submit(run_pair, p, data, out, a, exec_meta): p for p in sel}
        for i, fu in enumerate(cf.as_completed(futs), 1):
            r, did_run = fu.result()
            rows.append(r)
            if did_run:
                executed_ids.append(r["pair_id"])
            else:
                reused_ids.append(r["pair_id"])
            print(f"[{i}/{len(sel)}] {r['pair_id']} {r['dataset_id']} {r['pair_type']} "
                  f"{r['status']} {r['runtime_s']}s {r['metric']}={r.get('value', '')} "
                  f"(id {r.get('baseline', '')}) | NMI={r.get('nmi', '')} NCC={r.get('ncc', '')} "
                  f"NGF={r.get('ngf', '')} gCC={r.get('grad_cc', '')}", flush=True)
        ex.shutdown(wait=True)
    except KeyboardInterrupt:
        _terminate_all_active_procs(grace_s=2.0)
        ex.shutdown(wait=True, cancel_futures=True)
        shutil.rmtree(run_tmp, ignore_errors=True)
        sig_num = interrupted_sig[-1] if interrupted_sig else signal.SIGINT
        print(f"\n[aborted] terminated active child process groups (signal {sig_num})", file=sys.stderr, flush=True)
        sys.exit(128 + int(sig_num))
    finally:
        for sig, prev in prev_handlers.items():
            signal.signal(sig, prev)
    # Record executed vs reused pairs in run.json without clobbering original provenance
    run_doc["executions"][-1]["finished"] = datetime.datetime.now().isoformat(timespec="seconds")
    run_doc["executions"][-1]["pairs_executed"] = sorted(executed_ids)
    run_doc["executions"][-1]["pairs_reused"] = sorted(set(reused_ids) | kept_outside_sel)
    if prev_run is not None or executed_ids or not a.score_only:
        run_json_path.write_text(json.dumps(run_doc, indent=2))
    # Merge with earlier results of this label so partial reruns do not drop rows or tmpl_groups.
    if res.exists():
        with open(res) as f:
            mine = {r["pair_id"] for r in rows}
            rows += [r for r in csv.DictReader(f, delimiter="\t") if r["pair_id"] not in mine]
    aggregate(rows, allp, out, data)
    rows.sort(key=lambda r: r["pair_id"])
    with open(res, "w", newline="") as f:
        w = csv.DictWriter(f, RESULT_COLUMNS, delimiter="\t", extrasaction="ignore",
                           restval="", lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    summarize(rows, out)
    montage_note = ""
    if not a.no_montage:
        montages = write_montages(rows, out)
        if montages:
            montage_note = f", montage.png (+{len(montages) - 1} species/page sheets)" if len(montages) > 1 else ", montage.png"
        try:
            plot_benchmark.render_single_run(out, out / "metrics_summary.png")
            montage_note += ", metrics_summary.png"
            if a.compare:
                bdir = plot_benchmark._resolve_dir(a.compare, data / "results")
                if (bdir / "results.tsv").exists():
                    plot_benchmark.render_comparison(bdir, out, out / "comparison.png",
                                                     out / f"comparison_vs_{bdir.name}.tsv")
                    montage_note += ", comparison.png"
        except Exception as e:  # noqa: BLE001
            print(f"[plot warning] {type(e).__name__}: {e}", file=sys.stderr)
    shutil.rmtree(run_tmp, ignore_errors=True)
    nfail = sum(r["status"] != "ok" for r in rows)
    print(f"[done] {len(rows) - nfail} ok, {nfail} not ok -> {out / 'results.tsv'}, summary.tsv{montage_note}")


if __name__ == "__main__":
    main()
