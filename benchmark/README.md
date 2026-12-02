# Registration optimization cohort

This is a multi-species, multi-contrast set of public brain MRI for tuning and
testing `antsRegistration_affine_SyN.sh`. It covers subject→template and
subject↔subject alignment. Where possible, each task is scored against ground
truth that **does not come from a registration pipeline**.

The repository holds only the recipe: the catalog, the fetch scripts, the
manifest rules and a snapshot of the resulting manifest. Image data is
downloaded to a data directory outside the repo. That directory defaults to
`$ANTSREG_BENCH_DIR`, and falls back to `~/data/antsreg-benchmark`.

```
benchmark/
  README.md            this document
  datasets.tsv         catalog: every candidate dataset, all tiers, licence as stated, GT provenance
  subjects.tsv         THE COHORT: <=10 chosen subjects per dataset, with split and reason
  fetch.sh             downloads only those subjects (idempotent, resumable, checksummed)
  tools/fetch_helpers.py  Zenodo/Dataverse/URL downloads with checksum + PROVENANCE.tsv
  tools/cohort.py      prepare (unpack) -> manifest (images.tsv) -> pairs (pairs.tsv)
  tools/rules.py       per-dataset file -> record rules (what is an image / mask / label / landmark)
  tools/pairing.py     pair generation, evaluation choice, tune/test split, tiers
  tools/run_benchmark.py   bidirectional runner, multi-metric scorer, landscape QC montages
  tools/plot_benchmark.py  aggregate comparison & single-run metric dashboards
  tools/select_subjects.py  how subjects.tsv was chosen (maintainer step)
  manifest/            snapshot of images.tsv + pairs.tsv as built (relative paths)
  pairs_summary.tsv    counts per species x dataset x pair type x tier x evaluation
```

## Quick start

```bash
benchmark/fetch.sh core                    # ~17 GB kept (+~3 GB unpacked); or name dataset ids
export PATH=/opt/ANTs/bin:$PATH            # PrintHeader is used to record ITK geometry
benchmark/tools/cohort.py prepare          # unpack archives into DATA_DIR/work/
benchmark/tools/cohort.py manifest         # DATA_DIR/images.tsv
benchmark/tools/cohort.py pairs            # DATA_DIR/pairs.tsv + benchmark/pairs_summary.tsv

# Run bidirectional (A->B and B->A) baseline & wrapper benchmarks and generate comparison plots:
uv run benchmark/tools/run_benchmark.py --label smoke-synscript-tune --tier smoke --split tune --direction both --method syn-script --jobs 4 --threads 8
uv run benchmark/tools/run_benchmark.py --label smoke-wrapper-tune --tier smoke --split tune --direction both --method wrapper --compare smoke-synscript-tune --jobs 4 --threads 8
```

**Requirements:**
- `aws` CLI (anonymous S3), `curl`, `git`
- `uv`: `cohort.py` is a PEP 723 script that pulls in nibabel
- ANTs `PrintHeader`
- `datalad` with `git-annex`, for the marmoset subset only (`uv tool install git-annex`)

IXI and Mindboggle ship as one archive per contrast or cohort, so `fetch.sh` downloads
the whole archive (about 12 GB and 2.5 GB), extracts the chosen subjects and then
deletes it. Peak disk use is therefore higher than the final footprint.

Every fetched dataset directory holds a `PROVENANCE.tsv` with the source,
snapshot or version, checksum, licence and retrieval date. It also holds a
`.fetched` stamp. Git-sourced datasets also record the commit in `COMMIT`.

## Design

### What the cohort has to cover

The wrapper derives its pyramids from voxel size and FOV, initializes in
several ways, uses masks, supports multispectral input, and runs
rigid/similarity/affine + SyN. The cohort covers each of these:

| Axis | How it is covered |
|---|---|
| **Voxel size and FOV** | 25 µm mouse templates up to 1 mm human. Ex vivo human at 200 µm and 500 µm. 9.4 T human at 0.6 mm. 0.27 mm marmoset. |
| **Anisotropy** | Thick-slice 2D data: rat T2 at 0.2×0.2×1.1 mm (StandardRat), mouse at 0.1×0.1×0.4 mm (BEN), human 2D FLAIR with 5 mm slices (NIMH), macaque at 0.6×1.2×0.6 mm (SBRI). |
| **Contrast** | T1w (MPRAGE, MP2RAGE UNI/INV), T2w (RARE, FSE, CUBE), PDw, FLAIR (2D/3D), T2*w, TOF-MRA, FA/MD, synthesized FLASH, STPT histology (Allen CCF), MTR (D99). |
| **In vivo vs ex vivo** | Ex vivo human, mouse (NeAt) and marmoset (eNA91). Same-animal in vivo→ex vivo pairs for marmoset. |
| **Initialization and headers** | Sphinx-positioned macaques with head-posts. Oblique sforms. qform_code 0 or sform_code 0. NRRD in micrometres. MINC. Headers ITK refuses (pair type `header`). |
| **Masks** | Manual masks (BEN mouse, NeAt, ds004620 MRA), semi-manual (MADI@700), silver U-Net masks (SBRI), template masks. |
| **Multispectral** | IXI T1+T2+PD → MNI T1+T2+PD. MADI@700 T1+T2 → madi@700 template. Marmoset T2+T1 → NA216. |
| **Pair types** | `template`, `inter`, `xcontrast` (rigid), `longitudinal`, `vivo_exvivo`, `tpl2tpl`, `func2struct`, `dwi2struct`, `header`. |
| **fMRI and diffusion → structural** | BOLD temporal mean or DWI b0 mean → the same subject's T1w/T2w: human (NIMH), mouse (awake rest), rat (StandardRat, MultiRat), macaque (ds003989, SBRI BOLD; MADI DWI), marmoset (Brain/MINDS). Rat SIGMA b0 → anatomical template. |

### Ground-truth policy

A benchmark scored with labels that were themselves produced by ANTs or another
registration tool would mostly reward agreeing with that tool. The rules are:

- `images.tsv` records `gt_provenance` for every label, mask and landmark
  file: `manual`, `semi-manual`, `silver`, `automated`, `registration-derived`,
  `template-derived` or `unverified`.
- `pairs.tsv` scores a pair by Dice or TRE **only** when both sides carry
  ground truth that is `manual` or `semi-manual`.
- Otherwise the pair falls back to `mask_dice` (weak), `scanner_space` (for
  same-session cross-contrast pairs) or `none`.
- Registration-derived labels stay in the manifest, but nothing is scored
  with them. These come from Brain/MINDS, SIGMA, the madi@700 D99/INIA19,
  MouseIn's CCF and the Mindboggle aseg.

| `eval` | Meaning | Sources |
|---|---|---|
| `tre:AFIDs` | 32 anatomical fiducials, several raters (inter-rater spread gives the error floor) | AFIDs SNSX 7T, AFIDs LHSCPD, MNI 2009b/c template fiducials |
| `dice:DKT31` | Manually edited cortical labels. Score cortex only. | Mindboggle-101 |
| `dice:GMWM` | Manual GM/WM segmentation by two neuroradiologists, 12 images | UltraCortex 9.4T |
| `dice:manual-BGA+…` | Manual masks of 8 regions. All shared sets are listed, `+`-joined in `eval` and comma-joined in `*_gt`. | CEREBRUM-7T |
| `dice:NeAt35` | 35 manually labelled structures, 10 in vivo + 10 ex vivo mice | MRM NeAt |
| `sparse_dice:macset17-sparse` | Manual labels on 15 sections per scan. Score only inside the fixed image's `evaluated-sections` mask. | MIRCen macaque |
| `tmpl_dice:<set>` / `tmpl_tre:<set>` | Template pairs where only the subject has truth. Warp every same-split subject's labels or landmarks to the template and score their agreement there: pairwise label overlap, or landmark dispersion. `moving_gt` holds the subject's file. | NeAt, Mindboggle, UltraCortex, CEREBRUM, MIRCen |
| `mask_dice` | Brain masks on both sides. Weak, because masks also drive the metric when passed to the wrapper. | BEN mouse, MADI@700, SBRI, UltraCortex, templates |
| `scanner_space` | Same-session cross-contrast. The scanner-space identity is the reference. | IXI, NIMH, MADI, ds004620, marmoset, CEREBRUM, ex vivo human |
| `none` | No independent ground truth. This includes the CAMRI EPI→RARE pairs: the two contrasts were acquired in different BIDS sessions, so scanner space is not a reference. | StandardRat, MultiRat, CAMRI, ds003989, Brain/MINDS |

**Landmark and label conventions for scorers:**
- `.fcsv` files (AFIDs) are 3D Slicer markups in **RAS** (`CoordinateSystem = 0`).
  ANTs and ITK work in **LPS**: negate x and y before using
  `antsApplyTransformsToPoints`.
- Point transforms run in the opposite direction to image transforms. To map
  fixed-space landmarks into moving space, pass the transforms exactly as for
  warping the moving image (`-t 1Warp -t 0GenericAffine`). To map moving
  landmarks into fixed space, use the inverse (`-t [0GenericAffine,1]
  -t 1InverseWarp`).
- Then compute TRE in mm between the transformed points and the points on the
  other side.
- MIRCen labels and section masks are distributed with a header whose three
  axes are flipped relative to their image, although the voxels align.
  `prepare` writes `*_imghdr.nii.gz` copies with the image geometry, and the
  manifest points at those. This is the only ground-truth file whose header is
  changed; images are never modified.

**Pairs with `eval=none`** are still useful for robustness: convergence,
failure rate, runtime, and Jacobian determinant sanity (fraction of voxels
with det≤0). `tools/run_benchmark.py` and `tools/plot_benchmark.py` also
compute label-free bidirectional consistency, multi-metric similarity, and
visual QC outputs across **every** pair:
- **Bidirectional evaluation & inverse consistency (`--direction both`, default).**
  Every pair `Pxxxxx` (`A → B`, `direction=fwd`) is also run in reverse as
  `Pxxxxx_rev` (`B → A`, `direction=rev`), testing asymmetric fixed-space
  virtual-domain and affine effects. Deterministic foreground point sets are
  mapped through $T_{A\to B}$ and $T_{B\to A}^{-1}$ to report `inv_cons_mm`
  (mean inverse-consistency discrepancy in physical `mm`, normalized for `µm`
  NRRD headers).
- **Complementary foreground similarity metrics (with `*_identity` baselines).**
  Every registration reports 4 metrics inside the fixed foreground mask:
  `nmi` (64-bin Normalized Mutual Information), `ncc` ($5^3$ local neighborhood
  cross-correlation magnitude $|r|$), `ngf` (3D Normalized Gradient Fields
  $\cos^2\theta$), and `grad_cc` (Pearson correlation of physical-space 3D
  Gaussian gradient magnitudes $|\nabla I|$).
- **Landscape visual QC montages & comparison dashboards.** Each run writes
  per-pair 3-plane slice overlays (`<pair_id>/qc_slices.png`), `~16:9`
  landscape contact sheets (`montage.png`, `montage_<species>.png`),
  `metrics_summary.png`, and (when `--compare <baseline>` is given)
  `comparison.png` + `comparison_vs_<baseline>.tsv`.
- **Synthetic-warp recovery.** Apply a known random affine plus smooth
  deformation to an image, then score how well it is recovered.

**Rat and marmoset lack per-subject manual ground truth.**
None of the open rat datasets released one; the CAMRI rat authors drew manual
masks but did not publish them. Labelled rat templates (Fischer344, WHS) exist,
but per-subject rat evaluation has to rely on the label-free methods above
until someone annotates a subset.

### fMRI and diffusion → structural

The moving image is a 3D reference made from the 4D series by `tools/meanref.py`:
- **BOLD:** the temporal mean of all volumes, with **no motion correction**.
- **Diffusion:** the mean of the b≤50 volumes.

`fetch.sh` downloads one run per cohort subject, writes the reference to
`raw/<dataset>/derivatives/meanref/`, and deletes the 4D series. For the
marmoset the folder is `raw/c_bminds_na216/benchmark_meanref/`. Each reference
keeps the 4D file's header unchanged, so header quirks carry over.

The fixed image is the same subject's structural scan, preferring the same
session. The first target is in `core`; a second contrast is a secondary
target in `full`:

| Dataset | Moving | Fixed (first, second) |
|---|---|---|
| `h_nimh_hv` | BOLD echo 2 (TE 34 ms) mean; DWI b0 mean (`dir-unflipped`) | T1w MPRAGE; T2w CUBE |
| `m_rest_awake` | awake rest BOLD mean | FLASH T2w |
| `r_standardrat`, `r_multirat` | rest BOLD mean | T2w |
| `q_madi700` | DWI b0 mean | T1w; T2w |
| `q_ds003989` | rest BOLD mean | T1w, from a different session |
| `q_sbri` | rest BOLD mean (only 3 animals have BOLD) | T1w |
| `c_bminds_na216` | anesthetized rest BOLD mean; DWI b0 mean (5 added animals) | in vivo T2w; T1w |
| `r_sigma` | in vivo and ex vivo diffusion b0 templates | matching anatomical template |

**Evaluation:**
- **Same session:** the scanner-space mapping is used as an approximate
  reference (`scanner_space`). Subject motion between acquisitions and EPI
  susceptibility distortion mean the true mapping is not the identity. Read
  this score as a sanity bound, not as truth.
- **Different or undocumented session:** `none`. This applies to ds003989 and
  the marmoset. Score with label-free measures: boundary or edge alignment
  (for example the GM/WM boundary of the structural scan), mutual information
  after resampling, or inverse consistency.
- **SIGMA template pairs:** both templates live in SIGMA space, so the identity
  is the reference.

**Suggested arguments:** `--linear-type rigid --skip-nonlinear`. To test
whether the nonlinear stage can absorb distortion, run the same pairs without
`--skip-nonlinear`. That can only be judged with the label-free measures above.

**Not covered:**
- Per-subject rodent diffusion. No open rodent dataset with both DWI and
  anatomical scans was found that fetches without a portal; Rahman (FRDR)
  needs Globus.
- Field-map or reverse-phase distortion correction. NIMH, ds003989 and MADI do
  ship field maps or reverse-PE scans, but these are not fetched.

### Cohort size and subject choice

`subjects.tsv` caps every dataset at **10 subjects** (198 in total including the extras below). The
exception is MRM NeAt, which keeps all 10 in vivo and 10 ex vivo mice because
every one of them has manual labels and the set is small on disk. For the
fMRI/diffusion pairs, `FUNC_DWI_EXTRA` adds 5 Brain/MINDS animals that have both
rest fMRI and DWI, plus the 2 further SBRI animals that have BOLD.
`tools/select_subjects.py` chooses deterministically:
1. Subjects with manual or semi-manual labels or landmarks come first.
2. The rest is filled round-robin over a stratum: scanner site (IXI,
   StandardRat), contrast × sequence regime (MultiRat, with T1-weighted regimes
   taken first), or slice regime (CAMRI).
3. The split is kept at about 6 tune and 4 test.
4. Two StandardRat slots go to header-unreadable scans.

**Required per subject:**
- IXI: T1, T2 and PD.
- NIMH: T1, T2 and FLAIR.
- BEN mouse: at least 2 sessions. Only files named `mouse<N>` are trusted as a
  mouse ID. Truncated `polyic…` names carry no documented ID, so each is its own
  one-off scan.
- Marmoset: in vivo plus ex vivo, or T1 plus T2.

The full manifest was built once over every downloaded subject, then reduced.
Re-run `cohort.py --all-subjects manifest` followed by `cohort.py select` only
when you deliberately want a different cohort. That changes the split and the
pair ids.

**Current numbers:**
- 198 subjects, 722 manifest rows, 963 pairs.
- By tier: smoke 32, core 193, full 738.
- fMRI/diffusion → structural: 58 func2struct and 47 dwi2struct pairs, 39 of them in smoke+core.
- `core` in the README means `smoke` plus `core`.

### Split and tiers

- **Split:** a hash of (dataset, subject) assigns `tune` (~60%) or `test`
  (~40%). Inter-subject pairs never mix splits. Templates are always available
  as fixed images. **Tune parameters on `tune` only**, and look at `test` once
  per candidate change.
- **Tiers are nested:**
  - `smoke`: the best-evidence tune pair for each species × pair type. Run it
    after every edit.
  - `core`: `smoke` plus at most 2 template, 2 inter and 1 each of the other
    pair types per dataset × split, preferring the strongest ground truth. This
    is the tuning set.
  - `full`: everything.
- Inter-subject pairs use a ring design: each subject is the moving image
  against its next two neighbours in hash order. A second ring runs over just
  the subjects that have ground truth.
- `suggested_args` holds a starting point per pair type:
  - `xcontrast`: `--linear-type rigid --skip-nonlinear --close` (or `--far` when headers lack a shared scanner frame, e.g. `q_ds004620`)
  - `longitudinal`, `func2struct`, `dwi2struct`: `--linear-type rigid --skip-nonlinear` (`+ --far` when structural header is sphinx-misoriented, e.g. `q_ds003989`)
  - pairs crossing bulk-orientation conventions (`m_allen_ccf` PIR NRRD, `m_ben_t2` 2D coronal qform, `q_ds003989` sphinx T1w, `q_ds004620` `sform_code=0` T1w): `--far`
  - every other type: wrapper defaults

  Add `--moving-mask` / `--fixed-mask` from the `*_mask` columns to test the
  masked paths.

### Always report the identity baseline

Some datasets put every subject on an identical voxel grid. `pairs.tsv` flags
these pairs in `notes` ("identical grid"): NeAt, MIRCen, Brain/MINDS, a few
SBRI pairs, and madi@700→NMT. A shared grid does **not** by itself mean the
images are aligned:
- **MRM NeAt** in vivo is pre-aligned. Mean label Dice is 0.849 before any
  registration.
- **MIRCen** is not. Identity gives a sparse mean Dice of 0.18.
- **Brain/MINDS and SBRI** were not measured; they have no trusted labels.

Score every pair against the same metric computed with no registration, by
resampling moving into fixed space with the identity transform. Otherwise a
pre-aligned pair makes a registration look good without it doing anything.

**Example.** The wrapper with default settings on NeAt in vivo A5→A4
(`m_neat:in_vivo-A5:T2w` → `m_neat:in_vivo-A4:T2w`) took 326 s and reached mean label Dice 0.847. Identity alone gives
0.849. That is one pair, not a conclusion, but it is the kind of result the
baseline exists to catch.

### Files

**`images.tsv`** has one row per file. The geometry columns (`size`,
`spacing`, `origin`, `direction`) are what ITK/ANTs `PrintHeader` reports,
because that is what the wrapper sees. The remaining columns:
- `anisotropy`: max/min spacing
- `oblique`: whether the direction matrix is oblique
- `qform_code`, `sform_code`, `xyz_units`: raw NIfTI header values (nibabel)
- `itk_readable`: whether ITK can open the file at all

Images are **never header-fixed**. Quirks are test conditions. The one
exception is the MIRCen label headers, described above.

**`pairs.tsv`** has one row per registration task, with these column groups:
- **Images:** `moving`, `fixed` and their paths; `moving_extra`/`fixed_extra`
  hold multispectral partners, comma-separated and ordered for
  `--moving`/`--fixed`.
- **Masks:** `moving_mask`, `fixed_mask`.
- **Evaluation:** `eval`, `moving_gt`, `fixed_gt`.
- **Run settings and labels:** `suggested_args`, `tier`, `split`, `notes`.

## Core datasets (fetched by `fetch.sh core`)

See `datasets.tsv` for the full rows: DOIs, licence text as stated, and
caveats.

| Species | Dataset | Role | Contrasts | Ground truth |
|---|---|---|---|---|
| human | AFIDs SNSX (ds004470), LHSCPD (ds004471) | subjects | 7T MP2RAGE T1w; clinical T1w | manual landmarks |
| human | Mindboggle-101 | subjects | T1w | manual DKT cortical labels |
| human | UltraCortex (ds005216) | subjects | 9.4T T1w | manual GM/WM (12), masks |
| human | CEREBRUM-7T (ds003642) | subjects | MP2RAGE UNI/INV1/INV2 | manual 8-region masks |
| human | IXI | subjects | T1w, T2w, PDw (3 scanners) | none |
| human | NIMH Healthy Volunteers (ds005752) | subjects | T1w, T2w, 3D + 2D FLAIR, T2*w | none |
| human | Edlow ex vivo (ds002179, 200/500 µm) | subject | FLASH25 (acquired + synthesized) | none |
| human | MNI ICBM152 2009b/c | templates | T1w, T2w, PDw | AFIDs fiducials |
| mouse | MRM NeAt | subjects | T2w in vivo + ex vivo | manual 35 labels, masks |
| mouse | BEN Mouse-T2WI-11.7T | subjects (longitudinal) | 2D T2w | manual masks |
| mouse | CAMRI mouse (ds002868) | subjects | RARE + EPI T2w | none |
| mouse | Mouse_rest_awake (ds002551) | subjects | FLASH T2w + awake rest BOLD mean | none |
| mouse | Dorr 2008 (MINC), tpl-MouseIn, Allen CCFv3 | templates | T2w; MP2RAGE UNI/T1map; STPT | template labels |
| rat | StandardRat (ds004116), MultiRat (ds004114) | subjects | T2w and others across 4.7–17.2 T sites | none |
| rat | CAMRI rat (ds002870) | subjects | RARE + EPI T2w | none |
| rat | Fischer344 v4, SIGMA v2, tpl-WHS | templates | T2w; T2*w | manual F344 labels; WHS |
| macaque | MADI@700 (PRIME-DE BORDEAUX24) | subjects + template | T1w + T2w | semi-manual masks |
| macaque | MIRCen macset | subjects | 7T T2w | manual sparse labels |
| macaque | ds003989, ds004620 | subjects | T1w; T1w + TOF-MRA | MRA masks (manual) |
| macaque | PRIME-DE SBRI + 136-macaque masks | subjects | anisotropic T1w | silver masks |
| macaque | NMT v2.0 sym, D99 v2.0 | templates | T1w; MTR (ex vivo) | D99 labels |
| marmoset | Brain/MINDS NA216 / eNA91 (subset) | subjects + templates | in vivo T1w/T2w, ex vivo T2w | none used (labels are ANTs-propagated) |

## Gated datasets (not fetched automatically)

These are in `datasets.tsv` with tier `gated`. Most have stronger ground
truth than the open sets. Getting each one needs an account, an agreement or
a request. Place the downloads under `DATA_DIR/raw/<dataset_id>/` and add a
rule in `tools/rules.py`.

| Dataset | Why you would want it | Access |
|---|---|---|
| MICCAI 2012 / Neuromorphometrics | best manual whole-brain human labels | contact form, CC BY-NC |
| BraTS-Reg | manual landmarks, pre-op ↔ follow-up glioma | CBICA IPP request |
| HCP-YA (+ AFIDs-HCP) | 0.7 mm T1w/T2w; 30 subjects with AFIDs | ConnectomeDB DUA |
| OASIS-1/2/3, Neurite-OASIS | scale, longitudinal, repeated same-session scans | OASIS DUA |
| dHCP neonatal | contrast inversion (labels automated) | NDA |
| LPBA40, IBSR18 | classic manual-label evaluation sets | LONI click-through; NITRC non-commercial |
| ATLAS v2 stroke, MSSEG-2016, EPISURG, ReMIND | lesion, resection and large-deformation masking tests | forms / no-redistribution terms |
| INIA19, ONPRC18 (macaque templates) | ONPRC18 is a multispectral T1w/T2w template | NITRC login (`fetch.sh q_inia19` checks for a manual download) |
| Waxholm v4.01 rat | current WHS labels (TemplateFlow holds v3) | NITRC click-through |
| PRIME-DE Oxford / NIMH / CarMeN | more macaque sites | encrypted tarballs, DUA |

**Extended open sets** are worth adding once the core is in use:
- UNC-Wisconsin rhesus development (261 GB; infant contrast)
- PRIME-DE UC Davis (29 GB; 0.3 mm, aged)
- NIN Primate Brain Bank (40 species, ex vivo)
- AHEAD 7T quantitative maps
- Rahman mouse multispectral (surface coil)
- Duke CHASS mouse, TEBTA horse, Brain Catalogue

**Dropped by the maintainer (2026-11-20):** sheep (TSCS, TSBTA, awake sheep), the
neonatal rabbit multi-atlas, pig (VT Yucatan minipig, UIUC), ferret (FIIND)
and chimpanzee (Juna.Chimp). They remain in
`datasets.tsv` with tier `dropped`.

## Licensing

- Licences range from CC0 to non-commercial and share-alike. **Several
  sources contradict themselves:**
  - Mindboggle: CC0 vs CC BY vs CC BY-NC-SA
  - AFIDs: CC0 vs CC BY
  - TemplateFlow rodent templates vs their upstream releases
  - MADI@700: CC BY-SA vs CC-BY

  `datasets.tsv` quotes each source. Where they conflict, assume the most
  restrictive.
- Do not redistribute the fetched data as a bundle without checking each
  licence. EPISURG explicitly forbids redistribution. The Allen CCF is
  non-commercial.
- PRIME-DE pages ask for NITRC registration, even though the unencrypted
  tarballs download anonymously. Follow the stated terms.

## Known issues, as distributed

- **StandardRat (ds004116):** 40 images from sites 3001, 3002, 3004 and 3016
  have qform_code 0 and a sheared (non-orthonormal) sform. ITK refuses to read
  them, so they appear only as `header` stress cases.
- **NIMH (ds005752):** the 2D FLAIR and T2*w ship only as `rec-SCIC`
  (intensity-corrected) and are used as such. Other contrasts use the raw
  reconstruction.
- **MultiRat (ds004114):** every file is named `T2w`. The real contrast is in
  the `anat_contrast` column of `participants.tsv`, which is copied into
  `notes`. One site lists `anat_contrast` as T3…T11 per subject, a metadata
  glitch treated as T2.
- **MRM NeAt ex vivo:** header units are unknown.
- **Fischer344 (Zenodo NIfTI):** units are 0, qform 0 and sform 1.
- **Allen CCF:** NRRD spacing is in µm, with PIR axis order.
- **tpl-MouseIn:** the `res-` spacings in the template description are swapped
  relative to the headers.
- **SIGMA:** the ex vivo atlas and template sforms differ by 1 mm in y.
- **MADI@700:** qform_code is 0.
- **ds004620:** the T1w has sform_code 0.
- **ds003989:** identity orientation for sphinx-positioned animals.
- **CornDog (dog atlas):** no longer at its previous AFNI path, so it is not
  fetched.
