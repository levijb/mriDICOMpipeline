# mriDICOMpipeline

[![Tests and package](https://github.com/levijb/mriDICOMpipeline/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/levijb/mriDICOMpipeline/actions/workflows/ci.yml)
[![Python 3.11–3.15](https://img.shields.io/badge/python-3.11%E2%80%933.15-blue)](pyproject.toml)
[![Linux and Windows](https://img.shields.io/badge/platform-Linux%20%7C%20Windows-lightgrey)](docs/guide.md#development-and-validation)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

**Turn an MRI study's DICOM ZIP exports into one analysis-ready NIfTI scan per modality per visit, with a written
reason for every choice.**

mriDICOMpipeline is a command-line tool for studies whose scans arrive in batches. Put the ZIPs in one folder and
run four commands in order. Each one records its work on disk, so when new uploads arrive you run the same commands
again, even on a study of hundreds of sessions: finished work is skipped, and an interrupted run picks up where it
stopped.

[Quick start](#quick-start) · [User guide](docs/guide.md) · [Runbook](docs/runbook.md) ·
[MRI protocols](docs/mri-protocols.md) · [Checklist](docs/readme-checklist.md) · [Tests](tests/README.md)

## How it works

```mermaid
%%{init: {"flowchart": {"rankSpacing": 36, "nodeSpacing": 50}}}%%
flowchart TD
    U[("Uploads/<br>ZIP exports + sessions.csv")]
    U ~~~ G0["&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;"]
    U --> P("1 · prepare")
    P -. "needs attention" .-> H[("HELD_FOR_REVIEW/<br>CORRUPTED_FILE/<br>DUPLICATES/")]
    P -->|"SubjectsSorted/<br>DicomExtracted/"| C("2 · convert")
    C ~~~ G1["&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;"]
    C -->|"Niftis/"| S("3 · select")
    S -. "open choices" .-> R("4 · review")
    S -->|"--publish"| F[("Selected/ or BIDS/<br>one scan per modality<br>per visit")]
    R -. "answers" .-> S

    classDef step fill:#dbeafe,stroke:#2563eb,color:#1e3a8a,font-weight:bold
    classDef data fill:#f1f5f9,stroke:#64748b,color:#0f172a
    classDef aside fill:#f8fafc,stroke:#94a3b8,color:#475569,stroke-dasharray:4 3
    classDef ghost fill:none,stroke:none
    class P,C,S,R step
    class U,F data
    class H aside
    class G0,G1 ghost
```

<sub>Read from the top left. Solid arrows are the main path, labelled with the folders each step writes. Dashed
arrows are the paths that wait for a person.</sub>

## The four steps

### 1 · `prepare`: check, name and unpack each ZIP

> **Reads** `DicomUploads/Uploads/` · **writes** `SubjectsSorted/` and `DicomExtracted/`

Each ZIP's subject and date are checked against `sessions.csv`, your list of visits. A ZIP without its final name,
put in a folder named after its subject, is named from that folder and its DICOM StudyDate. Accepted ZIPs are moved
into `SubjectsSorted/` and unpacked. The rest are set aside: `HELD_FOR_REVIEW/` for a person to look at,
`CORRUPTED_FILE/` if damaged, `DUPLICATES/` if it repeats a prepared session. Held and damaged ZIPs are checked
again at every run, so fixing `sessions.csv` releases a held ZIP. See [Unnamed ZIPs](docs/guide.md#unnamed-zips-in-subject-folders) and
[Held ZIPs](docs/guide.md#held-zips).

### 2 · `convert`: turn DICOM into NIfTI

> **Reads** `DicomExtracted/` · **writes** `Niftis/`

`convert` runs `dcm2niix` on each prepared session. A session counts as `converted` only when every series holding
MR images has a valid volume. A complete session is never converted again automatically: if its folder changes, it
is flagged and left as it is. See [What "converted" means](docs/guide.md#what-converted-means).

### 3 · `select`: choose one scan per modality per visit

> **Reads** `Niftis/` · **writes** `Selected/selection.csv`, and with `--publish`, the chosen scans

`select` follows the policies in a JSON profile, and `selection.csv` explains every choice: the deciding rule, the
runner-up and the winner's facts. When the rules cannot decide, for example between repeats of one scan, the choice
is left open for review instead of guessed. `--publish` copies the chosen scans into plain folders, or with `--bids`
into a BIDS dataset; `Niftis/` is never changed. See [Scan selection](docs/guide.md#scan-selection) and
[BIDS output](docs/guide.md#bids-output).

Before any `select`, right after `convert`, the optional `summarize` command describes the whole study with plots:
its modalities, scan quality, protocols, years and scanners. Every summary and plot opens with its Included line, such
as `Included: All data; 127 subjects with 1043 sessions`; a session is one subject's scans on one date. See
[Summarizing the study](docs/guide.md#summarizing-the-study).
After a `select` run without `--publish`, `summarize --output-root` describes the scans it chose, and with criteria
counts the subjects with enough qualifying sessions across time, for example two 3D T1 sessions about a year apart. It
reads `select`'s reports, never an image, and writes the subject list that `select --publish --subjects` takes. See
[Criteria across sessions](docs/guide.md#criteria-across-sessions).

After `select --bids --publish`, `export` writes a copy to share: for a collaborator under a data use agreement, or
de-identified and defaced for the public. See
[Exporting a copy to share](docs/guide.md#exporting-a-copy-to-share).

### 4 · `review`: decide the open choices

> **Reads** the choices `select` left open · **writes** a review sheet in `Reports/review/`

Each open choice becomes an offline page showing the candidates side by side, with their facts and the middle slice
in each plane. The reviewer writes a letter per row in `decisions.csv`; `review --apply` checks every line before it
records anything, and the next `select` uses the answers.
See [Deciding the open choices](docs/guide.md#deciding-the-open-choices).

<p align="center">
  <img src="docs/images/review-row.png" width="860" alt="A review sheet page for one T1 choice: three repeats of one 3D T1 protocol, A, B and C, in three columns, with their series, ranking, sequence and voxel facts, and the middle sagittal, coronal and axial slice of each, showing a T1-weighted head; C is marked as the recommendation.">
  <br><sub>A review page for one T1 choice; the rules recommend C. The head is synthetic, computed by
  <code>tools/docs/screenshots.py</code>.</sub>
</p>

## Quick start

You need Python 3.11+ and `dcm2niix` (on `PATH`, or given with `--dcm2niix-bin`); pip installs `pydicom`. Linux
and Windows are supported; macOS is not tested.

**1. Install** into an activated Python environment:

```bash
git clone https://github.com/levijb/mriDICOMpipeline.git
cd mriDICOMpipeline
python -m pip install .
```

**2. Set up a study folder** outside the checkout, with a `sessions.csv` like
[`examples/sessions.csv`](examples/sessions.csv) and the ZIPs in `DicomUploads/Uploads/`. Keep a copy of every ZIP
outside the project before the first run.

**3. Run a pilot** from the study folder (on a cluster, inside one compute allocation), then check
`Reports/pipeline.log` and the NIfTI files in `Niftis/`:

```bash
mri-dicom-pipeline prepare --dry-run   # report what would happen; changes nothing
mri-dicom-pipeline prepare --limit 1   # --limit 1: work on one new or changed session only;
mri-dicom-pipeline convert --limit 1   #   sessions already finished are skipped and don't count
```

**4. Process the rest**, then record the review answers and choose again:

```bash
mri-dicom-pipeline prepare
mri-dicom-pipeline convert
mri-dicom-pipeline select --publish    # Selected/selection.csv and Selected/Subjects/
mri-dicom-pipeline review              # a page for each choice left open, in Reports/review/
mri-dicom-pipeline review --apply Reports/review/<date_time>/decisions.csv
mri-dicom-pipeline select --publish
```

When something needs attention, start with `Reports/pipeline.log`, then `Reports/issues.csv`. See
[Installation and first pilot](docs/guide.md#installation-and-first-pilot) for the options and the
[runbook](docs/runbook.md) for the first production run.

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

## Why it's built this way

- **Rerun whenever new data arrives.** All state is kept on disk, so the same commands pick up only what is new.
  → [Fast repeated runs](docs/guide.md#fast-repeated-runs)
- **Problems collect in one place.** Set-aside ZIPs get their own folders, and unresolved problems are listed in
  `Reports/issues.csv`. → [Held ZIPs](docs/guide.md#held-zips)
- **Every choice can be traced.** `selection.csv` explains each choice; `selection_overrides.csv` records each
  decision a person made. → [Scan selection](docs/guide.md#scan-selection)
- **People make the hard calls.** Repeats, scanner maps without a clear source and missing evidence go to review
  unless the profile says otherwise. → [Deciding the open choices](docs/guide.md#deciding-the-open-choices)
- **The conversion stays whole.** Selection only copies from `Niftis/`, which is never changed.
  → [BIDS output](docs/guide.md#bids-output)

## Built for real studies

<table>
<tr><td width="170"><b>Fast repeated runs</b></td><td>After the first run, <code>prepare</code> reads only new or changed ZIPs; no old DICOM file is opened. <a href="docs/guide.md#fast-repeated-runs">More</a></td></tr>
<tr><td><b>Safe to interrupt</b></td><td>Ctrl+C, a Slurm time limit or a killed run leaves nothing half-published; the next run carries on. <a href="docs/guide.md#parallel-work-and-recovery">More</a></td></tr>
<tr><td><b>Cluster-friendly</b></td><td>Runs in one compute allocation; no command submits jobs or hardcodes an account or partition. See the <a href="docs/runbook.md">runbook</a>. <a href="docs/guide.md#installation-and-first-pilot">More</a></td></tr>
<tr><td><b>No overlapping runs</b></td><td>Each command locks the folders it uses. <a href="docs/guide.md#parallel-work-and-recovery">More</a></td></tr>
</table>

## What makes it dependable

<table>
<tr>
<td width="50%" valign="top">

**Your ZIPs are never changed**<br>
`prepare` moves ZIPs; it never modifies or deletes one. <a href="docs/guide.md#held-zips">Held ZIPs →</a>

</td>
<td width="50%" valign="top">

**Complete or flagged**<br>
A converted session whose folder changes is flagged, not reconverted.
<a href="docs/guide.md#what-converted-means">What "converted" means →</a>

</td>
</tr>
<tr>
<td valign="top">

**Answers are checked first**<br>
`review --apply` checks every line before it records anything.
<a href="docs/guide.md#deciding-the-open-choices">Deciding the open choices →</a>

</td>
<td valign="top">

**Clear about privacy**<br>
The outputs are not de-identified; the guide lists where subject IDs and dates appear.
<a href="docs/guide.md#privacy">Privacy →</a>

</td>
</tr>
<tr>
<td colspan="2" valign="top">

**Tested on every change**<br>
CI on Linux and Windows with Python 3.11 to 3.15, a pinned `dcm2niix` release and the BIDS validator. The
[checklist](docs/readme-checklist.md) maps each guarantee to its test or check.
<a href="docs/guide.md#development-and-validation">Development and validation →</a>

</td>
</tr>
</table>

## Documentation

- [User guide](docs/guide.md): input rules, holds, recovery, scan selection, review, BIDS, privacy and report files.
- [Operator runbook](docs/runbook.md): the first production run, resolving holds, crash recovery and Slurm settings.
- [MRI protocols](docs/mri-protocols.md): what each scan type the pipeline labels is and shows, and where it is published.
- [Checklist](docs/readme-checklist.md): each guarantee in the README and the guide, and the test or check behind it.
- [Tests](tests/README.md): the two test suites and how to run them.

## License

Apache License 2.0; see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).
