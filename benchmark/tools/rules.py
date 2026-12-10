"""Per-dataset rules mapping fetched files to manifest records.

Each rule is a generator ``rule(data_dir, ds)`` yielding dicts with keys:

  image_id      unique id: "<ds>:<subject>:<session>:<contrast>" (images) or
                "<belongs_to>:<role>:<name>" (masks/labels/landmarks)
  dataset_id, species, subject, session
  role          image | mask | labels | landmarks
  contrast      for images: T1w/T2w/PDw/FLAIR/T2starw/UNIT1/INV1/... ; for derived
                files: the label-set name (e.g. "DKT31", "brain", "AFIDs")
  is_template   yes/no
  in_vivo       in_vivo | ex_vivo | histology | template
  belongs_to    for derived files: the image_id they annotate
  gt_provenance manual | semi-manual | silver | automated | registration-derived
  path          relative to data_dir
  notes         free text (header quirks etc.)

Rules describe the data as distributed; they never modify files.
"""
import csv
import re
from pathlib import Path

RULES = {}


def rule(fn):
    RULES[fn.__name__] = fn
    return fn


def R(data_dir, path, **kw):
    """Build a record; path may be absolute or relative to data_dir."""
    p = Path(path)
    d = Path(data_dir)
    if p.is_absolute():
        rel = p.relative_to(d.resolve() if not d.is_absolute() else d)
    elif p.is_relative_to(d):
        rel = p.relative_to(d)
    else:
        rel = p
    rec = {"session": "", "is_template": "no", "belongs_to": "", "gt_provenance": "",
           "notes": "", "path": str(rel)}
    rec.update(kw)
    if not rec.get("image_id"):
        if rec["role"] == "image":
            rec["image_id"] = ":".join(x for x in (rec["dataset_id"], rec["subject"],
                                                   rec["session"], rec["contrast"]) if x)
        else:
            rec["image_id"] = f"{rec['belongs_to']}:{rec['role']}:{rec['contrast']}"
    return rec


def img(data_dir, ds, species, subject, contrast, path, session="", in_vivo="in_vivo",
        template=False, notes=""):
    return R(data_dir, path, dataset_id=ds, species=species, subject=subject, session=session,
             role="image", contrast=contrast, in_vivo="template" if template else in_vivo,
             is_template="yes" if template else "no", notes=notes)


def derived(data_dir, parent, role, name, path, provenance, notes=""):
    return R(data_dir, path, dataset_id=parent["dataset_id"], species=parent["species"],
             subject=parent["subject"], session=parent["session"], role=role, contrast=name,
             is_template=parent["is_template"], in_vivo=parent["in_vivo"],
             belongs_to=parent["image_id"], gt_provenance=provenance, notes=notes)


BIDS = re.compile(r"sub-(?P<sub>[^_/]+)(?:_ses-(?P<ses>[^_/]+))?(?P<ents>(?:_[a-z]+-[^_/]+)*)_"
                  r"(?P<suffix>[A-Za-z0-9]+)\.nii(?:\.gz)?$")


def bids_anat(data_dir, ds, species, root, in_vivo="in_vivo", keep=None, notes=""):
    """Yield image records for every BIDS anat NIfTI under root."""
    for p in sorted(Path(root).glob("sub-*/**/anat/*.nii*")):
        if p.name.startswith("._") or not re.search(r"\.nii(\.gz)?$", p.name):
            continue
        m = BIDS.search(p.name)
        if not m:
            continue
        ents = dict(e.split("-", 1) for e in m["ents"].strip("_").split("_") if e)
        contrast = m["suffix"]
        tags = [f"{k}-{v}" for k, v in ents.items() if k in ("acq", "rec", "run", "inv")]
        cid = contrast + ("_" + "_".join(tags) if tags else "")
        if keep and not keep(p, ents, contrast):
            continue
        yield img(data_dir, ds, species, m["sub"], cid, p, session=m["ses"] or "",
                  in_vivo=in_vivo, notes=notes)


REF = re.compile(r"sub-(?P<sub>[^_/]+)(?:_ses-(?P<ses>[^_/]+))?(?P<ents>(?:_[a-zA-Z]+-[^_/]+)*)_"
                 r"(?P<suffix>bold|dwi)\.nii(?:\.gz)?$")


def meanrefs(data_dir, ds, species, root, in_vivo="in_vivo", notes="", session=None):
    """Yield fMRI/diffusion reference images written by fetch.sh (tools/meanref.py):
    *_desc-mean_bold (temporal mean of the BOLD series, no motion correction) and
    *_desc-b0mean_dwi (mean of b<=50 volumes)."""
    for p in sorted(Path(root).glob("*.nii.gz")):
        m = REF.search(p.name)
        if not m:
            continue
        ents = dict(e.split("-", 1) for e in m["ents"].strip("_").split("_") if e)
        contrast = "BOLDmean" if m["suffix"] == "bold" else "DWIb0mean"
        tags = [f"{k}-{v}" for k, v in ents.items() if k in ("acq", "dir", "echo", "run")]
        cid = contrast + ("_" + "_".join(tags) if tags else "")
        what = ("temporal mean of BOLD series" if m["suffix"] == "bold"
                else "mean of b<=50 DWI volumes")
        yield img(data_dir, ds, species, m["sub"], cid, p,
                  session=session if session is not None else (m["ses"] or ""),
                  in_vivo=in_vivo, notes="; ".join(x for x in (what, notes) if x))


def raw(data_dir, ds):
    return Path(data_dir) / "raw" / ds


def work(data_dir, ds):
    return Path(data_dir) / "work" / ds


def one(pattern_root, pattern):
    hits = sorted(Path(pattern_root).glob(pattern))
    return hits[0] if hits else None


# =============================================================== human ======

def _afids(data_dir, ds):
    for r in bids_anat(data_dir, ds, "human", raw(data_dir, ds)):
        yield r
        gt = one(raw(data_dir, ds) / "derivatives" / "afids_groundtruth",
                 f"sub-{r['subject']}/anat/*groundtruth_afids.fcsv")
        if gt:
            yield derived(data_dir, r, "landmarks", "AFIDs", gt, "manual",
                          "consensus of multiple raters; per-rater files in derivatives/afids_rater")


@rule
def h_afids_snsx(data_dir, ds):
    yield from _afids(data_dir, ds)


@rule
def h_afids_lhscpd(data_dir, ds):
    yield from _afids(data_dir, ds)


@rule
def h_icbm2009(data_dir, ds):
    w = work(data_dir, ds)
    for sym in ("sym", "asym"):
        for v in ("09a", "09b", "09c"):
            d = one(w, f"mni_icbm152_nlin_{sym}_{v}_nifti/mni_icbm152_nlin_{sym}_{v}")
            if not d:
                continue
            sfx = "_hires" if v == "09b" else ""
            name = f"MNI152NLin2009{v[-1]}{sym.capitalize()}"
            t1 = None
            for c, cname in (("t1", "T1w"), ("t2", "T2w"), ("pd", "PDw")):
                f = d / f"mni_icbm152_{c}_tal_nlin_{sym}_{v}{sfx}.nii"
                if not f.exists():
                    continue
                r = img(data_dir, ds, "human", name, cname, f, template=True)
                yield r
                t1 = t1 or (r if c == "t1" else None)
            if not t1:
                continue
            m = d / f"mni_icbm152_t1_tal_nlin_{sym}_{v}_mask.nii"
            if m.exists():
                yield derived(data_dir, t1, "mask", "brain", m, "template-derived")
            fcsv = one(raw(data_dir, "h_afids_templates") / "data" / "templates" / f"tpl-{name}",
                       "*_desc-groundtruth_afids.fcsv")
            if fcsv:
                yield derived(data_dir, t1, "landmarks", "AFIDs", fcsv, "manual",
                              "AFIDs template fiducials (from h_afids_templates)")


@rule
def h_mindboggle101(data_dir, ds):
    # fetch.sh extracts the chosen subjects to raw/<ds>/<cohort>_volumes/<subject>/
    for t1 in sorted(raw(data_dir, ds).glob("*_volumes/*/t1weighted.nii.gz")):
        sub = t1.parent.name
        r = img(data_dir, ds, "human", sub, "T1w", t1)
        yield r
        lab = t1.parent / "labels.DKT31.manual.nii.gz"
        if lab.exists():
            yield derived(data_dir, r, "labels", "DKT31", lab, "manual",
                          "cortex manually edited; score cortical labels only")
        lab2 = t1.parent / "labels.DKT31.manual+aseg.nii.gz"
        if lab2.exists():
            yield derived(data_dir, r, "labels", "DKT31+aseg", lab2, "automated",
                          "non-cortical labels are FreeSurfer aseg (automated)")


@rule
def h_ultracortex(data_dir, ds):
    d = raw(data_dir, ds) / "derivatives"
    for r in bids_anat(data_dir, ds, "human", raw(data_dir, ds)):
        yield r
        key = f"sub-{r['subject']}_ses-{r['session']}"
        for sub, role, name, prov in (("brainmasks", "mask", "brain", "unverified"),
                                      ("manual_segmentation", "labels", "GMWM", "manual"),
                                      ("freesurfer_segmentation", "labels", "FreeSurfer",
                                       "automated")):
            f = one(d / sub, f"{key}_*.nii")
            if f:
                yield derived(data_dir, r, role, name, f, prov)


@rule
def h_cerebrum7t(data_dir, ds):
    for r in bids_anat(data_dir, ds, "human", raw(data_dir, ds)):
        yield r
        if not r["contrast"].startswith("T1w"):
            continue
        key = f"sub-{r['subject']}_ses-{r['session']}"
        for f in sorted((raw(data_dir, ds) / "derivatives" / f"sub-{r['subject']}").glob(
                f"{key}_*_manual.nii.gz")):
            region = f.name.split("_")[2]
            yield derived(data_dir, r, "labels", f"manual-{region}", f, "manual")


@rule
def h_ixi(data_dir, ds):
    # fetch.sh extracts the chosen subjects to raw/<ds>/IXI-{T1,T2,PD}/
    for p in sorted(raw(data_dir, ds).glob("IXI-*/*.nii.gz")):
        m = re.match(r"(IXI\d+)-(\w+)-(\d+)-(T1|T2|PD)\.nii\.gz", p.name)
        if not m:
            continue
        sub, site = m[1], m[2]
        yield img(data_dir, ds, "human", sub, {"T1": "T1w", "T2": "T2w", "PD": "PDw"}[m[4]], p,
                  notes=f"site={site}")


@rule
def h_nimh_hv(data_dir, ds):
    # Raw reconstructions where they exist; the 2D FLAIR and T2*w ship only as
    # rec-SCIC (intensity-corrected), so those are kept as-is.
    recs = list(bids_anat(data_dir, ds, "human", raw(data_dir, ds)))
    have = {(r["subject"], r["session"], r["contrast"]) for r in recs}
    for r in recs:
        if "rec-SCIC" in r["contrast"]:
            base = r["contrast"].replace("_rec-SCIC", "")
            if (r["subject"], r["session"], base) in have:
                continue
        yield r
    yield from meanrefs(data_dir, ds, "human", raw(data_dir, ds) / "derivatives" / "meanref")


@rule
def h_exvivo100um(data_dir, ds):
    for p in sorted(raw(data_dir, ds).glob("derivatives/**/downsampled_data/*.nii.gz")):
        res = re.search(r"(\d+)um", p.name)[1]
        kind = "FLASH25synth" if "synthesized" in p.name else "FLASH25"
        yield img(data_dir, ds, "human", "EXC004", f"{kind}_res-{res}um", p, in_vivo="ex_vivo")


# =============================================================== mouse ======

@rule
def m_neat(data_dir, ds):
    root = raw(data_dir, ds) / "NeAt"
    for state in ("in_vivo", "ex_vivo"):
        for t in sorted((root / state / "template").glob("*.nii.gz")):
            sub = t.name.split(".")[0]
            r = img(data_dir, ds, "mouse", f"{state}-{sub}", "T2w", t, in_vivo=state,
                    notes="ex vivo header units unknown" if state == "ex_vivo" else "")
            yield r
            lab = root / state / "label" / t.name
            if lab.exists():
                yield derived(data_dir, r, "labels", "NeAt35", lab, "manual")
            msk = root / state / "mask" / t.name
            if msk.exists():
                yield derived(data_dir, r, "mask", "brain", msk, "manual")


@rule
def m_ben_t2(data_dir, ds):
    # Names: POLYIC_<date>_mouse<N>__E<k>_P1[_<n>].nii.gz. Truncated names
    # (POLYIC_<date>_polyic[_m|_mo]__E<k>_P1[_<n>]) carry no documented mouse id (the
    # Zenodo record gives no mapping), so each becomes its own one-off subject and never
    # enters a longitudinal pair.
    w = work(data_dir, ds)
    for p in sorted((w / "src_adult").glob("*.nii.gz")):
        date = re.search(r"_(\d{8})_", p.name)[1]
        exam = re.search(r"__(E\d+)_P\d+", p.name)[1]
        m = re.search(r"mouse(\d+)", p.name)
        sub = f"mouse{int(m[1])}" if m else "scan-" + p.name.split(".")[0].replace("_", "")
        r = img(data_dir, ds, "mouse", sub, f"T2w_run-{exam}", p, session=date,
                notes="2D thick slice; qform only; subject id parsed from file name")
        yield r
        msk = w / "label_adult" / p.name
        if msk.exists():
            yield derived(data_dir, r, "mask", "brain", msk, "manual", "two experts, consensus")


@rule
def m_camri(data_dir, ds):
    yield from bids_anat(data_dir, ds, "mouse", raw(data_dir, ds))


@rule
def m_rest_awake(data_dir, ds):
    yield from bids_anat(data_dir, ds, "mouse", raw(data_dir, ds), notes="awake mouse")
    yield from meanrefs(data_dir, ds, "mouse", raw(data_dir, ds) / "derivatives" / "meanref",
                        notes="awake mouse")


@rule
def m_allen_ccf(data_dir, ds):
    for res in ("25", "50"):
        t = raw(data_dir, ds) / f"average_template_{res}.nrrd"
        if not t.exists():
            continue
        r = img(data_dir, ds, "mouse", f"CCFv3-{res}um", "STPT", t, template=True,
                notes="NRRD spacing in micrometres; histology autofluorescence, not MRI")
        yield r
        yield derived(data_dir, r, "labels", "CCFv3-2017", raw(data_dir, ds) / f"annotation_{res}.nrrd",
                      "manual", "expert-curated annotation")


@rule
def m_dorr2008(data_dir, ds):
    # NIfTI copies written by `cohort.py prepare` (ITK ConvertImage): the wrapper cannot
    # mix MINC with NIfTI inputs, and all mouse subjects are NIfTI.
    w = work(data_dir, ds)
    t = w / "male-female-mouse-atlas.nii.gz"
    r = img(data_dir, ds, "mouse", "Dorr2008", "T2w", t, template=True,
            notes="NIfTI converted from distributed MINC with ITK ConvertImage")
    yield r
    yield derived(data_dir, r, "labels", "Dorr62", w / "c57_fixed_labels_resized.nii.gz", "manual")


@rule
def m_tpl_mousein(data_dir, ds):
    root = raw(data_dir, ds)
    for res in ("1", "2"):
        r = None
        for c in ("UNIT1", "T1map"):
            f = root / f"tpl-MouseIn_res-{res}_{c}.nii.gz"
            if f.exists():
                rr = img(data_dir, ds, "mouse", f"MouseIn-res{res}", c, f, template=True,
                         notes="template_description res- spacings disagree with headers")
                yield rr
                r = r or rr
        if r:
            m = root / f"tpl-MouseIn_res-{res}_desc-brain_mask.nii.gz"
            if m.exists():
                yield derived(data_dir, r, "mask", "brain", m, "template-derived")
            d = root / f"tpl-MouseIn_res-{res}_atlas-CCFv3_desc-DC_dseg.nii.gz"
            if d.exists():
                yield derived(data_dir, r, "labels", "CCFv3-DC", d, "registration-derived")


# ================================================================= rat ======

def _participants(path):
    try:
        with open(path) as f:
            return {r["participant_id"].removeprefix("sub-"): r
                    for r in csv.DictReader(f, delimiter="\t")}
    except FileNotFoundError:
        return {}


def _rat_multisite(data_dir, ds):
    parts = _participants(raw(data_dir, ds) / "participants.tsv")
    keys = ("rat_strain", "MRI_vendor", "MRI_field_strength", "anat_sequence", "anat_contrast")
    for r in bids_anat(data_dir, ds, "rat", raw(data_dir, ds)):
        p = parts.get(r["subject"], {})
        site = p.get("dataset_id") or r["subject"][:-2]
        r["notes"] = f"site={site}; " + "; ".join(f"{k}={p[k]}" for k in keys if p.get(k))
        yield r
    for r in meanrefs(data_dir, ds, "rat", raw(data_dir, ds) / "derivatives" / "meanref"):
        p = parts.get(r["subject"], {})
        r["notes"] += f"; site={p.get('dataset_id') or r['subject'][:-2]}"
        yield r


@rule
def r_standardrat(data_dir, ds):
    yield from _rat_multisite(data_dir, ds)


@rule
def r_multirat(data_dir, ds):
    yield from _rat_multisite(data_dir, ds)


@rule
def r_camri(data_dir, ds):
    yield from bids_anat(data_dir, ds, "rat", raw(data_dir, ds))


@rule
def r_fischer344(data_dir, ds):
    w = work(data_dir, ds)
    t = one(w, "**/Fischer344_template*.nii*") or one(w, "**/*template*.nii*")
    if not t:
        return
    r = img(data_dir, ds, "rat", "Fischer344", "T2w", t, template=True,
            notes="Zenodo NIfTI: units=0, qform 0 / sform 1")
    yield r
    lab = one(w, "**/*labels*.nii*")
    if lab:
        yield derived(data_dir, r, "labels", "F344-71", lab, "manual", "71 structures drawn on template")
    m = one(w, "**/*brain_mask*.nii*") or one(w, "**/*mask*.nii*")
    if m:
        yield derived(data_dir, r, "mask", "brain", m, "template-derived")


@rule
def r_sigma(data_dir, ds):
    w = work(data_dir, ds)
    for state, pat_t, pat_m, pat_l in (
            ("in_vivo", "**/anatomy/SIGMA_InVivo_Anatomical_Brain_template.nii.gz",
             "**/anatomy/SIGMA_InVivo_Anatomical_Brain_mask.nii.gz",
             "**/InVivo_Atlas/SIGMA_InVivo_Anatomical_Brain_Atlas.nii.gz"),
            ("ex_vivo", "**/anatomy/SIGMA_ExVivo_Anatomical_Brain_template.nii.gz",
             "**/anatomy/SIGMA_ExVivo_Anatomical_Brain_mask.nii.gz",
             "**/ExVivo_Atlas/SIGMA_ExVivo_Anatomical_Brain_Atlas.nii.gz")):
        t = one(w, pat_t)
        if not t:
            continue
        r = img(data_dir, ds, "rat", f"SIGMA-{state}", "T2w" if state == "in_vivo" else "T2starw",
                t, template=True)
        yield r
        m = one(w, pat_m)
        if m:
            yield derived(data_dir, r, "mask", "brain", m, "template-derived")
        lab = one(w, pat_l)
        if lab:
            yield derived(data_dir, r, "labels", "SIGMA", lab, "registration-derived")
        tag = "InVivo" if state == "in_vivo" else "ExVivo"
        b0 = one(w, f"**/diffusion/SIGMA_{tag}_Diffusion_Brain_b0.nii.gz")
        if b0:
            yield img(data_dir, ds, "rat", f"SIGMA-{state}", "DWIb0mean", b0, template=True,
                      notes="SIGMA diffusion b0 template (template-level diffusion -> structural)")


@rule
def r_tpl_whs(data_dir, ds):
    root = raw(data_dir, ds)
    for res in ("1", "2"):
        t = root / f"tpl-WHS_res-{res}_T2star.nii.gz"
        if not t.exists():
            continue
        r = img(data_dir, ds, "rat", f"WHS-res{res}", "T2starw", t, template=True)
        yield r
        m = one(root, f"tpl-WHS_res-{res}_desc-brain_mask.nii.gz")
        if m:
            yield derived(data_dir, r, "mask", "brain", m, "template-derived")
        d = one(root, f"tpl-WHS_res-{res}_atlas-v3_dseg.nii.gz")
        if d:
            yield derived(data_dir, r, "labels", "WHSv3", d, "manual")


# ============================================================= macaque ======

@rule
def q_madi700(data_dir, ds):
    root = raw(data_dir, ds)
    for r in bids_anat(data_dir, ds, "macaque", root,
                       notes="qform_code=0, sform_code=2 (per research)"):
        yield r
        if r["contrast"] == "T1w":
            m = one(root / "derivatives" / "brain_extraction",
                    f"sub-{r['subject']}/anat/*desc-brain_mask.nii.gz")
            if m:
                yield derived(data_dir, r, "mask", "brain", m, "semi-manual",
                              "deepbet U-Net, then manually fixed")
    yield from meanrefs(data_dir, ds, "macaque", root / "derivatives" / "meanref")
    t = root / "derivatives" / "madi@700-template"
    t1 = t / "anat" / "madi@700_T1w.nii.gz"
    if t1.exists():
        r = img(data_dir, ds, "macaque", "madi700", "T1w", t1, template=True)
        yield r
        t2 = t / "anat" / "madi@700_T2w.nii.gz"
        if t2.exists():
            yield img(data_dir, ds, "macaque", "madi700", "T2w", t2, template=True)
        m = t / "segmentation" / "madi@700_desc-brain_mask.nii.gz"
        if m.exists():
            yield derived(data_dir, r, "mask", "brain", m, "template-derived")
        for a in ("D99", "INIA19"):
            f = t / "atlases" / f"madi@700_{a}.nii.gz"
            if f.exists():
                yield derived(data_dir, r, "labels", a, f, "registration-derived")


@rule
def q_mircen_macset(data_dir, ds):
    d = one(work(data_dir, ds), "**/mircen_macset/data")
    if not d:
        return
    for t in sorted(d.glob("MAC[0-9][0-9].nii.gz")):
        sub = t.name.split(".")[0]
        r = img(data_dir, ds, "macaque", sub, "T2w", t, notes="7T FSE; anisotropic")
        yield r
        # *_imghdr copies (cohort.py prepare): distributed label headers are axis-flipped
        # relative to the image although the voxels align.
        yield derived(data_dir, r, "labels", "macset17-sparse", d / f"{sub}_merged_imghdr.nii.gz",
                      "manual", "labels only on 15 sections; evaluate inside the "
                      "evaluated-sections mask; header copied from image (distributed header flipped)")
        yield derived(data_dir, r, "mask", "evaluated-sections",
                      d / f"{sub}_merged_mask_imghdr.nii.gz", "manual",
                      "section mask for scoring, NOT a brain mask; header copied from image")


@rule
def q_ds003989(data_dir, ds):
    yield from bids_anat(data_dir, ds, "macaque", raw(data_dir, ds),
                         notes="sphinx + head-post; identity orientation with PatientPosition HFS")
    yield from meanrefs(data_dir, ds, "macaque", raw(data_dir, ds) / "derivatives" / "meanref")


@rule
def q_ds004620(data_dir, ds):
    root = raw(data_dir, ds)
    for r in bids_anat(data_dir, ds, "macaque", root):
        yield r
        if "angio" in r["contrast"].lower() or "MRA" in r["contrast"] or "TOF" in r["contrast"]:
            m = one(root / "derivatives", f"**/sub-{r['subject']}*brain_mask.nii.gz")
            if m:
                yield derived(data_dir, r, "mask", "brain", m, "manual", "mask drawn on MRA")


@rule
def q_sbri(data_dir, ds):
    w = work(data_dir, ds)
    masks = {m.name.replace("_mask.nii.gz", ".nii.gz"): m
             for m in w.glob("brainmask_T1w_136macaques/data/site-sbri/**/sub-*_mask.nii.gz")}
    for r in bids_anat(data_dir, ds, "macaque", w / "sbri" / "site-sbri",
                       notes="strongly anisotropic voxels"):
        yield r
        m = masks.get(Path(r["path"]).name)
        if m:
            yield derived(data_dir, r, "mask", "brain", m, "silver",
                          "NHP-BrainExtraction U-Net (not manual)")
    yield from meanrefs(data_dir, ds, "macaque", raw(data_dir, ds) / "derivatives" / "meanref")


@rule
def q_nmt_v2(data_dir, ds):
    w = work(data_dir, ds)
    t = one(w, "**/NMT_v2.0_sym/NMT_v2.0_sym.nii.gz")
    if t:
        r = img(data_dir, ds, "macaque", "NMTv2.0sym", "T1w", t, template=True)
        yield r
        m = one(t.parent, "NMT_v2.0_sym_brainmask.nii.gz")
        if m:
            yield derived(data_dir, r, "mask", "brain", m, "template-derived")
        for name, pat in (("D99", "D99_atlas_in_NMT_v2.0_sym.nii.gz"),
                          ("CHARM", "CHARM_in_NMT_v2.0_sym.nii.gz")):
            f = one(t.parent, pat)
            if f:
                yield derived(data_dir, r, "labels", name, f, "template-derived")
    d99 = one(w, "**/D99_template.nii.gz")
    if d99:
        r = img(data_dir, ds, "macaque", "D99v2", "MTR", d99, template=True, in_vivo="ex_vivo")
        yield r
        lab = one(d99.parent, "D99_atlas_v2.0.nii.gz")
        if lab:
            yield derived(data_dir, r, "labels", "D99v2", lab, "manual", "MRI-histology based")


@rule
def q_inia19(data_dir, ds):
    w = work(data_dir, ds)
    t = one(w, "**/inia19-t1.nii*")
    if t:
        r = img(data_dir, ds, "macaque", "INIA19", "T1w", t, template=True)
        yield r
        m = one(t.parent, "inia19-brainmask.nii*")
        if m:
            yield derived(data_dir, r, "mask", "brain", m, "template-derived")
        lab = one(t.parent, "inia19-NeuroMaps.nii*")
        if lab:
            yield derived(data_dir, r, "labels", "NeuroMaps", lab, "template-derived")


@rule
def q_onprc18(data_dir, ds):
    w = work(data_dir, ds)
    for c, pat in (("T1w", "**/ONPRC18_T1W*.nii*"), ("T2w", "**/ONPRC18_T2W*.nii*")):
        t = one(w, pat)
        if t:
            yield img(data_dir, ds, "macaque", "ONPRC18", c, t, template=True)


# ============================================================ marmoset ======

@rule
def c_bminds_na216(data_dir, ds):
    root = raw(data_dir, ds)

    def fetched(p):  # annex pointer files are ~100 bytes until `datalad get`
        return p.exists() and p.stat().st_size > 4096

    note = "Brain/MINDS labels are ANTs-propagated: not used as ground truth"
    std = root / "standard_brain"
    for sub, c, f, lab in (("NA216", "T1w", "i_std_NA216/NA216_T1WI.nii.gz", "i_std_NA216/NA216_Label052.nii.gz"),
                           ("NA216", "T2w", "i_std_NA216/NA216_T2WI.nii.gz", None),
                           ("eNA91", "T2w", "e_std_NA91/eNA91_HRT2WI.nii.gz", "e_std_NA91/eNA91_Label052.nii.gz")):
        if fetched(std / f):
            r = img(data_dir, ds, "marmoset", sub, c, std / f, template=True, notes=note)
            yield r
            if lab and fetched(std / lab):
                yield derived(data_dir, r, "labels", "BMA2019-52", std / lab, "registration-derived")
    for c, d in (("T1w", "T1WI"), ("T2w", "T2WI")):
        for p in sorted((root / "invivo" / f"i_{d}").glob(f"{d}_*.nii.gz")):
            if fetched(p):
                sid = re.search(r"_(\d{3})\.nii", p.name)[1]
                yield img(data_dir, ds, "marmoset", f"i{sid}", c, p, session="invivo")
    for p in sorted((root / "exvivo" / "e_T2WI").glob("T2WI_ex*.nii.gz")):
        if fetched(p):
            m = re.search(r"_ex(\d{3})(?:_i(\d{3}))?\.nii", p.name)
            sub = f"i{m[2]}" if m[2] else f"ex{m[1]}"
            yield img(data_dir, ds, "marmoset", sub, "T2w", p, session="exvivo", in_vivo="ex_vivo",
                      notes=f"ex vivo id ex{m[1]}")
    # fMRI / DWI references (fetch.sh). Acquisition sessions relative to the T1WI/T2WI are
    # not documented, so they get their own session labels (never scored scanner_space).
    for r in meanrefs(data_dir, ds, "marmoset", root / "benchmark_meanref"):
        r["session"] = "fmri" if r["contrast"].startswith("BOLD") else "dwi"
        r["image_id"] = ":".join((ds, r["subject"], r["session"], r["contrast"]))
        yield r
