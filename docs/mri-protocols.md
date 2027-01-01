# MRI protocols: a primer for pipeline users

What the scan types that `mri-dicom-pipeline` sorts DICOMs into actually are: what each
sequence shows, what it is used for, a little of the physics behind it, and which scanner-made
maps come with it. Each section ends with how the pipeline labels the series and where
`select --bids --publish` puts it. For the commands themselves, see the [user guide](guide.md).

This page is background, not a radiology reference. Numbers such as TR, TE and b-values are
typical brain values at 1.5 T and 3 T; every site and vendor tunes its own.

<p align="center">
  <img src="images/mri-protocol-map.svg" width="860" alt="A three-column diagram. Left: six modality families (structural, diffusion, susceptibility, vascular, perfusion, planning). Middle: the acquisitions in each family, each tagged with its pipeline label and BIDS suffix. Right: the scanner-made maps derived from an acquisition: trace, ADC, exponential ADC and FA from DWI; processed SWI, minIP and QSM from the SWI acquisition; MIP from TOF MRA; perfusion maps from DSC, DCE or ASL.">
  <br><sub>Modality families, acquisitions and derived maps, with the pipeline label and BIDS suffix of
  each. Drawn by <code>tools/docs/make_protocol_map.py</code>.</sub>
</p>

## Contents

- [Five terms first](#five-terms-first)
- [How the pipeline names a scan](#how-the-pipeline-names-a-scan)
- [Structural scans](#structural-scans)
  - [T1-weighted (T1)](#t1-weighted-t1)
  - [T1 after contrast (T1_POST)](#t1-after-contrast-t1_post)
  - [T2-weighted (T2)](#t2-weighted-t2)
  - [FLAIR](#flair)
  - [Proton density (PD)](#proton-density-pd)
- [Diffusion (DWI) and its maps](#diffusion-dwi-and-its-maps)
  - [Trace](#trace)
  - [ADC](#adc)
  - [Exponential ADC (EADC)](#exponential-adc-eadc)
  - [DTI and FA](#dti-and-fa)
- [Susceptibility: T2* GRE, SWI and QSM](#susceptibility-t2-gre-swi-and-qsm)
  - [T2* GRE (GRE)](#t2-gre-gre)
  - [SWI magnitude and phase (SWI, SWI_PHASE)](#swi-magnitude-and-phase-swi-swi_phase)
  - [Processed SWI and minIP (SWI, SWI_MINIP)](#processed-swi-and-minip-swi-swi_minip)
  - [QSM](#qsm)
- [Vessels: MRA and MRV](#vessels-mra-and-mrv)
  - [TOF MRA (MRA)](#tof-mra-mra)
  - [MR venography (MRV)](#mr-venography-mrv)
- [Perfusion](#perfusion)
- [Localizers](#localizers)
- [Quick reference table](#quick-reference-table)
- [References](#references)

## Five terms first

MRI images the hydrogen nuclei (protons) in water and fat. In the scanner's field `B0` they line
up; a radio-frequency (RF) pulse tips them over, and as they return they give off a signal. How
fast they return differs by tissue, and that difference is the image contrast.

- **T1** (longitudinal or spin-lattice relaxation): how fast magnetization regrows along `B0`.
  Fat has a short T1, water and CSF a long one (several seconds).
- **T2** (transverse or spin-spin relaxation): how fast the signal decays after the pulse, from
  interactions between spins. Fluid has a long T2, so it stays bright.
- **T2\*** ("T2-star"): T2 decay *plus* extra decay from small field differences in the voxel
  (iron, blood products, air next to bone). Always shorter than T2.
- **TR** (repetition time): time between successive excitations. A short TR lets little T1
  recovery happen, so it brings out T1 differences.
- **TE** (echo time): time from excitation to reading the signal. A long TE lets T2 decay
  happen, so it brings out T2 differences.

Two families of sequences recur below. A **spin echo** (SE, and its fast form TSE/FSE) uses a
180° refocusing pulse that undoes the static field differences, so it measures T2. A **gradient
echo** (GRE) has no 180° pulse, so it is fast and sensitive to T2\*. An **inversion-recovery**
(IR) sequence adds a 180° pulse *before* excitation and waits an **inversion time** (TI); picking
TI so one tissue's magnetization crosses zero at excitation removes ("nulls") that tissue.

| Weighting | TR | TE | Bright | Dark |
| --- | --- | --- | --- | --- |
| T1 | short | short | fat, white matter, gadolinium | CSF |
| T2 | long | long | CSF, oedema (fat stays fairly bright on FSE) | iron, air, cortical bone |
| PD | long | short | tissues with more protons | air, cortical bone |
| FLAIR | long, plus TI ~2.5 s | long | oedema, demyelination | CSF (nulled) |

## How the pipeline names a scan

`classify.py` gives each series one label from the words of its `SeriesDescription` and
`ProtocolName`, specific patterns first; for an SWI, its `ImageType` can also mark the phase
image. `convert` files each scan in a folder named after its label
(`Niftis/Subjects/<ID>/<session>/<LABEL>/`). The labels are:

`T1`, `T1_POST`, `T2`, `FLAIR`, `DWI`, `ADC`, `EADC`, `SWI`, `SWI_PHASE`, `SWI_MINIP`, `QSM`,
`GRE`, `MRA`, `MRV`, `PERFUSION`, `LOCALIZER` and `OTHER`.

The classifier tests them in this order, and the first match wins: `LOCALIZER`, `EADC`, `ADC`,
`QSM`, `SWI_MINIP`, `SWI` or `SWI_PHASE`, `FLAIR`, `GRE` (for `T2*`), `T1` or `T1_POST`, `T2`,
`DWI`, `MRA`, `MRV`, `GRE` (for the word `GRE`), `PERFUSION`, and otherwise `OTHER`. A few
consequences worth knowing:

- `LOCALIZER`, `SCOUT` or `SURVEY` anywhere wins first.
- `EADC` is tested before `ADC`, and both before anything structural, so a map called
  "DWI ADC" is `ADC`, not `DWI`.
- `FLAIR` is tested before `T1` and `T2`: "T2 FLAIR" and "T1 FLAIR" are both `FLAIR`. `select`
  takes a T1 FLAIR, an inversion-recovery T1, as a T1 when its parameters say so, without a
  conflict warning.
- `T2*`, `T2STAR` or `T2 STAR` is `GRE`, not `T2`. The word `GRE` alone is tested late, so
  "T1 GRE" is `T1` and "TOF GRE" is `MRA`.
- Words are whole: GE's `FSPGR`, Philips' `SWIp` and GE's `3-plane loc` match none of the
  patterns and are `OTHER`.
- `ADC`, `EADC` and `SWI_MINIP` are derived by definition: `select` takes them with the `DWI` or
  `SWI` they came from. Only when a session has no scan of that kind at all is a lone map
  selected on its own (`selected_fallback`, `decided_by` `no_parent`; two or more go to review).
  In BIDS, a map whose source scan is not exported gets `unlinked` in its `acq-` label, for
  example `acq-unlinked_ADC`.

The label is a *hint*. `select` gives each volume a role, and the label decides it only in
some cases:

1. a `LOCALIZER` label, or an `ImageType` that says `LOCALIZER`, makes a localizer;
2. the specialised labels (`ADC`, `EADC`, `SWI`, `SWI_PHASE`, `SWI_MINIP`, `QSM`, `GRE`, `MRA`,
   `MRV`, `PERFUSION`) keep their role whatever the sequence parameters say;
3. a scan with diffusion gradients, or `DIFFUSION` in its `ImageType`, is a `DWI`;
4. otherwise the sequence parameters (2D or 3D, sequence type and variant, TR, TE, TI) decide
   T1, T2 or FLAIR whatever the label, so a 3D T1 named only "IR-FSPGR" or "3D TFE", which the
   classifier calls `OTHER`, is still a T1 to `select` when its parameters say so;
5. only when the parameters name no family does a `T1`, `T1_POST`, `T2`, `FLAIR` or `DWI`
   label decide.

A scan that none of these places has no role, and `select` never chooses it. Whether a T1 is
`T1` or `T1_POST` is settled afterwards, by its contrast phase. The user guide's
[Scan selection](guide.md#scan-selection) gives the rules in full.

Since 0.29.0, `convert` files a scan that doesn't cover the whole brain under
`partial_coverage/<LABEL>/` instead (see
[Scans that don't cover the whole brain](guide.md#scans-that-dont-cover-the-whole-brain)); its
label and role are the same.

## Structural scans

### T1-weighted (T1)

**What it is.** Short TR and short TE, so the image is dominated by T1 differences. Fat and
white matter are bright, grey matter is grey, CSF is dark: the image looks like anatomy.

**Common forms.** For research the workhorse is a 3D inversion-prepared gradient echo with
~1 mm isotropic voxels: Siemens **MPRAGE**, GE **BRAVO** (or IR-FSPGR), Philips **3D TFE**. A
typical 3 T MPRAGE has TR ~2300 ms (the time between inversion pulses), TI ~900 ms, TE ~2–3 ms and
a flip angle of ~9°; the inversion pulse is what gives it its strong grey–white contrast. Older
or clinical protocols also use plain **spoiled GRE** (SPGR, FLASH) and 2D **spin-echo T1** (TR
~400–700 ms, TE ~10–20 ms).

**What it is for.** Anatomy and morphometry: brain volume, cortical thickness, segmentation
(FreeSurfer, FSL, SAMSEG), registration targets, and the reference image most pipelines align
everything else to. In MS, persistent T1 "black holes" mark severe tissue loss.

**In the pipeline.** Label `T1` for a word starting `T1` (`T1`, `T1W`, …), a word containing
`MPRAGE`, or the word `BRAVO`, `SPGR` or `THRIVE`. A T1 under another name (`IR-FSPGR`,
`3D TFE`) is labelled `OTHER`, but `select` still takes it as a T1 when its parameters say so.
BIDS: `anat/..._T1w.nii.gz`; of a multi-echo T1 only the first echo is published.

### T1 after contrast (T1_POST)

**What it is.** The same T1-weighted sequence repeated after an intravenous gadolinium-based
contrast agent. Gadolinium is paramagnetic: it shortens the T1 of the water around it, so
anywhere it collects becomes bright.

**What it is for.** In the healthy brain, the blood–brain barrier keeps gadolinium in the
vessels. Where the barrier is broken it leaks into tissue, so enhancement marks active MS
lesions, tumours, abscesses and inflammation. Vessels, dura and choroid plexus enhance normally.

**In the pipeline.** Label `T1_POST` when a T1 name also says the agent was given: `POST`, `+C`,
`WITH CONTRAST`, `GAD`, `GD` or `CE`, but not `W/O CONTRAST`, `W/WO CONTRAST` or `POST FOSSA` (the user guide's
[Scan selection](guide.md#scan-selection) lists the words). For `select` the contrast phase decides, not the
label: a T1 is `T1_POST` when its phase is post, from a bolus time, the contrast agent tag, a
post or pre word in the description, or its timing against the exam's post-contrast series. A
session with no contrast evidence at all is taken as precontrast; otherwise a T1 that nothing
decides goes to review. BIDS: `anat/..._ce-<agent>_T1w.nii.gz`, where `<agent>` is
`--bids-contrast-agent` (for example `gadolinium`; by default the agent the BIDS root recorded,
else `unknown`), also written to the sidecar's `ContrastBolusIngredient` when it is one of the
values BIDS lists.

### T2-weighted (T2)

**What it is.** Long TR (~3000–6000 ms) and long TE (~80–120 ms), almost always as a fast
(turbo) spin echo: Siemens **TSE** or 3D **SPACE**, GE **FSE** or 3D **CUBE**, Philips **TSE** or 3D
**VISTA**. Water-rich tissue and CSF are bright.

**What it is for.** Oedema, gliosis, demyelination, cysts and most other disease raise tissue
water and so are bright on T2. Its weakness in the brain is that lesions next to bright CSF
(around the ventricles, at the cortex) are hard to see, which is what FLAIR fixes.

**In the pipeline.** Label `T2` for a word starting `T2` (`T2`, `T2W`, …), unless an earlier
pattern matched: `T2*` is `GRE`, and a name that also says `FLAIR` or has a `T1` word is `FLAIR`
or `T1`. BIDS: `anat/..._T2w.nii.gz`.

### FLAIR

**What it is.** **F**luid-**A**ttenuated **I**nversion **R**ecovery: a T2-weighted spin echo with
an inversion pulse first, timed so CSF's magnetization is passing through zero when the image is
read. The CSF signal disappears and the rest stays T2-weighted. Because CSF has a long T1, the TI
is long, ~2000–2500 ms at 1.5–3 T, with TR ~6000–10000 ms (2D) and TE ~80–140 ms; 3D FLAIRs
(SPACE, CUBE, VISTA) use different TI values (GE CUBE FLAIR often ~1200–1400 ms, which `select`
accepts by its label, as a fallback with the warning `family_by_label`).

**What it is for.** The main sequence for white-matter lesions: MS plaques, small-vessel disease
(white-matter hyperintensities), and lesions next to CSF. It is the input to lesion
segmentation tools such as LST-AI and SAMSEG's lesion model.

**In the pipeline.** Label `FLAIR` for any word containing `FLAIR`, checked before T1 and T2.
Siemens names such as `t2_tirm` or `t2_spc_da-fl` are labelled `T2`, but `select` takes them as
the FLAIR when their parameters say so, without a conflict warning. BIDS:
`anat/..._FLAIR.nii.gz`.

### Proton density (PD)

**What it is.** Long TR (to remove T1 effects) and short TE (to remove T2 effects), so the
signal mainly reflects how many protons are in the voxel. Often acquired as the first echo of a
dual-echo "PD/T2" spin echo.

**What it is for.** Older MS protocols (lesions next to CSF before FLAIR was common), and
musculoskeletal imaging; rare in modern brain protocols.

**In the pipeline.** There is no `PD` label. A series named only "PD" is `OTHER`. A dual-echo
"PD/T2" or "T2 PD" is `T2`; if it is the chosen T2, `select` publishes its T2 echo as `T2w` and
leaves the PD echo out. No PD image is published as its own BIDS file (BIDS does define a `PDw`
suffix if this is ever needed).

## Diffusion (DWI) and its maps

**What it is.** Diffusion-weighted imaging measures how freely water molecules move. The
sequence (almost always a single-shot spin-echo **EPI**) adds two strong, matched gradient pulses
either side of the 180° pulse (the Stejskal–Tanner design). A molecule that stays put is
dephased then rephased exactly; one that moves between the pulses is not fully rephased, so it
loses signal. The more freely water moves, the darker the voxel.

The strength of the weighting is the **b-value** (s/mm²), set by the gradient strength, duration
and spacing. A clinical brain DWI usually has **b = 0** (no diffusion weighting: a T2-weighted
EPI image) and **b = 1000**, each with gradients in at least three directions. Research
protocols add more b-values (multi-shell, e.g. 1000 and 2000+) and many directions (30–100+).

The signal follows `S_b = S_0 · exp(−b · ADC)`.

**What it is for.** *Restricted* diffusion (water that cannot move freely) is bright on DWI.
Its classic cause is acute ischaemic stroke, where cells swell within minutes and DWI shows the
infarct long before CT or T2. It also shows abscess pus, highly cellular tumours (lymphoma),
some active MS lesions and Creutzfeldt–Jakob disease. In research, multi-direction DWI (DTI and
beyond) maps white-matter microstructure and tracts.

**In the pipeline.** Label `DWI` for the word `DWI`, `DTI` or `TRACE`, or a word containing
`DIFFUSION`; `select` also takes any scan with diffusion gradients as a `DWI`, whatever its
label. The selected native DWI goes to BIDS `dwi/..._dwi.nii.gz` with its `.bval` and `.bvec`
(without usable ones it is left out). A reverse phase-encoding b0 of the same DWI goes to
`fmap/..._acq-dwi_dir-<d>_epi.nii.gz` for distortion correction when the two share one voxel
grid and both have a readout time.

### Trace

The scanner combines the three (or more) directional images at each b-value into one
direction-independent image, the **trace-weighted** or **isotropic** DWI (geometric mean of
the directions). This is the "DWI" a radiologist reads: restricted diffusion bright. Because the
signal still carries the b = 0 image's T2 weighting, a lesion that is only very bright on T2 can
also look bright here: **T2 shine-through**. ADC and EADC exist to tell the two apart.

**In the pipeline.** A series labelled `DWI` whose `ImageType` has `TRACEW` is the trace; BIDS
`dwi/..._trace.nii.gz`.

### ADC

The **apparent diffusion coefficient** map, computed per voxel from the b = 0 and b = 1000
images: `ADC = −ln(S_b / S_0) / b`, in mm²/s (normal brain ~0.7–0.9 × 10⁻³ mm²/s; CSF ~3 ×
10⁻³). It has no T2 weighting, so its contrast is the reverse of DWI: **restricted diffusion is
dark**, free water bright. "Apparent" because the value also depends on b-values, perfusion and
other effects, not only true diffusion. Bright DWI + dark ADC = true restriction; bright DWI +
normal or bright ADC = T2 shine-through.

**In the pipeline.** Label `ADC`, selected with the DWI it was computed from (see
[How the pipeline names a scan](#how-the-pipeline-names-a-scan) for a lone map). BIDS
`dwi/..._ADC.nii.gz`.

### Exponential ADC (EADC)

The **exponential ADC** (eADC, also "exponential image") is the ratio of the trace DWI to the
b = 0 image: `eADC = S_b / S_0 = exp(−b · ADC)`. Dividing out S_0 removes most of the T2
contribution, but the grey scale matches DWI: **restricted diffusion stays bright**, CSF dark.
It is useful because readers do not have to flip between images with opposite grey scales, and
it is especially used in neonates and infants, where T2 shine-through is common.

**In the pipeline.** Label `EADC` (tested before `ADC`), selected with its DWI as the ADC is.
BIDS `dwi/..._expADC.nii.gz`.

### DTI and FA

**Diffusion tensor imaging** fits a 3D ellipsoid (tensor) to each voxel from at least six
gradient directions. From it come **fractional anisotropy** (FA: 0 when water moves equally in
all directions, near 1 along a single fibre bundle), mean, axial and radial diffusivity, and
fibre direction for tractography; **colour FA** codes direction (by convention red left–right,
green front–back, blue up–down). Scanner-made FA maps are tagged `FA` in `ImageType`.

**In the pipeline.** A DTI series is labelled `DWI`. Scanner FA maps have no label of their
own (a series named "FA" is `OTHER`, one named "DTI FA" is `DWI`) and none is published to
BIDS; compute FA from the raw `dwi` with your analysis tools (FSL `dtifit`,
MRtrix, DIPY, QSIPrep).

## Susceptibility: T2\* GRE, SWI and QSM

Every material slightly changes the magnetic field inside it: its **magnetic susceptibility**.
**Paramagnetic** substances (deoxyhaemoglobin, haemosiderin, ferritin iron, gadolinium)
strengthen the field; **diamagnetic** ones (calcium, myelin, water) weaken it. These local field
changes make spins in a voxel go out of step (shortening T2\*) and shift the phase of the signal.
A gradient echo, with no 180° refocusing pulse, keeps both effects.

### T2\* GRE (GRE)

**What it is.** A 2D or 3D gradient echo with a fairly long TE (~15–30 ms), often multi-echo.
Blood products and calcium show as dark spots that look bigger than they are ("blooming").

**What it is for.** Microbleeds, old haemorrhage, haemorrhagic transformation of stroke,
calcification; multi-echo GRE is also the raw material for R2\* (= 1/T2\*) maps and QSM.

**In the pipeline.** Label `GRE` for `T2*`, `T2STAR` or `T2 STAR` (tested before T1 and T2),
or for the word `GRE` when nothing earlier matched. BIDS `anat/..._T2starw.nii.gz`, or
`..._echo-<n>_MEGRE.nii.gz` for a multi-echo set, which is published whole or not at all.

### SWI magnitude and phase (SWI, SWI_PHASE)

**What it is.** **Susceptibility-weighted imaging** (Haacke and colleagues) is a high-resolution,
flow-compensated 3D GRE with a long TE (~20–40 ms clinically, shorter at higher field), kept as two images:

- **magnitude**: a T2\*-weighted image;
- **phase**: the signal's phase angle at each voxel, which reflects the local field. Raw phase
  wraps every 2π and is dominated by large, slow background fields from the air–tissue boundaries,
  so it is not readable until it is filtered (next section).

Vendor names: Siemens **SWI**, GE **SWAN** (a multi-echo T2\* sequence, related but not
identical), Philips **SWIp**. Phase sign conventions differ between vendors, so "bright" and
"dark" for a paramagnetic source on a phase image are not universal: check before comparing
sites.

**What it is for.** Veins (deoxyhaemoglobin), microbleeds, haemorrhage, iron in deep grey
matter, calcification; the central vein sign in MS; cerebral amyloid angiopathy; traumatic
axonal injury.

**In the pipeline.** Label `SWI` for the word `SWI`, `SWI3D`, `SWI2D` or `SWAN` (Philips' `SWIp` is one word
and stays `OTHER`); `SWI_PHASE` when the name also has the word `PHA` or `PHASE`, or the
`ImageType` has `P` or `PHASE`. The native magnitude and phase images go to BIDS
`anat/..._acq-swi_part-mag_T2starw.nii.gz` and `..._acq-swi_part-phase_T2starw.nii.gz`;
without a phase image the magnitude has no `part-`, and several echoes add `echo-<n>` and the
`MEGRE` suffix.

### Processed SWI and minIP (SWI, SWI_MINIP)

**The SWI image.** The scanner high-pass filters the phase to remove the background field,
turns the filtered phase into a **phase mask** that is 1 where the phase is neutral and falls
toward 0 where it shows the chosen susceptibility shift, and multiplies the magnitude by that
mask several times (four is typical). The result is a magnitude image in which veins and blood
products are much darker than on magnitude alone. Siemens marks this image `ORIGINAL\PRIMARY\M\SWI`
even though it is computed; the pipeline treats it as derived.

**minIP.** A **minimum-intensity projection** keeps, along each line through a thick slab of
consecutive slices (often ~8–16 mm), the darkest voxel. Small dark veins that cross slices then
join up into continuous vessels, and microbleeds stand out. It is a viewing aid: the voxels are
not one slice any more, so it is not used for measurement.

**In the pipeline.** The processed SWI is `SWI` with a derived `ImageType`, published as
`anat/..._acq-swi_swi.nii.gz`. A minIP is `SWI_MINIP` (`MINIP`, `MIN IP`, or `MIP` together with
`SWI`/`SWAN`), selected with its SWI, published as `anat/..._acq-swi_minIP.nii.gz`. BIDS has
no released suffix for either yet, so both are listed in `.bidsignore`.

### QSM

**What it is.** **Quantitative susceptibility mapping** goes one step further than SWI: from the
phase it computes the susceptibility itself, in parts per million (ppm), per voxel. The steps
are phase unwrapping, background-field removal, and then solving the *dipole inversion*: each
susceptibility source changes the field around it in a known dipole pattern, so the measured
field is the true susceptibility map convolved with that pattern, and QSM inverts it (an
ill-posed problem, solved with regularisation).

**What it is for.** Unlike SWI, the sign is meaningful and independent of vendor phase
conventions: paramagnetic sources (iron, blood products) are **positive** and diamagnetic ones
(calcium, myelin) **negative**, so QSM tells a microbleed from a calcification. It is used to
measure iron in deep grey matter (Parkinson's disease, MS, ageing), the iron rims of chronic
active MS lesions, and myelin changes.

**In the pipeline.** Label `QSM`; its source can be a `QSM`, `SWI` or `GRE` acquisition. The
native images of a QSM acquisition go to `anat/..._acq-qsm_T2starw.nii.gz`, with `part-` and
`echo-` as for SWI. A scanner QSM map is published as `anat/..._acq-qsm_QSM.nii.gz` and listed
in `.bidsignore`: BIDS defines a `Chimap` suffix in ppm, but nobody has yet checked that vendor
maps use ppm scaling.

## Vessels: MRA and MRV

### TOF MRA (MRA)

**What it is.** **Time-of-flight** angiography is a GRE with a short TR (~20–35 ms) and a
flip angle of ~15–25°, so the stationary tissue in the slab never fully recovers and stays dark
("saturated"). Blood flowing into the slab has not received those pulses, so it arrives with
full magnetization and is bright (**inflow enhancement**). A saturation band above the slab
removes the signal of veins flowing down, so arteries alone are bright. No contrast agent is
needed. Brain MRA is usually a 3D multi-slab TOF of the circle of Willis.

**MIP.** The source images are read together with **maximum-intensity projections**: for each
line through the volume, the brightest voxel, which turns bright arteries into an angiogram-like
picture. Scanners save MIPs from several angles, often as a rotating series.

**What it is for.** Aneurysms, stenosis or occlusion, vascular malformations, vessel anatomy.

**In the pipeline.** Label `MRA` for the word `MRA` or `TOF`. `select` has no selection rules
for it yet and keeps every volume (in its own layout, in `MRA/`). BIDS:
`anat/..._angio.nii.gz` for the native volumes and `rec-mip` for projections; other derived
volumes are left out.

### MR venography (MRV)

**What it is.** The same idea tuned for veins: usually 2D TOF with slices perpendicular to the
dural sinuses, or **phase-contrast** MRV (which encodes velocity in the phase), or a contrast-
enhanced T1.

**What it is for.** Dural venous sinus thrombosis, sinus stenosis (idiopathic intracranial
hypertension), venous anatomy before surgery.

**In the pipeline.** Label `MRV` for the word `MRV`; every volume is kept, as for MRA. BIDS
`anat/..._acq-mrv_angio.nii.gz`, projections with `rec-mip`.

## Perfusion

Perfusion MRI measures blood delivery to tissue. Three methods:

- **DSC** (dynamic susceptibility contrast): fast T2\*-weighted EPI repeated every ~1–2 s while a
  gadolinium bolus passes; the signal dips as the bolus goes through. Maps: relative cerebral
  blood volume (rCBV), cerebral blood flow (CBF), mean transit time (MTT), time to peak and Tmax.
  Used for tumour grading, telling tumour from radiation necrosis, and stroke penumbra.
- **DCE** (dynamic contrast-enhanced): fast T1-weighted imaging over several minutes as
  gadolinium leaks out of the vessels. Map: Ktrans (vessel leakiness) and related parameters.
- **ASL** (arterial spin labelling): no contrast agent; RF pulses magnetically label the blood
  in the neck, and the image with labelled blood is subtracted from one without. Gives absolute
  CBF. pCASL is the recommended form.

**In the pipeline.** Label `PERFUSION` for a word containing `PERFUSION`, or the word `DSC`,
`DCE`, `ASL`, `PCASL`, `PASL` or `CASL`. `select` keeps every volume (in its own layout, in
`PERFUSION/`) but publishes none to BIDS, and `--bids` refuses `--modalities` naming it: BIDS
puts ASL in `perf/` with metadata that the pipeline does not write.

## Localizers

**What it is.** The first, fast, low-resolution images of any exam (a few seconds; usually a
gradient echo in three planes), which the technologist uses to plan where every later sequence
goes. Vendor names: localizer, scout, survey, tri-pilot.

**What it is for.** Planning only; not diagnostic. Some sites also run a "calibration" or
"AutoAlign" scout.

**In the pipeline.** Label `LOCALIZER` for a word containing `LOCALIZER`, `SCOUT` or `SURVEY`,
tested first. GE's `3-plane loc` and `tri-pilot` match none of them and are labelled `OTHER`;
`select` still treats a scan as a localizer when its `ImageType` says `LOCALIZER`. `select`
keeps every localizer (in its own layout, in `LOCALIZER/`) and never publishes one to BIDS.

## Quick reference table

| Scan | Sequence and key settings | Shows bright | Main use | Pipeline label | BIDS file |
| --- | --- | --- | --- | --- | --- |
| T1 | 3D IR-GRE (MPRAGE, BRAVO), TI ~900 ms; or SE short TR/TE | fat, white matter | anatomy, volumes, registration | `T1` | `anat/*_T1w` |
| T1 post-contrast | same, after gadolinium | broken blood–brain barrier | active lesions, tumours | `T1_POST` | `anat/*_ce-<agent>_T1w` |
| T2 | TSE/FSE, long TR, TE ~100 ms | water, CSF | oedema, lesions | `T2` | `anat/*_T2w` |
| FLAIR | IR-TSE, TI ~2.5 s (2D) | lesions; CSF nulled | white-matter lesions | `FLAIR` | `anat/*_FLAIR` |
| PD | long TR, short TE | proton-rich tissue | older MS protocols | `OTHER` or `T2` | not published |
| DWI | SE-EPI, b = 0 and 1000 s/mm² | restricted diffusion | stroke, cellularity, tracts | `DWI` | `dwi/*_dwi` (+bval/bvec) |
| Trace | mean of directions | restricted diffusion (+T2) | reading DWI | `DWI` (`TRACEW`) | `dwi/*_trace` |
| ADC | −ln(S_b/S_0)/b | free water (restriction dark) | confirm restriction | `ADC` | `dwi/*_ADC` |
| EADC | S_b/S_0 | restricted diffusion, no T2 | avoid T2 shine-through | `EADC` | `dwi/*_expADC` |
| T2\* GRE | GRE, TE ~20 ms, no refocusing | (blood, calcium dark) | microbleeds, haemorrhage | `GRE` | `anat/*_T2starw`, `*_MEGRE` |
| SWI mag/phase | 3D flow-comp. GRE, long TE | (veins, iron dark) | veins, bleeds, iron | `SWI`, `SWI_PHASE` | `anat/*_acq-swi_part-*_T2starw` ‡ |
| Processed SWI | magnitude × phase mask⁴ | (veins dark) | reading SWI | `SWI` | `anat/*_acq-swi_swi` † |
| SWI minIP | min. over ~8–16 mm slab | (veins dark) | viewing veins, bleeds | `SWI_MINIP` | `anat/*_acq-swi_minIP` † |
| QSM | dipole inversion of phase | iron, blood (+); calcium, myelin (−) | iron, bleed vs calcium | `QSM` | `anat/*_acq-qsm_QSM` † |
| TOF MRA | short-TR GRE, inflow | flowing arterial blood | aneurysm, stenosis | `MRA` | `anat/*_angio` (`rec-mip`) |
| MRV | 2D TOF / PC / CE | venous blood | sinus thrombosis | `MRV` | `anat/*_acq-mrv_angio` |
| Perfusion | DSC, DCE, ASL | (maps) | tumour, stroke, CBF | `PERFUSION` | not published |
| Localizer | fast 3-plane GRE | - | planning | `LOCALIZER` | not published |

† Listed in `.bidsignore`: BIDS has no released suffix for it yet.

‡ `part-` only when a phase image is published too; several echoes add `echo-<n>` and use
`MEGRE`.

## References

- Elster AD. *Questions and Answers in MRI* (mriquestions.com): for example
  [Exponential ADC](https://mriquestions.com/exponential-adc.html),
  [Making an SW image](https://mriquestions.com/making-an-sw-image.html),
  [Phase of blood vs calcium](https://mriquestions.com/phase-of-blood-v-ca.html) and
  [Time-of-flight MRA](https://mriquestions.com/time-of-flight-tof-mra.html).
- Radiopaedia: [Fluid attenuated inversion recovery](https://radiopaedia.org/articles/fluid-attenuated-inversion-recovery),
  [T2 shine through](https://radiopaedia.org/articles/t2-shine-through),
  [Susceptibility weighted imaging](https://radiopaedia.org/articles/susceptibility-weighted-imaging),
  [Time of flight angiography](https://radiopaedia.org/articles/time-of-flight-angiography-1).
- Stejskal EO, Tanner JE. Spin diffusion measurements: spin echoes in the presence of a
  time-dependent field gradient. *J Chem Phys.* 1965;42(1):288–292.
- Haacke EM, Xu Y, Cheng YCN, Reichenbach JR. Susceptibility weighted imaging (SWI).
  *Magn Reson Med.* 2004;52(3):612–618.
- Wang Y, Liu T. Quantitative susceptibility mapping (QSM): decoding MRI data for a tissue
  magnetic biomarker. *Magn Reson Med.* 2015;73(1):82–101.
- Alsop DC, Detre JA, Golay X, et al. Recommended implementation of arterial spin-labeled
  perfusion MRI for clinical applications. *Magn Reson Med.* 2015;73(1):102–116.
- [BIDS specification: magnetic resonance imaging](https://bids-specification.readthedocs.io/en/stable/modality-specific-files/magnetic-resonance-imaging-data.html)
  for the `anat`, `dwi`, `perf` and `fmap` suffixes.
