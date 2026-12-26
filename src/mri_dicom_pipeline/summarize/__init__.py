"""The summarize command (0.10.0): a description of a data set, with plots. Since 0.12.0 it describes either:

- the master data (the default): every converted visit, right after convert. It needs no select and reads none of
  select's reports. It reads what select reads, through select's own steps (selection.command: visits_in_state,
  read_visit, merge_visit, analyze_visit): the pipeline state, each converted session's header facts through
  metadata.session_metadata and its header cache, and identity.analyze for the roles, families and contrast phase (T1
  against T1_POST). It never calls rules.decide_session: nothing is ranked, required, reviewed or overridden. It runs
  under select's lock (runner.main) and writes only the header cache entries select would write, byte for byte, one
  run_history.csv row, and one new folder REPORT_ROOT/summary/<date_time>/ (--summary-root);
- a select output folder (--output-root DIR; summarize.derivative): the scans select chose or kept, from
  DIR/selection.csv, as the cohort command read it until 0.11.0. Read-only toward the project: no lock, no history
  row, no log; one new folder DIR/summary/<date_time>/ (--summary-root).

The folder is built as .building_<name> and renamed when complete. Like the console summary, summary.txt,
criteria.json, tables/ and plots/deidentified/ hold counts only: no subject ID, no visit date and no path. Two
subfolders hold more, for the team (0.17.0):
- data/ (0.10.1): CSV files (and since 0.28.0 the text table protocol_names.txt), the rows behind the counts, with
  subject IDs, visit dates and NIfTI paths (summarize.data). From 0.12.1 to 0.16.1 it also held the timelines labelled
  by subject ID and the measure timeline;
- plots/: every plot (plots.write), the timelines labelled by subject ID on calendar years and the measure timeline
  among them, so it holds subject IDs and visit dates. Its plots/deidentified/ is the copy to share: the timelines
  labelled "row N" with x in years since the first visit, and every other plot copied byte for byte.
--no-data leaves out data/, and from plots/ every figure with subject IDs or dates; plots/deidentified/ is complete
whatever the options.

With criteria (0.12.0: --require, --min-visits, --min-interval, --max-interval and --min-span, the cohort command's),
the run also finds each subject's qualifying chain (summarize.criteria), draws the cohort command's plots
(summarize.longitudinal) and writes data/qualifying_subjects.csv for select --publish --subjects.

With --measure (0.11.0), an outside test is matched to the counted visits (summarize.measure): a summary block and two
plots of counts, in data/ the matched rows and every subject's pairs, and in plots/ (0.17.0; data/ until 0.16.1) a
timeline at calendar dates.

0.24.0, the owner's words: a visit is a session (one subject's scans on one date) and the pipeline's own session an
upload, in everything summarize writes or prints: the text, the plots, the files and columns of data/ and tables/,
and the options (--sessions-from, --sessions-to, --min-sessions; the old names still work). The code keeps its own
names. The summary's second line and every plot's first subtitle line is the Included line (summary.included_line):
the data set's name (data_set_name), its subjects and sessions, and the date window.

Since 0.16.0 the master data's summary also draws what holds data back (summarize.health): pipeline_status (the
sessions not in the summary by cause, the ZIPs not prepared by category and folder), date_gaps (how far apart the
DICOM, ZIP-name and reference dates are) and timelines_problems.pdf (the subjects with a problem visit); the Pipeline
status block gains a "held, why" line and, with criteria, the Result block a "once fixed" line. A select folder's
summary draws select_outcomes instead (its Availability block as bars). Neither kind builds the other's plots.

Since 0.26.0 the master data's summary also reads the reference CSV (summarize.listed; --reference-csv,
--reference-subject-column, --reference-date-column): the Pipeline status block's listed line, data/listed_sessions.csv
and timelines_not_processed.pdf, the listed sessions not processed yet. A missing or unreadable CSV only skips them.

Since 0.28.0 both data sets read the scanner's protocol name of every scan counted (summarize.names: the NIfTI sidecars
of the master data, or the chosen scans' sidecars in a select folder's output root), after the header facts: a
protocol_names figure per listed modality with a session, after the plots of what holds data back, and
data/protocol_names.csv and .txt, each name raw, cleaned and final (its synonyms in one spelling, its words in any
order). The names stay out of summary.txt and the console, whose Protocol names block counts them only, and out of
the header cache; the copy to share folds the rare ones (plots.tables.protocol_names).

Since 0.30.0 both data sets end with the protocol check (summarize.settings): the scans whose TR, TE, inversion time
or flip angle is the odd one out among the scans of their modality and family, from the scan rows already built (no
header and no file is read for it): data/protocol_odd_scans.csv, the scans to look at, data/protocol_settings.csv,
every value of every scan type, and the summary's Protocol check block, counts only. On a select folder the settings
come from selection_volumes.csv; without one that matches, the block says so and the files hold their headers.

Since 0.31.0 the master data's summary also checks the images (summarize.image_check): four numbers measured on each
counted scan of a magnitude type (noise, signal in the air, the head at the image's edge, a dark slice), each scan
compared with the scans of its type, 2D or 3D, and field strength, and the unusual ones listed in
data/flagged_scans.csv for someone to look at (every scan's numbers in data/image_measures.csv). A flag is a warning
only: nothing reads it. The numbers are kept in REPORT_ROOT/.image_check_cache, so a later run measures only new
scans; --no-image-check skips the check, and without numpy it is skipped with a line that says so.
"""

from __future__ import annotations

from collections import Counter
import json
import logging
import signal
import sys
import time

from .. import __version__, config, fsutil, plots, recovery, reports
from ..describe import MODALITY_ORDER, join_words, plural
from ..plots import tables
from ..selection import command, rules
from ..state import State, refuse_moved_project
from . import (criteria, data, derivative, health, image_check, longitudinal, measure, names, settings, study,
               summary)
from . import listed as reference  # 0.26.0; listed is the modalities' name in _finish

LOGGER = logging.getLogger("mri_dicom_pipeline.summarize")
# The default modalities (0.12.0): the scan sets' (plots.tables.SCAN_SETS; T1_POST joins with its set in 0.15.0), in
# describe.MODALITY_ORDER wherever they are listed; the timeline cells keep T1 and FLAIR.
DEFAULT_MODALITIES = ("T1", "FLAIR", "T2", "DWI", "SWI", "QSM", "T1_POST")
DEFAULT_CELLS = ("T1", "FLAIR")
PROGRESS_SECONDS = 30
DEFAULT_COHORT = "Selected cohort"  # a select folder's name when its folder's name can't be one (0.24.0)


def require_state(cfg):
    """Refuse a report root without the pipeline state, before the lock creates any folder."""
    state = cfg.reports / ".state"
    if not ((state / "index.json").is_file() or (state / "index.json.bak").is_file()):
        raise ValueError("No pipeline state in the report root: run summarize in the project folder, after prepare "
                         "and convert, or give --project-root (and --report-root if the reports are elsewhere)")


def read_measure(cfg):
    """With --measure, read and check the measure file (summarize.measure.read), before the lock and before any
    header: every problem with it stops the run at once."""
    if cfg.measure_settings:
        cfg.measure_file = measure.read(cfg.measure_settings, cfg.measure)


def resolve_modalities(cfg, visits, required=None, present=None):
    """(listed, source, localizer named, left out, cells): the modalities of the per-modality text and plots, and of
    the timeline cells (at most longitudinal.MOST). The default is T1, FLAIR, T2, DWI, SWI, QSM and T1_POST (0.15.0;
    listed in MODALITY_ORDER, where T1_POST comes after T1), joined by the required modalities when the criteria
    name some (0.12.0); the cells are then the required modalities, else T1 and FLAIR. --modalities sets both, but
    not the seven-modality timeline's cells (0.15.0). present (a select folder): the modalities selection.csv has rows
    for; one it lacks is left out."""
    named = list(cfg.modality_names or ())
    if cfg.modalities_all:
        found = set(present) if present is not None else {m for v in visits for m in v["modalities"]}
        listed, source = sorted((found - {"LOCALIZER"}) | set(named), key=MODALITY_ORDER.index), "all"
        cells = listed
    elif named:
        listed, source = sorted(set(named), key=MODALITY_ORDER.index), "option"
        cells = listed
    else:
        listed = sorted(set(DEFAULT_MODALITIES) | set(required or ()), key=MODALITY_ORDER.index)
        source = "default"
        cells = sorted(set(required), key=MODALITY_ORDER.index) if required else list(DEFAULT_CELLS)
    left_out = [m for m in listed if present is not None and m not in present]
    cells = [m for m in cells if present is None or m in present]
    return [m for m in listed if m not in left_out], source, "LOCALIZER" in named, left_out, cells


def skipped_sets(present):
    """{scan set key: why}: the sets a select folder can't count, for a modality select did not list (0.12.0)."""
    found = {}
    for key, _, others, _ in tables.SCAN_SETS:
        missing = [m for m in ("T1", *others) if m not in present]
        if missing:
            found[key] = f"select did not list {join_words(missing)}"
    return found


def _stopped(stopper):
    return 143 if stopper.signum == signal.SIGTERM else 130


def run(cfg, stopper):
    if cfg.output is not None:
        return _run_derivative(cfg, stopper)
    started = time.monotonic()
    row = {"run_id": cfg.run_id, "stage": "summarize", "outcome": "aborted", "reconciled": 0, "notes": ""}
    try:
        return _run(cfg, stopper, row)
    finally:
        if not cfg.dry_run:
            row["seconds"] = round(time.monotonic() - started, 2)
            reports.append_history(cfg, row, LOGGER)


def elapsed_text(seconds):
    """'under 1 min', '1 min', '12 min': whole minutes, for the progress line (0.10.1)."""
    minutes = int(seconds // 60)
    return f"{minutes} min" if minutes else "under 1 min"


def read_visits(cfg, state, stop):
    """Every visit's description, as select reads it: (described records, counts), and in found["seen"] each upload's
    outcome for data/pipeline_uploads.csv: (key, entry, visit date, described, reason, outside the dates)."""
    profile = rules.load_profile(None, {})  # identity's two settings: min_tensor_directions, contrast_unknown
    blocked, intent_keys = recovery.blocked_keys(state), command._open_intent_keys(cfg)
    holds = command.open_holds(state)  # as select (0.21.0): a session prepare or convert holds is not ready
    visits = command.visits_in_state(state)
    # sittings (0.21.0): {sitting key: {(subject, session label)}} of every session read, for health.shared_sittings.
    found = {"described": [], "not_described": Counter(), "outside": 0, "sessions": 0, "cached": 0, "read": 0,
             "seen": [], "sittings": {}}
    started = last = time.monotonic()
    for i, ((subject, date), members) in enumerate(sorted(visits.items())):
        if stop.is_set():
            break
        now = time.monotonic()
        if now - last >= PROGRESS_SECONDS:
            print(f"Reading headers: {i} of {len(visits)} sessions; {elapsed_text(now - started)} elapsed",
                  file=sys.stderr, flush=True)
            last = now
        day = study.visit_day(date)
        if day is None:
            found["not_described"]["undated"] += 1
            found["seen"] += [(key, entry, None, False, "undated", False) for key, entry in members]
            continue
        if (cfg.date_from and day < cfg.date_from) or (cfg.date_to and day > cfg.date_to):
            found["outside"] += 1
            found["seen"] += [(key, entry, day, False, "", True) for key, entry in members]
            continue
        try:
            # An unreadable session is counted, never named: select (or select --dry-run) names it in its log.
            problems, parts = command.read_visit(cfg, members, blocked, intent_keys, profile, stop,
                                                 lambda key, error: None, holds)
        except InterruptedError:
            break
        ready = [entry for _, entry in members if entry["label"] not in {label for label, _ in problems}]
        for entry, (_, own, _, _) in zip(ready, parts):
            sitting = command.session_sitting(own)
            if sitting:
                found["sittings"].setdefault(sitting[0], set()).add((subject, entry["label"]))
        if problems:
            found["not_described"][study.reason_key(problems[0][1])] += 1
            own = {label: study.reason_key(reason) for label, reason in problems}
            found["seen"] += [(key, entry, day, False, own.get(entry["label"], data.WAITING), False)
                              for key, entry in members]
            continue
        _, series, records, cached = command.merge_visit(parts)
        session = command.analyze_visit(series, records, profile)
        record = study.visit_record(subject, day, session, series)
        labels = {r["relpath"]: entry["label"] for (_, entry), (_, _, volume_records, _) in zip(members, parts)
                  for r in volume_records}
        # The visit's session as select names it (the date: sessions on one date share it), and its sessions.
        record.update(session=date, sessions=[entry["label"] for _, entry in members],
                      scans=data.scan_rows(subject, date, day, session, labels))
        found["described"].append(record)
        found["seen"] += [(key, entry, day, True, "", False) for key, entry in members]
        found["sessions"] += len(members)
        found["cached" if cached else "read"] += 1
    return found, profile


def _scope(cfg, found):
    cache = f"header facts from the cache for {found['cached']} session{'' if found['cached'] == 1 else 's'}, " \
            f"read for {found['read']}"
    return f"every converted session{_window(cfg)}; {cache}"


def _window(cfg):
    start = cfg.date_from.isoformat() if cfg.date_from else None
    end = cfg.date_to.isoformat() if cfg.date_to else None
    if start and end:
        return f"; sessions dated {start} to {end} only"
    if start:
        return f"; sessions dated {start} or later only"
    return f"; sessions dated {end} or earlier only" if end else ""


def data_set_name(cfg, master):
    """The data set's name in the Included line (0.24.0): --data-name when given; else All data on the master data,
    and on a select folder its folder's name followed by " cohort" (just the folder's name when it ends with "cohort",
    in any letter case), or DEFAULT_COHORT when that name is not 1 to config.DATA_NAME_MOST printable ASCII
    characters."""
    if cfg.data_name is not None:
        return cfg.data_name
    if master:
        return summary.MASTER_NAME
    folder = cfg.output.resolve().name
    name = folder if folder.lower().endswith("cohort") else f"{folder} cohort"
    return name if config.plain_name(name) else DEFAULT_COHORT


def _data_line(cfg, measured=False, kind="master", on=False, note=""):
    """The summary's Data line (0.10.1): the files in data/, what they hold (with --measure, 0.11.0, measure values
    too) and what to share. A select folder (0.12.0) writes no pipeline_uploads.csv, and its line says so, and why
    scans.csv lacks the volume facts. Since 0.17.0 the line ends 'share summary.txt, tables/ and plots/deidentified/
    only'; from 0.12.1 to 0.16.1 it also named the timelines drawn into data/ with their pages, or why they were not
    drawn. From 0.17.0 to 0.26.0 data/ held CSV files only, and the line counted 'CSV files'; since 0.28.0 it holds
    protocol_names.txt too, and the line counts 'files'; since 0.30.0 the protocol check's two files are among
    them."""
    if cfg.dry_run:
        return "Data: not written (dry run)"
    if cfg.no_data:
        return "Data: not written (--no-data)"
    n = len(data.files(kind, on)) + len(settings.FILES) + (len(measure.FILES) if measured else 0)
    tail = f"; {data.UPLOADS} is written for the master data only" if kind == "derivative" else ""
    tail += f"; {note}" if note else ""
    held = "subject IDs, dates and measure values" if measured else "subject IDs and session dates"
    return f"Data: {n} files in data/ ({held}; share summary.txt, tables/ and plots/{plots.SHARED}/ only){tail}"


def _written(cfg, name, kind):
    folder = cfg.summary_root / name
    if kind == "derivative" and "summary_root" not in cfg.given_roots:
        return f"Wrote summary/{name}/ in the output root."
    if kind == "master" and folder.is_relative_to(cfg.project_root):
        return f"Wrote {folder.relative_to(cfg.project_root).as_posix()}/ in the project."
    if "summary_root" in cfg.given_roots:
        return f"Wrote {name}/ in the --summary-root folder."
    return f"Wrote {name}/ in REPORT_ROOT/summary."


def _subjects_file(cfg, name, kind):
    """The subject list's path in the publish line: a placeholder for the root, never a path."""
    if "summary_root" in cfg.given_roots:
        return f"SUMMARY_ROOT/{name}/data/{data.QUALIFYING}"
    root = "OUTPUT_ROOT/summary" if kind == "derivative" else "REPORT_ROOT/summary"
    return f"{root}/{name}/data/{data.QUALIFYING}"


def _publish_line(cfg, ds, result, name):
    if not result["now"]:
        return "Nothing to publish: no subject qualifies now."
    if cfg.no_data:
        return f"Nothing to publish from this run: --no-data left out data/{data.QUALIFYING}."
    path = _subjects_file(cfg, name, ds["kind"])
    if ds["kind"] == "master":
        return criteria.master_publish_line(path)
    return criteria.publish_command(ds["record"], ds["required"], path)


def _run(cfg, stopper, row):
    """The master data: the pipeline state and the header cache, under select's lock."""
    state = State(cfg.reports)
    refuse_moved_project(cfg, state)
    if cfg.measure_settings:  # needs the pipeline's subjects; still before any header is read
        measure.check_subjects(cfg.measure_file, {subject for subject, _ in command.visits_in_state(state)})
    status = study.pipeline_status(state, cfg.uploads)
    found, profile = read_visits(cfg, state, stopper.event)
    described = found["described"]
    row.update(completed=len(described), cached=found["cached"], held=sum(found["not_described"].values()))
    if stopper.event.is_set():
        row["outcome"] = "terminated" if stopper.signum == signal.SIGTERM else "interrupted"
        print("Stopped; no summary was written. The header cache keeps the uploads read so far.", flush=True)
        return _stopped(stopper)
    sessions = data.session_rows(state, found["seen"])
    held = {"counts": health.pipeline_counts(state, sessions, cfg, status), "gaps": health.gap_counts(state),
            "problems": health.problems(state, sessions, cfg), "shared": health.shared_sittings(found["sittings"])}
    # 0.26.0: the reference CSV's sessions, each processed, uploaded but not processed, or not uploaded
    held["listed"] = reference.statuses(reference.read(cfg), {(v["subject"], v["day"]) for v in described},
                                       held["problems"])
    ds = {"kind": "master", "records": described, "state": state, "seen": found["seen"],
          "required": list(cfg.required or []), "require_from": "option" if cfg.required else "master",
          "has_family": True, "present": None, "column": "subject_id", "record": None, "health": held}
    extra = {"scope": _scope(cfg, found), "status": status, "sessions_described": found["sessions"],
             "held_why": health.held_why(held["counts"]),
             "shared": {"count": held["shared"]["count"], "data": not cfg.no_data},
             "not_described": found["not_described"],
             "outside": found["outside"] if cfg.date_from or cfg.date_to else None,
             "listed": reference.summary_text(held["listed"])}
    keys = {"identity": {"profile": profile["name"], "profile_version": profile["version"],
                         "min_tensor_directions": profile["roles"]["DWI"].get("min_tensor_directions", 6),
                         "contrast_unknown": profile["contrast_unknown"]}}
    return _finish(cfg, stopper, ds, extra, keys, row)


def _run_derivative(cfg, stopper):
    """A select folder (0.12.0): its selection.csv, as the cohort command read it. No lock, no history row."""
    sel = derivative.read(cfg)
    if cfg.measure_settings:
        measure.check_subjects(cfg.measure_file, sel["subjects"])
        measure.limit_sets(cfg.measure_settings, sel["listed"])
    record = sel["record"]
    written = f"written {sel['when']} by select {record.get('package_version')}" if sel["time_from"] == "record" \
        else f"file time {sel['when']}"
    select = criteria.select_line(record)
    ds = {"kind": "derivative", "records": sel["records"], "state": None, "seen": None, "required": sel["required"],
          "require_from": sel["require_from"], "has_family": sel["has_family"], "present": sel["listed"],
          "column": sel["column"], "record": record, "select": select}
    records = sel["records"]
    outside = None
    if cfg.date_from or cfg.date_to:
        inside = {v["subject"] for v in records if v["status"] != "outside_dates"}
        outside = (sum(v["status"] == "outside_dates" for v in records), len(sel["subjects"] - inside))
    counted = [v for v in records if v["counted"]]
    extra = {"warnings": sel["warnings"], "written": written, "n_subjects_file": len(sel["subjects"]),
             "n_visits_file": sel["n_visits_file"], "since": sel["since"], "select": select,
             "scope": f"every session in selection.csv{_window(cfg)}",
             "availability": {"evaluated": len(counted), "outside": outside,
                              "not_ready": sum(v["status"] == "not_ready" for v in records),
                              "roles": [(role, Counter(r["outcome"] for v in counted for r in v["rows"]
                                                       if r["role"] == role)) for role in sel["listed"]]},
             "volume_note": sel["volume_note"], "not_current": sel["not_current"],
             # 0.30.0: the protocol check compares the settings selection_volumes.csv holds
             "settings_skip": "" if sel["volumes"]["matches"] else
             "no selection_volumes.csv that matches selection.csv: it holds the settings"}
    keys = {"selection_csv": {"file": derivative.SELECTION, "sha256": sel["digest"], "rows": len(sel["rows"]),
                              "written": sel["when"], "time_from": sel["time_from"]},
            "selection_volumes_csv": dict(sel["volumes"]),
            "run_record": {"present": sel["present"], "matches": record is not None,
                           **({"run_id": record.get("run_id"), "package_version": record.get("package_version"),
                               "scope": record.get("scope"), "profile_sha256": record.get("profile_sha256")}
                              if record else {})},
            "warnings": sel["warnings"]}
    return _finish(cfg, stopper, ds, extra, keys, None)


def _finish(cfg, stopper, ds, extra, keys, row):
    """What both data sets share: the modalities, the counts, the criteria, the plots, the text, criteria.json and the
    folder. row: the master's history row (None on a select folder)."""
    kind, records = ds["kind"], ds["records"]
    master = kind == "master"
    counted = [v for v in records if v["counted"]]
    scope = data.scope_of(records)
    on = cfg.criteria
    required = ds["required"] if on else None
    listed, source, localizer, left_out, cells = resolve_modalities(cfg, counted, required, ds["present"])
    skipped = {} if master else skipped_sets(ds["present"])
    counts = study.count(counted, listed, None if master else [s["subject_id"] for s in scope])
    visits, subjects = counts["visits"], counts["subjects"]
    # 0.24.0: the Included line, with the scope's numbers as 0.23.0 counted them (the master data's described sessions
    # and their subjects; a select folder's evaluated sessions and every subject in scope), is the first head line of
    # every plot; the study and measure plots' leads no longer end with the scope.
    set_name = data_set_name(cfg, master)
    included = summary.included_line(set_name, subjects, visits, _window(cfg))
    head = [included] if master else [included, f"Select: {ds['select']}"]
    result = None
    held = ds.get("health")
    more = None
    if on:
        criteria.evaluate(cfg, scope, kind, required)
        result = criteria.result(scope)
        criteria_line = f"criteria: {criteria.criteria_words(cfg, required, ds['require_from'])}"
        criteria_head = head + ["Criteria: " + criteria_line.split(": ", 1)[1]]  # a capital in the plots (0.24.0)
        if master:  # 0.16.0: the Result block's once fixed line
            more = result["once_fixed"] = health.more_once_fixed(scope, held["problems"]["placed"], cfg)
    else:
        criteria_line = criteria.NONE_LINE
        criteria_head = head
    how = plots.mode(cfg.dry_run, cfg.no_plots)
    found_plots = [] if cfg.dry_run else tables.study_plots(
        counted, listed, head, "", source == "all", chosen=not master, has_family=ds["has_family"],
        skipped=skipped)
    if not cfg.dry_run:  # 0.16.0: after the seven study plots, each on its own kind of data only
        found_plots += [tables.pipeline_status(held["counts"], head),
                        tables.date_gaps(held["gaps"], head, health.GAP_BINS, (health.NOT_KNOWN, health.NO_DATES),
                                         (health.PREPARED_PART, health.HELD_PART))] if master else \
            [tables.select_outcomes(extra["availability"], head, summary.OUTCOME_ORDER)]
    found_names, names_skip = [], "dry run"
    if not cfg.dry_run:  # 0.28.0: the protocol names, a figure per listed modality with a session
        found_names, names_skip = names.read(cfg, kind, counted, listed, stopper.event)
        found_plots += tables.protocol_names(found_names, counted, listed, head, chosen=not master, skip=names_skip)
    # 0.30.0: the protocol check, from the scan rows already built; a select folder without the volume facts has no
    # settings to compare
    check_skip = extra.get("settings_skip", "")
    checked = settings.check([] if check_skip else settings.scans(counted, listed))
    # 0.31.0: the image check, on the master data: each counted scan's numbers, and the unusual ones of each group
    imaged = image_check.run(cfg, counted, stopper.event) if master else None
    match = m = None
    if cfg.measure_settings:
        match = measure.match(cfg.measure_settings, cfg.measure_file, counted)
        m = measure.counts(match)
        if not cfg.dry_run:  # 0.17.0: the measure timeline is one of the plots, drawn into plots/ only
            found_plots += tables.measure_plots(m, head, "", measure.skip(m)) + [
                measure.timeline_plot(match, m, head)]
    if not cfg.dry_run:
        found_plots += longitudinal.build(cfg, kind, (head, criteria_head), scope, result, listed, cells,
                                          ds["has_family"], skipped, ds["present"],
                                          (held["problems"], more) if master else None,
                                          held["listed"] if master else None)
    facts = {"version": __version__, "kind": kind, "counts": counts, "n_visits": visits, "included": included,
             "modalities": summary.modalities_line(listed, source, localizer, left_out), "criteria_line": criteria_line,
             "has_family": ds["has_family"], "skipped_sets": skipped, "result": result, **extra,
             # 0.28.0: the Protocol names block, counts only
             "names": {"counts": names.counts(found_names, listed), "skip": names_skip, "chosen": not master,
                       "file": f"{data.FOLDER}/{data.NAMES_TEXT}" if not cfg.no_data else ""},
             # 0.30.0: the Protocol check block, counts only
             "settings": {"counts": settings.counts(checked, listed), "skip": check_skip, "chosen": not master,
                          "file": f"{data.FOLDER}/{settings.ODD_FILE}" if not cfg.no_data and not cfg.dry_run
                          else ""}}
    if imaged is not None:
        facts["image_check"] = {"check": imaged, "data": not cfg.no_data}
    if match:
        facts["measure"] = {"read": measure.read_counts(match), "counts": m}
    notes = [f"timeline cells: the first {longitudinal.MOST} modalities ({join_words(cells[:longitudinal.MOST])})"] \
        if len(cells) > longitudinal.MOST else []
    plots_line = plots.summary_line(found_plots, how, notes, ids=not cfg.no_data)
    data_line = _data_line(cfg, match is not None, kind, on, extra.get("volume_note", ""))
    if cfg.dry_run:
        facts["ending"] = [plots_line, data_line,
                           "Dry run: nothing was written; run without --dry-run to write the folder."]
        print(summary.render(facts), flush=True)
        return 0
    # 0.30.0: the protocol check's two files follow the protocol names, before the subject list of the criteria
    plain = data.files(kind, False)
    files = [f"{data.FOLDER}/{name}" for name in (*plain, *settings.FILES, *data.files(kind, on)[len(plain):])]
    record = {"package_version": __version__, "run_id": cfg.run_id, "data_set": kind,
              "given": {"modalities": cfg.modalities, "visits_from": cfg.visits_from, "visits_to": cfg.visits_to,
                        "no_plots": cfg.no_plots, "no_data": cfg.no_data, "roots_given": cfg.given_roots,
                        "data_name": cfg.data_name},
              "resolved": {"modalities": listed, "modalities_from": source,
                           "visits_from": cfg.date_from.isoformat() if cfg.date_from else None,
                           "visits_to": cfg.date_to.isoformat() if cfg.date_to else None, "data_name": set_name}}
    if master:
        record.update(keys)
    record.update(plots={"how": how, "matplotlib": plots.matplotlib_version() if how == "draw" else None},
                  data={"written": not cfg.no_data, "files": [] if cfg.no_data else files},
                  protocol_names=names.criteria(),  # 0.28.0
                  protocol_check=settings.criteria())  # 0.30.0
    if imaged is not None:  # 0.31.0
        record["image_check"] = dict(image_check.criteria(), ran=not imaged["skip"], not_run=imaged["skip"])
    if not master:
        record.update(keys)
    record["criteria"] = {"given": criteria.given(cfg), "resolved": criteria.resolved(cfg, required,
                                                                                      ds["require_from"])} \
        if on else None
    if match:
        record["measure"] = measure.criteria(match)
        if not cfg.no_data:
            record["data"]["files"] += [f"{data.FOLDER}/{name}" for name in measure.FILES]
    try:
        with fsutil.new_folder(cfg.summary_root, cfg.run_id[:15]) as (building, name):
            facts["ending"] = [plots_line, data_line, _written(cfg, name, kind)]
            if on:
                facts["ending"].append(_publish_line(cfg, ds, result, name))
            text = summary.render(facts)
            (building / "summary.txt").write_bytes((text + "\n").encode("utf-8"))
            (building / "criteria.json").write_bytes(
                (json.dumps(record, indent=1, ensure_ascii=True, allow_nan=False) + "\n").encode("utf-8"))
            plots.write(building, found_plots, how, ids=not cfg.no_data)
            if not cfg.no_data:
                data.write(building, ds["state"], ds["seen"], records, kind, scope, on, ds["column"], skipped,
                           (ds.get("health") or {}).get("shared"), (ds.get("health") or {}).get("listed"),
                           names.rows(found_names, listed),
                           names.text(found_names, listed, chosen=not master, skip=names_skip),
                           imaged["scans"] if imaged else None)
                settings.write_data(building / data.FOLDER, checked, listed)
                if match:
                    measure.write_data(building / data.FOLDER, match)
            if stopper.event.is_set():
                raise InterruptedError
    except InterruptedError:
        if row is not None:
            row["outcome"] = "terminated" if stopper.signum == signal.SIGTERM else "interrupted"
        print("Stopped; the unfinished summary folder was removed. Nothing else was written.", flush=True)
        return _stopped(stopper)
    print(text, flush=True)
    if row is not None:
        row["outcome"] = "ok"
    return 0
