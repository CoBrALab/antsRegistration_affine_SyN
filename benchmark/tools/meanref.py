#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["nibabel>=5.2", "numpy"]
# ///
"""Make a 3D reference image from a 4D fMRI or diffusion series.

  meanref.py bold IN_4D OUT_3D            temporal mean of all volumes (no motion correction)
  meanref.py b0   IN_4D OUT_3D --bval F   mean of volumes with b <= --b0-max (default 50)

The output keeps the input header (qform/sform codes, units, orientation) with only
the 4th dimension removed, so header quirks of the source are preserved as test
conditions. Data are written as float32.
"""
import argparse
import os
import sys
import uuid
from pathlib import Path

import nibabel as nib
import numpy as np


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("mode", choices=["bold", "b0"])
    p.add_argument("src")
    p.add_argument("out")
    p.add_argument("--bval")
    p.add_argument("--b0-max", type=float, default=50.0)
    a = p.parse_args()

    img = nib.load(a.src)
    if img.ndim != 4:
        sys.exit(f"{a.src}: expected 4D, got shape {img.shape}")
    n = img.shape[3]
    if a.mode == "bold":
        idx = np.arange(n)
    else:
        if not a.bval:
            sys.exit("b0 mode needs --bval")
        bvals = np.loadtxt(a.bval).ravel()
        if bvals.size != n:
            sys.exit(f"{a.bval}: {bvals.size} b-values for {n} volumes")
        idx = np.flatnonzero(bvals <= a.b0_max)
        if idx.size == 0:
            sys.exit(f"{a.src}: no volumes with b <= {a.b0_max}")
    data = np.zeros(img.shape[:3], dtype=np.float64)
    for i in idx:  # volume by volume: keeps memory flat for large series
        data += np.asarray(img.dataobj[..., int(i)], dtype=np.float64)
    data /= idx.size

    hdr = img.header.copy()
    hdr.set_data_shape(img.shape[:3])
    hdr.set_data_dtype(np.float32)
    hdr["scl_slope"], hdr["scl_inter"] = 1.0, 0.0
    out = nib.Nifti1Image(data.astype(np.float32), None, header=hdr)
    # Without an explicit affine nibabel takes geometry from the copied header,
    # preserving qform/sform and their codes exactly. Write atomically via a sibling
    # temp file so an interrupted write never leaves a truncated output at a.out.
    out_path = Path(a.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ext = ".nii.gz" if out_path.name.endswith(".nii.gz") else ".nii"
    tmp_path = out_path.with_name(f".{out_path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp{ext}")
    try:
        nib.save(out, str(tmp_path))
        os.replace(tmp_path, out_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    print(f"{a.out}: mean of {idx.size}/{n} volumes")


if __name__ == "__main__":
    main()
