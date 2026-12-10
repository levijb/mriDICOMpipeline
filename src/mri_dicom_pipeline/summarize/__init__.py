"""The summarize command (0.10.0): a description of the whole study, every converted visit, right after convert.

It needs no select and reads none of select's reports. It reads what select reads, through select's own steps
(selection.command: visits_in_state, read_visit, merge_visit, analyze_visit): the pipeline state, each converted
session's header facts through metadata.session_metadata and its header cache, and identity.analyze for the roles,
families and contrast phase (T1 against T1_POST). It never calls rules.decide_session: nothing is ranked, required,
reviewed or overridden.

It runs under select's lock (runner.main) and writes only the header cache entries select would write, byte for
byte, one run_history.csv row, and one new folder REPORT_ROOT/summary/<date_time>/ (--summary-root), built as
.building_<name> and renamed when complete. That folder, like the console summary, holds counts only: no subject ID,
no visit date and no path; apart from its data/ subfolder (0.10.1, left out with --no-data), whose CSV files hold the
rows behind the counts, with subject IDs, visit dates and NIfTI paths (summarize.data).

With --measure (0.11.0), an outside test is matched to the described visits (summarize.measure): a summary block and
two plots of counts, and in data/ the matched rows, every subject's pairs and a timeline at calendar dates. Without
--measure, every file and line is 0.10.1's.
"""

from __future__ import annotations

from collections import Counter
import json
import logging
import signal
import sys
import time

from .. import __version__, fsutil, plots, recovery, reports
from ..describe import MODALITY_ORDER, plural
from ..plots import tables
from ..selection import command, rules
from ..state import State, refuse_moved_project
from . import data, measure, study, summary

LOGGER = logging.getLogger("mri_dicom_pipeline.summarize")
DEFAULT_MODALITIES = ("T1", "FLAIR")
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


def resolve_modalities(cfg, visits):
    """(listed, source, localizer named): the modalities of the per-modality text and plots."""
    named = list(cfg.modality_names or ())
    if cfg.modalities_all:
        present = {m for v in visits for m in v["modalities"]}
        chosen = (present - {"LOCALIZER"}) | set(named)
        return sorted(chosen, key=MODALITY_ORDER.index), "all", "LOCALIZER" in named
    if named:
        return sorted(set(named), key=MODALITY_ORDER.index), "option", "LOCALIZER" in named
    return list(DEFAULT_MODALITIES), "default", False


def _stopped(stopper):
    return 143 if stopper.signum == signal.SIGTERM else 130


def run(cfg, stopper):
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


def _data_line(cfg, timeline=None):
    """The summary's Data line (0.10.1). With --measure (0.11.0), timeline is (pages drawn, why not drawn): the line
    counts the measure files, names the timeline, and says that data/ also holds measure values."""
    if cfg.dry_run:
        return "Data: not written (dry run)"
    if cfg.no_data:
        return "Data: not written (--no-data)"
    if timeline is None:
        return f"Data: {len(data.FILES)} CSV files in data/ (subject IDs and visit dates; share summary.txt, plots/ " \
               "and tables/ only)"
    pages, reason = timeline
    files = len(data.FILES) + len(measure.FILES)
    what = f"{files} CSV files and the measure timeline ({plural(pages, 'page')})" if pages else f"{files} CSV files"
    tail = f"; measure timeline not drawn ({reason})" if reason else ""
    return f"Data: {what} in data/ (subject IDs, dates and measure values; share summary.txt, plots/ and tables/ " \
           f"only){tail}"


def _timeline(cfg, how, m):
    """(pages, why not drawn) of the measure timeline in data/."""
    from ..plots.measure_timeline import page_count
    if how == "no_plots":
        return 0, "--no-plots"
    if how == "missing":
        return 0, "install mri-dicom-pipeline[plots]"
    reason = measure.timeline_skip(m)
    return (0, reason) if reason else (page_count(m["subjects"]), "")


def _written(cfg, name):
    folder = cfg.summary_root / name
    if folder.is_relative_to(cfg.project_root):
        return f"Wrote {folder.relative_to(cfg.project_root).as_posix()}/ in the project."
    if "summary_root" in cfg.given_roots:
        return f"Wrote {name}/ in the --summary-root folder."
    return f"Wrote {name}/ in REPORT_ROOT/summary."


def _run(cfg, stopper, row):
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
    listed, source, localizer = resolve_modalities(cfg, described)
    counts = study.count(described, listed)
    subjects = counts["subjects"]
    scope_words = f"{counts['visits']} visit{'' if counts['visits'] == 1 else 's'} of {subjects} " \
                  f"subject{'' if subjects == 1 else 's'}, every converted visit{_window(cfg)}"
    how = plots.mode(cfg.dry_run, cfg.no_plots)
    found_plots = [] if cfg.dry_run else tables.study_plots(described, listed, [], scope_words, source == "all")
    result = m = timeline = None
    if cfg.measure_settings:
        result = measure.match(cfg.measure_settings, cfg.measure_file, described)
        m = measure.counts(result)
        if not cfg.dry_run:
            found_plots += tables.measure_plots(m, [], scope_words, measure.skip(m))
            timeline = _timeline(cfg, how, m)
    facts = {"version": __version__, "scope": _scope(cfg, found), "status": status,
             "modalities": summary.modalities_line(listed, source, localizer), "counts": counts,
             "n_visits": counts["visits"], "sessions_described": found["sessions"],
             "not_described": found["not_described"],
             "outside": found["outside"] if cfg.date_from or cfg.date_to else None}
    if result:
        facts["measure"] = {"read": measure.read_counts(result), "counts": m}
    plots_line = plots.summary_line(found_plots, how)
    data_line = _data_line(cfg, timeline)
    if cfg.dry_run:
        facts["ending"] = [plots_line, data_line,
                           "Dry run: nothing was written; run without --dry-run to write the folder."]
        print(summary.render(facts), flush=True)
        return 0
    criteria = {"package_version": __version__, "run_id": cfg.run_id,
                "given": {"modalities": cfg.modalities, "visits_from": cfg.visits_from, "visits_to": cfg.visits_to,
                          "no_plots": cfg.no_plots, "no_data": cfg.no_data, "roots_given": cfg.given_roots},
                "resolved": {"modalities": listed, "modalities_from": source,
                             "visits_from": cfg.date_from.isoformat() if cfg.date_from else None,
                             "visits_to": cfg.date_to.isoformat() if cfg.date_to else None},
                "identity": {"profile": profile["name"], "profile_version": profile["version"],
                             "min_tensor_directions": profile["roles"]["DWI"].get("min_tensor_directions", 6),
                             "contrast_unknown": profile["contrast_unknown"]},
                "plots": {"how": how, "matplotlib": plots.matplotlib_version() if how == "draw" else None},
                "data": {"written": not cfg.no_data,
                         "files": [] if cfg.no_data else [f"{data.FOLDER}/{name}" for name, _ in data.FILES]}}
    if result:
        criteria["measure"] = measure.criteria(result)
        if not cfg.no_data:
            pages = timeline[0]
            criteria["data"]["files"] += [f"{data.FOLDER}/{name}" for name in measure.FILES] + \
                ([f"{data.FOLDER}/measure_timeline.pdf"] if pages else []) + \
                [f"{data.FOLDER}/measure_timeline_p{k}.png" for k in range(1, pages + 1)]
    try:
        with fsutil.new_folder(cfg.summary_root, cfg.run_id[:15]) as (building, name):
            facts["ending"] = [plots_line, data_line, _written(cfg, name)]
            text = summary.render(facts)
            (building / "summary.txt").write_bytes((text + "\n").encode("utf-8"))
            (building / "criteria.json").write_bytes(
                (json.dumps(criteria, indent=1, ensure_ascii=True, allow_nan=False) + "\n").encode("utf-8"))
            plots.write(building, found_plots, how)
            if not cfg.no_data:
                data.write(building, state, found["seen"], described)
                if result:
                    measure.write_data(building / data.FOLDER, result, bool(timeline[0]))
            if stopper.event.is_set():
                raise InterruptedError
    except InterruptedError:
        row["outcome"] = "terminated" if stopper.signum == signal.SIGTERM else "interrupted"
        print("Stopped; the unfinished summary folder was removed. Nothing else was written.", flush=True)
        return _stopped(stopper)
    print(text, flush=True)
    row["outcome"] = "ok"
    return 0
