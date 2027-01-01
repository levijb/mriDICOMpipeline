# mriDICOMpipeline user guide

The full reference for the `mri-dicom-pipeline` commands: what each one reads, writes, checks and
reports. For an overview and a quick start, see the [README](../README.md).

Four commands, designed for repeated batches on one allocated compute node:
`prepare` and `convert` turn DICOM ZIPs into NIfTI, and `select` chooses one
acquisition per modality for analysis; `review` turns each choice that `select`
leaves to a person into a page. An optional companion changes no pipeline
data: `summarize` describes the whole study after `convert` (it writes its own
report folder and fills `select`'s header cache), or, read-only, the scans a
`select` run chose; with criteria across time it counts the subjects and sessions
that meet them. `export` writes a copy of a BIDS dataset to give away.
Python 3.11+ and `pydicom` are required. Conversion also requires `dcm2niix`
on PATH, or an explicit `--dcm2niix-bin /path/to/dcm2niix`. Linux and Windows
are supported; macOS is not tested. Detailed operating procedures (first production run,
resolving holds, crash recovery, Slurm settings) are in
[`docs/runbook.md`](runbook.md).

## Contents

- [Installation and first pilot](#installation-and-first-pilot)
- [Input and identity](#input-and-identity)
  - [Unnamed ZIPs in subject folders](#unnamed-zips-in-subject-folders)
  - [Exams downloaded one scan at a time](#exams-downloaded-one-scan-at-a-time)
  - [Uploads and canonical ZIPs](#uploads-and-canonical-zips)
  - [Held ZIPs](#held-zips)
  - [Scans that don't cover the whole brain](#scans-that-dont-cover-the-whole-brain)
- [Fast repeated runs](#fast-repeated-runs)
- [What "converted" means](#what-converted-means)
- [Parallel work and recovery](#parallel-work-and-recovery)
- [Scan selection](#scan-selection)
  - [Deciding the open choices](#deciding-the-open-choices)
  - [BIDS output](#bids-output)
  - [Exporting a copy to share](#exporting-a-copy-to-share)
    - [Defacing (public mode and `--deface`)](#defacing-public-mode-and---deface)
  - [Summarizing the study](#summarizing-the-study)
    - [The protocol names](#the-protocol-names)
    - [The protocol check](#the-protocol-check)
    - [The image check](#the-image-check)
    - [Criteria across sessions](#criteria-across-sessions)
- [Privacy](#privacy)
- [Where to look](#where-to-look)
- [Development and validation](#development-and-validation)
- [Repository and data separation](#repository-and-data-separation)
- [License](#license)

## Installation and first pilot

Install from a source checkout into an activated Python environment:

```bash
python -m pip install .
```

The plots of `summarize` need matplotlib, as the `plots` extra:
`python -m pip install ".[plots]"` from a checkout, or
`pip install "mri-dicom-pipeline[plots]"`. Without it, `summarize` writes its
text and tables and draws nothing.

Defacing, in `export --mode public` and `export --deface`, needs the `deface`
extra (`pip install "mri-dicom-pipeline[deface]"`) and FSL, on Linux or macOS
([Defacing](#defacing-public-mode-and---deface)).

Keep study data separate from the code checkout when starting a new project.
Create `sessions.csv` in your study directory using the synthetic example in
`examples/sessions.csv`. Place incoming archives in `DicomUploads/Uploads`;
ZIPs that already have their final name (`S001_20260725.zip`) can also go
directly into `DicomUploads/SubjectsSorted/S001/`, where they are prepared in
place.
Keep a copy of every ZIP outside the project before the first run.
Run from that study directory, optionally inside one Slurm compute allocation:

```bash
mri-dicom-pipeline prepare --dry-run
mri-dicom-pipeline prepare --limit 1
mri-dicom-pipeline convert --limit 1
```

Use `--project-root /path/to/study` on each command to select another study.
The default is the current working directory, including after installation;
data is never implicitly written into the installed package. Relative path
arguments are resolved against the current working directory.
`python -m mri_dicom_pipeline` provides the same command interface.

After inspecting Reports/pipeline.log and the pilot NIfTI files:

```bash
mri-dicom-pipeline prepare
mri-dicom-pipeline convert
```

No account, partition, constraint, or memory requirement is hardcoded. These
commands do not submit job arrays. One optional single-node sbatch launcher
can run the same commands, using your cluster's normal resource settings.

`--session SUBJECT/SESSION` (repeatable, both commands) limits a run to the
named sessions, for example `--session S001/20260725`. `prepare --input-root`
and `--output-root` name other places for `DicomUploads/` and
`DicomExtracted/`. With `--session`, `prepare` leaves
every other upload where it is, under its name (0.29.4); an unnamed ZIP in a
named subject's folder is read, and renamed only when it is a named session.

## Input and identity

```text
study/
  sessions.csv
  DicomUploads/
    Uploads/                         # incoming ZIPs at any nesting depth
      11_133_upload/S001/x7f3k.zip   # an unnamed ZIP in its subject's folder
    HELD_FOR_REVIEW/                 # held ZIPs that need a person (made when needed)
      Subjects/S001/S001_20260802.zip  # each in its subject's folder (0.20.0)
      Subjects/UNKNOWN_SUBJECT/S003/a.zip  # an unnamed ZIP whose folder, S003, is no listed ID
      held_for_review.csv            # the ZIPs waiting here, where each came from, your notes
    CORRUPTED_FILE/                  # ZIPs that are cut short or damaged (made when needed)
      Subjects/<ID>/  corrupted_file.csv
    DUPLICATES/                      # copies of prepared sessions, to delete (made when needed; never read)
      Subjects/<ID>/  duplicates.csv
    SubjectsSorted/S001/
      S001_20260725.zip
      S001_20260725_2.zip
  DicomExtracted/Subjects/S001/
    20260725/dicom/00000001.dcm
    20260725_2/dicom/00000001.dcm
  Niftis/Subjects/S001/
    20260725/ADC/S001_20260725_ADC_<stable-token>.nii.gz
    20260725_2/ADC/S001_20260725_2_ADC_<stable-token>.nii.gz
```

ZIP names determine identity. Dates are eight digits, YYYYMMDD. An explicit
`_2` suffix means a distinct second session on that date and is carried through
all outputs/checkpoints. Higher integer suffixes are also accepted. Wrapper
directory names do not determine subject identity, except for unnamed ZIPs
(below).

### Unnamed ZIPs in subject folders

A ZIP whose name is not `ID_YYYYMMDD.zip` can be put in a folder named after
its subject anywhere below `Uploads/`, for example
`Uploads/11_133_upload/S001/x7f3k.zip`. At the start of each run, `prepare`
names it from the folder and the StudyDate in its DICOM headers, then
processes it as usual in the same run:

* the folder must be a subject ID in the reference CSV (the headers cannot
  name the subject);
* the StudyDate must be one of that subject's dates in the reference CSV, or
  within `--date-tolerance` days (default 2) of exactly one of them, in which
  case the listed date is used and the usual `date:` warning follows;
  `--allow-unlisted-dates` uses an unlisted StudyDate as it is;
* a different study on a date that already has a session (prepared, or named
  in the same run) gets the next suffix, `_2`, `_3`, numbered in order of
  StudyTime; the log says so in a warning;
* so does another part of the same exam: a ZIP of a study that already has a
  session, with no series in common with it (since 0.33.0). The ZIPs of one
  exam are numbered in path order, as they share the StudyTime, and `select`
  joins them again (see [Exams downloaded one scan at a
  time](#exams-downloaded-one-scan-at-a-time));
* a re-export of a session, that is a ZIP of the same study that holds at
  least one of its series, gets that session's name, and preparation then
  finds it a duplicate and sets it aside in `DUPLICATES/` (or holds a
  conflict) as usual.

The ZIP is renamed in place (`S001_20260725.zip` in the same folder) and then
moved into SubjectsSorted like any accepted ZIP. A ZIP that cannot be named
(no StudyDate, several StudyDates, no matching listed date, two listed dates
in range, a folder that is not a subject ID, a name already used in that
folder, a damaged or encrypted ZIP) stays unnamed with an issue, and is set
aside in `HELD_FOR_REVIEW/Subjects/<ID>/` or `CORRUPTED_FILE/Subjects/<ID>/`,
or in `Subjects/UNKNOWN_SUBJECT/<its folder's name>/` there when its folder is
no listed ID (see "Held ZIPs"). Unnamed ZIPs there are read again at each run
like those in `Uploads/`, with the folder they wait in as their subject folder
(`Subjects/S001/`, or `UNKNOWN_SUBJECT/S003/` once `S003` is listed), and
named where they wait once they can be. Every rename
is appended to `Reports/renamed_uploads.csv` (old and new path, StudyDate,
listed date, note), which is also the record for undoing one; if a run is
killed right after a rename, the next run writes its row. `prepare --dry-run`
prints each proposed name as `WOULD RENAME` and renames nothing. It ends with
a summary: how many ZIPs would be named, prepared or skipped, then every held
ZIP with its reason and where it would go (`-> HELD_FOR_REVIEW/Subjects/S001`,
`-> CORRUPTED_FILE/Subjects/S001`, or `stays (still copying?)`), every copy of a prepared
session it finds in the cache and where it would go (`-> DUPLICATES/Subjects/S001`), one
count line per set-aside folder for the ZIPs outside `Subjects/` that would move into it
(see "Held ZIPs"), and every proposed name
worth checking (a near date, an extra `_N` session, another part of an exam, a re-export). Date reasons give the StudyDate, the listed
or ZIP-name date and the subject. The headers of a
ZIP are read once (a sample of its DICOM objects) and cached in
`Reports/.naming_cache.json` until the ZIP changes; preparation still checks
every object, including every StudyDate, afterwards.

The reference CSV defaults to `sessions.csv` and requires `subject_id` and
`scan_date`. Dates may be YYYYMMDD, YYYY-MM-DD, or M/D/YYYY. IDs may contain
letters, digits, hyphens, and underscores; leading zeros are preserved.
To use a different file or column names on either stage:

```bash
mri-dicom-pipeline prepare --reference-csv /data/visits.csv --subject-column participant --date-column acquired
mri-dicom-pipeline convert --reference-csv /data/visits.csv --subject-column participant --date-column acquired
```

Blank rows are ignored; repeated pairs are
collapsed. Invalid reference rows are logged and ignored without editing the
CSV; a row with a valid ID and an invalid date still registers the ID, like a
row without a date. IDs that differ only by letter case (`S001` and `s001`) would share
folders on Windows, so every spelling of such an ID is ignored, with a warning
naming the rows. IDs equal to a Windows device name (`CON`, `PRN`, `AUX`,
`NUL`, `COM0`-`COM9`, `LPT0`-`LPT9`, in any case) are rejected. IDs without
dates still register the subject, but do not authorize an unlisted date.
ZIPs with unknown IDs or dates are held for review in `HELD_FOR_REVIEW/Subjects/<ID>/`. The reason puts the
ZIP-name date beside the DICOM StudyDate (and whether that date is listed for the subject) and the
subject's nearest listed date, so it shows whether to correct the reference or the ZIP name; the
headers are read once per ZIP. For an intentionally
unlisted date belonging to a known ID, pass `--allow-unlisted-dates` to both
commands or update the reference. `prepare` checks the reference only for ZIPs
it is about to work on; `convert` checks every session again before converting
it.

### Exams downloaded one scan at a time

Some exams are too big to export whole from the image archive, and some
archives export one ZIP per series. Keep the ZIPs as they come, one scan
each, and:

* put every ZIP in the subject's folder below `Uploads/`, unnamed, as above;
* the exam's date must be listed for the subject, as for any ZIP;
* expect one session for each ZIP (`20260725`, `20260725_2`, ...). The ZIPs
  need not be combined, and the order of the numbers doesn't matter;
* expect a note for each ZIP after the first, in the dry run's `CHECK THESE
  NAMES`, the log and `Reports/renamed_uploads.csv`. When the archive keeps
  the exam's StudyInstanceUID in every ZIP it reads `another part of the exam
  in session 20260725` (since 0.33.0; earlier releases prepared only the
  first of such ZIPs and held the rest). When it gives each export a new
  StudyInstanceUID it is the `second session on this date` warning;
* a ZIP downloaded twice is a duplicate, as for any session. A ZIP that
  shares a series with a session but holds more or fewer scans is held as a
  conflict: to prepare it too, name it with the next `_N` where it waits;
* a ZIP with no images, such as a structured report or a Siemens
  `PhoenixZIPReport` series, becomes a session with 0 volumes (since 0.33.1;
  see [What "converted" means](#what-converted-means)) and changes nothing in
  `select`;
* the visit waits until every ZIP of that date is converted, so prepare and
  convert all of them before relying on `select`;
* each ZIP is converted alone, so a ZIP of one scan has no 3D T1 to compare
  with: only the minimum lengths decide whether it goes to `partial_coverage/`
  (see [Scans that don't cover the whole
  brain](#scans-that-dont-cover-the-whole-brain)). A scan of the usual height
  placed too low is therefore not found;
* a map (ADC, trace, FA, QSM) or a reformat is matched to its source scan by
  its acquisition time, position and settings. Its header can also name the
  images it was made from, but `select` follows that only within one ZIP. A
  map that carries the time it was computed, not its source's, can therefore
  be left without a source, and `select` then asks for a review of an ADC or
  EADC map.

`select` then treats the sessions as the one exam they are (they keep the
exam's StudyDate and StudyTime): one clock and the scanner's series
numbers, a scan exported twice as a duplicate copy, and the contrast rules
over the whole exam (see "Sessions on one date are one visit" under [Scan
selection](#scan-selection)). Since 0.21.0 the exports must also share a
scanner, and every role row of such a visit carries the warning
`sessions_one_sitting`.

### Uploads and canonical ZIPs

Do not run `prepare` while copies into `Uploads/` are in progress, or copy each
ZIP under a temporary name (not ending in `.zip`) and rename it when the copy
is done. A partly copied ZIP cannot be opened: it is held where it is while it
may still be copying, and read again once its size or modification time
changes (see "Held ZIPs").

Preparation moves accepted ZIPs into SubjectsSorted. It never modifies or
deletes a ZIP. A ZIP held for a person is set aside with an issue (see "Held
ZIPs"); a ZIP whose preparation failed (for example for lack of space, or an
unreadable DICOM object inside a readable ZIP) stays where it is, with an
issue, and is tried again with `--retry-failed` or once it changes.
At the end of the run it deletes the folders the moves left empty: in each
top-level folder below `Uploads/` that a ZIP was moved out of, every empty
folder goes (including ones that were already empty), then that top-level
folder itself if nothing is left in it. In `HELD_FOR_REVIEW/`,
`CORRUPTED_FILE/` and `DUPLICATES/` (0.20.0), a subject folder below
`Subjects/` goes the same way once its last ZIP leaves (prepared after a fix,
moved, or deleted by you), and so does each top-level folder of the layout
before 0.20.0 once its ZIPs have moved into `Subjects/`. A folder holding any
file (a ZIP still waiting, `desktop.ini`, notes) stays, as do hidden folders,
links, top-level folders no ZIP was moved out of, `Uploads/` and the three
set-aside folders themselves, and their `Subjects/`. In the set-aside folders
the log gives counts only: how many folders went, and how many stay because
they hold other files (delete those by hand when they are not needed).
`DUPLICATES/` is never read: delete its ZIPs by hand, and their emptied
subject folders go at the next run.
**An accepted ZIP in SubjectsSorted is immutable:** if different bytes appear
at that path (for example a re-export copied over it), the session is held
and its extraction and NIfTI outputs stay unchanged. A corrected export
becomes a new `_N` session. The same bytes with a new file time (a restore
from backup) are accepted without extracting again. While such a hold is open,
each run hashes that ZIP again, and the hold clears once the original bytes
are back. `--force-reextract` never accepts changed bytes. A prepared session whose canonical ZIP disappears gets
a nonblocking `missing:` issue; conversion continues from the extracted copy.

### Held ZIPs

A ZIP that waits for a person is moved out of `Uploads/`, so that `Uploads/`
empties completely and everything that needs attention is in one place. Each
of the three set-aside folders keeps its ZIPs by subject, in `Subjects/<ID>/`
(0.20.0), and lists them in a CSV beside `Subjects/` (see "The CSV in each
folder" below). A ZIP's subject folder is:

* for a ZIP named `ID_YYYYMMDD.zip`: the ID in its name;
* for an unnamed ZIP: the name of the folder it was in, when that is an ID in
  the reference CSV (`Uploads/a/S001/x.zip` becomes
  `HELD_FOR_REVIEW/Subjects/S001/x.zip`; the naming step reads it there with
  `S001` as its subject folder);
* otherwise `Subjects/UNKNOWN_SUBJECT/<its folder's name>/`: an unnamed ZIP
  in a folder whose name is not a listed ID, such as a subject not yet in the
  reference CSV, a mistyped ID or a batch folder (`Uploads/b/S003/a.zip`
  becomes `HELD_FOR_REVIEW/Subjects/UNKNOWN_SUBJECT/S003/a.zip`). The folder
  keeps its name because the archive replaces the patient fields, so that
  name may be the only record of whose exam it is; the naming step reads it
  there again. A ZIP with no such folder, straight in `Uploads/`, waits in
  `Subjects/UNKNOWN_SUBJECT/` itself. Either way it stays held with the reason
  "no subject folder: if the folder it waits in is named with its subject's
  ID, add that subject and date to the reference CSV; otherwise move it into
  `Subjects/<ID>/` here, or name it `ID_YYYYMMDD.zip`";
* for a copy in `DUPLICATES/`: the subject of the prepared session it copies.

Its issue in `issues.csv` and the log name the new path:

* `HELD_FOR_REVIEW/`: a ZIP held for review: an unknown ID or an unlisted
  date, a name that is not `ID_YYYYMMDD.zip` directly in `Uploads/`, an
  unnamed ZIP that cannot be named, a StudyDate too far from the ZIP-name
  date, more than one study, two objects sharing a SOP Instance UID,
  different contents for an existing session, an extraction on disk that
  does not match, or an encrypted ZIP (upload an unencrypted export).
* `CORRUPTED_FILE/`: a ZIP that cannot be read (cut short by a download or
  upload, or damaged), once it has been unchanged for an hour (on Linux the
  newer of its modification and change times counts). A younger one stays in
  `Uploads/` with an issue, since it may still be copying, and is checked
  again at the next run.

Every run checks the ZIPs in both folders again, exactly as it would in
`Uploads/`, and never reads a ZIP again just because it moved. A held ZIP is
released without moving it by hand: correct the reference CSV (for an unnamed
ZIP in `UNKNOWN_SUBJECT/S003/`, add `S003` and its date: it is then named
where it waits), or rerun with
`--allow-unlisted-dates`, `--accept-date-mismatch SUBJECT/SESSION` or
`--accept-multi-study SUBJECT/SESSION`; it is then prepared and moved into
SubjectsSorted. A ZIP renamed or completed where it waits is read again, and
a ZIP moves between the two folders when its reason changes. For a ZIP in
`CORRUPTED_FILE/`, check `exam_status` in `corrupted_file.csv` before deciding
whether to download another copy. A broken copy with a session name keeps
that session from being converted until you delete the copy. Never moved: ZIPs in
SubjectsSorted, symbolic links, ZIPs whose preparation failed, and ZIPs
waiting for a crash-recovery decision. `prepare --dry-run` moves nothing.

**Nothing is overwritten.** An unnamed ZIP whose name is taken in its subject
folder gets ` (2)`, ` (3)`, ... before `.zip` (the naming step ignores an
unnamed ZIP's name; the CSV keeps the name it had). A named ZIP whose name is
taken in `HELD_FOR_REVIEW/` or `CORRUPTED_FILE/` stays where it is, with an
issue that says where the other waits: "a ZIP with this name already waits in
`HELD_FOR_REVIEW/Subjects/S001`; compare the two and delete one". In
`DUPLICATES/`, which nothing reads, a second copy with the same name takes
` (2)` too.

**Fixing a held ZIP where it waits.** You never need to move a ZIP out of a
set-aside folder: fix the cause (above), or fix the ZIP where it is, and the
next run reads it again there. For an unnamed ZIP in `UNKNOWN_SUBJECT/`: if
the folder it waits in is its subject's ID (`UNKNOWN_SUBJECT/S003/`), add that
subject and date to the reference CSV; otherwise move it into its subject's
folder in the same folder (create `Subjects/S001/` if it is not there), or
rename it `ID_YYYYMMDD.zip` where it is. The next run names it (or reads its
name) and prepares it; its row leaves the CSV, and the emptied folders go
(`UNKNOWN_SUBJECT/S003/`, then `UNKNOWN_SUBJECT/` once empty). `prepare`
never moves a ZIP that is already anywhere below `Subjects/`, so a ZIP you
put there stays there until it is prepared or moves to the other folder
because its reason changed. A ZIP in `UNKNOWN_SUBJECT/S003/` whose subject
is now listed but that is held for another reason (an unlisted date, say)
waits where it is, with `S003` in its row's `subject_id`.

**The CSV in each folder (0.20.0).** Beside `Subjects/`, each folder has a CSV
listing every ZIP in the folder now, wherever it is in the folder:
`held_for_review.csv`, `corrupted_file.csv` and `duplicates.csv`. One row per
ZIP, sorted by subject, then file:

| Column | What it holds |
|---|---|
| `subject_id` | the subject it belongs to: the ID in its name, or its folder's name when the reference CSV lists it (`UNKNOWN_SUBJECT` when neither; a ZIP in `UNKNOWN_SUBJECT/S003/` shows `S003` once `S003` is listed) |
| `file` | its path below the folder (`Subjects/S001/S001_20260725.zip`) |
| `original_folder` | the folder below `DicomUploads/` it came from (`Uploads/batch_1/S001`); for a ZIP you put in the folder by hand, the folder it was in when a run first found it |
| `original_name` | its name when it was set aside; it differs after a ` (2)`, or after you rename it |
| `set_aside` | when it entered the folder (date and time) |
| `reason` | in `HELD_FOR_REVIEW/` and `CORRUPTED_FILE/`, its open issue's reason; in `DUPLICATES/`, the session it copies (`S001/20260725`) and how: the same archive, or the same DICOM objects in another archive |
| `notes` | yours |

**Exam dates in `corrupted_file.csv` (0.22.0).** After `reason` and before
`notes`, this CSV has two more columns. `exam_date` shows the StudyDates
from the complete DICOM members at the readable start of the ZIP, in
`YYYY-MM-DD` form. Multiple dates appear in order, joined by `; `. A ZIP's
contents can give a different date from its name. `prepare` reads the dates
once per copy and checks their status against the current state and reference
CSV at every run. A dry run skips date recovery.

* `already prepared from another copy; delete this ZIP` means every recovered
  date has a prepared session for this subject. You can delete the broken ZIP.
* `listed in sessions.csv, not prepared; download this exam again` means at
  least one unprepared date is listed for this subject. Put a fresh copy in
  `Uploads/`. If there are several dates, check each against `sessions.csv`.
* `not in sessions.csv; add it if it belongs, then download it again` means
  the unprepared dates are absent from the reference CSV. Confirm the exam
  belongs before adding it and putting a fresh copy in `Uploads/`.
* `no subject: see the original_folder` means the recovered dates could not
  be matched to a subject. Use the original upload folder to identify it.
* `no date` means no date was recovered. A reason appears in parentheses when
  available. Use the original folder, file name or download source to identify
  the exam. If the ZIP could not be read at all, the next run tries again.

You decide when to delete a damaged ZIP. `prepare` never deletes it for you.
When you delete one, its row and cached dates disappear on the next run.

`prepare` writes the three CSVs at the end of every run that is not a dry
run, also when nothing moved (a folder that does not exist yet gets none). The
other columns come from a record `prepare` keeps itself, in
`Reports/.set_aside_record.json`, written before each move so that a killed
run loses no row; they are never read back from a CSV. Only `notes` is read
back: type a note in Excel or LibreOffice Calc and save the file as CSV (UTF-8
or Windows-1252, commas or semicolons, as `review --apply` reads them). A note
stays with its ZIP for as long as the ZIP stays in the folder, also after you
rename it or move it to another subject folder there (it is matched by the
ZIP's size and time), and leaves with its row when the ZIP leaves the folder.
A note belongs to the ZIP's place in the folder: a ZIP replaced at the same
path (a copy that finished, or one fixed and put back) keeps the row's note,
`original_folder` and `set_aside`, so clear the note when it no longer
applies. A CSV that cannot be written, for example while it is open in Excel
on Windows, is a warning: the run goes on, and the next run writes it. A CSV
saved while `prepare` writes it is read again, so the note is kept; saved
twice in that moment, it is left as you saved it, with the same warning. A CSV
that cannot be read, or that has lost its `file` or `notes` column, is left as
it is, notes included, with a warning at each run until you fix or delete it.
The CSVs hold subject IDs, dates and folder names, like the folders they sit
in; the lines the CSVs and the move into `Subjects/` add to the console and
the log give counts only.

**The record and its backup.** Once a ZIP has been set aside, each run that
is not a dry run ends by writing `Reports/.set_aside_record.json` and the same
content to `Reports/.set_aside_record.json.bak`: the record as the last
finished run left it. `prepare` checks the record at the start of every run,
the dry run too. A record that cannot be read, is not JSON (cut short, for
example) or does not have the record's shape stops the run with exit 2 and
one error line that names the file and says what to do, before anything is
moved or written. Then choose:

* **Copy `Reports/.set_aside_record.json.bak` over the record.** The CSVs get
  back every `original_folder` and `set_aside` as the last finished run left
  them. A run killed after moving ZIPs and before it finished moved some that
  the backup does not know; for those, the next run gives the folder they wait
  in now as `original_folder` (for a ZIP in `UNKNOWN_SUBJECT/S003/` its subject
  is still in the folder's name).
* **Delete the record** to start a new one. Every waiting ZIP's
  `original_folder` then becomes the folder it waits in now, and `set_aside`
  that run's time; your notes stay, as they live in the CSVs. The message says
  when there is no backup to copy.

A missing record is not an error: a project that never set a ZIP aside has
none, and one you deleted starts a new record.

**From the layout before 0.20.0.** Until 0.20.0 a set-aside ZIP kept its path
below `Uploads/` (`HELD_FOR_REVIEW/a/S001/x.zip`). At the start of each run,
`prepare` moves every ZIP in the three folders that is outside `Subjects/`
(that layout, or a ZIP you dropped into the folder by hand) into its
`Subjects/<ID>/`, opening none, with the same rules as above. Its issue, its
cached entry and its cached headers follow it, and the old folders go once
empty. In the CSV its `original_folder` is the `Uploads/` path the old layout
mirrored, and its `set_aside` time is that run's (earlier versions recorded no
time). `prepare --dry-run` gives one count line per folder, such as
`     12  ZIPs in HELD_FOR_REVIEW outside Subjects/ would move into Subjects/<ID>/`.

**Duplicates (0.8.0).** A copy of a session that is already prepared, either
the same archive or the same DICOM objects in another archive, is moved the
same way to `DUPLICATES/` (`Uploads/a/S001_20260725.zip` becomes
`DUPLICATES/Subjects/S001/S001_20260725.zip`, and a second copy with that name
`S001_20260725 (2).zip`). It is a leftover to delete, not a problem:
it gets no row in `issues.csv` and does not change the exit code. The log
names each move, and a line before the run's `END` line counts them
(`Set aside 3 duplicates in .../DUPLICATES (copies of prepared sessions;
delete them)`). Copies found by an earlier version, which waited in `Uploads/`
or `HELD_FOR_REVIEW/`, are set aside from the cache without being read again.
Nothing reads `DUPLICATES/`, so deleting a ZIP there changes nothing; a copy
put back into `Uploads/` is read like any new upload. A copy that cannot be
moved (a file held open, for example) stays where it is, cached, with a log
line, and is set aside from the cache at a later run. The state forgets a copy before it moves, so
a run killed in between reads that one ZIP once more at the next run. A
different archive with different contents is not a duplicate: it is held in
`HELD_FOR_REVIEW/`. `prepare --dry-run` lists the copies it finds in the
cache; a new copy is found only by reading it, in the real run.

Viewer software, previews, DICOMDIR indices and non-DICOM files are omitted
from extracted output; **extensionless DICOM objects are supported**. Archive
member paths are not used as extraction paths. The original ZIP retains all
ancillary files. ZIP members are streamed to completion to check their CRCs;
obviously short uncompressed image objects are also rejected, and so is an
object that looks cut off: a member with the `DICM` mark or a `.dcm` name that
cannot be read, a `DICM` file without a complete file meta group, or an MR
image object without its SOP Class UID, Rows or Columns. Other `DICM` files
without a SOP class (vendor files) are left out. Such a reason names the
member by its position and size in the ZIP, never by its name. Objects that
repeat byte for byte are stored once. A ZIP is held when two objects share a
SOP Instance UID but differ, or when it holds more than one study; accept a
genuine multi-study session with `--accept-multi-study SUBJECT/SESSION`.
This cannot establish whether the original export included every acquired
image. Nested ZIP containers and loose, already-unzipped exports are not
accepted in this version: supply the original session ZIPs.

Archives are assumed to come from your own scanner exports; they are parsed
in-process. Before extracting, `prepare` checks that the ZIP's contents fit on
disk with a reserve to spare: 5% of the filesystem or 50 GiB, whichever is
smaller. A ZIP that does not fit is left in place with an issue. On
quota-managed storage, check your quota as well; the check sees only free
space.

Header dates are cross-checks only. A StudyDate that differs from the
ZIP-name date by up to `--date-tolerance` days (default 2) is recorded as a
warning. A StudyDate further away holds the ZIP until its name is corrected,
or until the date is accepted with `--accept-date-mismatch SUBJECT/SESSION`;
the reason says whether the StudyDate is listed for the subject.
`prepare --date-tolerance 0` holds any difference; a larger value widens the
window for both this check and the naming of unnamed ZIPs.
Subject identity never comes from patient identification fields or a matching
spreadsheet. Generated sidecars include selected technical fields and the
validated filename identity. Two date fields sit side by side so they can be
compared: `session_date` is the date in the ZIP name, and `dicom_study_date`
is the StudyDate read from the session's DICOM headers. If there are several
dates, they are comma-separated. If there is no date, the field is `null`.

Since 0.23.0, published sidecars also keep the scanner's `SeriesDescription`,
`ProtocolName`, `StudyDescription` and `ProcedureStepDescription`. The latter is
dcm2niix's name for the DICOM `PerformedProcedureStepDescription`. New
conversions take these fields from the converter JSON, trim surrounding
whitespace and omit empty fields. Standard and BIDS select publications
carry the same descriptions. The export command omits them.

### Scan lists

Every `convert` run except a dry run maintains one `sessions_scan_info.csv` in
`Niftis/Subjects/<ID>/` and one combined `Niftis/sessions_scan_info.csv`.
There is a row for each published NIfTI, including derived images such as
overlay masks. Sessions in `Niftis/.pending/` are excluded. The file path
is relative to `Niftis/`. Rows are sorted by session label, then numeric
series number and file. The files use UTF-8 with a BOM and CRLF for Excel.

The columns appear in this order.

    subject_id, session, file, scan_type, series_number, series_description,
    protocol_name, study_description, procedure_step_description, image_type,
    mr_acquisition_type, manufacturer, model, field_strength_t, tr_ms, te_ms,
    ti_ms, flip_deg, slice_thickness_mm, voxel_mm, matrix, n_volumes, echo_number,
    coverage_mm, slice_plane, fov_mm, t1_fraction, partial_coverage, coverage_clues

Image type words are separated by a backslash. TR, TE and TI are in
milliseconds. Voxel size in millimeters, matrix and volume count come from
the NIfTI header. The spatial columns use x × y × z.

The last six columns (0.29.0) give each scan's brain coverage (see [Scans
that don't cover the whole brain](#scans-that-dont-cover-the-whole-brain)):

* `coverage_mm`: its lengths in millimeters, LR × AP × SI;
* `slice_plane`: `axial`, `coronal` or `sagittal`, such as
  `axial oblique 20°` when tilted by more than 10 degrees, or `unknown`;
* `fov_mm`: its two in-plane lengths, in LR, AP, SI order;
* `t1_fraction`: the share of the session's 3D T1 it overlaps, LR × AP × SI,
  such as `1.00 × 0.32 × 1.00` (empty without a T1, or for a scan that is not
  assessed);
* `partial_coverage`: the reasons it is partial, such as
  `AP 54 mm < 120; AP 32% of T1 < 60%` (empty unless partial);
* `coverage_clues`: the clue words, such as `fat_sat_name; orbit_name`.

A derived copy has its volume's values. A conversion made since 0.29.0 takes
them from each sidecar's `coverage` block. An older one is never moved: its
values are computed from its headers and sidecars, and its scans stay in
their type folders even when the `partial_coverage` column has a reason.

`convert` atomically rewrites a subject's CSV after a publication changes
or is removed, or if its CSV is missing or unreadable. A CSV with other
columns counts as unreadable, so after an upgrade that adds columns the
first `convert` rewrites every subject's CSV once. A subject with no
publication has no CSV. Every real run rebuilds the combined file from the
subject rows. An unchanged run with readable CSVs reads no sidecars for
this step. A dry run writes neither file.

### Adding descriptions to existing conversions

The first `convert` after upgrading to 0.23.0 also updates existing
publications. It searches the extracted DICOM objects for one usable header
per converted series, stopping once it has found them all. It uses each
series' own study and procedure text, including in a ZIP with multiple
studies. The update writes new sidecars, inventory and receipt, and uses
hard links to retain the image and companion bytes. On a filesystem where
linking fails, it copies unchanged files. The existing conversion recovery
mechanism handles a killed run. Stop and rerun `convert` to resume.
With `--session SUBJECT/SESSION`, the update checks only the named
sessions. Omit `--session` to update all eligible publications.

If the extraction changed or is missing or invalid, `convert` logs the
count and leaves the old publication alone. Its scan CSV description cells
are blank until you explicitly reconvert it. Fields from an individual
series whose header cannot be found or read also stay blank.

### Scans that don't cover the whole brain

Since 0.29.0 `convert` measures how much of the brain each volume covers, and
files a volume that doesn't cover it in a folder of its own inside the session
folder, under its usual name:

    Niftis/Subjects/S001/20260725/partial_coverage/T1/S001_20260725_T1_<stable-token>.nii.gz

Its derived copies (`_Eq_`, `_Tilt_`, `_ROI`, `_ADC`), `.bval` and `.bvec`
sit beside it. The typical case is a brain and orbits exam, whose orbit series
cover about half the brain. The session's receipt, inventory and crash-safe
publication cover the folder like any other.

**Measuring.** Everything comes from the NIfTI header and its dcm2niix
sidecar; no DICOM object is read. A voxel axis's length is its voxel count
times its voxel size, from the sform, else the qform, else the voxel sizes
alone. The axes are matched to left-right (LR), front-back (AP) and up-down
(SI) by their direction, so an oblique slab is measured across its own
thickness. The slice plane (axial, coronal or sagittal) is that of the axis
with the largest voxel size, with its obliquity when that is over 10 degrees.
dcm2niix turns a 3D scan to the nearest standard orientation, so when the
voxels are the same size on two or three axes the DICOM orientation in the
sidecar (`ImageOrientationPatientDICOM`) gives the plane. A header with voxel
sizes only has plane `unknown`. The field of view is the two in-plane lengths.
A header that states no voxel size (a length of 0 or not a number) is not
measured and gets no verdict.

**Which scans are assessed:** T1, T1_POST, FLAIR, T2, DWI, SWI, SWI_PHASE,
ADC, EADC, QSM and GRE. Every other scan type (LOCALIZER, MRA, MRV, PERFUSION,
SWI_MINIP, OTHER) is measured and recorded, but never assessed and never
moved. So is a localizer under another name (its ImageType says LOCALIZER) and
every single-slice image, whatever its type. A type added later is recorded,
not moved, until someone decides. There is no proton-density type: a PD series
is filed as T2 when its name also says T2, otherwise as OTHER.

**A scan is partial when either rule finds a reason:**

1. **A length under its minimum:** 100 mm LR, 120 mm AP or 90 mm SI. The
   reason reads `SI 52 mm < 90`.
2. **It overlaps less than 60% of the session's 3D T1** along one of its own
   axes. The reason reads `AP 32% of T1 < 60%`. The T1 is the conversion's
   largest 3D T1 or T1_POST with no rule 1 reason; on each axis its length
   counts as at most a whole brain (140 mm LR, 170 mm AP, 130 mm SI). This
   catches a slab of the right height placed too low.

Lengths are rounded to 0.1 mm and fractions to 0.01 before they are compared,
so 89.9 mm is partial and 90.0 mm is not. The T1 belongs to one conversion,
that is one upload: a ZIP of one scan has none, so only rule 1 applies to it
(see [Exams downloaded one scan at a time](#exams-downloaded-one-scan-at-a-time)).

**Clues** are recorded as evidence and never decide:

* `orbit_name`: ORBIT, ORBITS or ORB in the series description or protocol
  name;
* `orbit_study`: the same in the study or procedure step description;
* `fat_sat_name`: FS, FATSAT, FAT SAT, SPIR, SPAIR or STIR in the series
  description or protocol name;
* `small_fov`: an in-plane length under 180 mm.

Words are matched whole (`ORBITAL` is not ORBIT). Only these four words are
recorded; no description text is copied.

**Where it is recorded:**

* Every volume converted since 0.29.0 has a `coverage` block in its sidecar:
  `revision`, `grid` (`sform`, `qform` or `pixdim`), `coverage_mm` [LR, AP,
  SI], `slice_plane`, `obliquity_deg`, `fov_mm`, `reference_fraction` [LR,
  AP, SI] (null without a T1), `partial` (null when not assessed), `reasons`
  and `clues`.
* `sessions_scan_info.csv` has six columns for it (see [Scan
  lists](#scan-lists)).
* `convert`'s note for the session counts the volumes moved, for example
  `1 volume(s) in partial_coverage/`.

`export` never copies the block: its sidecars keep technical fields only. Nor
do `select --bids` sidecars. `select`'s standard layout copies the whole
sidecar, block included.

**Older conversions stay where they are.** A session converted before 0.29.0
is never moved; its scan-list columns are computed from its headers and
sidecars. Only an explicit `convert --force-reconvert --session KEY` files it
with the rule. Its partial scans then move, which changes their volume and
candidate IDs in `select`'s reports. A `selection_overrides.csv` row that
names one of them, or a `none` row that saw it, becomes stale: that modality
is `review_required` (`override_stale`) until it is reviewed again.

**`select` decides as before.** It reads a volume's type from the folder after
`partial_coverage/` (`partial_coverage/T1/` is T1), so its labels, roles,
outcomes and reasons are unchanged. Its own `partial_coverage` reason is a
different rule: T1, T1_POST, FLAIR and T2 need a slice stack of at least
110 mm (`min_extent_mm`). The two can disagree. An axial T2 with 100 mm of
slices stays in `T2/`, yet `select` gives it `partial_coverage`. A coronal T1
with 112 mm of slices goes to `partial_coverage/T1/` (under 120 mm AP), yet
`select` can choose it.

A scan in `partial_coverage/` has a different path, so a different volume and
candidate ID, from what an earlier version would have given it. Where scans
tie on every ranked fact, `select` may then name the other of two identical
copies, another of equal runners-up, or number BIDS runs that share a series
number the other way. A session without a scan in `partial_coverage/` gets the
same reports as before.

Not to be confused with a `partial` conversion, which lacks a required series
(see [What "converted" means](#what-converted-means)), or with
`--accept-partial`.

## Fast repeated runs

The first run hashes each new ZIP and inventories its DICOMs. Later preparation
runs scan **ZIP paths under Uploads, HELD_FOR_REVIEW, CORRUPTED_FILE and
SubjectsSorted only** (DUPLICATES only to list its ZIPs in `duplicates.csv`
and move them into `Subjects/`, never to read one), compare size/mtime
with cached state, and check small completion records/directory timestamps.
They do not enumerate or read old DICOM files. Conversion selects sessions
from the cache; it does not perform another Python DICOM header pre-scan.

Unchanged successful sessions are skipped. Missing output directories and
file deletions/renames in managed output directories invalidate their receipts.
In-place edits to existing files that preserve directory timestamps are not
detected by this fast check. Use `--audit` for an explicit, slower per-file
content check; with `prepare`, it also re-hashes canonical ZIPs, so an edit
that kept a ZIP's size and time is caught. A published folder that the state
does not record (after the state was rebuilt, or a run was killed while
publishing) is adopted when its receipt matches and every listed file has
its recorded size; under `--audit` every listed file must also hash to its
recorded value (0.21.0), and a folder that fails is not adopted (`convert`
raises an `output:` issue for it). Keep `Reports/.state` and the hidden
receipt/inventory files in each session; deleting these removes the
fast-resume information.

State keeps absolute paths. **Moving a project is not supported yet:** when no
recorded ZIP lies under the configured uploads folder, `prepare`, `convert` and
`select` refuse to run and say the project appears moved.

Unchanged failures/partial conversions are recorded and **not retried by
default**, so repeated batches do not continually reprocess a known bad scan.
After addressing the cause, pass `--retry-failed`. When the cause is in the
data itself (for example an aborted diffusion run whose last volume is
incomplete, which makes dcm2niix exit with an error), review the issue and
accept the session with `convert --accept-partial SUBJECT/SESSION`: it is
converted again and published with every valid volume, the accepted errors
are recorded in its receipt and in `session_status.csv`, and later runs treat
it as done. A timeout, or a session in which no MR image series converted
(an excused series such as a screen capture does not count), is never
accepted. The option accepts the errors of the run it is given to, so use it
only after reviewing them.
New/changed inputs are
considered automatically. Interrupted, unfinished work is retried automatically
on the next invocation, except an interrupted explicit reconversion.
`--force-reextract` and `--force-reconvert` explicitly bypass the relevant
successful caches. `--limit N` selects work after cache checks, so a pilot can
reach new scans beyond already completed ones.

An exact repeat ZIP is skipped. A differently packaged ZIP containing the
same set of DICOM file contents is also skipped. Its incoming copy is set
aside in `DUPLICATES/` with no row in `issues.csv` (see "Duplicates"), and
can be deleted; a copy that could not be moved stays cached where it is, and
later runs do not repeatedly hash it.
Different DICOM contents with the same session name are held, preserving both
archives. Resolve the naming explicitly, for example `_2` for a second
session. Different anonymized headers can make the same acquisition appear
different; the pipeline never guesses that such inputs should be merged.

## What "converted" means

A session is `converted` only when dcm2niix exited 0, **every required series
has at least one valid volume**, nothing failed to organize, and no unexpected
files remain. Required series are those holding MR image objects; other
series (for example Siemens CSA Non-Image objects or reports) stay in
`DicomExtracted/` and are listed as excused. A session that misses a required
series is `partial`, even when dcm2niix exits 0 (it does so for some series it
cannot decode).

A session with no images at all (reports, raw data, spectroscopy or other
objects without pixels, usually one series exported alone) has nothing to
convert. Since 0.33.1 it is `converted` with 0 volumes, without running
dcm2niix, and its log line says `no images to convert`; earlier releases
failed it, and `select` waited for its whole visit. A visit of only such
sessions has every modality `missing` in `selection.csv`, so check there that
the scans of an exam were exported. Images that give no volume, of any class,
are still an error.

The pipeline checks its own handling: published NIfTI files decompress to
exactly the bytes dcm2niix wrote, companions are copied intact, and required
series are accounted for. **Whether dcm2niix converts correctly (orientation,
slice order, spacing, scaling, voxel values) is dcm2niix's responsibility.**

**A complete session is never reconverted automatically.** If its folder is
changed or disappears, the session gets an `output modified` issue and is left
as it is. Restore the folder and run `convert --audit --session KEY` to
revalidate it, or reconvert it explicitly with
`--force-reconvert --session KEY`. An explicit reconversion refuses a folder
holding files that are not in its inventory, so files people add are never
deleted. If a reconversion fails, the complete folder and its record stay in
place; the failed attempt is reported next to it.

Each conversion records its provenance in its receipt and state: package
version, run ID, converter path and options, and converter versions. Nothing
compares provenance with the current environment, so outputs made with an
older dcm2niix stay `converted`; reconvert explicitly after an upgrade if you
need new outputs.

## Parallel work and recovery

Each worker handles one subject at a time; dates within that subject run
serially. Conversion workers launch independent dcm2niix processes, so they
use multiple CPUs despite Python's thread-based orchestration. The default
is min(4, SLURM_CPUS_PER_TASK), or one worker outside Slurm. Set `--workers N`
to choose explicitly; it cannot exceed SLURM_CPUS_PER_TASK when that variable
is present. Converter math threads are capped at one; staging is uncompressed
and the pipeline performs gzip compression once per volume. More workers
require more memory and temporary disk space. Benchmark your node before
increasing concurrency. The same settings apply to preparation workers.

One coordinator writes state, CSVs and permanent logs. Every result has a
numbered journal; the index is saved periodically and on exit, with the
previous index kept as `index.json.bak`. After a crash, journals newer than
the saved index are replayed, so no session rolls back. Each command locks
every storage folder it touches (uploads, DICOM, NIfTI, reports, staging), so
two commands that share any folder cannot run at once. The lock depends on
the filesystem's advisory locks; if runs start from more than one machine on
shared storage, perform the two-node check in the runbook first.

Outputs are staged in an isolated directory, validated, then published through
a sibling directory swap. Each publication is recorded first; after a crash,
the next run rolls back an interrupted swap, redoes unfinished work, or keeps
a published folder only after checking every listed file. JSON uses an
explicit technical field list. Matching .bval/.bvec companions are renamed
with their image. A DICOM overlay plane (graphics stored with the images,
group 6000) comes out of dcm2niix as a 0/1 mask without a sidecar; it is
published next to its image as `<image name>_ROI1.nii.gz` (`_ROI2` and so on
for further planes). In the same way, a series with uneven slice spacing also
yields `<image name>_Eq_1.nii.gz`, a copy resampled to even spacing (the same
rule covers dcm2niix's `_Tilt_1` gantry-tilt copies, not reproduced with MR
test data). Such a session converts, with a nonblocking `spacing:` issue
saying a slice may be missing. A GE diffusion series that holds the combined
image next to the direction images yields `<image name>_ADC.nii.gz`, published
the same way. A Siemens physiological log (`…_PhysioLog`) becomes two
`_physio` files and no image; they are not published (the DICOM object stays
in DicomExtracted). All converted series/components are retained in `Niftis/`;
the separate `select` command chooses among them (see "Scan selection"). Classification is a heuristic that matches
whole words in the series description (revision 3: for example `AX T2* GRE`
is GRE, `SWI mIP` is SWI_MINIP, `HEADCOIL T1` is T1); review before analysis.
[MRI protocols](mri-protocols.md) describes each label's scan type and the
words that give it.

SIGTERM (for example a Slurm time limit) and Ctrl+C stop the run in order:
converters are stopped (on Linux with every process they started), sessions
still running are recorded as interrupted with their working files kept, and
nothing more is published. The exit code is 143 after SIGTERM and 130 after
Ctrl+C. On Windows, processes started by the converter are not stopped.
`prepare` also stops between ZIPs while it reads ZIP headers to name them or
plans its work, before any work starts: the header cache keeps what was
read, ZIPs already set aside stay where they are, and no work starts. A
stopped `--dry-run` ends without its summary. While naming and planning,
`prepare` logs its progress every 30 seconds.

A session's conversion may take 4 hours; `convert --timeout SECONDS` changes
that. A nonzero converter exit, timeout, no valid volumes or unresolved artifacts
cannot become a successful cache entry. Valid partial output goes under
`Niftis/.pending/<id>/<session>/...`; original converter working files are kept
and their path is written to issues.csv. These exceptional directories need
manual review/cleanup once resolved (see the runbook); nothing deletes them
automatically. Successful temporary work is cleaned up. The default working
root is project/.work. `--staging-root` on conversion can select node-local
scratch; failed scratch files may be removed by the cluster after the job,
while published partial volumes remain in Niftis/.pending.

## Scan selection

`select` chooses one acquisition per modality folder for each converted
session and explains every choice. With `--publish` it copies the result into
a separate folder. `Niftis/` stays the complete conversion and is never
changed.

```bash
mri-dicom-pipeline select              # reports only, in Selected/
mri-dicom-pipeline select --publish    # also build Selected/Subjects/<id>/<session>/
mri-dicom-pipeline select --publish --subjects project_ids.csv --output-root /data/ProjectX \
    --modalities T1,FLAIR --isotropic --max-voxel-mm 1.2 --field-strength 3 --complete-only
```

With `--publish` every evaluated visit is published, also one whose
modalities all wait for review (its folder then holds only `selection.json`).
Each published session looks like this:

```text
Selected/Subjects/S001/20260725/
  T1/  T1_POST/  T2/  FLAIR/  one image each: the selected scan and its .json
  GRE/        one acquisition
  DWI/        the diffusion source with .bval/.bvec (and any _ADC companion
              or reverse phase-encode b0 scan that belongs to it)
  ADC/  EADC/ scanner maps computed from that DWI source
  SWI/  SWI_PHASE/  SWI_MINIP/  QSM/  the selected susceptibility acquisition,
              its phase images and the products made from it
  LOCALIZER/  MRA/  MRV/  PERFUSION/  every volume (no selection rules yet)
  OTHER/<modality>/     with --extras: reformats, alternatives, excluded volumes and
                        what a structural folder leaves out
  OTHER/UNCLASSIFIED/   with --extras: volumes no rule could place
  selection.json
```

* **A structural folder holds one image.** `T1/`, `T1_POST/`, `T2/` and
  `FLAIR/` each hold the selected scan and its sidecar, so a script that
  takes `T1/*.nii.gz` gets one file. Scanner reslices, projections and
  secondary images of the scan stay in `Niftis/`, and so do its other echoes
  and its phase image (of a dual-echo PD/T2 the T2 echo is copied, of a
  multi-echo T1 the first echo; its combined image is a scanner product and
  stays too) and dcm2niix's `_ROI`, `_Eq` and `_Tilt` companions. The
  decisions are the same: `selection_volumes.csv` lists each volume left out
  with its fate, `export_status` `omitted` and `export_reason`
  (`derived_not_exported` or `secondary_echo`), and `selection.json` lists
  them and the companions under `omitted`. `--extras` copies the volumes to
  `OTHER/<modality>/`.
* **Elsewhere one acquisition can be several files:** its echoes, its
  magnitude and phase images, its gradient files. Scanner products (ADC,
  minIP, the processed SWI image) join their own folder only when the
  acquisition they were made from is the one selected. When the export holds no scan of the
  kind a product is made from (an ADC without any diffusion series), the
  product is selected on its own if it is the only one of its kind:
  `selected_fallback` with `decided_by` `no_parent`. Two or more go to
  review. An image made from the map is no second map (0.33.4, QSM reformats
  since 0.29.2). A reformat (`ImageType` `REFORMATTED` or `MPR`) is never
  copied to a role folder, so it never counts, and a role that has only a
  reformat is `missing`. A projection (`MIP`, for example) of an ADC, EADC or
  QSM map gives way to the map, and is taken when it is alone.
* **Identity comes from the DICOM headers,** not only from the description:
  sequence parameters decide T1, T1_POST, T2 and FLAIR; gradient files decide
  DWI. Headers are read once per session and cached in
  `Reports/.selection_cache/`, so reruns open no DICOM file when the cached
  header facts still apply. When only the conversion receipt changes,
  `select` and master `summarize` retain the series header facts and refresh
  the NIfTI volume facts in their shared cache. This also applies after a
  later reconversion of the same extraction.
* **The description's label is a hint.** A "T1 FLAIR" (a T1-weighted
  inversion recovery that the classifier files under `FLAIR/`) is selected as
  the T1, and a dark-fluid SPACE labelled T2 as the FLAIR, when their
  parameters say so. A T1 SPACE or CUBE, a 2D T1 gradient echo and a GE CUBE
  FLAIR with a short inversion time, which no parameter family names, are
  taken by their label when their parameters lie within stated ranges, as
  `selected_fallback` only and with the warning `family_by_label`.
* **Contrast phase** comes from a bolus time, the contrast agent tag, or a
  post or pre word in the description. Without them, a scan is timed against
  the series that have such post evidence: before them all it is
  precontrast, after one it is postcontrast. Only series acquired on the
  scanner count (not screen saves or scanned documents), and series number 0
  or a number reused within a session is ignored. A scan placed before them
  by acquisition time alone must lie 5 minutes or more before the first one,
  in an exam whose post-contrast series all say so in their description while
  the scan does not (`contrast_evidence` `time_order`). When nothing decides,
  a T1 goes to review (`contrast_unknown`); a session with no contrast
  evidence at all is presumed precontrast. A pre-by-timing scan in an exam
  that does not name its post series is marked `contrast_timing_unconfirmed`
  for a spot check (see the runbook). When the contrast tags and the name say
  different things, such as an agent on a `T1 W/O CONTRAST`, the tags decide
  and the scan has the warning `contrast_tag_name_disagree` (0.33.4).

  An agent tag on every series of an exam says nothing about one of them, so
  there the names decide (0.33.5). A scan whose name says nothing then has an
  unknown phase (`contrast_evidence` `agent_tag_exam_wide`), is not timed
  against the others, and goes to review if it is the best T1. The name of a
  reformat made from it does not count for it.
* **Contrast words in a series name** (0.29.6) are read in this order:

  | The description has | For example | It says |
  |---|---|---|
  | with and without, pre and post | `W/WO CONTRAST`, `PRE/POST`, `W/ CON AND W/O CON` | nothing: this describes the exam |
  | `POST`, or `+C` or `C+` as a word | `AX T1 POST`, `AX T1 +C` | post |
  | `PRE`, `NONCONTRAST` | `T1 PRE GAD` | pre |
  | without, unless it is about a technique | `T1 W/O CONTRAST`, also written `W_O`, `W O` or `W/0`, and before the agent `W.O`, `W OUT`, `WITH OUT`, `T1W/O` or `W/OCONTRAST` (0.33.2); not `T1 W/O FS`, `T1 GAD W/O FS` or a Dixon `W_OUT` | pre |
  | another word for the agent | `T1 WITH CONTRAST`, `T1 GAD`, `T1 GD`, `T1 CE`; since 0.33.5 also `T1CE`, `T1 W/ CON` and the brand names below | post |

  The brand names are `DOTAREM`, `MULTIHANCE`, `PROHANCE`, `MAGNEVIST`,
  `OMNISCAN`, `CLARISCAN`, `ELUCIREM`, `VUEWAY` and `EOVIST`, and every name
  with `GAD` at its start or `GADO` in it, such as `GADAVIST`. `CON` counts
  only behind a with or a without, so `T1 CON` says nothing.

  `POST FOSSA` (the posterior fossa), and `PRE OP` and `POST OP` (before and
  after an operation, also written `PRE-OP` or `PRE OPERATIVE`), are not about
  contrast and say nothing (0.33.5), and neither do `PRE/POST OP` and `PRE OP
  AND POST OP`. Another word of the name still counts: `T1 POST FOSSA GAD` and
  `T1 PRE OP GAD` are post, and `T1 POST OP W/O CONTRAST` is pre.

  The protocol name is read the same way, but only when the description says
  nothing about contrast and the protocol names a T1 sequence
  (`t1_mprage_sag_post`): a name such as `BRAIN WITH CONTRAST` is the exam's.
* **"Best" means the best protocol fit,** not image quality: 3D before 2D,
  native resolution (from the acquisition matrix, not the reconstructed
  grid), diffusion directions and b-value, phase images and echo count.
  Scans below the consensus tier (a 2D T1, a 5 mm FLAIR) are selected as
  `selected_fallback` unless `--no-fallback` is given.
* **A 3D T1 is in the 3D tiers** (T1 and T1_POST alike) when its native
  pixels are at most 1.3 mm and its slices at most 1.5 mm (1.3 mm before
  0.14.0), so a 0.94 x 0.94 x 1.4 mm T1 ranks above any 2D T1 and is
  `selected`. A 3D T1 with larger pixels or thicker slices ranks below the
  2D T1s, as a fallback. Within a tier the finer scan wins: each counts as
  its largest native side, and anything finer than 1.1 mm as 1.1 mm. A 3D
  gradient-echo T1 without an inversion pulse ranks below the
  inversion-prepared ones (MPRAGE, BRAVO, TFE) and, for T1, is a fallback.
* **Nothing is guessed.** Repeats of one protocol, scanner products (ADC,
  minIP, processed SWI, QSM) that cannot be tied to a unique source among the
  scans present, and missing evidence that could
  change the choice give `review_required`. The folder then stays empty until
  a reviewer decides in `selection_overrides.csv`, with the review sheet
  ("Deciding the open choices") or by hand (see the runbook).
  Duplicate copies (one acquisition saved under two series numbers, usually
  by an archive export) need no review when they hold the same image:
  `select` reads both NIfTI files and, when their voxels and header geometry
  are equal and their scaling is equal to within 1 part in 100,000, selects
  the lower series number (`decided_by` `duplicate_copy`). Copies that differ
  give `review_required` (`duplicate_copies_differ`). A profile with
  `"duplicate_policy": "review"` sends every duplicate to review, and one
  with `"repeat_policy": "later"` (or `"earlier"`) takes that scan of a
  repeat whose order the times and series numbers agree on.
* **Sessions on one date are one visit.** Two studies of a subject on one day
  (`20260725` and `20260725_2`) usually hold different modalities, so their
  scans are ranked together and published to one folder,
  `Selected/Subjects/S001/20260725/`. `Niftis/` keeps one folder per session.
  The visit is evaluated once every session of that date is converted.
  The same modality in both studies is a repeat, decided by the usual rules.
  For contrast timing and repeat order, the `_2` session's scans count as
  later. In the reports, `session` is the date and `sessions` lists the
  visit's sessions; overrides also name the date as `session`.
  Sessions from one sitting (the same StudyDate and StudyTime, which
  separate exports of one exam keep) are one exam on one clock (0.19.0):
  * a scan in two of them (one series exported twice) is a duplicate copy,
    decided as above;
  * a repeat is ordered by its real scan times, whichever ZIP holds it;
  * the contrast rules see the whole exam: an agent tag on a scan exported
    alone still counts, and timing compares scans across the ZIPs.

  Since 0.21.0 one sitting needs one scanner: sessions with one StudyDate
  and StudyTime join only when they share at least one (manufacturer,
  model, field strength), taken from their series whose image type says
  `ORIGINAL`. A derived series (a reformat, for example) can carry another
  field strength or model in a genuine split export, so it does not count.
  A session with no such series joins on the StudyDate and StudyTime alone,
  as before; sessions that share no scanner are different exams, and
  separate sittings. Every role row of a visit with two or more sessions in
  one sitting carries the warning `sessions_one_sitting`, so these visits
  can be found.
  Sessions from different sittings work as before: the later study counts
  as later.
* **One clock across midnight.** Times of day become seconds from a
  session's first series. An exam that crossed midnight would put its first
  scans after its last, so `select` first puts a session's times on one
  clock (0.21.0): it finds the largest gap between consecutive series times
  on the 24-hour circle, counting the gap from the last time back round to
  the first. When the largest gap is not that one, the series after it came
  first and those before it are on the next day. Only a session whose
  series are more than 12 hours apart can change, and no StudyTime is
  needed (a StudyTime of 000000 changes nothing). Separate exports of one
  exam across midnight share that clock. The header cache marks the entries
  written this way; an older entry whose times are more than 12 hours apart
  is read again once.

What to select and copy:

| Option | Effect |
|---|---|
| `--output-root DIR` | reports and sessions go to DIR (default `PROJECT_ROOT/Selected`), for example a new analysis project |
| `--subjects CSV` | only subjects in the CSV's `subject_id` column (or `--subject-column`) |
| `--modalities T1,FLAIR` | only these folders are selected, reported and copied (folder names, any letter case). SWI brings its phase images; scanner maps such as ADC must be listed to be copied |
| `--extras` | also copy the scans that were not selected, and the volumes a structural folder leaves out, into `OTHER/<modality>/` (and `OTHER/UNCLASSIFIED/` when no modalities are listed); off by default |
| `--complete-only` | publish a session only when every modality in `--modalities` has a selection |

Requirements (a scan that fails one cannot be selected; when none passes,
the folder stays empty and `reasons` names the requirement):

| Option | Scans allowed | Reason when failed |
|---|---|---|
| `--3d-only` | 3D T1, T1_POST, T2, FLAIR, SWI, QSM and GRE (DWI is exempt) | `not_3d` |
| `--isotropic` | native voxel sides within 20% of each other | `not_isotropic` |
| `--max-voxel-mm MM` | every native voxel side at most MM; "1 mm" scans are often 0.94-1.11 mm natively, so 1.2 means "about 1 mm" | `voxel_too_large` |
| `--min-directions N` | diffusion scans with at least N directions in one shell | `too_few_directions` |
| `--no-fallback` | scans in a preferred tier only (no 2D T1, no FLAIR or T2 thicker than 3 mm), and no scanner product selected without its source scan | `fallback_only` |
| `--field-strength 3` or `1.5,3` | sessions from scanners of these field strengths (a header value of 2.89 counts as 3) | session `session_excluded` |
| `--manufacturer GE` or `GE,SIEMENS` | sessions from these manufacturers | session `session_excluded` |

Native resolution comes from the acquisition matrix and slice thickness,
never from the reconstructed pixel size. When the headers do not give what a
requirement needs (for example a missing acquisition matrix), the scan goes
to review (`native_unknown`, `field_strength_unknown`), never to a guess.
`--profile FILE` merges a JSON profile over the built-in rules, including a
`require` block per modality when modalities need different requirements,
for example `{"roles": {"T1": {"require": {"isotropic": true, "max_voxel_mm": 1.2}}}}`.
`--session`, `--dry-run` and `--audit` work as for the other commands
(`--session` naming any session of a visit evaluates the whole visit). With
`--audit`, `select --publish` also hashes every file a published visit's
inventory lists before it counts the visit unchanged (0.21.0): a file whose
bytes changed in place, its size kept, makes the visit published again from
its sources, which `--audit` has hashed too. Without `--audit` only the
sizes are compared. Every
option is recorded in each session's `selection.json` and in the profile
hash in the reports; use one output folder per set of criteria.
* **Files are copies.** Each NIfTI and companion is a byte copy of its source;
  each JSON sidecar is the source sidecar plus `selection_role`,
  `selection_fate`, `selection_candidate_id`, `selection_profile` and
  `source_nifti`. A published session is replaced when a decision changes,
  but never when it holds files that are not in its inventory.

`selection.csv` has one row per session and modality (`outcome`:
`selected`, `selected_fallback`, `review_required`,
`no_eligible_candidate`, `missing`, `kept_all`, `session_excluded`,
`source_not_ready`), with
the deciding rule, the runner-up, reasons, warnings and the winner's
facts. `selection_volumes.csv` has one row per volume, with its role, its
acquisition, its fate and the folder it went to; for a volume a structural
folder leaves out, `export_status` and `export_reason` say why. `select` exits 0 when
nothing needs attention and 2 when a role needs review, a session could not
be evaluated (other than not yet converted), or a publication was refused.
It never writes to `DicomExtracted/`, `Niftis/` or the pipeline state, and
it runs only while no `prepare` or `convert` holds those folders.

**`protocol_change`** in `selection.csv` names what differs between a
modality's selected scan and the selected scan of the same subject's
previous session that has one: `manufacturer`, `model`, `field_t`, `family`,
`mr_acq`, `native_max_mm` (the voxel's largest side, by more than 0.2 mm)
and, since 0.30.0, `tr_ms`, `te_ms`, `ti_ms` and `flip_deg` (TR, the first
echo's TE, the inversion time and the flip angle: by more than 5% of the
larger value, or recorded in one of the two scans only). The names are
joined by `;`, and the values are in the scans' rows of
`selection_volumes.csv`. The cell is empty for a subject's first session and
where nothing differs. It informs only: no decision reads it. For the scans
whose settings are unusual across the whole study, see `summarize`'s
["protocol check"](#the-protocol-check).

**When a session is not ready.** A visit is evaluated once every session of
it is ready: converted, its folders unchanged, and not held. Since 0.21.0 a
session is also not ready when `convert` would refuse it now, read from the
issues `prepare` and `convert` left (the rules of the reference CSV are not
worked out again):

* an open blocking `prepare` issue for its subject and session, for example
  a replacement upload of a converted session that waits in
  `HELD_FOR_REVIEW/`: reason `held by prepare`;
* an open `convert` hold on the session, for example a subject or date taken
  out of the reference CSV: reason `held by convert: <convert's reason>`
  (the reason up to its first semicolon).

Its rows are `source_not_ready` with that reason, in a `--session` run too,
and `summarize` counts it the same way. Run `prepare` and `convert` before
`select`, as a chain does, so the issues are current; once the hold is
resolved and `convert` has run, the next `select` evaluates the visit again.
A session never converted stays `not_converted`.

**Folders that are not in the current selection.** `select` never moves or
deletes a visit folder in the output root (owner decision, 0.21.0). A
`--publish` run without `--session` lists in `not_current.csv`, beside
`selection.csv`, every visit folder (`Subjects/<ID>/<visit>/`, or
`sub-<ID>/ses-<visit>/` in a BIDS root) that it neither published nor found
unchanged, one row per folder in the order of `selection.csv`, with
`subject_id`, `session`, `reason` and `detail`:

| `reason` | The folder's visit | `detail` |
|---|---|---|
| `not_in_state` | has no session in the pipeline state | |
| `subject_not_listed` | belongs to a subject outside `--subjects` | |
| `not_ready` | is not ready (above) | the readiness reason, as in `selection.csv` |
| `excluded` | fails the scanner requirement (`session_excluded`) | `field_strength` or `manufacturer` |
| `review_required` | could not be checked against the scanner requirement | `field_strength_unknown` or `manufacturer_unknown` |
| `incomplete` | lacks a listed modality under `--complete-only` | the modalities and their outcomes |
| `refused` | was evaluated, but its publication or BIDS plan was refused (see the log) | why |
| `not_evaluated` | was not reached: the run was stopped | `the run stopped before this visit` |

The folders stay where they are. **Analyses must use `selection.csv`** (or
leave out the visits `not_current.csv` lists) rather than walking the
folders: a folder in the output root is not necessarily in the current
selection. A file, a hidden folder, a link and a folder whose name is no
subject ID or visit are never listed. The list is written whole each run,
the header alone when there are none; the log gives one warning with the
count, and the END line `not_current=N`. It is no issue, so the exit code
does not change. A `--session` run sees only part of the output root and
writes no list (its END line says `not_current=not_checked`); a dry run logs
the count and writes nothing. The run record (`selection_run.json`) names
the list its run wrote, and `summarize --output-root` gives the count (and
warns when another run wrote the list). In a BIDS root `.bidsignore` lists
`not_current.csv`; `participants.tsv` and the sessions tables are left as
they are, so they still name these visits.

### Deciding the open choices

`review` turns each choice that `select` left to a person into a page, and
records the answers without retyping IDs:

```bash
mri-dicom-pipeline review                 # a sheet in Reports/review/<date_time>/
mri-dicom-pipeline review --roles T1 --warnings contrast_timing_unconfirmed,family_by_label
mri-dicom-pipeline review --apply Reports/review/20261206_101500/decisions.csv
```

It reads the selection reports, the header cache and the candidates' NIfTI
files and conversion sidecars. It writes one new folder:

```text
Reports/review/20261206_101500/
  index.html       every row, by role and reason, with links
  rows/R001.html   one page per row
  img/             the middle slice of each candidate in each plane (PNG)
  decisions.csv    the to-do: one line per row, to fill in
  sheet.json       what --apply checks the filled-in file against
  review.log       counts and timings
```

* **Rows:** every `review_required` role of an analyzed visit and, with
  `--warnings`, every selected role that carries one of those warnings, to
  spot-check (rows an override decided are left out). A row's page shows the
  reason in the runbook's words, the rule's recommendation and runner-up, the
  override rows the choice already has, and every candidate the role can
  choose: series number and description, family, tier, eligibility and the
  reasons it was ruled out, 2D/3D, TR, TE, TI, flip angle, orientation, voxel
  size, number of slices, contrast phase and evidence, image type, and the
  middle slice in each plane, with the subject's left on the left. Rows about
  contrast add the exam's series in acquisition order, in minutes from the
  first series (never clock times), with each series' own post-contrast
  evidence. The page takes the name from the conversion sidecar's
  `SeriesDescription`, then `ProtocolName` when there is no series description.
  When both are empty or the sidecar is unavailable, the page marks the
  selection vocabulary as “(words only)”.
* **Letters, not IDs.** Each candidate gets a letter (A, B, ...) in
  acquisition order. In `decisions.csv` the reviewer writes `choose`,
  `exclude` or `none` in `action`; `candidate_id` holds the recommendation's
  letter (on a spot-check, the selected scan's), and another letter names
  another candidate. A spreadsheet can change an ID, but not a letter.
* **`--apply` checks before it writes.** It reads the file as Excel or LibreOffice
  Calc saves it (UTF-8, or plain CSV in Windows-1252) and checks every decided line against
  the sheet and the current reports. When a line is wrong, or contradicts a
  row already in the overrides file (a second `choose` or `none` for a
  choice, or a `choose` of a candidate it excludes), it refuses the whole
  file and lists every problem. Otherwise it copies the overrides file to
  `selection_overrides.backup-<date-time>.csv` beside it and appends the new
  rows. It never reorders or removes a row, and changes one only to add the
  `seen_candidates` column it lacks (below); lines without an action are
  skipped, and a rerun skips the lines already recorded. Run `select` again
  to use the new rows.
* **A decision remembers what the reviewer saw** (0.21.0). For every
  `choose` and `none` it writes, `--apply` records in the overrides file's
  last column, `seen_candidates`, the candidate IDs the row showed,
  separated by spaces; a file without the column gets it once, with an
  empty cell in each old row. When a later download adds an eligible
  candidate the row did not show (single-scan downloads add candidates to
  visits already reviewed), `select` reopens a `none` (`review_required`,
  `override_stale`, as for a `choose` whose candidate is gone) and keeps a
  `choose` with the warning `new_candidates_since_review`. A candidate that
  fails a gate is no new eligible candidate. A row may leave
  `seen_candidates` empty, as a hand-written row does: it is then applied as
  before 0.21.0, and the cost is that its `none` never goes stale, so a
  better scan downloaded later stays out without a word. `select` refuses an
  overrides file that chooses and excludes one candidate (in either row
  order) before anything is published: exit 2, naming the row.
* **Read-only, with no lock.** `review` never writes the selection reports,
  `Niftis/`, `DicomExtracted/`, the header cache or the pipeline state, and it
  runs beside `select`, `prepare` or `convert` without waiting for them. It
  refuses to read reports that `select` is rewriting, and a row whose files
  changed since `select` ran is marked and gets no line.
* **Portable and private.** The folder holds no scripts and no outside links,
  so a copy opens offline or through a web portal. The pages read in a
  browser and in LibreOffice Writer, which opens them as a document on a
  portrait page: a row's candidates are the columns of a table (three to a
  table), with the same fact on the same line and the slices side by side,
  and `decisions.csv` can be filled in with LibreOffice Calc (save it with
  Use Text CSV Format and a comma separator). Its pages show subject
  IDs, dates, series descriptions and images. Keep it private. It is never
  written into the output folder that collaborators read, and a review root
  inside it is refused.
* **No new dependency:** the images are drawn with the standard library.

| Option | Effect |
|---|---|
| `--selection-root DIR` | the `select` output folder to read (default `PROJECT_ROOT/Selected`) |
| `--review-root DIR` | where sheets go (default `Reports/review`); each run writes a new `<date_time>` folder |
| `--roles T1,FLAIR` | only these roles |
| `--warnings LIST` | also selected roles that carry any of these warnings, as spot-checks |
| `--session SUBJECT/SESSION` | only that visit; repeatable |
| `--overrides FILE` | the overrides file the pages show (default `PROJECT_ROOT/selection_overrides.csv`, as for `select`); the sheet records it for `--apply`, which takes `--overrides` to append to another |
| `--report-root`, `--nifti-root`, `--dicom-root` | as for `select` |
| `--dry-run` | count the rows, candidates and images, or with `--apply` check and show what would be appended; write nothing |

`review` exits 0 when it wrote a sheet or found nothing to review, and
`--apply` when it appended its rows or found nothing new; 2 when it refused.

### BIDS output

`--bids` names and arranges the same selections as a
[BIDS](https://bids-specification.readthedocs.io/) dataset instead of the
`Selected/` layout, so that BIDS apps (sMRIPrep, `fMRIPrep --anat-only`,
MRIQC, QSIPrep, the FreeSurfer BIDS app) can read it. The choices are the same
as without `--bids`; only names and arrangement change.

```bash
mri-dicom-pipeline select --bids                 # reports with the planned BIDS paths, in BIDS/
mri-dicom-pipeline select --bids --publish --bids-contrast-agent gadolinium
```

```text
BIDS/
  dataset_description.json  README.md  participants.tsv  .bidsignore
  code/bids_filter_precontrast.json
  sub-S001/sub-S001_sessions.tsv
  sub-S001/ses-20260725/
    anat/  sub-S001_ses-20260725_T1w.nii.gz (+ .json), _ce-gadolinium_T1w, _T2w, _FLAIR,
           _acq-swi_part-mag_T2starw, _acq-swi_part-phase_T2starw, _echo-1_MEGRE, _angio ...
    dwi/   sub-S001_ses-20260725_dwi.nii.gz (+ .json .bval .bvec), _ADC, _expADC
    fmap/  sub-S001_ses-20260725_acq-dwi_dir-j_epi.nii.gz (+ .json with IntendedFor)
    sub-S001_ses-20260725_scans.tsv
```

* **Sessions are visit dates** (`ses-20260725`); the sessions of one date are
  one BIDS session, as in the default layout. Subject IDs must be letters and
  digits only; a visit of any other ID is refused, never renamed.
* **Sidecars** keep the converted sidecar's technical fields and scan
  descriptions. The pipeline's keys (subject, session, dates and source
  hashes) are removed.
* **Post-contrast T1w files** are `ce-<agent>_T1w`. The agent is a dataset
  setting, `unknown` until `--bids-contrast-agent` sets it; the root records
  it and later runs reuse it. NiPreps apps take post-contrast T1w images too
  unless given `--bids-filter-file code/bids_filter_precontrast.json`.
* **Reverse phase-encoding b0 scans** become `fmap/..._epi` field maps for the
  DWI only when both scans have `PhaseEncodingDirection` and
  `TotalReadoutTime` and share one voxel grid. They have not been tested with
  QSIPrep yet.
* **Scanner maps** (ADC, trace, MIPs, processed SWI, QSM maps) share their
  source scan's name parts only when that scan is in the export. Any other
  map, including one selected without a source (`no_parent`), gets
  `unlinked` in its `acq-` label, for example `_acq-unlinked_ADC` or
  `_acq-swiUnlinked_swi`.
* **Phase images** always carry `part-phase` (and the magnitude of the same
  scan `part-mag`), with `"Units": "arbitrary"` in the sidecar.
* **Not standard BIDS:** the scanner's processed SWI (`_acq-swi_swi`), minIP
  (`_acq-swi_minIP`) and QSM maps (`_acq-qsm_QSM`; BIDS's `Chimap` means ppm,
  which the vendor scaling has not been checked for). They are published and
  listed in `.bidsignore`, as are the reports, `selection_run.json`,
  `summary/` (the folders of `summarize --output-root`, below) and the
  `cohort/` folders of 0.9.0 to 0.11.0.
* **Not exported:** screenshots, secondary captures and scanned documents
  (`burned_in_text`, 0.32.0; [below](#no-screenshots-in-a-bids-root)),
  localizers, perfusion, unclassified scans, a structural
  scan's other echoes (of a dual-echo PD/T2 chosen as T2, the T2 echo is
  exported and the PD echo is not) and its reslices, projections and
  secondary images (`derived_not_exported`, as in the default layout), and
  dcm2niix's `_Eq`, `_ROI` and `_Tilt` companions.
  `selection_volumes.csv` gives each file's `export_status` in the plan
  (`standard`, `conventional` or `omitted`) and `export_reason`. Its
  `published` column is `true` only when this run left the file in the root
  (the visit was published or already up to date); a report-only run, a held
  or refused visit, and `--complete-only` leave it `false`. `--extras` and
  `--modalities` naming LOCALIZER or PERFUSION are refused.
* **A visit with nothing to export** (every modality in review, or none
  listed) still gets its `ses-` folder, holding only the hidden manifest and
  receipt, and its rows in `participants.tsv` and the sessions table.
* **The root** must be empty or made by `--bids`, and the default layout
  refuses a BIDS root. The dataset files are rebuilt from every published
  visit after each `--publish` run; rows and columns added to
  `participants.tsv` and the sessions files, an edited `README` or
  `dataset_description.json`, and lines outside the marked block of
  `.bidsignore` are kept.
* **Validation:** CI runs `bids-validator-deno` on a published synthetic
  dataset and requires zero errors. Images are not defaced: to share a copy,
  use `export` (below).

### No screenshots in a BIDS root

An exam can hold pictures that are no scans: a screen save of the console, a
secondary capture a workstation made (a map with its legend, a report page),
a scanned form. They are DICOM images like any scan, so dcm2niix converts
them, and their pixels can show the patient's name, an ID or a date. Cleaning
headers and defacing remove none of that. Until 0.32.0 such a picture, when
it was described like a map (`ADC`, `SWI MinIP`, `TOF MRA`), could be
selected or kept as that map and exported with it.

* **`prepare` marks a series** when any of its objects says one of five
  things in its header: the `BurnedInAnnotation` tag is `YES`
  (`burned_in_annotation`); the object is a Secondary Capture
  (`secondary_capture`); an `ImageType` value says screen save, screenshot,
  screen capture, screen or capture (`screen_save`); it is a scanned
  document, by `ConversionType`, modality `DOC` or an encapsulated PDF
  (`scanned_document`); or it is stored as an ordinary MR image but is a
  workstation's capture (`workstation_capture`, 0.33.2, below). The marks go
  in the session's inventory, and the `PREPARED` line counts the marked
  series. `ImageType` `SECONDARY` alone marks nothing: the scanners' own
  reformats, projections and maps carry it.
* **A capture stored as an MR image** (0.33.2) is told from a real one by
  four signs:

  1. it was made or digitized outside the scanner: a `ConversionType` that
     says so (`WSD`, `DRW`, `DV`, `DI`), or the tags of a secondary capture
     device (its maker, model, ID or software, or the capture's date or time);
  2. pixels for display: colour, or 8 bits;
  3. no scan settings: no TR or TE other than 0, and no scanning sequence
     other than `RM` (research mode), which a program can fill in when it
     has none;
  4. no slice position or orientation.

  It takes two of them, one being the first or the second. An MR image that
  follows the DICOM standard has none, and the scans, maps, projections and
  reformats that scanners make do not have two, as far as their makers'
  documents and public examples show. A real map that is marked all the same
  is not lost without a word: it has the warning `burned_in_text`, and
  `burned_in.csv` of the next export lists it.

  These are **not** marked, because real images can look the same. They are
  published and exported like any scan, and since 0.33.3 `export` lists them,
  so that you can look at them before you share the copy (below):

  * an image with one sign: a scanner's colour map is in colour, and a
    workstation can save a real reformat as `WSD`. So a capture that was
    given a real scan's settings and position is only listed;
  * a grey image with neither settings nor position and nothing else: a real
    scan whose header was stripped looks like that;
  * a picture stored as an Enhanced MR image: its settings and positions
    are kept elsewhere in the header, and one of its classes is made for
    colour maps. It is listed when it has the first or the second sign, or
    when dcm2niix found no TR, TE or scanning sequence in it either, or no
    orientation (0.33.4);
  * an MR image with an odd header (0.33.4): a modality other than `MR`, or
    none; a `ConversionType` that is none of those above, such as `SYN` (a
    synthetic image, which can be a map); or grey levels of 8 bits or fewer in
    16-bit pixels, as when a program turns a picture into an MR image. A
    scanner writes none of these, but they do not say what the image shows, so
    they never count towards the two;
  * an image that is stored neither as an MR image nor as a Secondary Capture,
    such as a photograph or a CT image, and was taken for a map by its name.
* **`select` warns `burned_in_text`** on every marked volume in
  `selection_volumes.csv` and on the role row it is selected for. A BIDS plan
  omits the volume (`export_status` `omitted`, `export_reason`
  `burned_in_text`), and the visit's manifest lists it with its marks.
* **A marked picture does not compete with a real scan** (0.33.4). `select`
  first decides the visit as if it held no marked picture. So a secondary
  capture named `ADC` no longer sends the scanner's own ADC map to review,
  and is not chosen before it. The picture is then `excluded`
  (`exclusion_reasons` `burned_in_text`), and the row of its role has the
  warning `burned_in_text_set_aside`.
  * A real scan can be marked by mistake, so `select` still uses a marked
    volume for a role in which the visit has no real scan to select. The
    default layout copies it, with the warning, and a BIDS root leaves it out.
    It stays out, and the role is `missing`, when a real scan of another role
    would be worse off with it.
  * No real scan is lost this way. If one that is selected beside the pictures
    would not be selected without them, the visit is decided with them, as
    before 0.33.4. This is rare.
  * A marked volume counts as a scan, and competes like one, when an unmarked
    map or reformat was made from it, or when only a part of the scan is
    marked. For example, an SWI scan with `BurnedInAnnotation` `YES` stays
    selected beside the QSM map that was made from it, and the map is
    exported.
  * A `choose` row of the reviewer still selects it. An `exclude` row for one
    that is set aside anyway is not stale.
  * What its header says about contrast still counts. A picture named `T1
    POST` says that contrast was given, so a T1 with no evidence of its own is
    not presumed precontrast and goes to review.
* **`export` shares none,** with or without defacing. It reads only a BIDS
  root, which holds none, and it refuses a root, or a root with a visit, that
  a `select` older than 0.33.4 published. It prints how many scans were left
  out and lists them in the private report's `burned_in.csv`, with `outcome`
  `left_out`.
* **`export` lists the images to look at** (0.33.3): every exported image that
  has a sign but is not marked. It prints how many there are (a `--dry-run`
  too), and `burned_in.csv` has a row for each with `outcome` `look_at`, its
  signs in `reasons` and its name in the copy in `export`:

  | Sign | What the header says |
  |---|---|
  | `conversion` | a `ConversionType` of a workstation (`WSD`, `DRW`, `DV`, `DI`) |
  | `capture_device` | a tag of a secondary capture device is filled in |
  | `display_pixels` | colour, or 8 bits |
  | `no_scan_settings` | no TR or TE other than 0, and no scanning sequence other than `RM` |
  | `no_position` | no slice position or orientation |
  | `other_conversion` | another `ConversionType`, which an MR image should not have (0.33.4) |
  | `grey_8_bits` | grey levels of 8 bits or fewer in 16-bit pixels (0.33.4) |
  | `other_modality` | stored as an MR image, but the modality is not `MR` (0.33.4) |
  | `other_class` | stored neither as an MR image nor as a Secondary Capture |

  Most of these should be real scans. Open each one in an image viewer. If it
  shows text, do not share the copy: list its name (`export`) in a CSV with a
  column `export_name`, and export again to a new folder with
  `--withhold rejected.csv --withhold-run <this run's ID>`
  ([below](#exporting-a-copy-to-share)). A defaced export waits for your
  approval anyway: look at them before you approve it, because defacing
  removes the face and no text beside it. The default layout and `select`
  have no such list.
* **No pixel is read.** There is no text recognition, so a picture without
  any of these signs is neither left out nor listed. Look at what you share.
* **Sessions prepared before 0.33.4** need no new `prepare`: the first
  `select` of 0.33.4 or later reads their DICOM headers once more, marks them
  and finds the signs.
* **Exports already made** can be checked with a read-only script, which
  says which exported files came from a marked scan and which ones it could
  not check (runbook, ["Upgrading to 0.33.2"](runbook.md#upgrading-to-0332)).

### Exporting a copy to share

`export` writes a copy of a BIDS root that `select --bids --publish` made, to
give to someone outside the project. It only reads the root, and only the
visits of the root's current selection (below). The copy is a new folder, valid BIDS, of NIfTI files and tables written new; a DICOM
file is never exported. This is the one way the pipeline writes a copy meant
to leave the project. A defaced copy is not released by the run that builds
it: it waits until someone has looked at its contact sheets and flagged QC
pages and approved each one ([The QC approval](#the-qc-approval), below).

```bash
mri-dicom-pipeline export --mode dua --bids-root BIDS --output export_lab_b --name "MRI study, collaborator copy" \
    --demographics demographics.csv --sex-column sex --birth-date-column birth_date \
    --measure scores.csv --measure-column score --measure-name SDMT
```

**The two modes.** Public mode, and collaborator mode with `--deface`,
deface every scan, which needs FSL and runs on Linux or macOS only
([Defacing](#defacing-public-mode-and---deface), below).

| | Collaborator (`--mode dua`) | Public (`--mode public`) |
|---|---|---|
| For | A collaborator under a data use agreement: a HIPAA limited data set | Anyone: HIPAA Safe Harbor de-identification |
| Subject labels | The study codes (`sub-S001`), or with `--renumber` new labels (`sub-001`, ...) | Always new labels |
| Sessions | `ses-01`, `ses-02`, ... in date order | The same |
| Visit timing | `visit_date`, the real date, and `days_since_first_visit` | `days_since_first_visit` only; no date anywhere |
| Age at each session (`--demographics`) | Years, rounded down to one decimal | The same, but 90 or older is written as 90 |
| Sex (`--demographics`) | `M`, `F`, `O` or `n/a` | The same |
| Scanner per session | Manufacturer, model and field strength | The same |
| Tests (`--measure`) | Each test's value, date, and days since the first visit | Value and days only |
| Defacing | With `--deface` | Always |

**Only the current selection (0.25.0).** `select` never moves or deletes a
visit folder, so a root can hold visits that the last run no longer selected:
the subject left `--subjects`, a ZIP is now held, or a new download replaced
one. `export` leaves them out, counts them on the console (`Not exported: 2
visit folders not in the current selection`), and lists each with its reason
in the private report's `not_current.csv`. What is current comes from three
files the last `select` run wrote in the root: `selection_run.json`,
`selection.csv` and `not_current.csv`. `export` refuses, before it writes
anything, when one is missing, can't be read or isn't the one that run wrote;
when that run was stopped, did not publish or was limited by `--session`; or
when the root doesn't hold as many visits as that run published. Then run
`select --bids --publish` again, without `--session`. Don't open and save
those files in a spreadsheet: saving changes them.

The software doesn't decide what a data use agreement or a repository
allows: your IRB or privacy office does. A limited data set must still leave
out "full face photographic images and any comparable images"; IRBs differ on
whether a head MRI counts, so collaborator mode leaves defacing to each
export. Public mode doesn't claim everything Safe Harbor asks: it also
requires that the sender has no actual knowledge that the rest could identify
someone, which only the sender can judge.

**What the copy holds:**

* **Images:** every data file of each exported visit, with its sidecar and,
  for dwi, its `.bval` and `.bvec`, under the new names. Without defacing,
  the voxel data are copied byte for byte, and each copy is checked to hold
  its source's image. Defaced, every voxel under the face mask is set to 0
  and every other voxel is copied unchanged, and each copy is checked for
  exactly that. The NIfTI header's text fields (where dcm2niix writes the time
  of day) are cleared and its extensions dropped; the geometry, the data type
  and the scaling are unchanged. Any bytes after the voxel data the header
  declares are dropped. Each `.nii.gz` has no file name in its gzip header and a time of 0. Each
  source file is checked against its visit's inventory as it is read: a file
  that changed since `select` published it stops the run.
* **Sidecars:** the technical fields `select` keeps, and its three additions
  (`Units`, `IntendedFor` and `ContrastBolusIngredient`); `IntendedFor` names
  the new files. In public mode each value must also fit its field (0.25.0): a
  number within wide bounds, one of a list of known values (the manufacturer,
  the words of a scanner model, the sequence codes), or a short pattern (the
  image type, the converter's version). A value that doesn't is dropped, never
  copied, and the console counts the dropped values by field. A scanner model
  with a word the list doesn't know is dropped this way.
* **`participants.tsv`:** `participant_id`, and with `--demographics`, `sex`.
  No age: the BIDS validator refuses an age of 89 or more there.
* **`sub-<label>_sessions.tsv`:** `session_id`, `days_since_first_visit`
  (whole days from the subject's first exported visit), `visit_date`
  (collaborator mode), `age` (with `--demographics`), and
  `scanner_manufacturer`, `scanner_model` and `field_strength`: the scanner
  the visit's sidecars name. When they name more than one, each column in which
  those scanners differ says `mixed`. A `.json` describes each column.
* **`sub-<label>_ses-<nn>_scans.tsv`:** `filename` only, one row per standard
  data file.
* **With `--measure`:** the same tests twice. `measures/<name>.tsv` has one
  row per test (`participant_id`, `value`, `days_since_first_visit`, negative
  before the first visit, and in collaborator mode `test_date`); it is outside
  BIDS and listed in `.bidsignore`, because BIDS allows one row per
  participant in `phenotype/`. `phenotype/<name>.tsv` has one row per subject:
  `value_1`, `days_since_first_visit_1`, `test_date_1`, `value_2`, ... in date
  order, `n/a` where a subject has fewer tests.
* **`dataset_description.json`** (`Name` from `--name`, or the default name
  below), a generated
  `README` (the mode, what was kept, removed or changed, the defacing tool
  with its versions, and the rules for days and ages; no study code, date or
  path), `.bidsignore`, and
  `code/bids_filter_precontrast.json` when a post-contrast T1w is exported.
* **Never copied:** hidden files (the root's marker, manifests and receipts),
  `select`'s reports, `summary/` and `cohort/`, and the root's own tables,
  `README`, `dataset_description.json` and `code/`. Nothing a person added to
  the root reaches the copy.

A visit with no data file in the root (every modality in review, or none
listed) is not exported. `--subjects CSV` exports only the subjects it lists.

**The name (0.27.0).** `--name` is optional. Without it, the copy is named
for what it holds: `MRI T1 and FLAIR, collaborator release 1` in collaborator
mode, `MRI T1 and FLAIR, public release 1` in public mode.

* The modalities are those of the scans exported, in the package's order (T1,
  T1_POST, T2, FLAIR, DWI, ADC, EADC, SWI, SWI_MINIP, QSM, GRE, MRA, MRV,
  PERFUSION, then any other), joined with commas and "and":
  `MRI T1, FLAIR, DWI and SWI`.
* N is one more than the releases of that mode this report root records: runs
  that ended `ok`, and defaced runs that were approved. A run that waits, was
  discarded or failed doesn't count. Keep one report root per study, so N
  counts that study's releases.
* The console prints a default name (`Name: ... (the default; --name gives
  another)`), never one given with `--name`. Either way, `export.log` and
  `options.json` record the name used.
* The leak check reads the name as it reads every field: a name holding a
  study code (with `--renumber` and in public mode), a date (public mode), a
  birth date or a path stops the run.

**Demographics and the measure** are read as `summarize --measure` reads its
file: UTF-8 or Windows-1252, commas or semicolons, and dates written
`YYYY-MM-DD`, `YYYYMMDD`, or with `--demographics-date-order` (or
`--measure-date-order`) `mdy` or `dmy` as `M/D/YYYY` or `D/M/YYYY`. A subject
matches as text, or as an equal number (a spreadsheet drops leading zeros, so
`0123` is `123`, and `7701.0` is `7701`). Numbers are compared exactly, digit
by digit, however long they are (0.25.0). `--subjects` and the key match the
same way. An ID that matches two subjects refuses the run. Only the rows of
exported subjects are used.

* `--demographics` takes a row per subject, whose ID is in the `subject_id`
  column or the one `--demographics-subject-column` names: `--sex-column`, and either
  `--birth-date-column`, or `--age-column` with `--age-date-column` (the date
  the age was recorded). Sex is `male`, `female`, `other` or `unknown`, or
  `M`, `F`, `O`, `U`, `n/a` or blank, in any letter case; any other value
  refuses the run, with the number of rows. An age is the days since the
  birth date divided by 365.25, or the recorded age plus the days since it
  was recorded divided by 365.25, rounded down to one decimal. In public
  mode, a subject who is 90 or older at any exported visit or test has every
  age written as 90, as Safe Harbor requires: their earlier ages and the days
  between visits would otherwise give the later ones away. Ask your privacy
  office whether it wants whole years instead.
* `--measure` takes a row per test, as `summarize --measure` does, with
  `--measure-column` and `--measure-name` (letters, digits, `-` and `_`; it
  names the files). A row is left out, and counted on the console, when its
  subject isn't exported, its value is blank or not a number, its date can't
  be read, or it repeats a test of the same subject and date (the first
  stays). A value that is not a number is left out so that no free text
  reaches the copy.

**The key.** With `--renumber` (and always in public mode), each exported
subject gets a new label: `sub-001`, `sub-002`, ... in a random order, so a
label says nothing about the study code it replaces. `--key FILE` is the
private file that maps them, with two columns, `study_code` and
`export_label`.

* When the file exists, its labels are reused: a later export keeps each
  subject's label, and a new subject gets the next free number.
* **A label is never a study code** (0.25.0). A number that is the code of any
  subject in the BIDS root or the key, as text or as a number, is passed over,
  and the key gets a row for it with `(not used)` in place of the study code:
  leave those rows in. A key made before 0.25.0 whose label is a study code is
  refused; start a new key file, which gives every subject a new label.
* A subject in the key but not in an export keeps its number, so the key has
  no gaps but one export can skip numbers. **Use one key per recipient**, and
  a new key file for a release that should number its subjects 1 to N. Two
  releases made with one key can be linked subject by subject.
* The key is written last, once the copy is in place (with defacing, once it
  is approved), and replaced in one step: whatever fails before that, the old
  key stays as it was. If the key itself can't be written, the copy is taken
  back.
* One export at a time can use a key, and a key has at most one copy waiting
  for approval. Small hidden files beside the key keep track of that:
  `.<key>.lock` and `.<key>.awaiting_qc`.
* The run refuses a key inside the copy or the BIDS root. Keep it with the
  study's private files.
* **A key in a lab folder (0.27.0).** Keep the key in a folder outside the
  project that your lab group can read and other users can't (for example
  `/path/to/lab/export_keys/`; the [runbook](runbook.md) has the steps). A new
  key, its lock and its marker get the folder's group and mode `0640`, so the
  lab can read them. A key that users outside its group can read is refused,
  with the `chmod 640` command that fixes it. A key folder that they can read
  gives a warning, on the console and in `export.log`, and the run goes on. If
  you are not in the folder's group, the key stays `0600`, and the console
  says so.

**The leak check.** Before the copy is put in place, every file written is
read again. File and folder names, every TSV, JSON, `README` and
`.bidsignore`, every gradient file, every NIfTI header and every gzip header
are checked for:

* an absolute path, and the paths of the BIDS root, the project, the reports,
  the copy, the key and your home folder, in both modes;
* a study code, with `--renumber` and in public mode. A code of digits only is
  not searched for in the text `export` writes itself (the README divides by
  365.25), except in the names you give with `--name` and `--measure-name`;
  nor is the number of a `run-1` or `echo-1` in a file name (0.29.1);
* a date of an exported subject, or any calendar date since 1900, in public
  mode; a birth date, in both modes;
* header text, a header extension, bytes after an image's voxel data, a gzip
  file name or time, a second gzip member, a gradient file holding more than
  numbers, a hidden file or a link;
* a file the export didn't plan, a planned file that is missing, or one that
  changed after it was written.

It is a safety net: the writing code should never trip it. If it finds
anything, the unfinished copy is removed, the key is left as it was, the
console prints counts only (for example `Leak check: 1 file holds a study
code; nothing was written`), and the run exits 1. A study code that also
appears as an ordinary word or number in the copy, for example inside a
scanner model's name, stops the run the same way: that is the check failing
closed. Its counts say which check fired, and the private report's
`leaks.csv` names the files.

**The private report.** Each run that writes anything writes a folder
`Reports/export/<date_time>/` (or under `--report-root`), kept whatever the
outcome: `export.log` (with each `flirt` call's output), `options.json` (the
options, the versions, with defacing the tools' versions, the SHA-256 of
pydeface's two files and the check numbers, the seconds of each phase, and
the outcome), `files.csv` (each file's source in the root, its path in the
copy, its SHA-256 and, for a scan, the SHA-256 of its source),
`manifest.csv` (every file released, or waiting for
approval, with its size and SHA-256; no row when nothing was released),
`not_current.csv` and `omitted.csv` (each visit folder and each scan left
out, with its reason), `burned_in.csv` (0.32.0: each screenshot, secondary
capture or scanned document that `select` left out of the root, with its
marks, and since 0.33.3 each exported image with a sign of one, to look at
before sharing; [above](#no-screenshots-in-a-bids-root)), with defacing `defacing.csv`, `qc/` (the QC pages,
the contact sheets, the flagged pages and the decisions), `release.json`
and, once approved, `approval.json` (below), and after a failed leak check
`leaks.csv`. It holds study codes and dates, like the rest of `Reports/`; the
copy never names it. The defacing's working images, which show faces, are
removed after each visit and at the end of the run. The report is built in
`Reports/export/.building_<date_time>/`; a run that is killed outright leaves
that folder, working images included (runbook, ["Exporting for a collaborator
or a repository"](runbook.md#exporting-for-a-collaborator-or-a-repository)
says when to delete it).

**Owner-only folders (0.25.0).** On Linux and macOS, `Reports/export/` and
everything in it (with the QC pages, the contact sheets and the decisions),
and a copy that is unfinished or waits for approval can be read by their owner
only (folders `0700`, files `0600`), whatever the umask. A `Reports/export/`
folder that others can read is refused, with the `chmod` command that fixes
it. The key was owner-only too until 0.27.0; now its folder's group may read
it (above). The released copy gets the ordinary permissions of new files.
Windows has no such modes: there, keep the reports and the key in a folder
only you and your lab can open.

**The rules for the run:**

* `--output` must not exist, or be an empty folder, and may not overlap the
  BIDS root, the reports or the project's data folders. The copy is built as
  `.building_<name>` beside it and renamed only when complete: a stop, an
  error or a failed leak check leaves nothing, and the key unchanged. A
  `.building_<name>` folder left by a killed run is refused: delete it. A
  defaced copy is renamed to `.awaiting_qc_<name>` instead.
* A run that would release no scan, because every one was left out, releases
  nothing (`Nothing was released: every scan was left out`).
* `export` takes `select`'s lock on the BIDS root, so no `select --publish`
  changes it during the copy. `--workers N` copies (and defaces) N visits at
  once (default: `min(4, SLURM_CPUS_PER_TASK)`, or 1 outside Slurm).
* `--dry-run` checks every input, prints the counts, and writes nothing: no
  folder, no key, no report and no lock.
* The console prints counts only, and the folders. A refusal prints one
  `ERROR:` line that never shows a cell of an input file or a path inside the
  BIDS root.

| Exit code | Outcome in `options.json` | Meaning |
|---|---|---|
| 0 | `ok` | The copy is in place |
| 0 | `awaiting_qc` | A defaced copy passed every check and waits for its approval; not an error |
| 1 | `leak_found` | The leak check found something; nothing was released |
| 1 | `nothing_released` | Every scan was left out; nothing was released |
| 2 | `error`, or no report | Refused before it wrote anything, or failed; nothing was released |
| 130, 143 | `interrupted`, `terminated` | Stopped; nothing was released |

`--approve`, `--reject`, `--discard`, `--qc-sheets` and `--qc-status` exit 0
when they did it, and 2 when they refused; a stopped `--qc-sheets` exits 130 or
143 and leaves the earlier sheets as they were.

* Two runs with the same inputs write the same bytes, with two exceptions.
  New labels are drawn at random, so with `--renumber` this holds only when
  the key already holds every exported subject. And a defaced copy is the
  same only as far as FSL's registrations repeat.

#### Defacing (public mode and `--deface`)

Every scan of every exported visit is defaced, not only the structural
ones: SWI magnitude images and a DWI's b0 volumes show the face too.

**What it needs:** Linux or macOS, FSL (`flirt` on the `PATH` and `FSLDIR`
set; on the cluster, `module load FSL`, where the module's name depends on
the cluster: `module avail` lists it), and the `deface` extra:
`pip install "mri-dicom-pipeline[deface]"`, which brings pydeface 2.1.0,
numpy and nibabel. Without them, public mode and `--deface` refuse to start
with one line naming what is missing; on Windows the line says that
defacing needs Linux or macOS. A dry run checks the same, so run it where
the job will run, with FSL loaded.

**How:** with pydeface's template and face mask, and FSL's `flirt`, per
visit:

* Scans whose grids match (the same matrix, every corner within half a
  voxel) share one mask.
* **The reference** is the visit's first structural scan, in the order
  pre-contrast T1, post-contrast T1, T2, FLAIR. pydeface's template is
  registered to it as pydeface does (mutual information, 12 degrees of
  freedom), and the face mask follows into its grid.
* **Every other grid:** the reference is registered to it rigidly (6 degrees
  of freedom), starting from the headers without a search: the scans of one
  exam share the scanner's coordinates, so their headers already agree to
  within the few mm a patient moves. The cost is mutual information, as for
  the template: on the pilot it stayed closer to the headers than the
  correlation ratio, with fewer moves of 10 mm or more. The face mask is
  carried from the template through both registrations into that grid in one
  nearest-neighbour resampling, so the mask stays 0 or 1.
* **Outside the template's field of view** (176 x 251 x 251 mm), the mask
  continues from its edges, for 80 mm past each one: the face band goes on
  forward and down, and the back of the neck is kept, so a scan that covers
  the neck keeps its lower neck and cervical cord. Past those 80 mm the mask
  removes.
* **A rigid registration that fails** (see below) gets a second chance: the
  template is registered to that grid's own image, with the template checks,
  as pydeface does for every image. A visit can join two exams of one day,
  with the patient repositioned, so a large move can be real.
* **A visit with no structural scan,** or whose structural scans all fail a
  check, has the template registered to each grid's own image.
* **Grids finer than about 1 mm** (some scanners interpolate to 0.23 mm in
  plane) are registered on a block-averaged copy: each axis whose voxels are
  under 0.75 mm is averaged in blocks of about 1 mm. A face mask needs
  nothing finer, and `flirt`'s time grows with the voxels. The mask is still
  resampled straight into the scan's own grid, and the checks and the
  masking use that grid.
* A 4D scan is registered on its first volume (a DWI on its first b0) and
  masked in every volume. The voxels under the mask are set to a stored 0;
  every other voxel is unchanged.

**Each scan's own evidence (0.25.0).** A shared grid doesn't mean the head
stayed where it was: a patient can move between two scans on one grid, or
during a 4D series. So each scan is measured on its own data, a 4D one on
every volume: where the head starts and ends along each axis and slice by
slice, and how much of it the mask removes.

* **A scan whose head isn't where its grid's registered image has it** (more
  than 8 mm, or a nod of about 5 degrees) is registered alone, rigidly and
  then with the template as above. The new registration must account for the
  move that was measured; else the scan is left out
  (`registration_not_confirmed`).
* **A 4D scan with one volume that fails** is left out whole
  (`volume_check_failed`), never partly defaced.
* **A DWI's volumes with a high b-value** show little of the face, and the
  noise around the head is strong, so they are compared with the other volumes
  of their shell (5 mm) and must lie within the b0's head. A volume with too
  little signal to measure fails. On synthetic series, a single volume moved
  by 6 to 10 mm was found. When a whole shell had moved against its only b0, the move
  was found from about 14 to 20 mm, depending on its direction.
* **A phase image** shows no anatomy. It takes the mask and the verdict of its
  magnitude image, and is left out when that isn't on its grid
  (`no_magnitude_partner`).

**Fail-closed:** a scan whose defacing fails a check is left out of the
copy, never copied undefaced, and counted on the console by reason. The run
still exits 0. "Head" is the voxels at or above 10% of an image's 99th
percentile. A scan is left out when:

* `flirt` fails, or runs longer than 30 minutes;
* a template registration's mask removes less than 1% of the head, or its
  removed voxels' centre lies less than 20 mm in front of the head's centre
  (a registration that landed on the back of the head);
* any mask removes more than 35% of the head;
* a rigid registration moves a corner of the head more than 20 mm from where
  the headers put it;
* the image registered has no signal (its 99th percentile is 0 or less);
* the mask's grid doesn't match the scan's, or the scan can't be read or
  holds a data type other than integers or floats;
* it is a phase image in a grid with nothing else to register (a phase image
  shows no anatomy), or a TOF projection (`rec-mip`), which can't be masked;
* its own evidence fails (above).

A rigid registration that fails (its `flirt` fails or runs out of time, it
moves more than 20 mm, or its mask removes more than 35%) leaves its grid out
only when the template registered to that grid's own image then fails a
check too, and the reason counted is that second one.

The rest of a part or echo set goes with a scan left out, and so does a field
map whose `IntendedFor` target goes. A rigidly registered scan whose mask
removes nothing is kept and counted ("had no face in view"): its field of
view holds no part of the face, as for a brain-only slab. A visit that loses
every scan keeps its row in the sessions file. The numbers above are starting
values, to be checked on the pilot.

**The QC pages:** one page per visit in the private report,
`qc/<study code>_<date>.png`. Each defaced scan gets a row: its mid-sagittal
slice with the removed region in red, and a side view (the maximum-intensity
projection from left to right) as exported. On a page, no nose, lips or chin
should remain, and no brain should be cut. Since 0.27.0 you look at the pages
of the flagged sessions, and at contact sheets for the rest ([The QC
approval](#the-qc-approval)).
pydeface's mask crosses the eye sockets, so the top of each eyeball can
remain. It shows as a bright spot in front on T2-weighted, SWI and diffusion
side views. `defacing.csv` in the same folder lists each scan's method, % of
the head removed and displacement, and in `first_try` the first registration
that failed, if any (`rigid: registration_implausible (41.3 mm)`, or
`template: mask_not_at_face` for a structural scan that lost the reference to
a later one, or `shared: head_moved (15.2 mm)` for a scan that left its grid's
mask): sort it to open the oddest pages first. Its last columns give each
scan's own evidence: the number of volumes, the volume farthest from what it
was compared with (`worst_volume`, counted from 0), the share of the head the
mask removes there (`worst_removed_percent`), how far in front of the head's
centre (`worst_front_mm`), and how far the head is from where it should be
(`worst_shift_mm`). The QC page shows the registered volume only, so for a 4D
scan look at these columns too. The console counts the scans defaced by their
own template registration after a rigid one failed, and those registered
alone. Without matplotlib (the `plots` extra) the pages and the contact sheets
are skipped with a line and the defacing goes on; the copy then waits until
`export --qc-sheets` has made its sheets on a machine that has it.

#### The QC approval

A defaced export (public mode, and `--deface`) ends with the checked copy in
`.awaiting_qc_<name>` beside `--output`, and the key not yet written. A
release of a whole study defaces thousands of scans, one QC page per session:
too many to look at one by one. So since 0.27.0 the build ends by sorting the
sessions in two, in the private report's `qc/` folder:

* **Flagged sessions** keep their full QC page, copied to
  `qc/flagged/sub-<label>_ses-<nn>.png` under the session's export label.
  `qc/flagged.csv` lists them, by export label, with their reasons. A session
  is flagged when:
  * a scan needed another try (its `first_try` in `defacing.csv` is not
    empty: a rigid registration fell back to the template, or a scan was
    registered alone after its head moved);
  * a scan was left out for a defacing reason (any reason but `rec-mip`
    projections, which are never defaced, and `withheld_at_qc`, which is your
    own decision), or every scan of one kind (every FLAIR, say) was left out,
    for any reason;
  * a value lies within a quarter of its limit: a rigid move of 15 mm or more
    (the limit is 20 mm), a volume's head shift of 6 mm or more (8 mm), a mask
    that removes 26.25% of the head or more (35%), or a template registration
    that removes under 2% (at least 1% is needed);
  * a scan had no face in view, or the template was registered on the scan
    itself (`template_per_scan`: a visit with no structural scan, or after a
    fallback);
  * its QC page could not be drawn.

  A flagged session whose page the build did not draw (without matplotlib
  then, or on an odd header) gets a page drawn from the copy itself, where
  the region removed is black, not red.
* **Every other session** goes on a contact sheet, 50 sessions to a sheet in
  export-label order: `qc/sheets/sheet_01.png`, ..., with `qc/sheets.csv`
  listing each sheet's sessions and scans. A tile shows every scan of the
  session as released, small, twice: its mid-sagittal slice and its side view
  (the brightest voxel across left-right). A face that is left shows as a
  profile, a nose, lips or a chin, even when the head lies off the middle of
  the grid; defaced, the front of the face is black in both. A 4D scan shows
  the volume its registration used (a DWI's first b0). Each tile is labelled
  with the session's export label and its scans' names after the session
  (`T1w`, `FLAIR`), and each sheet's title with its number and the run: no
  study code, date or path. In collaborator mode without `--renumber`, the
  export label is the study code.

The thresholds are in `options.json` (`defacing.flags`) and in
`qc/review.json`. Look at every sheet and every flagged page. A tile's full
page is `qc/<study code>_<date>.png`; `files.csv` gives the study code and
date of an export label. Record a decision for each sheet and each flagged
page; the console gives the run's ID and the commands:

```bash
mri-dicom-pipeline export --approve 20270105_101500_1a2b3c4d --sheet 3 --approved-by "A. Name" --report-root /path/to/study/Reports
mri-dicom-pipeline export --approve 20270105_101500_1a2b3c4d --page sub-012/ses-02 --approved-by "A. Name" --report-root /path/to/study/Reports
mri-dicom-pipeline export --reject 20270105_101500_1a2b3c4d --sheet 7 --reason "an ear on the fourth tile" --report-root /path/to/study/Reports
mri-dicom-pipeline export --qc-status 20270105_101500_1a2b3c4d --report-root /path/to/study/Reports
mri-dicom-pipeline export --approve 20270105_101500_1a2b3c4d --approved-by "A. Name" --report-root /path/to/study/Reports
mri-dicom-pipeline export --discard 20270105_101500_1a2b3c4d --report-root /path/to/study/Reports
```

* **A decision** is a row of `qc/decisions.csv`: the sheet or page, approved
  or rejected, who, when, the reason (`--reason`, with `--reject`), and the
  SHA-256 of the sheet or page as it was. A sheet or page that changed since
  its decision (made again by `--qc-sheets` with other contents, or edited)
  needs a new one. `--rejected-by NAME` says who rejected it (default: your
  login name). `--page` takes `sub-012/ses-02` or `sub-012_ses-02`.
* **A rejection is final for the run.** Look at the rest anyway, so that one
  new build fixes everything. Then discard the run, fix it (`--withhold` the
  scans, below, or a change to the defacing), build again, and check the new
  run's sheets and pages.
* **`--qc-status RUN_ID`** prints counts only: how many sheets and flagged
  pages are approved, rejected and waiting.
* **`--approve RUN_ID` without `--sheet` or `--page`** releases the copy only
  when every sheet and every flagged page is approved and nothing of the run
  was ever rejected. Otherwise it refuses, says how many wait (sheets by
  number, pages by count), and nothing changes. It also checks that the sheets
  cover the copy: every scan of the waiting copy is on a sheet or in a flagged
  session. Then it compares the waiting copy with the manifest the leak check
  passed: every file's size and SHA-256, and no file or folder added or
  removed. Then it renames the copy to the output folder, writes the key, and
  records in the report's `approval.json` who approved it, when, the
  manifest's SHA-256, whether QC pages were drawn, and every decision. When
  anything differs it refuses, and nothing changes. An approval that was
  interrupted is finished by running it again.
* **`--qc-sheets RUN_ID`** makes the sheets and flagged pages of a waiting
  copy again, or for the first time for one built by 0.25.0 or 0.26.0, which
  drew QC pages only: such a copy can't be released until its sheets are made
  and approved. It reads the private report and the waiting copy, checks each
  file against the manifest as it reads it, and writes only into the report's
  `qc/`. `--workers N` reads N scans at once. It needs matplotlib (the `plots`
  extra), and nibabel (the `deface` extra) for a page drawn from the copy;
  not FSL.
* The console names a sheet by its number and never a session: in
  collaborator mode without `--renumber`, the labels are study codes.
* **`--discard`** removes the waiting copy. Its labels are never written to the
  key. It refuses when an interrupted approval already put the release in
  place, also when a file there has changed since: put the folder back as it
  was and run `--approve` again, or move that folder away and discard (0.29.1).
* **One waiting copy per key:** an export whose key has a copy waiting is
  refused, naming the run to settle first. Two waiting copies could give one
  new label to two subjects.
* Approval is all or nothing. **To leave out a scan you rejected,** list it in a
  CSV with a column `export_name`, its name in that run's `files.csv` (the
  `export` column, with its folders), discard the run, and build again with
  `--withhold rejected.csv --withhold-run <that run's ID>`. The scan is left
  out as `withheld_at_qc`, with the rest of its set. The run's ID is needed
  because a discarded run writes no key: the next build draws new labels, and
  `sub-003` may then be another subject. `export` finds each scan through that
  run's private report, so keep the report until the release is approved.
  Since 0.29.1 it finds the scan by its content, so a scan that `select` has
  renamed since stays out. When it finds neither the content nor the name (the
  scan was converted again and renamed, or the run was made before 0.29.1,
  which did not record the content), the export refuses. Take that name out of
  the CSV, build, look for the scan at QC, and list it by its name in the new
  run. What a run withheld stays out of every build that names it with
  `--withhold-run`, so each list holds only the scans you rejected in that run.

**Time:** grows with a grid's size: the registrations work on copies of
about 1 mm, but the masking and the checks read every voxel of the scan's own
grid. On the pilot, on one core of a cluster node, a template registration
took about 5 minutes, a rigid one with its resampling and writing one to two
minutes, and the slowest grid about 7 minutes. `--workers N` defaces N
visits at once. A second export repeats every registration. The contact
sheets read every released scan once more, `--workers` scans at a time; that
is a small part of the build (`qc_sheets` in `options.json`'s seconds).

### Summarizing the study

`summarize` describes a data set with plots, in one of two ways:

* **the master data**, by default: every converted session, before anything is
  chosen. Run it after `convert`. It needs no `select`, reads none of
  `select`'s reports, and chooses, ranks or excludes nothing;
* **a `select` output folder**, with `--output-root DIR`: the scans that
  `select` chose there, for example a reports-only `select` run kept as the
  study's derivative.

With criteria across sessions (`--require`, `--min-sessions`, `--min-interval`,
`--max-interval`, `--min-span`), either way also counts the subjects with
enough qualifying sessions, for example two 3D T1 sessions about a year apart,
and writes the subject list that `select --publish --subjects` takes (see
"Criteria across sessions" below). The `cohort` command of 0.9.0 to 0.11.0 is
`summarize --output-root` now; running `mri-dicom-pipeline cohort` exits 2
with one line naming it.

**Sessions and uploads (0.24.0).** In everything `summarize` writes or
prints, a **session** is one subject's scans on one date, a "visit" until
0.23.0, and an **upload** is one prepared ZIP of the pipeline, a "session"
until 0.23.0. The counts are the same; the words, the files, their columns
and the options follow: `data/sessions.csv` was `visits.csv`,
`data/pipeline_uploads.csv` was `pipeline_sessions.csv`, the plot and table
`sessions_follow_up` was `visits_follow_up`, and `--sessions-from`,
`--sessions-to` and `--min-sessions` were `--visits-from`, `--visits-to` and
`--min-visits`. The old option names still work, with the same meaning.
`CHANGELOG.md` lists every renamed file, column, value and option. The other
commands keep their words: `select`'s reports still name a subject's scans
on one date a visit, and `selection.csv` keeps its `session` and `sessions`
columns.

```bash
mri-dicom-pipeline summarize
mri-dicom-pipeline summarize --modalities all
mri-dicom-pipeline summarize --output-root /data/explore_t1_3d --min-sessions 2 --min-interval 9m --max-interval 15m
```

| | The master data (default) | A `select` folder (`--output-root DIR`) |
|---|---|---|
| Reads | The pipeline state and `select`'s header cache; for the protocol names (0.28.0), the NIfTI sidecar of each scan counted; for the image check (0.31.0), the image of each counted scan of a magnitude type not measured before | `DIR/selection.csv`, the run record `DIR/selection_run.json`, and `DIR/selection_volumes.csv` when it is there; for the protocol names (0.28.0), the chosen scans' sidecars in `DIR`, through each session folder's manifest |
| A session has a modality when | it has at least one acquisition of it | `select` chose or kept a scan of it (`selected`, `selected_fallback`, `kept_all`) |
| Pending review | does not exist | counted apart |
| Writes | `REPORT_ROOT/summary/<date_time>/` (`--summary-root`) | `DIR/summary/<date_time>/` (`--summary-root`) |
| Lock | `select`'s | none |

The same blocks, plots and file names are used for both, so the two compare
directly. **The Included line** (0.24.0) is the second line of the summary
and the first line of every plot's subtitle, the timelines' pages and the
measure timeline included: the data set's name, its subjects and its
sessions, and with `--sessions-from` or `--sessions-to` the date window, for
example `Included: All data; 127 subjects with 1043 sessions` or
`Included: cohort_a cohort; 98 subjects with 812 sessions; sessions dated 2015-01-01 or later only`.

* **The name** is `All data` on the master data. On a `select` folder it is
  the folder's name followed by `cohort`, or just the folder's name when it
  ends with "cohort" in any letter case (`Selected cohort`, `t1_cohort`).
  `--data-name NAME` gives another, on either data set: 1 to 60 printable
  ASCII characters. A folder's name that would not make one (a letter outside
  ASCII, or longer than 60 characters with `cohort`) gives `Selected cohort`.
* **The numbers** are the scope's: on the master data the described sessions
  and their subjects; on a `select` folder the evaluated sessions and every
  subject in scope, a subject whose sessions all wait for conversion
  included.
* **In the plots** the head lines after it start with a capital:
  `Select: ...` on a `select` folder and `Criteria: ...` with criteria. The
  study plots' and the measure plots' subtitles no longer end with the scope
  (`· 1043 visits of 127 subjects, every converted visit` until 0.23.0): the
  Included line says it. A plot's own counts stay, such as the quality
  plot's `960 T1 and 877 FLAIR sessions`.
* **In the summary** the line after it says what was counted:
  `counted: every converted session and every acquisition; each session's best scan for quality`,
  or `counted: the scans select chose or kept, one per modality and session; pending reviews apart`.
  From 0.13.0 to 0.23.0 these words were the second line, as `included: ...`,
  and every plot's first subtitle line; before 0.13.0 the line began
  `counted:`.

#### The master data

`summarize` reads what `select` reads, with `select`'s own code: the pipeline
state, each converted upload's header facts through `select`'s header cache
(`Reports/.selection_cache/`), and the identity of each scan: its modality,
sequence family, 2D or 3D, native voxel size, field strength and
manufacturer. The contrast phase (T1 against T1_POST) comes from the identity
step `select` runs before it chooses anything, so the counts match what
`select` sees. The cache entries it writes are `select`'s own, byte for byte:
a later `select` reads those uploads from the cache and opens no DICOM file,
and `summarize` reuses the entries `select` wrote.

**The unit is the session:** a subject on one date (a visit until 0.23.0), with
same-day uploads merged as `select` merges them. A session is described once all its uploads
are converted.

* **A session has a modality** when at least one of its acquisitions has it.
  For the derived maps (`ADC`, `EADC`, `SWI_MINIP`) and the kept roles
  (`LOCALIZER`, `MRA`, `MRV`, `PERFUSION`), which have no acquisitions, at
  least one volume. As in `select`, a derived reslice is not an acquisition,
  and an SWI phase-only acquisition is not an SWI. What each modality and
  map is: [MRI protocols](mri-protocols.md).
* **Its quality** is the best bin among those acquisitions, by the largest
  native voxel side: `3D <=1.0 mm`, `3D <=1.3 mm`, `3D <=1.5 mm` (since
  0.14.0), `3D coarser`, `2D` or `unknown`; each limit belongs to its bin.
  This describes what the session holds; it chooses no scan. The
  side is read from the size `select` writes in `native_mm` (2 decimals), so
  a scan falls in the same bin on the master data and in a `select` folder,
  and a nominal 1.0 mm scan whose pixel spacing the scanner cut short is
  still `<=1.0 mm`.
* **Its scanner** is the most common manufacturer and field strength among
  its series, read as `select`'s scanner filter reads them.

#### A select folder

`summarize --output-root DIR` reads `DIR/selection.csv`: one row per session
and modality, with `select`'s outcome and the chosen scan's facts. It never
ranks a scan again: what makes a scan good enough stays in `select`'s
options (`--modalities`, `--3d-only`, `--isotropic`, `--max-voxel-mm`,
`--no-fallback`, `--field-strength`, `--manufacturer` and a profile's
`require` blocks). Explore with a reports-only `select` into a folder of its
own, summarize it, and publish the subjects you settle on (see "Publishing
the qualifying subjects" below).

* **A session's units** are the scans `select` chose or kept, one per
  modality, with that scan's quality bin, family, field strength and
  manufacturer. A `kept_all` modality keeps every volume and names none in
  `selection.csv`, so its unit has unknown quality and family. A session's
  scanner is the most common among its chosen scans.
* **The sessions counted** are those `select` evaluated, `session_excluded`
  ones included; a session `select` could not evaluate yet
  (`source_not_ready`) is counted apart, as `not ready`. The subjects in
  scope are those with a session inside the dates, ready or not.
* **The scan sets** use the chosen scans. A set with a modality `select` did
  not list (or, with no run record, has no rows for) is skipped, with the
  reason: the summary says so in one line, and the plot draws the other set
  alone.
* **`selection_volumes.csv`** fills the volume columns of `data/scans.csv`
  (below) when it matches `selection.csv`. No count reads it, so a
  `selection.csv` copied alone gives the same counts.

**Warnings.** The summary says when `selection.csv` was written, and warns
when it may not describe the project as it is now; rerun `select` for each:

* there is no run record (a `selection.csv` from 0.8.0 or older), or it cannot
  be read: `select`'s options are unknown and nothing is required by default;
* the record does not match `selection.csv` (another `select` run wrote one
  of them): the record is ignored;
* `select` was limited by `--session`, or was stopped before it finished;
* `prepare` or `convert` did work after that `select`, by `run_history.csv`;
* the overrides file changed after that `select`, for example after a
  `review --apply`: pending sessions may now qualify.

The last two are "not checked" when `summarize` runs outside the project
folder (give `--project-root`), and the overrides check when the overrides
file is outside the project.

#### Options

| Option | Meaning |
|---|---|
| `--project-root DIR` | The study folder; default: the current folder. With `--output-root`, only where `Reports/` and the overrides file are, for the warnings |
| `--output-root DIR` | Describe this `select` output folder, not the master data |
| `--report-root DIR` | As for `select`; with `--output-root`, read only for `run_history.csv` |
| `--dicom-root DIR`, `--nifti-root DIR` | As for `select`; the master data only (refused with `--output-root`) |
| `--summary-root DIR` | Each run writes a new `<date_time>/` folder in it; default `REPORT_ROOT/summary`, or `DIR/summary` with `--output-root`. With `--output-root` it must lie outside `DIR`, or be `DIR/summary` |
| `--modalities LIST` | The modalities of the per-modality text and plots, and (the first 4) of the cells of `timelines.pdf`, by folder name in any letter case, for example `T1,FLAIR,DWI`; `all` is every modality present apart from `LOCALIZER` (`all,LOCALIZER` includes it). Default: `T1,FLAIR,T2,DWI,SWI,QSM,T1_POST`, the scan sets' modalities, listed in the summary's order (`T1_POST` after `T1`), with the required modalities when the criteria name some; the timeline cells are then the required modalities, else `T1,FLAIR`. It doesn't change the scan sets, or the seven cells of `timelines_modalities.pdf`. On a `select` folder, a modality `select` did not list is left out, and the `modalities:` line says so |
| `--sessions-from DATE`, `--sessions-to DATE` | Describe only the sessions in this range, inclusive (`YYYYMMDD` or `YYYY-MM-DD`); the others are counted as outside the dates, and on the master data their headers are not read |
| `--data-name NAME` | The data set's name in the Included line (0.24.0): 1 to 60 printable ASCII characters; default `All data`, or a `select` folder's name followed by `cohort` |
| `--reference-csv CSV` | The study's list of MRI sessions, read as `prepare` reads it, for the `listed` line, `data/listed_sessions.csv` and the not-processed timeline (0.26.0, below); default `PROJECT_ROOT/sessions.csv`. The master data only (refused with `--output-root`). A missing or unreadable file never stops the run: the plot is skipped and the `listed` line says why |
| `--reference-subject-column COL`, `--reference-date-column COL` | Its subject ID and date columns, as `prepare`'s `--subject-column` and `--date-column` (default `subject_id` and `scan_date`). `prepare` records neither the file nor the columns it used, so give the same ones as to `prepare` |
| `--require`, `--min-sessions`, `--min-interval`, `--max-interval`, `--min-span` | The criteria across sessions (below) |
| `--no-image-check` | Skip the image check (0.31.0, "The image check" below): no image is read, and `data/flagged_scans.csv` and `data/image_measures.csv` have their header only. The master data only (refused with `--output-root`) |
| `--workers N` | Uploads whose images the image check reads at once; default `min(4, SLURM_CPUS_PER_TASK)`, or 1 outside Slurm. The master data only (refused with `--output-root`) |
| `--no-plots` | Write the text and the tables; draw nothing |
| `--no-data` | Leave out everything with subject IDs or dates: `data/`, the CSV files with subject IDs and session dates (below), the subject list included, and from `plots/` the timelines labelled with subject IDs and the measure timeline. `plots/` then holds the other plots, and `plots/deidentified/` is complete as always; the folder holds counts only |
| `--measure CSV` and its options | Match an outside test to the sessions (see "Matching an outside measure" below) |
| `--dry-run` | Print the summary; write nothing (no cache entry, no folder, no history row) and take no lock |

#### The summary

It opens with the version, the Included line, the `counted:` line, the
`scope:` line, a select folder's `selection.csv`, `since select:` and
`select:` lines, the
`modalities:` line and the `criteria:` line (`criteria: none (...)` without
criteria). Then:

* on the master data, the pipeline status: the uploads prepared; those
  converted, partial, failed, not yet converted and with modified output;
  the ZIPs waiting in `HELD_FOR_REVIEW/`, `CORRUPTED_FILE/` and
  `DUPLICATES/`, counted by name and never opened; on the `held, why` line
  (since 0.16.0), why the ZIPs not prepared are held: the categories of the
  `pipeline_status` plot that have ZIPs, as the plot words them, largest
  first and `other` last, for example
  `held, why       3 damaged or cut short, 2 DICOM date too far from the ZIP name, 1 not in the reference CSV`,
  or `none`; on the `shared sittings` line (0.21.0), how many sitting keys
  (one StudyDate and StudyTime) were found under two or more subjects, a
  count only (below); the sessions described, and why the others are not;
  and on the `listed` line (0.26.0), the sessions of the reference CSV inside
  the dates by how far each has come, for example
  `listed          1000 sessions in the reference CSV: 940 processed, 20 uploaded not processed, 40 not uploaded`,
  or why there is none, for example
  `listed          none: no reference CSV (PROJECT_ROOT/sessions.csv; give --reference-csv)`
  (see "The listed sessions not processed yet" below);
* on a `select` folder, the availability: every listed modality's outcomes
  over the evaluated sessions, the sessions not ready and, with dates, the
  sessions outside them; and, when the folder has a `not_current.csv`
  (0.21.0), how many session folders it lists, with the sentence that they are
  not in the current selection and that analyses should use `selection.csv`;
* on the master data, **one exam under two subjects**: the archive renames
  every UID on export, so the StudyDate and StudyTime of an upload (its
  sitting key) are all that is left to match a download filed under the
  wrong subject. A key found under two or more subjects strongly suggests
  one exam filed under two subjects, but it is no proof (two people can be
  scanned at the same second on two scanners), so nothing is held: check the
  pairs in `data/shared_sittings.csv`;
* the sessions: subjects, sessions per subject (1 to 9, then 10+; a `select`
  folder adds a `0` bin for a subject whose sessions all wait for conversion),
  each subject's first-to-last span (`1 session` for a subject with one, then
  one-year bins, `<1 y`, `1-2 y` ... `9-10 y` and `10+ y`), sessions per year,
  and the sessions with each modality present, for every modality present
  (`T1_POST`, `ADC`, `MRA` and the rest included);
* per listed modality: the sessions that have it, their quality bins, field
  strength and manufacturer, and the sequence families of its units
  (acquisitions, or chosen scans);
* seven scan sets, whatever `--modalities` lists, in this order:

  | Key | Set |
  |---|---|
  | `t1` | `3D T1` |
  | `t1_flair` | `3D T1 + FLAIR` |
  | `t1_flair_t2` | `3D T1 + FLAIR + T2` |
  | `t1_flair_swi` | `3D T1 + FLAIR + SWI` |
  | `t1_flair_dwi` | `3D T1 + FLAIR + DWI` |
  | `t1_flair_qsm` | `3D T1 + FLAIR + QSM` |
  | `t1_flair_t1post` | `3D T1 + FLAIR + T1_POST` |

  A session has a set when that one session has every scan of it: a 3D
  pre-contrast T1 (`T1_POST` does not count as the T1), and an acquisition
  (or chosen scan), 2D or 3D, of each other modality (an SWI phase-only
  acquisition is no SWI). The five sets that add a modality are each inside
  `3D T1 + FLAIR`, which is inside `3D T1`, but not inside one another. For
  each set: the subjects with at least one such session, and those sessions; each
  subject's number of such sessions; and the span from its first such session to
  its last, in the bins above;
* the scanners;
* the protocol names (0.28.0), counts only, never a name: per listed
  modality, how many distinct raw, cleaned and final names its scans have,
  for example
  `T1              52 raw names, 40 cleaned, 18 final`, then, when
  there are any, how many of its units have no name or an unreadable sidecar
  (see "The protocol names" below);
* with criteria, the result (below).

It ends with the `Plots:` line, the `Data:` line, a line that names the new
folder, and with criteria a publish line (below). The `Plots:` line counts
the files in `plots/`, which holds subject IDs and session dates, with the
timelines' PDFs and their pages, and the files in `plots/deidentified/`, the
copy to share (see "The plots" below), and names each plot not drawn with
its reason, for example
`Plots: 27 written in plots/ (subject IDs and session dates; timelines: 9 PDFs, 38 pages), 27 in plots/deidentified/ to share, with their tables in tables/; skipped: 3D T1 + FLAIR + QSM timeline (no subject has a session with the set)`.
With `--no-data`, `plots/` holds no timeline and says so, and the timelines
are counted with `plots/deidentified/`:
`Plots: 9 written in plots/ (no subject IDs or dates: --no-data), 27 in plots/deidentified/ to share (timelines: 9 PDFs, 38 pages), with their tables in tables/; ...`.
The `Data:` line counts the files in `data/`, its CSV files (the protocol
check's two among them since 0.30.0) and (0.28.0)
the text table `protocol_names.txt`, and reads
`Data: 10 files in data/ (subject IDs and session dates; share summary.txt, tables/ and plots/deidentified/ only)`
on the master data, or `Data: not written (--no-data)`; from 0.17.0 to
0.26.0, when `data/` held CSV files only, it read `CSV files`. A `select` folder's
says that it writes no `pipeline_uploads.csv`, and why `scans.csv` lacks the
volume facts when it does. With criteria it counts `qualifying_subjects.csv`
too, and with `--measure` the measure's files (below). Until 0.16.1
`plots/` was the copy to share, and the `Data:` line named the timelines
labelled by subject ID that `data/` then held.

#### The plots

Each run draws its plots into `summary/<date_time>/plots/`, with each plot's
numbers in `tables/`, and since 0.17.0 a copy to share into
`plots/deidentified/`:

* **`plots/` is for the team.** Its timelines are labelled by subject ID and
  drawn on calendar years ("The calendar axis" below), and with `--measure`
  it holds the measure timeline, so it holds subject IDs and session dates:
  keep it private, like `data/`. Since 0.28.0 its `protocol_names_<modality>`
  figures show every protocol name of the top 20, free text typed at the
  scanner. Each timeline's note names its copy to
  share: `Lanes are labelled by subject ID; plots/deidentified/timelines.pdf is the copy to share`.
* **`plots/deidentified/` is the copy to share,** complete on its own: each
  timeline labelled `row N` (and the problem timeline's `other N`), x in
  years since the subject's first session, the `protocol_names_<modality>`
  figures (0.28.0) drawn again with the names of fewer than 5 subjects folded,
  and every other plot of `plots/` copied byte for byte. It has no measure
  timeline, which shows dates, and holds no subject ID and no date.

`--no-data` leaves the timelines, the measure timeline and (0.28.0) the
protocol names out of `plots/`, which then holds the other plots; `plots/deidentified/` is the same whatever
the options. With `--no-plots`, or without the `plots` extra, there is no
`plots/` folder. Until 0.16.1 `plots/` held what `plots/deidentified/` holds
now, and `data/` held the timelines labelled by subject ID and the measure
timeline.

**Lettered panels** (0.24.0). A figure with two or more panels labels each
with a bold capital before its title, in the title's size: A, B, C, ... in
reading order, left to right, then top to bottom. Where a subtitle speaks
of one panel, it names it by its letter. The figures with letters are
`protocols` and `chain_protocols` (a panel per modality, when there are two
or more), `sessions_follow_up`, `scan_sets`, each `measure_pairs_<key>`,
`pipeline_status`, `date_gaps` and (0.28.0) each `protocol_names_<modality>`. A figure of one panel has none, and the
timelines, whose pages hold lanes, have none. A panel that is not drawn (a
scan set a `select` folder leaves out) takes no letter, so the letters stay
consecutive. The tables are as before. Since 0.26.0 the title starts four
spaces further right, the letter where it was: the gap is 4 points and the
width of four spaces in the title's font and size, or less where the title
would then end past the figure's right edge (never less than 4 points), and
on `measure_pairs`, whose titles wrap to their panel, past its panel.

The plots:

* `modality_combinations`: seven bars, one per scan set's modalities (T1;
  T1 + FLAIR; T1 + FLAIR + T2, + SWI, + DWI, + QSM and + T1_POST), whatever
  `--modalities` lists. A session counts in a bar when it has an acquisition
  (or chosen scan) of every modality of the bar, so a session with T1, FLAIR
  and T2 counts in the first three bars. Each bar is stacked in three parts:
  all 3D (every modality of the bar that can be 3D has a 3D acquisition; DWI
  never is, so the T1 + FLAIR + DWI bar's all-3D part needs only T1 and
  FLAIR 3D and can be larger than T1 + FLAIR + T2's); 3D T1, with another
  modality of the bar 2D only; and no 3D T1 (a 2D T1, or an unknown
  acquisition type, which counts as 2D). The T1 bar has two parts. A bar's
  first two parts are the sessions with its scan set. Since 0.26.0 the
  subtitle says this in short: `A session counts in every bar whose
  modalities it has (at least one acquisition of each). All 3D: every
  modality of the bar that can be 3D has a 3D acquisition (DWI never does, so
  its bar needs only T1 and FLAIR in 3D); an unknown acquisition type counts
  as 2D. The first two parts of a bar are the sessions with its scan set.`
  (`chosen scan` for `acquisition` on a `select` folder).
* `scan_quality`: per listed modality, its sessions split by quality bin,
  the four 3D bins from dark to light blue.
* `protocols`: per listed modality, a panel with each sequence family's
  share of its units; past 5 families, the rest are "other". The panels
  are lettered A, B, C, ... when there are two or more. A `selection.csv`
  from before 0.8.0 has no family column, and the plot is skipped.
* `scanners_by_year`: sessions per year, stacked by scanner; past 4 scanners,
  the rest are "other".
* `sessions_follow_up` (`visits_follow_up` until 0.23.0): A, subjects by
  number of sessions (1 to 19, then 20+), and B, "years from first to last
  session", by first-to-last span (`1 session`, then one-year bins to
  `20+ y`), A above B, each the full width (0.26.0; until 0.24.1 to 10+, side
  by side). The subtitle reads `A: sessions per subject`, then on a line of
  its own `B: years from each subject's first session to the last`
  (0.24.1; one line until 0.24.0). A one-year bin is labelled by its upper
  year (the `1-2 y` bar reads `2 y`). Panel A labels every bin; panel B, whose
  `1 session` is wider than a bin, every second bin and the last, so its
  labels read `1 session`, `2 y`, `4 y` ... `18 y` and `20+ y`. The table
  keeps the bin names (`1` to `19` and `20+`; `1 session`, `<1 y`, `1-2 y` ...
  `19-20 y` and `20+ y`). The summary's blocks and `scan_sets` keep 10+.
* `sessions_at_least` (0.26.0): one bar per `1+` to `20+`, each the number
  of subjects with at least that many sessions, so the bars never rise: `1+`
  is every subject, and `20+` is `sessions_follow_up`'s 20+ bar. Its table
  has a row per bar, `bin` and `subjects`. Drawn for the master data and a
  `select` folder; skipped as `no subject` when there is none.
* `scan_sets`: across the top (A), one bar per scan set, the subjects with
  at least one session with it; below it, one row per set, in its colour:
  on the left (B, D, ..., N) its subjects by number of sessions with the set
  (1 to 9, then 10+), and on the right (C, E, ..., O) by the span from
  their first session with the set to their last ("years from first to
  last session with the set": `1 session`, then one-year bins, labelled as
  in `sessions_follow_up`). A set a `select` folder can't count is left out
  and named in the subtitle, and its row takes no letters: with five sets,
  the rows are B to K.
* `gaps`: the gaps between each subject's consecutive sessions, in 1-month
  bars on an axis in years, the gaps past 10 years in one bar marked `10+`.
* `pipeline_status` (the master data only, since 0.16.0): where every
  upload and ZIP stands, in two panels of bars. A, the uploads not in the
  summary, by cause, each bar coloured by who acts next; B, the ZIPs not
  prepared, by category, each bar split by the folder it waits in. See
  "What holds the data back" below.
* `date_gaps` (the master data only, since 0.16.0): how far apart the dates
  are. A (left), the DICOM StudyDate against the ZIP-name date, prepared and
  held; B (right), the ZIP-name date against the reference CSV, for the
  ZIPs held because it does not list them; the subtitle's `A:` and `B:`
  say what each counts. Skipped as `no dates differ` when no
  date differs.
* `select_outcomes` (a `select` folder only, since 0.16.0): one bar per
  modality `select` listed, in the Availability block's order, split into
  `select`'s outcomes over the evaluated sessions (`selected`,
  `selected_fallback`, `kept_all`, `review_required`,
  `no_eligible_candidate`, `missing`, `session_excluded`), as the
  Availability block counts them; `review_required` in the gray of the
  timelines' "waiting for review" box. A segment wide enough shows its
  count. The sessions not ready are not in the bars; the subtitle counts them.
  Skipped as `select listed no modality` when the Availability block reads
  `(none)`, or `no evaluated session`.
* `protocol_names_<modality>` (0.28.0): one figure per listed modality with a
  session, after the plots above, named by the modality in lower case
  (`protocol_names_t1`, `protocol_names_t1_post`). A, a horizontal bar per
  final protocol name (its synonyms in one spelling, its words in any order;
  see "The protocol names" below), the 20 with the most sessions (ties by name), then
  `other`, the rest. A bar's length is its sessions: a session counts once
  per name, whatever its acquisitions with it, and `other` counts each
  session and subject once across its names. Each bar is labelled with its
  sessions and distinct subjects, `412 sess / 96 subj`, and coloured by the
  sequence family of most of its acquisitions, as the `protocols` plot names
  them (its 5 families, the rest `other`): the first family blue, as the
  `protocols` bars are, then red, green, yellow and aqua, `other` light gray,
  and `mixed`, a hollow bar, when no family has more than half. The legend
  names the families drawn, in the `protocols` plot's order. B, the same rows
  by scan year, a column for every year of the data set's sessions: a cell
  holds a name's sessions in that year, in five steps of blue (darker for
  more), with its count inside where it fits; an empty cell is blank. The
  subtitle is the Included line, `In this plot: 96 subjects with 412 sessions with T1`,
  then `A: ...` and `B: ...`, and in `plots/deidentified/` the folding rule.
  A name's label wraps to two lines of 32 characters, a longer name cut with
  `...`; its table has the whole name. Its table has a row per bar (`panel`
  `names`: `name`, `family`, `sessions`, `subjects`) and per bar and year
  (`panel` `years`: `name`, `year`, `sessions`, zeros included). See "The
  protocol names" below for where the names come from, their three stages and
  what is shared.
* `timelines.pdf`, with page 1 also as `timelines_p1.png`: one lane per
  subject in scope, 30 lanes a page, in `subjects.csv` order (with criteria,
  grouped by result as the overview groups them). In `plots/deidentified/`
  x is years since the subject's first session; in `plots/` it is the session's
  date ("The calendar axis" below). At each session a stack of boxes, one per
  modality (the first 4 of `--modalities`, so by default T1 and FLAIR, or the
  required modalities), every box the same size:
  * on the master data, filled in the modality's colour when an acquisition
    is recorded as 3D (any acquisition, for a modality that is never 3D, such
    as DWI), hollow (white, outlined in the modality's colour) when the
    modality has acquisitions and none is recorded as 3D: 2D, or no
    acquisition type in the header, as the scan sets count it; and no box
    for none. Until 0.16.1 an acquisition with no type in its header drew a
    filled box, so a session could look like a scan set it does not have;
  * on a `select` folder, filled for a chosen or kept scan, hollow for a
    chosen 2D scan, gray with a dark gray outline when it waits for review
    (since 0.16.1: the outline tells it from a filled box, and its gray
    from a hollow one, without relying on the gray), and no box when it is
    missing or has no eligible scan; a circle marks a session not converted
    yet.

  Each modality has one colour, the same in every timeline (since 0.16.1;
  before, a box took its row's colour): T1 blue, FLAIR green, T2 aqua, DWI
  yellow, SWI magenta, QSM violet and T1_POST red. A modality outside these
  seven, named in `--modalities`, is orange, and a second one takes the
  first of the seven colours that no other box of its timeline uses. The
  colours of the scan sets in the other plots are not these: a scan set is
  not a modality.

  The legend shows each modality's own symbols, top to bottom, for example
  `T1` filled `3D`, hollow `not 3D` (2D, or no type in the header; `2D only`
  until 0.16.1), and `DWI` filled `acquired`; on a `select` folder
  `selected` and `selected, 2D`, then the outlined gray box
  `waiting for review` and the circle `not converted yet`. In
  `plots/deidentified/` each lane is labelled `row N`, its row in
  `data/subjects.csv`, never the ID; in `plots/` by its subject ID, the left
  margin growing to fit the longest ID, the same on every page. Each lane
  ends with its sessions and follow-up, or with criteria its result. The last
  page, or the only one, is only as tall as its lanes need.
* `timelines_modalities.pdf`, with page 1 also as
  `timelines_modalities_p1.png`: the subject timelines with seven modalities,
  so that every session's modalities show at once. Its boxes, top to bottom,
  are T1, FLAIR, T2, DWI, SWI, QSM and T1_POST, whatever `--modalities`
  lists, each drawn as in `timelines.pdf`, in its modality's colour, every
  box the size of `timelines.pdf`'s. One lane per subject in scope, in
  `subjects.csv` order, 18 lanes a page, with no chain line and no group,
  with criteria or without; each lane ends with its sessions and follow-up
  (`12 sessions · 9.4 y`), and x is on the same axis as `timelines.pdf`. On a
  `select` folder it is drawn only when `select` listed all seven, and
  otherwise skipped, named in the `Plots:` line as
  `seven-modality timeline (select did not list all seven modalities)`. In
  `plots/` it is labelled by subject ID, on the calendar axis.
* `timelines_problems.pdf` (the master data only, since 0.16.0), with page 1
  also as `timelines_problems_p1.png`: the subjects with a problem session, 30
  lanes a page, `timelines.pdf`'s box size. Each lane shows the subject's
  described sessions as plain gray boxes and, below the lane's line, a mark
  per problem session: a held ZIP (orange triangle), a damaged ZIP (violet X),
  not converted (the circle of a `select` folder's "not converted yet"), or
  another problem (aqua diamond), so a problem on a described session's date
  leaves both visible. Since 0.16.1 the marks of one session sit side by side
  under it, in that order, on the row of a single mark. A new upload whose
  `prepare` failed for a reason other than a hold (no free space, an
  unreadable object) is drawn once, as another problem: its ZIP's open
  `prepare` issue is the same session, so it gets no held mark too, though
  `pipeline_status` and the `held, why` line still count the ZIP. First come
  the subjects of `subjects.csv`, in its order (`row N`), then the subjects
  with no described session, by ID, labelled `other N` in
  `plots/deidentified/` and by their ID in `plots/`. Each lane ends with its
  counts, for example `4 described · 2 held · 1 not converted`; in
  `plots/deidentified/` x is years since the subject's first described or
  problem session, and in `plots/` the calendar axis, which the problem
  timeline shares with the others. The subtitle counts the problems that
  have no subject or date and are not drawn, and with criteria how many more
  subjects could qualify (below). Skipped as `no session has a problem`.
* `timelines_not_processed.pdf` (the master data only, since 0.26.0), with
  page 1 also as `timelines_not_processed_p1.png`: the sessions of the
  reference CSV that have not come through the pipeline yet (see "The listed
  sessions not processed yet" below). A lane per subject with at least one
  listed session not processed, by subject ID, 30 lanes a page; a subject
  whose listed sessions are all processed is left out. Each listed session of
  the subject's is a mark by its status: a hollow dark-green ring processed,
  a filled deep-amber diamond uploaded but not processed, a filled deep-red
  circle not uploaded; the shapes differ, so the plot reads without colour.
  Each lane ends with its counts, for example
  `3 processed · 1 uploaded · 2 not uploaded` (`uploaded` is uploaded but not
  processed). In `plots/deidentified/` a lane is `row N`, the plot's Nth
  subject by subject ID, and x is years since the subject's first listed
  session; in `plots/` the lanes are labelled by subject ID on the calendar
  axis. Its subtitle has the Included line, the `In this plot:` line, for
  example `In this plot: 51 subjects with 300 listed sessions: 180 processed,
  57 uploaded but not processed, 63 not uploaded`, the lanes line, and a
  `Not drawn:` note on the uploads it can't place: stuck uploads with no
  subject or date, and sessions whose subject and date the reference CSV
  does not list. Skipped with the reason when the reference CSV is missing or
  unreadable, as `no listed session inside the dates`, or as
  `every listed session is processed`.
* `timelines_<key>.pdf`, with page 1 also as `timelines_<key>_p1.png`, one
  per scan set (`t1`, `t1_flair`, `t1_flair_t2`, `t1_flair_swi`,
  `t1_flair_dwi`, `t1_flair_qsm` and `t1_flair_t1post`): the timelines of
  the subjects with at least one session with the set only, in `subjects.csv`
  order, and of their sessions only those with the set (since 0.17.0; until
  0.16.1 every session of theirs, so with the default cells the 3D T1 + FLAIR
  timeline looked almost like `timelines.pdf`), each with the set's
  modalities as boxes (T1; T1, FLAIR; T1, FLAIR, T2; ...), each in its
  modality's colour, so SWI is magenta here as in
  `timelines_modalities.pdf`. On the master data every session drawn has a
  filled T1 box. The follow-up line runs from the first session drawn to the
  last. In `plots/deidentified/` x is years since the subject's first session,
  on the same axis as `timelines.pdf`, so a lane may start after 0. There is
  no chain line and no group, with criteria or without; each lane ends with
  its sessions with the set and the years from the first to the last
  (`3 sessions with the set · 4.2 y`), as `scan_sets` counts them: the sessions
  drawn are that number. The legend is `timelines.pdf`'s, for the set's
  modalities. A set's timeline is skipped, and named in the `Plots:` line,
  when no subject has a session with it, or on a `select` folder when `select`
  did not list one of its modalities. In `plots/` each is labelled by
  subject ID, on the calendar axis.

**The calendar axis** (0.17.0). In `plots/`, every timeline, the problem
timeline's included, is drawn on one axis of calendar years: a session sits at
its date (1 January 2016 is 2016.0), and so do the ends of a chain and of the
follow-up line, a not-converted circle and a problem mark. The axis runs from
1 January of the earliest year of any session drawn to 1 January after the
latest, the same for every timeline of the run: sessions from 2011 to 2024 give
2011 to 2025. It is labelled `year`, with a tick every year when it spans 18
years or fewer (2005 to 2023 is 18 years, 19 labels) and every second year
when it spans more, as the measure timeline's; the subtitle says
`x is the session's date`. Everything else is as in `plots/deidentified/`: the
right labels (`7 sessions · 6.0 y`, `3 sessions with the set · 1.7 y`, the
problem counts), the lane order, the boxes and their size, the colours, the
legends and the page breaks.

**What a timeline holds** (0.26.0). On every page of every timeline, the
line right after the Included line says what the whole timeline holds,
across its pages: `In this plot: 120 subjects with 980 sessions`, or for a
scan set's `In this plot: 120 subjects with 980 sessions with 3D T1 + FLAIR`
(its sessions with the set, as `scan_sets` counts them). A session counts when
the timeline draws it a mark: a box of one of its cells, or the circle of a
session not converted yet; a session with none of the cells' modalities has
none, and is not counted. The problem timeline counts the sessions it draws,
the measure timeline its MRI sessions drawn and its tests
(`In this plot: 120 subjects with 980 MRI sessions and 1400 SDMT tests`), and
the not-processed timeline its listed sessions by status. The `Select:` and
`Criteria:` lines follow it.

With criteria, eight more (below); with `--measure`, one per scan set and
one per minimum span (see "Matching an outside measure" below).

A plot of one kind of data is not built on the other: no `pipeline_status`,
`date_gaps`, `timelines_problems.pdf` or `timelines_not_processed.pdf` on a
`select` folder, and no
`select_outcomes` on the master data (no table, no file, no word of the
`Plots:` line), as the Pipeline status block is the master data's only.

#### What holds the data back

`pipeline_status`, `date_gaps` and the problem timeline (0.16.0) count only
what `summarize` already reads: the pipeline state (its uploads and its open
issues), the upload folders' listing, and `data/pipeline_uploads.csv`'s rows,
so the plots, that file and the Pipeline status block agree. No reason text,
path, subject ID or date of an issue reaches `plots/deidentified/`, `tables/`
or `summary.txt`, and no reason text or path reaches `plots/`, whose problem
timeline is labelled by subject ID on calendar years (0.17.0);
`Reports/issues.csv`, `Reports/session_status.csv` and
`data/pipeline_uploads.csv` remain the worklists, with the IDs.

**Uploads not in the summary.** Every upload that is neither described
nor outside the dates has one cause, first match wins:

| Cause | When | Who acts next |
|---|---|---|
| `not prepared` | its preparation did not end `ready` | a person |
| `conversion partial`, `conversion failed`, `not converted yet` | it waits for a conversion: by its conversion result | a person; a person; the next run |
| `output modified` | its NIfTI output changed on disk | a person |
| `needing a new conversion` | its DICOM content changed after it was converted | the next run |
| `extraction changed` | its extraction no longer matches its receipt | a person |
| `waiting for an interrupted run's recovery` | a crash recovery is open | the next run |
| `accepted partial, not allowed` | an accepted partial conversion, which the identity settings refuse | a person |
| `headers unreadable` | its header facts could not be read | a person |
| `no session date` | its label gives no date | a person |
| `another upload of its session is not ready` | it is ready, and another upload on its date is not | the next run |
| `no subject ID or label` | the state gives it no subject ID or no label | a person |

The subtitle says how many uploads are described, out of how many (with
`--sessions-from` or `--sessions-to`, how many are outside the dates), and how
many duplicate copies wait in `DUPLICATES/`: leftovers to delete, not
problems. A panel with nothing to draw says so: `every upload is in the
summary`, `no ZIP is held`.

**ZIPs not prepared** are the open `prepare` issues, one per ZIP. Each gets
one category, first match wins, read from the issue's hold reason (the
reason itself for an issue written before 0.4.0) by the opening words of the
texts `prepare` writes, in every wording since 0.1.0; and the folder it
waits in: `HELD_FOR_REVIEW`, `CORRUPTED_FILE`, still in `Uploads`, or
elsewhere (a changed canonical ZIP in `SubjectsSorted`):

| Category | The holds |
|---|---|
| `damaged or cut short` | a ZIP that cannot be read, also while it may still be copying |
| `DICOM date too far from the ZIP name` | the StudyDate is more than `--date-tolerance` days from the name's date |
| `not in the reference CSV` | a named ZIP whose subject or date the reference CSV does not list |
| `unnamed ZIP that could not be named` | every hold of the naming step: a folder that is no subject ID, no StudyInstanceUID, no StudyDate, several StudyDates, an invalid date, a date near two listed dates or not listed, a name already taken |
| `file name not ID_YYYYMMDD` | a name that does not parse, a reserved device name, a bad `_N` suffix or date |
| `several studies in one ZIP` | more than one study without `--accept-multi-study` |
| `conflicts with a prepared upload` | different contents, a SOP Instance UID conflict, an extraction on disk that does not match, a changed canonical ZIP, a ZIP that changed while it was read |
| `encrypted or unsupported compression` | an encrypted member, or a compression method that cannot be read |
| `waiting for crash recovery` | an upload waiting for a crash recovery (counted by the dry run; kept for the same categories as `tools/realdata/held_zips_summary.py`) |
| `other` | anything else, such as a symbolic link, or a preparation that failed (no free space, an unreadable object, a stop): counted, its text never shown |

**The date gaps** are in whole days, the largest between any header
StudyDate and the ZIP-name date, read back from the issues' texts (the only
place they are kept), in the bins `0-2 days`, `3-7 days`, `8-31 days`,
`1-12 months` (32 to 365 days), `over a year` and `gap unknown` (a text from
before 0.3.0, which gave no dates). Panel A, on the left, splits each bin into the
prepared uploads whose name's date was kept (the `date:` notes, including
those accepted with `--accept-date-mismatch`) and the ZIPs held as too far
apart. Panel B, on the right, bins the ZIPs held as not in the reference CSV by the
gap from the ZIP-name date to the subject's nearest listed date, then two
bars: `subject not in the CSV` and `no dates listed for the subject`.

**A problem session** is placed at its subject and date, inside
`--sessions-from`/`--sessions-to` only: an upload not described (its session's
date; an upload waiting for another of its session adds nothing, that one is
placed), or an open `prepare` issue with a subject and an upload label (at
the label's date). Its kind: `not converted` for a conversion not done,
partial or failed; `held` or `damaged` for a ZIP; `other` for every other
cause. An undated upload or a held ZIP with no subject or date can't be
placed: the subtitle counts them.

**The listed sessions not processed yet** (0.26.0). The reference CSV
(`sessions.csv`, `prepare`'s list of the study's MRI sessions) is read as
`prepare` reads it, with `--reference-csv`, `--reference-subject-column` and
`--reference-date-column`. Each listed session (a subject and a date, inside
`--sessions-from`/`--sessions-to`) has one status:

| Status | When |
|---|---|
| processed | the summary describes a session of the subject on the date |
| uploaded, not processed | none is described, but an upload of the subject and date is stuck: one the problem timeline places (held, damaged, not converted: failed, partial or waiting, a ZIP still waiting in `Uploads`, or another cause) |
| not uploaded | neither |

A described session wins over a stuck second copy of it. A ZIP that
`prepare` has not seen yet is not in the pipeline state, so its session
counts as not uploaded until `prepare` runs. The counts are the Pipeline
status block's `listed` line; `data/listed_sessions.csv` has a row per
listed session, and the not-processed timeline draws the subjects with one
not processed. A missing or unreadable reference CSV never stops
`summarize`: the plot is skipped, `data/listed_sessions.csv` has its header
only, and the `listed` line says why, in words that name no path.

**Up to N more.** With criteria, suppose every placed problem session turned
out to qualify: the same chain search, with the same bounds, runs on each
subject's qualifying sessions together with its problem sessions. "Up to N more"
counts the subjects who then have a chain and don't qualify now, those with
no described session included. The problem timeline's subtitle gives it, and
the Result block's `once fixed` line when it is not 0. It is an upper bound:
a fixed ZIP may lack a required modality.

A plot with no data is not drawn: the summary's `Plots:` line names it with
the reason, and its table holds only its header. The scan sets' timelines
skipped for one reason are named together, for example
`3D T1 + FLAIR + SWI and 3D T1 + FLAIR + QSM timelines (no subject has a session with the set)`. The plots need the `plots`
extra (see Installation); without it, `summarize` writes its text and
tables, prints `plots skipped: install mri-dicom-pipeline[plots]`, and exits
0.

#### The protocol names

Since 0.28.0 each `protocol_names_<modality>` figure shows the scanner's own
names of the scans, "somewhat cleaned", beside the sequence families of the
`protocols` plot. Each name passes three stages:

1. **raw**: the name as the scanner wrote it;
2. **cleaned**: lowercased, without dates, times and repeat counters ("The
   cleaning" below);
3. **final**: the cleaned name with its synonyms in one spelling, its words
   then in any order ("The final names" below), so `axial t2` and `ax t2`, or
   `sagittal t1 volume` and `t1 sag vol`, are one protocol.

The figures, `tables/` and the rule of the copy to share count the final
names; `data/` lists all three stages.

**Where the names come from.** A scan's name is its NIfTI sidecar's
`SeriesDescription` (in the sidecars since 0.23.0), else its `ProtocolName`,
else `(no name)`.

* On the master data, `summarize` reads the sidecar of every scan it counts
  of a listed modality, in `Niftis/`: each acquisition's first-echo magnitude
  volume, and each volume of a derived map or kept role.
* On a `select` folder, it reads each chosen scan's sidecar in the output
  root, found through its session folder's manifest (`selection.json`, or
  `.selection.json` in a BIDS root); a `kept_all` modality names no single
  scan, so each of its NIfTI files counts.
* A sidecar that can't be read, or a chosen scan whose session folder is
  missing, counts as `(unreadable)`: never fatal, and never named.
* A `select` folder of reports only (no `--publish`) has no session folder:
  the figures are skipped, `protocol names (no session folder in the output
  root: select ran without --publish)`, `data/protocol_names.csv` has its
  header only, `data/protocol_names.txt` says why, and the summary's block
  reads `Protocol names: not read (...)` with the same reason.
* The names are read in memory, after the header facts. The header cache
  keeps no description text, as before.

The cost is one small JSON file per scan counted: 17,000 sidecars took 1.2 s
on a laptop's disk. On a network file system, where each file
opened is a round trip, expect under a minute for as many (an estimate).
While the names are read, a line on stderr gives the progress every 30 s.
The subjects' `sessions_scan_info.csv` files read faster, but they hold the
names only for conversions with descriptions and are rebuilt at the end of a
`convert` run, so `summarize` reads the sidecars of the very scans it counts.

**The cleaning**, in this order, on the raw name:

1. Full dates and long digit runs go first, before separators become spaces,
   so `12.03.2015` is seen as one date: first a date with a day, a month's
   name and a 4-digit year (`12Mar2015`, `Mar-12-2015`, `Jan 14 2021`); then
   `YYYY-MM-DD` and the like with `-`, `.`, `_` or `/`; `D[D]/M[M]/YY[YY]`,
   `D[D]-M[M]-YYYY`, `M[M].D[D].YY` and the like, with a day and a month in
   range; and any run of 6 or more digits (`YYYYMMDD`, `YYMMDD`, or a longer
   number such as an accession number); then times of day (`18h00m`, `9h29`,
   `10:30`, `10:30:15`, `10-00-00`), each with a time zone that follows it
   (`EST`, `EDT`, `UTC`, ...). Every other number stays, a lone 4-digit one
   too: `1000`, `b1000`, `b=2000`, `2000`, `2015`, `12345`.
2. Lowercase; `_` and `-` become spaces, and `.` too unless it stands between
   two digits, so `0.7x0.7`, `1.5mm` and `10.0` stay whole; spaces collapse;
   the ends are trimmed of spaces and of a colon, semicolon or comma left
   there.
3. Trailing repeat counters go: a final `(1)`, `(2)`, ..., then a final
   standalone single digit, each once.
4. Every other token stays, `nd`, `mpr`, `norm`, `sag`, `ax`, `cor`, `3d` and
   `2d` among them: they mark different images.
5. A name that is empty after cleaning, or a single character, is
   `(no name)`: a series named after its timestamp keeps nothing of it.

Names that clean to the same text are one cleaned name. For example:

| Raw name | Cleaned |
|---|---|
| `SAG 3D T1 BRAVO` | `sag 3d t1 bravo` |
| `AX_FLAIR_2` | `ax flair` |
| `T1_MPRAGE (1)` | `t1 mprage` |
| `FLAIR 12.03.2015`, `FLAIR_2015-03-12` | `flair` |
| `DTI 20150312` | `dti` |
| `MPRAGE_2015_ND` | `mprage 2015 nd` |
| `T1_MPR_ND` | `t1 mpr nd` |
| `DWI b1000`, `DWI 2000` | `dwi b1000`, `dwi 2000` |
| `ep2d_diff_mddw_30` | `ep2d diff mddw 30` |
| `2015-03-12` | `(no name)` |

The rules have edges: a final single digit always goes, so `flair 2` reads
`flair` even when the 2 is not a counter; a year standing alone stays, as only
full dates go; a scanner's stamp such as `:Jan 14 2021 10-00-00 EST` goes
whole, so a stamped map's name merges with its plain name.

**The final names.** Cleaning leaves one protocol under several spellings,
such as `axial t2` and `ax t2`. The owner's rule (2026-12-18) is conceptual
common sense: names that differ only in these words are the same protocol.

1. **The synonyms,** exactly these, each in its final spelling:

   | Means the same | Final spelling |
   |---|---|
   | `axial`, `axi`, `ax`, `tra`, `trans`, `transverse` | `ax` |
   | `sagittal`, `sagit`, `sag` | `sag` |
   | `coronal`, `cor` | `cor` |
   | `oblique`, `obl` | `obl` |
   | `3 plane`, `3 pl`, `3pl`, `three plane` | `3 plane` |
   | `reformat`, `reformatted`, `mpr` | `mpr` |
   | `volume`, `vol` | `vol` |
   | `t1w`, `t1 weighted` | `t1` |
   | `t2w`, `t2 weighted` | `t2` |
   | `post contrast`, `postcontrast`, `post` | `post` |
   | `pre contrast`, `precontrast`, `pre` | `pre` |

   * Whole words only: `axials`, `saxial`, `t1wi`, `postop` and `ax/sag`
     stay as they are.
   * Punctuation around a word stays, and the word still matches:
     `t1 (reformat)` is `t1 (mpr)`, `axial: t2` is `ax: t2`.
   * The phrases of two words go first, and their words must be separated by
     a space only: `(post contrast) t1` is `(post) t1`, while
     `post: contrast` stays.
   * **Not merged, on purpose:** `recon` (a reconstruction, not a reformat),
     `dti` and `dwi`, `nd`, `norm`, `3d` and `2d`, b-values and resolutions,
     and the `s` of names such as `saxial`. `(no name)` and `(unreadable)`
     pass through.
2. **Word order is ignored.** After the synonyms, names with the same words
   (counted, so `t1 sag t1 vol` is not `sag t1 vol`) in any order are one
   final name: `sag t1 vol`, `t1 sag vol` and `sagittal t1 volume` are one.
3. **Its label** is the group's most common spelling after the synonyms, by
   acquisitions (chosen scans on a `select` folder), ties by the text, so it
   is the same on every run over the same data. Each modality labels its
   own names.

For example, within one modality:

| Raw names (acquisitions) | Cleaned | Final |
|---|---|---|
| `SAGITTAL T1 VOLUME` (3), `T1_SAG_VOL` (3) | `sagittal t1 volume`, `t1 sag vol` | `sag t1 vol` (a tie, by the text) |
| `AX T2` (5), `T2 AXIAL` (2), `TRA T2` (1) | `ax t2`, `t2 axial`, `tra t2` | `ax t2` |
| `T1W_MPRAGE`, `T1 Weighted MPRAGE` | `t1w mprage`, `t1 weighted mprage` | `t1 mprage` |
| `3-pl Localizer`, `3PL LOC` | `3 pl localizer`, `3pl loc` | `3 plane localizer`, `3 plane loc` |
| `T1 RECON`, `T1 MPR` | `t1 recon`, `t1 mpr` | `t1 recon`, `t1 mpr` (not merged) |

**What `data/` holds.** Two private files list every raw name with its
cleaned and final names, so each stage can be checked:

* `data/protocol_names.csv`: a row per modality and raw name (table below);
* `data/protocol_names.txt`: the same as a text table to read. Per listed
  modality, its totals, then each final name by sessions, each of its
  cleaned names under it and their raw names under those, with their
  acquisitions, sessions and subjects in aligned columns. A modality with no
  scan has its totals only. It is plain ASCII but for the raw names' own
  characters; a character that does not print, such as a tab, is written
  escaped (`\t`), and an empty raw name `(none)`. For example (made-up names):

  ```text
  T1: 4 raw names, 3 cleaned, 1 final; 9 acquisitions, 8 sessions, 6 subjects
    acquisitions  sessions  subjects  final name
                                        cleaned name
                                          raw name
               9         8         6  sag t1 vol
               5         4         4    sag t1 vol
               3         3         3      SAG_T1_VOL
               2         2         2      Sag T1 Vol (1)
               3         3         3    sagittal t1 volume
               3         3         3      SAGITTAL T1 VOLUME
               1         1         1    t1 sag vol
               1         1         1      T1 SAG VOL 2015-03-12
  ```

**The summary's block** (`summary.txt` and the console) counts the names
and names none: per listed modality its distinct raw names (an empty one is
none), cleaned and final names (`(no name)` and `(unreadable)` are none),
then the units with no name and with an unreadable sidecar when there are
any, after the `Scanners` block:

```text
Protocol names, distinct per modality (each raw -> cleaned -> final in data/protocol_names.txt)
  T1              52 raw names, 40 cleaned, 18 final; 6 acquisitions with no name
  FLAIR           31 raw names, 27 cleaned, 11 final
```

With `--no-data` the heading ends at `per modality`; on a dry run, which reads
no name, it reads `Protocol names: not read (dry run)`.

**What is shared.** The names are free text typed at the scanner:

* `plots/protocol_names_<modality>.png` shows every name of the top 20, for
  the team; left out with `--no-data`.
* `plots/deidentified/protocol_names_<modality>.png` and
  `tables/protocol_names_<modality>.csv` are the same figure and table, but a
  final name used by fewer than 5 distinct subjects folds into
  `other (rare names)`, a bar of its own after `other`. The subtitle's last
  line says so: `Names used by fewer than 5 subjects are folded into other (rare names)`.
  `(no name)` and `(unreadable)` hold no scanner text and never fold.
  `criteria.json`'s `protocol_names` records the rule:

  ```json
  {"name_fields": ["SeriesDescription", "ProtocolName"], "top_names": 20,
   "shared_copy_folds_names_used_by_fewer_than": 5}
  ```

* `data/protocol_names.csv` and `data/protocol_names.txt` hold every raw,
  cleaned and final name; `data/` stays the only place raw names are written.
* `summary.txt` and the console name no protocol: their Protocol names block
  counts the names, and the Plots line counts the figures.

#### The protocol check

Since 0.30.0 `summarize` points at the scans whose **TR, TE, inversion time
or flip angle** is the odd one out among the scans of their type, on both data
sets. It only points: nothing is rated, left out or changed, no header or
file is read for it, and `select` reads none of it. The scans are listed in
one sheet, `data/protocol_odd_scans.csv`, for someone to look at.

**What is compared.** The scans the summary counts, of the listed
modalities: on the master data each acquisition's first-echo magnitude volume
and each volume of a derived map or kept role, on a `select` folder each
chosen scan. A **scan type** is a modality and a sequence family, such as
`T1` and `T1_3D_IRGRE` (`scans.csv`'s `role` and `family`): two families
differ by design. Within a type, each of the four settings is looked at
alone, over the scans that record it:

1. **Values within 5% of each other are one value** (5% of the larger). The
   values are sorted, and each joins the one below it when the two are that
   close, so a run of values with no gap is one value, however wide: a TR that
   follows the slice count has no odd one out.
2. **A value is odd** when at most 1 in 20 of the type's scans have it, or
   only one scan has it.
3. **Nothing is odd** in a type with fewer than 10 scans that record the
   setting (`too_few_scans`), or where more than 1 in 5 of them would be odd
   (`no_usual_value`): where every scanner had its own settings, there is no
   usual value to be the odd one out of.

A scan that does not record a setting (some scanners write no inversion
time) is counted as `not_recorded` and is never odd for it.

**The files**, in `data/` (with subject IDs, dates and paths, like the rest
of `data/`; left out with `--no-data`):

| File | One row per | Columns |
|---|---|---|
| `protocol_odd_scans.csv` | Scan with an odd setting, by subject, session and modality (the header alone when there is none) | `subject_id`, `session`, `date`; `modality` and `family` (its scan type); `series_number`; `source` (the NIfTI file, as in `scans.csv`: join on it); `odd_settings` (which of `tr_ms`, `te_ms`, `ti_ms` and `flip_deg` are odd, joined by `;`); then each setting beside its type's usual values: `tr_ms`, `usual_tr_ms`, `te_ms`, `usual_te_ms`, `ti_ms`, `usual_ti_ms`, `flip_deg`, `usual_flip_deg` (the most common first, joined by `;` when the type has two or more usual values; empty when the setting was not compared); `scans_of_type`; `manufacturer`, `model`, `field_t` |
| `protocol_settings.csv` | Scan type, setting and value, by modality, family, setting and value, so the rule can be checked | `modality`, `family`, `setting`; `value` (what most scans of the value have), `lowest` and `highest` (its range, when several values within 5% are one); `scans`, `sessions`, `subjects`; `status`: `usual`, `odd`, `too_few_scans`, `no_usual_value`, or `not_recorded` (the scans without the setting, with an empty `value`) |

**The summary's block** (`summary.txt` and the console) counts and names no
scan: per listed modality its scans and scan types, how many scans have an
odd setting and for which setting, and what was not compared, after the
`Protocol names` block:

```text
Protocol check, scans with an odd TR, TE, TI or flip angle for their scan type (listed in data/protocol_odd_scans.csv)
  T1              812 acquisitions of 3 types; 9 with an odd setting (TR 4, TE 2, TI 5, flip angle 1); not compared: 1
                  type with fewer than 10
  FLAIR           701 acquisitions of 2 types; no odd setting; no usual TE in 1 type
  SWI             none
```

A scan with two odd settings counts once in `9 with an odd setting` and once
under each setting. `not compared` counts the types with fewer than 10
scans, and `no usual` the types where a setting has no usual value. With
`--no-data` or on a dry run the heading ends at `scan type`.

**On a `select` folder** the four settings come from
`selection_volumes.csv`. Without one that matches `selection.csv` the block
reads
`Protocol check: not done (no selection_volumes.csv that matches selection.csv: it holds the settings)`,
and the two files hold their headers only.

`criteria.json`'s `protocol_check` records the rule:

```json
{"settings": ["tr_ms", "te_ms", "ti_ms", "flip_deg"], "scan_type": ["modality", "family"],
 "one_value_within": 0.05, "min_scans": 10, "odd_at_most_one_in": 20, "no_usual_value_above_one_in": 5}
```

**Between one subject's sessions,** `select` writes the same four settings in
`selection.csv`'s `protocol_change` when a modality's selected scan differs
from the one of the subject's previous session (["Scan
selection"](#scan-selection)), by the same 5%.

#### The image check

Since 0.31.0 `summarize` on the master data also looks at the images. It
measures four numbers on each scan, compares each scan with the other scans
of its kind, and writes the unusual ones to `data/flagged_scans.csv`, a sheet
for someone to look through. Nobody rates anything, and nothing has to be set
up.

**A flag is a warning only.** No command reads the sheet: `select` chooses the
same scans, `export` shares the same scans, and `summarize` counts the same
scans whether they are flagged or not. A flagged scan can be perfectly good,
and a scan with a problem can go unflagged.

**Which scans.** Every scan the summary counts of `T1`, `T1_POST`, `T2`,
`FLAIR`, `DWI`, `SWI` and `GRE`, whatever `--modalities` lists: the
first-echo magnitude volume of each acquisition. Phase images, the derived
maps (`QSM`, `ADC`, `EADC`, `SWI_MINIP`), localizers, angiograms and perfusion
scans are not checked. A `select` folder (`--output-root`) is not checked:
its scans were checked in the master data.

**The four numbers,** each from the image alone:

| Number | What it is | A problem looks like |
|---|---|---|
| `snr` | The head's mean signal over the noise of the air around it | low: a noisy image |
| `air_signal_pct` | What the air holds beyond noise, in percent of the head's signal. Ghosts, motion ripples and wrap-around put signal in the air | high; about 0 on a clean image |
| `edge_pct`, `edge_side` | The largest share of an outer face of the image that the head covers, in percent, and that face (`L`, `R`, `A`, `P`, `S`; the face toward the feet is left out, as the neck always crosses it) | high: the head is cut off by the image's edge, or wrapped around it |
| `dark_slice_pct`, `dark_slice` | The darkest slice's mean signal in percent of its darker neighbour's, and that slice, counted from 1 (`volume:slice` in a 4D scan). Every volume of a diffusion scan is read | low: a slice that lost its signal |

The head is every part of the image brighter than a threshold the image
itself gives (Otsu's), found on the image averaged in blocks of about 4 mm;
the air is everything outside the head's filled outline, two blocks away from
it. The noise is the air's median, so a ghost in part of the air does not
count as noise. Slices run along the axis with the largest voxels. An image
whose air the scanner blanked has no `snr`; without an orientation in the
header every face counts and `edge_side` names an axis (`z-`).

**What "unusual" means.** Scans are compared within their **group** only: the
scan type, 2D or 3D, and the field strength, such as `T1 3D 3 T`. In a group
with at least 10 measured scans, a number is flagged when it lies on its bad
side of the group's median by more than 3.5 robust standard deviations of the
group, and by more than the number's least difference:

| Flag | Number | Bad side | Least difference from the group's median |
|---|---|---|---|
| `noise` | `snr` | low | 25% lower |
| `ghosting_or_motion` | `air_signal_pct` | high | 0.3 points higher |
| `head_at_edge` | `edge_pct` | high | 10 points higher |
| `dark_slice` | `dark_slice_pct` | low | 10 points lower |

The robust standard deviation is the median absolute deviation over 0.6745
(the mean absolute deviation times 1.2533 when the median one is 0), and
`snr` is compared on a log scale. The least difference keeps a group whose
scans all agree from flagging a difference nobody would see. A group of
fewer than 10 scans is measured and listed, never flagged. The limits are
fixed and written to `criteria.json`, so the same data gives the same sheet;
they were chosen on computed images, not tuned on a study, so expect to
look at more scans than have a real problem.

**The two files** in `data/` (with subject IDs, dates and NIfTI paths, like
the rest of `data/`):

| File | One row per | Columns |
|---|---|---|
| `flagged_scans.csv` | Flagged scan, by subject, date and path | `subject_id`, `session`, `date`; `scan_type`; `flags` (joined by `;`); `why` (each flag's reason in words, with the scan's number and the group's typical one, such as `signal to noise 12.7 (typical 51.1)`); `most_unusual` (how far the scan is from its group on its worst number; the limit is 3.5, so sort by it to see the most unusual first); `group` and `group_scans`; `source` (the NIfTI file, relative to `Niftis/`) |
| `image_measures.csv` | Scan checked | `subject_id`, `session`, `date`; `scan_type`, `mr_acq`, `field_t`; `group`, `group_scans` (its measured scans) and `compared`; the numbers above; `flags`; `most_unusual`; `not_measured` (why a scan has no numbers: `too_small`, `not_an_intensity_image`, `too_large`, `blank`, `unreadable` or `missing`); `source` |

`summary.txt` and the console have an Image check block after the Protocol
check block, with counts only:

```text
Image check, 6204 scans measured
  flagged         41 scans to look at: noise 9, ghosting or motion 14, head at the image edge 11, dark slice 8; a flag is
                  a warning only: nothing is chosen or left out
  compared        14 groups of scan type, 2D or 3D and field strength; 23 scans in 4 groups of fewer than 10 not compared
  not measured    3 scans: 2 too small, 1 unreadable
  files           the flagged scans in data/flagged_scans.csv, every scan's numbers in data/image_measures.csv
```

**Cost.** The first run reads every checked image: about a third of a second
for a 1 mm 3D scan on a laptop, so about ten minutes for 2,000 scans on one
CPU (longer on a cluster's shared storage: an estimate). `--workers N` reads
N uploads at once (default `min(4, SLURM_CPUS_PER_TASK)`, or 1 outside
Slurm); 4 workers take about a third of the time. A line on stderr every
30 s says how far it is. The numbers are kept in
`Reports/.image_check_cache/`, one small file per upload, so a later run
reads only the scans converted since. The cache holds numbers and NIfTI
paths, no date and no description, and can be deleted at any time. A stop
(Ctrl+C) keeps what was measured.

**Without numpy** the check is skipped, the block says
`Image check: not run (numpy is not installed: install mri-dicom-pipeline[image-check])`,
and the two files have their header only. numpy comes with the `plots` extra,
so a summary with plots has it. `--no-image-check` skips the check the same
way, and a dry run reads no image.

#### The files

In `summary/<date_time>/`:

| File | Content |
|---|---|
| `summary.txt` | The printed summary |
| `criteria.json` | The data set; the options as given (path options only as given or not) and as resolved; on the master data the identity settings; on a `select` folder the SHA-256 of `selection.csv`, whether `selection_volumes.csv` was read and matched, the run record's scope and profile hash, and the warnings; the criteria; whether plots were drawn and with which matplotlib, and which `data/` files were written; the protocol names' rule (0.28.0) and the protocol check's (0.30.0); the image check's limits and whether it ran (0.31.0) |
| `tables/*.csv` | One table per plot, with exactly the numbers the plot draws; written also with `--no-plots` or without matplotlib (below) |
| `plots/*.png` | The plots but the timelines, for the team; each copied into `plots/deidentified/`, but the protocol names |
| `plots/protocol_names_<modality>.png` | Each listed modality's protocol names (0.28.0), every name of the top 20 shown; `plots/deidentified/` holds its copy with the names of fewer than 5 subjects folded, drawn again; left out of `plots/` with `--no-data` |
| `plots/timelines.pdf`, `plots/timelines_p1.png`, `plots/timelines_modalities.pdf`, `plots/timelines_modalities_p1.png`, `plots/timelines_problems.pdf`, `plots/timelines_problems_p1.png`, `plots/timelines_not_processed.pdf`, `plots/timelines_not_processed_p1.png`, `plots/timelines_<key>.pdf`, `plots/timelines_<key>_p1.png` | The subject timelines, the seven-modality timeline, the problem timeline, the not-processed timeline (0.26.0) and each scan set's, each lane labelled with its subject ID, on calendar years (since 0.17.0; in `data/` from 0.12.1 to 0.16.1); left out with `--no-data` |
| `plots/measure_timeline.pdf`, `plots/measure_timeline_p<k>.png` | With `--measure`: the measure timeline, at calendar dates, its rows labelled with the subject IDs (below; since 0.17.0, in `data/` until 0.16.1); left out with `--no-data` |
| `plots/deidentified/` | The copy to share (since 0.17.0): every plot of `plots/` but the measure timeline, the timelines labelled `row N` with x in years since the subject's first session, the protocol names with the rare ones folded (0.28.0), the other plots byte for byte; complete whatever the options |
| `data/*.csv`, `data/protocol_names.txt` | The rows behind the counts, with subject IDs and session dates (below), and with `--measure` the matched tests and every subject's pairs; CSV files since 0.17.0, and since 0.28.0 one text table, `protocol_names.txt`; left out with `--no-data` |

**The tables of 0.16.0's plots** have fixed rows, so a script can read
them whatever the data:

| Table | One row per | Columns |
|---|---|---|
| `pipeline_status.csv` | Cause of the uploads panel, A (15; 0.21.0 adds `held by prepare` and `held by convert`), then category and folder of the ZIPs panel, B (10 by 4), zeros included | `panel` (`uploads` or `zips`), `cause` (the cause or category, as the plot words it), `acts` (`the next run` or `a person`; empty for a ZIP), `folder` (`HELD_FOR_REVIEW`, `CORRUPTED_FILE`, `Uploads` or `elsewhere`; empty for an upload), `count` |
| `date_gaps.csv` | Bin and part of the left panel, A (6 by 2), then bin of the right panel, B (6, then the two bars past them) | `panel` (`left` or `right`, as before 0.24.0), `bin`, `part` (`prepared` or `held`), `count` |
| `select_outcomes.csv` | Modality and outcome, every outcome, zeros included | `modality`, `outcome`, `sessions`, `percent` (of the evaluated sessions) |

**The data files** in `data/` hold the rows behind every count, so that
further analyses and plots need no new run. Unlike the rest of the folder,
they hold subject IDs, upload labels, session dates and NIfTI paths, as
`select`'s reports do, and (0.28.0) the scanner's protocol names: share
`summary.txt`, `tables/` and `plots/deidentified/`, not `data/` or `plots/`.
They come from what `summarize` has already read: no header is read for them,
and `protocol_names.csv` comes from the scans' sidecars ("The protocol
names").

* **They join `select`'s reports.** A column that holds a fact `selection.csv`
  or `selection_volumes.csv` also holds has the same name and format there:
  join sessions on `subject_id` and `session`, and scans on `source`.
* **Every number of the summary follows from them:** the sessions, subjects,
  modalities, quality bins, scanners and scan sets from `sessions.csv` and
  `subjects.csv`, the protocols from the counted rows of `scans.csv`, a
  `select` folder's availability from the `outcome_<modality>` columns of
  its counted sessions, and the criteria from the columns they add.
* **With `--sessions-from` or `--sessions-to`,** the master's session, scan and
  subject files hold the sessions inside the dates, and `pipeline_uploads.csv`
  keeps every upload and marks the others in `outside_dates`. A `select`
  folder's `sessions.csv` keeps every session and marks the others in `counted`.
* **Rows are in a fixed order** (subject, session, then upload and series
  number, or modality in a `select` folder), so the same input gives the same
  bytes.

| File | One row per | Columns |
|---|---|---|
| `pipeline_uploads.csv` | Upload in the pipeline state, described or not (master data only) | `subject_id`; `upload` (its label, such as `20160415_2`); `date` (`YYYY-MM-DD`); `prepared` (its status in the state: `ready` once prepared); `conversion` (for a ready upload: `converted`, `partial`, `failed`, `not converted` or `output modified`) and `accepted_partial`; `described`; `reason`, when it is not described, in the summary's terms (`not_converted`, `output_modified`, `needs_conversion`, `extraction_invalid`, `recovery_open`, `held by prepare`, `held by convert`, `accepted_partial`, `metadata_read_failed`, `undated`), or `other_upload_not_ready` when it is ready but another upload of its session is not, or `not_identified` when the state gives it no subject ID or no label, so it belongs to no session; `outside_dates` |
| `sessions.csv` | Described session (master data), or session of `selection.csv` | `subject_id`; `session` (as `select` names the session: its date, which same-day uploads share); `date` (`YYYY-MM-DD`); `uploads` (the labels of its uploads, `select`'s `sessions` column); on a `select` folder `counted` (inside the dates and evaluated by `select`); `session_number` (1 for the subject's first session in scope) and `days_since_first`; `year`; `scanner`, `field_t` and `manufacturer` (the most common among its series, or chosen scans); `modalities`; for each modality `n_<modality>` (its units, as the summary counts them: acquisitions, volumes for the derived maps and kept roles, or chosen scans) and `quality_<modality>` (their best bin; empty when the session has none); on a `select` folder `outcome_<modality>` (`select`'s outcome; empty when `select` did not list it); per scan set `set_3d_t1`, `set_3d_t1_flair`, `set_3d_t1_flair_t2`, `set_3d_t1_flair_swi`, `set_3d_t1_flair_dwi`, `set_3d_t1_flair_qsm` and `set_3d_t1_flair_t1_post` (empty for a set a `select` folder can't see); with criteria `status`, `missing` and `in_chain`, and on a `select` folder `review` and `in_chain_after_review` (below). A session that is not counted has no scanner, modalities or units |
| `scans.csv` | NIfTI volume of a described session (master data), or modality `select` chose or kept, per counted session | `subject_id`, `session`, `date`; `volume_id`, `series_number`, `role`, `family`, `kind`, `part`, `acquisition_id`; `counted` (whether the summary counts it: the first-echo magnitude volume of an acquisition, or a volume of a derived map or kept role; always true in a `select` folder) and `quality` (its bin); `source` (the NIfTI file, relative to `Niftis/`); `select`'s header facts: `image_type`, `mr_acq`, `tr_ms`, `te_ms`, `ti_ms`, `flip_deg`, `orientation`, `grid_mm`, `native_mm`, `gap_mm`, `n_slices`, `n_volumes`, `b_max`, `n_dirs`, `pe_dir`, `contrast_phase`, `contrast_evidence`, `manufacturer`, `model`, `field_t`, `software`; on a `select` folder `outcome`, `decided_by`, `reasons` and `candidate_id`. In a `select` folder the volume columns (`volume_id` to `acquisition_id`, `image_type`, `tr_ms`, `te_ms`, `ti_ms`, `flip_deg`, `grid_mm`, `gap_mm`, `n_slices`, `n_volumes`, `pe_dir`) come from `selection_volumes.csv`, and are empty without it, or for a `kept_all` modality, whose volumes are in `selection_volumes.csv` with fate `kept`. No series description |
| `subjects.csv` | Subject in scope | `row` (each lane's `row N` in `plots/deidentified/timelines.pdf`, the seven-modality timeline and the scan sets' timelines), `subject_id`, `sessions` (counted), `first_session`, `last_session`, `span_days`, `span_years`; per scan set (seven) `<set>_sessions` and `<set>_span_days` (from its first session with the set to its last; empty without one, or for a set a `select` folder can't see); on a `select` folder `sessions_not_ready` and `sessions_excluded`; with criteria the subject's result (below) |
| `shared_sittings.csv` | Pair of uploads under different subjects with one sitting key (master data only, 0.21.0; the header alone when there is none) | `sitting` (a number for each shared key, from 1; the key itself is not written), `subject_id`, `upload`, `other_subject_id`, `other_upload` |
| `listed_sessions.csv` | Session of the reference CSV inside the dates (master data only, 0.26.0; the header alone when the reference CSV is missing or unreadable), by subject and date | `subject_id`, `date` (`YYYY-MM-DD`), `status` (`processed`, `uploaded_not_processed` or `not_uploaded`), `cause` (for `uploaded_not_processed`, the cause of each stuck upload of the date, as `pipeline_status` words it, such as `conversion failed` or `damaged or cut short`, joined by `; `; else empty) |
| `flagged_scans.csv`, `image_measures.csv` | Flagged scan, and scan checked (master data only, 0.31.0; the header alone when the image check did not run) | See "The image check" above |
| `protocol_names.csv` | Listed modality and raw protocol name (0.28.0, both data sets; the header alone on a `select` folder with no session folder), by modality, final name, cleaned name and raw name | `modality`; `raw_name` (the sidecar's `SeriesDescription`, else its `ProtocolName`; empty for `(no name)` and `(unreadable)`); `cleaned_name`; `final_name` (the name the figures and `tables/` count); `acquisitions` (its units, as the summary counts them; chosen scans on a `select` folder); `sessions` and `subjects` (each counted once) |
| `protocol_names.txt` | Not a CSV file: the same names as a text table to read (0.28.0, both data sets; "The protocol names" above) | Per listed modality its totals, then each final name, its cleaned names and their raw names, indented, each with its acquisitions, sessions and subjects; on a `select` folder with no session folder, why no name was read |
| `protocol_settings.csv`, `protocol_odd_scans.csv` | Scan type, setting and value; scan with an odd setting (0.30.0, both data sets; their headers alone on a `select` folder without the volume facts) | ["The protocol check"](#the-protocol-check) above |
| `qualifying_subjects.csv` | Subject who qualifies now (with criteria only) | One column, the one `select --publish --subjects` reads: the run record's `--subject-column` in a `select` folder, else `subject_id` |

`subjects.csv`'s `row` is the label of each lane in
`plots/deidentified/timelines.pdf`, the seven-modality timeline and the scan
sets' timelines only: their copies in `plots/` and the measure timeline
label their lanes and rows with the subject ID. `measure_subjects.csv` has a
`row` of its own, its timeline's order (below). Join the two files on
`subject_id`. From 0.12.1 to 0.16.1 `data/` also held the timelines labelled
by subject ID; since 0.17.0 they are in `plots/`.

#### Criteria across sessions

`select` decides each session on its own. The criteria look across a
subject's sessions: how many subjects have two 3D T1 sessions about a year
apart, how many have scans five years apart. Any of these options turns
them on:

| Option | Meaning |
|---|---|
| `--require LIST` | The modalities a qualifying session needs, by folder name in any letter case, for example `T1,FLAIR`. Default: none on the master data; on a `select` folder, the modalities `select` listed |
| `--min-sessions N` | Qualifying sessions a subject needs in one chain; 1 when only other criteria are given |
| `--min-interval D`, `--max-interval D` | The shortest and longest gap between consecutive sessions of the chain; both optional and inclusive |
| `--min-span D` | The shortest time from the chain's first session to its last |

**Durations** are a number and a unit: `400d`, `6w`, `9m`, `1y`, `1.5y`. A
month is 30.4375 days and a year 365.25 days. Gaps are whole days between the
session dates, and a duration becomes whole days by rounding down for
`--min-interval` and `--min-span` and up for `--max-interval`: `9m` to `15m`
allows 273 to 457 days, and the same date a year later is exactly `1y` away
(365 or 366 days) whether or not a 29 February falls between.

**Definitions.**

* **A qualifying session,** on the master data, has an acquisition (or for a
  map or kept role, a volume) of every required modality, of any quality.
  On a `select` folder, it has every required modality `selected`,
  `selected_fallback` or `kept_all`. With nothing required, every counted
  session qualifies unless it is pending.
* **A pending session** (a `select` folder only) could qualify once reviewed:
  each required modality is present or `review_required`, at least one is
  `review_required`. A session whose scanner `select` could not check
  (`field_strength_unknown`, `manufacturer_unknown`) is pending too.
* On a `select` folder, `source_not_ready` sessions (`not_ready`) and
  `session_excluded` sessions (`excluded`) never qualify, and are counted on
  their own. Sessions outside `--sessions-from`/`--sessions-to`
  (`outside_dates`) are left out of every count, and so is a subject with no
  session inside the dates.
* **A chain** is a subject's qualifying sessions in date order, skipping any:
  each gap between consecutive sessions of the chain is within the interval
  options, and it has at least `--min-sessions` sessions and spans at least
  `--min-span`. The search is exact. Of the chains that qualify, the one
  reported has the most sessions, then the longest span, then the earliest
  first session (then the earliest second session, and so on).
* **Could qualify after review** (a `select` folder only) runs the same test
  with the pending sessions counted. It is an upper bound: a reviewer can
  answer `none`, and a scanner check can end in exclusion. The summary says
  "up to N", and the `qualifies_after_review` column means "at most". The
  master data has nothing pending, so nothing there says "after review".

**What the criteria add.**

* **The result,** the summary's last block: the sessions by status
  (`qualifying`, `not qualifying`, and on a `select` folder `pending
  review`, `not ready` and `excluded`), the subjects with a qualifying session
  and those who qualify now (and up to how many could after review), why the
  others don't (`too few sessions`, `intervals`, `span`, `no qualifying
  session`), and the chain spans, in the follow-up bins (`1 session`, then
  one-year bins to `10+ y`). On the master data, when it is not 0, a
  `once fixed` line (0.16.0) after the subjects:
  `once fixed      up to 3 more subjects, if every problem session qualified`
  (see "What holds the data back" above).
* **Eight plots:**
  * `overview`: every subject in scope as a thin row, grouped by result;
  * `funnel`: the subjects left after each criterion that was set, ending
    with those who qualify now, and on a `select` folder up to how many could
    after review;
  * `sensitivity`: how many subjects qualify as the minimum span grows, for
    `--min-sessions` N, N+1 and N+2, with a marker at the given `--min-span`.
    The span grows in steps of a quarter year and stops one step after every
    line reaches 0, or at the marker if that is later;
  * `qualifying_gaps`: the gaps between consecutive qualifying sessions, in
    1-month bars on an axis in years, with the interval window shaded and the
    share of gaps inside it;
  * `chain_modality_combinations`, `chain_quality`,
    `chain_protocols` and `chain_scanners_by_year`: the study plots over the
    chain sessions of the subjects who qualify now.

  `timelines.pdf` gains the chains: a thick line for the qualifying chain,
  a dotted one for the chain after review (a `select` folder only) and a
  thin one for the follow-up. The subtitles of the eight plots and of
  `timelines.pdf` state the criteria. The seven-modality timeline and the
  scan sets' timelines show no chain and no group, and their subtitles name
  no criteria. When nobody
  qualifies, the chain plots are skipped with the reason.
* **In `data/`:** `sessions.csv` gains `status` (`qualifying`,
  `not_qualifying`, and on a `select` folder `pending`, `not_ready`,
  `excluded` or `outside_dates`), `missing` (required modalities it lacks:
  on a `select` folder, `missing` or `no_eligible_candidate`), `in_chain`,
  and on a `select` folder `review` (required and `review_required`) and
  `in_chain_after_review`. `subjects.csv` gains `sessions_qualifying`,
  `qualifies`, `chain` (its sessions), `chain_sessions`, `chain_span_days`,
  `chain_span_years` and `reason` when it does not qualify:
  `no_qualifying_session`, `too_few_sessions`, `intervals` (no chain of enough
  sessions keeps every gap in range) or `span`; and on a `select` folder
  `sessions_pending`, `qualifies_after_review` and `chain_after_review`.
  `qualifying_subjects.csv` lists the subjects who qualify now.

#### Publishing the qualifying subjects

With criteria, the summary's last line is the `select --publish` command for
the subjects who qualify now:

```bash
mri-dicom-pipeline select --output-root /data/explore_t1_3d --modalities T1 --3d-only --max-voxel-mm 1.2
mri-dicom-pipeline summarize --output-root /data/explore_t1_3d --min-sessions 2 --min-interval 9m --max-interval 15m
# satisfied? publish those subjects:
mri-dicom-pipeline select --publish --output-root /data/final --modalities T1 --3d-only --max-voxel-mm 1.2 \
    --complete-only --subjects /data/explore_t1_3d/summary/<date_time>/data/qualifying_subjects.csv
```

* **On a `select` folder,** the command repeats every option of the recorded
  run that affects a decision (`--modalities`, the requirements, the scanner
  filters, `--profile`, `--overrides`, `--subject-column`, `--bids`), with
  `NEW_ROOT` and `OUTPUT_ROOT` standing for the folders, so the published
  decisions are the ones counted.
* **On the master data,** the counts are of acquisitions, so the line asks
  for your `select` options and says that `select` still chooses each scan:
  run `summarize --output-root` on that `select`'s folder to count what it
  would publish.
* `Nothing to publish: no subject qualifies now.` when nobody does, and a
  line naming `--no-data` when the subject list was left out; a dry run
  prints none.

**Publishing with `--subjects` publishes every qualifying session of those
subjects, not only the sessions of the chain.** Add `--complete-only` (the
printed command does when the required modalities are `select`'s list) to
leave out their sessions that lack a listed modality.

#### Lock, writes and cost

**The master data.** `summarize` takes `select`'s lock on `DicomExtracted/`,
`Niftis/` and `Reports/`, so it is refused (exit 2, naming the holder) while
`prepare`, `convert` or `select` runs. It writes header cache entries, the
image check's cache entries (0.31.0), one
`run_history.csv` row (stage `summarize`) and its new folder, and nothing
else: no log, no state, no `Selected/` file. The first run on a cold cache
reads every converted upload's DICOM headers, about as long as a first
`select`: about 2 hours for 700 uploads on one CPU. With a warm cache, after
`select` or an earlier `summarize`, it takes under a minute, and reads only
the uploads converted since. Since 0.28.0 it also reads the sidecar of each
scan it counts, for its protocol name: about a second for 17,000 sidecars on
a laptop, and under a minute expected on a cluster. Since 0.31.0 it also
reads the image of each scan it checks, once: about ten minutes for 2,000
scans on one CPU, kept in `Reports/.image_check_cache/` ("The image check";
`--no-image-check` skips it). The identity step uses the
built-in profile. A
project profile that changes `min_tensor_directions` can make `select` name a
DWI family differently from `summarize`; the contrast phase never depends on
a profile.

**A `select` folder.** `summarize --output-root` is read-only toward the
project. It reads `selection.csv`, `selection_run.json` and
`selection_volumes.csv`, since 0.28.0 the session folders' manifests and the
chosen scans' sidecars, and for the warnings only `run_history.csv` and the
overrides file; it opens no image and no pipeline state, takes no lock,
writes no log and no history row, and writes nothing outside its new folder.
So it never blocks a `select` run on the same folder, and a `select` run
never sees its folder: `select` replaces its reports whole, and if one
replaces `selection.csv` while `summarize` reads it, `summarize` stops with
exit 2 and writes nothing ("selection.csv changed while summarize read it").
`.bidsignore` lists `summary/`, so a BIDS root summarized in place stays
valid. It finishes in seconds on thousands of sessions.

Both exit 0 when they wrote their folder, however many sessions they could not
describe or how few subjects qualify; 2 when they refused (no pipeline state
in the report root, the lock, a missing or malformed `selection.csv` (errors
name a row and a column, never a value), a session that is not a `YYYYMMDD`
date, a bad option value, a required modality that `select` did not list);
and 130 or 143 when stopped (the cache keeps what was read).

#### Matching an outside measure

`--measure` matches an outside test to the sessions: any measure with a
subject, a date and a value, such as a cognitive score (for example the
SDMT), a disability scale or a blood test. It answers: how many subjects
have two MRI sessions with the scans an analysis needs, and a test near the
later one?

```bash
mri-dicom-pipeline summarize --measure /path/to/tests.csv \
    --measure-subject-column "Subject ID" --measure-date-column "Test Date" \
    --measure-column "SDMT Result" --measure-name SDMT
```

Without `--measure`, `summarize` writes what it wrote before, file for file.

On a `select` folder (`--output-root`), the sessions are its counted sessions and
a set is the chosen scans: a chosen 3D T1, and a chosen FLAIR and SWI. A set
with a modality `select` did not list is left out, with a line in the
measure's block, when `--measure-sets` is left at its default, and refused
when `--measure-sets` names it. The file's subjects are checked against the
subject IDs of `selection.csv`.

| Option | Default | Meaning |
|---|---|---|
| `--measure CSV` | none | The file of tests; turns the matching on |
| `--measure-column COL` | required | The column that holds the test's value |
| `--measure-subject-column COL` | `subject_id` | The subject ID column |
| `--measure-date-column COL` | `date` | The test date column |
| `--measure-date-order mdy\|dmy` | none | How to read a date written with the day and month: month first or day first (below) |
| `--measure-name NAME` | the value column's name | The test's name in the summary and the plots; plain ASCII, at most 40 characters |
| `--measure-windows DAYS` | `90,180` | How close a test must be to a session, in whole days, at most 4. The first is the main window: the span panel, the timeline's pairs and its groups use it |
| `--measure-side either\|before\|after` | `either` | `before`: the test on or before the session; `after`: on or after it |
| `--measure-min-years YEARS` | `3,5` | The minimum spans of the spans plot, at most 4; decimals are allowed, and `0` is any span |
| `--measure-sets LIST` | all seven | The scan sets, by key: `t1`, `t1_flair`, `t1_flair_t2`, `t1_flair_swi`, `t1_flair_dwi`, `t1_flair_qsm`, `t1_flair_t1post` (see the scan sets above) |

**The file.**

* **Format:** a CSV with a header row, saved as UTF-8 (with or without a
  byte order mark) or as Windows-1252 (Excel's plain "CSV"). Cells are
  separated by commas or, as Excel saves them in some locales, by
  semicolons. Excel's "Unicode Text" (UTF-16) is refused: save the sheet as
  CSV.
* **Columns** are found by their exact name, letter case included.
* **Subjects:** a cell matches a described subject when the two IDs are
  equal as text, or both are numbers and exactly equal (0.25.0: however long), so an ID that Excel stripped
  of its leading zeros still matches. A cell that matches two subjects of
  the pipeline is refused.
* **Dates:** `YYYY-MM-DD`, `YYYYMMDD`, or the year first with `/` or `.`
  (`YYYY/MM/DD`).
  * A date written with the day and month (`M/D/YYYY` or `D/M/YYYY`, as
    Excel saves dates in many locales) is read only with
    `--measure-date-order mdy` (month first) or `dmy` (day first): nothing
    is guessed. Without the option, such a date stops the run.
  * With the option, a date that is a real date only the other way round
    (under `mdy`, a first part over 12) stops it too.
  * No check can tell the order when every day is 12 or less: check one row
    of your file.
* **Tests:** a row is a test when it has a subject ID, a readable date and
  a value. The other rows are counted:
  * a blank value;
  * no subject ID;
  * an unreadable date: blank, a 2-digit year, a time after the date, a date
    that doesn't exist.

  The same subject on the same date more than once is one test, the first
  row in the file's order; the others are counted as duplicates, with how
  many of them have a different value. The value is kept as text: nothing
  is computed from it.
* **Every problem stops the run before any header is read** (exit 2): an
  option, a missing file or column, the encoding, the dates. The message
  names the column, and never a cell, the file's name or its path. A typo
  costs seconds, not the hours a first run spends reading headers.

**The rule**, for each scan set and window:

* **The scan sets** are the seven of the scan-set blocks above: a session has
  `3D T1` when it has a 3D acquisition of the pre-contrast T1, with or
  without a size, and the others as described there. They don't nest: a
  subject can qualify with `3D T1 + FLAIR + SWI` and not with
  `3D T1 + FLAIR + T2`. One who qualifies with a set that adds a modality
  qualifies with `3D T1 + FLAIR` too.
* **Near:** a test is near a session when it is within the window, before or
  after the session (`--measure-side either`), on or before it (`before`), or
  on or after it (`after`).
* **The later session** is the subject's latest session with the set that has a
  test near it. Its paired test is the nearest such test; of two equally
  near, the earlier.
* **The earlier session** is the subject's first session with the set. It needs
  no test.
* **The subject qualifies** when the later session comes after the earlier
  one. With a minimum span of N years, it must come at least
  floor(N × 365.25) days after, as the span bins count: 3 years is 1095
  days and 5 years 1826.
* **`--sessions-from` and `--sessions-to`** limit the sessions, not the tests: a
  test just past the window can pair with the last session inside it.

**The summary** gains a block for the measure after the scan-set blocks:
the rows read and how each was counted, the subjects matched and unmatched,
the described subjects with no test, the rule and the windows. Then one
block per set: the funnel, the spans at the main window, the windows and the
minimum spans. It holds counts only, under `--measure-name`. The spans line
counts "at least", as the span panel below (since 0.17.0), for example
`span at 90 d    any: 52, 1+ y: 50, 2+ y: 41, 5+ y: 23`; until 0.16.1 it
gave the bins, `<1 y`, `1-2 y`, `2-5 y` and `5+ y`.

**More plots**, in `plots/` with one table each in `tables/`:

* `measure_pairs_<key>`, one per set, in the set's colour, three panels,
  lettered A, B and C. Since 0.26.0 the subtitle has a lead line and a line
  per panel; with `--measure-name SDMT` and a main window of 90 days:

  ```
  Two MRI sessions with the scan set: the later session requires a test within the time window
  A: every subject, then those with 1+ to 5+ sessions with the scans; no test is needed
  B: subjects whose later session has an SDMT test within 90 days, by the years between the two sessions
  C: the same pairs at each test window, at any time span; 90 days, the main window, is shaded and equals B's "any"
  ```

  With `--measure-side before` or `after`, B reads `... within 90 days, on or
  before it, by ...` (or `on or after it`). The summary's rule keeps its
  words, and `measure_spans_<N>y` keeps its subtitle. The panels:
  * the funnel, "Subjects by sessions with the scans": all subjects, then
    those with `1+ sessions w/ scan set` up to `5+ sessions w/ scan set`; no
    test (0.13.0: the windows panel has every window);
  * "Years apart, at 90 d" (the main window): the span from the earlier
    session to the later one, counted "at least", as the funnel beside it
    counts: `any` (every subject with a pair at the main window, the windows
    panel's main bar), `1+ y`, `2+ y` and `5+ y` (a span of 365, 730 or 1826
    days or more). A set inside another (3D T1 + FLAIR inside 3D T1, each
    set that adds a modality inside 3D T1 + FLAIR) never has a higher bar.
    Until 0.16.1 the bars were bins (under 1, 1-2, 2-5 and 5+ years), each
    subject in one, so a subject whose first session with 3D T1 lacked FLAIR
    could move down a bin with 3D T1 + FLAIR, and the panel's title wrapped;
  * those who qualify at 30, 60, 90, 180 and 365 days and at every given
    window, the main window shaded and labelled `main`.
* `measure_spans_<N>y`, one per minimum span (`measure_spans_3y`,
  `measure_spans_5y`): first, two sessions with the set at least the span
  apart, with no test needed; then those who also qualify at each window;
  the sets side by side in each step.

They are skipped, with the reason in the `Plots:` line, when no subject has
a test or no subject has two sessions with a set.

**In `data/`**, which already holds subject IDs, the measure adds:

* `measure_tests.csv`: one row per row of the file, in its order.
  * Every row has `file_row`, the row's number as a spreadsheet shows it
    (the header is row 1); `counted`; `reason` (`blank_value`,
    `no_subject_id`, `unreadable_date` or `duplicate`; empty for a test);
    and `matched`.
  * A row of a matched subject also has `subject_id` (the cell),
    `matched_subject` (the ID as the pipeline writes it), `date` (as
    written), `test_date` (`YYYY-MM-DD`) and `value`. For a test it has, per
    set and window, the nearest session with the set that the test is near
    (`<set>_w<days>_session`) and the gap in days (`<set>_w<days>_gap_days`,
    negative when the test came first).
  * A row whose subject matches no described subject keeps only `file_row`,
    `counted`, `reason` and `matched` (`false`): the summary is not about
    that person, so none of their data is copied. To see why a row didn't
    match, find its `file_row` in your own file.
* `measure_subjects.csv`: one row per described subject, in the timeline's
  order.
  * `row` (the subject's row of the timeline, from the top; `subjects.csv`'s
    `row` numbers the lanes of `plots/timelines.pdf`, in their own order),
    `subject_id`, `group` (the first
    set the subject qualifies with at the main window, in the order
    `t1_flair`, `t1`, then the other given sets; or `none`), `sessions` and
    `tests`.
  * Per set: `<set>_sessions`, `<set>_first_session` (the earlier session of every
    pair), `<set>_last_session` and `<set>_first_to_last_days`.
  * Per set and window: `<set>_w<days>_later_session`, `_span_days`,
    `_test_date`, `_gap_days`, `_value` and `_test_near_earlier` (whether
    the earlier session has a test near it too); empty when the subject
    doesn't qualify.
  * One `true`/`false` flag per bar: `<set>_sessions_1plus` to
    `<set>_sessions_5plus`; `<set>_w<days>` for every window of the
    sensitivity panel; `<set>_span_any`, `_span_1y_plus`, `_span_2y_plus`
    and `_span_5y_plus` (since 0.17.0, "at least"; until 0.16.1
    `_span_under_1y`, `_span_1_2y`, `_span_2_5y` and `_span_5y_plus`, the
    bins); `<set>_ge<years>y` (the first bar of each spans
    figure) and `<set>_ge<years>y_w<days>`. Every bar of the measure's
    figures is the sum of a flag column, apart from the funnel's first,
    which is the number of rows.

**In `plots/`** (since 0.17.0; in `data/` until 0.16.1), beside the
timelines labelled by subject ID, the measure adds the measure timeline:
`measure_timeline_p1.png` (one per page) and `measure_timeline.pdf` (every
page). It has no copy in `plots/deidentified/`.
  * **Rows:** one per described subject, up to 150 a page, labelled with
    the subject ID, in the order of `measure_subjects.csv`'s `row`; the left
    margin grows to fit the longest ID, the same on every page. They are
    grouped by `group`, then by first session. Every set that adds a modality is inside
    `3D T1 + FLAIR`, so with it given the groups are `3D T1 + FLAIR`,
    `3D T1` and no set; a row's label names the other sets the subject also
    qualifies with (`+T2 +SWI`; up to five, `+T2 +SWI +DWI +QSM +T1_POST`,
    for which the rows narrow so the label fits). With neither `3D T1` nor
    `3D T1 + FLAIR` in `--measure-sets`, a group is named after a set that
    adds a modality (`3D T1 + FLAIR + T1_POST, 37 subjects`); when that name
    would run off the page, the groups' brackets and names move left, the
    rows narrowing with them, so it ends inside the page (since 0.16.1).
  * **Marks:** each session is a circle in the colour of the first set, in the
    group order, that it has, or a hollow grey circle when it has a T1 or a
    FLAIR but no given set; a session with neither is not drawn. The legend
    shows only the marks that can appear. Each test is an open diamond. For
    a qualifying subject, a line joins the earlier and the later session of
    its group's set, and the paired test is filled.
  * **Dates:** it shows each subject's sessions and tests at their calendar
    dates and no measure value, so it stays with the project like `data/`.
    It is drawn only without `--no-data`, and only with the `plots` extra
    and without `--no-plots`; skipped, with its reason in the `Plots:` line,
    when no subject has a test.

The `Plots:` line then gives its pages, for example
`Plots: 31 written in plots/ (subject IDs and session dates; timelines: 8 PDFs, 30 pages; measure timeline: 1 page), 29 in plots/deidentified/ to share, with their tables in tables/`,
and the `Data:` line reads, for example,
`Data: 12 files in data/ (subject IDs, dates and measure values; share summary.txt, tables/ and plots/deidentified/ only)`.

**`criteria.json`** records the measure options as given and as resolved,
the column names, and the file's SHA-256, encoding, separator and counts:
never its name or its path.

## Privacy

The outputs carry identifiers and dates through these channels, and the
pipeline does not de-identify any of them. The one way it writes a copy meant
to leave the project is `export` ([Exporting a copy to share](#exporting-a-copy-to-share)),
which writes new tables and clears the NIfTI header text; what it may give
away is for your IRB or privacy office to decide.

* file and folder names (subject ID and session date);
* the paths of upload ZIPs below `Uploads/`, `HELD_FOR_REVIEW/`,
  `CORRUPTED_FILE/` and `DUPLICATES/`, including the names of the folders they were uploaded in, in `Reports/renamed_uploads.csv`,
  `Reports/.naming_cache.json`, `issues.csv`, the state files and the logs;
  and, with each set-aside ZIP's subject ID, upload folder, original name,
  date and time and reason, in the set-aside folders' CSVs
  (`held_for_review.csv`, `corrupted_file.csv`, `duplicates.csv`) and in
  `Reports/.set_aside_record.json` and its backup beside it,
  `Reports/.set_aside_record.json.bak`.
  `corrupted_file.csv`, the record and its backup also hold any exam dates
  recovered from damaged ZIPs. The date recovery log line gives counts only.
  `Reports/.naming_cache.json` also holds the log rows of renames in
  progress (subject ID, session, old and new path) until they are written
  to `renamed_uploads.csv`;
* JSON sidecars in `Niftis/Subjects/` and in the `select` output root,
  and both `sessions_scan_info.csv` files. The owner's decision of
  2026-12-15 includes series descriptions, protocol names, study
  descriptions and procedure step descriptions. These fields can contain
  names. Keep the files private. `export` leaves all four fields out;
* the header cache, `Reports/.selection_cache/`: the sitting key is a hash
  of StudyDate and StudyTime that can be reversed by trying every date and
  second, so the cache holds them in that form;
* `select`'s reports beside its output (`selection.csv`,
  `selection_volumes.csv` and, since 0.21.0, `not_current.csv`), which hold
  subject IDs and visit dates;
* NIfTI header text, which dcm2niix fills with fields such as
  `TE=…;Time=…` (the time of day), and NIfTI header extensions (the tested
  dcm2niix versions write none);
* the original DICOM bytes in `DicomExtracted/` and in the canonical ZIPs;
* image pixels: a screenshot, secondary capture or scanned document can show
  a name, an ID or a date. Those that their headers mark stay out of a BIDS
  root and of every `export` since 0.32.0 (captures stored as MR images since
  0.33.2), and `export` lists other images with a sign of a capture, to be
  looked at (0.33.3, more signs since 0.33.4)
  ([No screenshots in a BIDS root](#no-screenshots-in-a-bids-root)). They
  stay in `DicomExtracted/`, in `Niftis/` and, when selected, in the default
  layout's folders. No pixel is read, so one that no header marks is not
  found;
* dcm2niix's own sidecars in the working files kept after a failed, partial
  or interrupted conversion (`.work/convert_*/raw/*.json`), which carry the
  fields dcm2niix extracts, such as institution, station, device serial
  number, protocol and descriptions, when the DICOM headers hold them;
* hashes;
* logs, where converter lines that look identifying are replaced before they
  reach disk. The filter matches line patterns and can miss identifiers.
  `Reports/latest_convert.log` can hold series descriptions and UIDs from
  the converter's own output, marked with `dcm2niix:`;
* the `Name` in a BIDS export's `dataset_description.json`, which is taken
  from the project folder's name. Edit it before sharing the dataset if the
  name identifies anyone; later runs keep the edited file. An `export` copy
  takes its `Name` from `--name` instead, or since 0.27.0 the default
  `MRI <modalities>, collaborator release <N>` (or `public release <N>`),
  which holds no identifier;
* `export`'s private report folders (`Reports/export/<date_time>/`, or under
  `--report-root`), whose `export.log`, `files.csv`, `not_current.csv`,
  `burned_in.csv`, `omitted.csv`, `defacing.csv`, `options.json` and `leaks.csv` hold study
  codes, visit dates and paths by design, whose `key_pending.csv` holds the
  key of a copy that waits for approval, whose `approval.json` names who
  approved it, whose QC pages (`qc/`) show each visit's faces and name it by
  study code and date, whose contact sheets and flagged pages (`qc/sheets/`,
  `qc/flagged/`, since 0.27.0) show the face region of every released scan by
  export label, and whose `qc/decisions.csv` names who decided; and the `--key`
  file, which maps each new label to its study code, and its marker
  `.<key>.awaiting_qc`, which holds a run ID and a path. Since 0.25.0 all of
  them can be read by their owner only, on Linux and macOS, except that since
  0.27.0 the key, its lock and its marker can be read by the key folder's group
  too (the owner's decision: the key lives in a lab folder). Keep them with the
  study's private files; the copy never names them;
* review sheets (`Reports/review/`, or the `--review-root` folder), whose
  pages show subject IDs, dates, series descriptions from the conversion
  sidecars and images to the reviewer. Their `decisions.csv` and `sheet.json`
  hold subject IDs and dates. The `review.log` and console show counts and
  timings. Backups of overrides made by `--apply` keep the original content;
* the `data/` folder of a summary folder (`Reports/summary/<date_time>/data/`,
  or `summary/<date_time>/data/` in a `select` output folder), whose CSV files
  hold subject IDs, upload labels, session dates and NIfTI paths relative to
  `Niftis/` by design, as `select`'s reports do; with criteria,
  `qualifying_subjects.csv` lists subject IDs, and on the master data
  `shared_sittings.csv` (0.21.0) pairs subject IDs and upload labels,
  `listed_sessions.csv` (0.26.0) lists the reference CSV's subject IDs and
  dates, with each session's status, `flagged_scans.csv` and
  `image_measures.csv` (0.31.0) list the scans the image check flagged and
  measured, by subject ID, date and NIfTI path, and on both data sets
  `protocol_names.csv` and `protocol_names.txt` (0.28.0) list the scanner's
  protocol names, raw, cleaned and final, and `protocol_odd_scans.csv`
  (0.30.0) lists the scans with an unusual setting by subject ID, date and
  path. The image check's cache, `Reports/.image_check_cache/`, has a folder
  per subject ID and a file per upload label, with NIfTI paths and numbers.
  The `cohort/<date_time>/`
  folders that 0.9.0 to 0.11.0 wrote hold subject IDs and visit dates in
  their CSVs; delete the ones you no longer need. With
  `summarize --measure`, it also holds the measure's tests (subject IDs,
  dates and values, for the subjects of the summary only). From 0.12.1 to
  0.16.1 it also held the timelines labelled by subject ID and the measure
  timeline; since 0.17.0 they are in `plots/`. `summarize --no-data` leaves
  it out.
* the `plots/` folder of a summary folder (since 0.17.0), apart from its
  `deidentified/`: its timelines label each lane with the subject ID and
  place each session at its date, the not-processed timeline (0.26.0) among
  them, whose lanes are the subjects of the reference CSV with a session not
  processed, at its listed dates; and with `summarize --measure` its measure
  timeline shows each subject's sessions and tests at calendar dates, its rows
  labelled with the IDs (no measure value); and its `protocol_names_<modality>`
  figures (0.28.0) show every protocol name of the top 20. Keep it private,
  like `data/`;
  `plots/deidentified/` is the copy to share. `summarize --no-data` leaves
  these figures out of `plots/`.
* summary folders (`Reports/summary/<date_time>/`, `summary/<date_time>/` in
  a `select` output folder, or the `--summary-root` folder) apart from their
  `data/` and `plots/`, that is `summary.txt`, `criteria.json`, `tables/`
  and `plots/deidentified/`, hold counts only: no subject ID, no session date
  and no path, apart from the `--sessions-from` and `--sessions-to` dates as
  typed, and the data set's name in the Included line (0.24.0): `All data`,
  a `select` folder's name, or `--data-name` as given. Calendar time is the
  year, time across sessions is years since a subject's first session or a
  gap in months, and a timeline lane in
  `plots/deidentified/` is a row number, which `subjects.csv` maps to a
  subject ID; the not-processed timeline's `row N` (0.26.0) is the plot's Nth
  subject by subject ID, among the subjects of `data/listed_sessions.csv`
  with a session not processed. Since 0.28.0 `tables/protocol_names_<modality>.csv`
  and `plots/deidentified/protocol_names_<modality>.png` also hold the final
  protocol names used by 5 or more subjects: free text typed at the scanner,
  its dates and long numbers removed. Read them before sharing.
  Summary folders written before 0.17.0 keep their layout: their
  `plots/` is the copy to share, and their `data/` holds the timelines with
  the IDs.
  `selection_run.json` holds `select`'s options and the names of the files it
  read (relative to the project, or by base name), and no subject ID.

File and folder names inside the ZIPs, which can contain patient names, are
not written to reports, logs or state. `select` copies NIfTI files
unchanged. Selection reports, header caches and pipeline-authored log lines
omit the four free-text fields. Summaries before 0.28.0 held none of them; since
0.28.0 they hold a scan's `SeriesDescription` or `ProtocolName` as its
protocol name only, as above. Selection reports can show terms
drawn from a fixed MRI vocabulary.

## Where to look

No timestamped report folder is created, apart from the review sheets that
`review` writes and the folders `summarize` writes. Both commands print these paths:

| File | Purpose |
|---|---|
| Reports/pipeline.log | Main run summaries, important events and errors; rotates at 10 MB with three backups |
| Reports/latest_prepare.log | Latest preparation details; replaced each invocation |
| Reports/latest_convert.log | Latest conversion details, including filtered converter diagnostics |
| Reports/session_status.csv | All expected sessions plus explicit additional sessions; current prepare/conversion state |
| Reports/issues.csv | Unresolved problems, with subject/session and relevant path |
| Reports/run_history.csv | One row per locked invocation, including terminated and aborted runs |
| Reports/renamed_uploads.csv | Every unnamed upload ZIP that `prepare` named: old and new path, StudyDate, listed date, note |
| Reports/.state | Internal index (`index.json`, `index.json.bak`), result journals and open intents; preserve it |
| Reports/latest_select.log | Latest selection details |
| Selected/selection.csv | One row per session and modality: the selection outcome and why (in the `--output-root` folder) |
| Selected/selection_volumes.csv | One row per converted volume: its role, acquisition, fate and folder |
| Selected/selection_run.json | How the `select` run that wrote `selection.csv` ran: its options, scope and counts, and the SHA-256 of that `selection.csv` (read by `summarize --output-root`) and of the `not_current.csv` it wrote |
| Selected/not_current.csv | The visit folders in the output root that are not in the current selection, with why (0.21.0; a `--publish` run without `--session` writes it); the folders stay |
| Selected/summary/<date_time>/ | A `summarize --output-root` run on that folder: `summary.txt`, `criteria.json`, `tables/`, `plots/` and `data/`; `data/` holds the CSV files with subject IDs and session dates, with criteria `qualifying_subjects.csv`; `plots/` the timelines labelled with the IDs on calendar years; `plots/deidentified/` is the copy to share; the rest holds counts only |
| Reports/summary/<date_time>/ | A `summarize` run on the master data: `summary.txt`, `criteria.json`, `tables/`, `plots/` and `data/`; `data/` holds the CSV files with subject IDs and session dates, with criteria `qualifying_subjects.csv`, and with `--measure` the measure's tests; `plots/` the timelines labelled with the IDs on calendar years, and with `--measure` the measure timeline; `plots/deidentified/` is the copy to share; the rest holds counts only |
| Reports/.selection_cache | Series and volume facts for `select` and `summarize`, including the sitting key |
| Reports/.image_check_cache | The image check's numbers of each scan, by upload (0.31.0); can be deleted at any time |
| Niftis/sessions_scan_info.csv | Combined private inventory of published scans |
| Niftis/Subjects/<ID>/<session>/partial_coverage/<TYPE>/ | Scans that don't cover the whole brain (0.29.0) |
| Niftis/Subjects/<ID>/sessions_scan_info.csv | Private inventory of one subject's published scans |
| Reports/review/<date_time>/ | A review sheet (`review`): a page per open choice, `decisions.csv` to fill in, `sheet.json` for `--apply`, `review.log`; private |

`session_status.csv` columns: `subject_id`, `session`, `prepare_status`
(`awaiting_upload`, `ready`, `held`, `failed`, `interrupted`; a session
whose ZIP has an open `prepare:` issue shows `held`),
`dicom_instances`, `series`, `conversion_status` (`not_converted`,
`converted`, `accepted_partial`, `partial`, `failed`, `interrupted`,
`needs_conversion`, `output_modified`), `converted_volumes`, `archive`,
`nifti_folder`, `required_series`, `converted_series`, `excused_series`,
`missing_series` (semicolon-separated series keys; `converted_series` also
lists converted excused series), `accepted_errors` (what
`--accept-partial` accepted), `last_attempt_status` and
`last_attempt_folder`. A converted session with a non-empty
`last_attempt_status` kept its complete folder after a failed reconversion.
`needs_conversion` means the extraction changed after the session was
converted (for example after `prepare --force-reextract`); a plain `convert`
leaves it as it is, and `convert --force-reconvert --session SUBJECT/SESSION`
converts it again.

`run_history.csv` columns: `run_id`, `stage` (`prepare`, `convert`, `select`
or `summarize`), `outcome` (`ok`, `issues`,
`interrupted`, `terminated`, `aborted`), `seconds`, `completed`, `cached`,
`duplicate`, `failed`, `held`, `unresolved`, `reconciled` (operations left
open by a crash and resolved at startup) and `notes`.

Start with pipeline.log, then issues.csv. Header-date mismatches and missing
canonical ZIPs do not block conversion. Other unresolved problems produce exit
status 2, whichever stage they belong to: a held ZIP keeps every `convert`
run's exit status at 2 until it is resolved. Right after its `END` line, each
run that is not a dry run logs which stage the unresolved problems belong to,
for example `Unresolved issues by stage: prepare 22, convert 3`, or `none`.
Success is 0; SIGTERM returns 143 and Ctrl+C returns 130. A report
file held open by another program (for example Excel on Windows) does not stop
a run; it is rewritten at the next report write. `--dry-run` writes no project
data or logs and performs no conversion; it hashes files only when combined
with `--audit`. Normal report refreshes use cached metadata; they do not
reopen all scans.

For what each scan type is (T1, FLAIR, DWI and its maps, SWI, QSM and the
rest), what it shows, and how the pipeline labels and publishes it, see
[MRI protocols](mri-protocols.md).

## Development and validation

```bash
python -m pip install -e ".[test,acceptance]"
python -m pip install build
python -m pytest
python -m build
```

Tests create synthetic DICOM archives and a simulated converter. They cover
crash injection at every publication step, stop signals, locks, preparation
holds, series coverage, configurable CSV schemas, command entry points,
metadata, and a 1,000-session cache regression that forbids archive hashing,
DICOM header reads, and converter calls on reruns. Smoke tests with the real
dcm2niix run when `MRI_PIPELINE_DCM2NIIX` names its executable. CI runs the
tests on Linux and Windows with Python 3.11 to 3.15, runs the real-converter
tests against a pinned dcm2niix release (v1.0.20261029), and checks the built
distribution contents.

This is research workflow software. Review a small pilot on your target
cluster before processing a full study: check advisory locking, real scanner
coverage, conversion geometry, sequence classification, and resource use.
Outputs are not certified de-identified data. DICOMs retain
their original headers and pixel data; selected metadata filtering does not
remove identifiers burned into image pixels. Since 0.32.0 scans whose headers
mark them as screenshots, secondary captures or scanned documents are left
out of a BIDS root and of `export`; pixels are never read.

## Repository and data separation

The package source lives in `src/mri_dicom_pipeline`; the tests are in
`tests/` (see [`tests/README.md`](../tests/README.md)), `tools/realdata/`
holds scripts that check a real project's outputs, and `tools/docs/` the
scripts that draw the documentation's figures (`screenshots.py` for the
README's review page, `make_protocol_map.py` for the MRI protocols map).
Commands never submit
cluster jobs or hardcode an account, partition, institution, or study.

The ignore rules exclude local reference CSVs, imaging archives, extracted
images, NIfTIs, reports, state, temporary work, PDFs, and saved directory
listings. Only the synthetic CSV under `examples` belongs in Git. Custom
storage roots should live outside the source checkout or have their own
ignore rules. Verify `git status --short --untracked-files=all` before each
commit. Ignore rules do not remove files already tracked by Git.

State schema version 3 uses `subject_id`, `.pipeline_complete.json` receipts,
and a `.mri_dicom_pipeline.lock` file inside each storage folder. Any other
state version is refused before processing, and neither state nor data is
written (the run's lock files, log and `aborted` history row still are); start
older projects with a new `--report-root`. The commands refuse to overwrite
session directories that lack the current ownership receipt.

## License

Apache License 2.0; see [`LICENSE`](../LICENSE) and [`NOTICE`](../NOTICE).
