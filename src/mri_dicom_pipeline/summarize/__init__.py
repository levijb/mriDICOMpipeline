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

The folder is built as .building_<name> and renamed when complete. Like the console summary, it holds counts only: no
subject ID, no visit date and no path; apart from its data/ subfolder (0.10.1, left out with --no-data), whose CSV
files hold the rows behind the counts, with subject IDs, visit dates and NIfTI paths (summarize.data), and which
since 0.12.1 holds a copy of the subject timelines with each lane labelled by its subject ID, drawn whenever
plots/timelines.pdf is (plots.write_data_timelines); since 0.13.0 also a copy of each scan set's timeline drawn,
since 0.15.0 of the seven-modality timeline, and since 0.16.0 of the problem timeline (drawn whenever any timeline
is).

With criteria (0.12.0: --require, --min-visits, --min-interval, --max-interval and --min-span, the cohort command's),
the run also finds each subject's qualifying chain (summarize.criteria), draws the cohort command's plots
(summarize.longitudinal) and writes data/qualifying_subjects.csv for select --publish --subjects.

With --measure (0.11.0), an outside test is matched to the counted visits (summarize.measure): a summary block and two
plots of counts, and in data/ the matched rows, every subject's pairs and a timeline at calendar dates.

Since 0.16.0 the master data's summary also draws what holds data back (summarize.health): pipeline_status (the
sessions not in the summary by cause, the ZIPs not prepared by category and folder), date_gaps (how far apart the
DICOM, ZIP-name and reference dates are) and timelines_problems.pdf (the subjects with a problem visit); the Pipeline
status block gains a "held, why" line and, with criteria, the Result block a "once fixed" line. A select folder's
summary draws select_outcomes instead (its Availability block as bars). Neither kind builds the other's plots.
"""

from __future__ import annotations

from collections import Counter
import json
import logging
import signal
import sys
import time

from .. import __version__, fsutil, plots, recovery, reports
from ..describe import MODALITY_ORDER, join_words, plural
from ..plots import tables
from ..selection import command, rules
from ..state import State, refuse_moved_project
from . import criteria, data, derivative, health, longitudinal, measure, study, summary

LOGGER = logging.getLogger("mri_dicom_pipeline.summarize")
# The default modalities (0.12.0): the scan sets' (plots.tables.SCAN_SETS; T1_POST joins with its set in 0.15.0), in
# describe.MODALITY_ORDER wherever they are listed; the timeline cells keep T1 and FLAIR.
DEFAULT_MODALITIES = ("T1", "FLAIR", "T2", "DWI", "SWI", "QSM", "T1_POST")
DEFAULT_CELLS = ("T1", "FLAIR")
PROGRESS_SECONDS = 30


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
    """Every visit's description, as select reads it: (described records, counts), and in found["seen"] each session's
    outcome for data/pipeline_sessions.csv: (key, entry, visit date, described, reason, outside the dates)."""
    profile = rules.load_profile(None, {})  # identity's two settings: min_tensor_directions, contrast_unknown
    blocked, intent_keys = recovery.blocked_keys(state), command._open_intent_keys(cfg)
    visits = command.visits_in_state(state)
    found = {"described": [], "not_described": Counter(), "outside": 0, "sessions": 0, "cached": 0, "read": 0,
             "seen": []}
    started = last = time.monotonic()
    for i, ((subject, date), members) in enumerate(sorted(visits.items())):
        if stop.is_set():
            break
        now = time.monotonic()
        if now - last >= PROGRESS_SECONDS:
            print(f"Reading headers: {i} of {len(visits)} visits; {elapsed_text(now - started)} elapsed",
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
                                                 lambda key, error: None)
        except InterruptedError:
            break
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
    cache = f"header facts from the cache for {found['cached']} visit{'' if found['cached'] == 1 else 's'}, " \
            f"read for {found['read']}"
    return f"every converted visit{_window(cfg)}; {cache}"


def _window(cfg):
    start = cfg.date_from.isoformat() if cfg.date_from else None
    end = cfg.date_to.isoformat() if cfg.date_to else None
    if start and end:
        return f"; visits dated {start} to {end} only"
    if start:
        return f"; visits dated {start} or later only"
    return f"; visits dated {end} or earlier only" if end else ""


def _data_line(cfg, timeline=None, kind="master", on=False, note="", subjects=None):
    """The summary's Data line (0.10.1). subjects (0.12.1) is (pages drawn, why not drawn, PDFs drawn) of the subject
    timelines in data/ (0.13.0: timelines.pdf and each scan set's: '(7 PDFs, 31 pages)'), and with --measure (0.11.0)
    timeline is (pages, why not drawn) of the measure timeline: the line counts the CSV files, names each timeline
    drawn with its pages, and says why one is not drawn, once for both when the reason is the same; with --measure it
    says that data/ also holds measure values. A select folder (0.12.0) writes no pipeline_sessions.csv, and its line
    says so, and why scans.csv lacks the volume facts."""
    if cfg.dry_run:
        return "Data: not written (dry run)"
    if cfg.no_data:
        return "Data: not written (--no-data)"
    n = len(data.files(kind, on)) + (len(measure.FILES) if timeline is not None else 0)
    tail = "; pipeline_sessions.csv is written for the master data only" if kind == "derivative" else ""
    tail += f"; {note}" if note else ""
    figures = [("subject", subjects), ("measure", timeline)]
    figures = [(name, facts) for name, facts in figures if facts is not None]
    what = [f"{n} CSV files"] + [f"the {_timeline_words([name])} ({_pages_text(name, facts)})"
                                 for name, facts in figures if facts[0]]
    reasons = {}
    for name, (pages, reason, *_) in figures:
        if not pages:
            reasons.setdefault(reason, []).append(name)
    not_drawn = "".join(f"; {_timeline_words(names)} not drawn ({reason})" for reason, names in reasons.items())
    held = "subject IDs and visit dates" if timeline is None else "subject IDs, dates and measure values"
    return f"Data: {join_words(what)} in data/ ({held}; share summary.txt, plots/ and tables/ only){not_drawn}{tail}"


def _pages_text(name, facts):
    """'7 PDFs, 31 pages' for the subject timelines (0.13.0), '2 pages' for the measure timeline."""
    return plots.timeline_words(facts[2], facts[0]) if name == "subject" else plural(facts[0], "page")


def _timeline_words(names):
    """'subject timelines', 'measure timeline', 'subject and measure timelines'."""
    if names == ["measure"]:
        return "measure timeline"
    return f"{join_words(names)} timelines"


def _subject_timelines(how, found):
    """(pages, why not drawn, PDFs) of the subject timelines in data/ (0.12.1): drawn exactly when plots/timelines.pdf
    is, with as many pages, and since 0.13.0 with each scan set's drawn into plots/. 0.16.0: every timeline drawn into
    plots/; the problem timeline can be drawn when timelines.pdf is not (nothing described yet). None drawn: the reason
    is timelines.pdf's."""
    if how == "no_plots":
        return 0, "--no-plots", 0
    if how == "missing":
        return 0, "install mri-dicom-pipeline[plots]", 0
    pages = plots.timeline_pages(found)
    if not pages:
        return 0, next(p.skip for p in found if p.kind == "timelines"), 0
    return pages, "", plots.timeline_pdfs(found)


def _timeline(cfg, how, m):
    """(pages, why not drawn) of the measure timeline in data/."""
    from ..plots.measure_timeline import page_count
    if how == "no_plots":
        return 0, "--no-plots"
    if how == "missing":
        return 0, "install mri-dicom-pipeline[plots]"
    reason = measure.timeline_skip(m)
    return (0, reason) if reason else (page_count(m["subjects"]), "")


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
        print("Stopped; no summary was written. The header cache keeps the sessions read so far.", flush=True)
        return _stopped(stopper)
    sessions = data.session_rows(state, found["seen"])
    held = {"counts": health.pipeline_counts(state, sessions, cfg, status), "gaps": health.gap_counts(state),
            "problems": health.problems(state, sessions, cfg)}
    ds = {"kind": "master", "records": described, "state": state, "seen": found["seen"],
          "required": list(cfg.required or []), "require_from": "option" if cfg.required else "master",
          "has_family": True, "present": None, "column": "subject_id", "record": None, "health": held}
    extra = {"scope": _scope(cfg, found), "status": status, "sessions_described": found["sessions"],
             "held_why": health.held_why(held["counts"]),
             "not_described": found["not_described"],
             "outside": found["outside"] if cfg.date_from or cfg.date_to else None}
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
             "scope": f"every visit in selection.csv{_window(cfg)}",
             "availability": {"evaluated": len(counted), "outside": outside,
                              "not_ready": sum(v["status"] == "not_ready" for v in records),
                              "roles": [(role, Counter(r["outcome"] for v in counted for r in v["rows"]
                                                       if r["role"] == role)) for role in sel["listed"]]},
             "volume_note": sel["volume_note"]}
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
    if master:
        scope_words = f"{plural(visits, 'visit')} of {plural(subjects, 'subject')}, every converted visit{_window(cfg)}"
    else:
        scope_words = f"{plural(visits, 'evaluated visit')} of {plural(subjects, 'subject')} in selection.csv" \
                      f"{_window(cfg)}"
    head = [summary.MASTER_COUNTED] if master else [summary.DERIVATIVE_COUNTED, f"select: {ds['select']}"]
    result = None
    held = ds.get("health")
    more = None
    if on:
        criteria.evaluate(cfg, scope, kind, required)
        result = criteria.result(scope)
        criteria_line = f"criteria: {criteria.criteria_words(cfg, required, ds['require_from'])}"
        if master:  # 0.16.0: the Result block's once fixed line
            more = result["once_fixed"] = health.more_once_fixed(scope, held["problems"]["placed"], cfg)
    else:
        criteria_line = criteria.NONE_LINE
    criteria_head = head + [criteria_line] if on else head
    how = plots.mode(cfg.dry_run, cfg.no_plots)
    found_plots = [] if cfg.dry_run else tables.study_plots(
        counted, listed, head, scope_words, source == "all", chosen=not master, has_family=ds["has_family"],
        skipped=skipped, n_subjects=subjects)
    if not cfg.dry_run:  # 0.16.0: after the seven study plots, each on its own kind of data only
        found_plots += [tables.pipeline_status(held["counts"], head),
                        tables.date_gaps(held["gaps"], head, health.GAP_BINS, (health.NOT_KNOWN, health.NO_DATES),
                                         (health.PREPARED_PART, health.HELD_PART))] if master else \
            [tables.select_outcomes(extra["availability"], head, summary.OUTCOME_ORDER)]
    match = m = timeline = subject_timelines = None
    if cfg.measure_settings:
        match = measure.match(cfg.measure_settings, cfg.measure_file, counted)
        m = measure.counts(match)
        if not cfg.dry_run:
            found_plots += tables.measure_plots(m, head, scope_words, measure.skip(m))
            timeline = _timeline(cfg, how, m)
    if not cfg.dry_run:
        found_plots += longitudinal.build(cfg, kind, (head, criteria_head), scope, result, listed, cells,
                                          ds["has_family"], skipped, ds["present"],
                                          (held["problems"], more) if master else None)
        subject_timelines = _subject_timelines(how, found_plots)
    facts = {"version": __version__, "kind": kind, "counts": counts, "n_visits": visits,
             "modalities": summary.modalities_line(listed, source, localizer, left_out), "criteria_line": criteria_line,
             "has_family": ds["has_family"], "skipped_sets": skipped, "result": result, **extra}
    if match:
        facts["measure"] = {"read": measure.read_counts(match), "counts": m}
    notes = [f"timeline cells: the first {longitudinal.MOST} modalities ({join_words(cells[:longitudinal.MOST])})"] \
        if len(cells) > longitudinal.MOST else []
    plots_line = plots.summary_line(found_plots, how, notes,
                                    plots.timeline_pages(found_plots) if how == "draw" else 0)
    data_line = _data_line(cfg, timeline, kind, on, extra.get("volume_note", ""), subject_timelines)
    if cfg.dry_run:
        facts["ending"] = [plots_line, data_line,
                           "Dry run: nothing was written; run without --dry-run to write the folder."]
        print(summary.render(facts), flush=True)
        return 0
    files = [f"{data.FOLDER}/{name}" for name in data.files(kind, on)]
    if subject_timelines[0]:
        files += [f"{data.FOLDER}/{name}" for name in plots.timeline_files(found_plots)]
    record = {"package_version": __version__, "run_id": cfg.run_id, "data_set": kind,
              "given": {"modalities": cfg.modalities, "visits_from": cfg.visits_from, "visits_to": cfg.visits_to,
                        "no_plots": cfg.no_plots, "no_data": cfg.no_data, "roots_given": cfg.given_roots},
              "resolved": {"modalities": listed, "modalities_from": source,
                           "visits_from": cfg.date_from.isoformat() if cfg.date_from else None,
                           "visits_to": cfg.date_to.isoformat() if cfg.date_to else None}}
    if master:
        record.update(keys)
    record.update(plots={"how": how, "matplotlib": plots.matplotlib_version() if how == "draw" else None},
                  data={"written": not cfg.no_data, "files": [] if cfg.no_data else files})
    if not master:
        record.update(keys)
    record["criteria"] = {"given": criteria.given(cfg), "resolved": criteria.resolved(cfg, required,
                                                                                      ds["require_from"])} \
        if on else None
    if match:
        record["measure"] = measure.criteria(match)
        if not cfg.no_data:
            pages = timeline[0]
            record["data"]["files"] += [f"{data.FOLDER}/{name}" for name in measure.FILES] + \
                ([f"{data.FOLDER}/measure_timeline.pdf"] if pages else []) + \
                [f"{data.FOLDER}/measure_timeline_p{k}.png" for k in range(1, pages + 1)]
    try:
        with fsutil.new_folder(cfg.summary_root, cfg.run_id[:15]) as (building, name):
            facts["ending"] = [plots_line, data_line, _written(cfg, name, kind)]
            if on:
                facts["ending"].append(_publish_line(cfg, ds, result, name))
            text = summary.render(facts)
            (building / "summary.txt").write_bytes((text + "\n").encode("utf-8"))
            (building / "criteria.json").write_bytes(
                (json.dumps(record, indent=1, ensure_ascii=True, allow_nan=False) + "\n").encode("utf-8"))
            plots.write(building, found_plots, how)
            if not cfg.no_data:
                data.write(building, ds["state"], ds["seen"], records, kind, scope, on, ds["column"], skipped)
                if subject_timelines[0]:
                    plots.write_data_timelines(building / data.FOLDER, found_plots)
                if match:
                    measure.write_data(building / data.FOLDER, match, bool(timeline[0]))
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
