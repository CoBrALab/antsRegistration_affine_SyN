"""Generate registration pairs (pairs.tsv) from images.tsv.

Pair types
  template      subject image -> species template (affine + SyN)
  inter         subject <-> subject, same dataset, same contrast (affine + SyN)
  xcontrast     same subject + session, different contrast (rigid; scanner space is truth
                when the subject did not move between acquisitions)
  longitudinal  same subject, different session, same contrast (rigid/affine)
  vivo_exvivo   same animal in vivo -> ex vivo (affine + SyN, large deformation)
  tpl2tpl       template <-> template within a species
  header        images ITK cannot read as distributed (header-repair stress cases)

Evaluation (column `eval`) is chosen from what both sides carry:
  tre:<set>        landmarks on both sides (manual)
  dice:<set>       same label set on both sides, provenance manual/semi-manual
  sparse_dice:<s>  MIRCen sparse-section labels (score inside evaluated-sections mask)
  mask_dice        brain masks on both sides (weak; masks drive the metric too)
  scanner_space    xcontrast: the identity (scanner) mapping is the reference
  none             no independent ground truth: use inverse consistency, Jacobian
                   sanity and synthetic-warp recovery (see README)

Split: deterministic per (dataset, subject) hash, ~60% tune / 40% test. A pair is
`tune` only if all its subjects are tune; `test` only if all are test; mixed
inter-subject pairs are dropped. Templates do not count toward the split.

Tiers: `smoke` (a handful of pairs spanning species and pair types), `core`
(capped, deterministic sample per dataset and pair type) and `full` (everything).
"""
import csv
import hashlib
import re
from collections import defaultdict
from pathlib import Path

TRUSTED = {"manual", "semi-manual"}

# Species templates (image_id) used as fixed images. The first entry is the default;
# additional entries add more template pairs in the full tier.
TEMPLATES = {
    "human": ["h_icbm2009:MNI152NLin2009cAsym:T1w", "h_icbm2009:MNI152NLin2009bAsym:T1w"],
    "mouse": ["m_dorr2008:Dorr2008:T2w", "m_tpl_mousein:MouseIn-res1:UNIT1",
              "m_allen_ccf:CCFv3-25um:STPT"],
    "rat": ["r_fischer344:Fischer344:T2w", "r_sigma:SIGMA-in_vivo:T2w",
            "r_tpl_whs:WHS-res1:T2starw"],
    "macaque": ["q_nmt_v2:NMTv2.0sym:T1w", "q_madi700:madi700:T1w"],
    "marmoset": ["c_bminds_na216:NA216:T2w", "c_bminds_na216:NA216:T1w"],
}

# Multispectral template partners: template image_id -> {subject contrast: template image_id}
TEMPLATE_MULTISPECTRAL = {
    "h_icbm2009:MNI152NLin2009cAsym:T1w": {"T2w": "h_icbm2009:MNI152NLin2009cAsym:T2w",
                                          "PDw": "h_icbm2009:MNI152NLin2009cAsym:PDw"},
    "q_madi700:madi700:T1w": {"T2w": "q_madi700:madi700:T2w"},
    "c_bminds_na216:NA216:T2w": {"T1w": "c_bminds_na216:NA216:T1w"},
}

# Which subject contrast (regex on `contrast`) is primary for template/inter pairs,
# and which template contrast it should meet. Datasets not listed use the first image
# contrast in alphabetical order.
PRIMARY = {
    "h_afids_snsx": r"^T1w", "h_afids_lhscpd": r"^T1w", "h_mindboggle101": r"^T1w$",
    "h_ultracortex": r"^T1w", "h_cerebrum7t": r"^T1w", "h_ixi": r"^T1w$",
    "h_nimh_hv": r"^T1w_acq-MPRAGE", "h_exvivo100um": r"^FLASH25_res-500um",
    "m_neat": r"^T2w$", "m_ben_t2": r"^T2w", "m_rest_awake": r"^T2w", "m_camri": r"^T2w_acq-RARE",
    "r_standardrat": r"^T2w", "r_multirat": r"^T2w", "r_camri": r"^T2w_acq-RARE",
    "q_madi700": r"^T1w$", "q_mircen_macset": r"^T2w$", "q_ds003989": r"^T1w",
    "q_ds004620": r"^T1w", "q_sbri": r"^T1w", "c_bminds_na216": r"^T2w$",
}

# Template a dataset's subjects go to, when not simply TEMPLATES[species][0].
DATASET_TEMPLATES = {
    "q_mircen_macset": ["q_madi700:madi700:T2w", "q_nmt_v2:NMTv2.0sym:T1w"],  # fascicularis T2
    "m_neat": ["m_dorr2008:Dorr2008:T2w", "m_allen_ccf:CCFv3-25um:STPT"],
    "h_ultracortex": ["h_icbm2009:MNI152NLin2009bAsym:T1w", "h_icbm2009:MNI152NLin2009cAsym:T1w"],
    "h_afids_snsx": ["h_icbm2009:MNI152NLin2009cAsym:T1w", "h_icbm2009:MNI152NLin2009bAsym:T1w"],
    "h_exvivo100um": ["h_icbm2009:MNI152NLin2009bAsym:T1w"],

    # madi700 template was built from these 9 animals: circular, flagged in notes.
    "q_madi700": ["q_nmt_v2:NMTv2.0sym:T1w", "q_madi700:madi700:T1w"],
    "m_ben_t2": ["m_dorr2008:Dorr2008:T2w", "m_tpl_mousein:MouseIn-res1:UNIT1"],
    "r_standardrat": ["r_fischer344:Fischer344:T2w", "r_sigma:SIGMA-in_vivo:T2w"],
    "r_multirat": ["r_fischer344:Fischer344:T2w", "r_sigma:SIGMA-in_vivo:T2w"],
}

# Ex vivo subjects go to an ex vivo template where one exists.
EXVIVO_TEMPLATES = {"c_bminds_na216": ["c_bminds_na216:eNA91:T2w"]}

# Cross-contrast pairs allowed across sessions (contrasts were acquired in different
# sessions); scored `none`, never `scanner_space`.
XCONTRAST_ANY_SESSION = {"m_camri", "r_camri"}

CIRCULAR = {("q_madi700", "q_madi700:madi700:T1w"): "template built from these subjects",}

# Cross-contrast intra-subject pairs: (moving contrast regex, fixed contrast regex)
XCONTRAST = {
    "h_ixi": [(r"^T2w$", r"^T1w$"), (r"^PDw$", r"^T1w$")],
    "h_nimh_hv": [(r"^T2w_acq-CUBE$", r"^T1w_acq-MPRAGE$"), (r"^FLAIR_acq-3dCUBE$", r"^T1w_acq-MPRAGE$"),
                  (r"^FLAIR_acq-2dADNI2", r"^T1w_acq-MPRAGE$"), (r"^T2starw", r"^T1w_acq-MPRAGE$")],
    "h_cerebrum7t": [(r"^INV2$", r"^T1w$")],
    "h_exvivo100um": [(r"^FLASH25synth_res-500um$", r"^FLASH25_res-500um$")],
    "m_camri": [(r"^T2w_acq-EPI", r"^T2w_acq-RARE")],
    "r_camri": [(r"^T2w_acq-EPI", r"^T2w_acq-RARE")],
    "q_madi700": [(r"^T2w$", r"^T1w$")],
    "q_ds004620": [(r"^angio", r"^T1w")],
    "c_bminds_na216": [(r"^T1w$", r"^T2w$")],
}

# Multispectral subject partners for template pairs: dataset -> extra contrasts
MULTISPECTRAL = {"h_ixi": ["T2w", "PDw"], "q_madi700": ["T2w"], "c_bminds_na216": ["T1w"]}

TPL2TPL = [
    ("h_icbm2009:MNI152NLin2009bAsym:T1w", "h_icbm2009:MNI152NLin2009cAsym:T1w"),
    ("m_tpl_mousein:MouseIn-res1:UNIT1", "m_dorr2008:Dorr2008:T2w"),
    ("m_dorr2008:Dorr2008:T2w", "m_allen_ccf:CCFv3-25um:STPT"),
    ("r_sigma:SIGMA-in_vivo:T2w", "r_fischer344:Fischer344:T2w"),
    ("r_tpl_whs:WHS-res1:T2starw", "r_fischer344:Fischer344:T2w"),
    ("r_sigma:SIGMA-ex_vivo:T2starw", "r_tpl_whs:WHS-res1:T2starw"),
    ("q_madi700:madi700:T1w", "q_nmt_v2:NMTv2.0sym:T1w"),
    ("q_nmt_v2:D99v2:MTR", "q_nmt_v2:NMTv2.0sym:T1w"),
    ("c_bminds_na216:eNA91:T2w", "c_bminds_na216:NA216:T2w"),
]

# fMRI / diffusion -> structural: reference contrast prefix -> pair type, and per dataset
# the structural targets in preference order (first = core, rest = full tier).
REF_TYPES = {"BOLDmean": "func2struct", "DWIb0mean": "dwi2struct"}
REF_TARGETS = {
    "h_nimh_hv": [r"^T1w_acq-MPRAGE$", r"^T2w_acq-CUBE$"],
    "m_rest_awake": [r"^T2w"],
    "r_standardrat": [r"^T2w"], "r_multirat": [r"^T2w"],
    "q_madi700": [r"^T1w$", r"^T2w$"], "q_ds003989": [r"^T1w"], "q_sbri": [r"^T1w"],
    "c_bminds_na216": [r"^T2w$", r"^T1w$"],
}
# Template-level diffusion -> structural (templates in the same atlas space).
REF_TEMPLATE_PAIRS = [
    ("r_sigma:SIGMA-in_vivo:DWIb0mean", "r_sigma:SIGMA-in_vivo:T2w"),
    ("r_sigma:SIGMA-ex_vivo:DWIb0mean", "r_sigma:SIGMA-ex_vivo:T2starw"),
]

INTER_K = 2

CORE_CAP = {"template": 2, "inter": 2, "xcontrast": 1, "longitudinal": 1,
            "vivo_exvivo": 1, "tpl2tpl": 99, "header": 99,
            "func2struct": 2, "dwi2struct": 2}  # per dataset x type x split

PAIR_COLUMNS = ["pair_id", "tier", "split", "species", "dataset_id", "pair_type",
                "moving", "fixed", "moving_extra", "fixed_extra", "moving_mask", "fixed_mask",
                "eval", "moving_gt", "fixed_gt", "suggested_args", "moving_path", "fixed_path",
                "notes"]


def _h(*parts):
    return int(hashlib.sha1("|".join(parts).encode()).hexdigest(), 16)


def split_of(ds, subject):
    return "tune" if _h("split", ds, subject) % 10 < 6 else "test"


def load(data_dir):
    with open(Path(data_dir) / "images.tsv") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    images = {r["image_id"]: r for r in rows if r["role"] == "image"}
    derived = defaultdict(list)
    for r in rows:
        if r["role"] != "image" and r["belongs_to"]:
            derived[r["belongs_to"]].append(r)
    return images, derived


def _gt(derived, iid, role):
    return [d for d in derived.get(iid, []) if d["role"] == role]


def evaluate(derived, mov, fix, fix_is_template=False):
    """Pick the strongest available evaluation for a (moving, fixed) pair."""
    lm_m = {d["contrast"]: d for d in _gt(derived, mov, "landmarks")}
    lm_f = {d["contrast"]: d for d in _gt(derived, fix, "landmarks")}
    for k in sorted(lm_m.keys() & lm_f.keys()):
        return f"tre:{k}", lm_m[k]["path"], lm_f[k]["path"]
    lab_m = {d["contrast"]: d for d in _gt(derived, mov, "labels")
             if d["gt_provenance"] in TRUSTED}
    lab_f = {d["contrast"]: d for d in _gt(derived, fix, "labels")
             if d["gt_provenance"] in TRUSTED}
    shared = sorted(lab_m.keys() & lab_f.keys())
    if shared:  # all shared label sets (e.g. CEREBRUM's 8 manual regions), comma-joined
        kind = "sparse_dice" if any("sparse" in k for k in shared) else "dice"
        return (f"{kind}:{'+'.join(shared)}", ",".join(lab_m[k]["path"] for k in shared),
                ",".join(lab_f[k]["path"] for k in shared))
    if fix_is_template and (lm_m or lab_m):
        # Template-mediated: the template has no matching truth, but the subject does.
        # Score agreement of all same-split subjects' truth after warping each to this
        # template (landmark dispersion / pairwise label overlap in template space).
        if lm_m:
            k = sorted(lm_m)[0]
            return f"tmpl_tre:{k}", lm_m[k]["path"], ""
        ks = sorted(lab_m)
        return f"tmpl_dice:{'+'.join(ks)}", ",".join(lab_m[k]["path"] for k in ks), ""
    mk_m, mk_f = _mask(derived, mov), _mask(derived, fix)
    if mk_m and mk_f:
        return "mask_dice", mk_m, mk_f
    return "none", "", ""


def _frame_code(r):
    """Coordinate frame ITK uses: sform if sform_code > 0, else qform (NIfTI only)."""
    try:
        q, sf = int(r["qform_code"]), int(r["sform_code"])
    except (KeyError, ValueError):
        return None
    return sf if sf > 0 else q


def _box(r):
    import itertools
    import numpy as np
    sz = np.array([float(x) for x in r["size"].split("x")][:3])
    sp = np.array([float(x) for x in r["spacing"].split("x")][:3])
    o = np.array([float(x) for x in r["origin"].split("x")][:3])
    d = [float(x) for x in r["direction"].split("x")]
    n = int(round(len(d) ** 0.5))
    D = np.array(d).reshape(n, n)[:3, :3]
    pts = np.array([o + D @ (np.array(c) * (sz - 1) * sp) for c in itertools.product([0, 1], repeat=3)])
    return pts.min(0), pts.max(0)


# Datasets / targets with non-standard bulk axis orientations in their distributed headers
# (see README "Known issues, as distributed"), requiring --far (antsAI full-sphere search)
# whenever paired across orientation conventions:
#   - m_allen_ccf: NRRD in PIR axis order with identity direction matrix
#   - m_ben_t2: 2D coronal slices with AP/IS axes swapped relative to RAS mouse templates
#   - q_ds003989: T1w acquired in sphinx position with HFS identity header (differs from NMTv2 & BOLD)
#   - q_ds004620: T1w has sform_code=0 (180-deg inverted vs NMTv2 and vs same-session TOF-MRA angio)
def _needs_far(ptype, m, f):
    mds, fds = m["dataset_id"], f["dataset_id"]
    if "m_allen_ccf" in (mds, fds) and mds != fds:
        return True
    if "m_ben_t2" in (mds, fds) and mds != fds:
        return True
    if "q_ds003989" in (mds, fds) and ptype in ("template", "func2struct"):
        return True
    return "q_ds004620" in (mds, fds) and ptype in ("template", "xcontrast")
# Images whose scanner-frame geometry is in doubt (checked by hand; see README).
SUSPECT_FRAME = {
    # Only MADI T2w stored with qform/sform code 1 (others: code 2), x axis opposite to the
    # same animal's T1w on an identical grid, yet voxel data match neither as stored nor
    # mirrored (edge correlation 0.25/0.27 vs ~0.49 for m01/m05): acquired differently.
    "q_madi700:m03:T2w": "MADI m03 T2w header frame in doubt",
}


def shared_frame(m, f):
    """(ok, reason): can the scanner-space identity serve as a reference for m -> f?
    Requires the same NIfTI frame code and physical boxes overlapping by >= 50% of the
    smaller box."""
    import numpy as np
    for r in (m, f):
        if r["image_id"] in SUSPECT_FRAME:
            return False, SUSPECT_FRAME[r["image_id"]]
    cm, cf = _frame_code(m), _frame_code(f)
    if cm is not None and cf is not None and cm != cf:
        return False, f"headers use different frames (frame codes {cm} vs {cf})"
    (a0, a1), (b0, b1) = _box(m), _box(f)
    inter = np.clip(np.minimum(a1, b1) - np.maximum(a0, b0), 0, None).prod()
    small = min(np.prod(np.maximum(a1 - a0, 1e-9)), np.prod(np.maximum(b1 - b0, 1e-9)))
    if inter / small < 0.5:
        return False, f"images barely overlap in physical space ({inter / small:.0%})"
    return True, ""


def _strength(ev):
    """Lower is stronger evidence."""
    return {"tre": 0, "dice": 0, "sparse_dice": 1, "tmpl_tre": 1, "tmpl_dice": 1,
            "mask_dice": 2, "scanner_space": 2, "none": 3}[ev.split(":")[0]]


def _trusted_gt(derived, iid):
    return any(d["role"] in ("labels", "landmarks") and d["gt_provenance"] in TRUSTED
               for d in derived.get(iid, []))


def _mask(derived, iid):
    for d in _gt(derived, iid, "mask"):
        if d["contrast"] == "brain":
            return d["path"]
    return ""


def build(data_dir, bench_dir):
    images, derived = load(data_dir)
    readable = {k: v for k, v in images.items() if v.get("itk_readable") == "yes"}
    by_ds = defaultdict(list)
    for r in readable.values():
        if r["is_template"] == "no":
            by_ds[r["dataset_id"]].append(r)

    pairs = []

    def add(ptype, mov, fix, split, notes="", args="", mextra="", fextra=""):
        m, f = readable[mov], readable[fix]
        ev, mgt, fgt = evaluate(
            derived, mov, fix,
            fix_is_template=(f["is_template"] == "yes" and ptype != "tpl2tpl"),
        )
        same_session = m["subject"] == f["subject"] and m["session"] == f["session"]
        frame_ok, frame_why = shared_frame(m, f)
        if ptype in ("xcontrast", "func2struct", "dwi2struct") and ev in ("none", "mask_dice") \
                and same_session:
            if frame_ok:
                ev = "scanner_space"
            else:
                ev = "none"
                notes = "; ".join(x for x in (notes, f"no scanner-space reference: {frame_why}") if x)
        if ptype in ("func2struct", "dwi2struct"):
            if m["is_template"] == "no":
                notes = "; ".join(x for x in (notes, "scanner space approximate: subject motion between "
                                              "acquisitions and EPI distortion" if same_session
                                              else "different/unknown session: no scanner-space reference") if x)
            args = args or "--linear-type rigid --skip-nonlinear"
        mm, fm = _mask(derived, mov), _mask(derived, fix)
        if ptype in ("inter", "template", "tpl2tpl") and all(
                m[k] == f[k] for k in ("size", "spacing", "origin", "direction")):
            notes = "; ".join(x for x in (notes, "identical grid: possibly pre-aligned, "
                                          "compare against the identity baseline") if x)
        if ptype == "xcontrast" and not same_session:
            notes = "; ".join(x for x in (notes, "different sessions: scanner space is not a reference") if x)
            args = args or "--linear-type rigid --skip-nonlinear"
        far = _needs_far(ptype, m, f)
        if not args:
            if ptype == "xcontrast":
                args = "--linear-type rigid --skip-nonlinear" + ("" if far else " --close")
            elif ptype == "longitudinal":
                args = "--linear-type rigid --skip-nonlinear"
        if far and "--far" not in args:
            args = f"{args} --far".strip()
        pairs.append({
            "pair_type": ptype, "species": m["species"], "dataset_id": m["dataset_id"],
            "moving": mov, "fixed": fix, "moving_extra": mextra, "fixed_extra": fextra,
            "moving_mask": mm, "fixed_mask": fm, "eval": ev, "moving_gt": mgt, "fixed_gt": fgt,
            "suggested_args": args, "split": split, "moving_path": m["path"],
            "fixed_path": f["path"], "notes": notes})

    for ds, recs in sorted(by_ds.items()):
        prim_re = re.compile(PRIMARY.get(ds, r"."))
        # One primary image per (subject, session): first match in sorted contrast order.
        prim = {}
        for r in sorted(recs, key=lambda r: (r["subject"], r["session"], r["contrast"])):
            if prim_re.search(r["contrast"]) and r["contrast"].split("_")[0] not in REF_TYPES:
                prim.setdefault((r["subject"], r["session"]), r)
        species = recs[0]["species"]
        # --- template
        tpls_default = DATASET_TEMPLATES.get(ds, TEMPLATES.get(species, [])[:1])
        for (sub, ses), r in sorted(prim.items()):
            tpls = EXVIVO_TEMPLATES.get(ds, tpls_default) if r["in_vivo"] == "ex_vivo" else tpls_default
            for t in tpls:
                if t not in readable:
                    continue
                mextra = fextra = ""
                ms = TEMPLATE_MULTISPECTRAL.get(t, {})
                extras = [(c, ms[c]) for c in MULTISPECTRAL.get(ds, []) if c in ms]
                pairs_m, pairs_f = [], []
                for c, tc in extras:
                    sid = f"{ds}:{sub}:{ses}:{c}".replace("::", ":")
                    if sid in readable and tc in readable:
                        pairs_m.append(sid)
                        pairs_f.append(tc)
                mextra, fextra = ",".join(pairs_m), ",".join(pairs_f)
                note = "; ".join(x for x in (
                    "cross-modality" if readable[t]["contrast"] in ("STPT", "MTR") else "",
                    CIRCULAR.get((ds, t), "")) if x)
                add("template", r["image_id"], t, split_of(ds, sub), mextra=mextra, fextra=fextra,
                    notes=note)
        # --- inter-subject (one image per subject: earliest session)
        # One image per (subject, in vivo state): earliest session.
        first = {}
        for (sub, ses), r in sorted(prim.items()):
            first.setdefault((sub, r["in_vivo"]), r)
        # Ring design within each (split, contrast, in_vivo) group: every subject is
        # moving once against each of its next INTER_K neighbours in hash order.
        groups = defaultdict(list)
        for key, r in first.items():
            s = key[0]
            groups[(split_of(ds, s), r["contrast"], r["in_vivo"], "all")].append(key)
            if _trusted_gt(derived, r["image_id"]):
                groups[(split_of(ds, s), r["contrast"], r["in_vivo"], "gt")].append(key)
        done = set()
        for (sp, con, viv, kind), subs in sorted(groups.items()):
            if kind == "gt" and len(subs) == len(groups[(sp, con, viv, "all")]):
                continue  # every subject has ground truth: the "all" ring covers it
            subs.sort(key=lambda k: _h("order", ds, k[0], k[1]))
            n = len(subs)
            for i, a in enumerate(subs):
                for k in range(1, min(INTER_K, n - 1) + 1):
                    b = subs[(i + k) % n]
                    if (a, b) in done or (b, a) in done:
                        continue
                    done.add((a, b))
                    add("inter", first[a]["image_id"], first[b]["image_id"], sp)
        # --- cross-contrast
        bykey = defaultdict(list)
        for r in recs:
            bykey[(r["subject"], "" if ds in XCONTRAST_ANY_SESSION else r["session"])].append(r)
        for (sub, ses), rs in sorted(bykey.items()):
            for mre, fre in XCONTRAST.get(ds, []):
                mv = [r for r in rs if re.search(mre, r["contrast"])]
                fx = [r for r in rs if re.search(fre, r["contrast"])]
                if mv and fx:
                    add("xcontrast", mv[0]["image_id"], fx[0]["image_id"], split_of(ds, sub))
        # --- longitudinal and in vivo -> ex vivo (same subject, different session)
        bysub = defaultdict(list)
        for (sub, ses), r in prim.items():
            bysub[sub].append(r)
        for sub, rs in sorted(bysub.items()):
            rs = sorted(rs, key=lambda r: r["session"])
            for a, b in zip(rs, rs[1:]):
                if a["in_vivo"] == b["in_vivo"]:
                    add("longitudinal", b["image_id"], a["image_id"], split_of(ds, sub))
        if ds == "c_bminds_na216":
            for sub in sorted({r["subject"] for r in recs}):
                iv = [r for r in recs if r["subject"] == sub and r["session"] == "invivo"
                      and r["contrast"] == "T2w"]
                ev = [r for r in recs if r["subject"] == sub and r["session"] == "exvivo"]
                if iv and ev:
                    add("vivo_exvivo", iv[0]["image_id"], ev[0]["image_id"], split_of(ds, sub))

    # --- fMRI / diffusion reference -> structural, same subject
    for ds, recs in sorted(by_ds.items()):
        targets = [re.compile(x) for x in REF_TARGETS.get(ds, [])]
        for r in sorted(recs, key=lambda r: r["image_id"]):
            ptype = REF_TYPES.get(r["contrast"].split("_")[0])
            if not ptype:
                continue
            anat = [a for a in recs if a["subject"] == r["subject"]
                    and a["contrast"].split("_")[0] not in REF_TYPES and a["in_vivo"] == r["in_vivo"]]
            for rank, t in enumerate(targets):
                cands = sorted((a for a in anat if t.search(a["contrast"])),
                               key=lambda a: (a["session"] != r["session"], a["session"], a["contrast"]))
                if cands:
                    add(ptype, r["image_id"], cands[0]["image_id"], split_of(ds, r["subject"]),
                        notes="" if rank == 0 else "secondary structural target")
    for mov, fix in REF_TEMPLATE_PAIRS:
        if mov in readable and fix in readable:
            add("dwi2struct", mov, fix, "tune", notes="template level: both in SIGMA space, identity "
                "is the reference")

    for mov, fix in TPL2TPL:
        if mov in readable and fix in readable:
            add("tpl2tpl", mov, fix, "tune",
                notes="cross-modality" if "STPT" in fix or "MTR" in mov else "")

    # Header stress cases: unreadable as distributed.
    hdr = [r for r in images.values() if r.get("itk_readable") != "yes"]
    header_rows = []
    for r in sorted(hdr, key=lambda r: r["image_id"]):
        header_rows.append({
            "pair_type": "header", "species": r["species"], "dataset_id": r["dataset_id"],
            "moving": r["image_id"], "fixed": "", "eval": "none", "split": "stress",
            "moving_path": r["path"], "notes": "ITK cannot read header as distributed"})

    # Demote singleton template-mediated groups: aggregate() requires >= 2 subjects in the same
    # (metric, fixed_template, eval, split) group to compute pairwise overlap or LOO dispersion.
    tmpl_counts = defaultdict(int)
    for p in pairs:
        kind = p["eval"].split(":")[0]
        if kind in ("tmpl_dice", "tmpl_tre"):
            tmpl_counts[(kind, p["fixed"], p["eval"], p["split"])] += 1
    for p in pairs:
        kind = p["eval"].split(":")[0]
        if kind in ("tmpl_dice", "tmpl_tre") and tmpl_counts[(kind, p["fixed"], p["eval"], p["split"])] < 2:
            if p["moving_mask"] and p["fixed_mask"]:
                p["eval"], p["moving_gt"], p["fixed_gt"] = "mask_dice", p["moving_mask"], p["fixed_mask"]
            else:
                p["eval"], p["moving_gt"], p["fixed_gt"] = "none", "", ""

    # ---- tiers
    rank = defaultdict(list)
    for p in pairs:
        rank[(p["dataset_id"], p["pair_type"], p["split"])].append(p)
    for key, ps in rank.items():
        ps.sort(key=lambda p: (_strength(p["eval"]), "secondary" in p["notes"],
                               _h("tier", p["moving"], p["fixed"])))
        cap = CORE_CAP[key[1]]
        for i, p in enumerate(ps):
            p["tier"] = "core" if i < cap else "full"
    # smoke: per species x pair_type, the best-ranked tune pair
    seen = set()
    for p in sorted(pairs, key=lambda p: (_strength(p["eval"]), _h("smoke", p["moving"], p["fixed"]))):
        k = (p["species"], p["pair_type"])
        if p["tier"] == "core" and p["split"] == "tune" and k not in seen:
            p["tier"] = "smoke"
            seen.add(k)
    for r in header_rows:
        r["tier"] = "core"

    allp = pairs + header_rows
    allp.sort(key=lambda p: ({"smoke": 0, "core": 1, "full": 2}[p["tier"]], p["species"],
                             p["dataset_id"], p["pair_type"], p["moving"], p.get("fixed", "")))
    for i, p in enumerate(allp, 1):
        p["pair_id"] = f"P{i:05d}"
    out = Path(data_dir) / "pairs.tsv"
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, PAIR_COLUMNS, delimiter="\t", restval="", extrasaction="ignore",
                           lineterminator="\n")
        w.writeheader()
        w.writerows(allp)
    summary(allp, Path(bench_dir) / "pairs_summary.tsv")
    print(f"[pairs] wrote {out} ({len(allp)} pairs)")


def summary(pairs, out):
    c = defaultdict(int)
    for p in pairs:
        c[(p["species"], p["dataset_id"], p["pair_type"], p["tier"], p["eval"].split(":")[0])] += 1
    with open(out, "w") as f:
        f.write("species\tdataset_id\tpair_type\ttier\teval\tn\n")
        for k in sorted(c):
            f.write("\t".join(k) + f"\t{c[k]}\n")
