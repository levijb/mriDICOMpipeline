# Changelog

This file starts with 0.24.0. Earlier releases are described in `docs/runbook.md`, one "Upgrading to" section each.

## Unreleased

Documentation only: no command, output or version changes.

### Changed

- **The README** is shorter and starts with a chart of the pipeline and the quick start. Two more charts show how
  `select` chooses a scan and how `export` shares one, and an example shows a `summarize` plot. `tools/docs/diagrams.py`
  draws the charts and `tools/docs/study_plots.py` the plot, from made-up data.

### Added

- **`docs/mri-protocols.md`**: a primer on the scan types the pipeline sorts DICOMs into (T1, T1_POST, T2, FLAIR,
  proton density, DWI with its trace, ADC and EADC maps, T2* GRE, SWI with its phase, processed and minIP images, QSM,
  MRA, MRV, perfusion and localizers): what each shows and is used for, a little of the physics, and how the pipeline
  labels, selects and publishes it, checked against `classify.py` and `select`'s identity, rules and BIDS plan. Linked
  from the README and the user guide.
- **`tools/docs/make_protocol_map.py`** draws the page's figure, `docs/images/mri-protocol-map.svg`, with the
  standard library only.

## 0.33.5

Corrections of the contrast rules, all decided by the owner. Rules revision 16: `select --publish` republishes every
visit once, and the first run reads every session's DICOM headers once more, because the names are never kept. A project
that comes from any older release does each of that once. The BIDS exporter revision stays 6.

### Changed

- **Where every series of an exam has the contrast agent tag, the names decide.** Such a tag says nothing about one
  scan, and the names were not read either, so a `T1 PRE` and a `T1 POST` of that exam both went to review as the `T1`
  (`contrast_unknown` or `repeat_needs_review`). They are the `T1` and the `T1_POST` now, as in the same exam without
  the tag, with the `contrast_evidence` `description`. A scan whose name says nothing is unknown as before, with
  `agent_tag_exam_wide`, and a bolus time still comes before the name. The scans that the names call post are also what
  the scans of another exam of that day are timed against.
- **Nine brand names, `T1CE` and `W/ CON` say that contrast was given.** The brands are `DOTAREM`, `MULTIHANCE`,
  `PROHANCE`, `MAGNEVIST`, `OMNISCAN`, `CLARISCAN`, `ELUCIREM`, `VUEWAY` and `EOVIST`. `CON` counts only behind a with,
  as it did behind a without: `T1 CON` says nothing. `W/ CON AND W/O CON` describes the exam and says nothing. It was
  pre.
- **`POST FOSSA`, `POST OP` and `PRE OP` no longer say anything about contrast,** nor do `POST OPERATIVE` and `PRE
  OPERATIVE`. Another word of the name still counts: `T1 POST FOSSA GAD` and `T1 PRE OP GAD` are post, and `T1 POST OP
  W/O CONTRAST` is pre.

The runbook lists every label that changes.

## 0.33.4

Two improvements from the review of 0.29.6 to 0.33.1 and the four small points of the review of 0.33.3. Rules revision
15 and BIDS exporter revision 6: `select --publish` republishes every visit once, `export` refuses a BIDS root of an
earlier release, and the first run reads every session's DICOM headers once more. A project that comes from any older
release does all of that once.

### Changed

- **A marked picture no longer competes with a real scan** (`burned_in_text`: a screenshot, secondary capture, scanned
  document or workstation's capture). A picture named like a map was a candidate like any scan, so it sent the
  scanner's own map to review (`multiple_derived_for_source`, `derived_unlinked`), tied with a real scan or was chosen
  before it. `select` now decides the real scans of a visit as if it held no marked picture. A picture is used only for
  a role in which the visit has no real scan to select, as before, and only if no real scan is worse off with it.
  Otherwise its row has the fate `excluded` with the reason `burned_in_text`, the row of its role has the warning
  `burned_in_text_set_aside`, and the BIDS manifest and `export`'s `burned_in.csv` list it as left out. A real scan can
  be marked by mistake, so a marked volume counts as a scan, as before, when an unmarked map or reformat was made from
  it or when only a part of the scan is marked. If a real scan that is selected beside the pictures would be lost
  without them, the visit is decided with them. This changes results only in visits that hold both a marked and an
  unmarked volume. A reviewer's `choose` row still takes a picture, and an `exclude` row for one is not stale.
- **`export` lists four more kinds of image to look at**, which it exported without a word: an MR image whose modality
  is not MR (`other_modality`), one with a `ConversionType` such as `SYN` or an unknown one (`other_conversion`), one
  with grey levels of 8 bits or fewer in 16-bit pixels (`grey_8_bits`), and an Enhanced MR image without an orientation
  (`no_position`). They are still exported: these signs never leave an image out.

### Fixed

- **A reformat of an ADC, EADC or minIP image** (`ImageType` `REFORMATTED` or `MPR`) counted as a second map: beside the
  map it sent the role to review, and alone it was reported as the selected map, with nothing copied. It is no candidate
  now, marked or not, as a reformat of a QSM map since 0.29.2, and a role that has only a reformat is `missing`. Rows of
  a reviewer that name one still hold. This changes results in visits without any marked picture too.
- **A projection (such as a MIP) of an ADC, EADC or QSM map** sent the map to review in the same way. The map is
  selected now. A projection without the map is taken as before, and two minIP series still go to review.

### Added

- **The warning `burned_in_text_set_aside`** on the row of a role: a marked volume named like a scan of this role was
  not compared with the others. A real scan marked by mistake is found this way. `review --warnings
  burned_in_text_set_aside` goes through the selected rows.
- **The warning `contrast_tag_name_disagree`**: the contrast tags of a scan (an agent, or the time of the bolus) say one
  thing and its name the other, for example an agent on a `T1 W/O CONTRAST`. The tags decide, as before, and nothing
  said that they were contradicted. It is on the scan's row, on the row of the role it is selected for, and for a T1 on
  both the `T1` and the `T1_POST` row. `review --warnings contrast_tag_name_disagree` goes through them.

### Documentation

- After an `export` killed outright, the runbook says to discard the run first when its report holds a `release.json`.
  Deleting the folder first left the key file locked, and no command freed it.
- To check copies shared before 0.33.3, the runbook says to match scans by `source_sha256`, and to look at images that
  a new export no longer has: no list names those.

### Tests

- A listed image that defacing drops is not in the copy, and so not on the list.
- The test that `prepare` skips a large file of zeros looks at which files are parsed. It measured the time of the whole
  run, and failed on a busy Windows machine (5.3 s with a limit of 5 s).

## 0.33.3

`export` lists the images that someone should look at before a copy is shared. Nothing that is selected, published or
exported changes. BIDS exporter revision 5: `export` refuses a BIDS root of 0.33.2 or earlier, and `select --bids
--publish` publishes every visit of it once more. The default layout is not published again.

### Changed

- **`export` lists the exported images with a sign of a screenshot or another capture.** 0.33.2 leaves an image out only
  when two signs agree, since a real map or reformat can have one, and it said nothing about the others. They are still
  exported. The console now counts them (`Look at before sharing`), also in a dry run, and `burned_in.csv` in the
  private report names each one with its signs. Listed are: an MR image with one of the four signs; a grey one with
  neither settings nor position; an Enhanced MR image that is a workstation's or a capture device's, in colour or 8
  bits, or without TR, TE and scanning sequence; and an image that is stored neither as an MR image nor as a Secondary
  Capture, such as a photograph, that was taken for a map by its name (guide, "No screenshots in a BIDS root").
- `burned_in.csv` has two more columns at its end: `outcome` (`left_out`, or `look_at` for the images above) and
  `export`, the image's name in the copy. `options.json` counts the listed images (`look_at`).
- The manifest of a BIDS visit names the signs of an image that has some (`capture_signs`). They come from `select`'s
  header cache. Only sessions with Enhanced MR images have their DICOM headers read again, because 0.33.2 did not read
  the signs of those.

### Documentation

- The runbook says to delete the folder that an `export` killed outright leaves in `Reports/export/`. It can hold
  working images that show faces, and it keeps the check of exports already shared at `NOT COMPLETE`.

## 0.33.2

Three fixes from an independent review of 0.29.6 to 0.33.1. Rules revision 14 and BIDS exporter revision 4:
`select --publish` republishes every visit once, `export` refuses a BIDS root of an earlier release, and the first run
reads every session's DICOM headers again. A project that comes from a release before 0.29.6 does all of that once.

### Fixed

- **The check of exports already shared could end with 0 without having checked them.** The reports of 0.18.0 to 0.29.0
  do not record which converted file each exported file came from, so `tools/realdata/burned_in_check.py` matched
  nothing and exited 0. It now traces each exported image to its converted file by content: by the hash in the report,
  through the BIDS root it was exported from, or by the exported file's own hash. An image it can't trace, such as one
  exported from a BIDS root older than the exam that is in the project now, is listed in the new
  `burned_in_unchecked.csv` with the reason, also when no scan of its visit is marked. So are the files of sessions
  prepared before 0.33.2 without `--read-headers`. A report whose list of files is empty or shorter than its
  `options.json` says is not taken as whole. In each of these cases the check ends with `NOT COMPLETE` and exit code 4:
  exit code 0 means that every exported image was checked. Runs that ended without making an export don't count.
- **A workstation's capture stored as an ordinary MR image was published and exported as a scan.** Such a series is now
  marked, reason `workstation_capture`, when an object has two of four signs: a header that says it was made or
  digitized outside the scanner (a workstation's `ConversionType`, or the tags of a secondary capture device); pixels
  for display (colour or 8 bits); no scan settings (a TR or TE of 0 and the scanning sequence `RM` count as none); no
  slice position. One of the two must be the first or the second. The `ImageType` values `SCREEN` and `CAPTURE` count
  as a screen save. An image with one of these signs alone is not marked (guide, "No screenshots in a BIDS root").
  Scanners' own images should never have two, but that was checked against the DICOM standard, the vendors' documents
  and a few public headers, not for every scanner. So look once through the `burned_in.csv` of the first export for a
  real map.
- **`W_O CONTRAST`, `W O CONTRAST` and `W/0 CONTRAST` (a zero) were read as with contrast.** They say without, like
  `W/O CONTRAST`, and so do the same words written `W.O`, `W OUT`, `WITH OUT`, `T1W/O`, `W/OCONTRAST` and
  `WITHOUTCONTRAST`. A T1 with such a name moves from `T1_POST` to `T1`, and no longer dates the injection for the other
  scans of its exam. `W/0 AND W/ CONTRAST` names both and says nothing, like `W/O AND W/ CONTRAST`. `W/ CONTRAST` and
  `W/WO CONTRAST` are read as before.

### Changed

- `prepare` writes `burned_in_revision` in a session's extraction inventory: which header facts its marks come from.
- `burned_in_exported.csv` of the check has a last column, `matched_by`, and its console lines about files that were
  not matched now say not checked.
- `select`'s header cache also keeps the signs of a capture that it found in each series, marked or not
  (`capture_signs`). Nothing uses them yet: they are there so that a later list of images with one sign needs no other
  read of every header.

## 0.33.1

### Fixed

- **A ZIP without images kept its whole visit from being selected.** A structured report, a Siemens
  `PhoenixZIPReport` series, raw data or spectroscopy exported alone failed `convert` with `No valid NIfTI volumes
  produced`, `select` then waited for the visit, and no command took the session out. Such a session is now
  `converted` with 0 volumes, without running dcm2niix. Images that give no volume are still an error. Run `convert
  --retry-failed` once for ZIPs that an earlier release failed.

## 0.33.0

An exam exported as one ZIP per series is prepared whole. Only `prepare`'s naming of unnamed ZIPs changes: nothing is
extracted, converted or published again.

### Fixed

- **Only the first ZIP of an exam was prepared when every ZIP carried the exam's own study.** Some archives export one
  series per ZIP and keep the exam's StudyInstanceUID in each. `prepare` took the second ZIP for a re-export of the
  first and held it with the rest. A ZIP that shares a session's study but none of its series is now another part of
  the exam and takes the next `_N` name, noted as `another part of the exam in session 20260725`. ZIPs held for this
  are named and prepared by the next `prepare`; usually one per visit needs a rename first (see "Upgrading to 0.33.0" in
  `docs/runbook.md`).

### Changed

- A ZIP is a re-export of a session, and gets its name, only when it holds at least one series of it. When the series
  of either side are not known, the study alone decides, as before.
- The dry run's `CHECK THESE NAMES` list and `Reports/renamed_uploads.csv` name the parts of an exam.

### Notes

- Tried on a made-up visit of 36 ZIPs with 3,246 images at full size (4 CPUs): `prepare` 8 s, `convert` 26 s, `select`
  4 s. The selections were those of the same exam in one ZIP.
- Limits of one ZIP per scan are in the guide under "Exams downloaded one scan at a time": the brain coverage check has
  no 3D T1 to compare with, a map that carries its own computing time can wait for review, and a ZIP with no images
  holds its visit back (fixed in 0.33.1).

## 0.32.0

Screenshots, secondary captures and scanned documents stay out of what is shared. `select --publish` republishes every
visit once (the rules are unchanged), and `export` needs a BIDS root published by this release.

### Fixed

- **A picture stored in an exam could be exported as a map.** A screen save or a secondary capture described like a
  map (`ADC`, `eADC`, `SWI`, `SWI MinIP`, `QSM`, `TOF MRA`, `MRV`) was labelled, selected or kept as that map,
  published in the BIDS root and copied by `export`. Such a picture can show a name, an ID or a date in its pixels,
  which cleaning headers and defacing do not remove. An export made by an earlier release can hold one, with or
  without defacing: a picture on a grid of its own passed defacing as a scan with `no face in view`, and its session
  was released once someone approved its flagged QC page (tested with the tests' stand-in for FSL, not with FSL
  itself). See "Upgrading to 0.32.0" in `docs/runbook.md` for a read-only check of the exports a project already made.

### Added

- **`prepare` marks them.** Its header pass records, for each series, why its images may hold text: the
  `BurnedInAnnotation` tag says `YES`, the object is a Secondary Capture, an `ImageType` value says screen save, or
  the object is a scanned document (`ConversionType`, modality `DOC`, an encapsulated PDF). The marks are in the
  session's inventory, and the `PREPARED` line counts the marked series. No pixel is read: there is no text
  recognition, so a picture that no header fact marks is not found.
- **`select` warns and leaves them out of a BIDS root.** Every marked volume has the warning `burned_in_text` in
  `selection_volumes.csv`, and so has the role row it is selected for. A BIDS plan omits it (`export_reason`
  `burned_in_text`), whatever it was selected or kept as, and the visit's manifest lists it with its marks. Decisions
  are unchanged, and the default layout still copies what it copied, with the warning.
- **`export` refuses a BIDS root published before this check,** and a root with a visit published before it: run
  `select --bids --publish` again, without `--session`. It counts the scans left out on the console and lists them in
  the private report's new `burned_in.csv`.
- **Sessions prepared before 0.32.0 need no new `prepare`.** Their secondary captures and scanned documents are found
  from the object classes their inventory already records, and screen saves from each converted volume's image type.
  Their `BurnedInAnnotation` tag is read whenever `select` reads their DICOM headers, which the first run after 0.29.6
  does for every session; a session whose headers were read by 0.29.6 already has the tag read by
  `prepare --force-reextract`. `select` and `export` say how many visits were checked without the tag.
- **`tools/realdata/burned_in_check.py`** lists, read-only, the files of past exports that came from a marked scan.

### Changed

- The header cache keeps its version: no header is read again for this release. A cache entry gains the marks of its
  volumes, and the marks found in the headers when they are read.
- `select`'s BIDS exporter revision is 3, and the selector version is `0.32.0+rules13`.

## 0.31.0

`summarize` checks the images and lists the unusual scans for someone to look at. No count changes; `select`,
`export` and the selector version are unchanged.

### Added

- **The image check.** `summarize` on the master data measures four numbers on each counted scan of T1, T1_POST, T2,
  FLAIR, DWI, SWI and GRE: the signal over the noise of the air (`snr`), the signal in the air beyond noise
  (`air_signal_pct`: ghosts, motion and wrap-around), the share of an outer face of the image the head covers
  (`edge_pct`: a head cut off by the edge) and the darkest slice against its neighbours (`dark_slice_pct`, over every
  volume of a 4D scan). Each scan is compared with the scans of its type, 2D or 3D, and field strength: in a group of
  10 or more, a number more than 3.5 robust standard deviations on its bad side of the group's median, and past a least
  difference, is flagged `noise`, `ghosting_or_motion`, `head_at_edge` or `dark_slice`.
- **`data/flagged_scans.csv`**, the sheet of the flagged scans, with each flag's reason in words, how unusual the scan
  is and its NIfTI path, and **`data/image_measures.csv`**, every checked scan's numbers. `summary.txt` has an Image
  check block of counts, and `criteria.json` an `image_check` key with the limits.
- **A flag is a warning only.** Nothing reads the sheet: no scan is chosen, ranked, left out or moved because of it.
  The limits are fixed, so the same data gives the same sheet. They were chosen on computed images, not on a study.
- **`summarize --no-image-check`** skips the check, and **`--workers N`** reads N uploads' images at once (default
  `min(4, SLURM_CPUS_PER_TASK)`, or 1 outside Slurm).
- **`Reports/.image_check_cache/`** keeps each scan's numbers, a file per upload, so a later run reads only new
  scans. The first run reads every checked image: about ten minutes for 2,000 scans on one CPU.
- **The `image-check` extra** (numpy, which the `plots` extra brings too). Without numpy the check is skipped, the
  summary says so, and the two files have their header only.

### Changed

- On the master data `data/` has two more files, and the `Data:` line counts them. A `select` folder's summary is
  unchanged.

## 0.30.0

The protocol check: scans whose TR, TE, inversion time or flip angle is unusual. Nothing is republished (the selector
version stays `0.29.6+rules13`), and no decision changes.

### Added

- **`summarize` lists the scans with an odd setting.** Within each scan type (a modality and a sequence family), a
  scan whose TR, TE, inversion time or flip angle only a few scans share (at most 1 in 20, or one scan) is written to
  `data/protocol_odd_scans.csv`, beside the type's usual values, for someone to look at. Values within 5% are one
  value; a type needs 10 scans, and one where more than 1 in 5 scans would be odd has no usual value and no odd scan.
  `data/protocol_settings.csv` holds every value of every type with its scans, sessions and subjects, and
  `summary.txt` gains a Protocol check block of counts. Both data sets; on a `select` folder the settings come from
  `selection_volumes.csv`. Guide: "The protocol check".

### Changed

- **`select`'s `protocol_change` also compares TR, TE, inversion time and flip angle** (`tr_ms`, `te_ms`, `ti_ms`,
  `flip_deg`) with the subject's previous session, by the same 5%; a setting recorded in one of the two scans only is
  a change. The column is now described in the guide and tested.
- `criteria.json` has a `protocol_check` key and lists the two new files; the `Data:` line counts them.
## 0.29.6

What a series name says about contrast. Rules revision 13: `select --publish` republishes every visit once, and the
first run reads every session's DICOM headers again.

### Fixed

- **T1 scans named "without contrast" were taken as post-contrast.** `W/O CONTRAST`, `WITHOUT CONTRAST`, `NO CONTRAST`,
  `NON-CONTRAST`, `PRE CONTRAST` and `PRE GAD` give `T1` now.
- **An exam's protocol name decided the contrast of all its scans.** `BRAIN WITH CONTRAST` no longer makes a plain T1
  post-contrast. The series description decides; a protocol name counts only when the description says nothing about
  contrast and the protocol names a T1 sequence (`t1_mprage_sag_post`).
- **"With and without" (`W/WO`, `PRE/POST`) says nothing about one scan,** so its timing decides.
- **`T1+CUBE` and `SAG+COR T1` were post-contrast,** because of the `+C`. Only `+C` or `C+` as a word counts.
- **`GD`, `CE`, `C+`, `+ C` and `GADAVIST` are post-contrast words now.**
- **`select` no longer trusts an older `T1_POST/` folder:** a scan there is a T1 unless its phase is post. The contrast
  fixes need no reconversion.
- **Siemens SWI scans of a `t2_swi3d` protocol were labelled T2.** `Mag_Images`, `Pha_Images`, `mIP_Images(SW)` and
  `SWI_Images` are `SWI`, `SWI_PHASE`, `SWI_MINIP` and `SWI`. Sessions converted before need a reconversion for this.

## 0.29.5

From a second review of the whole package: exams that were uploaded twice or in parts, and ways out of an interrupted
approval. Rules revision 12: `select --publish` republishes every visit once.

### Fixed

- **An excluded scan came back through its copy.** With an exam in two uploads, a reviewer's `exclude` of one copy let
  the next `select` publish the identical other one. It now holds for every copy with the same images, for scans,
  reverse b0 images and maps without a source too. A copy the reviewer chose stays chosen.
- **Three uploads of one exam could count as two exams,** which put a pre-contrast T1 a day after the contrast. An
  upload that belongs to two earlier ones now joins them.
- **Uploads whose clocks can't be aligned** were compared as if they had started together. The series time is tried
  when there is no acquisition time; when nothing aligns them, the smaller upload's times are compared only
  with one another, so the contrast phase is never timed from a wrong clock.
- **One map in two uploads, with no source scan,** went to review as two maps. It is one map again.
- **A map that names no source** went to review when its exam was uploaded twice. It goes with the scan of its own
  upload.
- **A series in two uploads without an acquisition time** is recognised as a copy.
- **Two QSM maps, one from the SWI and one from the GRE,** always ask for a review, also when the SWI is in two uploads
  and its map in only one.
- **`export --withhold`** refuses when the visit was converted again and another scan of the same kind could have the
  rejected scan's name now. It withheld whatever had the name.
- **An interrupted approval can always be settled.** `--approve` and `--discard` could each send you to the other. Both
  now say that the release is in place, and that moving its folder away frees the run. A release without a key is no
  longer called "not released" when it is in the output folder.
- **`corrupted_file.csv` never says "delete this ZIP" for another exam** that has the date of a prepared session whose
  own DICOM headers have a different one.
- **`prepare --session` keeps the header facts of the other waiting ZIPs,** so the next full run doesn't open them all
  again.

## 0.29.4

Running on a shared Linux project, `prepare --session`, and reports that said the wrong thing. Rules revision 11:
`select --publish` republishes every visit once.

### Fixed

- **Prepared session folders were readable by their owner only** (mode 0700, whatever the umask). `prepare` now makes
  them with the ordinary umask, as `convert` does. Folders already prepared keep their mode: `docs/runbook.md` has the
  command.
- **`prepare --session` left no other upload alone:** it renamed, set aside and held every subject's ZIPs. It now
  touches only the ZIPs of the named sessions.
- **A QSM map whose SWI or GRE source is in review** was `no_eligible_candidate` (`source_not_selected`), so nobody was
  told to look. It is now `review_required` (`parent_review`), as an ADC map is for its DWI.
- **A damaged ZIP's `exam_status`** compared dates exactly, so an exam prepared under a date a day apart read `not in
  sessions.csv` or `download again`. `--date-tolerance` now counts here too. An exam is `already prepared`
  only when a session has its date, or a near session's own DICOM headers do: another exam a day later is never `delete
  this ZIP`.
- **ADC maps of a BIDS folder had no protocol name** in `summarize --output-root`: their file name ends as the default
  layout's companions do. They are read now.
- **Deleting a folder that can't be opened** (POSIX) ended in a `TypeError` that stopped the run. It is made readable
  and removed, or the real error is reported.
- **On Linux and macOS a refused file operation is reported at once.** It was retried for 30 seconds, which helps only
  against a Windows virus scanner.

## 0.29.3

Sessions that waited for good, and scans that were left out, for a reason that had gone. Rules revision 10:
`select --publish` republishes every visit once.

### Fixed

- **A deleted failed upload no longer blocks its date.** When the only ZIP of a session failed and was then deleted,
  the session stayed in the state as `failed`: `select` waited for it (`source_not_ready`), and a new upload of the
  exam was named as a further session. The next `prepare` forgets such a session, and says so in its log. A session
  that was ever prepared is never forgotten.
- **A DICOM object with a private transfer syntax** (GE's `1.2.840.113619.5.2`) failed its whole ZIP with `UID is not
  a transfer syntax`. Only the check of its pixel data's size is skipped now.
- **A series in two uploads of one exam,** where the archive kept its UID, was seen as one series with several
  outputs, and its role went to review or stayed empty. Each session now has its own record of it, so the copies are
  compared and one is selected (`duplicate_copy`).
- **A reverse b0 downloaded apart from its DWI** was left out of the BIDS export as `grid_mismatch`, because each
  export of an exam renames its frame of reference. Between two uploads of one exam only the grids are compared now.
- **Copies in two uploads of one exam count once** for the scans that go with a source too. An ADC, SWI or QSM map
  follows either copy of its source; two copies of a map with equal images are one map; a reverse b0 in both uploads
  is one field map; and both copies of a T1 are post-contrast when a reformat of either says so. In the default
  layout, two such files no longer get one name. The selected source's own map goes first; a map whose source has
  other images is not followed; excluding a map excludes its copy; and `"duplicate_policy": "review"` holds for maps.
- **Two uploads that hold one series are one exam,** also when one of them has no usable StudyTime. The second copy of
  a pre-contrast T1 could count as a scan of the next day and so as post-contrast.

## 0.29.2

A reviewer's `exclude` row now holds for a derived map, and a mistyped `--overrides` file stops `select`. Rules
revision 9: `select --publish` republishes every visit once. The images change only where an excluded map was
published.

### Fixed

- **An excluded QSM map** that followed its SWI or GRE source was selected again, as if there were no row. It is now
  left out, with `excluded_by_reviewer(n)` when no map is left, and the role has the warning `override_applied`.
- **A reformat of a QSM map** counted as a map: beside the map it sent the role to review, and alone it was reported as
  the selected QSM, with nothing copied. It is no candidate now.
- **An excluded processed map of a selected acquisition** (the scanner's SWI image, a map of a native QSM scan) was
  still copied beside it. It is now `excluded`, in `OTHER/` in the reports.
- **`select --overrides FILE`** with a file that doesn't exist ran without any decision and could republish visits
  the reviewers had settled. It now stops with exit 2, before anything is written. Without the option,
  `selection_overrides.csv` may still be absent. `review --overrides` may name a file that `--apply` will create.

## 0.29.1

Four fixes to `export`, from a code review of 0.29.0. Nothing else changes, and `select` republishes nothing.

### Fixed

- **Ages of 90 or more, by a test's date.** In public mode, a subject who is 90 or older at a test of `--measure`, but
  at no session, kept their exact ages; with the test's days since the first visit, those gave the age at the test.
  Every age of such a subject is now written as 90, and the README and the sessions files say so.
- **`--withhold` finds a rejected scan by its content.** When `select` had renamed the scan since the rejected build
  (a second scan of its kind adds `run-1`), it was released again. `files.csv` has a new last column,
  `source_sha256`. When a listed scan of an exported subject is found neither by its content nor by its name (it was
  converted again and renamed, or the build was made before 0.29.1 and has no such column), the export refuses, with a
  count. What the `--withhold-run` build itself withheld stays out too, without being listed again.
- **`--discard` never drops the key's new rows of a release that is in place.** An approval that stopped between the
  rename and the key, followed by any change in the output folder, let `--discard` delete the only record of the new
  labels. It now refuses and says what to do, as `--approve` does.
- **A study code of digits only is no longer found in the export's own text.** The README's own `365.25` counted as the code 365, and
  `run-1` in a file name as the code 1. In the files `export` writes itself, such codes are searched for only
  in the names given with `--name` and `--measure-name` and in the tables' cells; the study's own text is searched as
  before.

### Changed

- **`export.log` holds the console's count lines** (subjects, ages, sex, tests, what was left out).

## 0.29.0

`convert` files scans that don't cover the whole brain in a folder of their own, as the owner designed it on
2026-12-18. The typical case is the orbit series of a brain and orbits exam. No conversion made before 0.29.0 is moved
or reconverted, and no `select` decision changes: `select` reads every existing conversion as 0.28.0 did, so nothing
is republished, and `summarize`'s numbers are unchanged. The first `convert` after the upgrade rewrites every scan
list once, with six new columns.

### Added

- **`Niftis/Subjects/<ID>/<session>/partial_coverage/<TYPE>/`**: a scan that doesn't cover the whole brain, under its
  usual name, with its derived copies (`_Eq_`, `_Tilt_`, `_ROI`, `_ADC`), `.bval` and `.bvec` beside it. It is inside
  the session folder, so the receipt, the inventory and the crash-safe publication cover it.
- **The measurements**, from the NIfTI header and its dcm2niix sidecar only (`coverage.py`, revision 1):
  - each voxel axis's length (voxel count times voxel size, from the sform, else the qform, else the voxel sizes);
  - the axes matched to LR, AP and SI by their direction, so an oblique slab is measured across its own thickness;
  - the slice plane (the axis with the largest voxel size; for voxels of one size the sidecar's
    `ImageOrientationPatientDICOM`) and its obliquity;
  - the two in-plane lengths.

  A length of 0 or not a number means not measured, and no verdict.
- **Two rules.** A scan is partial when either finds a reason:
  - **rule 1:** a length under 100 mm LR, 120 mm AP or 90 mm SI (`SI 52 mm < 90`);
  - **rule 2:** it overlaps less than 60% of the conversion's largest 3D T1 or T1_POST that passes rule 1, along one
    of its own axes, the T1's length capped at a whole brain (140, 170 and 130 mm) (`AP 32% of T1 < 60%`).

  The T1 belongs to one conversion (one upload), so a ZIP of one scan has only rule 1.
- **Which scans are assessed (the owner's list):** T1, T1_POST, FLAIR, T2, DWI, SWI, SWI_PHASE, ADC, EADC, QSM and
  GRE. LOCALIZER (also by its ImageType), MRA, MRV, PERFUSION, SWI_MINIP, OTHER, any later type and every
  single-slice image are measured and recorded, never assessed or moved.
- **Clues**, evidence only, as fixed words: `orbit_name`, `orbit_study`, `fat_sat_name` and `small_fov`. No
  description text is copied.
- **The sidecar's `coverage` block** in every volume converted since 0.29.0: `revision`, `grid`, `coverage_mm`,
  `slice_plane`, `obliquity_deg`, `fov_mm`, `reference_fraction`, `partial`, `reasons` and `clues`. `export` and
  `select --bids` leave it out. `select`'s standard layout copies it with the rest of the sidecar.
- **Six scan-list columns** at the end of every `sessions_scan_info.csv`: `coverage_mm`, `slice_plane`, `fov_mm`,
  `t1_fraction`, `partial_coverage` (the reasons) and `coverage_clues`. A new conversion's come from the block. An
  older conversion's are computed from its headers and sidecars, and its scans are never moved.
- **The session note** counts the scans moved: `1 volume(s) in partial_coverage/`.

### Changed

- **`select` reads a volume's type from the folder after `partial_coverage/`**, so its labels, roles, outcomes and
  reasons, `SELECTOR_VERSION` and `SELECTION_RELEASE` (0.21.0) are unchanged. For a scan in `partial_coverage/`, its
  path, volume ID and candidate ID differ from those 0.28.0 would have given it. Where scans tie on every ranked fact,
  `select` may then name the other of two identical copies, another equal runner-up, or number BIDS runs that share
  a series number the other way. A new conversion's BIDS manifest lists sidecar hashes that include the block.
- **`convert --force-reconvert` of an older session** moves its partial scans, which changes their IDs. An override
  row that names one becomes stale (`override_stale`).
- **Tests:** the fake converter gains `FAKE_CONVERTER_AFFINE` (an sform and `ImageOrientationPatientDICOM` from each
  series' DICOM geometry). `tests/test_scan_descriptions.py` uses 12 mm voxels, so its scans stay whole brain.

## 0.28.0

The scanner's own protocol names in `summarize`, as the owner specified them on 2026-12-17, each in three stages (raw,
cleaned, final; the final names as the owner approved them on 2026-12-18). No count changes: on the test studies
every file of `tables/` and `data/` is 0.26.0's byte for byte, and the new files below are the only others.
`summary.txt` gains the Protocol names block, its `Data:` line counts `files` (no longer `CSV files`) and the new
ones, and with plots its `Plots:` line counts the figures. `criteria.json` gains `protocol_names`. The header cache,
`prepare`, `convert`, `select`, `review` and `export` are unchanged.

### Added

- **`protocol_names_<modality>`**, one figure per listed modality with a session (`protocol_names_t1`,
  `protocol_names_flair`, ...), after the plots of what holds data back, on the master data and on a `select`
  folder. A: a horizontal bar per final protocol name, the 20 with the most sessions, then `other`; a bar's length
  is its sessions (a session counts once per name), its label `412 sess / 96 subj`, its colour the sequence family of
  most of its acquisitions as the `protocols` plot names them, `mixed` (a hollow bar) when none has more than half.
  B: the same rows by scan year, sessions per cell in five steps of blue, the count inside where it fits. The
  subtitle: the Included line, `In this plot: S subjects with N sessions with T1`, then a line per panel. Its table,
  `tables/protocol_names_<modality>.csv`, has `panel`, `name`, `family`, `year`, `sessions` and `subjects`.
- **The names**: a scan's NIfTI sidecar's `SeriesDescription`, else its `ProtocolName`, else `(no name)`; a
  sidecar that can't be read is `(unreadable)`, counted and never named. The master data reads the sidecars in
  `Niftis/`, a `select` folder the chosen scans' sidecars in its output root (through each session folder's
  manifest); a folder of reports only skips the figures with the reason
  `no session folder in the output root: select ran without --publish`.
- **The cleaning**: full dates (a month's name first), runs of 6 or more digits and times of day with their time
  zone go first (a lone year stays); then lowercase, `_`, `-` and `.` as spaces (a dot between two digits stays),
  spaces collapsed, a colon, semicolon or comma trimmed at the ends; a final `(1)`, then a final single digit; a name
  left with one character is `(no name)`; the other tokens
  stay (`nd`, `mpr`, `norm`, `sag`, `ax`, `cor`, `3d`, `2d`, b-values).
- **The final names**: the cleaned name with each synonym in one spelling (`axial`, `axi`, `ax`, `tra`, `trans`,
  `transverse` as `ax`; `sagittal`, `sagit` as `sag`; `coronal` as `cor`; `oblique` as `obl`; `3 pl`, `3pl`,
  `three plane` as `3 plane`; `reformat`, `reformatted` as `mpr`; `volume` as `vol`; `t1w`, `t1 weighted` as `t1`;
  `t2w`, `t2 weighted` as `t2`; `post contrast`, `postcontrast` as `post`; `pre contrast`, `precontrast` as `pre`),
  whole words only, the punctuation around a word kept, the phrases first; then names with the same words in any
  order are one, labelled by the most common spelling by acquisitions (ties by the text). `recon`, `dti` and `dwi`,
  `nd`, `norm`, `3d` and `2d`, b-values, resolutions and the `s` of `saxial` are not merged. The bars, the heatmap
  rows, `tables/` and the rule of the copy to share count the final names.
- **`data/protocol_names.csv`** (both data sets): `modality`, `raw_name`, `cleaned_name`, `final_name`,
  `acquisitions`, `sessions`, `subjects`, so each stage can be checked.
- **`data/protocol_names.txt`** (both data sets), the same as a text table to read: per listed modality its totals,
  then each final name, its cleaned names and their raw names under it, with their acquisitions, sessions and
  subjects. `data/` is no longer CSV files only: the `Data:` line reads `N files in data/`, and `criteria.json`'s
  `data.files` lists it.
- **The Protocol names block** of `summary.txt` and the console, after `Scanners`, counts only: per listed modality
  `52 raw names, 40 cleaned, 18 final`, and the units with no name or an unreadable sidecar when there are any;
  `Protocol names: not read (...)` on a dry run or a `select` folder of reports only.
- **The copy to share folds rare names**: `plots/` draws every name of the top 20; `plots/deidentified/` and
  `tables/` fold a final name used by fewer than 5 distinct subjects into `other (rare names)`, and the subtitle
  says so. `criteria.json`'s `protocol_names`: `{"name_fields": ["SeriesDescription", "ProtocolName"],
  "top_names": 20, "shared_copy_folds_names_used_by_fewer_than": 5}`. `--no-data` leaves the full figures out of
  `plots/`. `summary.txt` and the console name no protocol.

## 0.27.0

The QC of a defaced export at its full size, default release names, and the key in a lab folder: the owner's
decisions for the first release. Only `export` changes: what a release holds, the defacing and its checks, the leak
check's findings and every 0.25.0 refusal are as they were. `prepare`, `convert`, `select`, `review` and `summarize`
are unchanged.

### Added

- **Flagged sessions.** A defaced build flags each session whose evidence says a person should look at its full QC
  page: a scan that needed another try (`first_try`), one left out for a defacing reason (not a `rec-mip` projection
  or `withheld_at_qc`), every scan of a kind left out, a rigid move, a volume's head shift or a removed share within a
  quarter of its limit (15 mm, 6 mm, 26.25%), a template registration that removes under 2%, no face in view, the
  template registered on the scan itself, or a page that was not drawn. `qc/flagged.csv` lists them by export label
  with their reasons, and `qc/flagged/sub-<label>_ses-<nn>.png` holds each one's page; a page the build did not draw
  is drawn from the copy. The thresholds are in `options.json` (`defacing.flags`).
- **Contact sheets.** Every other session goes on a sheet, 50 to a sheet in export-label order,
  `qc/sheets/sheet_01.png`, ..., listed in `qc/sheets.csv`: each scan as released, small, by its mid-sagittal slice
  and its side view (the brightest voxel across left-right), which shows a face left as a profile wherever the head
  lies. Tiles are labelled with the export label and the scans' names; no study code, date or path.
- **A decision per sheet and per flagged page:** `export --approve RUN_ID --sheet N --approved-by NAME` (or
  `--page LABEL`), and `export --reject RUN_ID --sheet N --reason TEXT` (or `--page`; `--rejected-by NAME`, default
  the login name), in `qc/decisions.csv` with the SHA-256 of the sheet or page as it was. `export --qc-status RUN_ID`
  prints counts only.
- **`export --qc-sheets RUN_ID`** makes a waiting copy's sheets again, or for the first time for one built by 0.25.0
  or 0.26.0, from its report and its waiting folder: each file is checked against the manifest as it is read, and only
  the report's `qc/` is written. `--workers N` reads N scans at once.
- **Default names:** without `--name`, `MRI <modalities>, collaborator release <N>` or `MRI <modalities>, public
  release <N>`, the modalities exported in the package's order and N one more than the report root's earlier releases
  of the mode (`ok`, or approved). The console prints a default name; `export.log` and `options.json` (`name`) record
  the name used, and the leak check reads it as every field.

### Changed

- **`export --approve RUN_ID --approved-by NAME`** releases a defaced copy only when every sheet and flagged page is
  approved and nothing of the run was rejected, and its sheets cover every scan of the copy; a rejection is final for
  the run. `approval.json` lists every decision. A copy built without matplotlib, or by 0.25.0 or 0.26.0, needs
  `--qc-sheets` first.
- **`--name` is optional.**
- **The key** gets its folder's group and mode `0640`, and so do its lock and its marker (they were `0600`). A key
  that users outside its group can read is refused, with `chmod 640`; a group-readable one is allowed. A key folder
  that others can read gives a warning on the console and in `export.log`. When the folder's group can't be set, the
  key stays `0600`, and the console says so. Reports, QC pages, sheets and the building and waiting folders stay
  owner-only.
- `options.json` of a defaced build records `qc_review` (the counts) and the seconds of `qc_sheets`.

## 0.26.0

The owner's six plot requests for `summarize`. No count changes: on the test studies every file of `tables/` and
`data/` is 0.24.1's byte for byte, but `sessions_follow_up.csv`, whose rows regroup the same subjects into the new
bins, and the two new files below. `summary.txt` keeps its blocks and bins; it gains one line, and its `Plots:` and
`Data:` lines count the new files. `prepare`, `convert`, `select`, `review` and `export` are unchanged.

### Added

- **`sessions_at_least`**: one bar per `1+` to `20+`, each the number of subjects with at least that many sessions,
  so the bars never rise. Title "Subjects with at least N sessions". Its table, `tables/sessions_at_least.csv`, has
  `bin` and `subjects`. It comes right after `sessions_follow_up`, on the master data and on a `select` folder, with
  a copy in `plots/deidentified/`.
- **The not-processed timeline**, `timelines_not_processed.pdf` and `_p1.png` (the master data only): the sessions
  of the reference CSV (`sessions.csv`, `prepare`'s list of the study's MRI sessions) that have not come through the
  pipeline yet. Each listed session inside the dates is processed (the summary describes it), uploaded but not
  processed (an upload of it is held, damaged, not converted or still waiting, as the problem timeline places it) or
  not uploaded. A lane per subject with one not processed, by subject ID; each listed session a mark: a hollow
  dark-green ring, a filled deep-amber diamond, a filled deep-red circle. `plots/deidentified/` labels the lanes
  `row N` with x in years since the subject's first listed session; `plots/` labels them by subject ID on the
  calendar axis. A note counts the uploads it can't place.
- **`--reference-csv CSV`, `--reference-subject-column COL` and `--reference-date-column COL`** for `summarize`, as
  `prepare`'s `--reference-csv`, `--subject-column` and `--date-column` (default `PROJECT_ROOT/sessions.csv`,
  `subject_id` and `scan_date`). `prepare` records neither the file nor the columns, so they are given again. The
  master data only: refused with `--output-root`. A missing or unreadable file never stops `summarize`: the plot is
  skipped with the reason.
- **`summary.txt`'s `listed` line**, last in the Pipeline status block:
  `listed          1000 sessions in the reference CSV: 940 processed, 20 uploaded not processed, 40 not uploaded`,
  or why there is none.
- **`data/listed_sessions.csv`** (the master data): one row per listed session inside the dates, `subject_id`,
  `date`, `status` (`processed`, `uploaded_not_processed` or `not_uploaded`) and `cause` (the cause of each stuck
  upload, as `pipeline_status` words it; empty otherwise). The `Data:` line counts it.
- **In this plot**: every timeline's page has, right after the Included line, what the whole timeline holds, for
  example `In this plot: 120 subjects with 980 sessions`, a scan set's `... 980 sessions with 3D T1 + FLAIR`, the
  measure timeline's `... with 980 MRI sessions and 1400 SDMT tests`. A session counts when the timeline draws it a
  mark.

### Changed

- **More room after a panel's letter.** The letter stays where it was, and the title starts four spaces further
  right: the gap is 4 pt and the width of four spaces in the title's font and size, or less where the title would
  then end past the figure's right edge (on `measure_pairs`, past its panel), never less than 4 pt.
- **`measure_pairs`' subtitle**: a lead line, then a line per panel:

  ```
  Two MRI sessions with the scan set: the later session requires a test within the time window
  A: every subject, then those with 1+ to 5+ sessions with the scans; no test is needed
  B: subjects whose later session has an SDMT test within 90 days, by the years between the two sessions
  C: the same pairs at each test window, at any time span; 90 days, the main window, is shaded and equals B's "any"
  ```

  B adds `, on or before it` or `, on or after it` with `--measure-side before` or `after`. `summary.txt`'s rule
  and `measure_spans_<N>y` are unchanged.
- **`modality_combinations`' lead** (and the chain copy's) is shorter: `A session counts in every bar whose
  modalities it has (at least one acquisition of each). All 3D: every modality of the bar that can be 3D has a 3D
  acquisition (DWI never does, so its bar needs only T1 and FLAIR in 3D); an unknown acquisition type counts as 2D.
  The first two parts of a bar are the sessions with its scan set.` (`chosen scan` on a `select` folder, as before).
- **`sessions_follow_up` runs to 20+**: A, sessions per subject, `1` to `19`, then `20+`; B, `1 session`, `<1 y`,
  `1-2 y` ... `19-20 y`, then `20+ y`, drawn `1 y` to `20 y` and `20+ y`. The panels are stacked, A above B, each
  the full width. Its table has the new bins: the same subjects, regrouped. The summary's blocks and `scan_sets`
  keep their 10+ bins.

## 0.25.0

`export` is hardened before its first shared release, after two external audits. A copy now holds the current selection
only, a defaced copy is released only after a recorded approval, and every defaced scan is checked on its own data.
`prepare`, `convert`, `select`, `review` and `summarize` write what 0.24.1 wrote, and `SELECTION_RELEASE` stays 0.21.0.

### Added

- **QC approval**: an export with defacing (public mode, and `--deface`) ends with the checked copy in
  `.awaiting_qc_<name>`, outcome `awaiting_qc`, exit code 0. `export --approve RUN_ID --approved-by NAME` checks it
  against its manifest, puts it in place, writes the key and records the approval in `approval.json`.
  `export --discard RUN_ID` removes it. A key can have one copy waiting at a time.
- **`--withhold CSV` with `--withhold-run RUN_ID`**: leaves out scans rejected at QC, by the names that run gave them.
- **Evidence per scan and per volume**: each defaced scan's head position and removed share are measured on its own
  data, for a 4D scan on every volume. A scan whose head moved on a shared grid is registered alone or left out
  (`registration_not_confirmed`), a 4D scan with a moved volume is left out whole (`volume_check_failed`), and a phase
  image takes its magnitude image's mask and verdict (`no_magnitude_partner` without one). `defacing.csv` gains
  `volumes`, `worst_volume`, `worst_removed_percent`, `worst_front_mm` and `worst_shift_mm`.
- **In the private report**: `manifest.csv` (every released file with its size and SHA-256) and `not_current.csv`.
- **CI**: a job that runs the nine joint cases of dcm2niix, the BIDS validator and PyBIDS, and one that defaces with
  FSL's real `flirt`. In both, a skipped test is a failure.

### Changed

- **Only the current selection is exported.** Visit folders that the last `select` run did not keep are left out and
  counted. `export` refuses a root whose `selection_run.json`, `selection.csv` and `not_current.csv` don't prove what
  is current, for example after a `--session` run.
- **New labels are never a study code** of the root or the key. The numbers passed over are rows of the key with
  `(not used)` as their study code. A key whose label is a study code is refused.
- **Subject IDs that are numbers are compared exactly**, in `export`, `review --apply` and `summarize --measure`, so
  long IDs no longer match through rounding. `export --subjects` now matches IDs as the other inputs do: `0123` is
  `123`.
- **The key is written last**, after the copy is in place, and is locked for the whole run.
- **Owner-only files** on Linux and macOS: the report folder, the key and an unfinished or waiting copy. An existing
  key or `Reports/export/` folder that others can read is refused.
- **The scanner columns** of the sessions files give the visit's one scanner, or `mixed` in each column that differs.
  Until 0.24.0 each column gave its own most common value, which could pair values no scan had.
- **Public mode checks each sidecar value**, not only its field, and drops one that doesn't fit.
- **An export with every scan left out** releases nothing and exits 1 (`nothing_released`). Until 0.24.0 it wrote
  tables and a key, and exited 0.

### Fixed

- The final check reports a planned file that is missing, and bytes after an image's voxel data. Such bytes are no
  longer copied.

## 0.24.1

Plot polish after 0.24.0 was checked on real data. Only `summarize`'s plots change: four subtitles get new line
breaks, five leads lose a repeated count, and two drawings change. Every number, table, file and column is as in
0.24.0, and so is `summary.txt`. No colour or figure size changes, and the other plots are drawn byte for byte as
before.

### Changed

- **One line per lettered part.** In the subtitles of `sessions_follow_up`, `scan_sets`, `pipeline_status` and
  `date_gaps`, each lettered part (`A: ...`, `B: ...`, `B to O: ...`) starts a line of its own, after the plot's own
  lead line when it has one. The wrap no longer leaves a letter alone at the end of a line. A note that names no
  panel takes a line of its own after the lettered parts: the scan sets a `select` folder leaves out, and
  `pipeline_status`'s duplicate copies.
- **No lead repeats the Included line's count.** These leads gave a count that is always the Included line's
  subjects or sessions, and no longer give it:
  - `modality_combinations`: "A session counts in every bar ..." (until 0.24.0 "N sessions; a session counts ...").
    The chain copy's count stays in its scope, "the N chain sessions of the S subjects who qualify now".
  - `scan_sets`: "A session has a set when ..." (until 0.24.0 "S subjects; a session has a set ...").
  - `select_outcomes`: "N sessions not ready (source_not_ready) not in the bars" (until 0.24.0 it started with "N
    evaluated sessions; ").
  - `overview`: "Subjects in scope, one thin row each, ..." (until 0.24.0 "S subjects in scope, ...").
  - `funnel`: "Subjects in scope, N with a qualifying session, ..." (until 0.24.0 "S subjects in scope, ..."). The
    funnel's first bar and its table keep the count.

  Every count that can differ from the Included line stays: each modality's count in `scan_quality` and `protocols`,
  the gaps', the chain plots' scope, the timelines' lane numbers and the measure timeline's subjects.

### Fixed

- **`gaps` and `qualifying_gaps`:** with gaps past 10 years folded into one bar, its `10+` label overlapped a `10`
  tick and read "1010+". The whole-year ticks now stop at 9.
- **`protocols` and `chain_protocols`:** a share at a bar's tip could end past the figure's right edge, for example
  "100%" when one modality has a single family (0.23.0 did the same). When a share would end past the edge, or
  within 6 pixels of it, every panel's x axis now runs a little past 100, all panels alike, until the share ends 6
  pixels inside. The bars keep their percents, and a figure whose shares already fit is unchanged.

## 0.24.0

`summarize` uses the words **session** and **upload** in everything it writes or prints. A session is one subject's
scans on one date. Until 0.23.0 `summarize` called this a visit. An upload is one prepared ZIP of the pipeline.
Until 0.23.0 `summarize` called this a session. No count changes: every number, row and bin is what 0.23.0 gives on
the same project. Summary folders already written keep their names. `prepare`, `convert`, `select`, `review` and
`export` are unchanged. `selection.csv` keeps its `session` and `sessions` columns, and the keys of `criteria.json`
keep their names.

### Added

- **The Included line**: the second line of `summary.txt` and the first subtitle line of every plot, the timelines'
  pages and the measure timeline included, for example `Included: All data; 127 subjects with 1043 sessions`. It
  gives the data set's name, its subjects and sessions, and the date window when there is one. The words that held
  this line until 0.23.0 (`included: All data: every converted visit ...`) are now the third line of `summary.txt`,
  as `counted: ...`.
- **`--data-name NAME`**: the data set's name in the Included line, 1 to 60 printable ASCII characters. The default is
  `All data` on the master data. On a `select` folder the default is the folder's name followed by `cohort`.
  `criteria.json` records the name under `given.data_name` and `resolved.data_name`.
- **Lettered panels**: a figure with two or more panels labels each one A, B, C, ..., and a subtitle names a panel by
  its letter.

### Changed

- The plots' head lines after the Included line start with a capital: `Select: ...` and `Criteria: ...`.
- The study plots' and the measure plots' subtitles no longer end with the scope (`· N visits of S subjects, every
  converted visit`). The Included line now gives the scope.
- The first-to-last panels are titled "years from first to last session" (until 0.23.0 "years between first and last
  visit").

### Renamed

Every name below is a file, column, value or option that scripts may read. The old names are from 0.23.0.

**Files** in a summary folder:

| 0.23.0 | 0.24.0 |
|---|---|
| `data/visits.csv` | `data/sessions.csv` |
| `data/pipeline_sessions.csv` | `data/pipeline_uploads.csv` |
| `tables/visits_follow_up.csv` | `tables/sessions_follow_up.csv` |
| `plots/visits_follow_up.png`, `plots/deidentified/visits_follow_up.png` | `plots/sessions_follow_up.png`, `plots/deidentified/sessions_follow_up.png` |

**Columns**. `<set>` is a scan set's key, such as `t1_flair`, and `<W>` is a window in days:

| File | 0.23.0 | 0.24.0 |
|---|---|---|
| `data/sessions.csv` | `visit` (the date) | `date` |
| `data/sessions.csv` | `sessions` (the uploads' labels) | `uploads` |
| `data/sessions.csv` | `visit_number` | `session_number` |
| `data/scans.csv` | `visit` | `date` |
| `data/subjects.csv` | `visits` | `sessions` |
| `data/subjects.csv` | `first_visit`, `last_visit` | `first_session`, `last_session` |
| `data/subjects.csv` | `set_3d_t1_visits` and the other six `set_*_visits` | `set_3d_t1_sessions` and the other six `set_*_sessions` |
| `data/subjects.csv` | `visits_not_ready`, `visits_excluded` | `sessions_not_ready`, `sessions_excluded` |
| `data/subjects.csv` | `visits_qualifying`, `visits_pending`, `chain_visits` | `sessions_qualifying`, `sessions_pending`, `chain_sessions` |
| `data/pipeline_uploads.csv` | `session` (the upload's label) | `upload` |
| `data/pipeline_uploads.csv` | `visit` | `date` |
| `data/shared_sittings.csv` | `session`, `other_session` | `upload`, `other_upload` |
| `data/measure_tests.csv` | `<set>_w<W>_visit` | `<set>_w<W>_session` |
| `data/measure_subjects.csv` | `visits` | `sessions` |
| `data/measure_subjects.csv` | `<set>_visits`, `<set>_first_visit`, `<set>_last_visit` | `<set>_sessions`, `<set>_first_session`, `<set>_last_session` |
| `data/measure_subjects.csv` | `<set>_w<W>_later_visit` | `<set>_w<W>_later_session` |
| `data/measure_subjects.csv` | `<set>_visits_1plus` to `<set>_visits_5plus` | `<set>_sessions_1plus` to `<set>_sessions_5plus` |
| `tables/modality_combinations.csv`, `tables/chain_modality_combinations.csv` | `visits` | `sessions` |
| `tables/scan_quality.csv`, `tables/chain_quality.csv` | `visits` | `sessions` |
| `tables/scanners_by_year.csv`, `tables/chain_scanners_by_year.csv` | `visits` | `sessions` |
| `tables/select_outcomes.csv` | `visits` | `sessions` |
| `tables/sensitivity.csv` | `visits_<N>`, `visits_<N+1>`, `visits_<N+2>` | `sessions_<N>`, `sessions_<N+1>`, `sessions_<N+2>` |

`data/sessions.csv` keeps `session`, `select`'s name for a session (its date). `data/sessions.csv`'s `uploads` is the
only column that does not have the name `select` gives the same fact: `selection.csv` calls it `sessions`.
`data/qualifying_subjects.csv` is unchanged, so `select --subjects` reads it as before.

**Values**:

| File and column | 0.23.0 | 0.24.0 |
|---|---|---|
| `data/subjects.csv` `reason` | `too_few_visits`, `no_qualifying_visit` | `too_few_sessions`, `no_qualifying_session` |
| `data/pipeline_uploads.csv` `reason` | `other_session_not_ready` | `other_upload_not_ready` |
| `tables/sessions_follow_up.csv` and `tables/scan_sets.csv` `panel` | `visits each` | `sessions each` |
| `tables/sessions_follow_up.csv` and `tables/scan_sets.csv` `bin` | `1 visit` | `1 session` |
| `tables/funnel.csv` `step` | `with a qualifying visit`, `with N+ qualifying visits` | `with a qualifying session`, `with N+ qualifying sessions` |
| `tables/overview.csv` `group` | `too few visits`, `no qualifying visit` | `too few sessions`, `no qualifying session` |
| `tables/measure_pairs_<set>.csv` `bin` | `1+ visits w/ scan set` to `5+ visits w/ scan set` | `1+ sessions w/ scan set` to `5+ sessions w/ scan set` |
| `tables/measure_spans_<N>y.csv` `step` | `2 visits, any span`, `2 visits N+ y apart` | `2 sessions, any span`, `2 sessions N+ y apart` |
| `tables/pipeline_status.csv` `panel` | `sessions` | `uploads` |
| `tables/pipeline_status.csv` `cause` | `no visit date` | `no session date` |
| `tables/pipeline_status.csv` `cause` | `another session of its visit is not ready` | `another upload of its session is not ready` |
| `tables/pipeline_status.csv` `cause` | `conflicts with a prepared session` | `conflicts with a prepared upload` |

**Options** of `summarize`:

| 0.23.0 | 0.24.0 |
|---|---|
| `--visits-from DATE` | `--sessions-from DATE` |
| `--visits-to DATE` | `--sessions-to DATE` |
| `--min-visits N` | `--min-sessions N` |

The old option names still work, with the same meaning, so existing job files run unchanged. `--help` does not list
them. `--min-s` is now ambiguous (`--min-sessions` or `--min-span`): write the options in full.

### Fixed

- The `--measure-sets` help said "all six". There are seven sets, and the help now lists `t1_flair_t1post`.
