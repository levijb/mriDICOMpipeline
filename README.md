# mriDICOMpipeline

From MRI scanner ZIP exports to one selected NIfTI scan per modality per visit, with every step
recorded and safe to rerun.

[![Tests and package](https://github.com/levijb/mriDICOMpipeline/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/levijb/mriDICOMpipeline/actions/workflows/ci.yml)
[![Python 3.11–3.15](https://img.shields.io/badge/python-3.11%E2%80%933.15-blue)](pyproject.toml)
[![Linux and Windows](https://img.shields.io/badge/platform-Linux%20%7C%20Windows-lightgrey)](docs/guide.md#development-and-validation)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

mriDICOMpipeline takes the DICOM ZIP exports of an MRI study and turns them into one NIfTI scan
per modality per visit, chosen for analysis. Its commands name and check each upload against
your list of visits, convert it with `dcm2niix`, choose a scan for each modality and write down
why, and hand a person every choice the rules cannot make. All state is kept on disk, so you
can rerun the same commands whenever new uploads arrive, on a study of hundreds of sessions:
finished work is skipped, and an interrupted run carries on where it stopped.

## How it works

```mermaid
flowchart LR
    U["ZIP exports<br>DicomUploads/Uploads/"] --> P("prepare")
    P --> D["SubjectsSorted/<br>DicomExtracted/"]
    D --> C("convert")
    C --> N["Niftis/"]
    N --> S("select")
    S --> F["Selected/ or BIDS/"]
    S -->|"open choices"| R("review")
    R -->|"selection_overrides.csv"| S
```

`prepare` checks each ZIP, names it if needed and extracts it; `convert` runs `dcm2niix`;
`select` chooses one scan per modality and visit and writes its reports, and with `--publish`
copies the chosen scans; `review` turns the choices it left open into pages, and
`review --apply` records the answers for the next `select`.

## Highlights

**Intake.** A ZIP without its final name, put in a folder named after its subject, is named
from that folder and the StudyDate in its headers, and checked against `sessions.csv`. ZIPs that
need a person move to `HELD_FOR_REVIEW/`, damaged ones to `CORRUPTED_FILE/` and copies of
prepared sessions to `DUPLICATES/`, so `Uploads/` empties and everything that needs attention is
in one place. See [Unnamed ZIPs](docs/guide.md#unnamed-zips-in-subject-folders) and
[Held ZIPs](docs/guide.md#held-zips).

```mermaid
flowchart LR
    U["ZIP in Uploads/"] --> P{"prepare"}
    P -->|"named and checked"| S["SubjectsSorted/S001/<br>S001_20260725.zip"]
    P -->|"needs a person"| H["HELD_FOR_REVIEW/"]
    P -->|"damaged"| C["CORRUPTED_FILE/"]
    P -->|"copy of a prepared session"| D["DUPLICATES/"]
    H -->|"checked again at each run"| P
    C -->|"checked again at each run"| P
```

**Fast, resumable runs.** After the first run, `prepare` reads only new or changed ZIPs; the
others are checked by size and time against the saved state, and no old DICOM file is opened. A
run stopped by Ctrl+C or a Slurm time limit, or killed outright, leaves nothing half-published,
and the next run carries on. See [Fast repeated runs](docs/guide.md#fast-repeated-runs) and
[Parallel work and recovery](docs/guide.md#parallel-work-and-recovery).

**Conversion** with `dcm2niix`. A session counts as `converted` only when every series holding
MR images has a valid volume, and its completion receipt records what was published and with
which converter. A complete session is never reconverted automatically: if its folder changes,
it is flagged and left as it is. See [What "converted" means](docs/guide.md#what-converted-means).

**Explainable scan selection.** `select` chooses one scan per modality per visit, and
`selection.csv` gives the reason for each choice: the deciding rule, the runner-up and the
winner's facts. A JSON profile sets the policies, and rows in `selection_overrides.csv` record a
person's decisions. Nothing is guessed: unless the profile says otherwise, repeats, scanner maps
without a clear source and missing evidence go to review. See
[Scan selection](docs/guide.md#scan-selection).

**The review sheet.** `review` turns each open choice into an offline page that shows the
candidates side by side, with their facts and the middle slice in each plane. The reviewer
writes a letter per row in `decisions.csv`, and `review --apply` checks every line before it
records anything. The pages read in a browser or in LibreOffice Writer. See
[Deciding the open choices](docs/guide.md#deciding-the-open-choices).

![A review sheet page for one T1 choice: three repeats of one 3D T1 protocol, A, B and C, in three columns, with their series, ranking, sequence and voxel facts, and the middle sagittal, coronal and axial slice of each; C is marked as the recommendation.](docs/images/review-row.png)

*Rendered from synthetic data (a 3-D head phantom).*

**Two output layouts.** `select --publish` copies the chosen scans into plain folders
(`Selected/Subjects/S001/20260725/T1/`), or with `--bids` into a BIDS dataset; CI checks a
synthetic one with the BIDS validator. `Niftis/` stays the complete conversion and is never
changed. See [Scan selection](docs/guide.md#scan-selection) and
[BIDS output](docs/guide.md#bids-output).

**Built for a cluster.** The commands run one after another in one compute allocation; none
submits jobs or hardcodes an account or partition. Each command locks the folders it uses, so
two runs that share one cannot overlap. The [runbook](docs/runbook.md) has the Slurm settings.
See [Installation and first pilot](docs/guide.md#installation-and-first-pilot) and
[Parallel work and recovery](docs/guide.md#parallel-work-and-recovery).

**Clear about privacy.** The outputs are not de-identified. The guide lists the channels that
carry subject IDs and dates: file and folder names, upload paths, sidecars, NIfTI header text,
the original DICOM files, logs, review sheets and more. See [Privacy](docs/guide.md#privacy).

**Tested.** CI runs the tests on Linux and Windows with Python 3.11 to 3.15, and the
real-converter tests against a pinned `dcm2niix` release.
[`docs/readme-checklist.md`](docs/readme-checklist.md) maps each guarantee of the README and the
guide to the test or check that establishes it. See
[Development and validation](docs/guide.md#development-and-validation).

## What you get

```text
study/
  sessions.csv                       your visits: subject_id, scan_date
  DicomUploads/
    Uploads/                         new ZIPs, at any depth
    SubjectsSorted/S001/S001_20260725.zip
    HELD_FOR_REVIEW/  CORRUPTED_FILE/  DUPLICATES/     (made when needed)
  DicomExtracted/Subjects/S001/20260725/dicom/00000001.dcm
  Niftis/Subjects/S001/20260725/ADC/S001_20260725_ADC_<stable-token>.nii.gz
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

## Quick start

You need Python 3.11 or newer, `pydicom` (pip installs it), and `dcm2niix` on `PATH` or given
with `--dcm2niix-bin /path/to/dcm2niix`. Linux and Windows are supported; macOS is not tested.
Install from a source checkout into an activated Python environment:

```bash
git clone https://github.com/levijb/mriDICOMpipeline.git
cd mriDICOMpipeline
python -m pip install .
```

Make a study folder outside the checkout with a `sessions.csv` like
[`examples/sessions.csv`](examples/sessions.csv), and put the ZIPs in `DicomUploads/Uploads/`.
Keep a copy of every ZIP outside the project before the first run. From the study folder
(inside one compute allocation on a cluster), run a pilot:

```bash
mri-dicom-pipeline prepare --dry-run
mri-dicom-pipeline prepare --limit 1
mri-dicom-pipeline convert --limit 1
```

The dry run changes nothing. It ends with a summary like this one, from a synthetic study (an
excerpt, with the project folder shortened to `...`):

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

After checking `Reports/pipeline.log` and the pilot NIfTI files in `Niftis/`, process the rest
and choose the scans:

```bash
mri-dicom-pipeline prepare
mri-dicom-pipeline convert
mri-dicom-pipeline select --publish    # Selected/selection.csv and Selected/Subjects/
mri-dicom-pipeline review              # a page for each choice left open, in Reports/review/
```

Start with `Reports/pipeline.log`, then `Reports/issues.csv`. The guide's
[Installation and first pilot](docs/guide.md#installation-and-first-pilot) gives the options,
and the [runbook](docs/runbook.md) the first production run.

## Documentation

- [User guide](docs/guide.md): input rules, held ZIPs, fast runs and recovery, scan selection,
  the review sheet, BIDS output, privacy and the report files, in full.
- [Operator runbook](docs/runbook.md): the first production run, resolving holds, crash
  recovery and Slurm settings.
- [Checklist](docs/readme-checklist.md): each guarantee the README and the guide make, and the
  test or check that establishes it.
- [Tests](tests/README.md): the two test suites and how to run them.

## License

Apache License 2.0; see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).
