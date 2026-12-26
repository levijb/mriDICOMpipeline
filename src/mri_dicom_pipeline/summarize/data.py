"""summarize's data/ folder (0.10.1): the rows behind every count of the summary, as CSV files (and since 0.28.0 one
text table), so that further analyses and plots need no new run.

Unlike the rest of the summary folder, these files hold subject IDs, session dates and NIfTI paths, as select's
reports do; summary.txt, criteria.json, plots/ and tables/ stay counts only. Since 0.12.1 data/ also holds a copy of
the subject timelines with each lane labelled by its subject ID (drawn by plots.write_data_timelines, not here).

0.24.0, the owner's words: a session is one subject's scans on one date (a "visit" until 0.23.0), and one prepared
upload of the pipeline (a "session" until 0.23.0) is an upload. The files and columns follow (the changelog has
every rename): visits.csv is sessions.csv, pipeline_sessions.csv is pipeline_uploads.csv, a session's date column is
date, and its uploads' labels are uploads. The code keeps its own names (a visit record, read_visits, VISIT_FIELDS).
The comments by the column lists below name each column's old name.

- pipeline_uploads.csv: every upload of the pipeline state, described or not, and why not.
- sessions.csv: every described session: its scanner, and per modality its units and best quality bin; per scan set,
  whether the session has it.
- scans.csv: every NIfTI volume of the described sessions, with select's identity and header facts
  (selection.command.volume_facts, so the columns it shares with selection_volumes.csv agree), whether summarize
  counts it and its quality bin. No series description, and no token of one.
- subjects.csv: every subject with a described session: its row number (the "row N" of plots/timelines.pdf, 0.12.0),
  its sessions, the first and the last, their span; per scan set, its sessions with the set and their span.
- listed_sessions.csv (0.26.0, summarize.listed): every session of the reference CSV inside the dates, with its
  status (processed, uploaded_not_processed or not_uploaded) and the cause of a stuck upload; its header only when the
  reference CSV is missing or unreadable.
- flagged_scans.csv and image_measures.csv (0.31.0, summarize.image_check; the master data): the image check's sheet
  of the scans whose image is unusual for their group, to look at, and every checked scan's numbers. Their header
  only when the check did not run (--no-image-check, or numpy is not installed).
- protocol_names.csv (0.28.0, summarize.names, both data sets): per listed modality, every raw protocol name (the
  sidecar's SeriesDescription, else ProtocolName) with its cleaned and final names and its acquisitions (chosen scans
  on a select folder), sessions and subjects, so the cleaning can be checked. No subject ID or date, but the names are
  free text typed at the scanner, so it is as private as the rest of data/.
- protocol_names.txt (0.28.0, summarize.names.text): the same names as a text table to read, the one file of data/
  that is no CSV: per modality its totals, then each final name, its cleaned names under it and their raw names under
  those, with their counts.

- protocol_settings.csv and protocol_odd_scans.csv (0.30.0, summarize.settings, both data sets; written by
  settings.write_data, not here): per scan type (a modality and a family) every value of TR, TE, inversion time and
  flip angle with its scans, and the scans with a value that is the odd one out, to look at.

A select folder (0.12.0, summarize --output-root) writes the same files where they mean something:
- sessions.csv: every session of selection.csv, whether it is counted (inside the dates and not waiting for
  conversion), and every modality's outcome; its quality columns describe the chosen scan.
- scans.csv: one row per modality select chose or kept, per counted session, from selection.csv, with the volume
  columns from selection_volumes.csv when it matches (summarize.derivative), and select's outcome, deciding rule,
  reasons and candidate.
- subjects.csv: every subject in scope (a session inside the dates, ready or not), with its sessions not ready and
  excluded.
- no pipeline_uploads.csv: a select folder has no pipeline state.

With criteria (0.12.0), sessions.csv gains each session's status and chain membership, subjects.csv the cohort
command's subject fields, and qualifying_subjects.csv lists the subjects who qualify now, in the column select
--subjects reads.

Where select writes the same fact, the column has select's name and select's format (selection.command.fmt), with one
exception since 0.24.0: sessions.csv's uploads is the column select calls sessions (the labels of the session's
uploads). Nothing here reads a header: the rows come from what summarize has already read. Rows are in a fixed order
(subject, session, then upload and series number, or modality on a select folder), so the same project gives the same
bytes.
"""

from __future__ import annotations

from datetime import date
import re

from .. import reports
from ..describe import MODALITY_ORDER, best_quality
from ..plots.tables import SCAN_SETS, scan_set_days, visit_sets, years
from ..selection.command import fmt, session_order, volume_facts
from . import image_check, study

FOLDER = "data"
# The reason of a ready upload whose session waits for another of its uploads: the session is described only when
# every upload of it is ready (select's rule, 7.2). other_session_not_ready until 0.23.0.
WAITING = "other_upload_not_ready"
# The reason of an upload with no subject ID or no label in the state: it belongs to no session (0.12.0).
NOT_IDENTIFIED = "not_identified"
QUALIFYING = "qualifying_subjects.csv"
# The master data's pairs of uploads under different subjects with one sitting key (0.21.0, health.shared_sittings).
SHARED = "shared_sittings.csv"
SHARED_FIELDS = ["sitting", "subject_id", "upload", "other_subject_id", "other_upload"]
LISTED_FIELDS = ["subject_id", "date", "status", "cause"]  # 0.26.0 (summarize.listed.FIELDS)
# The files of 0.24.0 (pipeline_sessions.csv and visits.csv until 0.23.0).
UPLOADS = "pipeline_uploads.csv"
SESSIONS = "sessions.csv"
LISTED = "listed_sessions.csv"  # 0.26.0: the reference CSV's sessions by status (summarize.listed.FILE)
NAMES = "protocol_names.csv"  # 0.28.0: the protocol names, raw, cleaned and final (summarize.names.FILE)
NAMES_FIELDS = ["modality", "raw_name", "cleaned_name", "final_name", "acquisitions", "sessions",
                "subjects"]  # names.FIELDS
NAMES_TEXT = "protocol_names.txt"  # 0.28.0: the same as a text table, raw -> cleaned -> final (names.TEXT_FILE)
# 0.31.0: the image check's sheet of flagged scans and every checked scan's numbers (summarize.image_check)
FLAGGED = image_check.FLAGGED  # flagged_scans.csv
IMAGE_MEASURES = image_check.MEASURES  # image_measures.csv


def set_column(name):
    """A scan set's column name: '3D T1 + FLAIR' gives set_3d_t1_flair."""
    return "set_" + re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


SET_COLUMNS = [set_column(name) for _, name, _, _ in SCAN_SETS]
# 0.24.0: pipeline_uploads.csv's upload was session and its date visit; sessions.csv's date, uploads and
# session_number were visit, sessions and visit_number; scans.csv's date was visit; subjects.csv's sessions,
# first_session, last_session and set_*_sessions were visits, first_visit, last_visit and set_*_visits.
SESSION_FIELDS = ["subject_id", "upload", "date", "prepared", "conversion", "accepted_partial", "described",
                  "reason", "outside_dates"]
VISIT_FIELDS = ["subject_id", "session", "date", "uploads", "session_number", "days_since_first", "year", "scanner",
                "field_t", "manufacturer", "modalities",
                *[name for m in MODALITY_ORDER for name in (f"n_{m}", f"quality_{m}")], *SET_COLUMNS]
SCAN_FACTS = ["volume_id", "series_number", "role", "family", "kind", "part", "acquisition_id"]
HEADER_FACTS = ["image_type", "mr_acq", "tr_ms", "te_ms", "ti_ms", "flip_deg", "orientation", "grid_mm", "native_mm",
                "gap_mm", "n_slices", "n_volumes", "b_max", "n_dirs", "pe_dir", "contrast_phase", "contrast_evidence",
                "manufacturer", "model", "field_t", "software"]
SCAN_FIELDS = ["subject_id", "session", "date", *SCAN_FACTS, "counted", "quality", "source", *HEADER_FACTS]
SUBJECT_FIELDS = ["row", "subject_id", "sessions", "first_session", "last_session", "span_days", "span_years",
                  *[f"{column}_{part}" for column in SET_COLUMNS for part in ("sessions", "span_days")]]
FILES = ((UPLOADS, SESSION_FIELDS), (SESSIONS, VISIT_FIELDS), ("scans.csv", SCAN_FIELDS),
         ("subjects.csv", SUBJECT_FIELDS))
# A select folder's columns (0.12.0): derivative-only, and with criteria.
OUTCOME_FIELDS = [f"outcome_{m}" for m in MODALITY_ORDER]
DERIVATIVE_SCAN_FIELDS = SCAN_FIELDS + ["outcome", "decided_by", "reasons", "candidate_id"]
VISIT_CRITERIA = {"master": ["status", "missing", "in_chain"],
                  "derivative": ["status", "missing", "review", "in_chain", "in_chain_after_review"]}
SUBJECT_COUNTS = ["sessions_not_ready", "sessions_excluded"]
# subjects.csv's criteria columns (0.24.0: sessions_* and chain_sessions were visits_* and chain_visits), with the
# subject keys of criteria.evaluate they hold, which keep their names.
SUBJECT_CRITERIA_KEYS = {"sessions_qualifying": "visits_qualifying", "sessions_pending": "visits_pending",
                         "chain_sessions": "chain_visits"}
SUBJECT_CRITERIA = {"master": ["sessions_qualifying", "qualifies", "chain", "chain_sessions", "chain_span_days",
                               "chain_span_years", "reason"],
                    "derivative": ["sessions_qualifying", "sessions_pending", "qualifies", "qualifies_after_review",
                                   "chain", "chain_sessions", "chain_span_days", "chain_span_years",
                                   "chain_after_review", "reason"]}
# subjects.csv's reason (chain.REASONS), as written since 0.24.0: too_few_visits and no_qualifying_visit until 0.23.0.
REASON_VALUES = {"too_few_visits": "too_few_sessions", "no_qualifying_visit": "no_qualifying_session"}


def visit_fields(kind, criteria):
    fields = VISIT_FIELDS[:4] + (["counted"] if kind == "derivative" else []) + VISIT_FIELDS[4:]
    if kind == "derivative":
        fields = fields[:-len(SET_COLUMNS)] + OUTCOME_FIELDS + SET_COLUMNS
    return fields + (VISIT_CRITERIA[kind] if criteria else [])


def subject_fields(kind, criteria):
    return SUBJECT_FIELDS + (SUBJECT_COUNTS if kind == "derivative" else []) + \
        (SUBJECT_CRITERIA[kind] if criteria else [])


def files(kind, criteria):
    """The data/ files a run writes, in order. The master data's shared_sittings.csv (0.21.0) and
    listed_sessions.csv (0.26.0) follow its others, then its flagged_scans.csv and image_measures.csv (0.31.0), then
    on both data sets protocol_names.csv and protocol_names.txt (0.28.0), the one file of data/ that is no CSV."""
    names = ([UPLOADS] if kind == "master" else []) + [SESSIONS, "scans.csv", "subjects.csv"]
    return names + ([SHARED, LISTED, FLAGGED, IMAGE_MEASURES] if kind == "master" else []) + [NAMES, NAMES_TEXT] + \
        ([QUALIFYING] if criteria else [])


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
    """One session's scans.csv rows, as text. label: the session as select names it (its uploads on one date share
    it); labels: {NIfTI path: the label of the upload it came from}, which orders a session's uploads."""
    counted = study.counted(session)
    rows = []
    for v in session.volumes:
        facts = volume_facts(v)
        rows.append({"subject_id": subject, "session": label, "date": day.isoformat(),
                     **{k: facts[k] for k in SCAN_FACTS + HEADER_FACTS}, "source": facts["source"],
                     "counted": id(v) in counted, "quality": study.unit(v.series, v.family)["quality"],
                     "_order": session_order(labels.get(v.relpath, ""))})
    rows.sort(key=lambda r: (r["_order"], *_series_order(r)))
    return [_text(r, SCAN_FIELDS) for r in rows]


def session_rows(state, seen):
    """pipeline_uploads.csv: seen holds (key, entry, day, described, reason, outside) for every upload of a session,
    in the sessions' order; an upload of no session (no subject or label) follows them."""
    issues = state.data["issues"]
    named = {key for key, *_ in seen}
    rest = [(key, entry, None, False, NOT_IDENTIFIED, False) for key, entry in sorted(state.data["sessions"].items())
            if key not in named]
    rows = []
    for key, entry, day, described, reason, outside in [*seen, *rest]:
        prepared = entry.get("status") or "unknown"
        word = reports.conversion_status(key, entry, issues) if prepared == "ready" else ""
        group = next((name for name, words in study.CONVERSION_GROUPS if word in words), word)
        rows.append(_text({"subject_id": entry.get("subject_id"), "upload": entry.get("label"),
                           "date": day.isoformat() if day else "", "prepared": prepared, "conversion": group,
                           "accepted_partial": word == "accepted_partial" if word else "", "described": described,
                           "reason": reason, "outside_dates": outside}, SESSION_FIELDS))
    return rows


def visit_rows(visits, kind="master", criteria=False, skipped=None):
    """sessions.csv. visits: every visit record of the data set (the master's described sessions; every session of a
    select folder), by subject and date. session_number and days_since_first count the subject's sessions in scope
    (inside the dates, ready or not); a session that is not counted has no scanner, modalities or units. skipped: the
    scan sets a select folder can't see, whose columns stay empty."""
    skipped = skipped or {}
    days = {}
    for v in visits:
        if v.get("status") != "outside_dates":
            days.setdefault(v["subject"], []).append(v["day"])
    fields = visit_fields(kind, criteria)
    rows = []
    for v in sorted(visits, key=lambda v: (v["subject"], v["day"])):
        counted = v.get("counted", True)
        row = {"subject_id": v["subject"], "session": v["session"], "date": _day(v["day"]), "uploads": v["sessions"],
               "counted": counted, "year": v["year"]}
        if v["subject"] in days and v.get("status") != "outside_dates":
            own = sorted(days[v["subject"]])
            row.update(session_number=own.index(v["day"]) + 1, days_since_first=v["day"] - own[0])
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
    """subjects.csv: every subject in scope, in the order of scope (by subject): its row number, its counted sessions
    (the first, the last and their span), its sessions with each scan set, and on a select folder its sessions not
    ready and excluded; with criteria, the cohort command's subject fields (SUBJECT_CRITERIA_KEYS, REASON_VALUES)."""
    skipped = skipped or {}
    counted = [v for s in scope for v in s["visits"] if v.get("counted", True)]
    sets = scan_set_days(counted)
    fields = subject_fields(kind, criteria)
    rows = []
    for row_number, s in enumerate(scope, 1):
        subject = s["subject_id"]
        own = sorted(v["day"] for v in s["visits"] if v.get("counted", True))
        row = {"row": row_number, "subject_id": subject, "sessions": len(own),
               "sessions_not_ready": sum(v.get("status") == "not_ready" for v in s["visits"]),
               "sessions_excluded": sum(v.get("status") == "excluded" for v in s["visits"])}
        if own:
            row.update(first_session=_day(own[0]), last_session=_day(own[-1]), span_days=own[-1] - own[0],
                       span_years=years(own[-1] - own[0]))
        for (key, _, _, _), column in zip(SCAN_SETS, SET_COLUMNS):
            if key in skipped:
                continue
            found = sets[key].get(subject, [])
            row[f"{column}_sessions"] = len(found)
            row[f"{column}_span_days"] = found[-1] - found[0] if found else None
        if criteria:
            row.update({k: s[SUBJECT_CRITERIA_KEYS.get(k, k)] for k in SUBJECT_CRITERIA[kind]})
            row["reason"] = REASON_VALUES.get(row["reason"], row["reason"])
        rows.append(_text(row, fields))
    return rows


def qualifying_rows(scope, column):
    """qualifying_subjects.csv: the subjects who qualify now, sorted, in the column select --subjects reads."""
    return [{column: subject} for subject in sorted(s["subject_id"] for s in scope if s["qualifies"])]


def write(folder, state, seen, visits, kind="master", scope=None, criteria=False, column="subject_id",
          skipped=None, shared=None, listed=None, names=None, names_text="", checked=None):
    """data/ in the summary folder being built. visits: every visit record of the data set; scope: the subjects in
    scope ({subject_id, visits}), by subject; shared: health.shared_sittings and listed: summarize.listed.statuses
    (the master data); names: summarize.names.rows and names_text summarize.names.text (0.28.0); checked: the
    scans of summarize.image_check.run (0.31.0, the master data; none when it did not run). Returns the names
    written."""
    out = folder / FOLDER
    out.mkdir()
    if scope is None:
        scope = scope_of(visits)
    built = {SESSIONS: (visit_rows(visits, kind, criteria, skipped), visit_fields(kind, criteria)),
             "scans.csv": ([r for v in sorted(visits, key=lambda v: (v["subject"], v["day"])) for r in v["scans"]],
                           SCAN_FIELDS if kind == "master" else DERIVATIVE_SCAN_FIELDS),
             "subjects.csv": (subject_rows(scope, kind, criteria, skipped), subject_fields(kind, criteria)),
             NAMES: ([_text(r, NAMES_FIELDS) for r in names or []], NAMES_FIELDS)}
    if kind == "master":
        built[UPLOADS] = (session_rows(state, seen), SESSION_FIELDS)
        built[SHARED] = ([_text(r, SHARED_FIELDS) for r in (shared or {}).get("rows", [])], SHARED_FIELDS)
        built[LISTED] = ([_text(r, LISTED_FIELDS) for r in (listed or {}).get("rows", [])], LISTED_FIELDS)
        built[FLAGGED] = (image_check.flagged_rows(checked or [], _day), image_check.FLAGGED_FIELDS)
        built[IMAGE_MEASURES] = (image_check.measure_rows(checked or [], _day), image_check.MEASURE_FIELDS)
    if criteria:
        built[QUALIFYING] = (qualifying_rows(scope, column), [column])
    written = files(kind, criteria)
    for name in written:
        if name == NAMES_TEXT:
            (out / name).write_bytes(names_text.encode("utf-8"))
            continue
        rows, fields = built[name]
        reports.write_csv(out / name, rows, fields)
    return written


def scope_of(visits):
    """The subjects in scope, by subject: [{subject_id, visits (in date order)}] of every record not outside the
    dates. On the master data, every described visit is in scope; on a select folder, a visit waiting for conversion
    is too (the cohort command's scope)."""
    found = {}
    for v in sorted(visits, key=lambda v: (v["subject"], v["day"])):
        if v.get("status") != "outside_dates":
            found.setdefault(v["subject"], []).append(v)
    return [{"subject_id": subject, "visits": own} for subject, own in sorted(found.items())]
