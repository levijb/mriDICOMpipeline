# mriDICOMpipeline

[![Tests and package](https://github.com/levijb/mriDICOMpipeline/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/levijb/mriDICOMpipeline/actions/workflows/ci.yml)
[![Python 3.11–3.15](https://img.shields.io/badge/python-3.11%E2%80%933.15-blue)](pyproject.toml)
[![Linux and Windows](https://img.shields.io/badge/platform-Linux%20%7C%20Windows-lightgrey)](docs/guide.md#development-and-validation)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

**Turn an MRI study's DICOM ZIP exports into one analysis-ready NIfTI scan per scan type per visit, with a written
reason for every choice.**

A command-line tool for studies whose scans arrive in batches. Put the ZIPs in one folder and run four commands in
order. When new uploads arrive, run the same commands again: finished work is skipped, and an interrupted run picks up
where it stopped.

<p align="center">
  <img src="docs/images/pipeline-overview.svg" width="1000" alt="The pipeline from left to right: DICOM ZIPs, prepare, convert, select, and one scan per type per visit in Selected or BIDS. Below: ZIPs set aside by prepare, summarize for the whole study, review for the close calls, and export for a copy to share.">
</p>

[Quick start](#quick-start) · [Commands](#the-commands) · [How a scan is chosen](#how-a-scan-is-chosen) ·
[Sharing](#sharing-a-copy) · [User guide](docs/guide.md) · [Runbook](docs/runbook.md)

## Quick start

You need Python 3.11+ and `dcm2niix` (on `PATH`, or given with `--dcm2niix-bin`); pip installs `pydicom`. Linux
and Windows are supported; macOS is not tested.

**1. Install** into an activated Python environment:

```bash
git clone https://github.com/levijb/mriDICOMpipeline.git
cd mriDICOMpipeline
python -m pip install .
```

**2. Set up a study folder** outside the checkout, with your list of visits in `sessions.csv` (like
[`examples/sessions.csv`](examples/sessions.csv)) and the ZIPs in `DicomUploads/Uploads/`. Keep a copy of every ZIP
outside the project before the first run.

**3. Try one session** from the study folder, then check `Reports/pipeline.log` and the images in `Niftis/`:

```bash
mri-dicom-pipeline prepare --dry-run   # report what would happen; changes nothing
mri-dicom-pipeline prepare --limit 1
mri-dicom-pipeline convert --limit 1
```

**4. Run the rest**, answer the open choices, and choose again:

```bash
mri-dicom-pipeline prepare
mri-dicom-pipeline convert
mri-dicom-pipeline select --publish    # the chosen scans, in Selected/Subjects/
mri-dicom-pipeline review              # a page for each choice left open, in Reports/review/
mri-dicom-pipeline review --apply Reports/review/<date_time>/decisions.csv
mri-dicom-pipeline select --publish
```

When something needs attention, start with `Reports/pipeline.log`, then `Reports/issues.csv`. See
[Installation and first pilot](docs/guide.md#installation-and-first-pilot) for the options, and the
[runbook](docs/runbook.md) for the first production run and Slurm.

<details>
<summary><b>Example dry-run summary</b></summary>

From a synthetic study (an excerpt, with the project folder shortened to `...`):

```text
DRY RUN SUMMARY (nothing was changed)

      2  unnamed ZIPs would be named and prepared
      2  named ZIPs would be prepared
      0  already prepared (no work)
      1  HELD: not prepared until fixed (listed below)
         1 -> HELD_FOR_REVIEW, 0 -> CORRUPTED_FILE, 0 stay where they are

HELD (1)

  S002  .../DicomUploads/Uploads/S002_20260804.zip
        Subject/date absent from reference CSV: ZIP-name date 20260804; DICOM StudyDate 20260804 (not listed for S002); nearest listed date for S002: 20260801 (3 days away); update the reference CSV, rename the ZIP, or use --allow-unlisted-dates for known IDs
        -> HELD_FOR_REVIEW
```

</details>

<details>
<summary><b>What the study folder looks like afterwards</b></summary>

```text
study/
  sessions.csv                       your visits: subject_id, scan_date
  DicomUploads/
    Uploads/                         new ZIPs, at any depth
    SubjectsSorted/S001/S001_20260725.zip
    HELD_FOR_REVIEW/  CORRUPTED_FILE/  DUPLICATES/     (made when needed)
  DicomExtracted/Subjects/S001/20260725/dicom/00000001.dcm
  Niftis/Subjects/S001/20260725/ADC/S001_20260725_ADC_<stable-token>.nii.gz
  Niftis/Subjects/S001/20260725/partial_coverage/T1/   scans that don't cover the whole brain
  Reports/
    pipeline.log  issues.csv  session_status.csv  renamed_uploads.csv
    review/<date_time>/              a review sheet: index.html, rows/, decisions.csv
  Selected/
    selection.csv  selection_volumes.csv
    Subjects/S001/20260725/
      T1/  T2/  FLAIR/  DWI/  ADC/  SWI/ ...  the selected acquisition of each modality
      selection.json
  selection_overrides.csv            the decisions review --apply records
```

</details>

## The commands

| Command | What it does | Writes |
|---|---|---|
| **1 · `prepare`** | Checks each ZIP's subject and date against `sessions.csv`, names it and unpacks it. Held, damaged and duplicate ZIPs are [set aside](docs/guide.md#held-zips). | `DicomExtracted/` |
| **2 · `convert`** | Runs `dcm2niix` on each prepared session and checks that [every image series converted](docs/guide.md#what-converted-means). | `Niftis/` |
| **3 · `select`** | [Chooses one scan per type per visit](docs/guide.md#scan-selection). `--publish` copies the chosen scans; `--bids` makes the copy a [BIDS dataset](docs/guide.md#bids-output). | `Selected/` or `BIDS/` |
| **4 · `review`** | Shows each choice `select` left open on an offline page, and [records your answers](docs/guide.md#deciding-the-open-choices). | `Reports/review/` |
| `summarize` | Optional. [Describes the study](docs/guide.md#summarizing-the-study) in tables and plots, and lists the subjects who [meet your criteria](docs/guide.md#criteria-across-sessions). | a summary folder |
| `export` | Optional. Writes a [checked copy to share](docs/guide.md#exporting-a-copy-to-share) from a BIDS dataset. | a new folder |

`mri-dicom-pipeline COMMAND --help` lists the options of each.

## How a scan is chosen

<p align="center">
  <img src="docs/images/select-decision.svg" width="1000" alt="Every candidate of one scan type in a visit is first ruled out or kept, then ranked. A clear winner is selected, one of several identical copies is selected, and repeats or scans with missing facts are left for review.">
</p>

`select` reads the scan parameters in the DICOM headers, not only the series names, and applies the rules in a JSON
profile. `selection.csv` gives the deciding rule, the runner-up and the winner's facts for each choice. What the rules
cannot settle goes to a review page: you write a letter per row in `decisions.csv`, `review --apply` checks every line,
and the next `select` uses your answers. What each scan type is: [MRI protocols](docs/mri-protocols.md).

<p align="center">
  <img src="docs/images/review-row.png" width="860" alt="A review sheet page for one T1 choice: three repeats of one 3D T1 protocol, A, B and C, in three columns, with their series, ranking, sequence and voxel facts, and the middle sagittal, coronal and axial slice of each, showing a T1-weighted head; C is marked as the recommendation.">
  <br><sub>A review page for one T1 choice; the rules recommend C. The head is synthetic, computed by
  <code>tools/docs/screenshots.py</code>.</sub>
</p>

## Seeing the whole study

`summarize` shows what a study holds before you choose anything: scan types, quality, protocols, scanners and follow-up.
Run on `select`'s output with criteria, such as two 3D T1 sessions about a year apart, it writes the subject list that
`select --publish --subjects` takes. The plots need the `plots` extra: `python -m pip install ".[plots]"`.

It also checks the images: `data/flagged_scans.csv` lists the scans whose noise, ghosting, position at the image's
edge or darkest slice is unusual for their scan type, for someone to look at. A flag is a warning only, and nothing is
left out because of it.

<p align="center">
  <img src="docs/images/scan-quality.png" width="760" alt="A summarize plot of made-up data: for T1, T2, FLAIR, DWI and SWI, the share of sessions whose best scan is 3D at 1.0 mm or finer, 3D at 1.3 mm or finer, or 2D.">
  <br><sub>One of the plots, from made-up data drawn by <code>tools/docs/study_plots.py</code>.</sub>
</p>

## Sharing a copy

The pipeline's own outputs are **not** de-identified. `export` writes a separate copy for a collaborator under a data
use agreement, or a de-identified and defaced one for the public:

<p align="center">
  <img src="docs/images/export-release.svg" width="1000" alt="export writes a copy of the BIDS dataset. A collaborator's copy that is not defaced is ready to share. A defaced copy waits for you to check its images: approve releases it, discard removes it.">
</p>

Defacing needs FSL and runs on Linux or macOS. Screenshots, secondary captures and scanned documents that their DICOM
headers mark are [left out](docs/guide.md#no-screenshots-in-a-bids-root), since their pixels can show a name; no pixel
is read, so look at what you share. Read [Exporting a copy to share](docs/guide.md#exporting-a-copy-to-share)
and [Privacy](docs/guide.md#privacy) before anything leaves the project; your IRB or privacy office decides what may.

## What you can rely on

| | |
|---|---|
| **Originals stay whole** | `prepare` moves ZIPs but never modifies or deletes one, and `select` only copies from `Niftis/`. |
| **Complete or flagged** | A finished session whose folder changes is [flagged, not reconverted](docs/guide.md#what-converted-means). |
| **Fast reruns** | After the first run, `prepare` reads [only new or changed ZIPs](docs/guide.md#fast-repeated-runs). |
| **Safe to interrupt** | Ctrl+C, a Slurm time limit or a killed run [leaves nothing half-published](docs/guide.md#parallel-work-and-recovery), and each command locks the folders it uses. |
| **Traceable choices** | `selection.csv` explains each choice; `selection_overrides.csv` records each decision a person made. |
| **Tested on every change** | On Linux and Windows with Python 3.11 to 3.15, a pinned `dcm2niix` and the BIDS validator. The [checklist](docs/readme-checklist.md) maps each guarantee to its test. |

## Documentation

- [User guide](docs/guide.md): every rule, option and report file, including [unnamed ZIPs](docs/guide.md#unnamed-zips-in-subject-folders).
- [Operator runbook](docs/runbook.md): the first production run, resolving holds, crash recovery, upgrades and Slurm.
- [MRI protocols](docs/mri-protocols.md): what each scan type the pipeline labels is and shows, with sources.
- [Checklist](docs/readme-checklist.md): each guarantee, and the test or check behind it.
- [Tests](tests/README.md) and [development](docs/guide.md#development-and-validation): the test suites and how to run them.

## License

Apache License 2.0; see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).
