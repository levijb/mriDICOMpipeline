"""summarize --output-root (0.12.0): a select output folder, described from select's reports as the cohort command read
them (0.9.0 to 0.11.0).

Read-only toward the project. It reads DIR/selection.csv and the run record beside it (selection_run.json), and
DIR/selection_volumes.csv when it is there, for scans.csv's volume columns only, and DIR/not_current.csv when it is
there, for its count only (0.21.0); and, to warn only,
REPORT_ROOT/run_history.csv and the overrides file the record names. It opens no image, DICOM file or pipeline state,
takes no lock and writes no log and no history row. Nothing a select run does can be broken by it: select replaces
these files whole (a temporary file, then a rename), and a select that rewrites selection.csv while it is read makes
the run stop (CHANGED) before anything is written.

A visit's units are the scans select chose or kept, one per modality: the selection.csv row of a modality whose
outcome is selected, selected_fallback or kept_all, read as summarize reads a series (study.unit): the quality bin
from mr_acq and native_mm, the acquisition type, the family, the field strength and the manufacturer. A kept_all row
names no scan, so its unit has unknown quality and family. No count reads selection_volumes.csv, so a selection.csv
copied alone gives the same counts.
"""

from __future__ import annotations

import csv
from datetime import datetime
import hashlib
import io
import re

from .. import fsutil, roster
from ..describe import largest_side, quality_bin, scanner_label
from ..selection import rules
from ..selection.command import NOT_CURRENT, NOT_CURRENT_FIELDS, RUN_RECORD

SELECTION = "selection.csv"
VOLUMES = "selection_volumes.csv"
HISTORY = "run_history.csv"
OUTCOMES = ("selected", "selected_fallback", "kept_all", "review_required", "no_eligible_candidate", "missing",
            "source_not_ready", "session_excluded")
PRESENT = frozenset({"selected", "selected_fallback", "kept_all"})
CHOSEN = frozenset({"selected", "selected_fallback"})
# select decides the whole session on these (rules.session_requirement): its modality outcomes are not known yet.
SCANNER_REVIEW = frozenset({"field_strength_unknown", "manufacturer_unknown"})
COLUMNS = ("subject_id", "session", "sessions", "role", "outcome", "reasons", "mr_acq", "native_mm", "field_t",
           "manufacturer")
# Read when present: family (0.8.0 and later) for the protocols, the rest for scans.csv.
OPTIONAL = ("family", "decided_by", "candidate_id", "source", "orientation", "contrast_phase", "contrast_evidence",
            "n_dirs", "b_max", "model", "software")
# scans.csv's columns that selection.csv lacks (0.10.1's names), from the chosen scan's row of selection_volumes.csv.
VOLUME_ONLY = ("volume_id", "series_number", "kind", "part", "acquisition_id", "image_type", "tr_ms", "te_ms", "ti_ms",
               "flip_deg", "grid_mm", "gap_mm", "n_slices", "n_volumes", "pe_dir")
VOLUME_KEYS = ("subject_id", "session", "source", "role", "fate", "candidate_id")
JOINED_FATES = frozenset({"selected", "selected_derived"})
# scans.csv's columns that a derivative takes from selection.csv.
FROM_SELECTION = ("mr_acq", "orientation", "native_mm", "b_max", "n_dirs", "contrast_phase", "contrast_evidence",
                  "manufacturer", "model", "field_t", "software")
STAMP = re.compile(r"[0-9]{8}_[0-9]{6}")

NO_RECORD = ("WARNING: no run record (selection_run.json): select 0.8.0 or older wrote selection.csv, or it was "
             "copied alone; select's options are unknown, and no modality is required unless --require names one")
UNREADABLE = ("WARNING: the run record (selection_run.json) cannot be read; it is ignored, select's options are "
              "unknown, and no modality is required unless --require names one")
MISMATCH = ("WARNING: the run record does not match selection.csv (its SHA-256 differs): another select run wrote "
            "one of them, or selection.csv was edited; the record is ignored; rerun select")
STOPPED = ("WARNING: select was stopped before it finished: selection.csv lacks the sessions it did not reach; "
           "rerun select")
OVERRIDES_CHANGED = ("WARNING: the overrides file changed after this select (a review --apply?): pending counts may "
                     "be out of date; rerun select")
CHANGED = "selection.csv changed while summarize read it (a select run?): run summarize again"
NOT_CURRENT_OTHER = ("WARNING: not_current.csv was not written by the select run that wrote selection.csv (a run "
                     "without --publish, with --session, or an older one left it): its count may be out of date; "
                     "rerun select --publish")
NOT_CURRENT_UNREADABLE = "WARNING: not_current.csv cannot be read; its count is left out: rerun select --publish"


def read_not_current(output, record):
    """(count, warnings) of select's not_current.csv (0.21.0): None and no warning when there is none. The run
    record that matches selection.csv names the not_current.csv its run wrote; any other is counted with a warning."""
    path = output / NOT_CURRENT
    if not path.is_file():
        return None, []
    try:
        raw = fsutil.retry_locked(path.read_bytes)
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
        if reader.fieldnames != NOT_CURRENT_FIELDS:
            raise ValueError("unexpected columns")
        count = sum(1 for _ in reader)
    except (OSError, ValueError, csv.Error):
        return None, [NOT_CURRENT_UNREADABLE]
    written = (record or {}).get("not_current")
    if not isinstance(written, dict) or written.get("sha256") != hashlib.sha256(raw).hexdigest():
        return count, [NOT_CURRENT_OTHER]
    return count, []


def read_record(output):
    """(record, problem): the run record, or None with 'missing' or 'unreadable'."""
    path = output / RUN_RECORD
    if not path.exists():
        return None, "missing"
    try:
        record = fsutil.read_json(path)
    except (OSError, ValueError):
        return None, "unreadable"
    csv_part = record.get("selection_csv") if isinstance(record, dict) else None
    if not isinstance(csv_part, dict) or not isinstance(csv_part.get("sha256"), str):
        return None, "unreadable"
    return record, ""


def valid_date(text):
    if not re.fullmatch(r"[0-9]{8}", text):
        return False
    try:
        datetime.strptime(text, "%Y%m%d")
    except ValueError:
        return False
    return True


def parse_selection(raw):
    """(rows, columns read) of selection.csv's bytes, checked. Errors name a row and a column, never a value."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("selection.csv is not UTF-8 text: run select again") from None
    reader = csv.DictReader(io.StringIO(text, newline=""))
    missing = [c for c in COLUMNS if c not in (reader.fieldnames or [])]
    if missing:
        raise ValueError(f"selection.csv lacks the column{'s' if len(missing) > 1 else ''} {', '.join(missing)}: "
                         "run select again, then summarize")
    columns = COLUMNS + tuple(c for c in OPTIONAL if c in reader.fieldnames)
    rows, seen = [], set()
    for number, row in enumerate(reader, 2):
        values = {k: (row.get(k) or "").strip() for k in columns}

        def fail(problem):
            raise ValueError(f"selection.csv row {number}: {problem}")

        if not roster.valid_id(values["subject_id"]):
            fail("invalid subject_id")
        if not valid_date(values["session"]):
            fail("session is not a YYYYMMDD date")
        if values["role"] not in rules.REPORT_ROLES:
            fail("unknown role")
        if values["outcome"] not in OUTCOMES:
            fail("unknown outcome")
        key = (values["subject_id"], values["session"], values["role"])
        if key in seen:
            fail("a second row for this session and modality")
        seen.add(key)
        rows.append(values)
    return rows, columns


def parse_volumes(raw):
    """selection_volumes.csv's rows (only the columns scans.csv takes and the join keys), or None when it can't be
    read."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    reader = csv.DictReader(io.StringIO(text, newline=""))
    need = VOLUME_KEYS + VOLUME_ONLY
    if any(c not in (reader.fieldnames or []) for c in need):
        return None
    return [{k: row.get(k) or "" for k in need} for row in reader]


def join_volumes(rows, volumes, columns):
    """{(subject, session, source): volume row} for every chosen row that names a scan, or None when one of them has
    no single matching volume of the same role, a fate select copies, and (when selection.csv has it) the same
    candidate: the file then belongs to another select run."""
    index = {}
    for v in volumes:
        index.setdefault((v["subject_id"], v["session"], v["source"]), []).append(v)
    found = {}
    for r in rows:
        if r["outcome"] not in CHOSEN or not r.get("source"):
            continue
        key = (r["subject_id"], r["session"], r["source"])
        match = index.get(key, [])
        if len(match) != 1 or match[0]["role"] != r["role"] or match[0]["fate"] not in JOINED_FATES or \
                ("candidate_id" in columns and match[0]["candidate_id"] != r["candidate_id"]):
            return None
        found[key] = match[0]
    return found


def _history_runs(path, stamp):
    """prepare and convert runs in run_history.csv that did work and started after stamp (YYYYMMDD_HHMMSS); None
    when the file can't be read. select, prepare and convert lock Reports/ and Niftis/, so they never overlap: a later
    run id started after select ended."""
    try:
        text = fsutil.retry_locked(path.read_bytes).decode("utf-8", errors="replace")
    except OSError:
        return None
    later = 0
    for row in csv.DictReader(io.StringIO(text, newline="")):
        run_id = (row.get("run_id") or "")[:15]
        try:
            completed = int(row.get("completed") or 0)
        except ValueError:
            completed = 0
        if row.get("stage") in ("prepare", "convert") and completed > 0 and STAMP.fullmatch(run_id) \
                and run_id > stamp:
            later += 1
    return later


def since_select(cfg, record, mtime):
    """(words, warnings) about what happened after select: prepare or convert work, and the overrides file."""
    if not cfg.reports.is_dir():
        return ("not checked (no Reports folder in the project root: run summarize from the project folder, or give "
                "--project-root)",
                [])
    warnings, words = [], []
    run_id = (record or {}).get("run_id") or ""
    stamp = run_id[:15] if STAMP.fullmatch(run_id[:15]) else datetime.fromtimestamp(mtime).strftime("%Y%m%d_%H%M%S")
    later = _history_runs(cfg.reports / HISTORY, stamp) if (cfg.reports / HISTORY).is_file() else None
    by = "" if record else " (by the file time)"
    if later is None:
        words.append("prepare and convert not checked (no run history)")
    elif later:
        words.append(f"{later} prepare or convert run{'s' if later > 1 else ''} did work{by}")
        warnings.append(f"WARNING: prepare or convert did work after this select ({later} run"
                        f"{'s' if later > 1 else ''} in the run history): selection.csv may be out of date; rerun "
                        "select")
    else:
        words.append(f"no prepare or convert work{by}")
    overrides = (record or {}).get("overrides")
    if not isinstance(overrides, dict) or "file" not in overrides:
        words.append("overrides file not checked (no run record)")
    elif not overrides.get("in_project"):
        words.append("overrides file not checked (outside the project)")
    else:
        path = cfg.project_root / overrides["file"]
        try:
            now = hashlib.sha256(fsutil.retry_locked(path.read_bytes)).hexdigest()
        except FileNotFoundError:
            now = None
        if now != overrides.get("sha256"):
            words.append("overrides file changed")
            warnings.append(OVERRIDES_CHANGED)
        else:
            words.append("overrides file unchanged")
    return "; ".join(words), warnings


def required_modalities(cfg, record, rows):
    """(required, source): the modalities a qualifying visit needs, and where they came from (option, select, all or
    none). Refuses a required modality that select did not list."""
    listed = (record.get("scope") or {}).get("modalities") if record else None
    if cfg.required is not None:
        required, source = list(cfg.required), "option"
    elif record and isinstance(listed, list):
        required, source = [r for r in rules.REPORT_ROLES if r in listed], "select"
    else:
        required, source = [], "all" if record else "none"
    present = {r["role"] for r in rows}
    if record and isinstance(listed, list):
        absent, known = [r for r in required if r not in listed], set(listed)
    elif record:
        absent, known = [], present  # select listed every modality
    else:
        absent, known = [r for r in required if r not in present], present
    if absent:
        suggest = ",".join(r for r in rules.REPORT_ROLES if r in known | set(required))
        raise ValueError(f"select did not list {', '.join(absent)}, so selection.csv has no rows for "
                         f"{'it' if len(absent) == 1 else 'them'}: rerun select with --modalities {suggest} and its "
                         "other options, then summarize")
    return required, source


def _outside(cfg, day):
    return bool((cfg.date_from and day < cfg.date_from) or (cfg.date_to and day > cfg.date_to))


def classify(rows, required, day, cfg):
    """(status, outcomes, missing, review) of one visit from its rows (one per modality), as the cohort command
    decided it."""
    if _outside(cfg, day):
        return "outside_dates", "", [], []
    found = {r["outcome"] for r in rows}
    if "source_not_ready" in found:
        return "not_ready", "", [], []
    if "session_excluded" in found:
        return "excluded", "", [], []
    by_role = {r["role"]: r["outcome"] for r in rows}
    outcomes = {role: by_role.get(role, "missing") for role in required}
    missing = [r for r in required if outcomes[r] not in PRESENT and outcomes[r] != "review_required"]
    review = [r for r in required if outcomes[r] == "review_required"]
    scanner = any(set(r["reasons"].split(";")) & SCANNER_REVIEW for r in rows)
    status = "not_qualifying" if missing else "pending" if review or scanner else "qualifying"
    return status, ";".join(f"{r}={outcomes[r]}" for r in required), missing, review


def visit_status(rows, day, cfg):
    """A visit's status without criteria: outside_dates, not_ready, excluded or evaluated (classify's order)."""
    if _outside(cfg, day):
        return "outside_dates"
    found = {r["outcome"] for r in rows}
    if "source_not_ready" in found:
        return "not_ready"
    return "excluded" if "session_excluded" in found else "evaluated"


def _number(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def unit(row):
    """One chosen or kept scan as a unit, the keys of study.unit plus select's outcome and (0.28.0, for its protocol
    name, summarize.names) its source NIfTI path, selection.csv's source ('' for kept_all)."""
    acq = row["mr_acq"]
    return {"quality": quality_bin(acq, largest_side(row["native_mm"])), "acq": acq if acq in ("2D", "3D") else "",
            "family": row.get("family") or "unknown", "field": _number(row["field_t"]),
            "maker": row["manufacturer"] or None, "outcome": row["outcome"], "source": row.get("source", "")}


def scan_row(day, row, found, volume):
    """A derivative's scans.csv row (as text): the chosen scan's facts from selection.csv, its volume columns from
    selection_volumes.csv (empty without it), and select's outcome, deciding rule, reasons and candidate."""
    out = {"subject_id": row["subject_id"], "session": row["session"], "date": day.isoformat(), "role": row["role"],
           "family": row.get("family", ""), "counted": "true", "quality": found["quality"],
           "source": row.get("source", ""), "outcome": row["outcome"], "decided_by": row.get("decided_by", ""),
           "reasons": row["reasons"], "candidate_id": row.get("candidate_id", "")}
    out.update({k: row.get(k, "") for k in FROM_SELECTION})
    out.update({k: (volume or {}).get(k, "") for k in VOLUME_ONLY})
    return out


def visit_records(cfg, rows, volumes):
    """The visit records of every visit in selection.csv, by subject and date (the record shape of study.visit_record,
    with status, counted, outcomes and rows). volumes: {(subject, session, source): volume row}."""
    grouped = {}
    for r in rows:
        grouped.setdefault((r["subject_id"], r["session"]), []).append(r)
    records = []
    for (subject, session), own in sorted(grouped.items()):
        day = datetime.strptime(session, "%Y%m%d").date()
        status = visit_status(own, day, cfg)
        counted = status in ("evaluated", "excluded")
        chosen = [r for r in own if r["outcome"] in PRESENT] if counted else []
        present = sorted(chosen, key=lambda r: rules.REPORT_ROLES.index(r["role"]))
        units = {r["role"]: unit(r) for r in present}
        field, maker = rules.scanner([{"field_t": u["field"], "manufacturer": u["maker"]} for u in units.values()])
        records.append({
            "subject": subject, "day": day.toordinal(), "year": day.year, "session": session,
            "sessions": [s for s in (own[0]["sessions"] or session).split(";") if s],
            "scanner": scanner_label(field, maker), "field": field, "maker": maker,
            "modalities": {role: [u] for role, u in units.items()}, "status": status, "counted": counted,
            "outcomes": {r["role"]: r["outcome"] for r in own}, "rows": own,
            "scans": [scan_row(day, r, units[r["role"]], volumes.get((subject, session, r.get("source", ""))))
                      for r in present]})
    return records


def _when(record, mtime):
    """(time, source) selection.csv was written: the record's time when it matches, else the file's."""
    if record:
        try:
            return datetime.fromisoformat(record["written"]).strftime("%Y-%m-%d %H:%M"), "record"
        except (KeyError, TypeError, ValueError):
            pass
    return datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M"), "file"


def read(cfg):
    """Everything a derivative run takes from the select folder, checked; a ValueError refuses the run (exit 2) with
    nothing written. selection.csv is read twice, before and after the run record and selection_volumes.csv: bytes
    that differ mean a select run replaced it meanwhile (CHANGED)."""
    path = cfg.output / SELECTION
    if not path.is_file():
        raise ValueError("selection.csv not found in the output root: run select first, or name its output folder "
                         "with --output-root")
    raw = fsutil.retry_locked(path.read_bytes)
    mtime = path.stat().st_mtime
    record, problem = read_record(cfg.output)
    volumes_path = cfg.output / VOLUMES
    volumes_raw = None
    if volumes_path.is_file():
        try:
            volumes_raw = fsutil.retry_locked(volumes_path.read_bytes)
        except OSError:
            volumes_raw = b""
    if fsutil.retry_locked(path.read_bytes) != raw:
        raise ValueError(CHANGED)
    rows, columns = parse_selection(raw)
    digest = hashlib.sha256(raw).hexdigest()
    warnings = []
    present = record is not None
    if record is None:
        warnings.append(NO_RECORD if problem == "missing" else UNREADABLE)
    elif record["selection_csv"]["sha256"] != digest:
        warnings.append(MISMATCH)
        record = None
    if record:
        sessions = (record.get("scope") or {}).get("sessions")
        if sessions:
            n = sessions.get("count")
            warnings.append(f"WARNING: select was limited to {n} upload{'' if n == 1 else 's'} (--session): "
                            "selection.csv holds only their sessions")
        if record.get("complete") is False:
            warnings.append(STOPPED)
    since, more = since_select(cfg, record, mtime)
    warnings += more
    not_current, more = read_not_current(cfg.output, record)
    warnings += more
    required, require_from = required_modalities(cfg, record, rows) if cfg.criteria else (None, None)
    volumes, joined = None, None
    if volumes_raw is not None:
        volumes = parse_volumes(volumes_raw)
        joined = join_volumes(rows, volumes, columns) if volumes is not None else None
    if volumes_raw is None:
        note = "scans.csv lacks the volume facts (no selection_volumes.csv)"
    elif joined is None:
        note = "scans.csv lacks the volume facts (selection_volumes.csv does not match selection.csv)"
    else:
        note = ""
    when, time_from = _when(record, mtime)
    grouped = {(r["subject_id"], r["session"]) for r in rows}
    return {"rows": rows, "has_family": "family" in columns, "digest": digest, "record": record, "present": present,
            "warnings": warnings, "since": since, "when": when, "time_from": time_from,
            "records": visit_records(cfg, rows, joined or {}), "required": required, "require_from": require_from,
            "listed": [r for r in rules.REPORT_ROLES if r in {row["role"] for row in rows}],
            "subjects": {r["subject_id"] for r in rows}, "n_visits_file": len(grouped),
            "column": (record or {}).get("subject_column") or "subject_id",
            "volumes": {"read": volumes is not None, "rows": len(volumes) if volumes is not None else 0,
                        "matches": joined is not None if volumes is not None else None},
            "volume_note": note, "not_current": not_current}
