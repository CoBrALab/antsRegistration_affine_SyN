# antsRegistration_affine_SyN

A wrapper script around ANTs' `antsRegistration` tool that provides optimized registration pyramids for both affine and SyN (non-linear) transformations. This tool simplifies the process of image registration by providing sensible defaults and automatic parameter generation based on image properties.



## Features

- Combined affine and SyN (non-linear) registration in a single command
- Support for both MINC and NIFTI file formats
- Automatic generation of multi-resolution pyramids derived jointly from moving and fixed image sizes and spacings
- Progressive scale-space parameter release (`Rigid` → `Similarity` → `Affine` → `SyN`) with physical-space (`mm`) anti-aliasing Gaussian smoothing

![SIFT Multi-octave pyramid](pyramid.png "SIFT Multi-octave pyramid")

- Support for multispectral registration
- Flexible initialization options (`com-masks`, `com`, `cov`, `origin`, `antsai`, `--far` full-sphere `antsAI` multi-start search, and header unit normalization across `µm`/`mm` conventions)
- Optional masking (with delayed coarse-stage activation unless `--mask-all-linear` is set) and histogram matching
- Support for various linear transform types (rigid, similarity, affine)
- Configurable convergence criteria and iteration limits
- Optional fast registration mode for quicker results
- Single-precision (`--float`) enabled by default for ~2× lower memory footprint and faster execution (`--no-float` restores double precision)

## Prerequisites

The following ANTs tools must be available in your PATH:
- `ImageMath`
- `MeasureMinMaxMean`
- `PrintHeader`
- `ResampleImage`
- `SmoothImage`
- `ExtractSliceFromImage` *(only needed for 4D inputs)*
- `ThresholdImage`
- `antsAI`
- `antsApplyTransforms`
- `antsRegistration`
- `SetSpacing` and `SetOrigin` (used automatically when normalizing mismatched header coordinate units, e.g. `µm` vs `mm`)
- `LabelGeometryMeasures`, `MeasureImageSimilarity`, and `ConvertTransformFile` (used under `--far` for post-linear 180° symmetry verification)

## Usage

```bash
./antsRegistration_affine_SyN.sh [-h|--help] [options] <movingfile> <fixedfile> <outputbasename>
```
## Full command line help
```bash
A wrapper around antsRegistration providing optimized registration pyramids
Usage: antsRegistration_affine_SyN.sh [-h|--help] [--moving-mask <arg>] [--fixed-mask <arg>] [--(no-)mask-all-linear] [--(no-)mask-extract] [--(no-)keep-mask-after-extract] [-o|--resampled-output <arg>] [--resampled-linear-output <arg>] [--initial-transform <arg>] [--linear-type <LINEAR>] [--unit-scale <arg>] [--(no-)far] [--(no-)close] [--(no-)rough] [--fixed <arg>] [--moving <arg>] [--weights <arg>] [--convergence <arg>] [--(no-)skip-linear] [--linear-metric <arg>] [--linear-shrink-factors <arg>] [--linear-smoothing-sigmas <arg>] [--linear-convergence <arg>] [--final-iterations-linear <arg>] [--(no-)kmeans-transformed-linear] [--(no-)skip-nonlinear] [--syn-control <arg>] [--syn-metric <arg>] [--syn-shrink-factors <arg>] [--syn-smoothing-sigmas <arg>] [--syn-convergence <arg>] [--final-iterations-nonlinear <arg>] [--(no-)histogram-matching] [--winsorize-image-intensities <arg>] [--(no-)reproducibility] [--random-seed <arg>] [--(no-)fast] [--(no-)float] [--(no-)float-linear] [--(no-)float-nonlinear] [-c|--(no-)clobber] [-v|--(no-)verbose] [-d|--(no-)debug] <movingfile> <fixedfile> <outputbasename>
	<movingfile>: The moving image
	<fixedfile>: The fixed image
	<outputbasename>: The basename for the output transforms
	-h, --help: Prints help
	--moving-mask: Mask for moving image (default: 'NOMASK')
	--fixed-mask: Mask for fixed image (default: 'NOMASK')
	--mask-all-linear, --no-mask-all-linear: Use masks on all linear stages (off by default)
	--mask-extract, --no-mask-extract: Use masks to extract input images, only works with both images masked (off by default)
	--keep-mask-after-extract, --no-keep-mask-after-extract: Keep using masks for metric after extraction (off by default)
	-o, --resampled-output: Output resampled file(s), repeat for resampling multispectral outputs (empty by default)
	--resampled-linear-output: Output resampled file(s) with only linear transform, repeat for resampling multispectral outputs (empty by default)
	--initial-transform: Initial moving transformation for registration. Can be one of: 'com-masks', 'com', 'cov', 'origin', 'antsai', 'none', or a transform filename, comma separated initializations are applied like a stack, last in list first (default: 'com-masks')
	--linear-type: Type of linear transform. Can be one of: 'rigid', 'lsq6', 'similarity', 'lsq9', 'affine' and 'lsq12' (default: 'affine')
	--unit-scale: Moving-to-fixed header physical unit scale ('auto' detects 10^n mismatches corroborated by spacing, 'none' disables normalization, or a positive scale factor such as '10' or '0.001') (default: 'auto')
	--far, --no-far: Images have different bulk orientations or large pose/scale offsets, bootstrap linear registration with antsAI multi-start search (off by default)
	--close, --no-close: Images are close in space and similarity, skip large scale pyramid search (off by default)
	--rough, --no-rough: Skip fine-resolution alignment, only perform rough parts of scale pyramid (off by default)
	--fixed: Additional fixed images for multispectral registration, pair with --moving in order (empty by default)
	--moving: Additional moving images for multispectral registration, pair with --fixed in order (empty by default)
	--weights: A single value, which disables weighting, or a comma separated list of weights, ordered primary pair, followed by multispectral pairs (default: '1')
	--convergence: Convergence stopping value for registration (default: '1e-6')
	--skip-linear, --no-skip-linear: Skip the linear registration stages (off by default)
	--linear-metric: Linear metric (default: 'Mattes')
	--linear-shrink-factors: Shrink factors for linear stage, provide to override automatic generation, must be provided with sigmas and convergence (no default)
	--linear-smoothing-sigmas: Smoothing sigmas for linear stage, provide to override automatic generation, must be provided with shrinks and convergence (no default)
	--linear-convergence: Convergence levels for linear stage, provide to override automatic generation, must be provided with shrinks and sigmas (no default)
	--final-iterations-linear: Maximum iterations at finest scale for linear automatic generation (default: '50')
	--kmeans-transformed-linear, --no-kmeans-transformed-linear: KMeans cluster image intensities for linear registration (off by default)
	--skip-nonlinear, --no-skip-nonlinear: Skip the nonlinear stage (off by default)
	--syn-control: Non-linear (SyN) gradient and regularization parameters, not checked for correctness (default: '0.25,3,0')
	--syn-metric: Non-linear (SyN) metric and radius or bins, choose Mattes[32] for faster registrations (default: 'CC[2]')
	--syn-shrink-factors: Shrink factors for Non-linear (SyN) stage, provide to override automatic generation, must be provided with sigmas and convergence (no default)
	--syn-smoothing-sigmas: Smoothing sigmas for Non-linear (SyN) stage, provide to override automatic generation, must be provided with shrinks and convergence (no default)
	--syn-convergence: Convergence levels for Non-linear (SyN) stage, provide to override automatic generation, must be provided with shrinks and sigmas (no default)
	--final-iterations-nonlinear: Maximum iterations at finest scale for non-linear automatic generation (default: '15')
	--histogram-matching, --no-histogram-matching: Enable histogram matching (off by default)
	--winsorize-image-intensities: Winsorize data based on specified quantiles, comma separated lower,upper, or 'none' to disable (default: '0.005,0.995')
	--reproducibility, --no-reproducibility: Use reproducible registration: GC metric for linear stages and fixed random seed (off by default)
	--random-seed: Random seed for registration (default: 1 with --reproducibility) (default: 'default')
	--fast, --no-fast: Run fast SyN registration, overrides syn-metric above with Mattes[32] (off by default)
	--float, --no-float: Calculate registration using float instead of double (on by default)
	--float-linear, --no-float-linear: Calculate linear registration using float instead of double (on by default)
	--float-nonlinear, --no-float-nonlinear: Calculate nonlinear registration using float instead of double (on by default)
	-c, --clobber, --no-clobber: Overwrite files that already exist (off by default)
	-v, --verbose, --no-verbose: Run commands verbosely (on by default)
	-d, --debug, --no-debug: Show all internal commands and logic for debug (off by default)
```

### Required Arguments

- `<movingfile>`: The moving image (image to be transformed)
- `<fixedfile>`: The fixed image (target image)
- `<outputbasename>`: Base name for output transform files

### Key Optional Arguments

- `--moving-mask <arg>`: Mask for moving image (default: `NOMASK`)
- `--fixed-mask <arg>`: Mask for fixed image (default: `NOMASK`)
- `--mask-all-linear`: Apply masks even on the coarsest `Rigid` stage (by default, coarse `Rigid` runs unmasked for wide capture range before activating masks on `Similarity`/`Affine`/`SyN`)
- `--initial-transform <arg>`: Initial transform type or file (options: `'com-masks'`, `'com'`, `'cov'`, `'origin'`, `'antsai'`, `'none'`, or transform filename)
- `--linear-type <type>`: Type of linear transform (options: `rigid`, `lsq6`, `similarity`, `lsq9`, `affine`, `lsq12`)
- `--far`: Bootstrap linear registration with a full-sphere `antsAI` coarse `Rigid` multi-start search when images have mismatched bulk orientations (e.g., sphinx vs supine, PIR vs RAS) or large initial offsets
- `--close`: For images close in space and similarity, cap coarse pyramid search
- `--rough`: Skip fine-resolution alignment
- `-o|--resampled-output`: Output resampled file(s)
- `--fast`: Run fast SyN registration using `Mattes[32]` similarity metric
- `-c|--clobber`: Overwrite existing files
- `-v|--verbose`: Run commands verbosely

### Advanced Options

- `--convergence`: Convergence stopping value (default: `1e-6`)
- `--histogram-matching`: Enable histogram matching (disabled by default for cross-contrast safety)
- `--winsorize-image-intensities`: Winsorize data based on quantiles (default: `0.005,0.995`; pass `none` to disable)
- `--float` / `--no-float`: Use `float` (default) or `double` (`--no-float`) precision; `--float-linear` / `--float-nonlinear` control stage precision independently
- Multiple options for overriding linear and non-linear registration pyramids, metrics, and iteration limits

### Multispectral Registration

The script supports registration of multiple image pairs simultaneously:
- Use `--fixed` and `--moving` to specify additional image pairs
- Use `--weights` to specify the relative weight of each image pair

## Outputs

The script generates several output files:
- `<outputbasename>0GenericAffine.mat` (or `0_GenericAffine.xfm` for MINC): The affine transformation
- `<outputbasename>1Warp.nii.gz` and `<outputbasename>1InverseWarp.nii.gz` (or `1_NL.xfm` for MINC): The non-linear warp fields
- Additional resampled outputs if requested (`-o` / `--resampled-linear-output`)

## Examples

Basic affine and SyN registration:
```bash
./antsRegistration_affine_SyN.sh moving.nii.gz fixed.nii.gz output_
```

Cross-orientation or cross-unit registration (e.g. rodent MRI in `mm` to Allen CCFv3 NRRD in `µm`):
```bash
./antsRegistration_affine_SyN.sh --far moving_mri.nii.gz average_template_25.nrrd output_
```

Fast registration with masks:
```bash
./antsRegistration_affine_SyN.sh --fast --moving-mask moving_mask.nii.gz --fixed-mask fixed_mask.nii.gz moving.nii.gz fixed.nii.gz output_
```

Multispectral registration:
```bash
./antsRegistration_affine_SyN.sh --moving additional_moving.nii.gz --fixed additional_fixed.nii.gz --weights 1,0.5 moving.nii.gz fixed.nii.gz output_
```

## Generated Command Comparison: `antsRegistrationSyN.sh` vs `antsRegistration_affine_SyN.sh`

For a typical `1 × 1 × 1 mm` human T1w scan (`moving.nii.gz`, `256 × 256 × 192` voxels @ `1 × 1 × 1 mm`) registered to `MNI152NLin2009cAsym` (`mni_t1.nii.gz`, `193 × 229 × 193` voxels @ `1 × 1 × 1 mm`):

### 1. Upstream `antsRegistrationSyN.sh`

Invocation:
```bash
antsRegistrationSyN.sh -d 3 -f mni_t1.nii.gz -m moving.nii.gz -o output_
```

Generated `antsRegistration` call (single monolithic double-precision pass):
```bash
antsRegistration --verbose 1 --dimensionality 3 --float 0 \
  --collapse-output-transforms 1 \
  --output [ output_,output_Warped.nii.gz,output_InverseWarped.nii.gz ] \
  --interpolation Linear \
  --use-histogram-matching 0 \
  --winsorize-image-intensities [ 0.005,0.995 ] \
  --initial-moving-transform [ mni_t1.nii.gz,moving.nii.gz,1 ] \
  --transform Rigid[ 0.1 ] \
    --metric MI[ mni_t1.nii.gz,moving.nii.gz,1,32,Regular,0.25 ] \
    --convergence [ 1000x500x250x100,1e-6,10 ] \
    --shrink-factors 8x4x2x1 \
    --smoothing-sigmas 3x2x1x0vox \
  --transform Affine[ 0.1 ] \
    --metric MI[ mni_t1.nii.gz,moving.nii.gz,1,32,Regular,0.25 ] \
    --convergence [ 1000x500x250x100,1e-6,10 ] \
    --shrink-factors 8x4x2x1 \
    --smoothing-sigmas 3x2x1x0vox \
  --transform SyN[ 0.2,3,0 ] \
    --metric CC[ mni_t1.nii.gz,moving.nii.gz,1,2 ] \
    --convergence [ 100x70x50x20,1e-6,10 ] \
    --shrink-factors 8x4x2x1 \
    --smoothing-sigmas 3x2x1x0vox
```

### 2. `antsRegistration_affine_SyN.sh`

Invocation:
```bash
./antsRegistration_affine_SyN.sh moving.nii.gz mni_t1.nii.gz output_
```

Generated `antsRegistration` calls (two single-precision passes — progressive multi-stage linear followed by SyN):
```bash
# Pass 1: Progressive multi-stage linear registration (Rigid -> Similarity -> Affine)
antsRegistration --dimensionality 3 --verbose 1 --float 1 \
  --output [ <tmpdir>/output_ ] \
  --use-histogram-matching 0 \
  --winsorize-image-intensities [ 0.005,0.995 ] \
  --initial-moving-transform [ mni_t1.nii.gz,moving.nii.gz,1 ] \
  --transform Rigid[ 0.113513 ] \
    --metric Mattes[ mni_t1.nii.gz,moving.nii.gz,1,32,Regular,1.00,0 ] \
    --shrink-factors 12x8x6x4 \
    --smoothing-sigmas 5.0782x3.3706x2.5123x1.6447mm \
    --convergence [ 500x500x500x400,1e-6,10 ] \
    --masks [ <tmpdir>/auto_fixed_collar_mask.nii.gz,NOMASK ] \
  --transform Similarity[ 0.113513 ] \
    --metric Mattes[ mni_t1.nii.gz,moving.nii.gz,1,32,Regular,1.00,0 ] \
    --shrink-factors 6x4 \
    --smoothing-sigmas 2.5123x1.6447mm \
    --convergence [ 500x400,1e-6,10 ] \
    --masks [ <tmpdir>/auto_fixed_collar_mask.nii.gz,NOMASK ] \
  --transform Affine[ 0.113513 ] \
    --metric Mattes[ mni_t1.nii.gz,moving.nii.gz,1,32,Regular,0.96,0 ] \
    --shrink-factors 4x3 \
    --smoothing-sigmas 1.6447x1.2011mm \
    --convergence [ 400x260,1e-6,10 ] \
    --masks [ <tmpdir>/auto_fixed_collar_mask.nii.gz,NOMASK ] \
  --transform Affine[ 0.113513 ] \
    --metric Mattes[ mni_t1.nii.gz,moving.nii.gz,1,32,Regular,0.25,0 ] \
    --shrink-factors 2x1 \
    --smoothing-sigmas 0.7355x0.0000mm \
    --convergence [ 141x50,1e-6,10 ] \
    --masks [ <tmpdir>/auto_fixed_collar_mask.nii.gz,NOMASK ]

# Pass 2: Half-octave diffeomorphic SyN stage initialized from 0GenericAffine.mat
antsRegistration --dimensionality 3 --verbose 1 --float 1 \
  --output [ <tmpdir>/output_ ] \
  --use-histogram-matching 0 \
  --winsorize-image-intensities [ 0.005,0.995 ] \
  --initial-moving-transform <tmpdir>/output_0GenericAffine.mat \
  --transform SyN[ 0.25,3,0 ] \
    --metric CC[ mni_t1.nii.gz,moving.nii.gz,1,2,None,1,0 ] \
    --shrink-factors 8x6x4x3x2x1 \
    --smoothing-sigmas 3.3706x2.5123x1.6447x1.2011x0.7355x0.0000mm \
    --convergence [ 100x90x60x45x30x15,1e-6,10 ] \
    --masks [ NOMASK,NOMASK ]
```

### Key Differences

- **Precision (`--float 1` vs `--float 0`)**: Runs in single precision by default (~2× smaller memory footprint and faster SIMD metric evaluation) rather than double precision.
- **Joint-geometry half-octave pyramids (`12x8x6x4x3x2x1` / `8x6x4x3x2x1` vs fixed `8x4x2x1`)**: Derives starting and ending shrink factors from the voxel dimensions and spacings of **both** fixed and moving images (`PrintHeader`), inserting half-octave (`√2`) steps instead of hardcoding `8x4x2x1` solely from whether fixed dimensions exceed 256 voxels.
- **Physical-space anti-aliasing sigmas (`mm` vs `vox`)**: Computes Nyquist-matched Gaussian smoothing sigmas in physical `mm` (`0.4247 * sqrt((s * sp_min)^2 - sp_min^2)`) rather than isotropic `3x2x1x0vox`, preserving isotropic physical blur even on anisotropic clinical acquisitions.
- **Progressive DOF release (`Rigid` → `Similarity` → `Affine` vs `Rigid` → `Affine` at `8x`)**: Locks global pose at coarse scales (`12x8x6x4`), unlocks isotropic zoom (`Similarity`, 7 DOF) at medium scales (`6x4`), and releases full 12-DOF `Affine` shear/anisotropic scale only once inner anatomical boundaries are resolved (`4x3x2x1`), with 1-level handoff overlaps between stages. `antsRegistrationSyN.sh` restarts 12-DOF `Affine` all the way back at `8x` (`3vox` blur), where B1 bias fields or uncropped necks can induce affine stretch.
- **Adaptive linear voxel sampling & coarse collar foreground mask**: Evaluates ~100% of voxels (`1.00` / `0.96`) on coarse/medium grids where total voxel count is small (`<= 300k`) before tapering to `0.25` at `2x1`, restricted to an automatically generated coarse fixed foreground+collar mask (`auto_fixed_collar_mask.nii.gz`) so `Mattes` MI samples are concentrated on anatomy and its outer tissue-to-air boundary rather than empty background air.
- **On-the-fly central-difference image gradients (`,0`)**: Appends `useGradientFilter=0` as the 7th `--metric` parameter on both `Mattes` and `CC`, avoiding redundant 3D recursive-Gaussian gradient filter allocations on already-smoothed pyramid levels.
- **Tuned fine-scale iteration budgets & resampling**: Caps full-resolution (`1x`) budgets at `50` (`Affine`) and `15` (`SyN[ 0.25,3,0 ]`) vs `100` + `100` (`Rigid` + `Affine`) and `20` (`SyN[ 0.2,3,0 ]`), and omits automatic `Linear`-interpolated `Warped`/`InverseWarped` image writes unless `-o` is requested (which resamples with 5th-order `BSpline[5]`).
