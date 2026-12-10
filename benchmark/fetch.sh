#!/usr/bin/env bash
# Fetch the open-access tiers of the antsRegistration_affine_SyN benchmark cohort.
#
# Usage: benchmark/fetch.sh [-d DATA_DIR] [core | DATASET_ID ...]
#        benchmark/fetch.sh --list
#
# DATA_DIR defaults to $ANTSREG_BENCH_DIR or ~/data/antsreg-benchmark.
# Each dataset lands in DATA_DIR/raw/<dataset_id>/ exactly as distributed
# (no conversion, no header fixes: header quirks are part of the test).
# Only subjects listed in benchmark/subjects.tsv (<=10 per dataset) are fetched;
# monolithic archives (IXI, Mindboggle) are downloaded, the chosen subjects
# extracted, and the archive deleted.
# Every function is idempotent; re-running resumes/skips completed files.
# Gated (DUA/registration) datasets are not fetched; see benchmark/README.md.
#
# Requires: aws (anonymous S3), curl, git, datalad (marmoset only), python3.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HELPER=(python3 -I "${HERE}/tools/fetch_helpers.py")
DATA_DIR="${ANTSREG_BENCH_DIR:-${HOME}/data/antsreg-benchmark}"

S3=(aws s3 sync --no-sign-request --only-show-errors)

# ---------------------------------------------------------------- helpers ---

openneuro_version() {
  # Record the latest OpenNeuro snapshot tag so the fetch is traceable.
  local ds=$1 out=$2
  local tag
  tag=$(curl -s https://openneuro.org/crn/graphql -H 'content-type: application/json' \
    -d "{\"query\":\"{dataset(id:\\\"${ds}\\\"){latestSnapshot{tag}}}\"}" |
    python3 -I -c 'import json,sys; print(json.load(sys.stdin)["data"]["dataset"]["latestSnapshot"]["tag"])' ||
    echo unknown)
  mkdir -p "$out"
  printf 'source\tsnapshot\tretrieved\nopenneuro:%s\t%s\t%s\n' "$ds" "$tag" "$(date -I)" > "$out/PROVENANCE.tsv"
}

subjects() {
  # subjects DATASET_ID: the cohort's subjects for a dataset (benchmark/subjects.tsv)
  awk -F'\t' -v d="$1" 'NR>1 && $1==d {print $2}' "${HERE}/subjects.tsv"
}

openneuro_anat() {
  # openneuro_anat DATASET_ID DS OUT: metadata, anat and derivatives of the cohort's
  # subjects only. aws-cli wildcards match across '/'.
  local id=$1 ds=$2 out=$3 s subs
  local inc=(--include 'dataset_description.json' --include 'README*' --include 'CHANGES'
             --include 'participants.*')
  subs=$(subjects "$id")
  [[ -n "$subs" ]] || { echo "no subjects for $id in subjects.tsv" >&2; return 1; }
  for s in $subs; do
    inc+=(--include "sub-${s}/*anat/*" --include "derivatives/*sub-${s}/*"
          --include "derivatives/*sub-${s}_*")
  done
  openneuro_version "$ds" "$out"
  "${S3[@]}" "s3://openneuro.org/${ds}/" "$out/" --exclude '*' "${inc[@]}"
}

MEANREF=(uv run --quiet --script "${HERE}/tools/meanref.py")

s3_meanref() {
  # s3_meanref DATASET_ID S3_BASE OUT MODE REGEX
  # For each cohort subject, take the first file under S3_BASE/sub-<s>/ whose key matches
  # REGEX (one run per subject), download it, write a 3D reference with tools/meanref.py
  # (MODE bold: temporal mean; b0: mean of b<=50 volumes, needs the sibling .bval) to
  # OUT/derivatives/meanref/, then delete the 4D series.
  local id=$1 base=$2 out=$3 mode=$4 regex=$5 s listing key name stem ref tmp bucket
  mkdir -p "$out/derivatives/meanref"
  for s in $(subjects "$id"); do
    listing=$(aws s3 ls --no-sign-request --recursive "${base}/sub-${s}/")
    key=$(awk '{print $4}' <<< "$listing" | grep -E "$regex" | sort | head -1 || true)
    [[ -n "$key" ]] || { echo "  no ${mode} run for sub-${s}"; continue; }
    name=$(basename "$key"); stem=${name%.nii.gz}; stem=${stem%.nii}
    if [[ $mode == bold ]]; then ref="${stem%_bold}_desc-mean_bold.nii.gz"
    else ref="${stem%_dwi}_desc-b0mean_dwi.nii.gz"; fi
    [[ -f "$out/derivatives/meanref/$ref" ]] && continue
    tmp="$out/derivatives/meanref/.tmp-${name}"
    bucket=$(cut -d/ -f3 <<< "$base")   # `ls --recursive` prints keys relative to the bucket
    aws s3 cp --no-sign-request --only-show-errors "s3://${bucket}/${key}" "$tmp"
    if [[ $mode == b0 ]]; then
      aws s3 cp --no-sign-request --only-show-errors "s3://${bucket}/${key%.nii*}.bval" "$tmp.bval"
      "${MEANREF[@]}" b0 "$tmp" "$out/derivatives/meanref/$ref" --bval "$tmp.bval"
    else
      "${MEANREF[@]}" bold "$tmp" "$out/derivatives/meanref/$ref"
    fi
    rm -f "$tmp" "$tmp.bval"
    printf '%s\t%s\t%s\n' "$ref" "$key" "$(date -I)" >> "$out/derivatives/meanref/SOURCES.tsv"
  done
}

manual() {
  # manual DEST URL: gated file the user downloads by hand (login/agreement).
  if [[ -f "$1" ]] && ! file -b "$1" | grep -qi html; then
    echo "found manually downloaded $(basename "$1")"
  else
    echo "MANUAL: log in and download $2 to $1" >&2
    return 1
  fi
}

# --------------------------------------------------------------- datasets ---
# Naming: <species prefix>_<short name>. h=human m=mouse r=rat q=macaque
# c=marmoset. Keep in sync with benchmark/datasets.tsv.

# ---- human
h_afids_snsx()   { openneuro_anat h_afids_snsx ds004470 "$1"; }
h_afids_lhscpd() { openneuro_anat h_afids_lhscpd ds004471 "$1"; }
h_afids_templates() {
  # Template fiducials (MNI2009b/c etc.) from the AFIDs data repo; small text files.
  # Templates are git submodules; only the MNI 2009b/c ones (matching h_icbm2009) are needed.
  [[ -d "$1/.git" ]] || git clone --depth 1 https://github.com/afids/afids-data.git "$1"
  git -C "$1" submodule update --init --depth 1 -- \
    data/templates/tpl-MNI152NLin2009bAsym data/templates/tpl-MNI152NLin2009bSym \
    data/templates/tpl-MNI152NLin2009cAsym data/templates/tpl-MNI152NLin2009cSym
  git -C "$1" submodule status > "$1/COMMIT"
  git -C "$1" rev-parse HEAD >> "$1/COMMIT"
}
h_mindboggle101() {
  # Volumes come as one tarball per cohort: fetch the cohorts holding chosen subjects,
  # extract only those subject folders, delete the tarball.
  "${HELPER[@]}" dataverse doi:10.7910/DVN/HMQKCK "$1" --only label_definitions.txt \
    label-issues_201903.txt subject_list_Mindboggle101.txt subject_sources_Mindboggle101.txt
  local s cohort tb stamp want_sorted
  declare -A want=()
  for s in $(subjects h_mindboggle101); do
    cohort=${s%-*}; [[ $cohort == Twins-2 ]] && cohort=Extra-18
    want[$cohort]+="${s} "
  done
  for cohort in "${!want[@]}"; do
    stamp="$1/.${cohort}_volumes.extracted"
    want_sorted=$(printf '%s\n' ${want[$cohort]} | sort)
    [[ -f "$stamp" && "$(cat "$stamp")" == "$want_sorted" ]] && continue
    tb="${cohort}_volumes.tar.gz"
    "${HELPER[@]}" dataverse doi:10.7910/DVN/HMQKCK "$1" --only "$tb"
    for s in ${want[$cohort]}; do
      tar -xzf "$1/$tb" -C "$1" --warning=no-unknown-keyword "${cohort}_volumes/${s}"
    done
    printf '%s\n' "$want_sorted" > "$stamp"
    rm -f "$1/$tb"
  done
}
h_ultracortex()  { openneuro_anat h_ultracortex ds005216 "$1"; }
h_cerebrum7t()   { openneuro_anat h_cerebrum7t ds003642 "$1"; }
h_ixi() {
  # One tar per contrast: download, extract the chosen subjects, delete the tar.
  local m s pats
  for m in T1 T2 PD; do
    [[ -d "$1/IXI-${m}" ]] && continue
    "${HELPER[@]}" url "http://biomedic.doc.ic.ac.uk/brain-development/downloads/IXI/IXI-${m}.tar" "$1/IXI-${m}.tar"
    pats=()
    for s in $(subjects h_ixi); do pats+=("${s}-*-${m}.nii.gz"); done
    mkdir -p "$1/IXI-${m}.tmp"
    tar -xf "$1/IXI-${m}.tar" -C "$1/IXI-${m}.tmp" --wildcards "${pats[@]}"
    mv "$1/IXI-${m}.tmp" "$1/IXI-${m}"
    rm -f "$1/IXI-${m}.tar"
  done
  "${HELPER[@]}" url "http://biomedic.doc.ic.ac.uk/brain-development/downloads/IXI/IXI.xls" "$1/IXI.xls"
}
h_nimh_hv() {
  openneuro_anat h_nimh_hv ds005752 "$1"
  # Rest BOLD, forward phase-encode. Multi-echo subjects: echo 2 (TE 34 ms), closest to
  # single-echo BOLD; some subjects were scanned single-echo (no echo entity).
  s3_meanref h_nimh_hv s3://openneuro.org/ds005752 "$1" bold '_task-rest_dir-forward(_echo-02)?_bold\.nii\.gz$'
  s3_meanref h_nimh_hv s3://openneuro.org/ds005752 "$1" b0 '_dir-unflipped_dwi\.nii\.gz$'
}
h_exvivo100um() {
  # Only the 500 um and 200 um downsampled native-space volumes (100 um raw is 8-14 GB each).
  openneuro_version ds002179 "$1"
  "${S3[@]}" s3://openneuro.org/ds002179/ "$1/" --exclude '*' \
    --include 'dataset_description.json' --include 'README*' \
    --include 'derivatives/sub-EXC004/processed_data/downsampled_data/*'
}
h_icbm2009() {
  local v
  for v in nlin_sym_09c nlin_asym_09c nlin_asym_09b; do
    "${HELPER[@]}" url "https://www.bic.mni.mcgill.ca/~vfonov/icbm/2009/mni_icbm152_${v}_nifti.zip" \
      "$1/mni_icbm152_${v}_nifti.zip"
  done
}

# ---- mouse
m_neat() {
  # MRM NeAt: 10 in vivo + 10 ex vivo mice with manual 35-structure labels (GPL-3.0 repo).
  if [[ ! -d "$1/.git" ]]; then
    git clone --filter=blob:none --sparse https://github.com/dama-lab/mouse-brain-atlas.git "$1"
    git -C "$1" sparse-checkout set NeAt
  fi
  git -C "$1" rev-parse HEAD > "$1/COMMIT"
}
m_ben_t2()   { "${HELPER[@]}" zenodo 6844489 "$1"; }  # one 360 MB zip; subset applied at manifest
m_camri()    { openneuro_anat m_camri ds002868 "$1"; }
m_rest_awake() {
  # Mouse_rest_awake (ds002551, CC0): FLASH T2w + awake rest BOLD, 7 mice.
  openneuro_anat m_rest_awake ds002551 "$1"
  s3_meanref m_rest_awake s3://openneuro.org/ds002551 "$1" bold '_task-rest(_run-1)?_bold\.nii(\.gz)?$'
}
m_allen_ccf() {
  local base=https://download.alleninstitute.org/informatics-archive/current-release/mouse_ccf r
  for r in 25 50; do
    "${HELPER[@]}" url "${base}/average_template/average_template_${r}.nrrd" "$1/average_template_${r}.nrrd"
    "${HELPER[@]}" url "${base}/annotation/ccf_2017/annotation_${r}.nrrd" "$1/annotation_${r}.nrrd"
  done
}
m_dorr2008() {
  local f
  for f in male-female-mouse-atlas.mnc c57_fixed_labels_resized.mnc; do
    "${HELPER[@]}" url "https://www.mouseimaging.ca/mnc/C57Bl6j_mouse_atlas/${f}" "$1/${f}"
  done
}
m_tpl_mousein() { "${S3[@]}" s3://templateflow/tpl-MouseIn/ "$1/"; }

# ---- rat
r_standardrat() {
  openneuro_anat r_standardrat ds004116 "$1"
  s3_meanref r_standardrat s3://openneuro.org/ds004116 "$1" bold '_task-rest_bold\.nii(\.gz)?$'
}
r_multirat() {
  openneuro_anat r_multirat ds004114 "$1"
  s3_meanref r_multirat s3://openneuro.org/ds004114 "$1" bold '_task-rest(_run-1)?_bold\.nii(\.gz)?$'
}
r_camri()        { openneuro_anat r_camri ds002870 "$1"; }
r_fischer344()   { "${HELPER[@]}" zenodo 3900544 "$1" --only Fischer344_nii_v4.zip; }
r_sigma()        { "${HELPER[@]}" zenodo 7829128 "$1"; }
r_tpl_whs()      { "${S3[@]}" s3://templateflow/tpl-WHS/ "$1/"; }

# ---- macaque
q_madi700() {
  # PRIME-DE BORDEAUX24 (MADI@700): T1w+T2w, manually-fixed brain masks, dataset template.
  "${S3[@]}" s3://fcp-indi/data/Projects/INDI/PRIME/BORDEAUX24/ "$1/" \
    --exclude '*/dwi/*' --exclude '*/fmap/*' --exclude 'derivatives/versaflow/*'
  printf 'source\tretrieved\ns3://fcp-indi/data/Projects/INDI/PRIME/BORDEAUX24/\t%s\n' "$(date -I)" > "$1/PROVENANCE.tsv"
  s3_meanref q_madi700 s3://fcp-indi/data/Projects/INDI/PRIME/BORDEAUX24 "$1" b0 '/dwi/.*_dwi\.nii\.gz$'
}
q_mircen_macset() {
  local sha
  sha=$(curl -fsSL https://www.nitrc.org/frs/download.php/10187/mircen_macset.tar.gz.sha256 | awk 'NR==1{print $1}')
  [[ "$sha" =~ ^[0-9a-fA-F]{64}$ ]] || {
    echo "q_mircen_macset: failed to fetch valid sha256 (got '${sha}')" >&2
    return 1
  }
  "${HELPER[@]}" url https://www.nitrc.org/frs/download.php/10184/mircen_macset.tar.gz "$1/mircen_macset.tar.gz" \
    --sha256 "$sha"
}
q_ds003989() {
  openneuro_anat q_ds003989 ds003989 "$1"
  s3_meanref q_ds003989 s3://openneuro.org/ds003989 "$1" bold '_task-rest_run-[0-9]+_bold\.nii\.gz$'
}
q_ds004620() { openneuro_anat q_ds004620 ds004620 "$1"; }
q_sbri() {
  "${HELPER[@]}" url https://fcp-indi.s3.amazonaws.com/data/Projects/INDI/PRIME/sbri.tar.gz "$1/sbri.tar.gz"
  "${HELPER[@]}" url \
    https://raw.githubusercontent.com/HumanBrainED/NHP-BrainExtraction/master/PRIME-DE_BrainMask/brainmasks/brainmask_T1w_136macaques.tar \
    "$1/brainmask_T1w_136macaques.tar"
  # Rest BOLD (run-1) of the cohort subjects, from the tarball: mean, then delete the 4D.
  local s m ref members
  mkdir -p "$1/derivatives/meanref"
  members=$(tar -tzf "$1/sbri.tar.gz")
  for s in $(subjects q_sbri); do
    m="site-sbri/sub-${s}/ses-001/func/sub-${s}_ses-001_task-rest_run-1_bold.nii.gz"
    ref="sub-${s}_ses-001_task-rest_run-1_desc-mean_bold.nii.gz"
    [[ -f "$1/derivatives/meanref/$ref" ]] && continue
    if ! grep -Fxq "$m" <<< "$members"; then
      echo "  no BOLD for sub-${s}"
      continue
    fi
    tar -xzf "$1/sbri.tar.gz" -C "$1/derivatives/meanref" "$m"
    "${MEANREF[@]}" bold "$1/derivatives/meanref/$m" "$1/derivatives/meanref/$ref"
    rm -rf "$1/derivatives/meanref/site-sbri"
  done
}
q_nmt_v2() {
  "${HELPER[@]}" url https://afni.nimh.nih.gov/pub/dist/atlases/macaque/nmt/NMT_v2.0_sym.tgz "$1/NMT_v2.0_sym.tgz"
  "${HELPER[@]}" url https://afni.nimh.nih.gov/pub/dist/atlases/macaque/D99_Saleem/D99_v2.0_dist.tgz "$1/D99_v2.0_dist.tgz"
}
# INIA19 and ONPRC18 require a NITRC login: download manually into the target
# directory (see README "Gated datasets"); this only checks the file is there.
q_inia19()  { manual "$1/inia19.zip" https://www.nitrc.org/frs/download.php/6246/inia19.zip; }
q_onprc18() { manual "$1/ONPRC18_atlas_v1.zip" https://www.nitrc.org/frs/download.php/11927/ONPRC18_atlas_v1.zip; }

# ---- marmoset
c_bminds_na216() {
  # Brain/MINDS NA216/eNA91 (CC BY 4.0). Needs git-annex (`uv tool install git-annex`).
  # Clone metadata, then `datalad get` the standard brains and, for each chosen animal
  # (subjects.tsv, ids iNNN), its in vivo T1WI/T2WI and any linked ex vivo T2WI.
  if [[ ! -d "$1/.datalad" ]]; then
    rmdir "$1" 2>/dev/null || true
    datalad clone https://datasets.brainminds.jp/brainminds/MRI-NA216 "$1"
  fi
  git -C "$1" rev-parse HEAD > "$1/COMMIT"
  local files=(standard_brain/i_std_NA216/NA216_T1WI.nii.gz standard_brain/i_std_NA216/NA216_T2WI.nii.gz
               standard_brain/i_std_NA216/NA216_Label052.nii.gz standard_brain/e_std_NA91/eNA91_HRT2WI.nii.gz
               standard_brain/e_std_NA91/eNA91_Label052.nii.gz)
  local s id f
  for s in $(subjects c_bminds_na216); do
    id=${s#i}
    files+=("invivo/i_T1WI/T1WI_${id}.nii.gz" "invivo/i_T2WI/T2WI_${id}.nii.gz")
    for f in $(cd "$1" && ls exvivo/e_T2WI | grep -E "_i${id}\.nii\.gz$" || true); do
      files+=("exvivo/e_T2WI/${f}")
    done
  done
  local present=()
  for f in "${files[@]}"; do [[ -L "$1/$f" || -e "$1/$f" ]] && present+=("$f"); done
  (cd "$1" && datalad get -J 4 "${present[@]}")
  # fMRI / DWI references for animals that have them: get the series, write the mean
  # (BOLD) or b0 mean (DWI, shared NA216 b-values) to an untracked folder, drop the 4D.
  local refdir="$1/benchmark_meanref" bold dwi
  mkdir -p "$refdir"
  for s in $(subjects c_bminds_na216); do
    id=${s#i}
    bold="invivo/i_fMRI_Aneth_raw/fmri_aneth_raw_${id}.nii.gz"
    dwi="invivo/i_DWI/dwi_${id}.nii"
    if [[ -e "$1/$bold" || -L "$1/$bold" ]] && [[ ! -f "$refdir/sub-${s}_task-rest_desc-mean_bold.nii.gz" ]]; then
      (cd "$1" && datalad get "$bold")
      "${MEANREF[@]}" bold "$1/$bold" "$refdir/sub-${s}_task-rest_desc-mean_bold.nii.gz"
      (cd "$1" && datalad drop --reckless availability "$bold" > /dev/null)
    fi
    if [[ -e "$1/$dwi" || -L "$1/$dwi" ]] && [[ ! -f "$refdir/sub-${s}_desc-b0mean_dwi.nii.gz" ]]; then
      (cd "$1" && datalad get "$dwi" invivo/i_DWI_MPG_info/NA216.bval)
      "${MEANREF[@]}" b0 "$1/$dwi" "$refdir/sub-${s}_desc-b0mean_dwi.nii.gz" \
        --bval "$1/invivo/i_DWI_MPG_info/NA216.bval"
      (cd "$1" && datalad drop --reckless availability "$dwi" > /dev/null)
    fi
  done
}

# INIA19 and ONPRC18 need a NITRC login; `fetch.sh q_inia19` only checks for a manual download.
GATED_MANUAL=(q_inia19 q_onprc18)
CORE=(
  h_afids_snsx h_afids_lhscpd h_afids_templates h_mindboggle101 h_ultracortex h_cerebrum7t
  h_ixi h_nimh_hv h_exvivo100um h_icbm2009
  m_neat m_ben_t2 m_camri m_rest_awake m_allen_ccf m_dorr2008 m_tpl_mousein
  r_standardrat r_multirat r_camri r_fischer344 r_sigma r_tpl_whs
  q_madi700 q_mircen_macset q_ds003989 q_ds004620 q_sbri q_nmt_v2
  c_bminds_na216
)

# ------------------------------------------------------------------- main ---

usage() { sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; }

targets=()
while [[ $# -gt 0 ]]; do
  case $1 in
    -d|--data-dir) DATA_DIR=$2; shift 2 ;;
    --list) printf '%s\n' "${CORE[@]}"; exit 0 ;;
    -h|--help) usage; exit 0 ;;
    core) targets+=("${CORE[@]}"); shift ;;
    *) targets+=("$1"); shift ;;
  esac
done
[[ ${#targets[@]} -gt 0 ]] || { usage; exit 1; }

mkdir -p "${DATA_DIR}/raw" "${DATA_DIR}/logs"
failed=()
for t in "${targets[@]}"; do
  declare -F "$t" > /dev/null || { echo "unknown dataset: $t" >&2; exit 1; }
  echo "=== ${t} -> ${DATA_DIR}/raw/${t}"
  mkdir -p "${DATA_DIR}/raw/${t}"
  # Not inside an `if`: bash ignores errexit in subshells used as conditions.
  set +e
  ( set -euo pipefail; "$t" "${DATA_DIR}/raw/${t}" ) > >(tee "${DATA_DIR}/logs/${t}.log") 2>&1
  rc=$?
  set -e
  if [[ $rc -eq 0 ]]; then
    date -Iseconds > "${DATA_DIR}/raw/${t}/.fetched"
  else
    rm -f "${DATA_DIR}/raw/${t}/.fetched"
    failed+=("$t")
  fi
done
if [[ ${#failed[@]} -gt 0 ]]; then
  echo "FAILED: ${failed[*]}" >&2
  exit 1
fi
echo "done"
