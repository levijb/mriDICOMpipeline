# Operator runbook

Procedures for running `mri-dicom-pipeline` on study data. The user guide,
[`docs/guide.md`](guide.md), describes the commands and reports.

Every command prints where its logs and reports are. Start with
`Reports/pipeline.log`, then `Reports/issues.csv`. Exit code 0 means nothing
needs attention; 2 means `issues.csv` lists blocking problems; 143 and 130
mean the run was stopped by SIGTERM or Ctrl+C. Blocking problems of any stage
count: a held ZIP makes `convert` exit 2 too. The line after each run's `END`
line says whose they are, for example
`Unresolved issues by stage: prepare 22, convert 3` (or `none`).

## First production run

1.  Keep a copy of every ZIP outside the project. `prepare` moves accepted
    ZIPs into `DicomUploads/SubjectsSorted/` and never modifies or deletes
    them, but a separate copy protects against mistakes outside the pipeline.
    ZIPs that need a person are moved to `DicomUploads/HELD_FOR_REVIEW/` or
    `DicomUploads/CORRUPTED_FILE/`, and copies of sessions already prepared
    to `DicomUploads/DUPLICATES/`, each into `Subjects/<ID>/` there and
    listed in that folder's CSV (see "Where held ZIPs wait" below). Upload
    folders left empty by the moves are deleted at the end of the run.
2.  Put `sessions.csv` in the project folder and check that every subject ID
    and scan date is listed.
3.  Put the ZIPs in `DicomUploads/Uploads/`, or, if they already have their
    final names, in `DicomUploads/SubjectsSorted/<id>/<id>_<YYYYMMDD>.zip`,
    where they are prepared in place. Unnamed ZIPs (any file name) go in a
    folder named after their subject below `Uploads/`, for example
    `Uploads/11_133_upload/S001/`; `prepare` names them from that folder and
    their DICOM StudyDate (guide,
    ["Unnamed ZIPs in subject folders"](guide.md#unnamed-zips-in-subject-folders)).
4.  Preview: `mri-dicom-pipeline prepare --dry-run`. The dry run lists what
    it would do, including each `WOULD RENAME` for an unnamed ZIP, and writes
    nothing. It ends with a `DRY RUN SUMMARY`: read its `HELD` list (each
    ZIP with its reason and where it would go: `-> HELD_FOR_REVIEW/Subjects/S001`,
    `-> CORRUPTED_FILE/Subjects/S001`, or `stays (still copying?)`), its `DUPLICATES`
    list (copies of prepared sessions found in the cache, and where each
    would go) and its `CHECK THESE NAMES` list (near dates, a second session
    on one date, another part of an exam, re-exports) before the real run. Ctrl+C stops a dry run at any point; it
    then prints no summary.
5.  Run `mri-dicom-pipeline prepare`, then `mri-dicom-pipeline convert`.
6.  Read `Reports/session_status.csv`. A session with
    `conversion_status = converted` has every required series. Look at
    `excused_series` for series that were not converted by design.

A ZIP that cannot be accepted (an unlisted ID, a bad file name, a held
conflict) is moved to `HELD_FOR_REVIEW/Subjects/<ID>/` and appears in
`issues.csv` and in `held_for_review.csv`; when
`prepare` is done, `Uploads/` holds only ZIPs that failed (see below), are
still copying, or are copies that could not be set aside in `DUPLICATES/`.

## Before running from more than one machine (two-node lock check)

Locks protect a project only when the filesystem's advisory locks work across
machines. Runs from a single machine need no check. Before starting runs from
two machines (for example two cluster nodes) on the same storage:

1.  On machine A, hold the locks of a project on that storage:
    ```bash
    python -c "from mri_dicom_pipeline import config, locks; import sys, time; cfg = config.configure(config.config_parser('prepare').parse_args(sys.argv[1:]), 'prepare'); l = locks.RootLocks(cfg.lock_roots, 'prepare', 'LOCK-CHECK'); l.__enter__(); print('holding'); time.sleep(600)" --project-root /path/to/test-project
    ```
2.  While it prints `holding`, run `mri-dicom-pipeline prepare --project-root
    /path/to/test-project` on machine B. It must exit with code 2 and name
    machine A as the holder.
3.  If machine B runs instead, the storage's locks work only within one
    machine: run the pipeline from one machine at a time on that storage.
4.  Record the result (storage path, date, both host names, outcome) with
    your study's operating notes.

## Resolving holds and issues

`issues.csv` names the session, the stage, the reason, and a path.

### Where held ZIPs wait

A held ZIP waits in its subject's folder, `Subjects/<ID>/`, in one of two
folders next to `Uploads/` in `DicomUploads/` (0.20.0; until then it kept its
path below `Uploads/`); its issue names that path. The subject is the ID in
the ZIP's name, or for an unnamed ZIP its folder's name when `sessions.csv`
lists it, otherwise `UNKNOWN_SUBJECT/<its folder's name>/`, which keeps the
name it was uploaded under (`UNKNOWN_SUBJECT/` itself for a ZIP straight in
`Uploads/`; guide, ["Held ZIPs"](guide.md#held-zips)):

* `HELD_FOR_REVIEW/`: every hold that needs a decision (the reasons below).
* `CORRUPTED_FILE/`: a ZIP that cannot be read, cut short by a download or
  upload or damaged, once it has been unchanged for an hour. A younger one
  stays in `Uploads/` ("Damaged or still-copying ZIP") and moves at a later
  run if it does not change.

A third folder holds what needs no decision:

* `DUPLICATES/`: copies of sessions already prepared, either the same
  archive or the same DICOM objects in another one. Nothing reads them
  again; delete them when convenient (their emptied subject folders go at
  the next run). They have no row in `issues.csv`. The log names each move,
  and a line before the run's `END` line counts them: `Set aside 3
  duplicates in .../DUPLICATES (copies of prepared sessions; delete them)`.

**Each folder's CSV** (`held_for_review.csv`, `corrupted_file.csv`,
`duplicates.csv`, beside `Subjects/`) lists the ZIPs in that folder after
every `prepare`: subject, file, the upload folder it came from, its original
name, when it was set aside, the reason, and a `notes` column for you. Open
it in Excel or LibreOffice Calc, type notes, and save it as CSV; each note
stays with its ZIP while the ZIP stays in the folder, also if you rename it
or move it to another subject folder there, and goes with its row when the
ZIP leaves. Close the file before a run: a CSV open in Excel on Windows
cannot be replaced, and the run then warns and leaves it for the next run.

**Releasing a held ZIP needs no moving by hand.** Fix the cause and rerun
`prepare`: add the date or ID to `sessions.csv`, or pass the option the
reason names (`--allow-unlisted-dates`, `--accept-date-mismatch
SUBJECT/SESSION`, `--accept-multi-study SUBJECT/SESSION`). Every run checks
both folders again, and a released ZIP goes to `SubjectsSorted/` as usual.
An unnamed ZIP in `UNKNOWN_SUBJECT/S003/` is released the same way: add
`S003` and its date to `sessions.csv`, and the next run names it where it
waits. You can also rename a ZIP where it waits, or move it into its subject's
folder in the same set-aside folder (for a ZIP in `UNKNOWN_SUBJECT/` whose
folder is not its subject's ID, `Subjects/S001/`; create it if needed).
`prepare` never moves a ZIP that is anywhere below `Subjects/`. If its reason
changes (a copy that was still running completes and turns out to have an
unlisted date), it moves to the other folder.

A note in a CSV belongs to the ZIP's place: a ZIP you replace at the same path
keeps the row's note and upload folder, so clear the note when it no longer
applies.

**`CORRUPTED_FILE/`:** get a fresh copy of the ZIP into `Uploads/` and run
`prepare`. Once the fresh copy is prepared, delete the broken copy and run
`prepare` again, which clears its issue. If the broken copy has a session
name (`S001_20260725.zip`), that session is not converted while the copy
waits: delete it, run `prepare`, then run `convert`. A broken copy that is
completed where it waits (its size or time changes) is read again instead.

**A ZIP in `Uploads/` or `HELD_FOR_REVIEW/` with no row in `issues.csv`** is a
copy of a prepared session that could not be set aside; the log says why at
every run (`stays (could not move it to DUPLICATES: ...)`, for example a file
held open). Before 0.20.0 the usual cause was a ZIP with the same name already
in `DUPLICATES/`; from 0.20.0 a second copy takes ` (2)` there instead. Once
nothing is in the way, the next run moves it without reading it again.

Nothing in `SubjectsSorted/` ever moves; symbolic links, ZIPs whose
preparation failed and ZIPs waiting for a crash-recovery decision stay where
they are too.

### Reasons

* **`prepare:` issue, "Accepted canonical ZIP changed".** Different bytes
  appeared at a ZIP's place in `SubjectsSorted/`. The prepared session and
  its outputs are unchanged, and conversion of that session is blocked.
  Restore the original ZIP (from your copy) to clear the hold: while the
  hold is open, each `prepare` hashes that ZIP again, and the next run after
  the original bytes are back clears it. If the new
  export is the one you want, move it out of `SubjectsSorted/` and upload it
  as a new session, for example `S001_20260725_2.zip`.
* **`prepare:` issue, "Unreadable DICOM header in archive (member N of M,
  X bytes)".** A file in the ZIP looks cut off, for example by an interrupted
  export. The ZIP itself is readable, so it stays where it is (a failure,
  not a hold). List its members in order (`python -m zipfile -l <ZIP>`),
  find member N, and export that session again. The reason never shows
  member names, because they can contain patient names.
* **`prepare:` issue, "Subject/date absent from reference CSV".** A named ZIP
  whose subject, or whose ZIP-name date, `sessions.csv` does not list. It
  waits in `HELD_FOR_REVIEW/Subjects/S001/`. The reason puts the ZIP-name date beside the
  DICOM StudyDate and the subject's listed date nearest the name's date, for
  example `ZIP-name date 20261108; DICOM StudyDate 20261107 (listed for
  S001); nearest listed date for S001: 20261107 (1 day away)`. There the
  name is the mistake: rename the ZIP to `S001_20261107.zip` where it waits.
  When the two dates agree and the date is missing from `sessions.csv`, add
  it there (or rerun with `--allow-unlisted-dates`). `S001 is not in the
  reference CSV` means the subject is missing; `no StudyDate in the headers`
  means only the name can tell the date. The headers are read once per ZIP
  (cached in `Reports/.naming_cache.json`) and the reason is rebuilt at every
  run, so it follows `sessions.csv`. A ZIP found damaged while its headers are
  read waits in `CORRUPTED_FILE/Subjects/S001/` instead, as any damaged ZIP does.
* **`prepare:` issue on an unnamed ZIP.** The ZIP waits unnamed in
  `HELD_FOR_REVIEW/Subjects/<ID>/`, its subject's folder. "not listed for this subject":
  add the date to `sessions.csv`, or rerun with `--allow-unlisted-dates`.
  "within N days of 2 listed dates", "No StudyDate", "several StudyDates" or
  "already exists in this folder": name the ZIP `ID_YYYYMMDD.zip` (or `_2`)
  yourself where it waits. "not a subject ID": move it into a folder named
  after its subject, there or in `Uploads/`. "no subject folder" (it waits in
  `HELD_FOR_REVIEW/Subjects/UNKNOWN_SUBJECT/<its folder's name>/`, because
  that name is not a listed ID, or in `UNKNOWN_SUBJECT/` itself when it was
  straight in `Uploads/`): if the folder it waits in is its subject's ID (a
  subject not yet in `sessions.csv`), add that subject and date to
  `sessions.csv` and rerun; otherwise move it into `Subjects/<ID>/` in
  `HELD_FOR_REVIEW/` (the upload folder it came from is in
  `held_for_review.csv`), or name it `ID_YYYYMMDD.zip` where it waits. Once
  its subject is listed, a ZIP there held for another reason (its date, say)
  shows that reason and waits where it is. Renames are listed in
  `Reports/renamed_uploads.csv`; a `second session on this date` note means
  two different studies share that date, so check that both belong to the
  subject. For an exam downloaded one scan at a time a note is expected,
  once for each ZIP after the first: this one when the archive gives each
  export a study of its own, or `another part of the exam in session ...`
  (0.33.0) when every ZIP keeps the exam's study. `select` joins them again
  as one exam (guide: "Exams downloaded one scan at a time").
* **`prepare:` issue, "Different DICOM contents for an existing session".**
  An upload carries different images under an existing session name. The ZIP
  waits in `HELD_FOR_REVIEW/Subjects/<ID>/`. Rename it with an `_N` suffix if it is a
  separate session, or remove it. For ZIPs held by a release before 0.33.0 that
  are parts of one exam, see "Upgrading to 0.33.0".
* **`prepare:` issue, "holds N studies".** One ZIP mixes more than one study,
  which can mean two people's exams were exported together. Split it into
  separate `_N` ZIPs, or, if it is one session, accept it:
  `mri-dicom-pipeline prepare --accept-multi-study S001/20260725`.
* **`prepare:` issue, "DICOM StudyDate D is N days from the ZIP-name date".**
  The scan date in the DICOM headers is more than `--date-tolerance` days
  (default 2) from the date in the ZIP name, which usually means the name was
  mistyped. If your exports often differ by a few days, rerun with a larger
  `--date-tolerance`. The ZIP waits in `HELD_FOR_REVIEW/Subjects/<ID>/` (or in place, if it
  was put in `SubjectsSorted/`) and nothing is published. If the name is
  wrong, rename the ZIP to the right date where it waits and rerun; the old
  issue clears itself. If the name is right,
  accept it: `mri-dicom-pipeline prepare --accept-date-mismatch S001/20260725`.
  The reason ends by saying whether the DICOM date is listed for the subject
  (`; 20260801 is listed for S001`): when it is, the ZIP name is likely the
  mistake.
* **`prepare:` issue, "share a SOP Instance UID but have different bytes".**
  The export contains conflicting copies of an image. Re-export the session
  and upload the new ZIP as a new `_N` session.
* **`prepare:` issue, "Cut short or damaged ZIP (...)".** The ZIP itself
  cannot be prepared and waits in `CORRUPTED_FILE/Subjects/<ID>/`. Check
  `exam_date` and `exam_status` in `corrupted_file.csv` before acting.

  * `already prepared from another copy; delete this ZIP` means you can delete
    the damaged copy. There is a prepared session for every recovered date.
  * `listed in sessions.csv, not prepared; download this exam again` means you
    should put a fresh copy of the listed exam in `Uploads/`. Check each date
    against the reference CSV when a ZIP held several exams.
  * `not in sessions.csv; add it if it belongs, then download it again` means
    you should confirm that the exam belongs, add it, and put a fresh copy in
    `Uploads/`.
  * `no subject: see the original_folder` means you should use that column to
    identify the subject before comparing the dates or obtaining a fresh copy.
  * `no date` means you should use the reason, original folder, file name or
    download source to identify the exam. If the ZIP could not be read, the
    next `prepare` tries again.

  `prepare` leaves deletion of the damaged ZIP to you.
* **`prepare:` issue, "Damaged or still-copying ZIP (...)".** The same, for a
  ZIP changed less than an hour ago: it stays in `Uploads/` in case it is
  still being copied. If a copy is running, let it finish; otherwise the ZIP
  moves to `CORRUPTED_FILE/` at a run an hour after it last changed.
* **`prepare:` issue, "Encrypted ZIP".** The ZIP waits in
  `HELD_FOR_REVIEW/Subjects/<ID>/`. Upload an unencrypted export, and delete this one.
* **`prepare:` issue, "a ZIP with this name already waits in
  HELD_FOR_REVIEW/Subjects/S001" (or `CORRUPTED_FILE/Subjects/S001`).** The
  named ZIP could not be set aside because a ZIP with the same name already
  waits in its subject folder there; nothing was overwritten, and the ZIP
  stays where it is (in `Uploads/`, or outside `Subjects/` for one set aside
  before 0.20.0). Compare the two and delete one; the next run moves the
  other if it is still held. An unnamed ZIP never clashes: it takes ` (2)`.
* **`prepare:` issue, "compression method that cannot be read".** The ZIP was
  made with a compression method Python's `zipfile` does not read (for
  example Deflate64, which Windows uses for large ZIPs). It stays in
  `Uploads/`. Re-create the ZIP with standard compression, or extract and
  re-zip it.
* **`prepare:` issue, "Not enough free space".** Free disk space (the ZIP's
  size plus a reserve of 5% of the filesystem, at most 50 GiB), then rerun.
* **`prepare:` or `convert:` issue, "Access is denied" or "being used by
  another process" (Windows).** Another program kept a file in the session's
  folders open for more than 30 seconds, which the pipeline waits out. Common
  causes are a virus scan, an Explorer window or terminal open inside the
  folder, or a viewer with a scan loaded. Nothing was published. Close the
  program, then rerun with `--retry-failed`.
* **`missing:` issue (nonblocking).** A prepared session's canonical ZIP is
  gone from `SubjectsSorted/`. Conversion continues from the extracted copy.
  Put the ZIP back to clear the issue.
* **`output:` issue, "Output folder modified or missing".** A complete NIfTI
  folder changed (a file added, removed or renamed) or disappeared. Nothing
  was reconverted. Either restore the folder and revalidate it:
  `mri-dicom-pipeline convert --audit --session S001/20260725`, which accepts
  it when every listed file matches and nothing extra is present; or move
  any files you added out of the folder and reconvert it explicitly (below).
* **`output:` issue, "Unreferenced output folder".** A NIfTI folder exists
  that state does not record and that does not match the prepared session.
  It was not replaced. Inspect it; move it aside if it is not needed, then
  run `convert` again.
* **`recover:` issue.** Crash recovery found a folder it would not touch
  (see "After a crash" below). The session is held. Inspect the folder named
  in the issue. When it is safe, delete the intent file named by the issue's
  key (`Reports/.state/intents/<id>.json`) and run the command again; the
  issue clears itself, and the session is processed normally. A folder
  without a `.pipeline_complete.json` receipt is not the pipeline's to
  replace: the run then reports it as "not owned by this pipeline" until you
  move it away.
* **`convert:` issue.** A conversion failed or came out partial. The reason
  lists missing required series or the converter's exit code. Fix the cause,
  then run `convert --retry-failed`. If the cause is in the data and cannot be
  fixed, for example "dcm2niix exited with code 1" with "Missing/invalid JSON
  sidecar" for an aborted diffusion run whose last volume is incomplete,
  check the volumes in the attempt folder named in the issue
  (`Niftis/.pending/...`). If they are usable, accept the session:
  `mri-dicom-pipeline convert --accept-partial S001/20260725`. It is
  converted again and published with every valid volume; a volume that lost
  its dcm2niix sidecar is filed under `OTHER`. `session_status.csv` then shows
  `accepted_partial` and the accepted errors. Delete the attempt folders in
  `.pending` afterwards.
* **`spacing:` issue (nonblocking).** A converted series had unevenly spaced
  slices, so dcm2niix also wrote an evenly resampled `_Eq_1` copy next to the
  volume. Usually a slice is missing; check the series. If the spacing is
  intended, nothing needs doing. The warning stays while the session is
  unchanged.
* **`needs_conversion` in `session_status.csv`.** The extraction changed after
  the session was converted, for example after `prepare --force-reextract`.
  A plain `convert` leaves it; convert it again with
  `mri-dicom-pipeline convert --force-reconvert --session S001/20260725`.

## Summarizing the study

`summarize` describes every converted session (one subject's scans on one
date; a visit until 0.23.0), with plots: which modalities
the sessions have, 3D or 2D, against seven scan sets (3D T1, and 3D T1 + FLAIR
with T2, SWI, DWI, QSM or T1_POST), scan quality, protocols, years, scanners, and
each subject's sessions and follow-up (guide,
["Summarizing the study"](guide.md#summarizing-the-study)). It needs no
`select`, so run it after each `convert`. With `--output-root` it describes a
`select` output folder instead, and with criteria it counts the subjects
with enough qualifying sessions across time (below).

The plots need matplotlib, the `plots` extra. Install it once in the
environment, from the clone, while no job runs:

```bash
cd /path/to/clone && git pull --ff-only && "/path/to/venv/bin/python" -m pip install ".[plots]"
```

Without it, `summarize` writes its text and tables and says
`plots skipped: install mri-dicom-pipeline[plots]`.

**The flagged scans (0.31.0).** Each run also checks the images and writes
`data/flagged_scans.csv`: the scans whose noise, signal in the air, head
position at the image's edge or darkest slice is unusual among the scans of
the same type, 2D or 3D, and field strength (guide,
["The image check"](guide.md#the-image-check)). Open the sheet, sort by
`most_unusual`, and look at the scans it names (`source` is the path below
`Niftis/`; `why` says what was measured). A flag is a warning only: nothing
is left out because of it, so a scan you find unusable still needs an
`exclude` in the overrides file. The first run reads every image, about ten
minutes for 2,000 scans on one CPU; give the job `--cpus-per-task 4` and it
reads four uploads at once. Later runs read only new scans.
`--no-image-check` skips it. It needs numpy, which the `plots` extra brings.

Chain it after the `convert` job as a light one-CPU job. `sbatch --wrap`
runs under `/bin/sh`, which has no `source`, so call the program by its path
in the environment. `convert` exits 2 while any held ZIP waits, so
`summarize` waits with `afterany`, not `afterok`:

```bash
jid=$(sbatch --parsable --job-name=convert --cpus-per-task=4 --output=%x_%j.out \
    --wrap '"/path/to/venv/bin/mri-dicom-pipeline" convert --project-root /path/to/study --dcm2niix-bin /path/to/dcm2niix')
sbatch --job-name=summarize --constraint=cpu2mem8a --cpus-per-task=1 --output=%x_%j.out \
    --dependency=afterany:${jid%%;*} \
    --wrap '"/path/to/venv/bin/mri-dicom-pipeline" summarize --project-root /path/to/study'
```

Give the `convert` job your usual settings. `summarize` takes `select`'s
lock, so it is refused while a `prepare`, `convert` or `select` runs: start
it after them. The summary is in `summarize_<job id>.out` and in
`/path/to/study/Reports/summary/<date_time>/`, with `summary.txt`, the plots
in `plots/`, their numbers in `tables/`, and in `data/` the rows behind them
as CSV files (every upload, session, scan and subject), for analyses of your
own. Since 0.17.0 the timelines in `plots/` are labelled with subject IDs on
calendar years, and `plots/deidentified/` holds the copy to share.
`summary.txt`, `tables/` and `plots/deidentified/` hold counts only, so they
can be shared. `data/` and `plots/` hold subject IDs and session dates: keep
them with the project, and don't share them. `--no-data` leaves out `data/`
and every figure of `plots/` with IDs or dates. `--modalities all` describes
every modality present; the default is the scan sets' seven (T1, FLAIR, T2,
DWI, SWI, QSM and T1_POST), with T1 and FLAIR as the timeline cells.

The first run reads every converted upload's DICOM headers, about as long
as a first `select` (about 2 hours for 700 uploads). It fills `select`'s
header cache as it goes, so later runs, and the next `select`, take minutes.

To match an outside test to the sessions, such as a cognitive score kept in a
spreadsheet, save it as CSV and add `--measure` (guide,
["Matching an outside measure"](guide.md#matching-an-outside-measure)):

```bash
sbatch --job-name=summarize --constraint=cpu2mem8a --cpus-per-task=1 --output=%x_%j.out \
    --wrap '"/path/to/venv/bin/mri-dicom-pipeline" summarize --project-root /path/to/study --measure /path/to/tests.csv --measure-subject-column "Subject ID" --measure-date-column "Test Date" --measure-column Score --measure-name Score'
```

The file and the options are checked before any header is read, so a typo in
a column name fails the job at once. The summary gains the measure's counts,
`plots/` the measure's plots and a timeline at calendar dates, and `data/` the
matched tests; the timeline and `data/` stay with the project.

### A select folder, with criteria across sessions

To find out how many subjects meet criteria across time before publishing or
moving data (for example two 3D T1 sessions 9 to 15 months apart), run `select`
without `--publish` into a folder of its own, then `summarize --output-root`
on it with the criteria (guide,
["Criteria across sessions"](guide.md#criteria-across-sessions)). Both are light
one-CPU jobs. `select` exits 2 while choices wait for review, so `summarize`
waits with `afterany`:

```bash
jid=$(sbatch --parsable --job-name=explore_select --constraint=cpu2mem8a --cpus-per-task=1 \
    --output=%x_%j.out \
    --wrap '"/path/to/venv/bin/mri-dicom-pipeline" select --project-root /path/to/study --output-root /path/to/explore_t1_3d --modalities T1 --3d-only --max-voxel-mm 1.2')
sbatch --job-name=explore_summarize --constraint=cpu2mem8a --cpus-per-task=1 --output=%x_%j.out \
    --dependency=afterany:${jid%%;*} \
    --wrap '"/path/to/venv/bin/mri-dicom-pipeline" summarize --project-root /path/to/study --output-root /path/to/explore_t1_3d --require T1 --min-sessions 2 --min-interval 9m --max-interval 15m'
```

The same works on a `select` folder you keep, such as the study's
derivative: give it as `--output-root`. The run reads only that folder's
reports, takes no lock and writes no history row, so it never waits for or
blocks a `select` run.

The summary is in `explore_summarize_<job id>.out`, and in
`/path/to/explore_t1_3d/summary/<date_time>/`. Its second line, the Included
line, names the data set (the folder's name followed by `cohort`, or
`--data-name`) with its subjects and sessions, as every plot's subtitle does;
the next says what was counted: the scans `select` chose, with pending
reviews apart. Its
`summary.txt`, `plots/` and `tables/` hold counts only, so they can be
shared; its `data/` holds subject IDs and session dates, and with criteria
`qualifying_subjects.csv`, the subject list. Change the criteria and run it
again as often as needed (it takes seconds); change the `select` options in
a new output folder. To publish the subjects who qualify, run the command on
the summary's last line, with its placeholders filled in, as a third job:

```bash
sbatch --job-name=publish_selected --constraint=cpu2mem8a --cpus-per-task=1 --output=%x_%j.out \
    --wrap '"/path/to/venv/bin/mri-dicom-pipeline" select --publish --project-root /path/to/study --output-root /path/to/final --modalities T1 --3d-only --max-voxel-mm 1.2 --complete-only --subjects /path/to/explore_t1_3d/summary/<date_time>/data/qualifying_subjects.csv'
```

The plots (the `plots` extra, above) gain the criteria's: the subject
timelines show each subject's qualifying chain, and the overview, the funnel
of the criteria, how many subjects qualify as the minimum span grows, the
gaps between qualifying sessions and the plots of the chain sessions are added.
`--modalities` picks the timeline cells (the first 4), and `--no-plots` draws
nothing.

This publishes every qualifying session of the listed subjects, not only the
sessions of each subject's chain. If the summary warns that `selection.csv` may
be out of date (after `prepare`, `convert` or `review --apply`), run the
`select` job again first. The `summary/` folders hold subject IDs and dates
in their `data/`; delete the ones you no longer need.

On the master data, the same criteria count acquisitions, not chosen scans
(`summarize --require T1,FLAIR --min-sessions 2`, in the job above): a quick
first look before any `select`. Its subject list can be published the same
way, but `select` still chooses each scan, so check the counts on the
`select` folder first.

## Choosing scans with select

Run `select` on converted sessions, first without publishing:

```bash
mri-dicom-pipeline select --dry-run      # prints the decisions, writes nothing
mri-dicom-pipeline select                # writes Selected/selection.csv and selection_volumes.csv
mri-dicom-pipeline select --publish      # also builds Selected/Subjects/<id>/<session>/
```

For a project that needs only some subjects, give it its own folder:

```bash
mri-dicom-pipeline select --publish --subjects project_ids.csv --output-root /data/ProjectX
```

`project_ids.csv` needs a `subject_id` column (or the column named by
`--subject-column`). The output folder gets its own `selection.csv`,
`selection_volumes.csv` and session folders. Sessions already in it from
another subject list are left as they are. Only the selected scans are
copied; `--extras` also copies the others into `OTHER/<modality>/`.

Narrow the selection with the options in the guide
(["Scan selection"](guide.md#scan-selection)), for
example a project that needs 1 mm isotropic 3D T1 and FLAIR from 3 T
scanners, in sessions that have both:

```bash
mri-dicom-pipeline select --publish --subjects project_ids.csv --output-root /data/ProjectX \
    --modalities T1,FLAIR --3d-only --isotropic --max-voxel-mm 1.2 --field-strength 3 --complete-only
```

Run it once without `--publish` and read `selection.csv`: `reasons` shows
which requirement ruled scans out (`not_isotropic(1)`, `voxel_too_large(2)`),
and the `session_incomplete` warning marks sessions left out by
`--complete-only`. Use a new output folder when the criteria change, so each
folder holds one consistent set.

### A project profile

`--profile FILE` merges a JSON profile over the built-in rules. A project
that takes the later of two repeat scans instead of reviewing them keeps a
profile in its project folder, for example `selection_profile.json`:

```json
{"name": "my_study", "version": 1, "repeat_policy": "later"}
```

and passes `--profile selection_profile.json` to every `select` run of that
output folder, report runs included. The profile's name and hash are in
every `selection.json`, so switching it on republishes every visit once;
switch it on together with a release that republishes anyway. Repeats whose
order is unreliable (times less than a second apart, or times and series
numbers in different orders) still go to review.

### Reviewing selection.csv

Look at every row whose `outcome` is not `selected`, `kept_all` or `missing`:

* **`selected_fallback`:** the best scan available is below the consensus
  tier (`tier` names which one, for example `2d_clinical`). Nothing needs
  doing unless your analysis requires the consensus tier. With `decided_by`
  `no_parent`, the folder holds a scanner product (ADC, EADC, minIP or the
  processed SWI image) whose source scan is not in the export at all; it was
  the only one of its kind. Use it knowing its source cannot be checked.
* **`review_required`:** the rules could not choose. The modality folder in
  the published session is empty and the candidates are in
  `OTHER/<modality>/`. `reasons` says why:
  * `repeat_needs_review`: two or more scans of one protocol; `rule_recommendation`
    is the later one. Look at both and choose.
  * `duplicate_copies_differ`: two series hold the same acquisition by their
    headers (usually an archive copy), but their NIfTI files differ in voxels
    or geometry, or in scaling by more than 1 part in 100,000, or one could
    not be read (the log names its volume ID). Open both scans and `choose`
    one. Series with identical parameters can be different reconstructions
    rather than copies (seen on GE SWI and DWI, and once on Philips DWI), so
    open both before choosing. Copies whose files hold the same image need no
    review: the lower series number is selected, with `decided_by`
    `duplicate_copy`.
  * `duplicate_series`: only with `"duplicate_policy": "review"` in the
    profile, which sends every duplicate copy to review; choose either.
  * `unresolved_tie`: the best candidates are equal on every ranking
    component, and are neither copies of one acquisition nor repeats of one
    protocol (their family, orientation, sequence parameters or voxel size
    differ). Open them and `choose` one.
  * `undecidable_missing_field`: the best candidates tie on every ranking
    component the headers give for all eligible candidates; a component
    unknown for any of them (for example the native voxel size without an
    acquisition matrix) was left out, and they are neither copies nor
    repeats of one protocol. Open them and `choose` one.
  * `derived_unlinked`, `parent_review`, `multiple_derived_for_source`: a
    scanner map (ADC, EADC, minIP, processed SWI, QSM) could not be tied to
    one source, or two or more maps of one kind exist and the export holds
    no scan they could come from. `choose` one.
  * `contrast_unknown`: the T1 may be postcontrast. No bolus time, agent tag
    or description word says, and timing against the post-contrast series
    did not decide: time and series number disagree, the scan lies less than
    5 minutes before the first post series, or the exam does not name its post
    series. Open it and `choose` or `exclude`.
  * `label_parameter_conflict`: the description and the sequence parameters
    disagree, for example a FLAIR described as T1. A "T1 FLAIR" (selected as
    the T1) and a dark-fluid SPACE labelled T2 (selected as the FLAIR) are no
    conflict.
  * `orphan_phase`: phase images did not group with the magnitude images.
  * `metadata_unavailable(N)`, `no_gradient_table(N)`, `native_unknown(N)` and
    similar counts: headers lack a field the rules or a requirement need (for
    example `--isotropic` without an acquisition matrix). Check the scans in
    `selection_volumes.csv`; `choose` one if it meets your criteria.
  * `override_stale`: an override names a candidate that no longer exists
    (its files changed), or a `none` row's role has an eligible candidate its
    `seen_candidates` does not list (it appeared after the review); update or
    remove the row.
* **Warnings to spot-check** on selected rows:
  * `contrast_timing_unconfirmed`: the scan is precontrast by timing only, in
    an exam whose post-contrast series do not all say "post" in their
    description (or whose scan says so itself). A post-contrast T1 that is
    the first post series of its exam and has no evidence of its own looks
    precontrast to timing; the naming check guards decisions made by time
    alone, and this warning lists the timing decisions it does not cover. In
    a 708-visit real dataset (December 2026), 2 of 150 first post-contrast
    T1s, with their own evidence set aside, passed the checks for a decision
    by time alone: about 1.3%. Open each flagged scan and confirm it is
    precontrast; `exclude` it otherwise.
  * `contrast_by_timing`: precontrast or postcontrast by timing
    (`contrast_evidence` `timing`, or `time_order` when time alone decided).
  * `contrast_tag_name_disagree` (0.33.4): the contrast tags of a scan (an
    agent, or the time of the bolus) say one thing and its name the other, for
    example an agent on a `T1 W/O CONTRAST`. The tags decided. For a
    T1, both the `T1` row and the `T1_POST` row carry the warning, whichever
    scan was selected, because a wrong tag takes the scan from one and adds it
    to the other. Open each flagged scan, and `exclude` one that is filed
    under the wrong role. No override row moves it to the other role.
  * `family_by_label`: a T1 SPACE or CUBE, a 2D T1 gradient echo or a GE CUBE
    FLAIR with a short inversion time, taken by its label within the stated
    parameter ranges; always `selected_fallback`.
  * `burned_in_text` (0.32.0): the volume is a screenshot, a secondary
    capture, a scanned document or a workstation's capture (0.33.2) by its
    headers, so its pixels may show a name or a date. A BIDS root never holds
    it. Since 0.33.4 it is selected only when the role has no real scan to
    select, when an unmarked map or reformat was made from it, when only a
    part of the scan is marked, or when a `choose` row names it. The default
    layout copies it then, as before: look at it, because it can be a real
    scan that was marked by mistake, and `exclude` it if you don't want it.
  * `burned_in_text_set_aside` (0.33.4): a volume marked `burned_in_text` is
    named like a scan of this role and was not compared with the others. Look
    at it, because a real scan can be marked by mistake. The row can be
    `missing` or in review for that reason, or a poorer scan can be selected.
    `review --warnings` shows the selected rows only, so for the others filter
    the `warnings` column of `selection.csv`. The volume's row in
    `selection_volumes.csv` has `burned_in_text` in `exclusion_reasons`, and
    its `candidate_id` for a `choose` row. A BIDS root leaves a marked volume
    out even when you choose it.
  * `new_candidates_since_review` (0.21.0): a `choose` row whose role now
    has an eligible candidate its `seen_candidates` does not list, so a scan
    arrived after the review. The choice still holds; look at the new scan
    and keep the row, or change it by hand.
  * `sessions_one_sitting` (0.21.0): the visit has two or more sessions from
    one sitting (separate exports of one exam, on one scanner), on one clock.
    Nothing needs doing; it marks the visits whose ZIPs were joined, for
    example to check that the exports belong together.
* **`no_eligible_candidate`:** every candidate was ruled out; `reasons` counts
  the reasons, for example `postcontrast(2)`, `not_3d(1)` or `not_isotropic(1)`.
* **`session_excluded`:** the session's scanner failed `--field-strength` or
  `--manufacturer`; nothing from it is copied. `field_strength_unknown` and
  `manufacturer_unknown` (outcome `review_required`) mean the headers do not
  say; check the scanner and run without that option for the session.
* **`source_not_ready`:** the session was not evaluated. `not_converted`
  needs `convert` first; `output_modified` and `extraction_invalid` follow
  the procedures above. `metadata_read_failed:<error>` means a file
  `select` reads could not be read: a sidecar, a NIfTI header, or an
  extracted DICOM object (`UnreadableObject`). `select --audit --session KEY`
  checks the files against their receipts; a changed file then shows as
  `output_modified` or `extraction_invalid`. For a visit of several sessions on one date, the
  reason names the session that is not ready, for example
  `20260725_2: not_converted`; the visit waits for it.
  Since 0.21.0 a converted session that `prepare` or `convert` now holds is
  not ready either: `held by prepare` (an open `prepare` issue for the
  session, such as a replacement upload with other contents waiting in
  `HELD_FOR_REVIEW/`) or `held by convert: <convert's reason>` (such as
  `held by convert: Subject/date absent from current reference` after the
  subject or date left the reference CSV). Resolve the hold as under
  "Resolving holds and issues", run `prepare` and `convert`, then `select`.
  A visit that was published keeps its folder meanwhile, and
  `not_current.csv` lists it as `not_ready`.

To decide, make a review sheet, fill in its `decisions.csv`, apply it, and
run `select` again:

```bash
mri-dicom-pipeline review                     # writes Reports/review/<date_time>/
mri-dicom-pipeline review --warnings contrast_timing_unconfirmed,family_by_label   # adds spot-checks
mri-dicom-pipeline review --apply Reports/review/<date_time>/decisions.csv
mri-dicom-pipeline select
```

1. Open `index.html` in the sheet folder. It lists every row by role and
   reason; each row's page shows the reason in the words above, the rule's
   recommendation and runner-up, the override rows the choice already has,
   and every candidate side by side, as the columns of a table: its facts
   and the middle slice in each plane, the same fact on the same line. A
   choice with more than three candidates gets a table for each three. Rows about contrast also show the exam's series in acquisition
   order, in minutes from the first series, with each series' own
   post-contrast evidence. The first acquired post series (the earliest with
   its own post evidence, acquired on the scanner, with a usable series
   number) is highlighted for orientation; it is not the rule's own state.
2. Fill in the row's line in `decisions.csv`: `choose`, `exclude` or `none`
   in `action`. `candidate_id` holds a letter from the page: the
   recommendation's, or on a spot-check the selected scan's. Type another
   letter to name another candidate, and clear it for `none`. To exclude two
   candidates, copy the line. Lines left without an action are skipped.
   Excel may save the file as plain CSV; type letters, which it cannot
   change as it can change an ID.
3. Keep `decisions.csv` in its sheet folder, beside `sheet.json`; copy it
   back there if you filled it in on another computer.
4. Run `review --apply` where the project is. It checks every decided line
   against the sheet and the current reports, and refuses the whole file,
   listing each problem by line, when a line is wrong or contradicts a row
   already in the overrides file (a second `choose` or `none` for a choice,
   or a `choose` of a candidate it excludes). Fix the line and run it again:
   lines already recorded are skipped. Otherwise it copies
   `selection_overrides.csv` to `selection_overrides.backup-<date-time>.csv`
   beside it and appends the new rows; it never changes or removes a row.
   `--dry-run` shows what it would append.

**On a desktop with no web browser** (the cluster's remote desktop), use
LibreOffice:

* Right-click `index.html`, then Open With, then LibreOffice Writer. Ctrl+click
  follows a link: a row on the index, previous and next, and back to the
  index. LibreOffice may open each page in its own window.
* On a small screen, View, then Zoom, then Page Width makes the page fill the
  window.
* Close the pages without saving them.
* Open `decisions.csv` in LibreOffice Calc: in the Text Import window, choose
  the character set Unicode (UTF-8) and the separator Comma. Fill it in, then
  save it where it is with File, then Save, and choose Use Text CSV Format
  (keep the comma as the field delimiter if asked). Keep it in the sheet
  folder.

`review` takes no lock and writes nothing but its new sheet folder, so it can
run while `select` runs. A row gets no line in `decisions.csv` when a
candidate's file changed since `select` ran (run `select`, then make a new
sheet) or when it is `override_stale` (edit the row by hand). Sessions with
`field_strength_unknown` or `manufacturer_unknown` are listed on the index
only. On a cluster, run it as a light one-CPU job and open the folder through
the web portal's file browser, or download it. `sbatch --wrap` runs its
command under `/bin/sh`, which has no `source`, so call the environment's
Python by its path:

```bash
sbatch --job-name=review_sheet --cpus-per-task=1 \
    --wrap '"/path/to/venv/bin/python" -m mri_dicom_pipeline review --project-root /path/to/study'
```

`--apply` writes, and a reviewer can write by hand, rows of this format in
`selection_overrides.csv` in the project folder (`--overrides FILE` names
another):

```text
subject_id,session,role,action,candidate_id,note,seen_candidates
S001,20260725,T1,choose,3f2a9c41b7d0,later repeat has less motion,3f2a9c41b7d0 5b6c7d8e9f01
S001,20260725,FLAIR,exclude,8e01d2c3a4b5,motion,
S002,20260801,DWI,none,,no usable diffusion,
```

`candidate_id` comes from `selection.csv` (`candidate_id`,
`rule_recommendation`, `runner_up`) or `selection_volumes.csv`. `choose`
selects that candidate, `exclude` rules it out (record QC failures this way),
and `none` leaves the folder empty. Extra columns such as `note` are ignored
and never copied. An invalid row stops the run with its row number. For
sessions on one date (`20260725` and `20260725_2`), which are selected as one
visit, `session` is the date. `--apply` fills `note` with the reviewer's note,
or `review sheet <date_time> R017` when it is empty, and only adds rows: to
change or remove one, edit the file by hand.

`seen_candidates` (0.21.0, optional, last) lists the candidate IDs the review
sheet's row showed, separated by spaces; `--apply` fills it for every
`choose` and `none` and, the first time, adds the column to an older file
with an empty cell in each old row. When a later download brings an eligible
candidate it does not list, a `none` becomes `review_required` with
`override_stale` and a `choose` gains `new_candidates_since_review`. A
hand-written row may leave it empty: the row then works as before 0.21.0,
but its `none` never goes stale, so a better scan downloaded later is kept
out without a warning. In the example above the DWI `none` was written by
hand. A file that chooses and excludes one candidate (two rows, in either
order) stops `select` before anything is published, naming the row: delete
one of the two.

### The Selected folder

Files in `Selected/` (or the `--output-root` folder) are copies, so the
folder can serve as a separate analysis project with `Niftis/` as its
backup. A later `select --publish` replaces a session whose decisions changed,
and leaves an unchanged session alone. It refuses to replace a session that
holds files not in its inventory, such as analysis outputs saved inside it;
the run exits 2 and names them. Move them out and run again. A folder
without a selection receipt is never replaced.

A structural folder (`T1/`, `T1_POST/`, `T2/`, `FLAIR/`) holds one image, the
selected scan, and its sidecar. The scanner's reslices, projections and
secondary images of that scan, its other echoes and its phase image, and
dcm2niix's `_ROI`, `_Eq` and `_Tilt` companions are not copied. To find them,
look in `selection_volumes.csv` for rows with an `export_reason`
(`derived_not_exported` or `secondary_echo`): their `source` column names the
file in `Niftis/`, and companions sit next to their image there. Each visit's
`selection.json` lists the same files under `omitted`. Run with `--extras` to
copy the volumes into `OTHER/<modality>/` instead. A scan with uneven slice
spacing can only be selected by an override (`uneven_spacing`); its folder
then holds the original, and dcm2niix's evenly resampled `_Eq_1` copy stays
in `Niftis/` next to it. DWI, SWI, QSM, GRE and the scanner-map folders keep
their derived images and companions.

If a `--publish` run is killed, the next `--publish` run finishes or undoes
the interrupted publication before it starts and logs `RECONCILED` when it
restores a folder. `Reports/.selection_cache/` and `Reports/.image_check_cache/` (0.31.0) can be deleted at any time;
the next run reads the DICOM headers again.

**Folders that are not current (0.21.0).** `select` never moves or deletes a
visit folder. Each `--publish` run without `--session` writes
`not_current.csv` beside `selection.csv`: one row per visit folder it neither
published nor found unchanged, with `reason` and `detail`:

* `not_in_state`: no session in the pipeline state for the folder (its ZIP
  was removed, or the state was rebuilt without it);
* `subject_not_listed`: the subject is not in this run's `--subjects`;
* `not_ready`: the visit is not ready, with the reason in `detail` (for
  example `held by prepare`);
* `excluded`: the scanner requirement excluded it (`field_strength` or
  `manufacturer`);
* `review_required`: the scanner requirement could not be checked
  (`field_strength_unknown` or `manufacturer_unknown`);
* `incomplete`: `--complete-only`, with the missing modalities in `detail`;
* `refused`: its publication was refused (see the `PUBLISH` or `NOT
  EXPORTED` line in the log);
* `not_evaluated`: the run was stopped before it reached the visit.

The log gives one warning with the count, and the END line ends with
`not_current=N` (`not_checked` for a `--session` run, or a run without
`--publish`). It does not change the exit code: keep or delete the folders
as you decide, by hand. Analyses must take their visits from
`selection.csv`, never by walking the folders. A dry run logs the count and
writes nothing; `summarize --output-root` prints the count.

### A BIDS dataset

To give BIDS apps the same selections, publish them with `--bids` into their
own root (default `PROJECT_ROOT/BIDS`, which must be empty the first time):

```bash
mri-dicom-pipeline select --bids                 # writes BIDS/selection.csv and selection_volumes.csv
mri-dicom-pipeline select --bids --publish --bids-contrast-agent gadolinium
```

* Read `export_status` and `export_reason` in `BIDS/selection_volumes.csv`
  first: files the export leaves out are `omitted` with a reason, for example
  a field map whose readout time is missing (`missing_readout_metadata`) or a
  screenshot or secondary capture (`burned_in_text`, 0.32.0).
  `published` turns `true` only after the `--publish` run that puts the
  visit in the root.
* Set `--bids-contrast-agent` on the first publish if your post-contrast
  scans use a known agent; it is recorded, and changing it later renames the
  post-contrast files.
* A visit whose subject ID has `-` or `_` is refused (`NOT EXPORTED` in the
  log): BIDS labels are letters and digits only.
* Add your own columns to `participants.tsv` and the sessions files, and
  your own text to `README.md` and `dataset_description.json` (for example
  Authors and License); later runs keep them.
* Check the dataset with the BIDS validator before running an app:
  `pip install bids-validator-deno`, then `bids-validator-deno BIDS`.
* Write app outputs outside the root or under `BIDS/derivatives/`, which
  `select` never touches.

## Exporting for a collaborator or a repository

`export` writes a copy of a BIDS root that `select --bids --publish` made, to
give away (guide, ["Exporting a copy to share"](guide.md#exporting-a-copy-to-share)).
Collaborator mode without `--deface` runs anywhere. Public mode and
`--deface` deface every scan, which needs FSL (Linux or macOS) and the
`deface` extra in the same venv:

```bash
"/path/to/venv/bin/python" -m pip install "mri-dicom-pipeline[deface]"
```

(or `".[deface]"` from a checkout; it brings pydeface 2.1.0, numpy and
nibabel). Load FSL before every command that defaces, dry runs included, for
example with `module load FSL`, and check it with `which flirt` and
`echo "$FSLDIR"`. The module's name depends on the cluster: `module avail`
lists it.

**The order for a release:** publish the BIDS root, export it as a job; look at
the images that the report's `burned_in.csv` lists as `look_at` (below); when it
was defaced, look at its contact sheets and flagged pages and record a decision
for each, then release it; then give the copy away.

**Where the key lives (0.27.0).** Keep the keys in a lab folder outside the
project, that the lab group can read and other users can't, for example
`/path/to/lab/export_keys/`. Make it once (`LABGROUP` is your lab's group; the
`2` makes new files take the folder's group):

```bash
mkdir -p /path/to/lab/export_keys
chgrp LABGROUP /path/to/lab/export_keys
chmod 2750 /path/to/lab/export_keys
```

`export` gives a new key, its lock and its marker the folder's group and mode
`0640`. It refuses a key that users outside its group can read (with the
`chmod 640` command that fixes it), and warns, on the console and in
`export.log`, when the folder is readable by them. The reports stay
owner-only.

```bash
sbatch --job-name=select_bids --constraint=cpu4mem16a --cpus-per-task=4 --output=%x_%j.out --signal=B:TERM@120 \
    --wrap 'exec "/path/to/venv/bin/mri-dicom-pipeline" select --project-root /path/to/study --bids --publish --modalities T1,FLAIR --subjects /path/to/cohort.csv --output-root /path/to/study/BIDS'
```

`export` copies only what this run left current, so run it without `--session`
and let it finish. Give a root one subject list and one set of modalities: a
`select` run with others changes what is current there.

Check the inputs first; a dry run writes nothing and takes no lock. Without
defacing it runs on any node. With defacing, run it where FSL is loaded: it
refuses, naming what is missing, as the job would.

```bash
mri-dicom-pipeline export --mode dua --project-root /path/to/study --bids-root /path/to/study/BIDS \
    --output /path/to/share/lab_b --name "MRI study, collaborator copy" --renumber --key /path/to/lab/export_keys/lab_b_key.csv \
    --demographics /path/to/demographics.csv --sex-column sex --birth-date-column birth_date \
    --measure /path/to/scores.csv --measure-column score --measure-name SDMT --dry-run
```

Then run it as a job. `--workers` copies, and defaces, that many visits at
once. Start the command with `exec`, so that Slurm's `--signal` reaches it
and a job stopped at its time limit removes its unfinished copy ([Slurm time
limits](#slurm-time-limits)):

```bash
sbatch --job-name=export --constraint=cpu4mem16a --cpus-per-task=4 --output=%x_%j.out \
    --signal=B:TERM@120 \
    --wrap 'exec "/path/to/venv/bin/mri-dicom-pipeline" export --mode dua --project-root /path/to/study --bids-root /path/to/study/BIDS --output /path/to/share/lab_b --name "MRI study, collaborator copy" --renumber --key /path/to/lab/export_keys/lab_b_key.csv --workers "$SLURM_CPUS_PER_TASK"'
```

Public mode, or `--deface`, needs FSL loaded in the job, so write a job
script, for example `export_public.sbatch`, and submit it with
`sbatch export_public.sbatch`:

```bash
#!/bin/bash -l
#SBATCH --job-name=export_public
#SBATCH --constraint=cpu8mem64a
#SBATCH --cpus-per-task=8
#SBATCH --output=%x_%j.out
#SBATCH --signal=B:TERM@120
module load FSL  # before set -u: some module scripts read unset variables
set -euo pipefail
exec "/path/to/venv/bin/mri-dicom-pipeline" export --mode public --project-root /path/to/study \
    --bids-root /path/to/study/BIDS --output /path/to/share/public_release \
    --key /path/to/lab/export_keys/public_key.csv --workers "$SLURM_CPUS_PER_TASK" \
    --demographics /path/to/demographics.csv --sex-column sex --birth-date-column birth_date
```

* **The copy is a full copy** of every scan it exports: give `--output` the
  disk space of the BIDS root's exported visits.
* **The name** (0.27.0): without `--name`, as in the public job above, the
  copy is named `MRI <modalities>, public release <N>` (or `collaborator
  release <N>`), N counting this report root's earlier releases of the mode;
  the console prints it, and a dry run shows it first.
* **Defacing** registers pydeface's template to each visit with `flirt`, on
  copies of about 1 mm; its time grows with the scans' size, and `--workers`
  defaces that many visits at once. The console counts the scans defaced, by
  type (and those defaced by their own template registration after a rigid
  one failed, or registered alone), and those left out, by reason; the run
  still exits 0. A second export repeats every registration.
* **Look at the listed images before you share or approve a copy** (0.33.3).
  When the console says `Look at before sharing`, open
  `Reports/export/<date_time>/burned_in.csv`: each row with `outcome`
  `look_at` is an exported image whose headers have a sign of a screenshot or
  another capture, which a real scan can have too. `export` is its name in
  the copy. Open it in an image viewer. If it shows text, do not share the
  copy: leave the image out with `--withhold` and `--withhold-run`, as for a
  rejected scan (next point), and export to a new folder (guide, ["No
  screenshots in a BIDS root"](guide.md#no-screenshots-in-a-bids-root)).
* **A defaced copy waits for your QC** (0.25.0; a decision per sheet and per
  flagged page since 0.27.0) in `.awaiting_qc_<name>` beside `--output`; the
  job's log ends with the commands. In `Reports/export/<date_time>/qc/`:
  **look at every contact sheet** (`sheets/`, 50 sessions a sheet, each scan's
  mid-sagittal slice and side view as released) **and every flagged page**
  (`flagged/`, the sessions whose defacing needed a closer look;
  `flagged.csv` says why). A tile that looks wrong: its full page is
  `qc/<study code>_<date>.png`, and `files.csv` maps the export label to the
  study code and date. Then, on any node, record a decision for each sheet
  and each flagged page, and release:

  ```bash
  mri-dicom-pipeline export --approve <run ID> --sheet 1 --approved-by "A. Name" --project-root /path/to/study
  mri-dicom-pipeline export --approve <run ID> --page sub-012/ses-02 --approved-by "A. Name" --project-root /path/to/study
  mri-dicom-pipeline export --reject <run ID> --sheet 7 --reason "what you saw" --project-root /path/to/study
  mri-dicom-pipeline export --qc-status <run ID> --project-root /path/to/study
  mri-dicom-pipeline export --approve <run ID> --approved-by "A. Name" --project-root /path/to/study
  ```

  The last one releases the copy only when every sheet and flagged page is
  approved and none was rejected. It reads every file of the copy again, so run
  it as a job for a large one. **A rejection is final for the run:** look at the
  rest too, list the scans to leave out in a CSV (`export_name`, their names in
  that run's `files.csv`), run `export --discard <run ID>`, export again with
  `--withhold rejected.csv --withhold-run <run ID>`, and check the new run's
  sheets. `export --qc-sheets <run ID>` makes a run's sheets again (it needs
  the `plots` extra; not FSL).
* **It takes `select`'s lock on the BIDS root:** a `select` run on that root
  is refused while it runs, and it is refused while one runs.
* **The console prints counts only** and the two folders: the copy, and the
  private report `Reports/export/<date_time>/`, which maps each file to its
  source (`files.csv`). Keep the report and the key with the study's private
  files; give away only the copy.
* **Use one key file per recipient,** and a new one for a release that
  should number its subjects 1 to N. Reusing a key keeps each subject's
  label, so two exports made with it can be linked.
* **Exit 1 means nothing was released,** and the key is unchanged: either the
  leak check found something (the console says which check fired, and the
  report's `leaks.csv` names the files), or every scan was left out
  (`omitted.csv` gives the reasons).
* **Rerunning:** the output folder must not exist, or be empty. A stopped or
  failed run leaves nothing to delete, unless the job was killed outright
  (`kill -9`, out of memory, a node that went down). Then, while no `export`
  is running:
  1. If the finished copy is there after all, at `--output` or as
     `.awaiting_qc_<name>` beside it, the run was killed in its last moments.
     Delete nothing: `Reports/export/.building_<date_time>` is the only record
     of that copy.
  2. Otherwise look in `Reports/export/.building_<date_time>`, the unfinished
     report, for a `release.json`. If it is there, the run had already locked
     its key file: first run `export --discard <run ID>` (`run_id` in that
     file), which frees the key and needs that folder.
  3. Delete two folders: `.building_<name>` beside `--output`, the unfinished
     copy, and `Reports/export/.building_<date_time>`. With defacing the
     report can hold working images that show faces. While it is there, the
     check of exports already shared ([Upgrading to
     0.33.2](#upgrading-to-0332)) says `NOT COMPLETE`, because it can't tell
     what that run exported.

  If the folders are gone and the key is still locked (`export` says that a
  run "waits for its QC approval", and `--discard` that there is no such run),
  delete the marker `.<key file>.awaiting_qc` beside the key file.

## Explicit reconversion

A complete session is never reconverted automatically. To reconvert one, for
example after a dcm2niix upgrade:

```bash
mri-dicom-pipeline convert --force-reconvert --session S001/20260725
```

It refuses a folder holding files that are not in its inventory and names
them; move them elsewhere first. If the reconversion fails or comes out
partial, the complete folder stays in place, and `session_status.csv` shows
the failed attempt in `last_attempt_status` and `last_attempt_folder`.

Since 0.29.0 a reconversion files scans that don't cover the whole brain in
`partial_coverage/<TYPE>/`. A session converted earlier has them in its type
folders, so reconverting it moves them, and their volume and candidate IDs
in `select`'s reports change with their paths. A `selection_overrides.csv`
row that names one of them, or a `none` row that saw it, becomes stale: that
modality is `review_required` (`override_stale`) until it is reviewed again
(`review`, then `review --apply`).

## After a crash

A run killed partway through (a node failure, `kill -9`, a power cut aside)
leaves intent files in `Reports/.state/intents/`. The next run of the same
command resolves them before planning and logs each action as `RECONCILED`:

* a half-done folder swap is rolled back to the previous folder;
* an unfinished copy is removed, and the work is redone;
* a folder that was published but not yet recorded is kept only after every
  file in its inventory is checked to be present at its recorded size;
* anything else is left untouched with a `recover:` issue (see above).

`run_history.csv` counts the resolved operations in `reconciled`. A
`--dry-run` lists the same actions as `WOULD RECONCILE` and changes nothing.
Power loss with unflushed disk caches is outside what recovery guarantees.

## Recovery from a corrupt state index

The state index is `Reports/.state/index.json`; each save keeps the previous
one as `index.json.bak`. If `index.json` cannot be read, the run uses the
backup plus the newer journals, logs an error, notes
"state recovered from index.json.bak" in `run_history.csv`, and moves the
unreadable file aside to `index.json.corrupt-<run id>` at its next save. If
neither file can be read, the run stops (exit 2) and names both files: restore
`Reports/.state` from a backup.

If the state folder is lost entirely, or a run points at the wrong
`--report-root`, the next runs rebuild state from the receipts in the
published folders: each canonical ZIP is hashed once and its extraction and
NIfTI folders are adopted after the file check. Nothing is extracted or
converted again, but hashing takes time on a large project.

## When prepare stops on the set-aside record

`prepare` keeps the machine columns of the set-aside folders' CSVs (where each
ZIP came from, when it was set aside) in `Reports/.set_aside_record.json`,
and each finished run copies it to `Reports/.set_aside_record.json.bak`
(guide, ["Held ZIPs"](guide.md#held-zips)). If the record cannot be read, is
cut short, is not JSON or has the wrong shape, `prepare` and `prepare
--dry-run` stop at once with exit 2 and one line, for example:

```text
ERROR: The set-aside record Reports/.set_aside_record.json cannot be used (it is not valid JSON; it may be cut short); prepare changed nothing. To go on, copy Reports/.set_aside_record.json.bak over it, or, to start a new record, delete it (a new record gives every waiting ZIP the folder it waits in now as its original_folder)
```

Nothing has moved: `Uploads/`, the three set-aside folders, their CSVs, the
record and the state are as they were. Choose one:

1. **Restore the backup** (usual): copy `Reports/.set_aside_record.json.bak`
   over `Reports/.set_aside_record.json` and rerun `prepare`. Every ZIP keeps
   its `original_folder` and `set_aside` as the last finished run left them.
   If the last run was killed after it set ZIPs aside, those few get the folder
   they wait in now as `original_folder` (a ZIP below
   `UNKNOWN_SUBJECT/S003/` still has its subject in that folder's name).
2. **Start a new record:** delete `Reports/.set_aside_record.json` and rerun.
   Every waiting ZIP's `original_folder` becomes the folder it waits in now,
   and `set_aside` that run's time. Notes stay. The error says when there is
   no `.bak` to restore.

A missing record is never an error; a lasting read error (permissions, a
failing disk) needs fixing first, as for any file in `Reports/`.

## Upgrading to 0.33.5

Corrections of how `select` tells a T1 before contrast from one after it.
**`select` reads every session's DICOM headers again, once,** whatever release
you come from, because the scans' names are never kept. If you have not run
0.33.2, 0.33.3 or 0.33.4 on the cluster yet, go straight to this release, and
the headers are read once for all of them.

* **From a release before 0.33.4,** read its section below too, and from one
  before 0.33.2 do first what "Upgrading to 0.33.2" says, above all its check
  of the exports you already shared.
* **Every visit is published once more** (rules revision 16), in the default
  layout and in a BIDS root. `export` takes a BIDS root of 0.33.4 as before,
  but its T1 labels are the old ones until you run `select --bids --publish`.
* **Which labels change, 1: exams in which every series has the contrast agent
  tag.** The tag then says nothing about one scan, and no scan's name was
  read, so a `T1 PRE` and a `T1 POST` both went to review as the `T1`
  (`contrast_unknown` or `repeat_needs_review`). The names decide now:

  | The scan's name | Before | Now |
  |---|---|---|
  | says pre, `SAG T1 PRE` | `T1`, unknown, review | `T1`, pre |
  | says post, `SAG T1 POST` | `T1`, unknown, review | `T1_POST`, post |
  | says nothing, `SAG T1` | `T1`, unknown, review | the same |

  `contrast_evidence` is `description` instead of `agent_tag_exam_wide`. A
  bolus time still comes before the name. A FLAIR, T2, SWI, QSM or GRE that is
  named post now gives way to one of the same tier that is not, as in other
  exams. If a second exam of the same day has no evidence of its own, its
  scans are now timed against the named scans of the first one: a T1 from an
  hour after them becomes a `T1_POST`, where it was presumed precontrast.
* **Which labels change, 2: words in a name.** This concerns any scan whose
  contrast its name decides:

  | In the name | Before | Now |
  |---|---|---|
  | a brand: `DOTAREM`, `MULTIHANCE`, `PROHANCE`, `MAGNEVIST`, `OMNISCAN`, `CLARISCAN`, `ELUCIREM`, `VUEWAY`, `EOVIST` | nothing | post |
  | `T1CE`, `W/ CON` (`W CON`, `WITH CON`) | nothing | post |
  | `NO` before one of these brands, `T1 NO DOTAREM` | nothing | pre |
  | `W/ CON AND W/O CON`, in either order | pre | nothing |
  | `POST FOSSA`, `POST OP`, `POST OPERATIVE` | post | nothing |
  | the same with a word for pre, `T1 POST OP W/O CONTRAST` | post | pre |
  | `PRE POST OP`, `PRE POST FOSSA`, without an "and" between them | nothing | pre |
  | `PRE OP`, `PRE OPERATIVE` | pre | nothing |
  | the same with a word for the agent, `T1 PRE OP GAD` | pre | post |
  | `POST PRE OP`, without an "and" between them | nothing | post |
  | `PRE OP AND POST OP` | post | nothing |

  "Nothing" means that the rest decides: a bolus time, an agent tag, the
  timing, or the presumption that an exam without any evidence is
  precontrast. So a `T1 POST FOSSA` usually moves from `T1_POST` to `T1`, or
  goes to review. A `T1 PRE OP` usually stays the `T1`, or goes to review when
  its timing does not decide. Other scans of the exam can change with such a
  scan when they were timed against it.
* **To see what changed,** compare the `T1` and `T1_POST` rows of
  `selection.csv` before and after. A review decision that names a scan which
  moved to the other role goes stale (`override_stale`) and puts that role
  back up for review.
* **No session needs a new conversion.** The converted file stays in its
  folder `Niftis/.../T1/` or `T1_POST/` until the session is converted again:
  take the role from `selection.csv`, not from that folder's name.

## Upgrading to 0.33.4

Marked pictures no longer get in the way of real scans, a contrast tag that
contradicts the scan's name is reported, and `export` lists more kinds of
images to look at. **`select` reads every session's DICOM headers again, once,**
whatever release you come from: the header cache keeps the signs it found, not
the header values, so a new sign needs the headers. If you have not run
0.33.2 or 0.33.3 on the cluster yet, go straight to this release, and the
headers are read once for all three.

* **From a release before 0.33.2,** do what "Upgrading to 0.33.2" below says
  first, above all its check of the exports you already shared.
* **Every visit is published once more** (rules revision 15), in the default
  layout and in a BIDS root. Run `select --bids --publish` again, without
  `--session`, before the next `export`, which refuses a BIDS root of an
  earlier release.
* **Which results change, 1: marked pictures.** This concerns only visits that
  hold both a volume marked `burned_in_text` and one that is not marked. The
  real scan is selected where it used to wait for review beside the picture or
  lose to it. In the default layout the picture then leaves the role folder.
  Three less common changes:
  * A real scan that lost to a picture can turn out to need review itself.
  * A real scan that was marked by mistake no longer competes with an
    unmarked one, so a poorer scan can be selected in its place. It still
    counts as a scan when an unmarked map or reformat was made from it, or
    when only a part of it is marked.
  * A role whose only scan is a marked one is `missing` now if a real scan of
    another role would be worse off with it.

  Each role that a picture was set aside from has the new warning
  `burned_in_text_set_aside` on its row. A map (ADC, EADC, QSM or minIP) can
  also change because its source did, without this warning on its own row.
* **Which results change, 2: images made from a map.** This concerns any visit
  with a reformat (`ImageType` `REFORMATTED` or `MPR`) of an ADC, EADC or minIP
  image, or a projection (such as `MIP`) of an ADC, EADC or QSM map, whether
  anything is marked or not. The map is selected where it used to wait for
  review beside the reformat or the projection. A role that has only a reformat
  is `missing`. It was reported before, most often as `selected`, but no file
  was ever copied for it, so no image leaves an output folder. If the role also
  has a map that cannot be tied to the selected scan, it waits for review.
* **To see what changed,** compare `selection.csv` before and after:
  `outcome`, `candidate_id`, `n_candidates`, `reasons` and `warnings` can
  differ.
* **`exclude` rows you wrote for such images can stay.** They are not stale,
  whether the image is set aside or not. You no longer need new ones for a
  picture, a reformat or a projection beside a real map. A `choose` row that
  names a reformat still holds too, and still copies no file.
* **`contrast_tag_name_disagree` is a new warning.** No contrast phase and no
  selection changes with it. To go through the scans that have it, run
  `mri-dicom-pipeline review --warnings contrast_tag_name_disagree`.
* **`burned_in.csv` can be longer.** A picture that was set aside is listed
  as `left_out` too, and `look_at` has four more kinds of image: a modality
  other than MR, an unusual `ConversionType`, grey levels of 8 bits or fewer
  in 16-bit pixels, and an Enhanced MR image without an orientation (guide,
  ["No screenshots in a BIDS root"](guide.md#no-screenshots-in-a-bids-root)).
  What `export` leaves out for these signs does not change.

## Upgrading to 0.33.3

`export` now lists the exported images whose headers have a sign of a
screenshot or another capture, too little to leave them out, so that someone
looks at them before the copy is shared (guide, ["No screenshots in a BIDS
root"](guide.md#no-screenshots-in-a-bids-root)). What is selected, published
and exported does not change.

* **From a release before 0.33.2,** do what "Upgrading to 0.33.2" below says
  first, above all its check of the exports you already shared. Its header
  read and its republish then also do what this release needs.
* **`export` refuses a BIDS root published by 0.33.2.** Run `select --bids
  --publish` again, without `--session`, then `export`. It publishes every
  visit of the BIDS root once more, because each visit's manifest now names
  the signs of its images; the scans and their names stay as they are. The
  default layout is not published again.
* **From 0.33.2, `select` reads no DICOM headers again,** except for sessions
  with Enhanced MR images, whose signs 0.33.2 did not read.
* **Before you share the next copy,** look at every image with `outcome`
  `look_at` in `burned_in.csv` of the export's report. `export --dry-run`
  says how many there will be. The file's rows of scans that were left out
  have `outcome` `left_out`. Its new columns, `outcome` and `export`, are the
  last ones.
* **Copies you shared before are not listed.** The check of 0.33.2
  (`burned_in_check.py`) finds only images that are left out now. To see
  which images of an earlier copy have a sign, export the same subjects again
  and compare `files.csv` in the two reports. Match the scans by
  `source_sha256`, the content of the file, because names can change from one
  release to the next. Look at two kinds of image in the earlier copy: those
  the new `burned_in.csv` lists, and those whose `source_sha256` is not in
  the new report at all. The latter are no longer exported, so no list names
  them. (A report from before 0.29.1 has no `source_sha256`: look at every
  map in that copy.)
* **If an `export` was ever killed outright,** delete the folder it left in
  `Reports/export/` before you run the check of 0.33.2 (["Exporting for a
  collaborator or a repository"](#exporting-for-a-collaborator-or-a-repository),
  "Rerunning").

## Upgrading to 0.33.2

* **Check the exports you already shared, before the first `select --bids
  --publish` of this release.** Until 0.32.0 a picture described like a map
  (`ADC`, `SWI`, `TOF MRA`, ...) could be exported as that map, and until
  this release a workstation's capture stored as an MR image still could
  (guide, ["No screenshots in a BIDS
  root"](guide.md#no-screenshots-in-a-bids-root)). Until its visits are
  published again, the BIDS root still says which scan each defaced file of
  an export made before 0.29.1 came from; after that, such a file can only
  be looked at. The check reads the project and the private reports of its
  past exports, changes nothing, and writes three CSV files to a folder
  outside the project:

  ```bash
  python tools/realdata/burned_in_check.py --project-root /path/to/project --private /path/to/private_folder --read-headers
  ```

  `--read-headers` reads the extracted DICOM headers of the sessions
  prepared before 0.33.2; on a large project that takes as long as
  `select`'s first header pass. Without it their files count as not checked.
  Add `--report <folder>` for each report kept outside `Reports/export/`.
  The last line and the exit code say how it ended:

  | Last line | Exit code | What to do |
  |---|---|---|
  | `RESULT: CLEAR` | 0 | Nothing: every exported image was checked, and none came from a marked scan |
  | `RESULT: FOUND` | 3 | Open the files of `burned_in_exported.csv` in the shared copy and look at them |
  | `RESULT: NOT COMPLETE` | 4 | Nothing was found, but this is no all-clear: open the files of `burned_in_unchecked.csv`, and see the lines above it for a report whose list of files is not whole |

  `burned_in_exported.csv` names each file, the export report it is in, what
  became of that export (`release`: `ok` for an export without defacing;
  `approved`, `awaiting_qc` or `discarded` for a defaced one, of which only
  an approved one was released), and why its source was marked.
  `burned_in_unchecked.csv` gives the reason for each file (`why`) and the
  marked scans of its visit to compare it with (`marked_in_visit`). Most
  often it is `not_traced`: no file in the project now has the content that
  was exported. That happens with a defaced scan of an export made before
  0.29.1 whose visit was published again since, and with a visit that was
  prepared or converted again after it was published. The scans that are
  there now can't say what such a file was, so look at the file.

  A report counts as not whole when its `files.csv` is empty or cut short
  (`options.json` holds the number of files). The files missing from it are
  not listed anywhere: look through that export itself.
* **Do not rely on a result of this check from 0.32.0 to 0.33.1.** It ended
  with 0 for exports made by 0.18.0 to 0.29.0 without having matched any
  file.
* **The first `select` or `summarize` reads every session's DICOM headers
  again,** for the two fixes below. This can take hours on a large project;
  a run that is stopped keeps the sessions it has read. From a release before
  0.29.6 this is the one pass that 0.29.6 asks for, not a second one.
* **`select --publish` republishes every visit once** (rules revision 14). A
  T1 named `W_O CONTRAST`, `W O CONTRAST` or `W/0 CONTRAST` (or another of
  the spellings in the guide) moves from `T1_POST` to `T1`, and other scans
  of its exam can change with it when their contrast came from their timing.
  Compare the two roles in `selection.csv` before and after. A review
  decision that excluded such a scan as `T1_POST` puts that role back up for
  review. No session needs a new conversion, but the converted file stays in
  its folder `Niftis/.../T1_POST/` until the session is converted again:
  take the role from `selection.csv`, not from that folder's name.
* **`export` refuses a BIDS root published by an earlier release.** Run
  `select --bids --publish` again, without `--session`, then `export`. The
  root loses the captures it held; `burned_in.csv` in the export's report
  lists them, with the reason `workstation_capture`. Look through that list
  once: a real map in it is worth reporting. (Since 0.33.3 these rows have
  `outcome` `left_out`.)

## Upgrading to 0.33.1

A ZIP without images (a structured report, a Siemens `PhoenixZIPReport`
series, raw data, spectroscopy) no longer fails `convert` and no longer keeps
its visit waiting in `select` (guide, [What "converted"
means](guide.md#what-converted-means)).

* **Run `convert --retry-failed` once** if `issues.csv` has a `convert:` issue
  `No valid NIfTI volumes produced` for such a ZIP: a failed conversion is
  not tried again by itself. Then run `select`.
* Nothing else is converted, selected or published again.

## Upgrading to 0.33.0

Only `prepare` changes, and only how it names unnamed ZIPs. Some archives
export an exam as one ZIP per series and keep the exam's StudyInstanceUID in
each. Earlier releases took the second ZIP for a re-export of the first and
held it. Now a ZIP that shares a session's study but none of its series is
another part of the exam and takes the next `_N` name (guide, ["Exams
downloaded one scan at a time"](guide.md#exams-downloaded-one-scan-at-a-time)).

* **Run `prepare --dry-run`, then `prepare`.** Unnamed ZIPs that an earlier
  release held for this reason are read again where they wait, named and
  prepared. `CHECK THESE NAMES` lists each with the note `another part of
  the exam in session ...`.
* **A held ZIP that already has a session name needs a rename.** An earlier
  release could name such a ZIP like its session (`S001_20260725.zip`) and
  then hold it with `Different DICOM contents for an existing session`.
  `prepare` never changes a name of that form. In
  `HELD_FOR_REVIEW/Subjects/S001/` give it any other name, for example
  `again.zip`, and run `prepare`: it gets the next free `_N`. There is usually
  one for each visit. A ZIP held there because it is a changed export of the
  same scan gets the same name again, and stays held.
* **Then run `convert` and `select`** as usual. A visit that was published
  from its first ZIP only is evaluated again with all of them.
* **Nothing else is redone.** The header facts of the ZIPs still in the upload
  folders are read once more, a sample of each. Prepared sessions keep their
  names, no session is extracted or converted again, and `select` keeps its
  version.

## Upgrading to 0.32.0

Screenshots, secondary captures and scanned documents: pictures stored in an
exam whose pixels can show a name, an ID or a date (guide,
["No screenshots in a BIDS root"](guide.md#no-screenshots-in-a-bids-root)).

* **Check the exports you already shared,** with the script of 0.33.2 or
  later (["Upgrading to 0.33.2"](#upgrading-to-0332)): the one of this
  release missed the exports of 0.18.0 to 0.29.0.
* **`select --publish` republishes every visit once.** No decision changes.
  A marked scan gets the warning `burned_in_text`, and a BIDS root loses the
  marked scans it held.
* **`export` refuses a BIDS root published by an earlier release.** Run
  `select --bids --publish` again, without `--session`, then `export`.
* **Install this release before the first `select` after 0.29.6 if you can.**
  That run reads every session's DICOM headers again, and with 0.32.0 it
  reads the `BurnedInAnnotation` tag in the same pass. If the headers were
  already read by 0.29.6, they are not read again: sessions prepared before
  0.32.0 are then checked by object class and image type, `select` and
  `export` say for how many visits, and `prepare --force-reextract` reads
  the tag for them (it extracts the ZIPs again and converts nothing).
* **No pixel is read.** A picture that no header fact marks is not found.
  Look at what you share.

## Upgrading to 0.31.0

Only `summarize` changes, and no count changes (see `CHANGELOG.md`). Nothing
needs running.

* **The image check.** `summarize` on the master data now measures four
  numbers on each counted scan of `T1`, `T1_POST`, `T2`, `FLAIR`, `DWI`, `SWI`
  and `GRE`, and lists the scans unusual for their type, 2D or 3D, and field
  strength in `data/flagged_scans.csv` (guide,
  ["The image check"](guide.md#the-image-check)). A flag is a warning only:
  no command reads it.
* **The first `summarize` takes longer,** once: it reads every checked image,
  about ten minutes for 2,000 scans on one CPU (an estimate; a cluster's
  shared storage can be slower), with a progress line every 30 s, under
  `select`'s lock as before. `--workers N` reads N uploads at once (default
  `min(4, SLURM_CPUS_PER_TASK)`). The numbers are kept in
  `Reports/.image_check_cache/`, so later runs read only new scans. To keep
  a run short, give `--no-image-check`.
* **It needs numpy,** which the `plots` extra brings. Without it the check is
  skipped and the summary says so.
* **Scripts that read a summary folder:** on the master data `data/` has two
  more files, `flagged_scans.csv` and `image_measures.csv` (their header only
  when the check did not run), listed in `criteria.json`'s `data.files` after
  `listed_sessions.csv` and counted in the `Data:` line; `criteria.json` has an
  `image_check` key after `protocol_check`; `summary.txt` gains the Image
  check block after the Protocol check block. A `select` folder's summary is
  unchanged.
* **`Reports/` has a new folder,** `.image_check_cache/`. It can be deleted at
  any time; the next `summarize` measures again.

## Upgrading to 0.30.0

Nothing needs running, and nothing is republished: the selector version
stays `0.29.6+rules13`.

* **`select`'s `protocol_change` names four more things:** `tr_ms`, `te_ms`,
  `ti_ms` and `flip_deg`, when a modality's selected scan differs from the
  one of the subject's previous session by more than 5%. The next `select`
  writes them; expect more filled cells than before. No decision reads the
  column.
* **`summarize` lists the scans with unusual settings** (guide, ["The
  protocol check"](guide.md#the-protocol-check)): open
  `data/protocol_odd_scans.csv` in the newest summary folder and look at its
  scans. It is a list to check by hand, not a verdict: a scan from another
  scanner or a sub-study can be on it for a good reason.
  `data/protocol_settings.csv` shows every value of every scan type and why
  it is usual or odd.
* **Scripts that read a summary folder:** `data/protocol_settings.csv` and
  `data/protocol_odd_scans.csv` are new, the `Data:` line counts two more
  files, `criteria.json` has a `protocol_check` key after `protocol_names`
  and lists the two files in `data.files` after the protocol names, and
  `summary.txt` gains the Protocol check block after Protocol names. Every
  other file is as before.
## Upgrading to 0.29.6

* **The first `select` or `summarize` reads every session's DICOM headers
  again.** What a series name says about contrast is read from the headers,
  and the names themselves are never kept. This can take hours on a large
  project; later runs use the cache as before. A run that is stopped keeps
  the sessions it has read.
* **`select --publish` republishes every visit once** (rules revision 13).
  Scans can move between `T1` and `T1_POST`, and a scan whose name no longer
  decides can go to review as `contrast_unknown`. Compare the two roles in
  `selection.csv` before and after.
* **A T1 needs no reconversion:** `select` decides its contrast itself, also
  when the scan is in the wrong one of `Niftis/.../T1/` and `T1_POST/`.
* **Siemens SWI scans of a `t2_swi3d` or `t2_swi2d` protocol** were filed in
  `T2/`. Convert those sessions again
  ([Explicit reconversion](#explicit-reconversion)) to have them in `SWI/`,
  `SWI_PHASE/` and `SWI_MINIP/`.

## Upgrading to 0.29.5

* **`select --publish` republishes every visit once** (rules revision 12).
  Going straight from an older release to this one republishes once, not once
  per release. Only visits whose exam is in two or more uploads can change
  their scans or outcomes.
* **An `exclude` row now also holds for the same image in another upload** of
  the exam. If you excluded one copy only because the other was the one to
  keep, add a `choose` row for that one.

## Upgrading to 0.29.4

* **Session folders prepared before 0.29.4 on Linux** can be opened only by
  the person who ran `prepare`. To let the project's group read them, that
  person runs:

  ```bash
  find /path/to/study/DicomExtracted/Subjects -mindepth 2 -maxdepth 2 -type d ! -perm -g+rx -exec chmod g+rx {} +
  ```

* **New session folders have the mode your umask gives.** With the usual
  `umask 022` every account that can reach the project can read the raw
  DICOM files, dates and head images included; 0.29.3 kept them to the
  person who ran `prepare`. To keep them to the project's group, put
  `umask 027` in the job script before `prepare`, or close the project's top
  folder to others:

  ```bash
  chmod o-rwx /path/to/study
  ```

* **`select --publish` republishes every visit once** (rules revision 11). A
  QSM map whose source is in review now asks for a review too.

## Upgrading to 0.29.3

* **Run `prepare` first.** It forgets each failed session whose ZIP was
  deleted (`Forgot failed session ...` in its log), so the date's other
  uploads can be selected. A ZIP that failed with `UID is not a transfer
  syntax` needs `prepare --retry-failed`. Then `convert` and `select`.
* **`select --publish` republishes every visit once** (rules revision 10).

## Upgrading to 0.29.2

* **`select --publish` republishes every visit once** (rules revision 9). The
  images change only in a visit with an `exclude` row for a QSM map or a
  processed SWI image: the map now stays out, as the row says.
* **`select --overrides FILE` stops when the file is not there.** A script that
  names the default file before the first decision must drop the option.

## Upgrading to 0.29.1

Only `export` changes; `select` republishes nothing.

* **A public release made before 0.29.1 with both `--demographics` and
  `--measure`** may hold the exact ages of a subject who is 90 or older at a
  test but at no visit. Run the same export again with `--dry-run`: its
  `Ages:` line counts the subjects who are 90 or older. Count the subjects of
  the release whose sessions file gives an age of 90:

  ```bash
  awk -F'\t' 'FNR > 1 && $3 == "90" {print FILENAME}' /path/to/release/sub-*/sub-*_sessions.tsv | sort -u | wc -l
  ```

  When the dry run counts more, replace the release.
* **`--withhold` with a run made before 0.29.1** refuses when a scan of the
  list is no longer in the BIDS root under its old name. See
  [The QC approval](guide.md#the-qc-approval) in the guide.

## Upgrading to 0.29.0

`convert` now files scans that don't cover the whole brain in
`partial_coverage/<TYPE>/` inside the session folder, such as the orbit
series of a brain and orbits exam (guide, ["Scans that don't cover the whole
brain"](guide.md#scans-that-dont-cover-the-whole-brain)). See `CHANGELOG.md`.

* **Nothing is moved or reconverted.** Sessions converted before 0.29.0 keep
  their layout. Only new conversions, and explicit reconversions, use the new
  folder.
* **The first `convert` after the upgrade rewrites every scan list once.**
  This means each subject's `sessions_scan_info.csv` and the combined one, now
  with six coverage columns at the end. Any real run does it, even with
  nothing to convert. For an older conversion the columns are computed from
  its NIfTI headers and sidecars, which are the same files a scan-list rebuild
  reads (one sidecar and one header per published file). No DICOM object is
  read and no image moves. A dry run writes nothing.
* **`select` republishes nothing.** It reads every existing conversion as
  0.28.0 did, so each visit is `unchanged`. `summarize`'s numbers do not
  change.
* **New conversions carry a `coverage` block in every sidecar**, so their
  BIDS manifests list other sidecar hashes than 0.28.0 would have. A new
  conversion is published as new in any case. `export` never copies the block.
* **A scan in `partial_coverage/`** has a different path, so a different
  volume and candidate ID, from what 0.28.0 would have given it. `select`'s
  outcomes, reasons and roles do not change; where scans tie on every ranked
  fact it may name the other of two identical copies or another equal
  runner-up (guide, same section).
* **Scripts that list a session's scans** by `Niftis/Subjects/*/*/<TYPE>/`
  miss the partial ones. Use `sessions_scan_info.csv` (its `file` column has
  the path) or a recursive search.
* **`--force-reconvert` of an older session** moves its partial scans and so
  changes their IDs (see [Explicit reconversion](#explicit-reconversion)).

## Upgrading to 0.28.0

Only `summarize` changes, and no count changes (see `CHANGELOG.md`). Nothing
needs running: the next `summarize` draws the new plots.

* **The protocol names.** `summarize` now reads each counted scan's sidecar
  for the scanner's protocol name, and draws `protocol_names_<modality>` for
  each listed modality with a session (guide, ["The protocol
  names"](guide.md#the-protocol-names)). On the master data this reads one
  small file per scan counted: expect under a minute more on a cluster (an
  estimate), with a progress line every 30 s while it reads. On a `select`
  folder it reads the chosen scans' sidecars in the output root, so
  summarize a published output root; a folder of reports only skips the
  figures and says why.
* **Each name in three stages:** raw, cleaned, then final, its synonyms in
  one spelling (`axial`, `ax`, `tra` ... as `ax`) and its words in any order.
  The figures count the final names. To check the stages, read
  `data/protocol_names.txt`, a text table of each modality's final names with
  their cleaned and raw names under them; `summary.txt`'s new Protocol names
  block counts them, after `Scanners`.
* **Before sharing,** look at `plots/deidentified/protocol_names_*.png` and
  `tables/protocol_names_*.csv`: they show the final names used by 5 or
  more subjects, free text typed at the scanner, with dates and long numbers
  removed. `plots/`, `data/protocol_names.csv` and `data/protocol_names.txt`
  hold every name: keep them private, like the rest of `plots/` and `data/`.
* **Scripts that read a summary folder:** `tables/protocol_names_<modality>.csv`,
  `data/protocol_names.csv` and `data/protocol_names.txt` are new; `data/` is
  no longer CSV files only, and the `Data:` line reads `N files in data/`
  (it read `N CSV files`). `criteria.json` has a `protocol_names` key after
  `data`, its `data.files` lists the new files, and the `Data:` and `Plots:`
  lines count them. `summary.txt` gains the Protocol names block. Every other
  file of `tables/` and `data/` is as before.

## Upgrading to 0.27.0

Only `export` changes (see `CHANGELOG.md`): a defaced copy is approved sheet by
sheet, `--name` is optional, and the key may live in a lab folder. `prepare`,
`convert`, `select`, `review` and `summarize` write what 0.26.0 wrote.

* **Install** with the `deface` and `plots` extras where you export:
  `"/path/to/venv/bin/python" -m pip install ".[deface,plots]"` from the
  checkout. The contact sheets need matplotlib.
* **A copy that waits from 0.25.0 or 0.26.0** keeps waiting: 0.27.0 releases it
  only once its contact sheets are made and every sheet and flagged page is
  approved. Make them from its report and its waiting folder, without building
  again, as a job for a large copy (it reads every released scan once; no FSL):

  ```bash
  sbatch --job-name=qc_sheets --constraint=cpu4mem16a --cpus-per-task=4 --output=%x_%j.out --signal=B:TERM@120 \
      --wrap 'exec "/path/to/venv/bin/mri-dicom-pipeline" export --qc-sheets <run ID> --project-root /path/to/study --workers "$SLURM_CPUS_PER_TASK"'
  ```

  Then look at the sheets and flagged pages, record the decisions and release
  it ([Exporting for a collaborator or a
  repository](#exporting-for-a-collaborator-or-a-repository)).
* **Scripts** that approved a copy right after its build must record a
  decision for each sheet and flagged page first; `--approve` alone refuses
  until then. Scripts that read `options.json` find `name`, the name used, and
  `qc_review`, the counts of the sheets and flagged sessions.
* **Moving a key into the lab folder:** only when no copy built from it waits
  (no `.<key>.awaiting_qc` file beside it), as a waiting copy records where its
  key is. Then:

  ```bash
  mv /path/to/private/public_key.csv /path/to/lab/export_keys/
  chgrp LABGROUP /path/to/lab/export_keys/public_key.csv
  chmod 640 /path/to/lab/export_keys/public_key.csv
  ```

  and give the new path to `--key`. A key the group can read was refused
  before 0.27.0; one that other users can read still is.

## Upgrading to 0.26.0

Only `summarize` changes, and no count changes (see `CHANGELOG.md`). Nothing
needs running: the next `summarize` draws the new plots.

* **The reference CSV.** On the master data, `summarize` now reads
  `sessions.csv` for a `listed` line in the Pipeline status block,
  `data/listed_sessions.csv` and `timelines_not_processed.pdf`, the listed
  sessions not processed yet (guide, ["Summarizing the
  study"](guide.md#summarizing-the-study)). If `prepare` runs with
  `--reference-csv`, `--subject-column` or `--date-column`, give the same to
  `summarize` as `--reference-csv`, `--reference-subject-column` and
  `--reference-date-column`: `prepare` records none of them. Without the
  file, `summarize` still runs and says `none: no reference CSV ...`.
  Don't add these options to a `select` folder's `summarize` job: they are
  refused with `--output-root`.
* **Scripts that read a summary folder:** `tables/sessions_follow_up.csv`
  has the bins `1` to `19` and `20+`, and `1 session`, `<1 y`, `1-2 y` ...
  `19-20 y` and `20+ y` (until 0.24.1 to `10+` and `10+ y`); the subjects
  are the same. `tables/sessions_at_least.csv` and
  `data/listed_sessions.csv` are new, and the `Data:` and `Plots:` lines
  count them. Every other file of `tables/` and `data/` is as before.

## Upgrading to 0.25.0

`export` is ready for a first release. `prepare`, `convert`, `select`, `review`
and `summarize` write what 0.24.1 wrote, and nothing is republished. One thing
changes in `review --apply` and `summarize --measure`: subject IDs that are
numbers are compared exactly, so two IDs of 16 digits or more that differ only
in their last digits are no longer taken for one. Shorter IDs match as before.

**Before the next export:**

* **Publish the BIDS root again** with `select --bids --publish`, without
  `--session`, if its last `select` run was older than 0.21.0, was stopped, did
  not publish or had `--session`. `export` refuses such a root, as it can't
  tell which visits are current.
* **Close the older reports and keys to others** (Linux and macOS): `export`
  refuses a key or a `Reports/export/` folder that others can read.

  ```bash
  chmod 700 /path/to/study/Reports/export
  chmod 600 /path/to/private/public_key.csv
  ```

* **Job files** for public mode or `--deface` work as they are, but the copy
  now waits for `export --approve` ([Exporting for a collaborator or a
  repository](#exporting-for-a-collaborator-or-a-repository)). A script that
  expects the output folder right after the job must approve first.
* **Delete the copies made by 0.18.0 to 0.24.0** that you meant to share, and
  export again. Those versions could export a visit that was no longer
  selected, and could keep the face of a head that moved between two scans on
  one grid, or within a 4D scan. Their keys can be reused, unless a label in
  one is also a study code: then `export` says so.

More scans can be left out than before, each with its reason: a scan or a 4D
volume whose head is not where its mask expects it. `CHANGELOG.md` lists every
change.

## Upgrading to 0.24.0

`summarize` says **session** for one subject's scans on one date (a visit
until 0.23.0) and **upload** for one prepared ZIP (a session until 0.23.0),
in everything it writes or prints (guide,
["Summarizing the study"](guide.md#summarizing-the-study)). No count changes.
Nothing needs running: the next `summarize` writes the new names, and the
summary folders already written keep theirs.

* **Scripts that read a summary folder** need the new names:
  `data/sessions.csv` (was `visits.csv`), `data/pipeline_uploads.csv` (was
  `pipeline_sessions.csv`), `sessions_follow_up` (was `visits_follow_up`) in
  `tables/` and `plots/`, and the renamed columns and values. `CHANGELOG.md`
  lists every one. `data/qualifying_subjects.csv` is unchanged, so
  `select --subjects` reads it as before.
* **Job files** can keep `--visits-from`, `--visits-to` and `--min-visits`:
  they still work, with the same meaning. The new names are
  `--sessions-from`, `--sessions-to` and `--min-sessions`.
* **The second line of `summary.txt`** is the Included line, for example
  `Included: All data; 127 subjects with 1043 sessions`, and the words it
  replaced follow as the `counted:` line. The `scope:` and `shared sittings`
  lines keep their leading words. On a `select` folder the data set is named
  after the folder (`Selected cohort`); `--data-name` gives another name.
* **Plots** with two or more panels letter them A, B, C, and their subtitles
  name a panel by its letter.

`select`, `prepare`, `convert`, `review` and `export` are unchanged:
`selection.csv` keeps its `session` and `sessions` columns, and nothing is
republished.

## Upgrading to 0.23.0

Run `convert` on the 8-CPU node with `--workers 8`. On its first run,
it adds scan descriptions to existing conversions with valid, matching
extractions. It does this by sampling headers per series and publishing
new sidecars and receipts with the original images. It also generates
the private `sessions_scan_info.csv` files. You can stop the run and
restart it. A run interrupted during publishing is reconciled at the
next `convert` startup. Before that recovery, `select` and master
`summarize` report `recovery_open` for the affected session.
To update just named sessions, pass `--session SUBJECT/SESSION`. A later
run without `--session` picks up other eligible publications.

The next `select --publish` republishes visits with updated receipts
once. `select` and master `summarize` share the cache and refresh only
the NIfTI volume facts when the cached extraction header facts still
apply. Reconversion with an unchanged extraction uses the same rule.
For a changed or unusable extraction, restore or prepare the input and
explicitly reconvert the session to add the descriptions.

## Upgrading to 0.22.0

The first `prepare` after upgrading reads the start of every damaged ZIP
still in `CORRUPTED_FILE/` once. It adds `exam_date` and `exam_status` to
`corrupted_file.csv` and keeps existing notes. Later runs read a ZIP's
start again if the copy changes or a read failed. They update the statuses
from the current state and reference CSV.

## Upgrading to 0.21.0

0.21.0 brings selection rules revision 8, for the output root to agree with
the current selection: holds, `not_current.csv`, decisions that remember what
the reviewer saw, `--audit` hashing, a clock across midnight and one scanner
per sitting. Install it and run the usual commands, `prepare` and `convert`
before `select`:

* **The first `select --publish` republishes every visit once,** because
  each visit's `selection.json` now names `selector_version`
  `0.21.0+rules8`; the next run reports every visit unchanged.
* **The first `select` may report held visits as not ready:** a converted
  session with an open `prepare` or `convert` hold is now `source_not_ready`
  (`held by prepare`, `held by convert: ...`), and the run exits 2 until the
  hold is resolved. `not_current.csv` lists any published visit folder that
  is not in the current selection, the held ones among them; the folders
  stay.
* **`select` and `summarize` read again, once, the header-cache entries of
  sessions whose times are more than 12 h apart** (an exam that crossed
  midnight), to put them on one clock; every other entry is kept as it is.
  Whichever runs first does this; the other finds it cached.
* **`selection_overrides.csv` gains `seen_candidates`** the next time
  `review --apply` writes to it. Rows written before have none and work as
  before. A file that chooses and excludes one candidate now stops `select`:
  delete one of the two rows.
* **Decisions that can change:** in a session whose series are more than
  12 h apart (repeat order and contrast timing); in a visit whose sessions
  share a StudyDate and StudyTime but no (manufacturer, model, field
  strength) among their `ORIGINAL` series, now separate sittings; and a
  `none` row with `seen_candidates` once an eligible candidate is new. Every
  role row of a joined visit gains `sessions_one_sitting`.
* **`summarize`** has a `shared sittings` line and writes
  `data/shared_sittings.csv` on the master data; its `pipeline_status` plot
  has two more causes, `held by prepare` and `held by convert`.
* **`prepare` and `convert`** are unchanged, apart from `--audit` hashing a
  folder before adopting it; `export` is unchanged.

## Upgrading to 0.20.0

0.20.0 changes only where `prepare` sets ZIPs aside (owner request,
2026-12-14): each of `HELD_FOR_REVIEW/`, `CORRUPTED_FILE/` and `DUPLICATES/`
keeps its ZIPs in `Subjects/<ID>/` and lists them in a CSV beside it (guide,
["Held ZIPs"](guide.md#held-zips)). Install it and run the usual commands:

* **Run `prepare --dry-run` first** to see the counts. Its summary gives one
  line per folder for the ZIPs that would move, such as
  `     12  ZIPs in HELD_FOR_REVIEW outside Subjects/ would move into Subjects/<ID>/`,
  and each new hold's destination with its subject folder. On the cluster,
  `tools/realdata/held_zips_summary.py` prints the counts from the job's
  output without any path or ID.
* **The first `prepare` moves every set-aside ZIP into `Subjects/<ID>/`,**
  opening none (none in `DUPLICATES/` is ever read): the ID in a ZIP's name,
  or for an unnamed ZIP its folder's name when `sessions.csv` lists it,
  otherwise `Subjects/UNKNOWN_SUBJECT/<its folder's name>/` with the hold "no
  subject folder" (`HELD_FOR_REVIEW/b/S003/a.zip` becomes
  `HELD_FOR_REVIEW/Subjects/UNKNOWN_SUBJECT/S003/a.zip`). The folder keeps the
  name it was uploaded under, so adding `S003` and its date to `sessions.csv`
  still releases the ZIP, as in 0.19.0, with no hand move.
  Issues, cached holds and cached headers follow the ZIPs, so nothing is
  read again because it moved. A named ZIP whose name is taken in its
  subject folder stays where it is with a clash reason; an unnamed one, or a
  copy in `DUPLICATES/`, takes ` (2)`.
* **It writes the three CSVs** (`held_for_review.csv`, `corrupted_file.csv`,
  `duplicates.csv`), and then rewrites them at the end of every run. For the
  ZIPs it moved in, `original_folder` is the `Uploads/` path the old layout
  mirrored, and `set_aside` is that run's date and time (0.19.0 kept no
  earlier time). It keeps the CSVs' other columns in
  `Reports/.set_aside_record.json`, with a copy from the last finished run in
  `.set_aside_record.json.bak`; only your notes are read back. If the record
  is ever damaged, `prepare` stops before changing anything (see "When prepare
  stops on the set-aside record").
* **It deletes the emptied batch folders** in the three folders, and from
  then on each subject folder once its last ZIP leaves. A folder that holds
  another file stays; the log counts them.
* **`convert`, `select`, `summarize` and `export` are unchanged.** Nothing is
  converted or republished: selection manifests keep `selector_version`
  `0.19.0+rules7`. `summarize` counts the same ZIPs in each folder.

## Upgrading to 0.19.0

0.19.0 brings selection rules revision 7: the sessions of a visit that come
from one sitting (the same StudyDate and StudyTime, as separate exports of
one exam keep them) are analysed as one exam. Install it and run the usual
commands:

* **The first `select` republishes every visit once,** because each
  visit's `selection.json` now names `selector_version` `0.19.0+rules7`, so
  plan a long run. The next run reports every visit unchanged.
* **Visits of more than one session have their headers read once more,**
  to record each session's sitting in the header cache (as a hash and an
  offset in seconds; the hash of StudyDate and StudyTime can be reversed by
  trying every date and second, so the cache holds them in that form, as
  the guide's privacy list says since 0.21.0). Visits of one
  session keep their cache entries as they are. Whichever of `select` and
  `summarize` runs first does this reading; the other finds it cached.
* **`prepare`, `convert`, `summarize` and `export` are unchanged.**
* **Decisions that can change** are in visits of several sessions from one
  sitting only; visits of one session, and two studies on one day (each its
  own StudyTime), keep theirs:
  * a scan in two of the sessions is a duplicate copy, so an automatic
    choice (`decided_by` `duplicate_copy`) can replace a
    `repeat_needs_review`;
  * a repeat split across the sessions is ordered by its scan times, so
    the rule's recommendation can change;
  * a post-contrast scan exported alone can be `post` by `agent_tag` where
    it was `unknown` (`agent_tag_exam_wide`), and timing compares the
    scans across the sessions.
* **`review`'s timeline** shows the sessions of one sitting under one
  heading, in minutes from the sitting's first series, with the scanner's
  series numbers.
* Before publishing, run `select` without `--publish` into a new folder
  (`--output-root`) and compare its `selection.csv` with the current one, so
  that every changed decision is seen before the files change.

## Upgrading to 0.18.0

0.18.0 adds the `export` command (above). Install it and run the usual
commands; nothing else changes:

* `prepare`, `convert`, `select`, `review` and `summarize` work as before,
  and nothing is republished: each visit's `selection.json` still names
  `selector_version` `0.14.0+rules6`.
* **To deface** (`export --mode public` or `--deface`), install the `deface`
  extra into the venv and load FSL ([Exporting for a collaborator or a
  repository](#exporting-for-a-collaborator-or-a-repository)). Nothing else
  needs it.
* **`.bidsignore`'s `cohort/` and `summary/` lines become `cohort` and
  `summary`.** bids-validator-deno 3.0.2 hides a folder only when its line
  has no trailing slash, so a BIDS root holding a `summarize --output-root`
  folder failed validation (`NOT_INCLUDED`). The next `select --bids
  --publish` rewrites the marked block; nothing else in the root changes.

## Upgrading to 0.17.0

0.17.0 changes only `summarize`: its folder layout and four of its plots.
Install it and run the usual commands:

* `select` and `prepare` are unchanged, and nothing is republished: each
  visit's `selection.json` still names `selector_version` `0.14.0+rules6`.
* **`plots/` now holds subject IDs and visit dates,** so share
  `plots/deidentified/`, not `plots/`. `plots/` is for the team: its
  timelines are labelled with the subject IDs and drawn on calendar years,
  one axis for every timeline of the run (from 1 January of the earliest
  year of any visit to 1 January after the latest), and with `--measure` it
  holds the measure timeline. `plots/deidentified/` is the copy to share,
  complete on its own: the timelines labelled `row N`, x in years since the
  first visit, as `plots/` had them until 0.16.1, and every other plot
  copied byte for byte. With `--no-data`, `plots/` holds no timeline and no
  measure timeline, and `plots/deidentified/` is complete as always.
* **`data/` holds the CSV files only:** the timelines labelled with the
  subject IDs moved to `plots/`, and the measure timeline too. Scripts that
  read them from `data/` read them from `plots/`.
* **`summary.txt`'s Plots and Data lines change.** The Plots line counts the
  files in `plots/` and in `plots/deidentified/`, for example
  `Plots: 31 written in plots/ (subject IDs and visit dates; timelines: 8 PDFs, 30 pages; measure timeline: 1 page), 29 in plots/deidentified/ to share, with their tables in tables/`;
  the Data line counts the CSV files only and ends
  `share summary.txt, tables/ and plots/deidentified/ only`. `criteria.json`'s
  `data.files` lists `data/`'s CSV files only.
* **The measure block's `span at 90 d` line is now cumulative,** as the
  funnel: `any: 52, 1+ y: 50, 2+ y: 41, 5+ y: 23` where 0.16.1 gave the bins
  `<1 y`, `1-2 y`, `2-5 y` and `5+ y`. The span panel of each
  `measure_pairs_<key>` plot counts the same way, so a set inside another
  never has a higher bar, and `tables/measure_pairs_*.csv`'s span bins are
  renamed `any`, `1+ y`, `2+ y` and `5+ y`. `data/measure_subjects.csv`'s
  span flags follow: `<set>_span_any`, `_span_1y_plus`, `_span_2y_plus` and
  `_span_5y_plus`.
* **A box is filled only for a scan recorded as 3D:** on the master data an
  acquisition with no type in its header no longer draws a filled ("3D")
  box. The legend's word for the hollow box is `not 3D` (2D, or no type in
  the header), no longer `2D only`. This reaches `timelines.pdf`, the
  seven-modality timeline and the scan sets' timelines, in both folders.
* **A scan set's timeline draws only the visits with the set,** so each lane
  shows the visits its label counts (`3 visits with the set · 1.7 y`); its
  follow-up line runs from the first of them to the last.
* Summary folders written before 0.17.0 keep their layout: their `plots/` is
  the copy to share, and their `data/` holds the timelines with the IDs.

## Upgrading to 0.16.1

0.16.1 changes only how `summarize` draws its timelines. Install it and run
the usual commands:

* `select` and `prepare` are unchanged, and nothing is republished: each
  visit's `selection.json` still names `selector_version` `0.14.0+rules6`.
* `summarize`'s timelines colour each box by its modality, the same in
  every timeline: FLAIR is now green (it was orange), and in a scan set's
  timeline the third row takes its modality's colour (T2 stays aqua). A
  box waiting for review on a `select` folder has a dark gray outline.
* The problem timeline draws a visit's marks side by side, and a new
  session whose `prepare` failed once, as another problem. The measure
  timeline keeps every group's name on the page.
* summary.txt, `tables/` and the `data/` CSV files are unchanged.

## Upgrading to 0.16.0

0.16.0 changes only `summarize`. Install it and run the usual commands:

* `select` and `prepare` are unchanged, and nothing is republished: each
  visit's `selection.json` still names `selector_version` `0.14.0+rules6`.
  Two of `prepare`'s texts (the `date:` note and the too-far hold) moved
  into functions, byte for byte as before, so
  `tools/realdata/held_zips_summary.py` and the issues already in the state
  read as they did.
* `summarize` on the master data gains three plots of what holds data back:
  `pipeline_status` (the sessions not in the summary by cause and who acts
  next, and the ZIPs not prepared by category and the folder they wait in),
  `date_gaps` (how far the DICOM StudyDate is from the ZIP-name date, and the
  ZIP-name date from the reference CSV) and `timelines_problems.pdf` (the
  subjects with a problem visit, also in `data/` with their IDs). Its
  Pipeline status block gains a `held, why` line under `ZIPs waiting`, and
  with criteria its Result block a `once fixed` line when more subjects could
  qualify once every problem visit did.
* `summarize --output-root` on a `select` folder gains `select_outcomes`: its
  Availability block as one bar per modality, the reviews in the review
  gray.
* Scripts that read `tables/` get the new tables, `pipeline_status.csv`,
  `date_gaps.csv` and `select_outcomes.csv`, each with a fixed set of rows;
  the `Plots:` and `Data:` lines count the new files. The other tables and
  the `data/` CSV files are unchanged.

## Upgrading to 0.15.0

0.15.0 changes only `summarize`. Install it and run the usual commands:

* `prepare`, `convert` and `select` are unchanged, and nothing is
  republished: each visit's `selection.json` still names `selector_version`
  `0.14.0+rules6`.
* `summarize` has a seventh scan set, `3D T1 + FLAIR + T1_POST` (key
  `t1_flair_t1post`): a 3D pre-contrast T1, a FLAIR and a T1_POST at one
  visit, 2D or 3D. It gets everything the other sets get: a block in
  `summary.txt`, a row of the `scan_sets` plot, a bar of
  `modality_combinations`, its timeline `timelines_t1_flair_t1post.pdf`,
  and with `--measure` a `measure_pairs_t1_flair_t1post` plot and a bar in
  each step of the `measure_spans` plots. `--measure-sets` now defaults to
  all seven.
* `T1_POST` joins the default modalities: `summary.txt` gets a `T1_POST`
  block after `T1`, and `scan_quality` and `protocols` a `T1_POST` row. On a
  `select` folder whose `select` did not list `T1_POST`, the block and the
  set are left out, with the reason.
* A new timeline, `timelines_modalities.pdf`, shows T1, FLAIR, T2, DWI, SWI,
  QSM and T1_POST at every visit, one lane per subject, 18 lanes a page. On
  a `select` folder it is drawn only when `select` listed all seven. The
  `Plots:` and `Data:` lines count it as one more PDF.
* Scripts that read `data/subjects.csv`, `data/visits.csv`,
  `data/measure_*.csv` or `tables/` get the new set's columns and rows, at
  the end of the set columns: `set_3d_t1_flair_t1_post`,
  `set_3d_t1_flair_t1_post_visits` and `_span_days`, `t1_flair_t1post_*`,
  and the `3D T1 + FLAIR + T1_POST` rows. The other columns keep their names
  and order.

## Upgrading to 0.14.0

0.14.0 brings selection rules revision 6: the 3D T1 tiers take slices up to
1.5 mm. `prepare` and `convert` are unchanged. Install it and run the usual
commands:

* `prepare` and `convert` do nothing new, and `select` reads no DICOM header
  again: the rules use the sizes already in the header cache.
* The next `select --publish` republishes every visit once, because each
  visit's `selection.json` now names `selector_version` `0.14.0+rules6`.
  Only the visits whose decisions change get other files; every other visit
  keeps its images and sidecars, and only its reports, manifest and receipt
  are rewritten. A profile that sets no tiers of its own (such as one with
  only a name, a version and `repeat_policy`) takes the new limits, so its
  `profile_sha256` changes too; one that sets its own T1 tiers keeps them.
* Decisions that change, and why: many scanners make 3D T1s with pixels
  under 1 mm and slices of about 1.4 mm (often 0.94 x 0.94 x 1.40 mm).
  Revision 5 took 3D T1 slices up to 1.3 mm only, so these were in the
  `any` tier, below every 2D T1. Now they are in the 3D tiers:
  * A T1 or T1_POST chosen as `selected_fallback` in tier `any` is
    `selected`, in `3d_ir_gre` (T1_POST: `3d`); the scan is the same. A 3D
    gradient-echo T1 without an inversion pulse moves to `3d_gre` and stays
    `selected_fallback`.
  * Where a 2D T1 or T1_POST was chosen over such a scan, the 3D scan is
    now chosen, `selected`, and the folder's image changes.
  * Within a tier the finer scan still wins: a 1.0 mm 3D T1 before a
    1.4 mm one (`decided_by` `native`).
  * A choice that waited for review because such scans tied in `any` may
    now be decided by the tier. A few visits may go to review instead: two
    copies of one 3D T1 that now lead the ranking are compared, and copies
    that differ go to review (`duplicate_copies_differ`).
* Overrides keep their meaning: they name scans, not tiers. A `choose` still
  selects its scan (its `tier` column may now read `3d_ir_gre`), and an
  `exclude` still leaves its scan out, though the rules may now pick another
  of the remaining scans. A review still open may now be decided by the
  rules: its row in `selection.csv` reads `selected` or `selected_fallback`
  with a `decided_by` such as `tier`, its folder gets the image, and a new
  review sheet no longer lists it. Make a new sheet after this run; a line
  of an older sheet still applies, as an override, if you apply it.
* `summarize` has a new quality bin, `3D <=1.5 mm`, between `3D <=1.3 mm`
  and `3D coarser`: in `summary.txt`, the `scan_quality` and `chain_quality`
  plots and tables, and `data/visits.csv`. Scans of 1.31 to 1.5 mm that were
  `3D coarser` are in it. Scripts that read the bins need the new name.
* Before publishing, run `select` without `--publish` into a new folder
  (`--output-root`) and compare its `selection.csv` with the current one, so
  that every changed decision is seen before the files change.

## Upgrading to 0.12.0

0.12.0 folds `cohort` into `summarize`: `summarize --output-root DIR`
describes a `select` output folder, and the criteria options (`--require`,
`--min-visits`, `--min-interval`, `--max-interval`, `--min-span`) work on it
and on the master data (see "Summarizing the study"). Install it and run the
usual commands: nothing is extracted, converted or published again, and
`select --publish` reports every visit `unchanged` (`selector_version` stays
`0.6.0+rules5`). The header cache is unchanged, so `summarize` stays warm.

* A job that runs `cohort` exits 2 with one line naming its replacement:
  change `cohort --output-root DIR` to `summarize --output-root DIR`, keeping
  the criteria. With no criteria at all, add `--min-visits 1` to get
  `cohort`'s result block. `--plot-modalities` is now `--modalities`.
* Its folder is `DIR/summary/<date_time>/`, not `DIR/cohort/<date_time>/`.
  The subject list is `data/qualifying_subjects.csv` (was
  `cohort_subjects.csv`), and `subjects.csv` and `visits.csv` moved into
  `data/`. Delete old `cohort/` folders when you no longer need them.
* A BIDS root's `.bidsignore` gains one line, `summary/`, at the next
  `--publish`.
* Summaries of the master data gain the `counted:` and `criteria:` lines,
  the subject timelines, and `row` in `data/subjects.csv`; a session that
  belongs to no visit is `not_identified` in `data/pipeline_sessions.csv`.
* The scan sets are six (3D T1, and 3D T1 + FLAIR with T2, SWI, DWI or QSM),
  in the summary, the plots, `--measure` (whose default is now all six) and
  `data/` (four more `set_*` columns). The default modalities are T1, FLAIR,
  T2, DWI, SWI and QSM. Visits per subject run to 10+, and follow-up from one
  visit to 10+ years. `modalities_by_year` is gone; `combinations` is
  `modality_combinations`; the measure's two plots are one per scan set and
  one per minimum span. Scripts that read those tables need the new names.

## Upgrading to 0.10.0

0.10.0 adds the `summarize` command and the plots of `summarize` and
`cohort` (see "Summarizing the study"). Install it with the `plots` extra,
as shown there, and run the usual commands: nothing is extracted, converted
or published again, and `select --publish` reports every visit `unchanged`
(`selector_version` stays `0.6.0+rules5`). The header cache `select` filled
is `summarize`'s too, so the first `summarize` reads only the sessions
converted since. `cohort` reads a `selection.csv` written by 0.8.0 or 0.9.0.

## Upgrading to 0.9.0

0.9.0 adds the `cohort` command (`summarize --output-root` since 0.12.0, see
"Summarizing the study"). Install it and run the usual commands: nothing is
extracted, converted or published again, and `select --publish` reports every
visit `unchanged` (`selector_version` stays `0.6.0+rules5`). Each `select` run
now also writes
`selection_run.json` beside `selection.csv`. `cohort` on a `selection.csv`
written by 0.8.0 or older works, with a warning that the run record is
missing. A BIDS root's `.bidsignore` gains two lines, `selection_run.json`
and `cohort/`, at the next `--publish`.

## Upgrading to 0.8.0

0.8.0 sets copies of prepared sessions aside in `DicomUploads/DUPLICATES/`
(see "Where held ZIPs wait"), and lays out the review pages so that they
read well in LibreOffice Writer as well as in a browser. Install it and run
the usual commands. The first `prepare` sets aside the copies already
waiting in `Uploads/` or `HELD_FOR_REVIEW/` from its cache, reading none of
them; nothing is extracted or converted again, and `select --publish`
reports every visit `unchanged` (`selector_version` stays `0.6.0+rules5`).
Sheets made by 0.7.0 still apply; make a new sheet for the new pages.

## Upgrading to 0.7.0

0.7.0 adds the `review` command (see "Reviewing selection.csv"); prepare,
convert and select are unchanged. Install it and run the usual commands:
`select --publish` reports every visit `unchanged`, because each visit's
`selection.json` still names `selector_version` `0.6.0+rules5`, and the header
cache is kept. `review` is optional: overrides written by hand keep working.

## Upgrading to 0.6.0

0.6.0 brings selection rules revision 5, which leaves fewer choices to a
person; prepare and convert are unchanged. Install it and run the usual
commands:

* `prepare` and `convert` do nothing new, and `select` reads no DICOM header
  again: the rules use facts already in the header cache.
* The next `select --publish` republishes every visit once, because each
  visit's `selection.json` now names `selector_version` `0.6.0+rules5`. Only
  the visits whose decisions change get other files.
* Decisions that change, and why:
  * T1s that were left to a person become selected: T1-FLAIRs filed under
    `FLAIR/`, T1 SPACE or CUBE and 2D T1 gradient echoes (`family_by_label`),
    and T1s whose contrast phase timing now decides (`contrast_evidence`
    `timing` or `time_order`). Dark-fluid SPACE FLAIRs labelled T2 become the
    FLAIR.
  * Some visits whose T1 was `missing` get it back: a scanned contrast
    document captured before the exam had made their precontrast T1
    postcontrast. A few decisions go to review the other way round, when
    that document was the only evidence for them.
  * Ties that a wrong contrast phase had broken go to review
    (`order_unreliable`), or the precontrast scan wins.
* Warnings: `contrast_timing_unconfirmed` and `family_by_label` are new (see
  "Reviewing selection.csv").
* Before publishing, run `select` without `--publish` and compare its
  `selection.csv` with a copy of the old one, so that every changed decision
  is seen before the files change.

## Upgrading to 0.5.0

0.5.0 changes what `select` copies into the structural folders; no decision
changes. Install it and run the usual commands:

* `prepare` and `convert` do nothing new: no ZIP is hashed again and no
  session is converted again.
* The next `select --publish` republishes every visit once, because each
  visit's `selection.json` now names `selector_version` `0.5.0+rules4` (the
  log's END line counts them as `published`). The files a visit keeps are
  byte-identical copies, as before; reslices, projections, secondary images,
  other echoes and companions leave `T1/`, `T1_POST/`, `T2/` and `FLAIR/`. A
  folder that holds files not in its inventory is refused as usual.
* In `selection.csv` the decisions, reasons and warnings are unchanged;
  `n_files` counts the files in each folder, so 1 for a structural folder.
* With `--bids` no exported file changes: a structural run was already one
  file. The reason on a structural scan's derived images reads
  `derived_not_exported` instead of `no_bids_mapping`.
* The first `prepare` rewrites the reason of every named ZIP held as
  "Subject/date absent from reference CSV" so that it shows the DICOM
  StudyDate: it reads each one's header sample once and caches it. A ZIP held
  for a date mismatch before 0.5.0 is not read again while it is unchanged, so
  it keeps its reason until it is renamed or replaced; new date-mismatch holds
  say whether the DICOM date is listed.

## Upgrading to 0.4.0

0.4.0 changes `prepare` only. Install it and run the usual commands:

* Nothing is prepared, converted or published again: `prepare` hashes no ZIP
  it already knows, `convert` converts nothing, and `select --publish`
  reports every visit `unchanged` (selection manifests keep
  `selector_version` `0.3.0+rules4`).
* The first `prepare` sets aside the ZIPs that 0.3.0 left held in `Uploads/`:
  those that cannot be read (and have not changed for an hour) to
  `CORRUPTED_FILE/`, the rest to `HELD_FOR_REVIEW/`. It reads none of them
  again to do so; their issues follow them. Run `prepare --dry-run` first to
  see where each would go.
* A ZIP that 0.3.0 recorded as `failed` for ZIP-level damage ("Damaged or
  unreadable ZIP", "File is not a zip file") stays cached as failed: it is
  held and moved once its size or time changes, or at a run with
  `--retry-failed`.

## Rolling back to 0.1.0

Reinstall 0.1.0 and point it at a new, empty `--report-root`; 0.1.0 refuses a
schema-3 index. With empty state, 0.1.0 re-prepares and reconverts every
session it finds and replaces folders that hold receipts. ZIPs are not
modified.

## Cleaning up failed work

Nothing deletes failure material automatically:

* `.work/convert_*` folders: working files of failed, partial or interrupted
  conversions;
* `Niftis/.pending/<id>/<session>/<attempt>/`: published partial attempts.

Their paths appear in `issues.csv`. Once a session's `convert:` issue is gone
(it converted, or you accepted the outcome), delete that session's folders
from both places. Keep anything an open issue still points to.

A run that is killed outright (power loss, `kill -9`, a closed terminal
window) can leave `.work/prepare_*` or `.work/convert_*` folders that no
issue names. With no command running, they are safe to delete.

A `.previous_<id>` folder next to a session folder is the old version left by
an explicit re-extraction or reconversion when it could not be deleted (for
example a viewer held a file in it). The new folder is already in place and
recorded. Each later run of the same command tries again and logs a
`CLEANUP` line saying `could not delete the previous folder` until it
succeeds; it never moves the old folder back. A read-only file or folder
inside it is made writable and deleted. Close the program
holding it, or delete the folder yourself while no command is running.

## Slurm time limits

At the time limit, Slurm sends SIGTERM and, after a grace period, SIGKILL. The
pipeline stops in order on SIGTERM (exit 143), and the next run resolves
anything left open. To give it time, ask Slurm to signal the pipeline before
the limit, and start the command with `exec` so the signal reaches it:

```bash
#SBATCH --signal=B:TERM@120
exec mri-dicom-pipeline convert --project-root /path/to/study
```

From 0.4.0, a SIGTERM (or Ctrl+C) also stops `prepare` while it reads the
headers of unnamed ZIPs or plans its work, between two ZIPs, instead of after
the whole scan. Nothing starts; the header cache keeps what was read. Long
naming scans and plans log `Naming scan: N of M unnamed ZIPs read` and
`Planning: N of M ZIPs checked` every 30 seconds. Do not suspend a run with
Ctrl+Z: a suspended run keeps its locks.

## Quota exhaustion

The free-space check sees filesystem free space, not user or group quotas. On
quota-managed storage, a full quota shows up as write failures: the session
fails, nothing is published, and inputs stay in place. Check your quota, free
space, and run the command again.

## Node-local staging

`convert --staging-root` can put working files on node-local scratch. A run
sees only its own node's scratch: working files left on another node's local
disk (for example by a crashed run) are out of its reach, and the cluster may
delete them after the job. Published partial attempts stay in
`Niftis/.pending/`.
