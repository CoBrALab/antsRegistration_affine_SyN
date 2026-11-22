#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["nibabel>=5.2", "numpy"]
# ///
"""Run antsRegistration_affine_SyN.sh over cohort pairs and score every registration.

Usage:
  benchmark/tools/run_benchmark.py --label NAME [--tier smoke|core|full] [--split tune|test|all]
      [--species S ...] [--dataset D ...] [--type T ...] [--pairs P00001 ...]
      [--jobs N] [--threads T] [--extra-args "..."] [--no-suggested-args] [--use-masks]
      [--method wrapper|syn-script] [--ants-bin DIR] [--wrapper PATH]
      [--score-only] [--rerun] [--keep] [-d DATA_DIR]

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
  <pair_id>/            wrapper log, transforms (warp fields deleted unless --keep)
  results.tsv           one row per pair: status, runtime, metric, value, identity
                        baseline, delta (signed so that positive = better), Jacobian
                        folding, NMI vs identity NMI
  summary.tsv           medians per species x pair type x metric
  tmpl_groups.tsv       template-mediated agreement per (template, truth set, split)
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
                        determinant <= 0 (SyN warp), NMI after vs before registration.
Landmark files (.fcsv) are RAS; ANTs points are LPS. Conversions happen here.
"""
import argparse
import concurrent.futures as cf
import csv
import datetime
import hashlib
import itertools
import json
import os
import shlex
import shutil
import statistics
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

import nibabel as nib
import numpy as np

REPO = Path(__file__).resolve().parents[2]
TIERS = {"smoke": {"smoke"}, "core": {"smoke", "core"}, "full": {"smoke", "core", "full"}}
HIGHER_BETTER = {"dice": True, "sparse_dice": True, "mask_dice": True, "tmpl_dice": True,
                 "tre": False, "tmpl_tre": False, "scanner_space": False}
RESULT_COLUMNS = ["pair_id", "tier", "split", "species", "dataset_id", "pair_type", "eval",
                  "status", "runtime_s", "metric", "value", "baseline", "delta",
                  "jac_neg_frac", "jac_min", "nmi", "nmi_identity", "moving", "fixed", "notes"]


# ------------------------------------------------------------------ helpers --

def sh(cmd, log=None, env=None, timeout=None):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, env=env,
                       timeout=timeout)
    if log is not None:
        with open(log, "a") as f:
            f.write("$ " + shlex.join(str(c) for c in cmd) + "\n")
            f.write("".join(l for l in (r.stdout + r.stderr).splitlines(True)
                            if "HDF5-DIAG" not in l and not l.startswith("  #0")
                            and "major:" not in l and "minor:" not in l))
    if r.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed ({r.returncode}); see {log}")
    return r.stdout


def load(path):
    """Array of an image; formats nibabel cannot read (NRRD, ...) go through ITK."""
    path = Path(path)
    if not path.name.endswith((".nii", ".nii.gz")):
        CACHE_DIR.mkdir(parents=True, exist_ok=True)  # never write into raw/
        cache = CACHE_DIR / (hashlib.sha1(str(path).encode()).hexdigest()[:12] + f"-{path.name}.nii.gz")
        if not cache.exists():
            tmp = cache.with_name(cache.name + ".tmp.nii.gz")
            subprocess.run(["ConvertImage", "3", str(path), str(tmp)], check=True,
                           capture_output=True)
            os.replace(tmp, cache)
        path = cache
    return np.asanyarray(nib.load(str(path)).dataobj)


def transforms(base):
    """Forward list maps fixed-space points into moving space, i.e. it is the list for
    warping the moving image into fixed space. Inverse list maps moving -> fixed points."""
    aff, warp, inv = (Path(f"{base}0GenericAffine.mat"), Path(f"{base}1Warp.nii.gz"),
                      Path(f"{base}1InverseWarp.nii.gz"))
    if not aff.exists():
        return None, None, None
    fwd = ([str(warp)] if warp.exists() else []) + [str(aff)]
    invl = [f"[{aff},1]"] + ([str(inv)] if inv.exists() else [])
    return fwd, invl, (warp if warp.exists() else None)


def resample(src, ref, tlist, interp, out, log):
    cmd = ["antsApplyTransforms", "-d", "3", "-i", src, "-r", ref, "-n", interp, "-o", out]
    for t in tlist or []:
        cmd += ["-t", t]
    sh(cmd, log)
    return out


def dice_labels(a, b, region=None):
    """Mean Dice over labels present in b (fixed truth); a is the warped moving truth."""
    if region is not None:
        a, b = a[region], b[region]
    labs = [l for l in np.unique(b) if l != 0]
    if not labs:
        return float("nan")
    ds = []
    for l in labs:
        x, y = a == l, b == l
        s = x.sum() + y.sum()
        ds.append(2.0 * np.logical_and(x, y).sum() / s if s else float("nan"))
    return float(np.nanmean(ds))


def nmi(a, b, region, bins=64):
    a, b = a[region].astype(float), b[region].astype(float)
    if a.size < 10 or np.ptp(a) == 0 or np.ptp(b) == 0:
        return float("nan")
    h, _, _ = np.histogram2d(a, b, bins=bins)
    p = h / h.sum()
    px, py = p.sum(1), p.sum(0)
    ent = lambda q: -np.sum(q[q > 0] * np.log(q[q > 0]))
    return float((ent(px) + ent(py)) / ent(p))


def foreground(fixed_path, mask_path):
    if mask_path and Path(mask_path).exists():
        return load(mask_path).squeeze() > 0
    f = load(fixed_path).squeeze().astype(float)
    nz = f[f > 0]
    return f > (np.percentile(nz, 10) if nz.size else 0)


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


def run_pair(p, data, out, a):
    d = out / p["pair_id"]
    d.mkdir(parents=True, exist_ok=True)
    base = d / "reg_"
    log = d / "wrapper.log"
    row = {k: p.get(k, "") for k in RESULT_COLUMNS}
    row.update(status="", runtime_s="", metric=p["eval"].split(":")[0], notes=p["notes"])
    done = d / "DONE"
    if not a.score_only and (a.rerun or not done.exists()):
        for f in d.glob("reg_*"):
            f.unlink()
        log.write_text("")
        env = dict(os.environ, ITK_GLOBAL_DEFAULT_NUMBER_OF_THREADS=str(a.threads))  # PATH set in main
        t0 = time.time()
        try:
            sh(build_command(p, data, base, a), log, env=env, timeout=a.timeout)
            done.write_text(json.dumps({"runtime_s": round(time.time() - t0, 1)}))
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            row.update(status="fail", runtime_s=round(time.time() - t0, 1), notes=str(e))
            return row
    if not done.exists():
        row["status"] = "not_run"
        return row
    row["runtime_s"] = json.loads(done.read_text())["runtime_s"]
    try:
        score(p, data, d, base, row)
        row["status"] = "ok"
    except Exception as e:  # noqa: BLE001 - scoring failure is a result, not a crash
        row.update(status="score_error", notes=f"{type(e).__name__}: {e}")
    if not a.keep:
        for f in (list(d.glob("reg_1*Warp.nii.gz")) + list(d.glob("tmp_*"))
                  + list(d.glob("reg_*Warped.nii.gz"))):
            f.unlink()
    return row


def score(p, data, d, base, row):
    log = d / "score.log"
    log.write_text("")
    fwd, invl, warp = transforms(base)
    if fwd is None:
        raise RuntimeError("no transform written")
    fixed = data / p["fixed_path"]
    region = foreground(fixed, data / p["fixed_mask"] if p["fixed_mask"] else None)

    # Similarity before/after (NMI) on the fixed grid.
    resample(data / p["moving_path"], fixed, fwd, "Linear", d / "tmp_warped.nii.gz", log)
    resample(data / p["moving_path"], fixed, [], "Linear", d / "tmp_ident.nii.gz", log)
    fx = load(fixed).squeeze()
    row["nmi"] = round(nmi(load(d / "tmp_warped.nii.gz").squeeze(), fx, region), 4)
    row["nmi_identity"] = round(nmi(load(d / "tmp_ident.nii.gz").squeeze(), fx, region), 4)

    if warp is not None:
        sh(["CreateJacobianDeterminantImage", "3", warp, d / "tmp_jac.nii.gz", "0", "0"], log)
        jac = load(d / "tmp_jac.nii.gz").squeeze()
        r = region if region.shape == jac.shape else np.ones(jac.shape, bool)
        row["jac_neg_frac"] = round(float((jac[r] <= 0).mean()), 6)
        row["jac_min"] = round(float(jac[r].min()), 4)

    kind = row["metric"]
    if kind in ("dice", "sparse_dice", "tmpl_dice"):
        movs, fixs = p["moving_gt"].split(","), p["fixed_gt"].split(",") if p["fixed_gt"] else []
        vals, base_vals = [], []
        for i, mg in enumerate(movs):
            w = resample(data / mg, fixed, fwd, "GenericLabel", d / f"warpedgt_{i}.nii.gz", log)
            b = resample(data / mg, fixed, [], "GenericLabel", d / f"identgt_{i}.nii.gz", log)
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
        w = resample(data / p["moving_gt"], fixed, fwd, "GenericLabel", d / "tmp_wmask.nii.gz", log)
        b = resample(data / p["moving_gt"], fixed, [], "GenericLabel", d / "tmp_imask.nii.gz", log)
        fm = load(data / p["fixed_gt"]).squeeze() > 0
        row["value"] = round(dice_labels((load(w).squeeze() > 0).astype(int), fm.astype(int)), 4)
        row["baseline"] = round(dice_labels((load(b).squeeze() > 0).astype(int), fm.astype(int)), 4)
    elif kind == "tre":
        mp, fp = read_fcsv(data / p["moving_gt"]), read_fcsv(data / p["fixed_gt"])
        mapped = map_points(fp, fwd, d, "fixed2moving", log)
        row["value"], row["baseline"] = round(tre(mapped, mp), 3), round(tre(fp, mp), 3)
    elif kind == "tmpl_tre":
        mp = read_fcsv(data / p["moving_gt"])
        mapped = map_points(mp, invl, d, "moving2tpl", log)
        (d / "tpl_points.json").write_text(json.dumps({"reg": mapped, "identity": mp}))
    elif kind == "scanner_space":
        sh(["antsApplyTransforms", "-d", "3", "-r", fixed, "-o", f"[{d / 'tmp_disp.nii.gz'},1]"]
           + sum((["-t", t] for t in fwd), []), log)
        disp = load(d / "tmp_disp.nii.gz").squeeze()
        mag = np.linalg.norm(disp.reshape(*disp.shape[:3], -1), axis=-1)
        r = region if region.shape == mag.shape else np.ones(mag.shape, bool)
        row["value"], row["baseline"] = round(float(mag[r].mean()), 3), 0.0
    if row.get("value") not in ("", None) and row.get("baseline") not in ("", None):
        sign = 1 if HIGHER_BETTER[kind] else -1
        row["delta"] = round(sign * (float(row["value"]) - float(row["baseline"])), 4)


# -------------------------------------------------------------- aggregate ---

def aggregate(rows, pairs, out):
    """Template-mediated scores: agreement among same-split subjects on one template."""
    by_id = {p["pair_id"]: p for p in pairs}
    groups = defaultdict(list)
    for r in rows:
        if r["status"] == "ok" and r["metric"] in ("tmpl_dice", "tmpl_tre"):
            p = by_id[r["pair_id"]]
            groups[(r["metric"], p["fixed"], p["eval"], p["split"])].append(r)
    lines = []
    for (kind, tpl, ev, split), rs in sorted(groups.items()):
        if len(rs) < 2:
            continue
        if kind == "tmpl_dice":
            for which, prefix in (("value", "warpedgt"), ("baseline", "identgt")):
                nsets = len(by_id[rs[0]["pair_id"]]["moving_gt"].split(","))
                imgs = {r["pair_id"]: [load(out / r["pair_id"] / f"{prefix}_{i}.nii.gz").squeeze()
                                       for i in range(nsets)] for r in rs}
                per = defaultdict(list)
                for x, y in itertools.combinations(imgs, 2):
                    v = float(np.nanmean([dice_labels(a, b) for a, b in zip(imgs[x], imgs[y])]))
                    per[x].append(v)
                    per[y].append(v)
                for r in rs:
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
        lines.append([kind, tpl, ev, split, len(rs), round(statistics.mean(vals), 4) if vals else "",
                      round(statistics.mean(bas), 4) if bas else ""])
    with open(out / "tmpl_groups.tsv", "w") as f:
        f.write("metric\ttemplate\teval\tsplit\tn_subjects\tmean_value\tmean_identity\n")
        for l in lines:
            f.write("\t".join(map(str, l)) + "\n")


def summarize(rows, out):
    g = defaultdict(list)
    for r in rows:
        g[(r["species"], r["pair_type"], r["metric"])].append(r)
    med = lambda xs: round(statistics.median(xs), 4) if xs else ""
    num = lambda rs, k: [float(r[k]) for r in rs if r["status"] == "ok" and r[k] not in ("", None)
                         and not (isinstance(r[k], float) and np.isnan(r[k]))]
    with open(out / "summary.tsv", "w") as f:
        f.write("species\tpair_type\tmetric\tn\tn_fail\tmedian_value\tmedian_identity\t"
                "median_delta\tn_worse_than_identity\tmedian_runtime_s\tmedian_jac_neg_frac\n")
        for (sp, pt, m), rs in sorted(g.items()):
            deltas = num(rs, "delta")
            f.write("\t".join(map(str, [
                sp, pt, m, len(rs), sum(r["status"] in ("fail", "score_error") for r in rs),
                med(num(rs, "value")), med(num(rs, "baseline")), med(deltas),
                sum(x < 0 for x in deltas), med(num(rs, "runtime_s")),
                med(num(rs, "jac_neg_frac"))])) + "\n")


# ------------------------------------------------------------------- main ---

IMAGE_PATH = {}
CACHE_DIR = Path("/nonexistent")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-d", "--data-dir", default=os.environ.get(
        "ANTSREG_BENCH_DIR", str(Path.home() / "data" / "antsreg-benchmark")))
    ap.add_argument("--label", required=True, help="name of this run (results/<label>/)")
    ap.add_argument("--tier", choices=list(TIERS), default="smoke")
    ap.add_argument("--split", choices=["tune", "test", "all"], default="tune")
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
    ap.add_argument("--score-only", action="store_true", help="score existing outputs, run nothing")
    ap.add_argument("--rerun", action="store_true", help="rerun pairs that already have outputs")
    ap.add_argument("--keep", action="store_true", help="keep warp fields and temporaries")
    a = ap.parse_args()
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
    data = Path(a.data_dir).expanduser()
    global CACHE_DIR
    CACHE_DIR = data / "work" / "_nifti_cache"
    with open(data / "images.tsv") as f:
        IMAGE_PATH.update({r["image_id"]: r["path"] for r in csv.DictReader(f, delimiter="\t")})
    with open(data / "pairs.tsv") as f:
        allp = [p for p in csv.DictReader(f, delimiter="\t") if p["pair_type"] != "header"]
    sel = [p for p in allp
           if p["tier"] in TIERS[a.tier]
           and (a.split == "all" or p["split"] == a.split)
           and (not a.species or p["species"] in a.species)
           and (not a.dataset or p["dataset_id"] in a.dataset)
           and (not a.ptype or p["pair_type"] in a.ptype)
           and (not a.pairs or p["pair_id"] in a.pairs)]
    if not sel:
        sys.exit("no pairs selected")
    out = data / "results" / a.label
    out.mkdir(parents=True, exist_ok=True)
    git = lambda *c: subprocess.run(["git", "-C", str(REPO), *c], capture_output=True,
                                    text=True).stdout.strip()
    ver = subprocess.run(["antsRegistration", "--version"], capture_output=True, text=True).stdout
    (out / "run.json").write_text(json.dumps({
        "started": datetime.datetime.now().isoformat(timespec="seconds"),
        "args": vars(a), "n_pairs": len(sel),
        "repo_commit": git("rev-parse", "HEAD"), "repo_dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
        "method": a.method,
        "wrapper_sha256": (hashlib.sha256(Path(a.wrapper).read_bytes()).hexdigest()
                           if a.method == "wrapper" else None),
        "ants_bin": a.ants_bin,
        "ants_version": ver.strip().splitlines()[0] if ver else ""}, indent=2))
    print(f"[run] {a.method}: {len(sel)} pairs -> {out} ({a.jobs} jobs x {a.threads} threads; "
          f"ANTs {a.ants_bin})", flush=True)

    rows = []
    with cf.ThreadPoolExecutor(a.jobs) as ex:
        futs = {ex.submit(run_pair, p, data, out, a): p for p in sel}
        for i, fu in enumerate(cf.as_completed(futs), 1):
            r = fu.result()
            rows.append(r)
            print(f"[{i}/{len(sel)}] {r['pair_id']} {r['dataset_id']} {r['pair_type']} "
                  f"{r['status']} {r['runtime_s']}s {r['metric']}={r.get('value', '')} "
                  f"(identity {r.get('baseline', '')})", flush=True)
    aggregate(rows, sel, out)
    # Merge with earlier results of this label so partial reruns do not drop rows.
    res = out / "results.tsv"
    if res.exists():
        with open(res) as f:
            mine = {r["pair_id"] for r in rows}
            rows += [r for r in csv.DictReader(f, delimiter="\t") if r["pair_id"] not in mine]
    rows.sort(key=lambda r: r["pair_id"])
    with open(res, "w", newline="") as f:
        w = csv.DictWriter(f, RESULT_COLUMNS, delimiter="\t", extrasaction="ignore",
                           restval="", lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    summarize(rows, out)
    nfail = sum(r["status"] != "ok" for r in rows)
    print(f"[done] {len(rows) - nfail} ok, {nfail} not ok -> {out / 'results.tsv'}, summary.tsv")


if __name__ == "__main__":
    main()
