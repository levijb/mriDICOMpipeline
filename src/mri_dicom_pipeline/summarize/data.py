"""summarize's data/ folder (0.10.1): the rows behind every count of the summary, as CSV files, so that further
analyses and plots need no new run.

Unlike the rest of the summary folder, these files hold subject IDs, visit dates and NIfTI paths, as select's reports
do; summary.txt, criteria.json, plots/ and tables/ stay counts only.

- pipeline_sessions.csv: every session of the pipeline state, described or not, and why not.
- visits.csv: every described visit: its scanner, and per modality its units and best quality bin; per scan set,
  whether the visit has it.
- scans.csv: every NIfTI volume of the described visits, with select's identity and header facts
  (selection.command.volume_facts, so the columns it shares with selection_volumes.csv agree), whether summarize
  counts it and its quality bin. No series description, and no token of one.
- subjects.csv: every subject with a described visit: its visits, the first and the last, their span; per scan set,
  its visits with the set and their span.

Where select writes the same fact, the column has select's name and select's format (selection.command.fmt). Nothing
here reads a header: the rows come from what summarize has already read. Rows are in a fixed order (subject, visit,
then session and series number), so the same project gives the same bytes.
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


def set_column(name):
    """A scan set's column name: '3D T1 + FLAIR' gives set_3d_t1_flair."""
    return "set_" + re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


SET_COLUMNS = [set_column(name) for name, _, _ in SCAN_SETS]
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
SUBJECT_FIELDS = ["subject_id", "visits", "first_visit", "last_visit", "span_days", "span_years",
                  *[f"{column}_{part}" for column in SET_COLUMNS for part in ("visits", "span_days")]]
FILES = (("pipeline_sessions.csv", SESSION_FIELDS), ("visits.csv", VISIT_FIELDS), ("scans.csv", SCAN_FIELDS),
         ("subjects.csv", SUBJECT_FIELDS))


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
    rest = [(key, entry, None, False, "", False) for key, entry in sorted(state.data["sessions"].items())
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


def visit_rows(visits):
    """visits.csv: the described visits, by subject and date."""
    days = {}
    for v in visits:
        days.setdefault(v["subject"], []).append(v["day"])
    rows = []
    for v in sorted(visits, key=lambda v: (v["subject"], v["day"])):
        own = sorted(days[v["subject"]])
        sets = visit_sets(v)
        row = {"subject_id": v["subject"], "session": v["session"], "visit": _day(v["day"]), "sessions": v["sessions"],
               "visit_number": own.index(v["day"]) + 1, "days_since_first": v["day"] - own[0], "year": v["year"],
               "scanner": v["scanner"], "field_t": v["field"], "manufacturer": v["maker"],
               "modalities": [m for m in MODALITY_ORDER if v["modalities"].get(m)]}
        for m in MODALITY_ORDER:
            found = v["modalities"].get(m) or []
            row[f"n_{m}"] = len(found)
            row[f"quality_{m}"] = best_quality(u["quality"] for u in found) if found else ""
        for (name, _, _), column in zip(SCAN_SETS, SET_COLUMNS):
            row[column] = name in sets
        rows.append(_text(row, VISIT_FIELDS))
    return rows


def subject_rows(visits):
    """subjects.csv: every subject with a described visit."""
    days = {}
    for v in visits:
        days.setdefault(v["subject"], []).append(v["day"])
    sets = scan_set_days(visits)
    rows = []
    for subject in sorted(days):
        own = sorted(days[subject])
        row = {"subject_id": subject, "visits": len(own), "first_visit": _day(own[0]), "last_visit": _day(own[-1]),
               "span_days": own[-1] - own[0], "span_years": years(own[-1] - own[0])}
        for (name, _, _), column in zip(SCAN_SETS, SET_COLUMNS):
            found = sets[name].get(subject, [])
            row[f"{column}_visits"] = len(found)
            row[f"{column}_span_days"] = found[-1] - found[0] if found else None
        rows.append(_text(row, SUBJECT_FIELDS))
    return rows


def write(folder, state, seen, visits):
    """data/ in the summary folder being built: the four files."""
    out = folder / FOLDER
    out.mkdir()
    built = {"pipeline_sessions.csv": session_rows(state, seen), "visits.csv": visit_rows(visits),
             "scans.csv": [r for v in sorted(visits, key=lambda v: (v["subject"], v["day"])) for r in v["scans"]],
             "subjects.csv": subject_rows(visits)}
    for name, fields in FILES:
        reports.write_csv(out / name, built[name], fields)
    return [name for name, _ in FILES]
