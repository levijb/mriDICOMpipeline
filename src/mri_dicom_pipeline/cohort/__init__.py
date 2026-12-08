"""The cohort command (0.9.0): the subjects and visits that meet criteria across time, from select's selection.csv.

Read-only toward the project. It reads OUTPUT_ROOT/selection.csv and the run record beside it
(selection_run.json), and, to warn only, REPORT_ROOT/run_history.csv and the overrides file the record names. It opens
no image, DICOM file or pipeline state, takes no lock and writes no log. It writes one new folder,
OUTPUT_ROOT/cohort/<date_time>/, built as .building_<name> and renamed when complete.

It never re-ranks a scan: per-scan quality is select's options, and a qualifying visit is one whose required
modalities select chose. The console summary, also summary.txt, holds counts and criteria only (summary.py).
"""

from __future__ import annotations

from collections import Counter
import csv
from datetime import datetime
import hashlib
import io
import json
import math
import re
import signal

from .. import __version__, fsutil, reports, roster
from ..selection import rules
from ..selection.command import RUN_RECORD
from . import chain, summary

SELECTION = "selection.csv"
HISTORY = "run_history.csv"
OUTCOMES = ("selected", "selected_fallback", "kept_all", "review_required", "no_eligible_candidate", "missing",
            "source_not_ready", "session_excluded")
PRESENT = frozenset({"selected", "selected_fallback", "kept_all"})
CHOSEN = frozenset({"selected", "selected_fallback"})
# select decides the whole session on these (rules.session_requirement): its modality outcomes are not known yet.
SCANNER_REVIEW = frozenset({"field_strength_unknown", "manufacturer_unknown"})
COLUMNS = ("subject_id", "session", "sessions", "role", "outcome", "reasons", "mr_acq", "native_mm", "field_t",
           "manufacturer")
SUBJECT_FIELDS = ["subject_id", "visits_evaluated", "visits_qualifying", "visits_pending", "visits_not_ready",
                  "visits_excluded", "qualifies", "qualifies_after_review", "chain", "chain_visits", "chain_span_days",
                  "chain_span_years", "chain_after_review", "reason"]
VISIT_FIELDS = ["subject_id", "session", "sessions", "status", "outcomes", "missing", "review", "in_chain",
                "in_chain_after_review"]
STAMP = re.compile(r"[0-9]{8}_[0-9]{6}")
# The span bins use the options' whole-day lower bounds: 1, 2 and 5 years are 365, 730 and 1826 days.
SPAN_LIMITS = tuple(chain.bound_days(years * chain.UNIT_DAYS["y"], True) for years in (1, 2, 5))

NO_RECORD = ("WARNING: no run record (selection_run.json): select 0.8.0 or older wrote selection.csv, or it was "
             "copied alone; select's options are unknown, and no modality is required unless --require names one")
UNREADABLE = ("WARNING: the run record (selection_run.json) cannot be read; it is ignored, select's options are "
              "unknown, and no modality is required unless --require names one")
MISMATCH = ("WARNING: the run record does not match selection.csv (its SHA-256 differs): another select run wrote "
            "one of them, or selection.csv was edited; the record is ignored; rerun select")
STOPPED = ("WARNING: select was stopped before it finished: selection.csv lacks the visits it did not reach; "
           "rerun select")
OVERRIDES_CHANGED = ("WARNING: the overrides file changed after this select (a review --apply?): pending counts may "
                     "be out of date; rerun select")


def _flag(value):
    return "true" if value else "false"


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


def read_selection(output):
    """(bytes, rows, mtime) of selection.csv, checked. Errors name a row and a column, never a value."""
    path = output / SELECTION
    if not path.is_file():
        raise ValueError("selection.csv not found in the output root: run select first, or name its output folder "
                         "with --output-root")
    raw = fsutil.retry_locked(path.read_bytes)
    mtime = path.stat().st_mtime
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("selection.csv is not UTF-8 text: run select again") from None
    reader = csv.DictReader(io.StringIO(text, newline=""))
    missing = [c for c in COLUMNS if c not in (reader.fieldnames or [])]
    if missing:
        raise ValueError(f"selection.csv lacks the column{'s' if len(missing) > 1 else ''} {', '.join(missing)}: "
                         "run select again, then cohort")
    rows, seen = [], set()
    for number, row in enumerate(reader, 2):
        values = {k: (row.get(k) or "").strip() for k in COLUMNS}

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
            fail("a second row for this visit and modality")
        seen.add(key)
        rows.append(values)
    return raw, rows, mtime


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
        return ("not checked (no Reports folder in the project root: run cohort from the project folder, or give "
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
                         "other options, then cohort")
    return required, source


def classify(rows, required, day, cfg):
    """(status, outcomes, missing, review) of one visit from its rows (one per modality)."""
    if (cfg.date_from and day < cfg.date_from) or (cfg.date_to and day > cfg.date_to):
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


def native_bin(text):
    """The largest side of native_mm (row x column x slice, mm) in a summary bin."""
    m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)x([0-9]+(?:\.[0-9]+)?)x([0-9]+(?:\.[0-9]+)?)", text)
    if not m:
        return "unknown"
    largest = max(float(x) for x in m.groups())
    for limit, label in zip((1.0, 1.3, 2.0), summary.NATIVE_BINS):
        if largest <= limit + 1e-9:
            return label
    return summary.NATIVE_BINS[-1]


def field_label(text):
    """Field strength in tesla, snapped to 1, 1.5, 3 or 7 T within the selection rules' tolerance."""
    try:
        value = rules.normalized_field(float(text))
    except ValueError:
        value = None
    if value is None or not math.isfinite(value):
        return "unknown"
    for standard in (1.0, 1.5, 3.0, 7.0):
        if abs(value - standard) <= rules.FIELD_TOLERANCE_T:
            return f"{summary.number(standard)} T"
    return f"{value:.1f} T"


def span_bin(days):
    for limit, label in zip(SPAN_LIMITS, summary.SPAN_LABELS):
        if days < limit:
            return label
    return summary.SPAN_LABELS[-1]


def _when(record, mtime):
    """(time, source) selection.csv was written: the record's time when it matches, else the file's."""
    if record:
        try:
            return datetime.fromisoformat(record["written"]).strftime("%Y-%m-%d %H:%M"), "record"
        except (KeyError, TypeError, ValueError):
            pass
    return datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M"), "file"


def evaluate(cfg, rows, required):
    """The visits (dicts, by subject and date) with their status, and the subjects in scope with their chains."""
    lo = cfg.bounds["min_interval"] or 0
    hi = cfg.bounds["max_interval"]
    span_min = cfg.bounds["min_span"] or 0
    grouped = {}
    for r in rows:
        grouped.setdefault((r["subject_id"], r["session"]), []).append(r)
    by_subject = {}
    for (subject, session), visit_rows in sorted(grouped.items()):
        day = datetime.strptime(session, "%Y%m%d").date()
        status, outcomes, missing, review = classify(visit_rows, required, day, cfg)
        by_subject.setdefault(subject, []).append({
            "subject_id": subject, "session": session, "sessions": visit_rows[0]["sessions"] or session,
            "day": day.toordinal(), "status": status, "outcomes": outcomes, "missing": ";".join(missing),
            "review": ";".join(review), "in_chain": False, "in_chain_after_review": False, "rows": visit_rows})
    subjects = []
    for subject, visits in sorted(by_subject.items()):
        if all(v["status"] == "outside_dates" for v in visits):
            continue
        count = Counter(v["status"] for v in visits)
        on_day = {v["day"]: v for v in visits}
        now, reason = chain.best_chain([v["day"] for v in visits if v["status"] == "qualifying"],
                                       cfg.min_visits, lo, hi, span_min)
        after, _ = chain.best_chain([v["day"] for v in visits if v["status"] in ("qualifying", "pending")],
                                    cfg.min_visits, lo, hi, span_min)
        for key, found in (("in_chain", now), ("in_chain_after_review", after)):
            for d in found or ():
                on_day[d][key] = True
        span = now[-1] - now[0] if now else None
        subjects.append({
            "subject_id": subject, "visits": visits,
            "visits_evaluated": sum(v["status"] not in ("not_ready", "outside_dates") for v in visits),
            "visits_qualifying": count["qualifying"], "visits_pending": count["pending"],
            "visits_not_ready": count["not_ready"], "visits_excluded": count["excluded"],
            "qualifies": now is not None, "qualifies_after_review": after is not None,
            "chain": ";".join(on_day[d]["session"] for d in now or ()), "chain_visits": len(now or ()),
            "chain_span_days": span, "chain_span_years": f"{span / chain.UNIT_DAYS['y']:.2f}" if now else "",
            "chain_after_review": ";".join(on_day[d]["session"] for d in after or ()), "reason": reason})
    return by_subject, subjects


def count_facts(subjects, rows):
    """The summary's counts, from the evaluated visits in scope."""
    in_scope = [v for s in subjects for v in s["visits"] if v["status"] != "outside_dates"]
    evaluated = [v for v in in_scope if v["status"] != "not_ready"]
    present = [r for r in rules.REPORT_ROLES if r in {row["role"] for row in rows}]
    availability = [(role, Counter(r["outcome"] for v in evaluated for r in v["rows"] if r["role"] == role))
                    for role in present]
    chosen = []
    for role in (r for r in rules.REPORT_ROLES if r in rules.THREE_D_ROLES):
        picked = [r for v in evaluated for r in v["rows"] if r["role"] == role and r["outcome"] in CHOSEN]
        if picked:
            chosen.append((role, len(picked), {
                "acq": Counter(r["mr_acq"] if r["mr_acq"] in ("2D", "3D") else "unknown" for r in picked),
                "native": Counter(native_bin(r["native_mm"]) for r in picked),
                "field": Counter(field_label(r["field_t"]) for r in picked),
                "maker": Counter((r["manufacturer"].encode("ascii", "replace").decode() or "unknown")
                                 for r in picked)}))
    visits_each, first_to_last = Counter(), Counter()
    for s in subjects:
        n = s["visits_evaluated"]
        visits_each["5+" if n >= 5 else str(n)] += 1
        days = [v["day"] for v in s["visits"] if v["status"] not in ("not_ready", "outside_dates")]
        if days:
            first_to_last[span_bin(max(days) - min(days))] += 1
    return {"n_evaluated": len(evaluated), "availability": availability, "chosen": chosen,
            "n_subjects": len(subjects), "visits_each": visits_each, "first_to_last": first_to_last,
            "status": Counter(v["status"] for v in in_scope),
            "with_qualifying": sum(s["visits_qualifying"] > 0 for s in subjects),
            "now": sum(s["qualifies"] for s in subjects), "after": sum(s["qualifies_after_review"] for s in subjects),
            "fail": Counter(s["reason"] for s in subjects if not s["qualifies"]),
            "chain_span": Counter(span_bin(s["chain_span_days"]) for s in subjects if s["qualifies"])}


def _folder_name(cohort_root, stem):
    name, k = stem, 1
    while (cohort_root / name).exists() or (cohort_root / f".building_{name}").exists():
        k += 1
        name = f"{stem}_{k}"
    return name


def run(cfg, stopper):
    raw, rows, mtime = read_selection(cfg.output)
    digest = hashlib.sha256(raw).hexdigest()
    record, problem = read_record(cfg.output)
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
            warnings.append(f"WARNING: select was limited to {n} session{'' if n == 1 else 's'} (--session): "
                            "selection.csv holds only their visits")
        if record.get("complete") is False:
            warnings.append(STOPPED)
    since, more = since_select(cfg, record, mtime)
    warnings += more
    required, source = required_modalities(cfg, record, rows)
    by_subject, subjects = evaluate(cfg, rows, required)
    facts = count_facts(subjects, rows)
    given = {"require": cfg.require, "min_visits": cfg.min_visits, "min_interval": cfg.min_interval,
             "max_interval": cfg.max_interval, "min_span": cfg.min_span, "visits_from": cfg.visits_from,
             "visits_to": cfg.visits_to, "roots_given": cfg.given_roots}
    resolved = {"require": required, "require_from": source, "min_visits": cfg.min_visits,
                "min_interval_days": cfg.bounds["min_interval"], "max_interval_days": cfg.bounds["max_interval"],
                "min_span_days": cfg.bounds["min_span"],
                "visits_from": cfg.date_from.isoformat() if cfg.date_from else None,
                "visits_to": cfg.date_to.isoformat() if cfg.date_to else None}
    cohort_root = cfg.output / "cohort"
    name = _folder_name(cohort_root, cfg.run_id[:15])
    qualifying = sorted(s["subject_id"] for s in subjects if s["qualifies"])
    if cfg.dry_run:
        ending = ["Dry run: nothing was written; run without --dry-run to write the subject list."]
    elif not qualifying:
        ending = [f"Wrote cohort/{name}/ in the output root.", "Nothing to publish: no subject qualifies now."]
    else:
        ending = [f"Wrote cohort/{name}/ in the output root.",
                  summary.publish_command(record, required, f"OUTPUT_ROOT/cohort/{name}/cohort_subjects.csv")]
    outside = None
    if cfg.date_from or cfg.date_to:
        outside = (sum(v["status"] == "outside_dates" for visits in by_subject.values() for v in visits),
                   len(by_subject) - len(subjects))
    when, time_from = _when(record, mtime)
    if time_from == "record":
        written = f"written {when} by select {record.get('package_version')}"
    else:
        written = f"file time {when}"
    text = summary.render(dict(
        facts, warnings=warnings, version=__version__, written=written,
        n_subjects_file=len(by_subject), n_visits_file=sum(len(v) for v in by_subject.values()), since=since,
        select=summary.select_line(record), criteria=summary.criteria_line(given, resolved, required, source),
        outside=outside, ending=ending))
    if stopper.event.is_set():
        print("Stopped; nothing was written.", flush=True)
        return 143 if stopper.signum == signal.SIGTERM else 130
    if cfg.dry_run:
        print(text, flush=True)
        return 0
    criteria = {"package_version": __version__, "run_id": cfg.run_id, "given": given, "resolved": resolved,
                "selection_csv": {"file": SELECTION, "sha256": digest, "rows": len(rows),
                                  "written": when, "time_from": time_from},
                "run_record": {"present": present, "matches": record is not None,
                               **({"run_id": record.get("run_id"), "package_version": record.get("package_version"),
                                   "scope": record.get("scope"), "profile_sha256": record.get("profile_sha256")}
                                  if record else {})},
                "warnings": warnings}
    column = (record or {}).get("subject_column") or "subject_id"
    cohort_root.mkdir(parents=True, exist_ok=True)
    building = cohort_root / f".building_{name}"
    building.mkdir()
    try:
        (building / "summary.txt").write_bytes((text + "\n").encode("utf-8"))
        reports.write_csv(building / "subjects.csv",
                          [{k: _flag(s[k]) if isinstance(s[k], bool) else s[k] for k in SUBJECT_FIELDS}
                           for s in subjects], SUBJECT_FIELDS)
        reports.write_csv(building / "visits.csv",
                          [{k: _flag(v[k]) if isinstance(v[k], bool) else v[k] for k in VISIT_FIELDS}
                           for visits in by_subject.values() for v in visits], VISIT_FIELDS)
        reports.write_csv(building / "cohort_subjects.csv", [{column: s} for s in qualifying], [column])
        (building / "criteria.json").write_bytes(
            (json.dumps(criteria, indent=1, ensure_ascii=True, allow_nan=False) + "\n").encode("utf-8"))
        if stopper.event.is_set():
            raise InterruptedError
        fsutil.retry_locked(lambda: building.rename(cohort_root / name))
    except InterruptedError:
        fsutil.remove_tree(building, cohort_root)
        print("Stopped; the unfinished cohort folder was removed. Nothing else was written.", flush=True)
        return 143 if stopper.signum == signal.SIGTERM else 130
    except BaseException:
        fsutil.remove_tree(building, cohort_root)
        raise
    print(text, flush=True)
    return 0
