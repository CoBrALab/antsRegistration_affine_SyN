#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["nibabel>=5.2", "numpy"]
# ///
"""Build the registration benchmark manifest from fetched data.

Subcommands (run in order; each is idempotent):

  prepare   Extract archives from raw/<id>/ into work/<id>/ and convert formats
            ITK cannot read (AFNI BRIK/HEAD -> NIfTI). Headers are NOT fixed.
  manifest  Apply per-dataset rules (benchmark/tools/rules.py) and write
            images.tsv: one row per image/mask/label/landmark file, with the
            geometry ITK reports (PrintHeader) and the raw NIfTI qform/sform codes.
  select    (maintainer) Choose <=10 subjects per dataset from a full manifest and
            write benchmark/subjects.tsv, the cohort definition. Run once, deliberately.
  pairs     Generate pairs.tsv (registration tasks with evaluation ground truth,
            tier and tune/test split) from images.tsv.

Usage: benchmark/tools/cohort.py [-d DATA_DIR] {prepare,manifest,select,pairs} [dataset ...]

Requires PrintHeader (ANTs) on PATH for `manifest`.
"""
import argparse
import concurrent.futures as cf
import csv
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rules  # noqa: E402
import pairing  # noqa: E402
import select_subjects  # noqa: E402

SUBJECTS = Path(__file__).resolve().parent.parent / "subjects.tsv"
ARCHIVE_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".zip")


# ------------------------------------------------------------------ prepare --

def _safe_zip_extract(zf, dest):
    dest = dest.resolve()
    for m in zf.infolist():
        target = (dest / m.filename).resolve()
        if not str(target).startswith(str(dest) + os.sep) and target != dest:
            raise RuntimeError(f"unsafe path in zip: {m.filename}")
        if "__MACOSX" in m.filename or m.filename.endswith(".DS_Store"):
            continue
        zf.extract(m, dest)


def extract(archive: Path, dest: Path):
    stamp = dest / f".extracted-{archive.name}"
    if stamp.exists():
        return
    dest.mkdir(parents=True, exist_ok=True)
    print(f"  extract {archive.name}", flush=True)
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as zf:
            _safe_zip_extract(zf, dest)
    else:
        with tarfile.open(archive) as tf:
            tf.extractall(dest, filter="data")
    stamp.touch()


def afni_to_nifti(head: Path):
    import nibabel as nib
    out = head.with_name(head.name.replace("+orig.HEAD", "").replace("+tlrc.HEAD", "")
                         .replace(".HEAD", "") + ".nii.gz")
    if out.exists():
        return
    img = nib.load(str(head))
    # AFNI geometry is mm/RAS; set codes and units explicitly so the conversion does
    # not introduce header quirks that are not in the source data.
    nii = nib.Nifti1Image(img.get_fdata(dtype="float32"), img.affine)
    nii.set_qform(img.affine, code=1)
    nii.set_sform(img.affine, code=1)
    nii.header.set_xyzt_units("mm")
    nib.save(nii, str(out))
    print(f"  afni->nifti {out.name}", flush=True)


def minc_to_nifti(raw: Path, work: Path):
    """The wrapper refuses mixed MINC/NIfTI inputs (ITK MINC reader limitation), and every
    other mouse image is NIfTI. Convert the Dorr 2008 MINC template and labels with ITK's
    own ConvertImage, so the NIfTI geometry is exactly what ANTs reads from the MINC."""
    if shutil.which("ConvertImage") is None:
        sys.exit("ConvertImage (ANTs) not on PATH; needed to convert m_dorr2008 MINC files")
    work.mkdir(parents=True, exist_ok=True)
    for name, ptype in (("male-female-mouse-atlas", "0"), ("c57_fixed_labels_resized", "3")):
        src, out = raw / f"{name}.mnc", work / f"{name}.nii.gz"
        if src.exists() and not out.exists():
            tmp = out.with_name(".tmp-" + out.name)  # rename on success: no partial outputs
            subprocess.run(["ConvertImage", "3", str(src), str(tmp), ptype], check=True,
                           capture_output=True)
            os.replace(tmp, out)
            print(f"  minc->nifti {out.name}", flush=True)


def fix_mircen_label_headers(work: Path):
    """MIRCen label/section-mask volumes are voxel-aligned with their T2 image but carry
    a header with all three axes flipped, so in physical space they do not overlap the
    image. Write *_imghdr.nii.gz copies with the image's geometry. Ground truth only;
    the images themselves are untouched."""
    import nibabel as nib
    import numpy as np
    for t in sorted(work.glob("**/mircen_macset/data/MAC[0-9][0-9].nii.gz")):
        ref = nib.load(str(t))
        for suffix in ("_merged", "_merged_mask"):
            src = t.with_name(t.name.replace(".nii.gz", f"{suffix}.nii.gz"))
            out = t.with_name(t.name.replace(".nii.gz", f"{suffix}_imghdr.nii.gz"))
            if out.exists() or not src.exists():
                continue
            lab = nib.load(str(src))
            data = np.asarray(lab.dataobj)
            assert data.shape == ref.shape, (src, data.shape, ref.shape)
            nii = nib.Nifti1Image(data, ref.affine)
            nii.set_qform(ref.affine, code=int(ref.header["qform_code"]) or 1)
            nii.set_sform(ref.affine, code=int(ref.header["sform_code"]) or 1)
            nii.header.set_xyzt_units(*ref.header.get_xyzt_units())
            nib.save(nii, str(out))
            print(f"  header-fixed {out.name}", flush=True)


def prepare(data_dir: Path, datasets):
    for ds in datasets:
        raw = data_dir / "raw" / ds
        work = data_dir / "work" / ds
        if not raw.is_dir():
            continue
        print(f"[prepare] {ds}", flush=True)
        # Only top-level archives that we fetched as archives (not inside BIDS trees).
        for a in sorted(raw.iterdir()):
            if a.is_file() and a.name.endswith(ARCHIVE_SUFFIXES):
                extract(a, work / a.name.split(".")[0])
        # Nested archives (e.g. Mindboggle volumes, NMT inside tgz): one level deep.
        if work.is_dir():
            for a in sorted(work.rglob("*")):
                if a.is_file() and a.name.endswith(ARCHIVE_SUFFIXES) and ".extracted" not in a.name:
                    extract(a, a.parent / a.name.split(".")[0])
            for head in sorted(work.rglob("*.HEAD")):
                afni_to_nifti(head)
            if ds == "q_mircen_macset":
                fix_mircen_label_headers(work)
        if ds == "m_dorr2008":
            minc_to_nifti(raw, work)


# ----------------------------------------------------------------- manifest --

def _printheader(path):
    vals = {}
    for k, mode in (("origin", 0), ("spacing", 1), ("size", 2), ("direction", 4)):
        r = subprocess.run(["PrintHeader", str(path), str(mode)],
                           capture_output=True, text=True, timeout=600)
        if r.returncode != 0 or not r.stdout.strip() or "does not exist" in r.stdout:
            return {"itk_readable": "no"}
        vals[k] = r.stdout.strip().splitlines()[-1].strip()
    vals["itk_readable"] = "yes"
    sp = [float(x) for x in vals["spacing"].split("x")]
    vals["anisotropy"] = f"{max(sp) / min(sp):.2f}" if min(sp) > 0 else "nan"
    d = [float(x) for x in vals["direction"].split("x")]
    n = int(round(len(d) ** 0.5))
    off = max((abs(d[i * n + j]) for i in range(n) for j in range(n)
               if abs(d[i * n + j]) < 0.999), default=0.0)
    vals["oblique"] = "yes" if off > 1e-3 else "no"
    return vals


def _nifti_codes(path):
    p = str(path)
    if not p.endswith((".nii", ".nii.gz", ".hdr", ".img")):
        return {}
    try:
        import nibabel as nib
        h = nib.load(p).header
        out = {"qform_code": int(h["qform_code"]), "sform_code": int(h["sform_code"])}
        out["xyz_units"] = h.get_xyzt_units()[0] or "unknown"
        return out
    except Exception:  # noqa: BLE001 - a bad header is a recorded fact, not a crash
        return {"qform_code": "err", "sform_code": "err"}


def _header_row(rec, data_dir):
    path = data_dir / rec["path"]
    row = dict(rec)
    if rec["role"] in ("image", "mask", "labels"):
        row.update(_printheader(path))
        row.update(_nifti_codes(path))
    row["bytes"] = path.stat().st_size if path.exists() else 0
    return row


IMAGE_COLUMNS = [
    "image_id", "dataset_id", "species", "subject", "session", "role", "contrast",
    "is_template", "in_vivo", "belongs_to", "gt_provenance", "path", "bytes",
    "itk_readable", "size", "spacing", "anisotropy", "origin", "direction", "oblique",
    "qform_code", "sform_code", "xyz_units", "notes",
]


def manifest(data_dir: Path, datasets, jobs, use_subset=True):
    keep = select_subjects.load(SUBJECTS) if use_subset else None
    records = []
    processed = set()
    for ds in datasets:
        fn = rules.RULES.get(ds)
        if fn is None:
            print(f"[manifest] no rule for {ds}, skipping", file=sys.stderr)
            continue
        if not (data_dir / "raw" / ds / ".fetched").exists():
            print(f"[manifest] {ds} not fetched, skipping", file=sys.stderr)
            continue
        processed.add(ds)
        recs = list(fn(data_dir, ds))
        if keep is not None:
            recs = [r for r in recs if r["is_template"] == "yes"
                    or (r["dataset_id"], r["subject"]) in keep]
        print(f"[manifest] {ds}: {len(recs)} files", flush=True)
        records.extend(recs)
    if shutil.which("PrintHeader") is None:
        sys.exit("PrintHeader (ANTs) not on PATH")
    with cf.ThreadPoolExecutor(jobs) as ex:
        rows = list(ex.map(lambda r: _header_row(r, data_dir), records))
    out = data_dir / "images.tsv"
    old = []
    if out.exists() and processed != set(rules.RULES):
        with open(out) as f:
            old = [r for r in csv.DictReader(f, delimiter="\t") if r["dataset_id"] not in processed]
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, IMAGE_COLUMNS, delimiter="\t", extrasaction="ignore", restval="",
                           lineterminator="\n")
        w.writeheader()
        for r in old + rows:
            w.writerow(r)
    bad = [r["path"] for r in rows if r.get("itk_readable") == "no"]
    print(f"[manifest] wrote {out} ({len(old) + len(rows)} rows; {len(bad)} not ITK-readable)")
    for b in bad[:20]:
        print(f"  not ITK-readable: {b}")


# -------------------------------------------------------------------- main ---

def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-d", "--data-dir",
                   default=os.environ.get("ANTSREG_BENCH_DIR",
                                          str(Path.home() / "data" / "antsreg-benchmark")))
    p.add_argument("-j", "--jobs", type=int, default=8)
    p.add_argument("--all-subjects", action="store_true",
                   help="manifest: ignore benchmark/subjects.tsv (needed before `select`)")
    p.add_argument("cmd", choices=["prepare", "manifest", "select", "pairs"])
    p.add_argument("datasets", nargs="*")
    a = p.parse_args()
    data_dir = Path(a.data_dir).expanduser().resolve()
    datasets = a.datasets or list(rules.RULES)
    if a.cmd == "prepare":
        prepare(data_dir, datasets)
    elif a.cmd == "manifest":
        manifest(data_dir, datasets, a.jobs, use_subset=not a.all_subjects)
    elif a.cmd == "select":
        select_subjects.select(data_dir, SUBJECTS)
    else:
        pairing.build(data_dir, Path(__file__).resolve().parent.parent)


if __name__ == "__main__":
    main()
