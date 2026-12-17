"""What holds the master data back (0.16.0): the counts behind the pipeline_status, date_gaps and
timelines_problems plots, the summary's "held, why" line and the Result block's "once fixed" line.

Nothing new is read: the pipeline state summarize has loaded, the upload folders' listing (study.pipeline_status) and
data/pipeline_uploads.csv's rows (data.session_rows; pipeline_sessions.csv until 0.23.0), so the plots and the text
agree with that file. An issue's
reason, path, subject or upload never leaves this module except as a count, a category's fixed words, a gap in
days, or (for the problem timeline's lanes, drawn with IDs only into data/) the subject it belongs to.

- An upload not in the summary gets one cause (SESSION_CAUSES, session_cause): first match wins. 0.24.0: the
  pipeline's own sessions are uploads in every word summarize writes; a session is one subject's scans on one date
  (a visit until 0.23.0).
- A ZIP not prepared is an open prepare: issue. It gets one category (HOLD_CATEGORIES, hold_category; first match
  wins, on held_reason when the issue has one, else on reason) and a folder (prepare.upload_root). The patterns
  follow the texts prepare.py, naming.py and roster.py write, in every wording since 0.1.0, as
  tools/realdata/held_zips_summary.py's REASONS sort them; a text no pattern matches is "other", never shown.
- A date gap is read back from its text by prepare's own patterns (prepare.date_note_gap, too_far_gap,
  unlisted_gap).
"""

from __future__ import annotations

from collections import Counter
from datetime import date
import re

from .. import prepare
from ..plots import tables
from ..plots.tables import PROBLEM_KINDS
from . import chain, data, study
from .summary import REASON_WORDS

NEXT_RUN, PERSON = "the next run", "a person"
NOT_PREPARED = "not prepared"
WAITING_WORDS = "another upload of its session is not ready"
NOT_IDENTIFIED_WORDS = "no subject ID or label"
# A session whose reason is not_converted, by its conversion group (study.CONVERSION_GROUPS); any other group (none
# is expected) counts as not converted yet.
CONVERSION_CAUSES = {"partial": "conversion partial", "failed": "conversion failed",
                     "not converted": "not converted yet"}
# Every cause, in the table's fixed order, with who acts next.
SESSION_CAUSES = ((NOT_PREPARED, PERSON), ("conversion partial", PERSON), ("conversion failed", PERSON),
                  ("not converted yet", NEXT_RUN), (REASON_WORDS["output_modified"], PERSON),
                  (REASON_WORDS["needs_conversion"], NEXT_RUN), (REASON_WORDS["extraction_invalid"], PERSON),
                  (REASON_WORDS["recovery_open"], NEXT_RUN), (REASON_WORDS["held by prepare"], PERSON),
                  (REASON_WORDS["held by convert"], PERSON), (REASON_WORDS["accepted_partial"], PERSON),
                  (REASON_WORDS["metadata_read_failed"], PERSON), (REASON_WORDS["undated"], PERSON),
                  (WAITING_WORDS, NEXT_RUN), (NOT_IDENTIFIED_WORDS, PERSON))
WHO = dict(SESSION_CAUSES)
NOT_CONVERTED = frozenset(CONVERSION_CAUSES.values())

DAMAGED, TOO_FAR, UNLISTED, CONFLICT, OTHER = ("damaged or cut short", "DICOM date too far from the ZIP name",
                                               "not in the reference CSV", "conflicts with a prepared upload",
                                               "other")
# The hold categories, first match wins: (words, patterns). Each pattern names the texts it covers; the old
# wordings (before 51fbb10) are covered by the same opening words.
HOLD_CATEGORIES = (
    (DAMAGED, (r"^Cut short or damaged ZIP \(",  # prepare.ZipDamaged and set_aside's reasons
               r"^Damaged or still-copying ZIP \(",  # set_aside: a damaged ZIP still in Uploads
               r"^Damaged, encrypted or still-copying ZIP;")),  # naming's, until 0.3.0
    (TOO_FAR, (prepare.TOO_FAR.pattern,)),
    (UNLISTED, ("^" + re.escape(prepare.UNLISTED),)),
    ("unnamed ZIP that could not be named", (  # naming.py
        r"^Unnamed ZIP in a folder that is not a subject ID",
        r"^No DICOM objects with a StudyInstanceUID",
        r"^No StudyDate in the DICOM headers",
        r"^The DICOM headers hold \d+ StudyDates",
        r"^The DICOM StudyDate .*is not a valid date",
        r"^StudyDate .*is within \d+ days of \d+ listed dates",
        r"^StudyDate .*is not listed for .* in the reference CSV",
        r"already exists in this folder; move one of the two ZIPs")),
    ("file name not ID_YYYYMMDD", (  # roster.parse_name, held by prepare's planning
        r"^(Expected ID_YYYYMMDD|Subject ID is a reserved|Additional session suffix)",
        r"^(unconverted data remains|time data )",  # its strptime check, whose words differ between Pythons
        r"^(day|month|year)\b.*\b(out of range|must be in)")),
    ("several studies in one ZIP", (r"^The ZIP holds \d+ studies",)),
    (CONFLICT, (r"^Different DICOM contents for an existing session",
                r"share a SOP Instance UID",
                r"^The extraction on disk does not match",
                r"^Accepted canonical ZIP changed",  # with zip_changed; AUDIT_HOLD too
                r"^Upload changed")),  # changed while being read, hashed, extracted or moved
    ("encrypted or unsupported compression", ("^" + re.escape(prepare.ENCRYPTED),
                                              re.escape("compression method that cannot be read"))),
    ("waiting for crash recovery", (r"^unresolved crash-recovery issue",)),
)
CATEGORIES = tuple(words for words, _ in HOLD_CATEGORIES) + (OTHER,)
_COMPILED = [(words, [re.compile(p) for p in patterns]) for words, patterns in HOLD_CATEGORIES]
# Where a held ZIP waits (prepare.upload_root): its folder name in the table, and its words in the legend.
ELSEWHERE = "elsewhere"
FOLDERS = ((prepare.HELD, prepare.HELD), (prepare.CORRUPTED, prepare.CORRUPTED), (prepare.UPLOADS, "still in Uploads"),
           (ELSEWHERE, ELSEWHERE))

# The date gaps' bins, in whole days, and the unlisted holds' two bars past them.
GAP_BINS = ("0-2 days", "3-7 days", "8-31 days", "1-12 months", "over a year", "gap unknown")
GAP_LIMITS = (2, 7, 31, 365)
NOT_KNOWN, NO_DATES = "subject not in the CSV", "no dates listed for the subject"
PREPARED_PART, HELD_PART = "prepared", "held"

# The problem timeline's kinds, in its legend's order.
KINDS = PROBLEM_KINDS


def text_of(issue):
    """The text a hold is matched on: held_reason (0.4.0 on), else reason."""
    return issue.get("held_reason") or issue.get("reason") or ""


def text_category(text):
    """The category of a hold's text alone; OTHER when no pattern matches."""
    for words, patterns in _COMPILED:
        if any(p.search(text) for p in patterns):
            return words
    return OTHER


def hold_category(issue):
    """A prepare: issue's category: zip_damaged is damaged and zip_changed a conflict, else its text's."""
    if issue.get("zip_damaged"):
        return DAMAGED
    found = text_category(text_of(issue))
    if issue.get("zip_changed") and CATEGORIES.index(found) > CATEGORIES.index(CONFLICT):
        return CONFLICT
    return found


def folder(issue, cfg):
    found = prepare.upload_root(issue.get("path") or "", cfg) if issue.get("path") else None
    return found[0] if found else ELSEWHERE


def held(state):
    """Every open prepare: issue, in key order."""
    return [issue for key, issue in sorted(state.data["issues"].items()) if key.startswith("prepare:")]


def session_cause(row):
    """The cause of an upload of data/pipeline_uploads.csv (its text row) that is neither described nor outside the
    dates; None for one that is."""
    if row["described"] == "true" or row["outside_dates"] == "true":
        return None
    if row["prepared"] != "ready":
        return NOT_PREPARED
    reason = row["reason"]
    if reason == "not_converted":
        return CONVERSION_CAUSES.get(row["conversion"], "not converted yet")
    if reason == data.WAITING:
        return WAITING_WORDS
    if reason == data.NOT_IDENTIFIED:
        return NOT_IDENTIFIED_WORDS
    return REASON_WORDS.get(reason)


def pipeline_counts(state, rows, cfg, status):
    """pipeline_status's counts: the sessions by cause, the ZIPs by (category, folder), and the subtitle's numbers.
    rows: data.session_rows; status: study.pipeline_status."""
    causes = Counter(c for c in map(session_cause, rows) if c)
    zips = Counter((hold_category(issue), folder(issue, cfg)) for issue in held(state))
    window = bool(cfg.date_from or cfg.date_to)
    return {"sessions": causes, "zips": zips, "total": len(rows),
            "described": sum(r["described"] == "true" for r in rows),
            "outside": sum(r["outside_dates"] == "true" for r in rows) if window else None,
            "duplicates": dict((label, n) for label, n in status["zips"]).get(study.ZIP_FOLDERS[2][1], 0),
            "causes": SESSION_CAUSES, "categories": CATEGORIES, "folders": FOLDERS}


def held_why(counts):
    """The summary's "held, why" items: the categories with ZIPs, largest first, other last; [] for none."""
    totals = Counter()
    for (category, _), n in counts["zips"].items():
        totals[category] += n
    return [f"{totals[c]} {c}" for c in ordered(totals, CATEGORIES)]


def ordered(totals, order):
    """The keys with a count, largest first, ties in the fixed order, other last."""
    shown = [k for k in order if totals.get(k)]
    return sorted(shown, key=lambda k: (k == OTHER, -totals[k], order.index(k)))


def gap_bin(days):
    if days is None:
        return GAP_BINS[-1]
    return next((b for b, limit in zip(GAP_BINS, GAP_LIMITS) if days <= limit), GAP_BINS[4])


def gap_counts(state):
    """date_gaps' counts: left {(bin, part): n} of the date: notes (prepared) and the too-far holds (held); right
    {bin: n} of the unlisted holds, NOT_KNOWN and NO_DATES included."""
    left, right = Counter(), Counter()
    for key, issue in sorted(state.data["issues"].items()):
        if key.startswith("date:"):
            left[(gap_bin(prepare.date_note_gap(issue.get("reason"))), PREPARED_PART)] += 1
        elif key.startswith("prepare:"):
            category = hold_category(issue)
            if category == TOO_FAR:
                left[(gap_bin(prepare.too_far_gap(text_of(issue))), HELD_PART)] += 1
            elif category == UNLISTED:
                gap, why = prepare.unlisted_gap(text_of(issue))
                right[{"not_known": NOT_KNOWN, "no_dates": NO_DATES}.get(why) or gap_bin(gap)] += 1
    return {"left": left, "right": right}


def _kind(cause):
    return "not converted" if cause in NOT_CONVERTED else "other"


def _in_window(day, cfg):
    return not ((cfg.date_from and day < cfg.date_from) or (cfg.date_to and day > cfg.date_to))


def problems(state, rows, cfg):
    """The problem visits: {"placed": {subject: {day number: {kinds}}}, "unplaced": the problems with no subject or
    date, "causes" (0.26.0, for summarize.listed): {(subject, day number): {the cause of each placed problem}}, an
    upload's session_cause or a held ZIP's hold_category}. A session that is not described has its visit's day (its
    kind: not converted for a conversion not done, partial or failed, else other); a session waiting for another of
    its visit is left out, the visit being placed by that session. An open prepare: issue with a subject and a
    session label is at the label's date (held, or damaged for that category), when that date is inside
    --sessions-from/--sessions-to.

    0.16.1: a new session whose prepare failed for a reason other than a hold (no free space, an unreadable object)
    has a session entry (failed or interrupted) and a prepare: issue for its ZIP. Its session row is placed as other
    (not prepared), so the issue with the same subject and session label is not placed again: the visit gets one
    mark. pipeline_status and the held, why line still count the issue, as they count ZIPs."""
    placed, unplaced, failed, causes = {}, 0, set(), {}
    for row in rows:
        cause = session_cause(row)
        if cause is None or cause == WAITING_WORDS:
            continue
        if not row["subject_id"] or not row["date"]:
            unplaced += 1
            continue
        day = date.fromisoformat(row["date"]).toordinal()
        placed.setdefault(row["subject_id"], {}).setdefault(day, set()).add(_kind(cause))
        causes.setdefault((row["subject_id"], day), set()).add(cause)
        if cause == NOT_PREPARED and row["upload"]:
            failed.add((row["subject_id"], row["upload"]))
    for issue in held(state):
        subject, label = issue.get("subject") or "", issue.get("session") or ""
        if (subject, label) in failed:
            continue
        day = study.visit_day(label.split("_", 1)[0]) if label else None
        if not subject or day is None:
            unplaced += 1
            continue
        if not _in_window(day, cfg):
            continue
        category = hold_category(issue)
        placed.setdefault(subject, {}).setdefault(day.toordinal(), set()).add("damaged" if category == DAMAGED
                                                                              else "held")
        causes.setdefault((subject, day.toordinal()), set()).add(category)
    return {"placed": placed, "unplaced": unplaced, "causes": causes}


def more_once_fixed(scope, placed, cfg):
    """The subjects who would qualify, and don't now, if every placed problem visit qualified: chain.best_chain on
    each subject's qualifying days with its problem days, with criteria.evaluate's bounds. A subject with no
    described visit counts too."""
    lo, hi, span = cfg.bounds["min_interval"] or 0, cfg.bounds["max_interval"], cfg.bounds["min_span"] or 0
    by_subject = {s["subject_id"]: s for s in scope}
    found = 0
    for subject, days in placed.items():
        s = by_subject.get(subject)
        if s is not None and s["qualifies"]:
            continue
        qualifying = {v["day"] for v in s["visits"] if v["criteria"]["status"] == "qualifying"} if s else set()
        best, _ = chain.best_chain(sorted(qualifying | set(days)), cfg.min_visits, lo, hi, span)
        found += best is not None
    return found


def shared_sittings(sittings):
    """{"count", "rows"} of the sitting keys found under more than one subject (0.21.0): one exam (one StudyDate and
    StudyTime) filed under two subjects is the likeliest cause, as the archive renames every UID on export, but it is
    no proof, so nothing is held and a person checks the pairs. sittings: {sitting key: {(subject, session)}} of the
    sessions read (read_visits). rows: data/shared_sittings.csv's, one per pair of uploads under different subjects,
    each shared sitting numbered from 1 in the order of its first pair; the key itself is not written. 0.24.0: its
    columns upload and other_upload (session and other_session until 0.23.0)."""
    shared = sorted(sorted(found) for found in sittings.values() if len({subject for subject, _ in found}) > 1)
    rows = []
    for number, found in enumerate(shared, 1):
        for i, (subject, session) in enumerate(found):
            rows += [{"sitting": number, "subject_id": subject, "upload": session, "other_subject_id": other,
                      "other_upload": other_session}
                     for other, other_session in found[i + 1:] if other != subject]
    return {"count": len(shared), "rows": rows}


def problem_lanes(scope, placed):
    """The problem timeline's lanes: the subjects of subjects.csv with a placed problem, in its order ("row N"), then
    the subjects with no described visit, by ID ("other N"; their IDs in plots/'s copy only, data/'s until 0.16.1).
    Each visit is a day of the subject's: described (a box), with its problem kinds (marks). x is years from the
    subject's first described or problem visit; each visit's day and the lane's follow_days (0.17.0) place them on
    plots/'s calendar axis."""
    lanes = []
    rows = {s["subject_id"]: (row, s) for row, s in enumerate(scope, 1)}
    order = [(subject, rows[subject][0], None) for subject in (s["subject_id"] for s in scope) if subject in placed]
    order += [(subject, None, k) for k, subject in enumerate(sorted(s for s in placed if s not in rows), 1)]
    for subject, row, other in order:
        described = sorted({v["day"] for v in rows[subject][1]["visits"]}) if row else []
        marks = placed[subject]
        days = sorted(set(described) | set(marks))
        first = days[0]
        kinds = Counter(kind for found in marks.values() for kind in found)
        lanes.append({"row": row, "other": other, "subject": subject, "group": "",
                      "follow": tables.years(days[-1] - first), "chain": None, "after": None,
                      "follow_days": (first, days[-1]), "chain_days": None, "after_days": None,
                      "visits": [{"x": tables.years(d - first), "day": d, "described": d in described,
                                  "problems": [k for k in KINDS if k in marks.get(d, ())]} for d in days],
                      "counts": {"described": len(described), **{k: kinds[k] for k in KINDS}}})
    return lanes
