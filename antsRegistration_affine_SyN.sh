#!/bin/bash
# ARG_HELP([A wrapper around antsRegistration providing optimized registration pyramids])
# ARG_POSITIONAL_SINGLE([movingfile],[The moving image])
# ARG_POSITIONAL_SINGLE([fixedfile],[The fixed image])
# ARG_POSITIONAL_SINGLE([outputbasename],[The basename for the output transforms])

# ARG_OPTIONAL_SINGLE([moving-mask],[],[Mask for moving image],[NOMASK])
# ARG_OPTIONAL_SINGLE([fixed-mask],[],[Mask for fixed image],[NOMASK])
# ARG_OPTIONAL_BOOLEAN([mask-all-linear],[],[Use masks on all linear stages],[])
# ARG_OPTIONAL_BOOLEAN([mask-extract],[],[Use masks to extract input images, only works with both images masked],[])
# ARG_OPTIONAL_BOOLEAN([keep-mask-after-extract],[],[Keep using masks for metric after extraction],[off])

# ARG_OPTIONAL_REPEATED([resampled-output],[o],[Output resampled file(s), repeat for resampling multispectral outputs])
# ARG_OPTIONAL_REPEATED([resampled-linear-output],[],[Output resampled file(s) with only linear transform, repeat for resampling multispectral outputs])

# ARG_OPTIONAL_SINGLE([initial-transform],[],[Initial moving transformation for registration. Can be one of: 'com-masks', 'com', 'cov', 'origin', 'antsai', 'none', or a transform filename, comma separated initializations are applied like a stack, last in list first],[com-masks])
# ARG_OPTIONAL_SINGLE([linear-type],[],[Type of linear transform],[affine])
# ARG_TYPE_GROUP_SET([lineargroup],[LINEAR],[linear-type],[rigid,lsq6,similarity,lsq9,affine,lsq12])
# ARG_OPTIONAL_SINGLE([unit-scale],[],[Moving-to-fixed header physical unit scale ('auto' detects 10^n mismatches corroborated by spacing, 'none' disables normalization, or a positive scale factor such as '10' or '0.001')],[auto])

# ARG_OPTIONAL_BOOLEAN([far],[],[Images have different bulk orientations or large pose/scale offsets, bootstrap linear registration with antsAI multi-start search],[])
# ARG_OPTIONAL_BOOLEAN([close],[],[Images are close in space and similarity, skip large scale pyramid search],[])
# ARG_OPTIONAL_BOOLEAN([rough],[],[Skip fine-resolution alignment, only perform rough parts of scale pyramid],[])

# ARG_OPTIONAL_REPEATED([fixed],[],[Additional fixed images for multispectral registration, pair with --moving in order],[])
# ARG_OPTIONAL_REPEATED([moving],[],[Additional moving images for multispectral registration, pair with --fixed in order],[])
# ARG_OPTIONAL_SINGLE([weights],[],[A single value, which disables weighting, or a comma separated list of weights, ordered primary pair, followed by multispectral pairs],[1])

# ARG_OPTIONAL_SINGLE([convergence],[],[Convergence stopping value for registration],[1e-6])

# ARG_OPTIONAL_BOOLEAN([skip-linear],[],[Skip the linear registration stages])
# ARG_OPTIONAL_SINGLE([linear-metric],[],[Linear metric],[Mattes])
# ARG_OPTIONAL_SINGLE([linear-shrink-factors],[],[Shrink factors for linear stage, provide to override automatic generation, must be provided with sigmas and convergence],[])
# ARG_OPTIONAL_SINGLE([linear-smoothing-sigmas],[],[Smoothing sigmas for linear stage, provide to override automatic generation, must be provided with shrinks and convergence],[])
# ARG_OPTIONAL_SINGLE([linear-convergence],[],[Convergence levels for linear stage, provide to override automatic generation, must be provided with shrinks and sigmas],[])
# ARG_OPTIONAL_SINGLE([final-iterations-linear],[],[Maximum iterations at finest scale for linear automatic generation],[50])
# ARG_OPTIONAL_BOOLEAN([kmeans-transformed-linear],[],[KMeans cluster image intensities for linear registration],[])

# Nonlinear (SyN) defaults tuned for diffeomorphic stability, local bias-field robustness, and speed:
# - syn-control 0.25,3,0: In itkSyNImageRegistrationMethod::ScaleUpdateField, each iteration scales both
#   fixedToMiddle and movingToMiddle update fields to max norm = learningRate voxels. At 0.4, opposing steps
#   can reach 0.8 vox/iter, exceeding the <0.5 vox single-step invertibility bound of InvertDisplacementField
#   and causing 2-cycle oscillation and Jacobian folding. Using 0.25 with 3-voxel Gaussian update smoothing
#   (0 total-field smoothing) preserves diffeomorphic invertibility while maintaining fast convergence.
# - syn-metric CC2: ANTSNeighborhoodCorrelation evaluates (2*r+1)^3 neighborhoods in virtual voxels.
#   Radius 2 (5^3 = 125 vox) is 5.8x faster than radius 4 (9^3 = 729 vox) and keeps cross-correlation local
#   to individual sulci/gyri rather than spanning skull/meninges at coarse pyramid levels.
# - final-iterations-nonlinear 15: Sufficient to refine fine-scale cortical detail once half-octave coarse
#   levels (scaled linearly by s/s_min) have converged, avoiding high-frequency noise overfitting.
# ARG_OPTIONAL_BOOLEAN([skip-nonlinear],[],[Skip the nonlinear stage])
# ARG_OPTIONAL_SINGLE([syn-control],[],[Non-linear (SyN) gradient and regularization parameters, not checked for correctness],[0.25,3,0])
# ARG_OPTIONAL_SINGLE([syn-metric],[],[Non-linear (SyN) metric and radius or bins, choose Mattes[32] for faster registrations],[CC[2]])
# ARG_OPTIONAL_SINGLE([syn-shrink-factors],[],[Shrink factors for Non-linear (SyN) stage, provide to override automatic generation, must be provided with sigmas and convergence],[])
# ARG_OPTIONAL_SINGLE([syn-smoothing-sigmas],[],[Smoothing sigmas for Non-linear (SyN) stage, provide to override automatic generation, must be provided with shrinks and convergence],[])
# ARG_OPTIONAL_SINGLE([syn-convergence],[],[Convergence levels for Non-linear (SyN) stage, provide to override automatic generation, must be provided with shrinks and sigmas],[])
# ARG_OPTIONAL_SINGLE([final-iterations-nonlinear],[],[Maximum iterations at finest scale for non-linear automatic generation],[15])

# Intensity preprocessing defaults:
# - winsorize-image-intensities 0.005,0.995: antsRegistration::PreprocessImage always linearly rescales
#   quantile(lower), quantile(upper) -> 0, 1. Without winsorizing, extreme outlier spikes (e.g., fat/vessel
#   hyperintensities 10x above p99) compress 99% of brain tissue into 0, 0.1, starving Mattes MI histogram
#   bins. Pass 'none' to disable quantile clipping.
# ARG_OPTIONAL_BOOLEAN([histogram-matching],[],[Enable histogram matching],[])
# ARG_OPTIONAL_SINGLE([winsorize-image-intensities],[],[Winsorize data based on specified quantiles, comma separated lower,upper, or 'none' to disable],[0.005,0.995])

# ARG_OPTIONAL_BOOLEAN([reproducibility],[],[Use reproducible registration: GC metric for linear stages and fixed random seed],[])
# ARG_OPTIONAL_SINGLE([random-seed],[],[Random seed for registration (default: 1 with --reproducibility)],[default])

# Precision defaults:
# - float is enabled by default ('on'): antsRegistration3DFloat halves peak RAM across 3D image
#   pyramids and SyN displacement/velocity buffers, halves output 1Warp.nii.gz / 1InverseWarp.nii.gz
#   file sizes (DT_FLOAT vs DT_DOUBLE), speeds up memory-bandwidth-bound high-resolution atlases, and
#   matches double-precision TRE/Dice across multi-species benchmarks. Pass --no-float for double.
# ARG_OPTIONAL_BOOLEAN([fast],[],[Run fast SyN registration, overrides syn-metric above with Mattes[32]])
# ARG_OPTIONAL_BOOLEAN([float],[],[Calculate registration using float instead of double],[on])
# ARG_OPTIONAL_BOOLEAN([float-linear],[],[Calculate linear registration using float instead of double],[on])
# ARG_OPTIONAL_BOOLEAN([float-nonlinear],[],[Calculate nonlinear registration using float instead of double],[on])

# ARG_OPTIONAL_BOOLEAN([clobber],[c],[Overwrite files that already exist])
# ARG_OPTIONAL_BOOLEAN([verbose],[v],[Run commands verbosely],[on])
# ARG_OPTIONAL_BOOLEAN([debug],[d],[Show all internal commands and logic for debug],[])
# ARGBASH_SET_INDENT([  ])
# ARGBASH_GO()
# needed because of Argbash --> m4_ignore([
### START OF CODE GENERATED BY Argbash v2.12.0 one line above ###
# Argbash is a bash code generator used to get arguments parsing right.
# Argbash is FREE SOFTWARE, see https://argbash.dev for more info


die()
{
  local _ret="${2:-1}"
  test "${_PRINT_HELP:-no}" = yes && print_help >&2
  echo "$1" >&2
  exit "${_ret}"
}

# validators

lineargroup()
{
	local _allowed=("rigid" "lsq6" "similarity" "lsq9" "affine" "lsq12") _seeking="$1"
	for element in "${_allowed[@]}"
	do
		test "$element" = "$_seeking" && echo "$element" && return 0
	done
	die "Value '$_seeking' (of argument '$2') doesn't match the list of allowed values: 'rigid', 'lsq6', 'similarity', 'lsq9', 'affine' and 'lsq12'" 4
}


begins_with_short_option()
{
  local first_option all_short_options='hocvd'
  first_option="${1:0:1}"
  test "$all_short_options" = "${all_short_options/$first_option/}" && return 1 || return 0
}

# THE DEFAULTS INITIALIZATION - POSITIONALS
_positionals=()
# THE DEFAULTS INITIALIZATION - OPTIONALS
_arg_moving_mask="NOMASK"
_arg_fixed_mask="NOMASK"
_arg_mask_all_linear="off"
_arg_mask_extract="off"
_arg_keep_mask_after_extract="off"
_arg_resampled_output=()
_arg_resampled_linear_output=()
_arg_initial_transform="com-masks"
_arg_linear_type="affine"
_arg_unit_scale="auto"
_arg_far="off"
_arg_close="off"
_arg_rough="off"
_arg_fixed=()
_arg_moving=()
_arg_weights="1"
_arg_convergence="1e-6"
_arg_skip_linear="off"
_arg_linear_metric="Mattes"
_arg_linear_shrink_factors=
_arg_linear_smoothing_sigmas=
_arg_linear_convergence=
_arg_final_iterations_linear="50"
_arg_kmeans_transformed_linear="off"
_arg_skip_nonlinear="off"
_arg_syn_control="0.25,3,0"
_arg_syn_metric="CC[2]"
_arg_syn_shrink_factors=
_arg_syn_smoothing_sigmas=
_arg_syn_convergence=
_arg_final_iterations_nonlinear="15"
_arg_histogram_matching="off"
_arg_winsorize_image_intensities="0.005,0.995"
_arg_reproducibility="off"
_arg_random_seed="default"
_arg_fast="off"
_arg_float="on"
_arg_float_linear="on"
_arg_float_nonlinear="on"
_arg_clobber="off"
_arg_verbose="on"
_arg_debug="off"


print_help()
{
  printf '%s\n' "A wrapper around antsRegistration providing optimized registration pyramids"
  printf 'Usage: %s [-h|--help] [--moving-mask <arg>] [--fixed-mask <arg>] [--(no-)mask-all-linear] [--(no-)mask-extract] [--(no-)keep-mask-after-extract] [-o|--resampled-output <arg>] [--resampled-linear-output <arg>] [--initial-transform <arg>] [--linear-type <LINEAR>] [--unit-scale <arg>] [--(no-)far] [--(no-)close] [--(no-)rough] [--fixed <arg>] [--moving <arg>] [--weights <arg>] [--convergence <arg>] [--(no-)skip-linear] [--linear-metric <arg>] [--linear-shrink-factors <arg>] [--linear-smoothing-sigmas <arg>] [--linear-convergence <arg>] [--final-iterations-linear <arg>] [--(no-)kmeans-transformed-linear] [--(no-)skip-nonlinear] [--syn-control <arg>] [--syn-metric <arg>] [--syn-shrink-factors <arg>] [--syn-smoothing-sigmas <arg>] [--syn-convergence <arg>] [--final-iterations-nonlinear <arg>] [--(no-)histogram-matching] [--winsorize-image-intensities <arg>] [--(no-)reproducibility] [--random-seed <arg>] [--(no-)fast] [--(no-)float] [--(no-)float-linear] [--(no-)float-nonlinear] [-c|--(no-)clobber] [-v|--(no-)verbose] [-d|--(no-)debug] <movingfile> <fixedfile> <outputbasename>\n' "$(basename "$0")"
  printf '\t%s\n' "<movingfile>: The moving image"
  printf '\t%s\n' "<fixedfile>: The fixed image"
  printf '\t%s\n' "<outputbasename>: The basename for the output transforms"
  printf '\t%s\n' "-h, --help: Prints help"
  printf '\t%s\n' "--moving-mask: Mask for moving image (default: 'NOMASK')"
  printf '\t%s\n' "--fixed-mask: Mask for fixed image (default: 'NOMASK')"
  printf '\t%s\n' "--mask-all-linear, --no-mask-all-linear: Use masks on all linear stages (off by default)"
  printf '\t%s\n' "--mask-extract, --no-mask-extract: Use masks to extract input images, only works with both images masked (off by default)"
  printf '\t%s\n' "--keep-mask-after-extract, --no-keep-mask-after-extract: Keep using masks for metric after extraction (off by default)"
  printf '\t%s\n' "-o, --resampled-output: Output resampled file(s), repeat for resampling multispectral outputs (empty by default)"
  printf '\t%s\n' "--resampled-linear-output: Output resampled file(s) with only linear transform, repeat for resampling multispectral outputs (empty by default)"
  printf '\t%s\n' "--initial-transform: Initial moving transformation for registration. Can be one of: 'com-masks', 'com', 'cov', 'origin', 'antsai', 'none', or a transform filename, comma separated initializations are applied like a stack, last in list first (default: 'com-masks')"
  printf '\t%s\n' "--linear-type: Type of linear transform. Can be one of: 'rigid', 'lsq6', 'similarity', 'lsq9', 'affine' and 'lsq12' (default: 'affine')"
  printf '\t%s\n' "--unit-scale: Moving-to-fixed header physical unit scale ('auto' detects 10^n mismatches corroborated by spacing, 'none' disables normalization, or a positive scale factor such as '10' or '0.001') (default: 'auto')"
  printf '\t%s\n' "--far, --no-far: Images have different bulk orientations or large pose/scale offsets, bootstrap linear registration with antsAI multi-start search (off by default)"
  printf '\t%s\n' "--close, --no-close: Images are close in space and similarity, skip large scale pyramid search (off by default)"
  printf '\t%s\n' "--rough, --no-rough: Skip fine-resolution alignment, only perform rough parts of scale pyramid (off by default)"
  printf '\t%s\n' "--fixed: Additional fixed images for multispectral registration, pair with --moving in order (empty by default)"
  printf '\t%s\n' "--moving: Additional moving images for multispectral registration, pair with --fixed in order (empty by default)"
  printf '\t%s\n' "--weights: A single value, which disables weighting, or a comma separated list of weights, ordered primary pair, followed by multispectral pairs (default: '1')"
  printf '\t%s\n' "--convergence: Convergence stopping value for registration (default: '1e-6')"
  printf '\t%s\n' "--skip-linear, --no-skip-linear: Skip the linear registration stages (off by default)"
  printf '\t%s\n' "--linear-metric: Linear metric (default: 'Mattes')"
  printf '\t%s\n' "--linear-shrink-factors: Shrink factors for linear stage, provide to override automatic generation, must be provided with sigmas and convergence (no default)"
  printf '\t%s\n' "--linear-smoothing-sigmas: Smoothing sigmas for linear stage, provide to override automatic generation, must be provided with shrinks and convergence (no default)"
  printf '\t%s\n' "--linear-convergence: Convergence levels for linear stage, provide to override automatic generation, must be provided with shrinks and sigmas (no default)"
  printf '\t%s\n' "--final-iterations-linear: Maximum iterations at finest scale for linear automatic generation (default: '50')"
  printf '\t%s\n' "--kmeans-transformed-linear, --no-kmeans-transformed-linear: KMeans cluster image intensities for linear registration (off by default)"
  printf '\t%s\n' "--skip-nonlinear, --no-skip-nonlinear: Skip the nonlinear stage (off by default)"
  printf '\t%s\n' "--syn-control: Non-linear (SyN) gradient and regularization parameters, not checked for correctness (default: '0.25,3,0')"
  printf '\t%s\n' "--syn-metric: Non-linear (SyN) metric and radius or bins, choose Mattes[32] for faster registrations (default: 'CC[2]')"
  printf '\t%s\n' "--syn-shrink-factors: Shrink factors for Non-linear (SyN) stage, provide to override automatic generation, must be provided with sigmas and convergence (no default)"
  printf '\t%s\n' "--syn-smoothing-sigmas: Smoothing sigmas for Non-linear (SyN) stage, provide to override automatic generation, must be provided with shrinks and convergence (no default)"
  printf '\t%s\n' "--syn-convergence: Convergence levels for Non-linear (SyN) stage, provide to override automatic generation, must be provided with shrinks and sigmas (no default)"
  printf '\t%s\n' "--final-iterations-nonlinear: Maximum iterations at finest scale for non-linear automatic generation (default: '15')"
  printf '\t%s\n' "--histogram-matching, --no-histogram-matching: Enable histogram matching (off by default)"
  printf '\t%s\n' "--winsorize-image-intensities: Winsorize data based on specified quantiles, comma separated lower,upper, or 'none' to disable (default: '0.005,0.995')"
  printf '\t%s\n' "--reproducibility, --no-reproducibility: Use reproducible registration: GC metric for linear stages and fixed random seed (off by default)"
  printf '\t%s\n' "--random-seed: Random seed for registration (default: 1 with --reproducibility) (default: 'default')"
  printf '\t%s\n' "--fast, --no-fast: Run fast SyN registration, overrides syn-metric above with Mattes[32] (off by default)"
  printf '\t%s\n' "--float, --no-float: Calculate registration using float instead of double (on by default)"
  printf '\t%s\n' "--float-linear, --no-float-linear: Calculate linear registration using float instead of double (on by default)"
  printf '\t%s\n' "--float-nonlinear, --no-float-nonlinear: Calculate nonlinear registration using float instead of double (on by default)"
  printf '\t%s\n' "-c, --clobber, --no-clobber: Overwrite files that already exist (off by default)"
  printf '\t%s\n' "-v, --verbose, --no-verbose: Run commands verbosely (on by default)"
  printf '\t%s\n' "-d, --debug, --no-debug: Show all internal commands and logic for debug (off by default)"
}


parse_commandline()
{
  _positionals_count=0
  local _key
  while test $# -gt 0
  do
    _key="$1"
    case "$_key" in
      -h|--help)
        print_help
        exit 0
        ;;
      -h*)
        print_help
        exit 0
        ;;
      --moving-mask)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_moving_mask="$2"
        shift
        ;;
      --moving-mask=*)
        _arg_moving_mask="${_key##--moving-mask=}"
        ;;
      --fixed-mask)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_fixed_mask="$2"
        shift
        ;;
      --fixed-mask=*)
        _arg_fixed_mask="${_key##--fixed-mask=}"
        ;;
      --no-mask-all-linear|--mask-all-linear)
        _arg_mask_all_linear="on"
        test "${1:0:5}" = "--no-" && _arg_mask_all_linear="off"
        ;;
      --no-mask-extract|--mask-extract)
        _arg_mask_extract="on"
        test "${1:0:5}" = "--no-" && _arg_mask_extract="off"
        ;;
      --no-keep-mask-after-extract|--keep-mask-after-extract)
        _arg_keep_mask_after_extract="on"
        test "${1:0:5}" = "--no-" && _arg_keep_mask_after_extract="off"
        ;;
      -o|--resampled-output)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_resampled_output+=("$2")
        shift
        ;;
      --resampled-output=*)
        _arg_resampled_output+=("${_key##--resampled-output=}")
        ;;
      -o*)
        _arg_resampled_output+=("${_key##-o}")
        ;;
      --resampled-linear-output)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_resampled_linear_output+=("$2")
        shift
        ;;
      --resampled-linear-output=*)
        _arg_resampled_linear_output+=("${_key##--resampled-linear-output=}")
        ;;
      --initial-transform)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_initial_transform="$2"
        shift
        ;;
      --initial-transform=*)
        _arg_initial_transform="${_key##--initial-transform=}"
        ;;
      --linear-type)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_linear_type="$(lineargroup "$2" "linear-type")" || exit 1
        shift
        ;;
      --linear-type=*)
        _arg_linear_type="$(lineargroup "${_key##--linear-type=}" "linear-type")" || exit 1
        ;;
      --unit-scale)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_unit_scale="$2"
        shift
        ;;
      --unit-scale=*)
        _arg_unit_scale="${_key##--unit-scale=}"
        ;;
      --no-far|--far)
        _arg_far="on"
        test "${1:0:5}" = "--no-" && _arg_far="off"
        ;;
      --no-close|--close)
        _arg_close="on"
        test "${1:0:5}" = "--no-" && _arg_close="off"
        ;;
      --no-rough|--rough)
        _arg_rough="on"
        test "${1:0:5}" = "--no-" && _arg_rough="off"
        ;;
      --fixed)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_fixed+=("$2")
        shift
        ;;
      --fixed=*)
        _arg_fixed+=("${_key##--fixed=}")
        ;;
      --moving)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_moving+=("$2")
        shift
        ;;
      --moving=*)
        _arg_moving+=("${_key##--moving=}")
        ;;
      --weights)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_weights="$2"
        shift
        ;;
      --weights=*)
        _arg_weights="${_key##--weights=}"
        ;;
      --convergence)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_convergence="$2"
        shift
        ;;
      --convergence=*)
        _arg_convergence="${_key##--convergence=}"
        ;;
      --no-skip-linear|--skip-linear)
        _arg_skip_linear="on"
        test "${1:0:5}" = "--no-" && _arg_skip_linear="off"
        ;;
      --linear-metric)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_linear_metric="$2"
        shift
        ;;
      --linear-metric=*)
        _arg_linear_metric="${_key##--linear-metric=}"
        ;;
      --linear-shrink-factors)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_linear_shrink_factors="$2"
        shift
        ;;
      --linear-shrink-factors=*)
        _arg_linear_shrink_factors="${_key##--linear-shrink-factors=}"
        ;;
      --linear-smoothing-sigmas)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_linear_smoothing_sigmas="$2"
        shift
        ;;
      --linear-smoothing-sigmas=*)
        _arg_linear_smoothing_sigmas="${_key##--linear-smoothing-sigmas=}"
        ;;
      --linear-convergence)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_linear_convergence="$2"
        shift
        ;;
      --linear-convergence=*)
        _arg_linear_convergence="${_key##--linear-convergence=}"
        ;;
      --final-iterations-linear)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_final_iterations_linear="$2"
        shift
        ;;
      --final-iterations-linear=*)
        _arg_final_iterations_linear="${_key##--final-iterations-linear=}"
        ;;
      --no-kmeans-transformed-linear|--kmeans-transformed-linear)
        _arg_kmeans_transformed_linear="on"
        test "${1:0:5}" = "--no-" && _arg_kmeans_transformed_linear="off"
        ;;
      --no-skip-nonlinear|--skip-nonlinear)
        _arg_skip_nonlinear="on"
        test "${1:0:5}" = "--no-" && _arg_skip_nonlinear="off"
        ;;
      --syn-control)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_syn_control="$2"
        shift
        ;;
      --syn-control=*)
        _arg_syn_control="${_key##--syn-control=}"
        ;;
      --syn-metric)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_syn_metric="$2"
        shift
        ;;
      --syn-metric=*)
        _arg_syn_metric="${_key##--syn-metric=}"
        ;;
      --syn-shrink-factors)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_syn_shrink_factors="$2"
        shift
        ;;
      --syn-shrink-factors=*)
        _arg_syn_shrink_factors="${_key##--syn-shrink-factors=}"
        ;;
      --syn-smoothing-sigmas)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_syn_smoothing_sigmas="$2"
        shift
        ;;
      --syn-smoothing-sigmas=*)
        _arg_syn_smoothing_sigmas="${_key##--syn-smoothing-sigmas=}"
        ;;
      --syn-convergence)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_syn_convergence="$2"
        shift
        ;;
      --syn-convergence=*)
        _arg_syn_convergence="${_key##--syn-convergence=}"
        ;;
      --final-iterations-nonlinear)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_final_iterations_nonlinear="$2"
        shift
        ;;
      --final-iterations-nonlinear=*)
        _arg_final_iterations_nonlinear="${_key##--final-iterations-nonlinear=}"
        ;;
      --no-histogram-matching|--histogram-matching)
        _arg_histogram_matching="on"
        test "${1:0:5}" = "--no-" && _arg_histogram_matching="off"
        ;;
      --winsorize-image-intensities)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_winsorize_image_intensities="$2"
        shift
        ;;
      --winsorize-image-intensities=*)
        _arg_winsorize_image_intensities="${_key##--winsorize-image-intensities=}"
        ;;
      --no-reproducibility|--reproducibility)
        _arg_reproducibility="on"
        test "${1:0:5}" = "--no-" && _arg_reproducibility="off"
        ;;
      --random-seed)
        test $# -lt 2 && die "Missing value for the optional argument '$_key'." 1
        _arg_random_seed="$2"
        shift
        ;;
      --random-seed=*)
        _arg_random_seed="${_key##--random-seed=}"
        ;;
      --no-fast|--fast)
        _arg_fast="on"
        test "${1:0:5}" = "--no-" && _arg_fast="off"
        ;;
      --no-float|--float)
        _arg_float="on"
        test "${1:0:5}" = "--no-" && _arg_float="off"
        ;;
      --no-float-linear|--float-linear)
        _arg_float_linear="on"
        test "${1:0:5}" = "--no-" && _arg_float_linear="off"
        ;;
      --no-float-nonlinear|--float-nonlinear)
        _arg_float_nonlinear="on"
        test "${1:0:5}" = "--no-" && _arg_float_nonlinear="off"
        ;;
      -c|--no-clobber|--clobber)
        _arg_clobber="on"
        test "${1:0:5}" = "--no-" && _arg_clobber="off"
        ;;
      -c*)
        _arg_clobber="on"
        _next="${_key##-c}"
        if test -n "$_next" -a "$_next" != "$_key"
        then
          { begins_with_short_option "$_next" && shift && set -- "-c" "-${_next}" "$@"; } || die "The short option '$_key' can't be decomposed to ${_key:0:2} and -${_key:2}, because ${_key:0:2} doesn't accept value and '-${_key:2:1}' doesn't correspond to a short option."
        fi
        ;;
      -v|--no-verbose|--verbose)
        _arg_verbose="on"
        test "${1:0:5}" = "--no-" && _arg_verbose="off"
        ;;
      -v*)
        _arg_verbose="on"
        _next="${_key##-v}"
        if test -n "$_next" -a "$_next" != "$_key"
        then
          { begins_with_short_option "$_next" && shift && set -- "-v" "-${_next}" "$@"; } || die "The short option '$_key' can't be decomposed to ${_key:0:2} and -${_key:2}, because ${_key:0:2} doesn't accept value and '-${_key:2:1}' doesn't correspond to a short option."
        fi
        ;;
      -d|--no-debug|--debug)
        _arg_debug="on"
        test "${1:0:5}" = "--no-" && _arg_debug="off"
        ;;
      -d*)
        _arg_debug="on"
        _next="${_key##-d}"
        if test -n "$_next" -a "$_next" != "$_key"
        then
          { begins_with_short_option "$_next" && shift && set -- "-d" "-${_next}" "$@"; } || die "The short option '$_key' can't be decomposed to ${_key:0:2} and -${_key:2}, because ${_key:0:2} doesn't accept value and '-${_key:2:1}' doesn't correspond to a short option."
        fi
        ;;
      *)
        _last_positional="$1"
        _positionals+=("$_last_positional")
        _positionals_count=$((_positionals_count + 1))
        ;;
    esac
    shift
  done
}


handle_passed_args_count()
{
  local _required_args_string="'movingfile', 'fixedfile' and 'outputbasename'"
  test "${_positionals_count}" -ge 3 || _PRINT_HELP=yes die "FATAL ERROR: Not enough positional arguments - we require exactly 3 (namely: $_required_args_string), but got only ${_positionals_count}." 1
  test "${_positionals_count}" -le 3 || _PRINT_HELP=yes die "FATAL ERROR: There were spurious positional arguments --- we expect exactly 3 (namely: $_required_args_string), but got ${_positionals_count} (the last one was: '${_last_positional}')." 1
}


assign_positional_args()
{
  local _positional_name _shift_for=$1
  _positional_names="_arg_movingfile _arg_fixedfile _arg_outputbasename "

  shift "$_shift_for"
  for _positional_name in ${_positional_names}
  do
    test $# -gt 0 || break
    eval "$_positional_name=\${1}" || die "Error during argument parsing, possibly an Argbash bug." 1
    shift
  done
}

parse_commandline "$@"
handle_passed_args_count
assign_positional_args 1 "${_positionals[@]}"

# OTHER STUFF GENERATED BY Argbash
# Validation of values


### END OF CODE GENERATED BY Argbash (sortof) ### ])
# [ <-- needed because of Argbash

set -uo pipefail
set -eE -o functrace

### BASH HELPER FUNCTIONS ###
# Stolen from https://github.com/kvz/bash3boilerplate

# Set magic variables for current file, directory, os, etc.
__dir="$(cd "$(dirname "${BASH_SOURCE[${__b3bp_tmp_source_idx:-0}]}")" && pwd)"
__file="${__dir}/$(basename "${BASH_SOURCE[${__b3bp_tmp_source_idx:-0}]}")"
__base="$(basename "${__file}" .sh)"
# shellcheck disable=SC2034,SC2015
__invocation="$(printf %q "${__file}")$( (($#)) && printf ' %q' "$@" || true)"

if [[ ${_arg_debug} == "on" ]]; then
  LOG_LEVEL=7
  set -x
else
  LOG_LEVEL=6
fi

function __b3bp_log() {
  local log_level="${1}"
  shift

  # shellcheck disable=SC2034
  local color_debug="\\x1b[35m" #]
  # shellcheck disable=SC2034
  local color_info="\\x1b[32m" #]
  # shellcheck disable=SC2034
  local color_notice="\\x1b[34m" #]
  # shellcheck disable=SC2034
  local color_warning="\\x1b[33m" #]
  # shellcheck disable=SC2034
  local color_error="\\x1b[31m" #]
  # shellcheck disable=SC2034
  local color_critical="\\x1b[1;31m" #]
  # shellcheck disable=SC2034
  local color_alert="\\x1b[1;37;41m" #]
  # shellcheck disable=SC2034
  local color_failure="\\x1b[1;4;5;37;41m" #]

  local colorvar="color_${log_level}"

  local color="${!colorvar:-${color_error}}"
  local color_reset="\\x1b[0m" #]

  if [[ "${NO_COLOR:-}" = "true" ]] || { [[ "${TERM:-}" != "xterm"* ]] && [[ "${TERM:-}" != "screen"* ]]; } || [[ ! -t 2 ]]; then
    if [[ "${NO_COLOR:-}" != "false" ]]; then
      # Don't use colors on pipes or non-recognized terminals
      color=""
      color_reset=""
    fi
  fi

  # all remaining arguments are to be printed
  local log_line=""

  while IFS=$'\n' read -r log_line; do
    echo -e "$(date -u +"%Y-%m-%d %H:%M:%S UTC") ${color}$(printf "[%9s]" "${log_level}")${color_reset} ${log_line}" 1>&2
  done <<<"${@:-}"
}

function failure() {
  __b3bp_log failure "${@}"
  exit 1
}
function alert() {
  [[ "${LOG_LEVEL:-0}" -ge 1 ]] && __b3bp_log alert "${@}"
  true
}
function critical() {
  [[ "${LOG_LEVEL:-0}" -ge 2 ]] && __b3bp_log critical "${@}"
  true
}
function error() {
  [[ "${LOG_LEVEL:-0}" -ge 3 ]] && __b3bp_log error "${@}"
  true
}
function warning() {
  [[ "${LOG_LEVEL:-0}" -ge 4 ]] && __b3bp_log warning "${@}"
  true
}
function notice() {
  [[ "${LOG_LEVEL:-0}" -ge 5 ]] && __b3bp_log notice "${@}"
  true
}
function info() {
  [[ "${LOG_LEVEL:-0}" -ge 6 ]] && __b3bp_log info "${@}"
  true
}
function debug() {
  [[ "${LOG_LEVEL:-0}" -ge 7 ]] && __b3bp_log debug "${@}"
  true
}

function calc() { awk "BEGIN{ printf $* }"; }
function round() { awk "BEGIN{ printf \"%.0f\", ($*) }"; }

# Return true signed "<min> <max>" of an image via PrintHeader.
# ANTs' MeasureMinMaxMean compares absolute magnitudes (fabs), reporting near-zero Min and negative
# Max on zero-crossing signed images such as [-0.5, +0.5] MP2RAGE UNIT1 or [-1000, +3000] CT.
image_min_max() {
  local img="$1"
  PrintHeader "${img}" | sed -n 's/.*Intensity Range[[:space:]]*:[[:space:]]*\[\([^,]*\),[[:space:]]*\([^]]*\)\].*/\1 \2/p' | head -n 1
}

# Compute data-driven Mattes Mutual Information joint-histogram bin counts per shrink level.
#
# Intent:
#   Select a bin count B in [16, 32] for each shrink level s so the B x B joint PDF estimated by
#   itkMattesMutualInformationImageToImageMetricv4 (via cubic B-spline Parzen windowing) has enough
#   voxels per cell on coarse/small grids (floor = 16) without over-fragmenting intensity modes on
#   fine grids (cap = 32). Capping at 32 (1,024 joint cells) rather than 64 (4,096 cells) avoids
#   spiky multi-modal Parzen derivatives when unmasked scans contain smooth B1 bias-field ramps,
#   and cuts joint-PDF evaluation overhead by ~4x while matching standard ANTs conventions.
#
# Implementation:
#   1. Replicates ANTs' internal anisotropic virtual-domain downsampling logic from
#      itkantsRegistrationHelper.hxx (CalculateShrinkFactorsPerDimension): given scalar shrink s,
#      each axis i is shrunk by s_i = max(1, int(s * d_min / fsp[i] + 0.5)), keeping thick-slice
#      axes unshrunk (s_i = 1) until in-plane spacing catches up. Using the resulting true virtual
#      voxel count V_s = prod_i floor(fsz[i] / s_i) prevents severe underestimation of V_s on 2D
#      thick-slice acquisitions.
#   2. Combines two upper bounds in a single awk pass:
#      - Occupancy bound B_stat = floor(sqrt(V_s / alpha)) requiring >= alpha = 20 samples per
#        joint histogram cell on average (V_s >= alpha * B^2).
#      - Scott's normal reference rule B_scott = ceil((max - min) / (3.5 * sd * V_s^(-1/3))) to
#        avoid empty bins on quantized or low-dynamic-range images.
#
# Usage:   compute_mi_bins <fixed_image> <shrink1> [shrink2 ...]
# Echoes:  space-separated integer bin counts, one per shrink level, in input order.
compute_mi_bins() {
    local fixed="$1"; shift
    local shrink_levels=("$@")

    local alpha=20   # Minimum average virtual-domain voxels per joint-PDF cell (B x B)
    local floor=16   # Minimum bins needed for cubic B-spline Parzen support (4 bins per kernel)
    local cap=32     # Maximum bins to keep joint histograms smooth under MRI bias fields

    local out max min sd dims sp
    out=$(MeasureMinMaxMean 3 "$fixed")
    sd=$(echo "$out" | sed -n 's/.*SD : \([0-9.eE+-]*\).*/\1/p')
    read -r min max < <(image_min_max "$fixed") || true
    min=${min:-0}; max=${max:-1}

    dims=$(PrintHeader "$fixed" 2)
    sp=$(PrintHeader "$fixed" 1)

    awk -v dims="$dims" -v sp="$sp" -v mx="$max" -v mn="$min" -v sd="$sd" \
        -v alpha="$alpha" -v b_floor="$floor" -v b_cap="$cap" -v s_list="${shrink_levels[*]}" '
    BEGIN {
        split(dims, fsz, "x")
        split(sp, fsp, "x")
        d_min = fsp[1]
        for (i = 2; i <= 3; i++) if (fsp[i] < d_min) d_min = fsp[i]
        range = mx - mn
        n_s = split(s_list, s_arr, " ")
        out_str = ""
        for (j = 1; j <= n_s; j++) {
            s = s_arr[j] + 0
            # Compute exact ANTs virtual-domain voxel count V_s at scalar shrink factor s
            V_s = 1.0
            for (i = 1; i <= 3; i++) {
                si = int(s * d_min / fsp[i] + 0.5)
                if (si < 1) si = 1
                ni = int(fsz[i] / si)
                if (ni < 1) ni = 1
                V_s *= ni
            }
            B_stat = int(sqrt(V_s / alpha))
            if (sd <= 0) {
                B_scott = 999
            } else {
                delta = 3.5 * sd / (V_s ^ (1.0 / 3.0))
                b = range / delta
                B_scott = (b == int(b)) ? int(b) : int(b) + 1
            }
            B = (B_stat < B_scott) ? B_stat : B_scott
            if (B < b_floor) B = b_floor
            if (B > b_cap) B = b_cap
            out_str = (j == 1) ? B : (out_str " " B)
        }
        print out_str
    }'
}

# Generate coarse-to-fine scale-space pyramid levels jointly from fixed and moving image geometry.
#
# Design Principles:
#   1. Joint Fixed + Moving Scale Bounds:
#      - Coarsest scale (s_max) is bounded by the physical field-of-view and per-axis voxel count of
#        BOTH images so neither image collapses below the minimum grid support required for 3D finite-
#        difference gradients and B-spline/neighborhood stencils.
#      - Finest scale (s_min) is set by the Nyquist limit of the coarser image so the optimizer does
#        not spend expensive fine-grid iterations fitting interpolated sub-voxel noise when a low-res
#        moving image (e.g., EPI or thick-slice scan) is registered to a high-res template.
#   2. ANTs-Aware Anisotropic Virtual Grid Modeling:
#      - antsRegistration accepts a single integer shrink factor s per level and internally computes
#        anisotropic per-axis shrinks s_i = max(1, int(s * d_f_min / fsp[i] + 0.5)) via
#        CalculateShrinkFactorsPerDimension (itkantsRegistrationHelper.hxx). Simulating s_i per axis
#        (instead of pairing min_i(size[i]) with min_i(spacing[i])) allows thick-slice 2D/slab scans
#        to downsample in-plane while keeping thin slice stacks intact (s_z = 1).
#   3. Sensible Half-Octave Scale-Space Steps & Isotropic Physical (mm) Smoothing:
#      - Selects shrink factors from a ~half-octave geometric progression (1, 2, 3, 4, 6, 8, 12, 16, 24)
#        with minimum step ratio >= 1.25x, preventing both coarse-to-fine jumps >2x and redundant
#        integer shrinks with near-identical smoothing.
#      - Computes isotropic Gaussian smoothing sigmas in physical millimeters (mm) via quadrature PSF
#        matching to the effective virtual step max(s, R) * d_f_min. Unlike voxel-unit smoothing (vox),
#        which blurs thick slices disproportionately and blurs fixed vs moving images by different
#        physical widths when their native spacings differ (itkImageRegistrationMethodv4.hxx), mm
#        smoothing matches both images at identical isotropic physical spatial bandwidths.
#
# Detect decimal (10^n, |n| >= 1) physical header unit mismatches between fixed and moving images
# (e.g., 25 um = "25 mm" Allen CCF rodent atlases vs 0.03-0.1 mm NIfTIs, or 10x SPM-scaled headers)
# without misfiring on legitimate small-FOV ROI crops, thin slabs, or whole-body-to-brain pairs.
#
# Output: "gm_fixed_fov gm_moving_fov fov_ratio unit_ratio has_unit_mismatch"
#
# In 'auto' mode, a unit mismatch is flagged ONLY when:
#   1. Geometric-mean FOV ratio is within 0.30 dex (~2.0x) of a decimal power 10^n (|n| >= 1), AND
#   2. Geometric-mean voxel-spacing ratio moves in the same direction (same sign as n), has
#      magnitude >= 0.50 dex (>= 3.16x spacing ratio, rejecting same- or 2x-resolution crops/slabs),
#      and lies within 0.70 dex (~5x) of 10^n (accommodating normal resolution differences).
# Callers can disable automatic detection with '--unit-scale none' (or '1') or force a factor.
detect_unit_mismatch() {
  local f_sz="$1"
  local f_sp="$2"
  local m_sz="$3"
  local m_sp="$4"
  local opt="${5:-auto}"

  awk -v f_sz="$f_sz" -v f_sp="$f_sp" -v m_sz="$m_sz" -v m_sp="$m_sp" -v opt="$opt" '
  BEGIN {
    split(f_sz, fsz, "x"); split(f_sp, fsp, "x")
    split(m_sz, msz, "x"); split(m_sp, msp, "x")
    gf = (fsz[1]*fsp[1] * fsz[2]*fsp[2] * fsz[3]*fsp[3]) ^ (1.0 / 3.0)
    gm = (msz[1]*msp[1] * msz[2]*msp[2] * msz[3]*msp[3]) ^ (1.0 / 3.0)
    spf = (fsp[1] * fsp[2] * fsp[3]) ^ (1.0 / 3.0)
    spm = (msp[1] * msp[2] * msp[3]) ^ (1.0 / 3.0)
    r = (gf > 0) ? (gm / gf) : 1.0
    sr = (spf > 0) ? (spm / spf) : 1.0
    ur = 1.0
    um = 0
    if (opt == "none") {
      ur = 1.0; um = 0
    } else if (opt != "auto") {
      ur = opt + 0.0
      um = (ur > 0 && (ur > 1.000001 || ur < 0.999999)) ? 1 : 0
      if (um == 0) ur = 1.0
    } else if (r > 0 && sr > 0) {
      log_r = log(r) / log(10.0)
      n10 = (log_r >= 0) ? int(log_r + 0.5) : int(log_r - 0.5)
      diff_fov = log_r - n10
      if (diff_fov < 0) diff_fov = -diff_fov
      log_sp = log(sr) / log(10.0)
      abs_sp = (log_sp < 0) ? -log_sp : log_sp
      diff_sp = log_sp - n10
      if (diff_sp < 0) diff_sp = -diff_sp
      same_dir = ((n10 > 0 && log_sp > 0) || (n10 < 0 && log_sp < 0))
      if (n10 != 0 && diff_fov <= 0.30 && same_dir && abs_sp >= 0.50 && diff_sp <= 0.70) {
        ur = 10.0 ^ n10
        um = 1
      }
    }
    printf "%.8g %.8g %.8g %.8g %d\n", gf, gm, r, ur, um
  }'
}

# Usage:
#   scale_space_params <mode:linear|syn> <fixed_size> <fixed_spacing> <moving_size> <moving_spacing> <close:on|off> <rough:on|off> [unit_scale_opt]
# Echoes (one level per line, sorted coarse-to-fine):
#   "<shrink> <sigma_mm> <rel_shrink> <virt_voxels>"
scale_space_params() {
  local mode=${1:-linear}
  local f_size=$2
  local f_spacing=$3
  local m_size=${4:-$f_size}
  local m_spacing=${5:-$f_spacing}
  local close=${6:-off}
  local rough=${7:-off}
  local unit_opt=${8:-${effective_unit_scale:-${_arg_unit_scale:-auto}}}
  local _gf _gm _fr unit_ratio has_um
  read -r _gf _gm _fr unit_ratio has_um < <(detect_unit_mismatch "$f_size" "$f_spacing" "$m_size" "$m_spacing" "$unit_opt")

  # Note: avoid naming awk variables 'close' (collides with gawk builtin close())
  awk -v mode="$mode" -v f_size="$f_size" -v f_sp="$f_spacing" \
      -v m_size="$m_size" -v m_sp="$m_spacing" \
      -v is_close="$close" -v is_rough="$rough" \
      -v unit_ratio="$unit_ratio" -v has_um="$has_um" '
  BEGIN {
    fwhm_to_sigma = 2.0 * sqrt(2.0 * log(2.0))
    split(f_size, fsz, "x")
    split(f_sp, fsp, "x")
    split(m_size, msz, "x")
    split(m_sp, msp, "x")

    # Compute minimum voxel spacing (highest native resolution axis) and per-axis physical FOV
    d_f_min = fsp[1]
    d_m_min = msp[1]
    for (i = 1; i <= 3; i++) {
      if (fsp[i] < d_f_min) d_f_min = fsp[i]
      if (msp[i] < d_m_min) d_m_min = msp[i]
      ffov[i] = fsz[i] * fsp[i]
      mfov[i] = msz[i] * msp[i]
    }

    if (has_um == 1 && unit_ratio > 0) {
      eff_m_min = d_m_min / unit_ratio
      for (i = 1; i <= 3; i++) eff_mfov[i] = mfov[i] / unit_ratio
    } else {
      eff_m_min = d_m_min
      for (i = 1; i <= 3; i++) eff_mfov[i] = mfov[i]
    }

    # Finest meaningful fixed shrink factor s_min:
    # ANTs evaluates metrics on the fixed virtual grid (effective finest spacing = s * d_f_min).
    # Advance s_min when moving/fixed spacing ratio R = eff_m_min / d_f_min exceeds the geometric
    # midpoint sqrt(s * (s + 1)), matching finest virtual spacing to the coarser image Nyquist limit
    # (e.g., s_min=1 for R < 1.41, s_min=2 for 1.41 <= R < 2.45, s_min=3 for 2.45 <= R < 3.46).
    R = (d_f_min > 0) ? (eff_m_min / d_f_min) : 1.0
    s_min = 1
    while (R >= sqrt(s_min * (s_min + 1)) && s_min < 16) {
      s_min++
    }

    # Upper shrink cap and minimum per-axis voxel support:
    # - Linear searches up to shrink 16 to capture large initial pose/FOV offsets.
    # - SyN starts after linear alignment and is restricted to max(8, 6 * s_min) (<= 16) so local
    #   diffeomorphic deformations never run at ultra-coarse whole-head scales where neighborhood CC
    #   windows span skull and cortex simultaneously.
    # - Per-axis minimum support min_vox = 12 (with total virtual grid geometric mean >= 16 voxels for
    #   linear and >= 20 voxels for SyN) allows anisotropic/slab-like 3D volumes such as 192x256x96
    #   rodent brains (virtual grid 24x32x12 = 9,216 voxels at s=8, geometric mean 21.0) to reach the
    #   8x coarse scale needed for wide-basin capture while keeping 5x5x5 CC[2] stencils well-supported.
    min_vox = 12
    if (mode == "syn") {
      max_cap = (6 * s_min > 8) ? 6 * s_min : 8
      if (max_cap > 16) max_cap = 16
      min_geom_vox = 20.0
    } else {
      max_cap = 16
      min_geom_vox = 16.0
    }

    # --close skips wide-basin coarse levels, starting at max(4, 2 * s_min) relative to s_min
    if (is_close == "on") {
      close_cap = (2 * s_min > 4) ? (2 * s_min) : 4
      if (max_cap > close_cap) max_cap = close_cap
    }

    # Find largest valid shrink s_max where BOTH fixed and moving grids retain adequate 3D support:
    # - Fixed axis i (shrunk by ANTs per-axis factor si) must keep >= 12 voxels on normal axes;
    #   thin-slab axes (native fsz[i] < 12) are protected so they shrink by at most 2x (floor >= 4).
    # - When s > s_min, require geometric-mean virtual grid size V_s^(1/3) >= min_geom_vox (16 for
    #   linear 6-7 DOF estimation; 20 for SyN 5x5x5 CC[2] + 3-vox Gaussian regularization).
    # - Moving FOV along normal axes (msz[i] >= 12) must span at least 12 virtual steps (s * d_f_min)
    #   so partial-FOV / cropped moving scans do not collapse to a few voxels inside a large template.
    s_max = s_min
    for (s = 1; s <= max_cap; s++) {
      ok_f = 1
      V_s = 1.0
      for (i = 1; i <= 3; i++) {
        si = int(s * d_f_min / fsp[i] + 0.5)
        if (si < 1) si = 1
        fg = int(fsz[i] / si)
        if (fg < 1) fg = 1
        V_s *= fg
        if (fsz[i] >= min_vox) {
          if (fg < min_vox) ok_f = 0
        } else {
          half_sz = int((fsz[i] + 1) / 2)
          req = (half_sz > 4) ? half_sz : 4
          if (fg < req) ok_f = 0
        }
      }
      virt_vol[s] = V_s
      if (s > s_min) {
        if ((V_s ^ (1.0 / 3.0)) < min_geom_vox) ok_f = 0
      }

      step = s * d_f_min
      ok_m = 1
      for (i = 1; i <= 3; i++) {
        if (msz[i] >= min_vox && (eff_mfov[i] / step) < min_vox) {
          ok_m = 0
        }
      }

      if (ok_f && ok_m) {
        if (s > s_max) s_max = s
      } else if (s > s_min) {
        break
      }
    }

    # Populate virt_vol[s_min] if very small images exited the s-search loop before reaching s_min
    if (!(s_min in virt_vol)) {
      V_s = 1.0
      for (i = 1; i <= 3; i++) {
        si = int(s_min * d_f_min / fsp[i] + 0.5)
        if (si < 1) si = 1
        fg = int(fsz[i] / si)
        if (fg < 1) fg = 1
        V_s *= fg
      }
      virt_vol[s_min] = V_s
    }

    # --rough stops early before fine-resolution levels (at max(3, 2 * s_min), clamped to s_max),
    # while preserving orig_s_min for rel = s / orig_s_min so retained coarse levels keep their
    # full default iteration budgets rather than weakening the coarse alignment.
    orig_s_min = s_min
    if (is_rough == "on") {
      rough_min = (2 * s_min > 3) ? (2 * s_min) : 3
      s_min = (rough_min < s_max) ? rough_min : s_max
    }
    if (s_min > s_max) s_min = s_max

    # Select pyramid shrinks from a ~half-octave geometric ladder between s_min and s_max.
    # Requiring each step >= 1.25x previous (>= 1.30x when appending s_max) ensures well-spaced
    # spatial bandwidths without redundant adjacent shrinks.
    n_cand = split("1 2 3 4 6 8 12 16 24", cands, " ")
    k = 0
    levels[++k] = s_min
    for (j = 1; j <= n_cand; j++) {
      c = cands[j] + 0
      if (c > s_min && c <= s_max && c >= (1.25 * levels[k])) {
        levels[++k] = c
      }
    }
    if (s_max > levels[k] && s_max >= (1.30 * levels[k])) {
      levels[++k] = s_max
    }

    # Emit pyramid levels coarse-to-fine with physical-space (mm) anti-aliasing Gaussian sigmas:
    # - Modeling native resolution d_f_min as Gaussian PSF sigma_0 = d_f_min / (2*sqrt(2*ln2)) and
    #   target scale eff_s = max(s, R) as FWHM = eff_s * d_f_min, quadrature PSF matching gives:
    #     sigma_mm = (sqrt(eff_s^2 - 1) / (2*sqrt(2*ln2))) * d_f_min.
    # - At full resolution (s == 1) when moving resolution is comparable or finer (R <= 1.25), emit
    #   sigma_mm = 0 so ITK skips Gaussian smoothing completely and aligns crisp native edges.
    # - When R > 1.25, retaining eff_s = R at s_min prevents sharp fixed edges from aliasing against
    #   coarser moving voxels.
    for (j = k; j >= 1; j--) {
      s = levels[j]
      if (s == 1 && R <= 1.25) {
        sig = 0.0
      } else {
        eff_s = (s > R) ? s : R
        sq = eff_s * eff_s - 1.0
        sig = (sq > 0) ? ((sqrt(sq) / fwhm_to_sigma) * d_f_min) : 0.0
      }
      rel = s / orig_s_min
      printf "%d %.4f %.4f %.0f\n", s, sig, rel, virt_vol[s]
    }
  }'
}

# Add handler for failure to show where things went wrong (sent to stderr so command substitutions
# never capture error tracebacks into CLI argument strings)
failure_handler() {
  local lineno=$2
  local fn=$3
  local exitstatus=$4
  local msg=$5
  local lineno_fns=${1% 0}
  if [[ "$lineno_fns" != "0" ]]; then
    lineno="${lineno} ${lineno_fns}"
  fi
  echo "${BASH_SOURCE[1]}:${fn}[${lineno}] Failed with status ${exitstatus}: $msg" >&2
}
trap 'failure_handler "${BASH_LINENO[*]}" "$LINENO" "${FUNCNAME[*]:-script}" "$?" "$BASH_COMMAND"' ERR

# Build antsRegistration --shrink-factors, --smoothing-sigmas (in mm), and --convergence arguments
# for the nonlinear SyN stage from joint fixed+moving geometry.
#
# Iteration schedule:
#   Scales iterations linearly with relative scale rel = s / s_min: iter = round(final_iterations * rel),
#   capped at max(100, final_iterations). Coarse levels contain O(1/rel^3) fewer voxels and cheap fast
#   iterations to propagate medium-range warps, while finest-scale SyN (rel = 1) dominates wall-clock
#   runtime (~65% of nonlinear cost) and converges cleanly within ~15 steps after half-octave warm-starts.
function make_syn_pyramid {
  local fixed_size=""
  local fixed_spacing=""
  local moving_size=""
  local moving_spacing=""
  local min_spacing=""
  local min_length=""
  local convergence=""
  local final_iterations=15
  local rough="off"
  local close="off"

  while [[ $# -gt 0 ]]; do
    [[ -z "$1" ]] && shift && continue

    case "$1" in
    --fixed-size)
      fixed_size="$2"
      shift 2
      ;;
    --fixed-spacing)
      fixed_spacing="$2"
      shift 2
      ;;
    --moving-size)
      moving_size="$2"
      shift 2
      ;;
    --moving-spacing)
      moving_spacing="$2"
      shift 2
      ;;
    --min-spacing)
      min_spacing="$2"
      shift 2
      ;;
    --min-length)
      min_length="$2"
      shift 2
      ;;
    --convergence)
      convergence="$2"
      shift 2
      ;;
    --final-iterations)
      final_iterations="$2"
      shift 2
      ;;
    --rough | --no-rough)
      rough="on"
      [[ "$1" == "--no-rough" ]] && rough="off"
      shift
      ;;
    --close | --no-close)
      close="on"
      [[ "$1" == "--no-close" ]] && close="off"
      shift
      ;;
    *)
      [[ -n "$1" ]] && echo "Error: Unknown option $1" >&2 && return 1
      shift
      ;;
    esac
  done

  # Backwards-compatible fallback for standalone callers supplying scalar --min-length / --min-spacing
  if [[ -z "$fixed_size" && -n "$min_length" ]]; then
    fixed_size="${min_length}x${min_length}x${min_length}"
  fi
  if [[ -z "$fixed_spacing" && -n "$min_spacing" ]]; then
    fixed_spacing="${min_spacing}x${min_spacing}x${min_spacing}"
  fi
  [[ -z "$moving_size" ]] && moving_size="$fixed_size"
  [[ -z "$moving_spacing" ]] && moving_spacing="$fixed_spacing"

  if [[ -z "$fixed_spacing" ]] || [[ -z "$fixed_size" ]] || [[ -z "$convergence" ]]; then
    echo "Error: Required geometry and --convergence parameters must be provided" >&2
    return 1
  fi

  local params
  params=$(scale_space_params syn "$fixed_size" "$fixed_spacing" "$moving_size" "$moving_spacing" "$close" "$rough")

  if [[ -z "$params" ]]; then
    echo "Error: No registration levels remain" >&2
    return 1
  fi

  local shrinks=""
  local smooths=""
  local iterations=""
  local max_iter_cap=100
  ((final_iterations > max_iter_cap)) && max_iter_cap=$final_iterations

  local s sigma rel vvol iter
  while read -r s sigma rel vvol; do
    [[ -z "$s" ]] && continue
    shrinks+="${s}x"
    smooths+="${sigma}x"
    iter=$(round "${final_iterations} * ${rel}")
    ((iter > max_iter_cap)) && iter=$max_iter_cap
    ((iter < 1)) && iter=1
    iterations+="${iter}x"
  done <<<"$params"

  echo --shrink-factors ${shrinks%x} \\
  echo --smoothing-sigmas ${smooths%x}mm \\
  echo --convergence [ ${iterations%x},${convergence},10 ]
}

# Build multi-stage linear antsRegistration arguments (--transform, --metric, --shrink-factors,
# --smoothing-sigmas in mm, --convergence, and --masks) using progressive parameter release.
#
# Core Strategy (Progressive DOF Release Across Scale Space):
#   Optimizing all 12 affine DOFs simultaneously at coarse scales is ill-conditioned—especially on
#   unmasked scans with B1 bias fields, thick necks, or cropped FOVs, where unconstrained anisotropic
#   zoom/shear stretches brain tissue to match outer head/neck envelopes (det(A) >> 1.5). Instead,
#   transform parameters are unlocked gradually as spatial bandwidth sharpens (with a scale- and
#   unit-homogeneous optimizer step size lin_step = clamp(gm_fixed_fov / 1800, 0.1 * d_f_min, 1.0 * d_f_min)):
#     1. Rigid[lin_step] (6 DOF: 3 rotation + 3 translation) at coarse scales (s >= aff_hi on
#        multi-octave pyramids, or coarse relative scales on compact pyramids): locks scale and shear
#        while global pose is captured on smooth whole-head intensity envelopes. Guaranteed to run
#        first even on 1- or 2-level pyramids.
#     2. Similarity[lin_step] (7 DOF: rigid + 1 isotropic global zoom) at intermediate scales
#        (bounded by s <= sim_hi ~ s_max/2): absorbs global brain/head size differences with a single
#        scalar scale only after internal skull/cortical boundaries are resolved.
#     3. Affine[lin_step] (12 DOF: full translation + rotation + anisotropic scale + shear) at fine
#        scales (s <= aff_hi ~ s_max/2.5): cortical/ventricular/skull boundaries are sharp enough to
#        constrain all 12 DOFs cleanly without affine blow-up.
#   Adjacent transform stages overlap by 1 shrink factor so newly unlocked DOFs settle at a familiar
#   smoothing bandwidth before stepping to a sharper gradient landscape.
function make_affine_pyramid {
  local fixed_size=""
  local fixed_spacing=""
  local moving_size=""
  local moving_spacing=""
  local min_spacing=""
  local min_length=""
  local number_of_image_pairs="1"
  local convergence=""
  local final_iterations=50
  local rough="off"
  local close="off"
  local masked="off"
  local mask_all="off"
  local fixed_image=""
  local reg_type="affine"
  local weights_arg=""
  local weights_arr
  local linear_metric="Mattes"
  local linear_shrink_factors=""
  local linear_smoothing_sigmas=""
  local linear_convergence=""

  while [[ $# -gt 0 ]]; do
    case "$1" in
    --fixed-size)
      fixed_size="$2"
      shift 2
      ;;
    --fixed-spacing)
      fixed_spacing="$2"
      shift 2
      ;;
    --moving-size)
      moving_size="$2"
      shift 2
      ;;
    --moving-spacing)
      moving_spacing="$2"
      shift 2
      ;;
    --min-spacing)
      min_spacing="$2"
      shift 2
      ;;
    --min-length)
      min_length="$2"
      shift 2
      ;;
    --number-of-image-pairs)
      number_of_image_pairs="$2"
      shift 2
      ;;
    --convergence)
      convergence="$2"
      shift 2
      ;;
    --final-iterations)
      final_iterations="$2"
      shift 2
      ;;
    --weights)
      weights_arg="$2"
      shift 2
      ;;
    --rough | --no-rough)
      rough="on"
      [[ "$1" == "--no-rough" ]] && rough="off"
      shift
      ;;
    --close | --no-close)
      close="on"
      [[ "$1" == "--no-close" ]] && close="off"
      shift
      ;;
    --reg-type)
      reg_type="$2"
      shift 2
      ;;
    --linear-metric)
      linear_metric="$2"
      shift 2
      ;;
    --linear-shrink-factors)
      linear_shrink_factors="$2"
      shift 2
      ;;
    --linear-smoothing-sigmas)
      linear_smoothing_sigmas="$2"
      shift 2
      ;;
    --linear-convergence)
      linear_convergence="$2"
      shift 2
      ;;
    --masked)
      masked="on"
      shift
      ;;
    --mask-all)
      mask_all="on"
      shift
      ;;
    --fixed-image)
      fixed_image="$2"
      shift 2
      ;;
    *)
      [[ -z "$1" ]] && shift && continue
      echo "Error: Unknown option $1" >&2
      return 1
      ;;
    esac
  done

  if [[ -n "${weights_arg:-}" ]]; then
    IFS=',' read -r -a weights_arr <<<"${weights_arg}"
  else
    weights_arr=(1)
  fi

  # Compute a strictly scale- and unit-homogeneous linear optimizer step size for Rigid/Similarity/Affine:
  # In antsRegistration (itkantsRegistrationHelper.hxx L1475 + itkGradientDescentOptimizerv4.hxx L271),
  # the bracket parameter in 'Rigid[ step ]' sets m_MaximumStepSizeInPhysicalUnits = step in header
  # units. Setting st = gm_fixed_fov / 1800 clamped into [0.1 * d_f_min, 1.0 * d_f_min] satisfies exact
  # unit homogeneity st(k * sp) = k * st(sp) for all k > 0: it evaluates to ~0.10 mm on ~180 mm human
  # MRI while scaling proportionally on rodent micro-MRI (0.03 mm -> 0.0067 mm) and um-unit NRRDs
  # (25 um -> 6.0 um) regardless of which image serves as the fixed reference domain.
  local lin_step="0.1"
  if [[ -n "${fixed_spacing:-}" && -n "${fixed_size:-}" ]]; then
    lin_step=$(awk -v f_sz="$fixed_size" -v f_sp="$fixed_spacing" '
    BEGIN {
      split(f_sz, fsz, "x"); split(f_sp, fsp, "x")
      dmin = fsp[1]
      for (i = 2; i <= 3; i++) if (fsp[i] < dmin) dmin = fsp[i]
      gf = (fsz[1]*fsp[1] * fsz[2]*fsp[2] * fsz[3]*fsp[3]) ^ (1.0 / 3.0)
      lo = 0.1 * dmin
      hi = 1.0 * dmin
      st = gf / 1800.0
      if (st < lo) st = lo
      if (st > hi) st = hi
      printf "%.6g", st
    }')
  fi

  # Manual override path: when the caller explicitly specifies all three linear pyramid strings
  # (--linear-shrink-factors, --linear-smoothing-sigmas, --linear-convergence), emit a single stage
  # honoring those exact schedules while still computing data-driven Mattes MI bins and setting
  # useGradientFilter=0 (trailing ',0' in --metric) to skip redundant 3D Gaussian gradient volumes.
  if [[ -n "${linear_shrink_factors:-}" && -n "${linear_smoothing_sigmas:-}" && -n "${linear_convergence:-}" ]]; then
    local single_transform
    if [[ "${reg_type}" == "rigid" || "${reg_type}" == "lsq6" ]]; then
      single_transform="Rigid[ ${lin_step} ]"
    elif [[ "${reg_type}" == "similarity" || "${reg_type}" == "lsq9" ]]; then
      single_transform="Similarity[ ${lin_step} ]"
    else
      single_transform="Affine[ ${lin_step} ]"
    fi

    local bins=32
    if [[ "${linear_metric}" == "Mattes" && -n "${fixed_image:-}" ]]; then
      IFS='x' read -r -a override_shrinks <<< "${linear_shrink_factors}"
      local -a bin_arr=()
      read -r -a bin_arr < <(compute_mi_bins "${fixed_image}" "${override_shrinks[@]}")
      bins="${bin_arr[0]}"
    fi

    echo --transform ${single_transform} \\
    for ((imagenum = 0; imagenum < number_of_image_pairs; imagenum++)); do
      echo "--metric ${linear_metric}[ \${fixedfile$((imagenum + 1))},\${movingfile$((imagenum + 1))},${weights_arr[imagenum]:-1},${bins},Regular,0.25,0 ]" \\
    done
    echo --shrink-factors "${linear_shrink_factors}" \\
    echo --smoothing-sigmas "${linear_smoothing_sigmas}" \\
    echo --convergence [ "${linear_convergence}",${convergence},10 ]
    if [[ "$masked" == "on" ]]; then
      echo '--masks [ ${linear_fixedmask},${movingmask} ]'
    fi
    return 0
  fi

  # Backwards-compatible fallback for standalone callers supplying scalar --min-length / --min-spacing
  if [[ -z "$fixed_size" && -n "$min_length" ]]; then
    fixed_size="${min_length}x${min_length}x${min_length}"
  fi
  if [[ -z "$fixed_spacing" && -n "$min_spacing" ]]; then
    fixed_spacing="${min_spacing}x${min_spacing}x${min_spacing}"
  fi
  [[ -z "$moving_size" ]] && moving_size="$fixed_size"
  [[ -z "$moving_spacing" ]] && moving_spacing="$fixed_spacing"

  local params
  params=$(scale_space_params linear "$fixed_size" "$fixed_spacing" "$moving_size" "$moving_spacing" "$close" "$rough")

  if [[ -z "$params" ]]; then
    echo "Error: No registration levels remain" >&2
    return 1
  fi

  local -a all_shrinks=()
  local -A sigma_map=()
  local -A rel_map=()
  local -A vvol_map=()
  local s sigma rel vvol
  while read -r s sigma rel vvol; do
    [[ -z "$s" ]] && continue
    all_shrinks+=("$s")
    sigma_map[$s]="$sigma"
    rel_map[$s]="$rel"
    vvol_map[$s]="$vvol"
  done <<<"$params"

  local n_lvls=${#all_shrinks[@]}
  local s_max=${all_shrinks[0]}
  local s_min=${all_shrinks[-1]}
  local active_span
  active_span=$(awk -v smax="$s_max" -v smin="$s_min" 'BEGIN{printf "%.4f", (smin > 0) ? (smax / smin) : 1.0}')

  # Partition shrink levels across Rigid -> Similarity -> Affine stages with 1-scale transition
  # overlaps, and coordinate delayed mask activation:
  # - Critical scale-space insight (why DOF release must be gated by virtual grid bandwidth s_max,
  #   NOT purely r = s / s_min):
  #   When a fine fixed atlas (e.g. 0.03 mm whole-head mouse MRI, s_max = 16) is paired with a
  #   slightly coarser skull-stripped moving brain (e.g. 0.047 mm, Nyquist s_min = 2), scaling stage
  #   thresholds by s_min (4*s_min = 8, 6*s_min = 12) would unlock Similarity at s = 12 (0.36 mm,
  #   ~33 voxels across FOV) where the thin dark skull gap (~0.15 mm) is still blurred into one
  #   whole-head blob—inflating the isolated brain by >2x to fill the outer head envelope!
  #   Bounding Similarity to s <= sim_hi (~s_max/2, >=50-65 virtual voxels across high-res atlases)
  #   and Affine to s <= aff_hi (~s_max/2.5) ensures Rigid first aligns anatomy down to scales where
  #   internal cortical/ventricular/skull boundaries are resolved before scale or shear unlock.
  # - When masks are supplied without --mask-all-linear, coarse Rigid runs UNMASKED (NOMASK) so large
  #   initial displacements outside the fixed mask still receive smooth whole-image intensity gradients,
  #   then switches to MASKED before Similarity/Affine unlock scale or shear.
  local sim_hi aff_hi
  read -r sim_hi aff_hi < <(
    awk -v smax="$s_max" -v smin="$s_min" '
    BEGIN {
      sh = (1.5 * smin > 6.0) ? (1.5 * smin) : 6.0
      if (sh > smax / 2.0) sh = smax / 2.0
      if (smax == 8 && smin == 1) sh = 6.0
      ah = (1.25 * smin > 4.0) ? (1.25 * smin) : 4.0
      if (ah > smax / 2.5) ah = smax / 2.5
      if (smax == 8 && smin == 1) ah = 4.0
      if (ah < smin) ah = smin
      if (sh < ah) sh = ah
      printf "%.4f %.4f\n", sh, ah
    }'
  )

  local -a stage_transforms=()
  local -a stage_masks=()
  local -a stage_shrink_lists=()
  local default_coarse_mask
  default_coarse_mask=$( [[ "$mask_all" == "on" ]] && echo yes || echo no )

  if [[ "${reg_type}" == "rigid" || "${reg_type}" == "lsq6" ]]; then
    # Rigid-only mode: split coarse vs fine at sim_hi purely to support delayed unmasked->masked
    # transition when masks are provided without --mask-all-linear.
    local -a r_coarse=()
    local -a r_fine=()
    for s in "${all_shrinks[@]}"; do
      if awk -v s="$s" -v thr="$sim_hi" 'BEGIN{exit !(s >= thr)}'; then
        r_coarse+=("$s")
      else
        r_fine+=("$s")
      fi
    done
    if ((${#r_coarse[@]} == 0 && n_lvls >= 2)) && [[ "$masked" == "on" && "$mask_all" == "off" ]]; then
      r_coarse=("${all_shrinks[0]}")
      r_fine=("${all_shrinks[@]:1}")
    fi
    if ((${#r_coarse[@]} > 0 && ${#r_fine[@]} > 0)); then
      stage_transforms+=("Rigid[ ${lin_step} ]")
      stage_masks+=("$default_coarse_mask")
      stage_shrink_lists+=("${r_coarse[*]}")
      stage_transforms+=("Rigid[ ${lin_step} ]")
      stage_masks+=("yes")
      stage_shrink_lists+=("${r_fine[*]}")
    else
      stage_transforms+=("Rigid[ ${lin_step} ]")
      stage_masks+=("yes")
      stage_shrink_lists+=("${all_shrinks[*]}")
    fi
  elif [[ "${reg_type}" == "similarity" || "${reg_type}" == "lsq9" ]]; then
    # Similarity mode (Rigid -> Similarity): overlap at sim_hi, guaranteeing Rigid runs first even on
    # a single-level pyramid.
    if ((n_lvls == 1)); then
      stage_transforms+=("Rigid[ ${lin_step} ]")
      stage_masks+=("$default_coarse_mask")
      stage_shrink_lists+=("${all_shrinks[0]}")
      stage_transforms+=("Similarity[ ${lin_step} ]")
      stage_masks+=("yes")
      stage_shrink_lists+=("${all_shrinks[0]}")
    else
      local -a c_list=()
      local -a f_list=()
      for s in "${all_shrinks[@]}"; do
        if awk -v s="$s" -v thr="$sim_hi" 'BEGIN{exit !(s >= thr)}'; then
          c_list+=("$s")
        fi
        if awk -v s="$s" -v thr="$sim_hi" 'BEGIN{exit !(s <= thr)}'; then
          f_list+=("$s")
        fi
      done
      ((${#c_list[@]} == 0)) && c_list=("${all_shrinks[0]}")
      ((${#f_list[@]} == 0)) && f_list=("${all_shrinks[-1]}")
      stage_transforms+=("Rigid[ ${lin_step} ]")
      stage_masks+=("$default_coarse_mask")
      stage_shrink_lists+=("${c_list[*]}")
      if [[ "$masked" == "on" && "$mask_all" == "off" ]]; then
        stage_transforms+=("Rigid[ ${lin_step} ]")
        stage_masks+=("yes")
        stage_shrink_lists+=("${c_list[-1]}")
      fi
      stage_transforms+=("Similarity[ ${lin_step} ]")
      stage_masks+=("yes")
      stage_shrink_lists+=("${f_list[*]}")
    fi
  else
    # Full Affine mode (Rigid -> Similarity -> Affine):
    # - On multi-octave pyramids (s_max >= 8 and r_max >= 2.5):
    #     * Coarse Rigid:       s >= aff_hi         (e.g. 16x12x8x6x4 or 12x8x6x4)
    #     * Medium Similarity:  aff_hi <= s <= sim_hi (e.g. 6x4, bounded >= s_min so global zoom
    #                           only unlocks once inner skull/cortical boundaries are resolved)
    #     * Medium Affine:      2.5 <= s <= aff_hi  (when s_min == 1, e.g. 4x3 at ~100% dense voxel
    #                           sampling so newly unlocked anisotropic zoom/shear DOFs do not stall)
    #     * Fine Affine:        s <= aff_hi         (with adaptive ~300k-voxel subsampling on large
    #                           grids; merged with Medium Affine whenever sampling density matches)
    # - On compact pyramids (s_max < 8 or r_max < 2.5, e.g. --close or low-res inputs):
    #     * Coarse Rigid -> Medium Similarity -> Fine Affine with 1-level handoff overlaps.
    if ((n_lvls == 1)); then
      stage_transforms+=("Rigid[ ${lin_step} ]" "Similarity[ ${lin_step} ]" "Affine[ ${lin_step} ]")
      stage_masks+=("$default_coarse_mask" "yes" "yes")
      stage_shrink_lists+=("${all_shrinks[0]}" "${all_shrinks[0]}" "${all_shrinks[0]}")
    elif ((n_lvls == 2)); then
      stage_transforms+=("Rigid[ ${lin_step} ]" "Similarity[ ${lin_step} ]" "Affine[ ${lin_step} ]")
      stage_masks+=("$default_coarse_mask" "yes" "yes")
      stage_shrink_lists+=("${all_shrinks[0]}" "${all_shrinks[0]} ${all_shrinks[1]}" "${all_shrinks[1]}")
    elif ((s_max >= 8)) && awk -v rm="$active_span" 'BEGIN{exit !(rm >= 2.5)}'; then
      local -a c_list=()
      local -a m_list=()
      local -a f_med_list=()
      local -a f_fine_list=()
      local fine_split
      fine_split=$(awk -v ah="$aff_hi" -v smin="$s_min" 'BEGIN{fs = (smin == 1) ? 2.5 : (0.65 * ah); printf "%.4f", fs}')
      for s in "${all_shrinks[@]}"; do
        if awk -v s="$s" -v ah="$aff_hi" 'BEGIN{exit !(s >= ah)}'; then
          c_list+=("$s")
        fi
        if awk -v s="$s" -v sh="$sim_hi" -v ah="$aff_hi" -v smin="$s_min" 'BEGIN{lo = (ah < 4.0) ? ah : 4.0; if (lo < smin) lo = smin; exit !(s <= sh && s >= lo)}'; then
          m_list+=("$s")
        fi
        if awk -v s="$s" -v ah="$aff_hi" -v fs="$fine_split" 'BEGIN{exit !(s <= ah && s >= fs)}'; then
          f_med_list+=("$s")
        fi
        if awk -v s="$s" -v ah="$aff_hi" -v fs="$fine_split" 'BEGIN{exit !(s <= ah && s < fs)}'; then
          f_fine_list+=("$s")
        fi
      done
      ((${#c_list[@]} == 0)) && c_list=("${all_shrinks[0]}")
      ((${#m_list[@]} == 0)) && m_list=("${c_list[-1]}")

      stage_transforms+=("Rigid[ ${lin_step} ]")
      stage_masks+=("$default_coarse_mask")
      stage_shrink_lists+=("${c_list[*]}")
      if [[ "$masked" == "on" && "$mask_all" == "off" ]]; then
        stage_transforms+=("Rigid[ ${lin_step} ]")
        stage_masks+=("yes")
        stage_shrink_lists+=("${c_list[-1]}")
      fi

      stage_transforms+=("Similarity[ ${lin_step} ]")
      stage_masks+=("yes")
      stage_shrink_lists+=("${m_list[*]}")

      if ((${#f_med_list[@]} > 0 && ${#f_fine_list[@]} > 0)); then
        local v_med=${vvol_map[${f_med_list[-1]}]}
        local v_fine=${vvol_map[${f_fine_list[-1]}]}
        if awk -v vm="$v_med" -v vf="$v_fine" 'BEGIN {
          pm = (vm > 0) ? (300000.0 / vm) : 1.0; if (pm > 1.0) pm = 1.0; if (pm < 0.25) pm = 0.25;
          pf = (vf > 0) ? (300000.0 / vf) : 1.0; if (pf > 1.0) pf = 1.0; if (pf < 0.25) pf = 0.25;
          exit !((pm - pf) > 0.15)
        }'; then
          stage_transforms+=("Affine[ ${lin_step} ]" "Affine[ ${lin_step} ]")
          stage_masks+=("yes" "yes")
          stage_shrink_lists+=("${f_med_list[*]}" "${f_fine_list[*]}")
        else
          local -a f_both=("${f_med_list[@]}" "${f_fine_list[@]}")
          stage_transforms+=("Affine[ ${lin_step} ]")
          stage_masks+=("yes")
          stage_shrink_lists+=("${f_both[*]}")
        fi
      elif ((${#f_med_list[@]} > 0)); then
        stage_transforms+=("Affine[ ${lin_step} ]")
        stage_masks+=("yes")
        stage_shrink_lists+=("${f_med_list[*]}")
      else
        ((${#f_fine_list[@]} == 0)) && f_fine_list=("${all_shrinks[-1]}")
        stage_transforms+=("Affine[ ${lin_step} ]")
        stage_masks+=("yes")
        stage_shrink_lists+=("${f_fine_list[*]}")
      fi
    else
      local -a c_list=()
      local -a m_list=()
      local -a f_list=()
      for s in "${all_shrinks[@]}"; do
        local r_act
        r_act=$(awk -v s="$s" -v smin="$s_min" 'BEGIN{printf "%.4f", (smin > 0) ? (s / smin) : 1.0}')
        if awk -v r="$r_act" -v rm="$active_span" 'BEGIN{hi = (rm >= 4.0) ? 3.0 : 2.0; exit !(r >= hi)}'; then
          c_list+=("$s")
        fi
        if awk -v r="$r_act" -v rm="$active_span" 'BEGIN{hi = (rm >= 4.0) ? 3.0 : 2.0; lo = (rm >= 4.0) ? 2.0 : 1.5; exit !(r <= hi && r >= lo)}'; then
          m_list+=("$s")
        fi
        if awk -v r="$r_act" -v rm="$active_span" 'BEGIN{lo = (rm >= 4.0) ? 2.0 : 1.5; exit !(r <= lo)}'; then
          f_list+=("$s")
        fi
      done
      ((${#c_list[@]} == 0)) && c_list=("${all_shrinks[0]}")
      ((${#m_list[@]} == 0)) && m_list=("${all_shrinks[$((n_lvls / 2))]}")
      ((${#f_list[@]} == 0)) && f_list=("${all_shrinks[-1]}")

      stage_transforms+=("Rigid[ ${lin_step} ]")
      stage_masks+=("$default_coarse_mask")
      stage_shrink_lists+=("${c_list[*]}")
      if [[ "$masked" == "on" && "$mask_all" == "off" ]]; then
        stage_transforms+=("Rigid[ ${lin_step} ]")
        stage_masks+=("yes")
        stage_shrink_lists+=("${c_list[-1]}")
      fi

      stage_transforms+=("Similarity[ ${lin_step} ]")
      stage_masks+=("yes")
      stage_shrink_lists+=("${m_list[*]}")

      stage_transforms+=("Affine[ ${lin_step} ]")
      stage_masks+=("yes")
      stage_shrink_lists+=("${f_list[*]}")
    fi
  fi

  # Compute Mattes MI bin counts once across all unique shrinks, then assign each stage the bin count
  # corresponding to that stage's finest shrink level (ANTs sets one bin parameter per --metric block).
  local -a stage_bins=()
  if [[ "${linear_metric}" == "Mattes" && -n "${fixed_image:-}" ]]; then
    local -a all_bins=()
    read -r -a all_bins < <(compute_mi_bins "${fixed_image}" "${all_shrinks[@]}")
    local -A bin_map=()
    for ((j = 0; j < ${#all_shrinks[@]}; j++)); do
      bin_map[${all_shrinks[j]}]=${all_bins[j]}
    done
    for ((i = 0; i < ${#stage_transforms[@]}; i++)); do
      local -a stage_shrink_arr=()
      read -r -a stage_shrink_arr <<<"${stage_shrink_lists[i]}"
      local min_s=${stage_shrink_arr[-1]}
      stage_bins+=("${bin_map[$min_s]}")
    done
  else
    for ((i = 0; i < ${#stage_transforms[@]}; i++)); do
      stage_bins+=("32")
    done
  fi

  local max_lin_iter=500
  ((final_iterations > max_lin_iter)) && max_lin_iter=$final_iterations

  for ((i = 0; i < ${#stage_transforms[@]}; i++)); do
    local shrinks=""
    local smooths=""
    local iterations=""
    local -a stage_shrink_arr=()
    read -r -a stage_shrink_arr <<<"${stage_shrink_lists[i]}"
    local finest_s=${stage_shrink_arr[-1]}
    local finest_vol=${vvol_map[$finest_s]}

    # Adaptive voxel-budget Regular sampling:
    # Estimating 6-12 global linear parameters does not require evaluating all ~16M+ voxels on every
    # ConjugateGradientLineSearch step at shrink=1, whereas subsampling coarse/medium grids (such as
    # the medium Affine 4x3 stage) at 0.25 discards valuable signal and can stall line searches.
    # Targeting ~300k samples at each stage's finest grid keeps ~100% dense sampling on all coarse
    # and medium stages while tapering to a 0.25 floor on multi-megavoxel fine stages (~4x faster).
    local sample_pct
    sample_pct=$(awk -v V="$finest_vol" 'BEGIN {
      p = (V > 0) ? (300000.0 / V) : 1.0
      if (p > 1.0) p = 1.0
      if (p < 0.25) p = 0.25
      printf "%.2f", p
    }')

    # Superlinear iteration schedule (final_iterations * r^1.5, capped at 500):
    # Coarse levels run cheaply (O(1/r^3) voxels) and need generous iteration budgets to traverse
    # large initial pose offsets, while fine levels start near convergence and settle within ~50
    # line-searched conjugate-gradient steps.
    for s in "${stage_shrink_arr[@]}"; do
      shrinks+="${s}x"
      smooths+="${sigma_map[$s]}x"
      local iter
      iter=$(round "${final_iterations} * (${rel_map[$s]} ^ 1.5)")
      ((iter > max_lin_iter)) && iter=$max_lin_iter
      ((iter < 1)) && iter=1
      iterations+="${iter}x"
    done

    # Note trailing ',0' in --metric (...Regular,${sample_pct},0): sets useGradientFilter=0 in
    # itkantsRegistrationHelper.hxx so ITK uses fast on-the-fly central-difference image gradients
    # on the already-smoothed pyramid images instead of allocating redundant 3D Gaussian gradient
    # filter volumes at every level.
    echo --transform ${stage_transforms[i]} \\
    for ((imagenum = 0; imagenum < number_of_image_pairs; imagenum++)); do
      echo "--metric ${linear_metric}[ \${fixedfile$((imagenum + 1))},\${movingfile$((imagenum + 1))},${weights_arr[imagenum]:-1},${stage_bins[i]},Regular,${sample_pct},0 ]" \\
    done
    echo --shrink-factors "${shrinks%x}" \\
    echo --smoothing-sigmas "${smooths%x}mm" \\
    echo --convergence [ "${iterations%x}",${convergence},10 ]
    if [[ "$masked" == "on" ]]; then
      if [[ "${stage_masks[i]}" == "yes" ]]; then
        echo '--masks [ ${linear_fixedmask},${movingmask} ]'
      else
        echo --masks [ NOMASK,NOMASK ]
      fi
    fi
  done
}

# Setup exit trap for cleanup, don't do if debug
tmpdir=""
function finish() {
  if [[ -n "${tmpdir}" ]]; then
    if [[ ${_arg_debug} == "off" ]]; then
      rm -rf "${tmpdir}"
    else
      warning "Debug enabled, temporary files at ${tmpdir} have not been cleaned up"
    fi
  fi
}
trap finish EXIT

# Place temporary working files on local disk (next to _arg_outputbasename, or in TMPDIR when
# TMPDIR points to a non-tmpfs/ramfs filesystem) rather than RAM-backed tmpfs that can exhaust host
# memory when holding multi-gigabyte warp fields or extracted volumes.
output_parent_dir=$(dirname "${_arg_outputbasename}")
mkdir -p "${output_parent_dir}"
tmp_base_dir="${output_parent_dir}"
if [[ -n "${TMPDIR:-}" && -d "${TMPDIR}" && "${TMPDIR}" != /dev/shm && "${TMPDIR}" != /dev/shm/* ]]; then
  tmp_fstype=$(stat -f -c %T "${TMPDIR}" 2>/dev/null || echo "")
  if [[ -n "${tmp_fstype}" && "${tmp_fstype}" != "tmpfs" && "${tmp_fstype}" != "ramfs" ]]; then
    tmp_base_dir="${TMPDIR}"
  fi
fi
# Use '_' (not '.') before XXXXXX: ANTs' itkantsRegistrationHelper checks filename.find(".h5") on
# the full output path, so a 1-in-3844 random '.h5....' suffix from mktemp tricks antsRegistration
# into invoking TransformFileWriter on reg_1Warp.nii.gz and silently dropping the warp field.
tmpdir=$(mktemp -d -p "${tmp_base_dir}" ".antsRegistration_affine_SyN_XXXXXX")

export ITK_GLOBAL_DEFAULT_NUMBER_OF_THREADS=${ITK_GLOBAL_DEFAULT_NUMBER_OF_THREADS:-${THREADS_PER_COMMAND:-${QBATCH_THREADS_PER_COMMAND:-$(nproc)}}}

if [[ "${_arg_random_seed}" == "default" && -n "${ANTS_RANDOM_SEED:-}" ]]; then
  _arg_random_seed="${ANTS_RANDOM_SEED}"
fi
if [[ "${_arg_reproducibility}" == "on" ]]; then
  if [[ "${_arg_linear_metric}" != "GC" ]]; then
    warning "--reproducibility replaces linear metric ${_arg_linear_metric} with GC, which is a poor choice for cross-modal image pairs"
  fi
  _arg_linear_metric="GC"
  if [[ "${_arg_random_seed}" == "default" ]]; then
    _arg_random_seed="1"
  fi
fi
if [[ "${_arg_random_seed}" == "default" ]]; then
  _arg_random_seed="0"
fi
_random_seed_arg=""
if [[ "${_arg_random_seed}" != "0" ]]; then
  _random_seed_arg="--random-seed ${_arg_random_seed}"
fi

# Preflight check for required programs
for program in ImageMath \
  MeasureMinMaxMean \
  ResampleImage \
  SmoothImage \
  ThresholdImage antsAI \
  antsApplyTransforms \
  antsRegistration \
  PrintHeader; do

  if ! command -v ${program} &>/dev/null; then
    failure "Required program ${program} not found!"
  fi
done

# Output checking
if [[ "${_arg_clobber}" == "off" ]]; then
  for file in ${_arg_outputbasename}0_GenericAffine.xfm ${_arg_outputbasename}0GenericAffine.mat \
    ${_arg_outputbasename}1_NL.xfm ${_arg_outputbasename}1Warp.nii.gz \
    ${_arg_resampled_output[0]-} ${_arg_resampled_linear_output[0]-}; do
    if [[ -s "${file}" ]]; then
      failure "File ${file} already exists and --clobber not specified!"
    fi
  done
fi

if [[ ! ${#_arg_fixed[@]} -eq ${#_arg_moving[@]} ]]; then
  error "Got fixed=(${_arg_fixed[*]})"
  error "Got moving=(${_arg_moving[*]})"
  failure "Number of multispectral moving and fixed inputs not equal"
fi

if [[ ${_arg_skip_linear} == "on" && ${_arg_skip_nonlinear} == "on" ]]; then
  failure "--skip-linear and --skip-nonlinear together leave no registration to run"
fi

#Check for minc or nifti, make appropriate adjustments of transforms
if [[ "${_arg_movingfile}" == *mnc && "${_arg_fixedfile}" == *mnc ]]; then
  info "MINC input files detected, antsRegistration will be run with --minc"
  minc_mode="--minc"
  output_linear_xfm="${_arg_outputbasename}0_GenericAffine.xfm"
elif [[ ("${_arg_movingfile}" == *mnc && "${_arg_fixedfile}" != *mnc) || ("${_arg_movingfile}" != *mnc && "${_arg_fixedfile}" == *mnc) ]]; then
  failure "Mixed MINC and non-MINC files detected as input, ITK MINC reader bug currently (2025) prevents mixing MINC with any other file type"
else
  minc_mode=""
  output_linear_xfm="${_arg_outputbasename}0GenericAffine.mat"
fi

if [[ -n "${minc_mode}" ]]; then
  if ! command -v param2xfm &>/dev/null; then
    failure "Required program param2xfm not found (required for MINC mode)!"
  fi
fi

#Enable verbosity
if [[ ${_arg_verbose} == "on" ]]; then
  _arg_verbose="--verbose 1"
else
  _arg_verbose="--verbose 0"
fi

#Enable histogram matching
if [[ ${_arg_histogram_matching} == "on" ]]; then
  info "Histogram matching enabled"
  _arg_histogram_matching=1
else
  info "Histogram matching disabled"
  _arg_histogram_matching=0
fi

# Float mode switch for antsRegistration:
# Both linear and nonlinear default to single precision (--float on). Walk CLI arguments in
# left-to-right order so global --(no-)float and stage-specific --(no-)float-linear /
# --(no-)float-nonlinear overrides work intuitively in any combination.
_use_float_linear="${_arg_float}"
_use_float_nonlinear="${_arg_float}"
for _cli_arg in "$@"; do
  case "${_cli_arg}" in
    --)
      break
      ;;
    --float)
      _use_float_linear="on"
      _use_float_nonlinear="on"
      ;;
    --no-float)
      _use_float_linear="off"
      _use_float_nonlinear="off"
      ;;
    --float-linear)
      _use_float_linear="on"
      ;;
    --no-float-linear)
      _use_float_linear="off"
      ;;
    --float-nonlinear)
      _use_float_nonlinear="on"
      ;;
    --no-float-nonlinear)
      _use_float_nonlinear="off"
      ;;
  esac
done

float_linear="--float 0"
if [[ ${_use_float_linear} == "on" ]]; then
  info "Linear calculations performed with float"
  float_linear="--float 1"
fi

float_nonlinear="--float 0"
if [[ ${_use_float_nonlinear} == "on" ]]; then
  info "Nonlinear calculations performed with float"
  float_nonlinear="--float 1"
fi

# Winsorize intensity quantiles before ANTs' internal [0, 1] linear rescaling (PreprocessImage)
# so extreme high-intensity artifact/vessel spikes do not crush brain tissue dynamic range.
# Users can pass '--winsorize-image-intensities none' (or empty string) to disable clipping.
if [[ -n ${_arg_winsorize_image_intensities} && ${_arg_winsorize_image_intensities} != "none" ]]; then
  _arg_winsorize_image_intensities="--winsorize-image-intensities [ ${_arg_winsorize_image_intensities} ]"
else
  _arg_winsorize_image_intensities=""
fi

# Map weights into array, check length
IFS=',' read -r -a _arg_weights <<<${_arg_weights}
if ((${#_arg_weights[@]} == 1)) && ((${#_arg_fixed[@]} > 0)); then
  _arg_weights=($(for n in $(seq $((${#_arg_fixed[@]} + 1))); do echo 1; done))
elif ((${#_arg_weights[@]} == ${#_arg_fixed[@]} + 1)); then
  true
else
  error "Got fixed=(${_arg_fixed[*]})"
  error "Got moving=(${_arg_moving[*]})"
  error "Got weights=(${_arg_weights[*]})"
  failure "Incorrect number of weights provided"
fi

# Resample a binary or soft-probability [0, 1] foreground mask onto a target reference grid in <0.1s
# without invoking GenericLabel directly on raw floating-point probability maps (where 1M+ unique
# float values would trigger 1M separate 3D signed-distance transforms).
resample_binary_mask() {
  local src_mask="$1"
  local ref_img="$2"
  local out_mask="$3"
  local tmp_bin="${tmpdir}/bmask_src_${RANDOM}.h5"
  local tmp_lin="${tmpdir}/bmask_lin_${RANDOM}.h5"
  local m_min m_max
  read -r m_min m_max < <(image_min_max "${src_mask}") || true
  : "${m_min:=0}"
  local thr="0.5"
  if awk -v mx="${m_max:-1}" 'BEGIN{exit !(mx > 1.0001)}'; then
    thr="1e-6"
  fi
  ThresholdImage 3 "${src_mask}" "${tmp_bin}" "${thr}" Inf 1 0 >/dev/null
  antsApplyTransforms -d 3 -i "${tmp_bin}" -r "${ref_img}" -n Linear -o "${tmp_lin}" >/dev/null
  ThresholdImage 3 "${tmp_lin}" "${out_mask}" 0.5 Inf 1 0 >/dev/null
  rm -f "${tmp_bin}" "${tmp_lin}"
}

# Guard against 4D+ inputs (e.g. multi-echo T2w NIfTIs with dim[0]=4):
# ITK's 3D ImageFileReader silently resets a 4D NIfTI's direction cosine matrix to +I when reading
# it as 3D (shifting physical coordinates by tens of mm), and antsApplyTransforms -d 3 exits 1.
# When PrintHeader reports 4 dimensions, extract 3D volume 0 via ExtractSliceFromImage (preserving
# exact 3D direction cosines, origin, and spacing) into tmpdir.
_ensure_3d_out=""
ensure_3d_image() {
  local src="$1"
  local tag="$2"
  local dims ndim
  dims=$(PrintHeader "${src}" 2 | tr -d '[:space:]')
  ndim=$(awk -v d="${dims}" 'BEGIN { print split(d, _, "x") }')
  if ((ndim > 3)); then
    if ((ndim != 4)); then
      failure "Input $(basename "${src}") has ${ndim} dimensions (${dims}); only 3D (or 4D volume-0 extraction) is supported!"
    fi
    if ! command -v ExtractSliceFromImage &>/dev/null; then
      failure "Input $(basename "${src}") is 4D (${dims}), and ExtractSliceFromImage is not on PATH!"
    fi
    local ext=".nii"
    [[ -n "${minc_mode}" ]] && ext=".mnc"
    local out_3d="${tmpdir}/vol0_${tag}_${RANDOM}${ext}"
    warning "Input $(basename "${src}") is 4D (${dims}); extracting 3D volume 0 to preserve true 3D direction cosines"
    ExtractSliceFromImage 4 "${src}" "${out_3d}" 3 0 >/dev/null
    _ensure_3d_out="${out_3d}"
  else
    _ensure_3d_out="${src}"
  fi
}

ensure_3d_image "${_arg_movingfile}" "moving1"
_arg_movingfile="${_ensure_3d_out}"
ensure_3d_image "${_arg_fixedfile}" "fixed1"
_arg_fixedfile="${_ensure_3d_out}"
i=0
while ((i < ${#_arg_fixed[@]})); do
  ensure_3d_image "${_arg_moving[i]}" "moving$((i + 2))"
  _arg_moving[i]="${_ensure_3d_out}"
  ensure_3d_image "${_arg_fixed[i]}" "fixed$((i + 2))"
  _arg_fixed[i]="${_ensure_3d_out}"
  ((++i))
done
if [[ ${_arg_fixed_mask} != "NOMASK" && ${_arg_fixed_mask} != "NULL" ]]; then
  ensure_3d_image "${_arg_fixed_mask}" "fmask"
  _arg_fixed_mask="${_ensure_3d_out}"
fi
if [[ ${_arg_moving_mask} != "NOMASK" && ${_arg_moving_mask} != "NULL" ]]; then
  ensure_3d_image "${_arg_moving_mask}" "mmask"
  _arg_moving_mask="${_ensure_3d_out}"
fi

if [[ ${_arg_mask_extract} == "on" && ${_arg_fixed_mask} != "NOMASK" && ${_arg_moving_mask} != "NOMASK" ]]; then
  info "Creating extracted versions of input files using masks"

  # Extract primary image pair
  ImageMath 3 ${tmpdir}/fixed_extracted.h5 m ${_arg_fixedfile} ${_arg_fixed_mask}
  ImageMath 3 ${tmpdir}/moving_extracted.h5 m ${_arg_movingfile} ${_arg_moving_mask}
  movingfile1=${tmpdir}/moving_extracted.h5
  fixedfile1=${tmpdir}/fixed_extracted.h5

  # Handle multispectral image pairs
  i=0
  while ((${i} < ${#_arg_fixed[@]})); do
    idx=$((i + 2))
    info "Extracting multispectral pair ${idx}"

    # Resample primary masks to multispectral image spaces (safe on both binary and probability masks)
    resample_binary_mask "${_arg_fixed_mask}" "${_arg_fixed[i]}" "${tmpdir}/fixed_mask_${idx}.h5"
    resample_binary_mask "${_arg_moving_mask}" "${_arg_moving[i]}" "${tmpdir}/moving_mask_${idx}.h5"

    # Extract multispectral images using resampled masks
    ImageMath 3 ${tmpdir}/fixed_extracted_${idx}.h5 m ${_arg_fixed[i]} ${tmpdir}/fixed_mask_${idx}.h5
    ImageMath 3 ${tmpdir}/moving_extracted_${idx}.h5 m ${_arg_moving[i]} ${tmpdir}/moving_mask_${idx}.h5

    # Set up file variables for pyramid generation
    declare "fixedfile${idx}=${tmpdir}/fixed_extracted_${idx}.h5"
    declare "movingfile${idx}=${tmpdir}/moving_extracted_${idx}.h5"

    ((++i))
  done

  if [[ ${_arg_keep_mask_after_extract} = "off" ]]; then
    movingmask=NOMASK
    fixedmask=NOMASK
  else
    movingmask=${_arg_moving_mask}
    fixedmask=${_arg_fixed_mask}
  fi
else
  info "Using $(basename ${_arg_movingfile}) and $(basename ${_arg_fixedfile}) as moving and fixed image pair"
  movingfile1=${_arg_movingfile}
  fixedfile1=${_arg_fixedfile}
  i=0
  while ((${i} < ${#_arg_fixed[@]})); do
    info "Using $(basename ${_arg_moving[i]}) and $(basename ${_arg_fixed[i]}) as additional moving and fixed image pair"
    declare "movingfile$((i + 2))=${_arg_moving[i]}"
    declare "fixedfile$((i + 2))=${_arg_fixed[i]}"
    ((++i))
  done
  movingmask=${_arg_moving_mask}
  fixedmask=${_arg_fixed_mask}
fi

# Query full 3D voxel spacing (code 1) and matrix dimensions (code 2) of BOTH fixed and moving
# primary inputs up front so initialization (--far / unit-mismatch COM) and scale_space_params can
# account for anisotropic slice thickness, partial FOVs, header unit conventions, and resolution ratios.
fixed_spacing=$(PrintHeader "${fixedfile1}" 1 | tr -d '[:space:]')
fixed_size=$(PrintHeader "${fixedfile1}" 2 | tr -d '[:space:]')
moving_spacing=$(PrintHeader "${movingfile1}" 1 | tr -d '[:space:]')
moving_size=$(PrintHeader "${movingfile1}" 2 | tr -d '[:space:]')
info "Fixed geometry: ${fixed_size} voxels @ ${fixed_spacing} mm"
info "Moving geometry: ${moving_size} voxels @ ${moving_spacing} mm"

# Validate --unit-scale ('auto', 'none', or positive numeric scale factor)
if [[ "${_arg_unit_scale}" != "auto" && "${_arg_unit_scale}" != "none" ]]; then
  if ! awk -v v="${_arg_unit_scale}" 'BEGIN{exit !(v ~ /^[+]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][-+]?[0-9]+)?$/ && (v+0) > 0)}'; then
    failure "--unit-scale must be 'auto', 'none', or a positive number (got '${_arg_unit_scale}')"
  fi
fi
effective_unit_scale="${_arg_unit_scale}"

# Compute geometric-mean physical FOV of fixed and moving images and detect decimal (10^n) header
# unit mismatches corroborated by voxel spacing ratio (via shared detect_unit_mismatch helper).
read -r gm_fixed_fov gm_moving_fov fov_ratio unit_ratio has_unit_mismatch < <(
  detect_unit_mismatch "${fixed_size}" "${fixed_spacing}" "${moving_size}" "${moving_spacing}" "${effective_unit_scale}"
)

if [[ ${_arg_far} == "on" && ${_arg_close} == "on" ]]; then
  failure "--far and --close are mutually exclusive!"
fi

init_xfm_ext=".mat"
unitnorm_img_ext=".nii"
if [[ -n "${minc_mode}" ]]; then
  init_xfm_ext=".xfm"
  unitnorm_img_ext=".mnc"
fi

# Unify physical header units up front when fixed and moving headers use mismatched coordinate scales
# (e.g., 25 um = '25 mm' Allen CCF NRRDs vs 0.03-0.1 mm rodent NIfTIs, or 10x SPM-scaled headers).
#
# Why full-pipeline header normalization is required instead of merely scaling an initial transform:
#   1. In itkImageRegistrationMethodv4.hxx (L596-634), '--smoothing-sigmas <sigma>mm' passes the
#      exact same floating-point number <sigma> to SmoothingRecursiveGaussianImageFilter on BOTH the
#      fixed and moving images in their own raw header units. When fixed is in micrometers (sigma =
#      170 um = 6.8 vox) and moving is in millimeters, ITK blurs the 12 mm moving mouse brain by
#      170 MILLIMETERS (5,651 voxels!), wiping out all moving image gradients across linear & SyN.
#   2. Composing an initial transform with a zero-centered scale matrix resets FixedParameters
#      (Center) to [0, 0, 0], which InitializeCenterOfLinearOutputTransform() (L1058-1075) copies
#      onto Rigid, Similarity, and Affine stages so rotations/zooms pivot around the image corner.
#   3. RegistrationParameterScalesFromPhysicalShift measures parameter shifts in moving header units.
#
# Scaling moving image(s) and moving mask spacing + origin by k = 1 / unit_ratio into uncompressed
# temporary files places fixed and moving in identical physical units throughout antsAI, Linear, and
# SyN registration without touching 1Warp.nii.gz (which lives in fixed space). Afterward, composing
# 0GenericAffine.mat with diag(unit_ratio, unit_ratio, unit_ratio) maps directly back to the caller's
# original moving image coordinates.
normalize_image_units() {
  local src_img="$1"
  local dst_img="$2"
  local ur="$3"
  local sp_raw or_raw s1 s2 s3 o1 o2 o3
  sp_raw=$(PrintHeader "${src_img}" 1 | tr -d '[:space:]')
  or_raw=$(PrintHeader "${src_img}" 0 | tr -d '[:space:]')
  read -r s1 s2 s3 o1 o2 o3 < <(
    awk -v sp="$sp_raw" -v orig="$or_raw" -v ur="$ur" '
    BEGIN {
      k = 1.0 / ur
      split(sp, s, "x"); split(orig, o, "x")
      printf "%.10g %.10g %.10g %.10g %.10g %.10g\n", s[1]*k, s[2]*k, s[3]*k, o[1]*k, o[2]*k, o[3]*k
    }'
  )
  local sp_tmp="${tmpdir}/unitnorm_sp_${RANDOM}${unitnorm_img_ext}"
  SetSpacing 3 "${src_img}" "${sp_tmp}" "${s1}" "${s2}" "${s3}" >/dev/null
  SetOrigin 3 "${sp_tmp}" "${dst_img}" "${o1}" "${o2}" "${o3}" >/dev/null
  rm -f "${sp_tmp}"
}

need_unit_norm=0
saved_unit_scale="1.0"
unit_scale_txt="${tmpdir}/unit_scale_restore.txt"
unit_inv_scale_txt="${tmpdir}/unit_scale_inv.txt"

if ((has_unit_mismatch == 1)) && [[ "${_arg_skip_linear}" == "off" ]]; then
  for prog in SetSpacing SetOrigin; do
    if ! command -v "${prog}" &>/dev/null; then
      failure "Required program ${prog} not found (needed for header unit normalization)!"
    fi
  done
  need_unit_norm=1
  saved_unit_scale="${unit_ratio}"
  warning "Header unit mismatch detected (FOV ratio ${fov_ratio}, unit scale ${saved_unit_scale}); normalizing moving header units to match fixed space (pass --unit-scale none to disable)"

  cat > "${unit_scale_txt}" <<EOF
#Insight Transform File V1.0
#Transform 0
Transform: AffineTransform_double_3_3
Parameters: ${saved_unit_scale} 0 0 0 ${saved_unit_scale} 0 0 0 ${saved_unit_scale} 0 0 0
FixedParameters: 0 0 0
EOF
  inv_ur=$(awk -v ur="${saved_unit_scale}" 'BEGIN{printf "%.10g", 1.0 / ur}')
  cat > "${unit_inv_scale_txt}" <<EOF
#Insight Transform File V1.0
#Transform 0
Transform: AffineTransform_double_3_3
Parameters: ${inv_ur} 0 0 0 ${inv_ur} 0 0 0 ${inv_ur} 0 0 0
FixedParameters: 0 0 0
EOF

  norm_m1="${tmpdir}/unitnorm_moving_1${unitnorm_img_ext}"
  normalize_image_units "${movingfile1}" "${norm_m1}" "${saved_unit_scale}"
  movingfile1="${norm_m1}"

  i=0
  while ((i < ${#_arg_fixed[@]})); do
    idx=$((i + 2))
    curr_moving="movingfile${idx}"
    norm_mi="${tmpdir}/unitnorm_moving_${idx}${unitnorm_img_ext}"
    normalize_image_units "${!curr_moving}" "${norm_mi}" "${saved_unit_scale}"
    declare "movingfile${idx}=${norm_mi}"
    ((++i))
  done

  if [[ "${movingmask}" != "NOMASK" && "${movingmask}" != "NULL" && -s "${movingmask}" ]]; then
    norm_mm="${tmpdir}/unitnorm_movingmask${unitnorm_img_ext}"
    normalize_image_units "${movingmask}" "${norm_mm}" "${saved_unit_scale}"
    movingmask="${norm_mm}"
    _arg_moving_mask="${norm_mm}"
  elif [[ "${_arg_moving_mask}" != "NOMASK" && "${_arg_moving_mask}" != "NULL" && -s "${_arg_moving_mask}" ]]; then
    norm_mm="${tmpdir}/unitnorm_movingmask${unitnorm_img_ext}"
    normalize_image_units "${_arg_moving_mask}" "${norm_mm}" "${saved_unit_scale}"
    _arg_moving_mask="${norm_mm}"
  fi

  moving_spacing=$(PrintHeader "${movingfile1}" 1 | tr -d '[:space:]')
  gm_moving_fov=$(awk -v gm="${gm_moving_fov}" -v ur="${saved_unit_scale}" 'BEGIN{printf "%.8g", gm / ur}')
  fov_ratio=$(awk -v gf="${gm_fixed_fov}" -v gm="${gm_moving_fov}" 'BEGIN{printf "%.8g", (gf > 0) ? (gm / gf) : 1.0}')
  unit_ratio="1.0"
  has_unit_mismatch=0
  effective_unit_scale="none"
fi

# Anti-aliased coarse isotropic downsampling in physical header units (mm or um).
#
# Why ResampleImageBySpacing ... 1 is avoided:
#   ANTs' ResampleImageBySpacing computes smoothing sigma from the dimensionless spacing ratio
#   ((new_sp / old_sp) - 1) and passes it directly to itk::RecursiveGaussianImageFilter::SetSigma(),
#   which interprets sigma in physical header units rather than voxels. On preclinical rodent scans
#   (0.03-0.10 mm -> 0.43 mm), doSmooth=1 blurs by 3.3-12 mm (FWHM ~8-28 mm, larger than the entire
#   brain), obliterating anterior-posterior and dorsal-ventral asymmetry before antsAI, safe-CoM, or
#   Otsu collar masking.
#
# Instead, compute per-axis physical Nyquist anti-aliasing sigmas:
#   sigma_i = 0.4247 * sqrt(target_sp^2 - sp_i^2)  when target_sp > 1.05 * sp_i
#           = 0.05 * sp_i                          otherwise (strictly > 0 for RecursiveGaussian)
# apply SmoothImage with trailing '1' (physical spacing units), and resample via ResampleImage.
resample_coarse_antialias() {
  local src="$1"
  local dst="$2"
  local target_sp="$3"
  local sm_ext=".nii"
  [[ -n "${minc_mode}" ]] && sm_ext=".mnc"
  local sm_tmp="${tmpdir}/aa_sm_${RANDOM}${sm_ext}"

  local src_sp need_sm sigma_str
  src_sp=$(PrintHeader "${src}" 1 | tr -d '[:space:]')
  read -r need_sm sigma_str < <(
    awk -v sp="${src_sp}" -v tgt="${target_sp}" 'BEGIN {
      split(sp, s, "x")
      need = 0
      for (i = 1; i <= 3; i++) {
        if (tgt > s[i] * 1.05) {
          sig[i] = 0.4247 * sqrt(tgt * tgt - s[i] * s[i])
          need = 1
        } else {
          sig[i] = 0.05 * s[i]
        }
      }
      if (need) {
        printf "1 %.6gx%.6gx%.6g\n", sig[1], sig[2], sig[3]
      } else {
        print "0 0"
      }
    }'
  )

  if ((need_sm == 1)); then
    SmoothImage 3 "${src}" "${sigma_str}" "${sm_tmp}" 1 >/dev/null
    ResampleImage 3 "${sm_tmp}" "${dst}" "${target_sp}x${target_sp}x${target_sp}" 0 0 >/dev/null
    rm -f "${sm_tmp}"
  else
    ResampleImage 3 "${src}" "${dst}" "${target_sp}x${target_sp}x${target_sp}" 0 0 >/dev/null
  fi
}

# Bootstrap linear registration across arbitrary 3D bulk orientations using an optimized multi-start
# antsAI search on matched-resolution, intensity-normalized, zero-padded coarse volumes.
#
# Why naive antsAI calls fail or run slowly:
#   1. Evaluating thousands of starting orientations on full-resolution volumes (e.g., 77M voxels in
#      25 um rodent atlases) takes minutes while only needing low-frequency whole-head shape.
#   2. Searching with arcFraction < 1.0 (e.g. [20, 0.12] = +-21.6 deg) cannot reach 90/180-deg bulk
#      orientation flips (e.g. PIR vs RAS or sphinx vs supine).
#   3. In antsAI.cxx (L950-957), ImageMomentsCalculator integrates raw intensities to pick the rotation
#      center and search axes; negative background intensities (e.g. CT or ringed templates) corrupt
#      center-of-gravity and moment eigenvectors unless intensities are shifted to >= 0.
#   4. On tightly cropped atlases, trial 90-deg rotations that push ~30-40% of fixed voxels outside
#      the moving bounding box can artificially inflate Mattes MI because ITK excludes out-of-buffer
#      samples from m_NumberOfValidPoints. Zero-padding both coarse volumes (PadImage 4 / 8) ensures
#      non-overlapping brain regions land on 0-intensity air voxels inside the buffer and provides a
#      clean 3D silhouette boundary on all six faces.
run_antsai_bootstrap() {
  local out_xfm="$1"
  local arc_frac="${2:-1}"
  local step_deg="${3:-45}"

  local img_ext=".nii.gz"
  [[ -n "${minc_mode}" ]] && img_ext=".mnc"

  local f_sp_coarse ai_step
  read -r f_sp_coarse ai_step < <(
    awk -v gf="$gm_fixed_fov" -v gm="$gm_moving_fov" -v f_sp="$fixed_spacing" '
    BEGIN {
      split(f_sp, fsp, "x")
      fmin = fsp[1]
      for (i = 2; i <= 3; i++) if (fsp[i] < fmin) fmin = fsp[i]
      min_fov = (gf < gm) ? gf : gm
      max_fov = (gf > gm) ? gf : gm
      tf = min_fov / 32.0
      if (tf < max_fov / 64.0) tf = max_fov / 64.0
      if (tf < fmin) tf = fmin
      st = 0.25 * tf
      printf "%.8g %.6g\n", tf, st
    }'
  )

  local f_coarse="${tmpdir}/ai_fixed_coarse${img_ext}"
  local m_coarse="${tmpdir}/ai_moving_coarse${img_ext}"
  resample_coarse_antialias "${fixedfile1}" "${f_coarse}" "${f_sp_coarse}"
  resample_coarse_antialias "${movingfile1}" "${m_coarse}" "${f_sp_coarse}"

  # Map to [0, 1] first (Normalize prevents ANTs C++ TruncateImageIntensity from segfaulting on
  # negative-intensity scans such as [-0.5, +0.5] UNIT1 or CT while leaving quantile clipping
  # invariant on all images), winsorize outlier spikes, re-normalize to [0, 1], and zero-pad borders
  # so out-of-FOV rotations hit 0-air inside the buffer rather than dropping out of valid sample counts.
  ImageMath 3 "${f_coarse}" Normalize "${f_coarse}" >/dev/null
  ImageMath 3 "${f_coarse}" TruncateImageIntensity "${f_coarse}" 0.005 0.995 256 >/dev/null
  ImageMath 3 "${f_coarse}" Normalize "${f_coarse}" >/dev/null
  ImageMath 3 "${f_coarse}" PadImage "${f_coarse}" 4 >/dev/null
  ImageMath 3 "${m_coarse}" Normalize "${m_coarse}" >/dev/null
  ImageMath 3 "${m_coarse}" TruncateImageIntensity "${m_coarse}" 0.005 0.995 256 >/dev/null
  ImageMath 3 "${m_coarse}" Normalize "${m_coarse}" >/dev/null
  ImageMath 3 "${m_coarse}" PadImage "${m_coarse}" 8 >/dev/null

  local -a antsai_masks_args=()
  local f_mask_coarse="${tmpdir}/ai_fmask_coarse${img_ext}"
  local m_mask_coarse="${tmpdir}/ai_mmask_coarse${img_ext}"
  if [[ -s "${_arg_fixed_mask}" && -s "${_arg_moving_mask}" ]]; then
    resample_binary_mask "${_arg_fixed_mask}" "${f_coarse}" "${f_mask_coarse}"
    resample_binary_mask "${_arg_moving_mask}" "${m_coarse}" "${m_mask_coarse}"
    antsai_masks_args=(--masks "[${f_mask_coarse},${m_mask_coarse}]")
  elif [[ -s "${_arg_fixed_mask}" ]]; then
    resample_binary_mask "${_arg_fixed_mask}" "${f_coarse}" "${f_mask_coarse}"
    antsai_masks_args=(--masks "${f_mask_coarse}")
  fi

  # Always search over Rigid[0.25 * f_sp_coarse] (6 DOF: 3D rotation + 3D translation) in antsAI:
  # Header unit mismatches have already been normalized up front by normalize_image_units, so both
  # coarse volumes are already at commensurate physical scale. Allowing Similarity (free isotropic
  # zoom) inside coarse 32-voxel multi-start search permits a whole-head scan (with ventral jaw and
  # neck tissue) to shrink ~0.8x inside an isolated skull-stripped brain template and lock onto a
  # 180-deg upside-down silhouette match; deferring scale release to the medium-resolution Similarity
  # pyramid stage prevents coarse scale-induced orientation flips while allowing 0.25-voxel/step
  # local translation refinement to center brains across asymmetric head/brain crops.
  local ai_xfm_type="Rigid[${ai_step}]"

  # Note: do not put spaces inside quoted ANTs bracket arguments ("Mattes[a,b,...]"), otherwise
  # ANTs' CommandLineParser treats the leading space as part of the filename.
  antsAI --dimensionality 3 --verbose 0 \
    --metric "Mattes[${f_coarse},${m_coarse},32,Regular,0.5]" \
    --transform "${ai_xfm_type}" --align-principal-axes 0 \
    --search-factor "[${step_deg},${arc_frac}]" \
    --convergence "[20,1e-6,5]" \
    "${antsai_masks_args[@]}" ${_random_seed_arg} --output "${out_xfm}"
}

# Verify that --far linear registration did not settle in a 180-deg principal-axis symmetry local
# minimum (e.g., anterior-posterior olfactory-bulb <-> cerebellum flips on ellipsoidal brains with
# large scale mismatches or extensive neck/torso tissue where global Mattes MI prefers 180 deg).
#
# Strategy (~2 s overhead, pure ANTs, unit-homogeneous, negative-intensity and cross-modal safe):
#   1. Downsample fixed and moving primary images via resample_coarse_antialias to ~48 voxels across
#      fixed FOV (eval_sp = max(d_f_min, gm_fixed_fov / 48)), normalize both to [0, 1], and isolate
#      fixed foreground f_fg via winsorized Otsu(4) >= 1 (intersected with linear_fixedmask if active).
#   2. Pivot rotations around the ITK LPS centroid of (f_fg ∩ warped moving FOV under T0) so small-FOV
#      moving scans inside full-head+neck fixed scans rotate in place on the brain instead of being
#      flung into empty space. Strip any bogus 12-DOF affine shear from T0 via 3x3 polar decomposition
#      (M -> s*R, preserving volume scale s = |det M|^(1/3) and pivot mapping) so all 6 orientations
#      ({orig, yaw180, yaw150, yaw210, pitch180, roll180}) compete apples-to-apples with 6-DOF Rigid
#      refinement optimizing CC[1,2] strictly inside f_fg (immune to salt-and-pepper background noise
#      and sign-invariant across inverted contrasts).
#   3. Score each 6-DOF candidate by the joint product S = (-CC2_int) * (-MI_all), combining interior
#      local CC (radius=2 inside eroded ME(f_fg ∩ w_fov, 2), invariant to out-of-FOV padding and outer
#      silhouette cheating) with dense whole-FOV Mattes MI (rejecting tilted/misaligned outer shapes),
#      while requiring foreground overlap preservation (ovl >= 0.80 * ovl_orig).
#   4. Only if a flipped twin beats the 6-DOF orig baseline by S >= 1.15 * orig_S and CC2_int by at
#      least 0.015, polish it to full resolution (--close) using the caller's --linear-type.
verify_far_180_symmetry() {
  local target_xfm="$1"

  if ! command -v MeasureImageSimilarity &>/dev/null || ! command -v LabelGeometryMeasures &>/dev/null; then
    warning "Skipping --far 180-deg symmetry verification (MeasureImageSimilarity or LabelGeometryMeasures not found)"
    return 0
  fi

  local img_ext=".nii.gz"
  local xfm_suffix="0GenericAffine.mat"
  if [[ -n "${minc_mode}" ]]; then
    img_ext=".mnc"
    xfm_suffix="0_GenericAffine.xfm"
  fi

  local eval_sp rigid_step sig_hi
  read -r eval_sp rigid_step sig_hi < <(
    awk -v gf="$gm_fixed_fov" -v f_sp="$fixed_spacing" '
    BEGIN {
      split(f_sp, fsp, "x")
      fmin = fsp[1]
      for (i = 2; i <= 3; i++) if (fsp[i] < fmin) fmin = fsp[i]
      ev = gf / 48.0
      if (ev < fmin) ev = fmin
      printf "%.8g %.6g %.6g\n", ev, 0.35 * ev, 0.75 * ev
    }'
  )

  local chk_dir="${tmpdir}/far180_chk"
  mkdir -p "${chk_dir}"

  local f_ev="${chk_dir}/f_ev${img_ext}"
  local m_ev="${chk_dir}/m_ev${img_ext}"
  resample_coarse_antialias "${fixedfile1}" "${f_ev}" "${eval_sp}"
  resample_coarse_antialias "${movingfile1}" "${m_ev}" "${eval_sp}"

  # Linearly normalize coarse fixed and moving images to [0, 1] so negative-intensity scans
  # (e.g. MP2RAGE UNIT1 in [-0.5, 0.5]) have non-negative background values and never trigger
  # artificial bounding-box step edges or negative-flag parsing failures in antsApplyTransforms.
  local f_ev_n="${chk_dir}/f_ev_norm${img_ext}"
  local m_ev_n="${chk_dir}/m_ev_norm${img_ext}"
  cp -f "${f_ev}" "${f_ev_n}"
  cp -f "${m_ev}" "${m_ev_n}"
  ImageMath 3 "${f_ev_n}" Normalize "${f_ev_n}" >/dev/null
  ImageMath 3 "${m_ev_n}" Normalize "${m_ev_n}" >/dev/null

  # Build non-background fixed foreground mask (winsorized Otsu4 >= 1)
  local f_ev_w="${chk_dir}/f_ev_win${img_ext}"
  local f_otsu="${chk_dir}/f_otsu${img_ext}"
  local f_fg_raw="${chk_dir}/f_fg_raw${img_ext}"
  local f_fg="${chk_dir}/f_fg${img_ext}"
  cp -f "${f_ev_n}" "${f_ev_w}"
  ImageMath 3 "${f_ev_w}" TruncateImageIntensity "${f_ev_w}" 0.005 0.995 256 >/dev/null
  ImageMath 3 "${f_ev_w}" Normalize "${f_ev_w}" >/dev/null
  ThresholdImage 3 "${f_ev_w}" "${f_otsu}" Otsu 4 >/dev/null
  ThresholdImage 3 "${f_otsu}" "${f_fg_raw}" 0.5 Inf 1 0 >/dev/null

  local m_reg_mask="NA"
  local f_ev_mask="${chk_dir}/f_ev_mask${img_ext}"
  local m_ev_mask="${chk_dir}/m_ev_mask${img_ext}"
  if [[ "${linear_fixedmask}" != "NOMASK" && "${linear_fixedmask}" != "NULL" && -s "${linear_fixedmask}" ]]; then
    resample_binary_mask "${linear_fixedmask}" "${f_ev}" "${f_ev_mask}"
    local f_fg_inter="${chk_dir}/f_fg_inter${img_ext}"
    ImageMath 3 "${f_fg_inter}" m "${f_fg_raw}" "${f_ev_mask}" >/dev/null
    local inter_mean
    inter_mean=$(MeasureMinMaxMean 3 "${f_fg_inter}" | sed -n 's/.*Mean : \[\([^]]*\)\].*/\1/p')
    if awk -v m="${inter_mean:-0}" 'BEGIN{exit !(m > 0.005)}'; then
      mv -f "${f_fg_inter}" "${f_fg_raw}"
    fi
  fi
  if [[ "${movingmask}" != "NOMASK" && "${movingmask}" != "NULL" && -s "${movingmask}" ]]; then
    resample_binary_mask "${movingmask}" "${m_ev}" "${m_ev_mask}"
    m_reg_mask="${m_ev_mask}"
  fi

  local fg_mean
  fg_mean=$(MeasureMinMaxMean 3 "${f_fg_raw}" | sed -n 's/.*Mean : \[\([^]]*\)\].*/\1/p')
  if awk -v m="${fg_mean:-0}" 'BEGIN{exit !(m > 0.005)}'; then
    ThresholdImage 3 "${f_fg_raw}" "${f_fg}" 0.5 Inf 1 0 >/dev/null
  elif [[ -s "${f_ev_mask}" ]]; then
    ThresholdImage 3 "${f_ev_mask}" "${f_fg}" 0.5 Inf 1 0 >/dev/null
  else
    ThresholdImage 3 "${f_ev}" "${f_fg}" -Inf Inf 1 1 >/dev/null
  fi

  # Build moving FOV indicator (m_ones) and pivot 180-deg rotations around the centroid of
  # (f_fg ∩ warped moving FOV under orig) rather than all of f_fg, so small-FOV moving scans
  # (e.g. BOLD slab or skull-stripped brain inside a full-head+neck fixed scan) rotate in place
  # on the brain instead of being flung out of FOV.
  local m_ones="${chk_dir}/m_ones${img_ext}"
  local w_orig_fov="${chk_dir}/w_orig_fov${img_ext}"
  local ovl_orig="${chk_dir}/ovl_orig${img_ext}"
  local pivot_mask="${f_fg}"
  ThresholdImage 3 "${m_ev_n}" "${m_ones}" -Inf Inf 1 1 >/dev/null
  antsApplyTransforms -d 3 --default-value 0 -i "${m_ones}" -r "${f_ev_n}" -t "${target_xfm}" -o "${w_orig_fov}" -n NearestNeighbor >/dev/null
  ImageMath 3 "${ovl_orig}" m "${f_fg}" "${w_orig_fov}" >/dev/null
  local ovl_orig_mean
  ovl_orig_mean=$(MeasureMinMaxMean 3 "${ovl_orig}" | sed -n 's/.*Mean : \[\([^]]*\)\].*/\1/p')
  if awk -v m="${ovl_orig_mean:-0}" 'BEGIN{exit !(m > 0.005)}'; then
    pivot_mask="${ovl_orig}"
  fi

  local cx="" cy="" cz=""
  read -r cx cy cz < <(
    LabelGeometryMeasures 3 "${pivot_mask}" | awk '$1 == 1 {
      if (match($0, /\[[^]]+\]/)) {
        s = substr($0, RSTART + 1, RLENGTH - 2)
        gsub(/,/, " ", s)
        print s
        exit
      }
    }'
  ) || true
  if [[ -z "${cx}" || -z "${cy}" || -z "${cz}" ]]; then
    warning "Skipping --far 180-deg symmetry verification (could not determine foreground pivot centroid)"
    return 0
  fi

  # Strip bogus 12-DOF affine shear from target_xfm via 3x3 Newton-Schulz polar decomposition
  # (M -> s*R with s = |det M|^(1/3), R orthonormal, preserving exact point mapping at the pivot).
  # When a primary Affine stage gets trapped at ~150 deg, it often introduces large shear to fit the
  # wrong orientation into the fixed aspect ratio; rotating that sheared matrix without deshearing
  # prevents 6-DOF Rigid twin refinement from recovering an un-sheared upright anatomy.
  local flip_base="${target_xfm}"
  if command -v ConvertTransformFile &>/dev/null; then
    local orig_dump="${chk_dir}/orig_dump.txt"
    local orig_deshear="${chk_dir}/orig_deshear.txt"
    if ConvertTransformFile 3 "${target_xfm}" "${orig_dump}" >/dev/null 2>&1 &&
      awk -v px="${cx}" -v py="${cy}" -v pz="${cz}" '
        /^Transform:/ { is_aff = ($0 ~ /AffineTransform|MatrixOffsetTransformBase/) }
        /^Parameters:/ { for (i = 2; i <= NF; i++) p[i-1] = $i + 0 }
        /^FixedParameters:/ { fx = $2 + 0; fy = $3 + 0; fz = $4 + 0 }
        END {
          if (!is_aff || !(12 in p)) exit 1
          M[1,1]=p[1]; M[1,2]=p[2]; M[1,3]=p[3]
          M[2,1]=p[4]; M[2,2]=p[5]; M[2,3]=p[6]
          M[3,1]=p[7]; M[3,2]=p[8]; M[3,3]=p[9]
          tx=p[10]; ty=p[11]; tz=p[12]
          det = M[1,1]*(M[2,2]*M[3,3]-M[2,3]*M[3,2]) \
              - M[1,2]*(M[2,1]*M[3,3]-M[2,3]*M[3,1]) \
              + M[1,3]*(M[2,1]*M[3,2]-M[2,2]*M[3,1])
          adet = (det < 0) ? -det : det
          if (adet < 1e-12) exit 1
          s = adet ^ (1.0 / 3.0)
          sgn = (det < 0) ? -1.0 : 1.0
          for (i=1;i<=3;i++) for (j=1;j<=3;j++) R[i,j] = M[i,j] / (sgn * s)
          for (it=1; it<=12; it++) {
            d = R[1,1]*(R[2,2]*R[3,3]-R[2,3]*R[3,2]) \
              - R[1,2]*(R[2,1]*R[3,3]-R[2,3]*R[3,1]) \
              + R[1,3]*(R[2,1]*R[3,2]-R[2,2]*R[3,1])
            if (d > -1e-12 && d < 1e-12) exit 1
            C[1,1]=(R[2,2]*R[3,3]-R[2,3]*R[3,2])/d
            C[1,2]=-(R[2,1]*R[3,3]-R[2,3]*R[3,1])/d
            C[1,3]=(R[2,1]*R[3,2]-R[2,2]*R[3,1])/d
            C[2,1]=-(R[1,2]*R[3,3]-R[1,3]*R[3,2])/d
            C[2,2]=(R[1,1]*R[3,3]-R[1,3]*R[3,1])/d
            C[2,3]=-(R[1,1]*R[3,2]-R[1,2]*R[3,1])/d
            C[3,1]=(R[1,2]*R[2,3]-R[1,3]*R[2,2])/d
            C[3,2]=-(R[1,1]*R[2,3]-R[1,3]*R[2,1])/d
            C[3,3]=(R[1,1]*R[2,2]-R[1,2]*R[2,1])/d
            for (i=1;i<=3;i++) for (j=1;j<=3;j++) R[i,j] = 0.5 * (R[i,j] + C[i,j])
          }
          dx = px - fx; dy = py - fy; dz = pz - fz
          xm = M[1,1]*dx + M[1,2]*dy + M[1,3]*dz + fx + tx
          ym = M[2,1]*dx + M[2,2]*dy + M[2,3]*dz + fy + ty
          zm = M[3,1]*dx + M[3,2]*dy + M[3,3]*dz + fz + tz
          print "#Insight Transform File V1.0"
          print "#Transform 0"
          print "Transform: AffineTransform_double_3_3"
          printf "Parameters: %.10g %.10g %.10g %.10g %.10g %.10g %.10g %.10g %.10g %.10g %.10g %.10g\n", \
            sgn*s*R[1,1], sgn*s*R[1,2], sgn*s*R[1,3], \
            sgn*s*R[2,1], sgn*s*R[2,2], sgn*s*R[2,3], \
            sgn*s*R[3,1], sgn*s*R[3,2], sgn*s*R[3,3], \
            xm - px, ym - py, zm - pz
          printf "FixedParameters: %.10g %.10g %.10g\n", px, py, pz
        }' "${orig_dump}" > "${orig_deshear}" && [[ -s "${orig_deshear}" ]]; then
      flip_base="${orig_deshear}"
    fi
  fi

  cat > "${chk_dir}/yaw180.txt" <<EOF
#Insight Transform File V1.0
#Transform 0
Transform: AffineTransform_double_3_3
Parameters: -1 0 0 0 -1 0 0 0 1 0 0 0
FixedParameters: ${cx} ${cy} ${cz}
EOF
  cat > "${chk_dir}/yaw150.txt" <<EOF
#Insight Transform File V1.0
#Transform 0
Transform: AffineTransform_double_3_3
Parameters: -0.8660254 -0.5 0 0.5 -0.8660254 0 0 0 1 0 0 0
FixedParameters: ${cx} ${cy} ${cz}
EOF
  cat > "${chk_dir}/yaw210.txt" <<EOF
#Insight Transform File V1.0
#Transform 0
Transform: AffineTransform_double_3_3
Parameters: -0.8660254 0.5 0 -0.5 -0.8660254 0 0 0 1 0 0 0
FixedParameters: ${cx} ${cy} ${cz}
EOF
  cat > "${chk_dir}/pitch180.txt" <<EOF
#Insight Transform File V1.0
#Transform 0
Transform: AffineTransform_double_3_3
Parameters: 1 0 0 0 -1 0 0 0 -1 0 0 0
FixedParameters: ${cx} ${cy} ${cz}
EOF
  cat > "${chk_dir}/roll180.txt" <<EOF
#Insight Transform File V1.0
#Transform 0
Transform: AffineTransform_double_3_3
Parameters: -1 0 0 0 1 0 0 0 -1 0 0 0
FixedParameters: ${cx} ${cy} ${cz}
EOF

  # Refine all 6 orientations (shear-free orig + 5 flips) identically with 6-DOF Rigid optimizing
  # local CC[1,2] strictly inside f_fg (plus moving mask if active), so noisy backgrounds cannot pull
  # upright twins off-center and orig cannot hide behind bogus 12-DOF affine shear.
  local twin_m_mask="${m_reg_mask}"
  local -a twin_cc_mask_args=(--masks "[${f_fg},${twin_m_mask}]")
  local flip
  for flip in orig yaw180 yaw150 yaw210 pitch180 roll180; do
    local init_flip="${chk_dir}/init_${flip}${init_xfm_ext}"
    local ref_prefix="${chk_dir}/ref_${flip}_"
    local ref_xfm="${ref_prefix}${xfm_suffix}"
    local cand_xfm="${chk_dir}/cand_${flip}${init_xfm_ext}"
    if [[ "${flip}" == "orig" ]]; then
      antsApplyTransforms -d 3 -o "Linear[${init_flip},0]" -t "${flip_base}" >/dev/null
    else
      antsApplyTransforms -d 3 -o "Linear[${init_flip},0]" -t "${chk_dir}/${flip}.txt" -t "${flip_base}" >/dev/null
    fi
    if antsRegistration --dimensionality 3 --verbose 0 ${minc_mode} ${float_linear} \
      --output "[${ref_prefix}]" \
      --use-histogram-matching "${_arg_histogram_matching}" \
      ${_arg_winsorize_image_intensities} \
      --initial-moving-transform "${init_flip}" \
      ${_random_seed_arg} \
      --transform "Rigid[${rigid_step}]" \
      --metric "CC[${f_ev_n},${m_ev_n},1,2]" \
      --shrink-factors 2x1 \
      --smoothing-sigmas "${sig_hi}x0mm" \
      --convergence "[100x50,1e-4,10]" \
      "${twin_cc_mask_args[@]}" >/dev/null 2>&1 && [[ -s "${ref_xfm}" ]]; then
      cp -f "${ref_xfm}" "${cand_xfm}"
    else
      cp -f "${init_flip}" "${cand_xfm}"
    fi
  done

  # Choose interior erosion radius (prefer 2 voxels to match CC radius=2, so every 5x5x5 patch lies
  # strictly inside f_fg ∩ w_fov with zero out-of-FOV padding or outer-silhouette contamination).
  local ero_r=0
  local ovl_e_test="${chk_dir}/ovl_orig_e${img_ext}"
  local r_try e_mean
  for r_try in 2 1; do
    ImageMath 3 "${ovl_e_test}" ME "${ovl_orig}" "${r_try}" >/dev/null
    e_mean=$(MeasureMinMaxMean 3 "${ovl_e_test}" | sed -n 's/.*Mean : \[\([^]]*\)\].*/\1/p')
    if awk -v m="${e_mean:-0}" 'BEGIN{exit !(m > 0.005)}'; then
      ero_r="${r_try}"
      break
    fi
  done

  # Score helper: computes (S, cc2_int, mi_all, ovl, int_ovl) for a candidate transform on (f_ev_n, m_ev_n).
  # Joint score S = (-cc2_int) * (-mi_all) requires both interior structural alignment AND global
  # whole-FOV silhouette agreement.
  local orig_s="0" orig_cc="" orig_mi="" orig_ovl="${ovl_orig_mean:-0}"
  local best_s="0" best_cand="orig" scores="" cand cc mi s_val ovl int_ovl
  for cand in orig_init orig yaw180 yaw150 yaw210 pitch180 roll180; do
    local cand_xfm
    if [[ "${cand}" == "orig_init" ]]; then
      cand_xfm="${chk_dir}/init_orig${init_xfm_ext}"
    else
      cand_xfm="${chk_dir}/cand_${cand}${init_xfm_ext}"
    fi
    local w_cand="${chk_dir}/w_${cand}${img_ext}"
    local w_fov="${chk_dir}/wfov_${cand}${img_ext}"
    local w_ovl="${chk_dir}/wovl_${cand}${img_ext}"
    local w_int="${chk_dir}/wint_${cand}${img_ext}"
    local eval_mask="${w_ovl}"
    antsApplyTransforms -d 3 --default-value 0 -i "${m_ev_n}" -r "${f_ev_n}" -t "${cand_xfm}" -o "${w_cand}" -n Linear >/dev/null
    antsApplyTransforms -d 3 --default-value 0 -i "${m_ones}" -r "${f_ev_n}" -t "${cand_xfm}" -o "${w_fov}" -n NearestNeighbor >/dev/null
    ImageMath 3 "${w_ovl}" m "${f_fg}" "${w_fov}" >/dev/null
    ovl=$(MeasureMinMaxMean 3 "${w_ovl}" | sed -n 's/.*Mean : \[\([^]]*\)\].*/\1/p')
    if ((ero_r > 0)); then
      ImageMath 3 "${w_int}" ME "${w_ovl}" "${ero_r}" >/dev/null
      int_ovl=$(MeasureMinMaxMean 3 "${w_int}" | sed -n 's/.*Mean : \[\([^]]*\)\].*/\1/p')
      eval_mask="${w_int}"
    else
      int_ovl="${ovl}"
    fi
    if awk -v m="${int_ovl:-0}" 'BEGIN{exit !(m > 0.002)}'; then
      cc=$(MeasureImageSimilarity -d 3 -m "CC[${f_ev_n},${w_cand},1,2]" -x "${eval_mask}" 2>/dev/null | tail -n 1 || echo "")
    else
      cc=""
    fi
    mi=$(MeasureImageSimilarity -d 3 -m "Mattes[${f_ev_n},${w_cand},1,32,None]" 2>/dev/null | tail -n 1 || echo "")
    s_val=$(awk -v c="${cc}" -v m="${mi}" '
      function isnum(x) { return (x ~ /^[-+]?[0-9]+(\.[0-9]+)?([eE][-+]?[0-9]+)?$/) }
      BEGIN {
        if (!isnum(c) || !isnum(m)) { print "0"; exit }
        c += 0; m += 0
        printf "%.6g", (c < 0 && m < 0) ? ((-c) * (-m)) : 0
      }')
    if [[ "${cand}" == "orig_init" ]]; then
      # Keep the better of un-drifted shear-free orig and CC2-Rigid refined orig as the 6-DOF baseline
      orig_s="${s_val}"
      orig_cc="${cc}"
      orig_mi="${mi}"
      orig_ovl="${ovl:-${orig_ovl}}"
      best_s="${s_val}"
      continue
    elif [[ "${cand}" == "orig" ]]; then
      if awk -v s="${s_val}" -v os="${orig_s}" 'BEGIN{exit !(s + 0 > os + 0)}'; then
        orig_s="${s_val}"
        orig_cc="${cc}"
        orig_mi="${mi}"
        orig_ovl="${ovl:-${orig_ovl}}"
        best_s="${s_val}"
      fi
      scores+="orig(S=${orig_s},cc2=${orig_cc:-err},mi=${orig_mi:-err}) "
      continue
    fi
    scores+="${cand}(S=${s_val},cc2=${cc:-empty},mi=${mi:-err}) "
    if awk \
      -v s="${s_val}" -v os="${orig_s}" -v bs="${best_s}" \
      -v cc="${cc}" -v occ="${orig_cc}" \
      -v ovl="${ovl:-0}" -v oovl="${orig_ovl:-0}" -v iovl="${int_ovl:-0}" '
      function isnum(x) { return (x ~ /^[-+]?[0-9]+(\.[0-9]+)?([eE][-+]?[0-9]+)?$/) }
      BEGIN {
        if (!isnum(cc) || !isnum(s) || !isnum(os)) exit 1
        occ = isnum(occ) ? (occ + 0) : 0
        s += 0; os += 0; bs += 0; cc += 0; ovl += 0; oovl += 0; iovl += 0
        # 1. Preserve foreground FOV overlap and non-empty interior
        if (ovl <= 0.005 || iovl <= 0.002 || (oovl > 0.005 && ovl < 0.80 * oovl)) exit 1
        # 2. Require clear interior CC2 improvement (>= 0.015) AND joint score S >= 1.15 * orig_S
        if (!(cc < occ - 0.015 && s >= 1.15 * os && s > bs)) exit 1
        exit 0
      }'; then
      best_s="${s_val}"
      best_cand="${cand}"
    fi
  done

  info "--far 180-deg symmetry check (6-DOF interior CC2 x MI, r=${ero_r}): ${scores}(selected: ${best_cand})"

  if [[ "${best_cand}" != "orig" ]]; then
    local win_init="${chk_dir}/cand_${best_cand}${init_xfm_ext}"
    local polish_prefix="${chk_dir}/polish_"
    local polish_xfm="${polish_prefix}${xfm_suffix}"
    local steps_polish
    if [[ -n ${_arg_linear_convergence} && -n ${_arg_linear_shrink_factors} && -n ${_arg_linear_smoothing_sigmas} ]]; then
      steps_polish="${steps_linear}"
    else
      local polish_mask_all="${_arg_mask_all}"
      [[ -n "${_arg_masked}" ]] && polish_mask_all="--mask-all"
      steps_polish=$(make_affine_pyramid \
        --fixed-size "${fixed_size}" \
        --fixed-spacing "${fixed_spacing}" \
        --moving-size "${moving_size}" \
        --moving-spacing "${moving_spacing}" \
        --number-of-image-pairs "$((${#_arg_fixed[@]} + 1))" \
        --convergence "${_arg_convergence}" \
        --final-iterations "${_arg_final_iterations_linear}" \
        --reg-type "${_arg_linear_type}" \
        --linear-metric "${_arg_linear_metric}" \
        --weights "$(printf '%s,' "${_arg_weights[@]}" | sed 's/,$//')" \
        --fixed-image "${fixedfile1}" \
        ${_arg_rough:+--rough} --close ${_arg_masked} ${polish_mask_all})
    fi
    info "Detected 180-deg ${best_cand} orientation improvement; polishing ${best_cand} linear transform"
    local polish_cmd
    polish_cmd="antsRegistration --dimensionality 3 ${_arg_verbose} ${minc_mode} ${float_linear} \
      --output [ ${polish_prefix} ] \
      --use-histogram-matching ${_arg_histogram_matching} \
      ${_arg_winsorize_image_intensities} \
      --initial-moving-transform ${win_init} \
      ${_random_seed_arg} \
      $(eval echo ${steps_polish})"
    debug "Linear 180-deg polish command"
    debug "$(tr -s "[:blank:]" <<<${polish_cmd})"
    ${polish_cmd}
    if [[ -s "${polish_xfm}" ]]; then
      cp -f "${polish_xfm}" "${target_xfm}"
    fi
  fi
}

# When --far is enabled, replace standard translation-only center initializers with full-sphere
# antsAI multi-start orientation search. Reject contradictory '--initial-transform none', and if
# the caller supplied an explicit transform file, preserve it without stacking an independent
# antsAI search on top (which would double-apply bulk alignment).
if [[ ${_arg_far} == "on" ]]; then
  case "${_arg_initial_transform}" in
    com-masks|com|cov|origin|antsai)
      _arg_initial_transform="antsai-far"
      ;;
    *)
      IFS=', ' read -r -a _far_init_parts <<<"${_arg_initial_transform}"
      for _fp in "${_far_init_parts[@]}"; do
        if [[ "${_fp}" == "none" ]]; then
          failure "--far and --initial-transform none are mutually exclusive! Remove --initial-transform none or omit --far"
        fi
      done
      warning "--far: explicit --initial-transform '${_arg_initial_transform}' provided; skipping antsAI multi-start bootstrap to avoid double-applying bulk alignment (post-linear 180-deg symmetry verification remains active)"
      ;;
  esac
fi

# Compute a non-negative Center-of-Mass translation initializer when either input image contains
# negative intensities (e.g. centered/Z-scored scans such as [-0.5, +0.5] MRI or [-1024, +3000] CT).
# ANTs' native '[fixed,moving,1]' invokes itk::ImageMomentsCalculator on raw signed intensities,
# which weights negative background air against positive tissue and divides by near-zero when image
# mean ~ 0. Shifting coarse (~32-voxel) downsampled copies to [0, 1] before 'antsAI -c 0' guarantees
# non-negative tissue mass integration in <0.15s.
make_safe_com_init() {
  local ref_f="$1"
  local ref_m="$2"
  local out_xfm="$3"
  local f_min f_max m_min m_max
  read -r f_min f_max < <(image_min_max "${ref_f}") || true
  read -r m_min m_max < <(image_min_max "${ref_m}") || true
  : "${f_max:=0}" "${m_max:=0}"
  if awk -v fm="${f_min:-0}" -v mm="${m_min:-0}" 'BEGIN{exit !(fm < -1e-5 || mm < -1e-5)}'; then
    local img_ext=".nii.gz"
    [[ -n "${minc_mode}" ]] && img_ext=".mnc"
    local f_c="${tmpdir}/com_pos_f_${RANDOM}${img_ext}"
    local m_c="${tmpdir}/com_pos_m_${RANDOM}${img_ext}"
    local f_sp_c m_sp_c
    read -r f_sp_c m_sp_c < <(
      awk -v gf="$gm_fixed_fov" -v gm="$gm_moving_fov" -v f_sp="$fixed_spacing" -v m_sp="$moving_spacing" '
      BEGIN {
        split(f_sp, fsp, "x"); split(m_sp, msp, "x")
        fmin = fsp[1]; mmin = msp[1]
        for (i = 2; i <= 3; i++) {
          if (fsp[i] < fmin) fmin = fsp[i]
          if (msp[i] < mmin) mmin = msp[i]
        }
        tf = gf / 32.0; if (tf < fmin) tf = fmin
        tm = gm / 32.0; if (tm < mmin) tm = mmin
        printf "%.8g %.8g\n", tf, tm
      }'
    )
    resample_coarse_antialias "${ref_f}" "${f_c}" "${f_sp_c}"
    resample_coarse_antialias "${ref_m}" "${m_c}" "${m_sp_c}"
    ImageMath 3 "${f_c}" Normalize "${f_c}" >/dev/null
    ImageMath 3 "${f_c}" TruncateImageIntensity "${f_c}" 0.005 0.995 256 >/dev/null
    ImageMath 3 "${f_c}" Normalize "${f_c}" >/dev/null
    ImageMath 3 "${m_c}" Normalize "${m_c}" >/dev/null
    ImageMath 3 "${m_c}" TruncateImageIntensity "${m_c}" 0.005 0.995 256 >/dev/null
    ImageMath 3 "${m_c}" Normalize "${m_c}" >/dev/null
    antsAI -d 3 -v 0 -m "Mattes[${f_c},${m_c},32,None]" -t "AlignCentersOfMass" -c 0 -o "${out_xfm}" >/dev/null
    echo "--initial-moving-transform ${out_xfm} "
  else
    echo "--initial-moving-transform [ ${ref_f},${ref_m},1 ] "
  fi
}

# Resample a moving volume with BSpline[5] while clamping negative spline ringing ONLY when the
# source image itself is non-negative (preventing data loss on [-0.5, +0.5] Z-scored MRI or CT).
# For signed images, estimate the 1st-percentile floor on a 32^3 nearest-neighbor subsample so
# out-of-FOV padding matches genuine negative air (e.g. -0.5 for MP2RAGE UNIT1, -1000 for CT)
# without propagating isolated negative ringing outliers (e.g. -189786 on positive MRI) into air.
resample_bspline_safe() {
  local mov_img="$1"
  local ref_img="$2"
  local float_arg="$3"
  local out_img="$4"
  shift 4
  local xfm_args=("$@")
  local mov_min mov_max
  read -r mov_min mov_max < <(image_min_max "${mov_img}") || true
  : "${mov_max:=0}"
  if awk -v mm="${mov_min:-0}" 'BEGIN{exit !(mm < -1e-5)}'; then
    local sub_tmp="${tmpdir}/bspline_sub_${RANDOM}.nii"
    local s_min s_max t_min="0" t_max="1" default_val="0"
    ResampleImage 3 "${mov_img}" "${sub_tmp}" 32x32x32 1 1 >/dev/null
    read -r s_min s_max < <(image_min_max "${sub_tmp}") || true
    if awk -v a="${s_min:-0}" -v b="${s_max:-0}" 'BEGIN{exit !(b > a)}'; then
      ImageMath 3 "${sub_tmp}" Normalize "${sub_tmp}" >/dev/null
      ImageMath 3 "${sub_tmp}" TruncateImageIntensity "${sub_tmp}" 0.01 0.99 256 >/dev/null
      read -r t_min t_max < <(image_min_max "${sub_tmp}") || true
    fi
    rm -f "${sub_tmp}"
    : "${t_max:=1}"
    default_val=$(
      awk -v mm="${mov_min:-0}" -v mx="${mov_max:-0}" \
        -v smin="${s_min:-0}" -v smax="${s_max:-0}" -v tmin="${t_min:-0}" 'BEGIN {
          range = mx - mm
          p01 = (smax > smin) ? (smin + tmin * (smax - smin)) : mm
          if (range > 0 && p01 < -1e-3 * range) {
            val = (p01 - mm <= 0.01 * range) ? mm : p01
            printf "%.6g", val
          } else {
            print "0"
          }
        }'
    )
    # Keep --default-value before -i/-r/-o: antsCommandLineParser.cxx (L170-187) omits 'n = m' at
    # end-of-argv, causing a trailing negative float in (-1, 0) to fail with 'Invalid flag 0.'.
    antsApplyTransforms -d 3 ${float_arg} ${_arg_verbose} --interpolation BSpline[5] \
      --default-value "${default_val}" \
      -i "${mov_img}" -r "${ref_img}" "${xfm_args[@]}" -o "${out_img}"
  else
    antsApplyTransforms -d 3 ${float_arg} ${_arg_verbose} --interpolation BSpline[5] \
      -i "${mov_img}" -r "${ref_img}" "${xfm_args[@]}" -o "${tmpdir}/resample.h5"
    ThresholdImage 3 "${tmpdir}/resample.h5" "${tmpdir}/clampmask.h5" 1e-12 Inf 1 0
    ImageMath 3 "${out_img}" m "${tmpdir}/resample.h5" "${tmpdir}/clampmask.h5"
    rm -f "${tmpdir}/resample.h5" "${tmpdir}/clampmask.h5"
  fi
}

# Expand comma separated list into array
IFS=', ' read -r -a _arg_initial_transform <<<"${_arg_initial_transform}"
initial_transform=""
for initxfm in "${_arg_initial_transform[@]}"; do
  if [[ ${initxfm} == "com-masks" ]]; then
    if [[ ${_arg_fixed_mask} != "NOMASK" && ${_arg_fixed_mask} != "NULL" && ${_arg_moving_mask} != "NOMASK" && ${_arg_moving_mask} != "NULL" ]]; then
      info "Adding Center-of-Mass between $(basename ${_arg_fixed_mask}) and $(basename ${_arg_moving_mask}) for registration initialization"
      initial_transform+="--initial-moving-transform [ ${_arg_fixed_mask},${_arg_moving_mask},1 ] "
    else
      info "Fixed and Moving Masks Not Provided, Falling back to Adding Center-of-Mass between $(basename ${fixedfile1}) and $(basename ${movingfile1}) for registration initialization"
      initial_transform+=$(make_safe_com_init "${fixedfile1}" "${movingfile1}" "${tmpdir}/safe_com_init${init_xfm_ext}")
    fi
  elif [[ ${initxfm} == "com" ]]; then
    info "Adding Center-of-Mass between $(basename ${fixedfile1}) and $(basename ${movingfile1}) for registration initialization"
    initial_transform+=$(make_safe_com_init "${fixedfile1}" "${movingfile1}" "${tmpdir}/safe_com_init${init_xfm_ext}")
  elif [[ ${initxfm} == "cov" ]]; then
    info "Adding Center-of-Volume between $(basename ${fixedfile1}) and $(basename ${movingfile1}) for registration initialization"
    initial_transform+="--initial-moving-transform [ ${fixedfile1},${movingfile1},0 ] "
  elif [[ ${initxfm} == "origin" ]]; then
    info "Adding Origin alignment between $(basename ${fixedfile1}) and $(basename ${movingfile1}) for registration initialization"
    initial_transform+="--initial-moving-transform [ ${fixedfile1},${movingfile1},2 ] "
  elif [[ ${initxfm} == "antsai-far" || ${initxfm} == "antsai" ]]; then
    info "Running full-sphere coarse antsAI multi-start search between $(basename ${fixedfile1}) and $(basename ${movingfile1}) for registration initialization"
    run_antsai_bootstrap "${tmpdir}/antsai_init${init_xfm_ext}" 1 45
    initial_transform+="--initial-moving-transform ${tmpdir}/antsai_init${init_xfm_ext} "
  elif [[ -s ${initxfm} ]]; then
    if ((need_unit_norm == 1)); then
      norm_user_xfm="${tmpdir}/unitnorm_user_init_${RANDOM}${init_xfm_ext}"
      antsApplyTransforms -d 3 -o "Linear[${norm_user_xfm},0]" -t "${initxfm}" -t "${unit_inv_scale_txt}" >/dev/null
      initial_transform+="--initial-moving-transform ${norm_user_xfm} "
    else
      initial_transform+="--initial-moving-transform ${initxfm} "
    fi
  elif [[ ${initxfm} == "none" ]]; then
    info "Performing no registration initialization"
    initial_transform=""
    break
  else
    failure "Registration initialization ${initxfm} unrecognized and not a file"
  fi
done

if [[ ${_arg_rough} == "on" ]]; then
  _arg_rough="--rough"
else
  _arg_rough=""
fi

if [[ ${_arg_close} == "on" ]]; then
  _arg_close="--close"
  if [[ -n ${initial_transform} ]]; then
    warning "Registration parameter --close specified but --initial-transform is not \"none\" ensure this is what you want"
  fi
else
  _arg_close=""
fi

# Build a 2-coarse-voxel collar-dilated fixed foreground mask when no explicit masks were provided,
# applied across all linear Mattes stages (--mask-all) so coarse-to-fine samples stay on anatomy + collar:
# - Why this matters for pure Mattes MI linear registration:
#   3D neuroimaging volumes and histological atlases (e.g. Allen CCFv3 STPT) often sit inside a
#   rectangular NIfTI/NRRD array where 40-80% of voxels are empty zero/near-zero background or
#   low-amplitude Rician air noise. Evaluating 32-bin global Mattes MI uniformly over that empty box
#   wastes most Regular samples in dead air and rewards Similarity/Affine for shrinking an unmasked
#   whole-head moving scan (~0.82x) into an isolated fixed brain just to match moving-air to fixed-air.
# - Intersecting Otsu(4) >= 1 with normalized intensity >= 0.10 on a ~48-voxel coarse volume (<0.1s),
#   keeping the largest component, filling internal cavities, and dilating by 2 coarse voxels (~4% of
#   FOV collar) retains 100% of the fixed anatomy AND its outer tissue-to-air silhouette boundary while
#   excluding far-field empty background. Full-FOV scans (collar fraction > 0.85) stay NOMASK.
# shellcheck disable=SC2034 # expanded lazily inside eval echo ${steps_linear}
linear_fixedmask="${fixedmask}"
_arg_mask_all=""
if [[ ${fixedmask} != "NOMASK" || ${movingmask} != "NOMASK" ]]; then
  _arg_masked="--masked"
  [[ ${_arg_mask_all_linear} == "on" ]] && _arg_mask_all="--mask-all"
else
  _arg_masked=""
  if [[ ${_arg_mask_all_linear} == "on" ]]; then
    warning "--mask-all-linear has no effect without fixed and moving masks"
  fi
  if [[ ${_arg_skip_linear} == "off" && ${_arg_linear_type} != "rigid" && ${_arg_linear_type} != "lsq6" ]] && \
     [[ -z ${_arg_linear_convergence} || -z ${_arg_linear_shrink_factors} || -z ${_arg_linear_smoothing_sigmas} ]]; then
    collar_ext=".nii.gz"
    [[ -n "${minc_mode}" ]] && collar_ext=".mnc"
    f_col_c="${tmpdir}/auto_collar_fc${collar_ext}"
    m_col_o="${tmpdir}/auto_collar_otsu${collar_ext}"
    m_col_t="${tmpdir}/auto_collar_thr${collar_ext}"
    auto_collar_mask="${tmpdir}/auto_fixed_collar_mask${collar_ext}"
    col_sp=$(awk -v gf="$gm_fixed_fov" -v f_sp="$fixed_spacing" 'BEGIN {
      split(f_sp, s, "x"); fmin = s[1]
      for (i = 2; i <= 3; i++) if (s[i] < fmin) fmin = s[i]
      tf = gf / 48.0; if (tf < fmin) tf = fmin
      printf "%.8g", tf
    }')
    resample_coarse_antialias "${fixedfile1}" "${f_col_c}" "${col_sp}"
    ImageMath 3 "${f_col_c}" Normalize "${f_col_c}" >/dev/null
    ImageMath 3 "${f_col_c}" TruncateImageIntensity "${f_col_c}" 0.005 0.995 256 >/dev/null
    ImageMath 3 "${f_col_c}" Normalize "${f_col_c}" >/dev/null
    ThresholdImage 3 "${f_col_c}" "${m_col_o}" Otsu 4 >/dev/null
    ThresholdImage 3 "${m_col_o}" "${m_col_o}" 1 10 1 0 >/dev/null
    ThresholdImage 3 "${f_col_c}" "${m_col_t}" 0.10 10 1 0 >/dev/null
    ImageMath 3 "${auto_collar_mask}" m "${m_col_o}" "${m_col_t}" >/dev/null
    rm -f "${f_col_c}" "${m_col_o}" "${m_col_t}"
    pre_fg_mean=$(MeasureMinMaxMean 3 "${auto_collar_mask}" | sed -n 's/.*Mean : \[\([^]]*\)\].*/\1/p')
    if awk -v pm="${pre_fg_mean:-0}" 'BEGIN{exit !(pm > 0.005)}'; then
      ImageMath 3 "${auto_collar_mask}" GetLargestComponent "${auto_collar_mask}" >/dev/null
      ImageMath 3 "${auto_collar_mask}" FillHoles "${auto_collar_mask}" 2 >/dev/null
      ImageMath 3 "${auto_collar_mask}" MD "${auto_collar_mask}" 2 >/dev/null
      collar_frac=$(MeasureMinMaxMean 3 "${auto_collar_mask}" | sed -n 's/.*Mean : \[\([^]]*\)\].*/\1/p')
      if awk -v cf="${collar_frac:-1}" 'BEGIN{exit !(cf >= 0.05 && cf <= 0.85)}'; then
        # shellcheck disable=SC2034 # expanded lazily inside eval echo ${steps_linear}
        linear_fixedmask="${auto_collar_mask}"
        _arg_masked="--masked"
        _arg_mask_all="--mask-all"
      fi
    fi
  fi
fi

if [[ -n ${_arg_linear_convergence} && -n ${_arg_linear_shrink_factors} && -n ${_arg_linear_smoothing_sigmas} ]]; then
  steps_linear=$(make_affine_pyramid \
    --fixed-size "${fixed_size}" \
    --fixed-spacing "${fixed_spacing}" \
    --number-of-image-pairs "$((${#_arg_fixed[@]} + 1))" \
    --convergence "${_arg_convergence}" \
    --final-iterations "${_arg_final_iterations_linear}" \
    --reg-type "${_arg_linear_type}" \
    --linear-metric "${_arg_linear_metric}" \
    --linear-shrink-factors "${_arg_linear_shrink_factors}" \
    --linear-smoothing-sigmas "${_arg_linear_smoothing_sigmas}" \
    --linear-convergence "${_arg_linear_convergence}" \
    --weights "$(printf '%s,' "${_arg_weights[@]}" | sed 's/,$//')" \
    --fixed-image "${fixedfile1}" \
    ${_arg_masked} ${_arg_mask_all})
elif [[ ${_arg_skip_linear} == "off" ]]; then
  steps_linear=$(make_affine_pyramid \
    --fixed-size "${fixed_size}" \
    --fixed-spacing "${fixed_spacing}" \
    --moving-size "${moving_size}" \
    --moving-spacing "${moving_spacing}" \
    --number-of-image-pairs "$((${#_arg_fixed[@]} + 1))" \
    --convergence "${_arg_convergence}" \
    --final-iterations "${_arg_final_iterations_linear}" \
    --reg-type "${_arg_linear_type}" \
    --linear-metric "${_arg_linear_metric}" \
    --weights "$(printf '%s,' "${_arg_weights[@]}" | sed 's/,$//')" \
    --fixed-image "${fixedfile1}" \
    ${_arg_rough:+--rough} ${_arg_close:+--close} ${_arg_masked} ${_arg_mask_all})
fi

if [[ -n ${_arg_syn_convergence} && -n ${_arg_syn_shrink_factors} && -n ${_arg_syn_smoothing_sigmas} ]]; then
  steps_syn="--convergence [ ${_arg_syn_convergence},${_arg_convergence},10 ] --shrink-factors ${_arg_syn_shrink_factors} --smoothing-sigmas  ${_arg_syn_smoothing_sigmas} "
elif [[ ${_arg_skip_nonlinear} == "off" ]]; then
  steps_syn=$(make_syn_pyramid \
    --fixed-size "${fixed_size}" \
    --fixed-spacing "${fixed_spacing}" \
    --moving-size "${moving_size}" \
    --moving-spacing "${moving_spacing}" \
    --convergence "${_arg_convergence}" \
    --final-iterations "${_arg_final_iterations_nonlinear}" \
    ${_arg_rough:+--rough} \
    ${_arg_close:+--close})
fi

output_base_name=$(basename "${_arg_outputbasename}")
transform_stack=()
if [[ ${_arg_skip_linear} == "off" ]]; then
  # Implement https://www.sciencedirect.com/science/article/pii/S1361841505000435
  # If Kmeans is requested, generate temporary images and swap variables
  if [[ ${_arg_kmeans_transformed_linear} == "on" ]]; then
    info "Generating Kmeans transformed images for linear registration"
    # Store original filenames to restore later
    declare -a original_movingfiles
    declare -a original_fixedfiles

    # Handle the first pair (fixedfile1, movingfile1)
    original_movingfiles[0]="${movingfile1}"
    original_fixedfiles[0]="${fixedfile1}"

    ThresholdImage 3 "${movingfile1}" "${tmpdir}/moving_kmeans_1.h5" Kmeans 31
    ThresholdImage 3 "${fixedfile1}" "${tmpdir}/fixed_kmeans_1.h5" Kmeans 31

    movingfile1="${tmpdir}/moving_kmeans_1.h5"
    fixedfile1="${tmpdir}/fixed_kmeans_1.h5"

    # Handle additional pairs
    i=0
    while ((i < ${#_arg_fixed[@]})); do
      idx=$((i + 2))
      # Use indirect reference to get current values
      curr_moving="movingfile${idx}"
      curr_fixed="fixedfile${idx}"

      original_movingfiles[${i} + 1]="${!curr_moving}"
      original_fixedfiles[${i} + 1]="${!curr_fixed}"

      ThresholdImage 3 "${!curr_moving}" "${tmpdir}/moving_kmeans_${idx}.h5" Kmeans 31
      ThresholdImage 3 "${!curr_fixed}" "${tmpdir}/fixed_kmeans_${idx}.h5" Kmeans 31

      declare "movingfile${idx}=${tmpdir}/moving_kmeans_${idx}.h5"
      declare "fixedfile${idx}=${tmpdir}/fixed_kmeans_${idx}.h5"

      ((++i))
    done
  fi

  run_command="antsRegistration --dimensionality 3 ${_arg_verbose} ${minc_mode} ${float_linear} \
    --output [ ${tmpdir}/$(basename ${_arg_outputbasename}) ] \
    --use-histogram-matching ${_arg_histogram_matching} \
    ${_arg_winsorize_image_intensities} \
    ${initial_transform} \
    ${_random_seed_arg} \
    $(eval echo ${steps_linear})"
  debug "Linear registration command"
  debug "$(tr -s "[:blank:]" <<<${run_command})"
  ${run_command}

  # Restore original filenames if Kmeans was used
  if [[ ${_arg_kmeans_transformed_linear} == "on" ]]; then
    movingfile1="${original_movingfiles[0]}"
    fixedfile1="${original_fixedfiles[0]}"

    i=0
    while ((i < ${#_arg_fixed[@]})); do
      idx=$((i + 2))
      declare "movingfile${idx}=${original_movingfiles[${i} + 1]}"
      declare "fixedfile${idx}=${original_fixedfiles[${i} + 1]}"
      ((++i))
    done
  fi

  # When moving header units were normalized up front (need_unit_norm == 1), preserve the
  # unit-normalized affine transform for the upcoming SyN stage (which still operates on the
  # unit-normalized movingfile1) while composing saved_unit_scale into the exported 0GenericAffine
  # file so external callers and --resampled-linear-output map into native moving coordinates.
  tmp_linear_xfm="${tmpdir}/$(basename ${output_linear_xfm})"
  if [[ "${_arg_far}" == "on" && -s "${tmp_linear_xfm}" ]]; then
    verify_far_180_symmetry "${tmp_linear_xfm}"
  fi
  syn_linear_xfm="${tmpdir}/unitnorm_linear_for_syn${init_xfm_ext}"
  if ((need_unit_norm == 1)) && [[ -s "${tmp_linear_xfm}" ]]; then
    cp -f "${tmp_linear_xfm}" "${syn_linear_xfm}"
    antsApplyTransforms -d 3 -o "Linear[${tmp_linear_xfm},0]" -t "${syn_linear_xfm}" -t "${unit_scale_txt}" >/dev/null
  fi

  # Generate new transform stack
  transform_stack=()
  for file in "${tmpdir}/${output_base_name}"{99..0}{_GenericAffine.xfm,_NL.xfm,GenericAffine.mat,Warp.nii.gz}; do
    if [[ -s ${file} ]]; then
      transform_stack+=("${file}")
      cp -f "${file}" "${output_parent_dir}/$(basename "${file}")"
    fi
  done
  if ((need_unit_norm == 1)) && [[ -s "${syn_linear_xfm}" ]]; then
    second_stage_initial="--initial-moving-transform ${syn_linear_xfm}"
  else
    second_stage_initial="${transform_stack[*]/#/--initial-moving-transform }"
  fi

else
  if [[ -z ${initial_transform} ]]; then
    # Generate identity transform
    if [[ -n ${minc_mode} ]]; then
      param2xfm -clobber "${output_linear_xfm}"
    else
      ImageMath 3 "${output_linear_xfm}" MakeAffineTransform 1
    fi
    second_stage_initial="--initial-moving-transform ${output_linear_xfm}"
  else
    second_stage_initial=${initial_transform}
  fi
fi

# If requested, do linear resample
if [[ ${_arg_resampled_linear_output[0]-} && ${_arg_skip_nonlinear} == "off" && ${#transform_stack[@]} -gt 0 ]]; then
  linear_xfm_args=()
  for _xfm in "${transform_stack[@]}"; do
    linear_xfm_args+=(--transform "${_xfm}")
  done
  info "Generating linear transform resampled output of ${_arg_movingfile} to $(basename "${_arg_resampled_linear_output[0]}")"
  resample_bspline_safe "${_arg_movingfile}" "${_arg_fixedfile}" "${float_linear}" "${_arg_resampled_linear_output[0]}" "${linear_xfm_args[@]}"
  i=1
  while ((i < ${#_arg_resampled_linear_output[@]})); do
    info "Generating linear transform resampled output of ${_arg_moving[i - 1]} to $(basename "${_arg_resampled_linear_output[i]}")"
    resample_bspline_safe "${_arg_moving[i - 1]}" "${_arg_fixed[i - 1]}" "${float_linear}" "${_arg_resampled_linear_output[i]}" "${linear_xfm_args[@]}"
    ((++i))
  done
fi

# Setup SyN image pairs:
# Parse --syn-metric (e.g., 'CC[2]', 'Mattes[32]', or bare 'MeanSquares') using pure bash parameter
# expansion (defaulting parameter to '1' when no '[...]' bracket is present). SyN metrics use dense
# voxel evaluation ('None,1') because displacement fields have local voxel-wise DOFs, with trailing
# ',0' (useGradientFilter=0) to avoid redundant 3D Gaussian gradient filter allocations.
if [[ ${_arg_fast} == "on" ]]; then
  _arg_syn_metric="Mattes[32]"
fi
syn_metric_name="${_arg_syn_metric%%\[*}"
syn_metric_param="${_arg_syn_metric#*\[}"
if [[ "${syn_metric_param}" == "${_arg_syn_metric}" ]]; then
  syn_metric_param="1"
else
  syn_metric_param="${syn_metric_param%%\]*}"
fi
syn_metric="--metric ${syn_metric_name}[ ${fixedfile1},${movingfile1},${_arg_weights[0]},${syn_metric_param},None,1,0 ]"
i=0
while ((i < ${#_arg_fixed[@]})); do
  idx=$((i + 2))
  curr_fixed="fixedfile${idx}"
  curr_moving="movingfile${idx}"
  syn_metric+=" --metric ${syn_metric_name}[ ${!curr_fixed},${!curr_moving},${_arg_weights[$((i + 1))]},${syn_metric_param},None,1,0 ]"
  ((++i))
done

if [[ ${_arg_skip_nonlinear} == "off" ]]; then
  run_command="antsRegistration --dimensionality 3 ${_arg_verbose} ${minc_mode} ${float_nonlinear} \
    --output [ ${tmpdir}/$(basename ${_arg_outputbasename}) ] \
    --use-histogram-matching ${_arg_histogram_matching} \
    ${_arg_winsorize_image_intensities} \
    ${second_stage_initial} \
    --transform SyN[ ${_arg_syn_control} ] \
    ${syn_metric} \
    $(eval echo ${steps_syn}) \
    ${_random_seed_arg} \
    --masks [ ${fixedmask},${movingmask} ]"
  debug "Non-linear registration command"
  debug "$(tr -s "[:blank:]" <<<${run_command})"
  ${run_command}

  # SyN re-emits 0GenericAffine from second_stage_initial (syn_linear_xfm); restore native moving
  # header units on the final exported 0GenericAffine while leaving 1Warp.nii.gz in fixed space.
  if ((need_unit_norm == 1)) && [[ -s "${tmpdir}/unitnorm_linear_for_syn${init_xfm_ext}" ]]; then
    antsApplyTransforms -d 3 -o "Linear[${tmpdir}/$(basename ${output_linear_xfm}),0]" \
      -t "${tmpdir}/unitnorm_linear_for_syn${init_xfm_ext}" -t "${unit_scale_txt}" >/dev/null
  fi
fi

# Generate new transform stack
transform_stack=()
for file in "${tmpdir}/${output_base_name}"{99..0}{_GenericAffine.xfm,_NL.xfm,GenericAffine.mat,Warp.nii.gz}; do
  if [[ -s ${file} ]]; then
    transform_stack+=("${file}")
  fi
done

if [[ ${_arg_resampled_output[0]-} ]]; then
  final_xfm_args=()
  for _xfm in "${transform_stack[@]}"; do
    final_xfm_args+=(--transform "${_xfm}")
  done
  info "Generating final resampled output of ${_arg_movingfile} to $(basename "${_arg_resampled_output[0]}")"
  resample_bspline_safe "${_arg_movingfile}" "${_arg_fixedfile}" "${float_nonlinear}" "${_arg_resampled_output[0]}" "${final_xfm_args[@]}"

  i=1
  while ((i < ${#_arg_resampled_output[@]})); do
    info "Generating final resampled output of ${_arg_moving[i - 1]} to $(basename "${_arg_resampled_output[i]}")"
    resample_bspline_safe "${_arg_moving[i - 1]}" "${_arg_fixed[i - 1]}" "${float_nonlinear}" "${_arg_resampled_output[i]}" "${final_xfm_args[@]}"
    ((++i))
  done
fi

# Move final transforms atomically onto output_parent_dir (same filesystem when tmpdir resides in
# output_parent_dir, avoiding multi-gigabyte warp-field copies; copy instead if --debug is active).
if [[ ${_arg_debug} == "off" ]]; then
  mv -f "${tmpdir}/${output_base_name}"* "${output_parent_dir}/"
else
  cp -f "${tmpdir}/${output_base_name}"* "${output_parent_dir}/"
fi

# ] <-- needed because of Argbash
