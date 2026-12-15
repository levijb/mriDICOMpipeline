"""summarize's data/ folder (0.10.1): the rows behind every count of the summary, as CSV files, so that further
analyses and plots need no new run.

Unlike the rest of the summary folder, these files hold subject IDs, visit dates and NIfTI paths, as select's reports
do; summary.txt, criteria.json, plots/ and tables/ stay counts only. Since 0.12.1 data/ also holds a copy of the
subject timelines with each lane labelled by its subject ID (drawn by plots.write_data_timelines, not here).

- pipeline_sessions.csv: every session of the pipeline state, described or not, and why not.
- visits.csv: every described visit: its scanner, and per modality its units and best quality bin; per scan set,
  whether the visit has it.
- scans.csv: every NIfTI volume of the described visits, with select's identity and header facts
  (selection.command.volume_facts, so the columns it shares with selection_volumes.csv agree), whether summarize
  counts it and its quality bin. No series description, and no token of one.
- subjects.csv: every subject with a described visit: its row number (the "row N" of plots/timelines.pdf, 0.12.0), its
  visits, the first and the last, their span; per scan set, its visits with the set and their span.

A select folder (0.12.0, summarize --output-root) writes the same files where they mean something:
- visits.csv: every visit of selection.csv, whether it is counted (inside the dates and not waiting for conversion),
  and every modality's outcome; its quality columns describe the chosen scan.
- scans.csv: one row per modality select chose or kept, per counted visit, from selection.csv, with the volume
  columns from selection_volumes.csv when it matches (summarize.derivative), and select's outcome, deciding rule,
  reasons and candidate.
- subjects.csv: every subject in scope (a visit inside the dates, ready or not), with its visits not ready and
  excluded.
- no pipeline_sessions.csv: a select folder has no pipeline state.

With criteria (0.12.0), visits.csv gains each visit's status and chain membership, subjects.csv the cohort command's
subject fields, and qualifying_subjects.csv lists the subjects who qualify now, in the column select --subjects reads.

Where select writes the same fact, the column has select's name and select's format (selection.command.fmt). Nothing
here reads a header: the rows come from what summarize has already read. Rows are in a fixed order (subject, visit,
then session and series number, or modality on a select folder), so the same project gives the same bytes.
"""

from __future__ import annotations

from datetime import date
import re

from .. import reports
from ..describe import MODALITY_ORDER, best_quality
from ..plots.tables import SCAN_SETS, scan_set_days, visit_sets, years
from ..selection.command import fmt, session_order, volume_facts
from . import study

FOLDER = "data"
# The reason of a ready session whose visit waits for another of its sessions: the visit is described only when
# every session of it is ready (select's rule, 7.2).
WAITING = "other_session_not_ready"
# The reason of a session with no subject ID or no label in the state: it belongs to no visit (0.12.0).
NOT_IDENTIFIED = "not_identified"
QUALIFYING = "qualifying_subjects.csv"
# The master data's pairs of sessions under different subjects with one sitting key (0.21.0, health.shared_sittings).
SHARED = "shared_sittings.csv"
SHARED_FIELDS = ["sitting", "subject_id", "session", "other_subject_id", "other_session"]


def set_column(name):
    """A scan set's column name: '3D T1 + FLAIR' gives set_3d_t1_flair."""
    return "set_" + re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


SET_COLUMNS = [set_column(name) for _, name, _, _ in SCAN_SETS]
SESSION_FIELDS = ["subject_id", "session", "visit", "prepared", "conversion", "accepted_partial", "described",
                  "reason", "outside_dates"]
VISIT_FIELDS = ["subject_id", "session", "visit", "sessions", "visit_number", "days_since_first", "year", "scanner",
                "field_t", "manufacturer", "modalities",
                *[name for m in MODALITY_ORDER for name in (f"n_{m}", f"quality_{m}")], *SET_COLUMNS]
SCAN_FACTS = ["volume_id", "series_number", "role", "family", "kind", "part", "acquisition_id"]
HEADER_FACTS = ["image_type", "mr_acq", "tr_ms", "te_ms", "ti_ms", "flip_deg", "orientation", "grid_mm", "native_mm",
                "gap_mm", "n_slices", "n_volumes", "b_max", "n_dirs", "pe_dir", "contrast_phase", "contrast_evidence",
                "manufacturer", "model", "field_t", "software"]
SCAN_FIELDS = ["subject_id", "session", "visit", *SCAN_FACTS, "counted", "quality", "source", *HEADER_FACTS]
SUBJECT_FIELDS = ["row", "subject_id", "visits", "first_visit", "last_visit", "span_days", "span_years",
                  *[f"{column}_{part}" for column in SET_COLUMNS for part in ("visits", "span_days")]]
FILES = (("pipeline_sessions.csv", SESSION_FIELDS), ("visits.csv", VISIT_FIELDS), ("scans.csv", SCAN_FIELDS),
         ("subjects.csv", SUBJECT_FIELDS))
# A select folder's columns (0.12.0): derivative-only, and with criteria.
OUTCOME_FIELDS = [f"outcome_{m}" for m in MODALITY_ORDER]
DERIVATIVE_SCAN_FIELDS = SCAN_FIELDS + ["outcome", "decided_by", "reasons", "candidate_id"]
VISIT_CRITERIA = {"master": ["status", "missing", "in_chain"],
                  "derivative": ["status", "missing", "review", "in_chain", "in_chain_after_review"]}
SUBJECT_COUNTS = ["visits_not_ready", "visits_excluded"]
SUBJECT_CRITERIA = {"master": ["visits_qualifying", "qualifies", "chain", "chain_visits", "chain_span_days",
                               "chain_span_years", "reason"],
                    "derivative": ["visits_qualifying", "visits_pending", "qualifies", "qualifies_after_review",
                                   "chain", "chain_visits", "chain_span_days", "chain_span_years",
                                   "chain_after_review", "reason"]}


def visit_fields(kind, criteria):
    fields = VISIT_FIELDS[:4] + (["counted"] if kind == "derivative" else []) + VISIT_FIELDS[4:]
    if kind == "derivative":
        fields = fields[:-len(SET_COLUMNS)] + OUTCOME_FIELDS + SET_COLUMNS
    return fields + (VISIT_CRITERIA[kind] if criteria else [])


def subject_fields(kind, criteria):
    return SUBJECT_FIELDS + (SUBJECT_COUNTS if kind == "derivative" else []) + \
        (SUBJECT_CRITERIA[kind] if criteria else [])


def files(kind, criteria):
    """The data/ files a run writes, in order. The master data's shared_sittings.csv (0.21.0) follows its others."""
    names = (["pipeline_sessions.csv"] if kind == "master" else []) + ["visits.csv", "scans.csv", "subjects.csv"]
    return names + ([SHARED] if kind == "master" else []) + ([QUALIFYING] if criteria else [])


def _text(row, fields):
    return {k: fmt(row.get(k)) for k in fields}


def _day(number):
    return date.fromordinal(number).isoformat()


def _series_order(row):
    number = row["series_number"]
    try:
        return (0, float(number), row["source"])
    except (TypeError, ValueError):
        return (1, 0.0, row["source"])


def scan_rows(subject, label, day, session, labels):
    """One visit's scans.csv rows, as text. label: the visit's session as select names it (sessions on one date share
    it); labels: {NIfTI path: the label of the session it came from}, which orders a visit's sessions."""
    counted = study.counted(session)
    rows = []
    for v in session.volumes:
        facts = volume_facts(v)
        rows.append({"subject_id": subject, "session": label, "visit": day.isoformat(),
                     **{k: facts[k] for k in SCAN_FACTS + HEADER_FACTS}, "source": facts["source"],
                     "counted": id(v) in counted, "quality": study.unit(v.series, v.family)["quality"],
                     "_order": session_order(labels.get(v.relpath, ""))})
    rows.sort(key=lambda r: (r["_order"], *_series_order(r)))
    return [_text(r, SCAN_FIELDS) for r in rows]


def session_rows(state, seen):
    """pipeline_sessions.csv: seen holds (key, entry, day, described, reason, outside) for every session of a visit,
    in the visits' order; a session of no visit (no subject or label) follows them."""
    issues = state.data["issues"]
    named = {key for key, *_ in seen}
    rest = [(key, entry, None, False, NOT_IDENTIFIED, False) for key, entry in sorted(state.data["sessions"].items())
            if key not in named]
    rows = []
    for key, entry, day, described, reason, outside in [*seen, *rest]:
        prepared = entry.get("status") or "unknown"
        word = reports.conversion_status(key, entry, issues) if prepared == "ready" else ""
        group = next((name for name, words in study.CONVERSION_GROUPS if word in words), word)
        rows.append(_text({"subject_id": entry.get("subject_id"), "session": entry.get("label"),
                           "visit": day.isoformat() if day else "", "prepared": prepared, "conversion": group,
                           "accepted_partial": word == "accepted_partial" if word else "", "described": described,
                           "reason": reason, "outside_dates": outside}, SESSION_FIELDS))
    return rows


def visit_rows(visits, kind="master", criteria=False, skipped=None):
    """visits.csv. visits: every visit record of the data set (the master's described visits; every visit of a
    select folder), by subject and date. visit_number and days_since_first count the subject's visits in scope (inside
    the dates, ready or not); a visit that is not counted has no scanner, modalities or units. skipped: the scan sets
    a select folder can't see, whose columns stay empty."""
    skipped = skipped or {}
    days = {}
    for v in visits:
        if v.get("status") != "outside_dates":
            days.setdefault(v["subject"], []).append(v["day"])
    fields = visit_fields(kind, criteria)
    rows = []
    for v in sorted(visits, key=lambda v: (v["subject"], v["day"])):
        counted = v.get("counted", True)
        row = {"subject_id": v["subject"], "session": v["session"], "visit": _day(v["day"]), "sessions": v["sessions"],
               "counted": counted, "year": v["year"]}
        if v["subject"] in days and v.get("status") != "outside_dates":
            own = sorted(days[v["subject"]])
            row.update(visit_number=own.index(v["day"]) + 1, days_since_first=v["day"] - own[0])
        if counted:
            sets = visit_sets(v)
            row.update(scanner=v["scanner"], field_t=v["field"], manufacturer=v["maker"],
                       modalities=[m for m in MODALITY_ORDER if v["modalities"].get(m)])
            for m in MODALITY_ORDER:
                found = v["modalities"].get(m) or []
                row[f"n_{m}"] = len(found)
                row[f"quality_{m}"] = best_quality(u["quality"] for u in found) if found else ""
            for (key, _, _, _), column in zip(SCAN_SETS, SET_COLUMNS):
                row[column] = None if key in skipped else key in sets
        for m, outcome in (v.get("outcomes") or {}).items():
            row[f"outcome_{m}"] = outcome
        if criteria:
            c = v.get("criteria") or {"status": v.get("status")}
            row.update({k: c.get(k) for k in VISIT_CRITERIA[kind]})
        rows.append(_text(row, fields))
    return rows


def subject_rows(scope, kind="master", criteria=False, skipped=None):
    """subjects.csv: every subject in scope, in the order of scope (by subject): its row number, its counted visits
    (the first, the last and their span), its visits with each scan set, and on a select folder its visits not ready
    and excluded; with criteria, the cohort command's subject fields."""
    skipped = skipped or {}
    counted = [v for s in scope for v in s["visits"] if v.get("counted", True)]
    sets = scan_set_days(counted)
    fields = subject_fields(kind, criteria)
    rows = []
    for row_number, s in enumerate(scope, 1):
        subject = s["subject_id"]
        own = sorted(v["day"] for v in s["visits"] if v.get("counted", True))
        row = {"row": row_number, "subject_id": subject, "visits": len(own),
               "visits_not_ready": sum(v.get("status") == "not_ready" for v in s["visits"]),
               "visits_excluded": sum(v.get("status") == "excluded" for v in s["visits"])}
        if own:
            row.update(first_visit=_day(own[0]), last_visit=_day(own[-1]), span_days=own[-1] - own[0],
                       span_years=years(own[-1] - own[0]))
        for (key, _, _, _), column in zip(SCAN_SETS, SET_COLUMNS):
            if key in skipped:
                continue
            found = sets[key].get(subject, [])
            row[f"{column}_visits"] = len(found)
            row[f"{column}_span_days"] = found[-1] - found[0] if found else None
        if criteria:
            row.update({k: s[k] for k in SUBJECT_CRITERIA[kind]})
        rows.append(_text(row, fields))
    return rows


def qualifying_rows(scope, column):
    """qualifying_subjects.csv: the subjects who qualify now, sorted, in the column select --subjects reads."""
    return [{column: subject} for subject in sorted(s["subject_id"] for s in scope if s["qualifies"])]


def write(folder, state, seen, visits, kind="master", scope=None, criteria=False, column="subject_id",
          skipped=None, shared=None):
    """data/ in the summary folder being built. visits: every visit record of the data set; scope: the subjects in
    scope ({subject_id, visits}), by subject; shared: health.shared_sittings (the master data). Returns the names
    written."""
    out = folder / FOLDER
    out.mkdir()
    if scope is None:
        scope = scope_of(visits)
    built = {"visits.csv": (visit_rows(visits, kind, criteria, skipped), visit_fields(kind, criteria)),
             "scans.csv": ([r for v in sorted(visits, key=lambda v: (v["subject"], v["day"])) for r in v["scans"]],
                           SCAN_FIELDS if kind == "master" else DERIVATIVE_SCAN_FIELDS),
             "subjects.csv": (subject_rows(scope, kind, criteria, skipped), subject_fields(kind, criteria))}
    if kind == "master":
        built["pipeline_sessions.csv"] = (session_rows(state, seen), SESSION_FIELDS)
        built[SHARED] = ([_text(r, SHARED_FIELDS) for r in (shared or {}).get("rows", [])], SHARED_FIELDS)
    if criteria:
        built[QUALIFYING] = (qualifying_rows(scope, column), [column])
    names = files(kind, criteria)
    for name in names:
        rows, fields = built[name]
        reports.write_csv(out / name, rows, fields)
    return names


def scope_of(visits):
    """The subjects in scope, by subject: [{subject_id, visits (in date order)}] of every record not outside the
    dates. On the master data, every described visit is in scope; on a select folder, a visit waiting for conversion
    is too (the cohort command's scope)."""
    found = {}
    for v in sorted(visits, key=lambda v: (v["subject"], v["day"])):
        if v.get("status") != "outside_dates":
            found.setdefault(v["subject"], []).append(v)
    return [{"subject_id": subject, "visits": own} for subject, own in sorted(found.items())]
