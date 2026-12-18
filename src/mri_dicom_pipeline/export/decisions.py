"""The owner's decisions on a defaced export's QC (0.27.0): one per contact sheet and per flagged page (sheets.py).

- export --approve RUN_ID --sheet N --approved-by NAME, or --page LABEL, approves one item; export --reject RUN_ID
  --sheet N or --page LABEL --reason TEXT records a failure. Each decision is a row of qc/decisions.csv (FIELDS):
  the item, approved or rejected, who, when, the reason, and the SHA-256 of the sheet or page as it was. The file is
  only ever added to, and is private like the rest of the report.
- An item is approved when its last decision approves the file as it is now, and as qc/review.json recorded it: a
  sheet or page that changed since (made again by --qc-sheets, or edited) waits for a new decision.
- A rejection is final for the run: export --approve RUN_ID --approved-by NAME releases only when every sheet and every
  flagged page is approved and nothing of the run was ever rejected (gate). The owner then discards the run, fixes it
  (--withhold the scans, or a change to the defacing), builds again, and checks the new run's sheets.
- export --qc-status RUN_ID prints counts only.
The console names a sheet by its number and never a session: in collaborator mode the labels are study codes.
"""

from __future__ import annotations

import csv
from datetime import datetime
import getpass

from .. import fsutil, reports
from . import sheets

FILE = "decisions.csv"
FIELDS = ["item", "decision", "who", "when", "reason", "sha256"]
APPROVED, REJECTED = "approved", "rejected"


def _n(n, word, words=None):
    return f"{n:,} {word if n == 1 else words or word + 's'}"


def read_review(report, run_id):
    """qc/review.json of the run, or None when its sheets were never made (or are being made again)."""
    try:
        review = fsutil.read_json(report / "qc" / sheets.REVIEW)
    except (OSError, ValueError):
        return None
    return review if isinstance(review, dict) and review.get("run_id") == run_id else None


def read(report):
    path = report / "qc" / FILE
    if not path.is_file():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def items(review):
    """{item: {"file": its path in qc/ or None, "sha256"}} of the review, sheets first."""
    return {entry["item"]: {"file": entry.get("file"), "sha256": entry.get("sha256")}
            for entry in review["sheets"] + review["pages"]}


def states(report, review, rows):
    """{item: approved, rejected or waiting} for each item of the review."""
    last, rejected = {}, set()
    for row in rows:
        last[row["item"]] = row
        if row["decision"] == REJECTED:
            rejected.add(row["item"])
    out = {}
    for item, entry in items(review).items():
        row = last.get(item)
        if item in rejected:
            out[item] = REJECTED
        elif (row is not None and row["decision"] == APPROVED and entry["file"]
              and row["sha256"] == entry["sha256"] == _sha256(report / "qc" / entry["file"])):
            out[item] = APPROVED
        else:
            out[item] = "waiting"
    return out


def _sha256(path):
    return fsutil.sha256(path) if path.is_file() else None


def counts(report, review, rows):
    """'31 contact sheets: 28 approved, 1 rejected, 2 waiting; 4 flagged pages: 4 approved, 0 rejected, 0 waiting'."""
    found = states(report, review, rows)
    parts = []
    for kind, words in (("sheet", ("contact sheet", "contact sheets")), ("page", ("flagged page", "flagged pages"))):
        own = [state for item, state in found.items() if item.split(" ", 1)[0] == kind]
        parts.append(f"{_n(len(own), *words)}: " + ", ".join(f"{own.count(s):,} {s}"
                                                               for s in (APPROVED, REJECTED, "waiting")))
    return "; ".join(parts)


def item_of(cfg):
    return f"sheet {cfg.sheet}" if cfg.sheet is not None else f"page {cfg.page}"


def record(cfg, report, run, command):
    """export --approve or --reject with --sheet or --page: one row of decisions.csv. command(action): the command
    that does an action for this run, for the messages."""
    review = read_review(report, run["run_id"])
    if review is None:
        raise ValueError(f"run {run['run_id']} has no contact sheets yet: run {command('qc-sheets')} first")
    item = item_of(cfg)
    entry = items(review).get(item)
    what = f"sheet {cfg.sheet}" if cfg.sheet is not None else "the flagged page"
    if entry is None:
        raise ValueError(f"run {run['run_id']} has no contact sheet {cfg.sheet}" if cfg.sheet is not None else
                         f"--page names no flagged session of run {run['run_id']} (qc/flagged.csv lists them, by "
                         "their export labels)")
    if not entry["file"]:
        raise ValueError("the flagged page could not be drawn: look at its session's scans in the waiting folder, "
                         f"then --reject it, or {command('discard')} and build again")
    rows = read(report)
    if any(r["item"] == item and r["decision"] == REJECTED for r in rows):
        raise ValueError(f"{what} was rejected, and a rejection is final for the run: "
                         f"{command('discard')}, fix it and build again")
    digest = _sha256(report / "qc" / entry["file"])
    if digest != entry["sha256"]:
        raise ValueError(f"{what} is not the one --qc-sheets made: run {command('qc-sheets')} again")
    decision = APPROVED if cfg.settle == "approve" else REJECTED
    who = cfg.approved_by if decision == APPROVED else (cfg.rejected_by or _login())
    rows.append({"item": item, "decision": decision, "who": who, "when": _now(), "reason": cfg.reason or "",
                 "sha256": digest})
    reports.write_csv(report / "qc" / FILE, rows, FIELDS)
    print(f"Recorded: {what} {decision}.\n{counts(report, review, rows)}." + (
        "\nA rejection blocks this release for good: discard the run, fix it and build again."
        if decision == REJECTED else ""), flush=True)
    return 0


def status(report, run, command):
    """export --qc-status: counts only."""
    review = read_review(report, run["run_id"])
    if review is None:
        print(f"Run {run['run_id']} ({run['state']}) has no contact sheets yet: run {command('qc-sheets')}",
              flush=True)
        return 0
    rows = read(report)
    found = states(report, review, rows)
    lines = [f"Run {run['run_id']} ({run['state']}): {counts(report, review, rows)}."]
    if any(r["decision"] == REJECTED for r in rows):
        lines.append("A rejection blocks this release for good: discard the run, fix it and build again.")
    elif run["state"] == "awaiting_qc" and set(found.values()) <= {APPROVED}:
        lines.append(f"Every sheet and flagged page is approved: release it with {command('approve')}")
    print("\n".join(lines), flush=True)
    return 0


def gate(report, run, manifest, command):
    """Refuses the release unless every sheet and every flagged page is approved and nothing was ever rejected, and the
    review covers the waiting release: every session of the manifest on a sheet or flagged, and every scan of a sheet's
    session on it. Returns (the review, every decision) for the approval record."""
    review = read_review(report, run["run_id"])
    if review is None:
        raise ValueError(f"run {run['run_id']} has no contact sheets yet: run {command('qc-sheets')}, look at every "
                         "sheet and flagged page, and record a decision for each, before the release")
    qc_folder = report / "qc"
    if (_sha256(qc_folder / "sheets.csv") != review["sheets_csv_sha256"]
            or _sha256(qc_folder / "flagged.csv") != review["flagged_csv_sha256"]):
        raise ValueError(f"qc/sheets.csv or qc/flagged.csv is not what --qc-sheets made: run {command('qc-sheets')} "
                         "again")
    with (qc_folder / "sheets.csv").open(newline="", encoding="utf-8") as f:
        listed = list(csv.DictReader(f))
    flagged = {entry["item"].split(" ", 1)[1] for entry in review["pages"]}
    shown = {f"{r['session']}/{scan}" for r in listed for scan in r["scans"].split(";") if scan}
    data = [r["export"] for r in manifest if r["kind"] == "data"]
    unseen = [e for e in data if sheets.session_of(e) not in flagged and e not in shown]
    if unseen:
        raise ValueError(f"{_n(len(unseen), 'scan')} of the waiting release {'is' if len(unseen) == 1 else 'are'} on "
                         f"no contact sheet and in no flagged session: run {command('qc-sheets')} again")
    rows = read(report)
    if any(r["decision"] == REJECTED for r in rows):
        raise ValueError(f"run {run['run_id']} has a rejected sheet or page, and a rejection is final: "
                         f"{command('discard')}, fix it and build again")
    found = states(report, review, rows)
    waiting = [item for item, state in found.items() if state != APPROVED]
    if waiting:
        numbers = [item.split(" ", 1)[1] for item in waiting if item.startswith("sheet ")]
        pages = len(waiting) - len(numbers)
        said = [f"{_n(len(numbers), 'contact sheet')} ({', '.join(numbers)})"] if numbers else []
        said += [_n(pages, "flagged page")] if pages else []
        changed = sum(1 for item in waiting if any(r["item"] == item for r in rows))
        raise ValueError(" and ".join(said) + f" {'waits' if len(waiting) == 1 else 'wait'} for a decision"
                         + (f" ({changed:,} changed since {'its' if changed == 1 else 'their'} last one)"
                            if changed else "") + f": nothing was released; {command('qc-status')} counts them")
    return review, rows


def _login():
    """The login name, for a rejection without --rejected-by."""
    try:
        return getpass.getuser()
    except (OSError, KeyError, ImportError):
        return "unknown"


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")
