"""The reference CSV's sessions and how far each has come (0.26.0): summarize's not-processed timeline
(plots.tables.not_processed_timeline), the Pipeline status block's listed line and data/listed_sessions.csv, on the
master data only.

The reference CSV is prepare's list of the study's MRI sessions (PROJECT_ROOT/sessions.csv by default), read as
prepare reads it (roster.load_roster), with summarize's --reference-csv, --reference-subject-column and
--reference-date-column, which mirror prepare's --reference-csv, --subject-column and --date-column. Prepare records
neither the file nor the columns it used (no state key, no run_history.csv column, no log line names them), so
summarize can't take them from a prepare run. A missing or unreadable file never stops summarize: the plot is skipped
with the reason, the summary's line gives it, and data/listed_sessions.csv has its header only. No reason names a path,
a subject or a date.

Each listed session (a subject and a date of the CSV, inside --sessions-from and --sessions-to) has one status:
- processed: the summary describes a session of the subject on the date;
- uploaded_not_processed: none is described, but an upload of the subject on the date is stuck: a problem that
  summarize.health.problems places, as the problem timeline does (held, damaged, not converted: failed, partial or
  waiting, or another cause; a ZIP held in Uploads is one too). Its causes, health's words, are the row's cause;
- not_uploaded: neither. A ZIP prepare has not seen yet is not in the pipeline state, so its session is not uploaded.
Processed wins over a stuck second copy of the same session.
"""

from __future__ import annotations

from collections import Counter
import csv
from datetime import date

from .. import roster
from ..describe import plural
from ..plots.tables import LISTED_STATUSES, NO_LISTED, years
from . import study

FILE = "listed_sessions.csv"
FIELDS = ["subject_id", "date", "status", "cause"]
PROCESSED, STUCK, NOT_UPLOADED = LISTED_STATUSES


def read(cfg):
    """{"pairs": [(subject, day number)] of the reference CSV inside the dates, sorted, "read": whether the CSV was
    read, "reason": why it was not, else ""}. Never raises for the file: a missing or unreadable CSV gives a reason."""
    try:
        _, pairs, _ = roster.load_roster(cfg.reference, cfg.reference_subject_column, cfg.reference_date_column)
    except FileNotFoundError:
        reason = "the --reference-csv file was not found" if cfg.reference_csv is not None else \
            "no reference CSV (PROJECT_ROOT/sessions.csv; give --reference-csv)"
        return {"pairs": [], "read": False, "reason": reason}
    except UnicodeDecodeError:
        return {"pairs": [], "read": False, "reason": "the reference CSV is not UTF-8 text"}
    except ValueError as e:  # roster's own words: its columns, or no valid pair; never a subject or a date
        text = str(e)
        return {"pairs": [], "read": False, "reason": text[:1].lower() + text[1:]}
    except (OSError, csv.Error):
        return {"pairs": [], "read": False, "reason": "the reference CSV could not be read"}
    found = []
    for subject, text in pairs:
        day = study.visit_day(text)
        if not ((cfg.date_from and day < cfg.date_from) or (cfg.date_to and day > cfg.date_to)):
            found.append((subject, day.toordinal()))
    return {"pairs": sorted(found), "read": True, "reason": ""}


def statuses(listed, described, problems):
    """The listed sessions with their status (data/listed_sessions.csv's rows, by subject and date) and what the
    plot can't place. listed: read's; described: {(subject, day number)} of the described sessions; problems:
    summarize.health.problems'. Returns {"rows": [{subject_id, date, status, cause, day}], "counts": Counter of the
    statuses, "unplaced": the stuck uploads with no subject or date, "unlisted": {status: n} of the described and the
    stuck sessions whose subject and date the CSV does not list, "read", "reason"}."""
    stuck = problems["causes"]
    rows = []
    for subject, day in listed["pairs"]:
        if (subject, day) in described:
            status, cause = PROCESSED, ""
        elif (subject, day) in stuck:
            status, cause = STUCK, "; ".join(sorted(stuck[(subject, day)]))
        else:
            status, cause = NOT_UPLOADED, ""
        rows.append({"subject_id": subject, "date": date.fromordinal(day).isoformat(), "status": status,
                     "cause": cause, "day": day})
    pairs = set(listed["pairs"])
    unlisted = Counter()
    if listed["read"]:
        unlisted[PROCESSED] = sum(key not in pairs for key in described)
        unlisted[STUCK] = sum(key not in pairs and key not in described for key in stuck)
    return {"rows": rows, "counts": Counter(r["status"] for r in rows), "unplaced": problems["unplaced"],
            "unlisted": unlisted, "read": listed["read"], "reason": listed["reason"]}


def csv_rows(found):
    """data/listed_sessions.csv's rows: FIELDS of each listed session, by subject and date."""
    return [{k: r[k] for k in FIELDS} for r in found["rows"]]


def lanes(found):
    """The not-processed timeline's lanes: one per subject with a listed session not processed, by subject ID, each
    with every listed session of the subject's ("status"), x in years since its first; row is the lane's number,
    the "row N" of the copy to share, and counts its sessions by status for the right label. The day numbers place
    them on plots/'s calendar axis."""
    by_subject = {}
    for r in found["rows"]:
        by_subject.setdefault(r["subject_id"], []).append(r)
    found_lanes = []
    for subject in sorted(s for s, own in by_subject.items() if any(r["status"] != PROCESSED for r in own)):
        own = by_subject[subject]
        first, last = own[0]["day"], own[-1]["day"]
        found_lanes.append({"row": len(found_lanes) + 1, "subject": subject, "group": "", "follow": years(last - first),
                            "follow_days": (first, last), "chain": None, "after": None, "chain_days": None,
                            "after_days": None,
                            "visits": [{"x": years(r["day"] - first), "day": r["day"], "status": r["status"]}
                                       for r in own],
                            "counts": Counter(r["status"] for r in own)})
    return found_lanes


def skip(found):
    """Why the plot is not drawn, before its lanes are counted: the CSV's reason, or no listed session inside the
    dates; '' otherwise (it is then skipped when every listed session is processed)."""
    if not found["read"]:
        return found["reason"]
    return "" if found["rows"] else NO_LISTED


def summary_text(found):
    """The Pipeline status block's listed line: '1000 sessions in the reference CSV: 940 processed, 20 uploaded not
    processed, 40 not uploaded', or why there is none: 'none: no reference CSV (...)'."""
    if not found["read"]:
        return f"none: {found['reason']}"
    c = found["counts"]
    return f"{plural(len(found['rows']), 'session')} in the reference CSV: {c[PROCESSED]} processed, {c[STUCK]} " \
           f"uploaded not processed, {c[NOT_UPLOADED]} not uploaded"
