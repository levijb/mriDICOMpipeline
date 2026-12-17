"""review --apply: append a sheet's decided lines to selection_overrides.csv, after checking every line.

All or nothing: a line that is wrong or conflicts refuses the whole file, every problem is listed, and nothing is
written. A rerun skips the lines already recorded, so fixing one line and running again is safe. The overrides
file is backed up first (a dated copy beside it); its bytes are kept exactly, as a prefix, and the new rows are
appended in its own column order and line ending. It is replaced atomically, and only when nobody changed it
meanwhile. --apply never edits, reorders or deletes a row, never touches decisions.csv and never runs select.

Every choose and none row it writes records in seen_candidates (0.21.0, the file's last column) the candidate IDs
the sheet's row showed, so select can tell a candidate that appeared after the review (rules._apply_overrides). A
file without that column gets it once: its header gains the column and each old row an empty cell (an old row's
values are unchanged; the file is written again in its own line ending, with its byte order mark if it had one),
and the new rows follow.

decisions.csv may have been saved by Excel: UTF-8 with or without a byte order mark, else Windows-1252 (Excel's
plain "CSV" on Windows), CRLF line endings, Excel's quoting and the semicolons it separates cells with in some
locales are read. Excel can turn a subject ID or session
into a number, so those match the sheet's when they are equal as text or both read as equal numbers; the sheet
column, which Excel keeps as text, makes sure the file belongs to this sheet.
"""

from __future__ import annotations

import codecs
import csv
from datetime import datetime
from decimal import Decimal, InvalidOperation
import io
import math
import os
from pathlib import Path
import re
import signal
import tempfile
import uuid

from .. import fsutil
from ..selection import command
from . import sheet

REQUIRED = ("review_row", "subject_id", "session", "role", "action", "candidate_id", "sheet")
HEADER = ["subject_id", "session", "role", "action", "candidate_id", "note", command.SEEN]
ACTIONS = ("choose", "exclude", "none")
_NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")


class Refused(ValueError):
    """The decisions file was refused; nothing was written."""


def decode(raw):
    """Text of a CSV saved as UTF-8 (with or without a byte order mark), else as Windows-1252."""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return raw.decode("cp1252")
        except UnicodeDecodeError:
            return raw.decode("latin-1")


def cell_number(text):
    """The number a cell holds, exactly, or None: what same() compares when the texts differ (0.11.0: summarize
    --measure indexes subject IDs by it). A Decimal, never a float (0.25.0): two IDs of 16 digits or more that differ
    in the last one are one float. A number too large for a float is still none, as it was."""
    if not _NUMBER.fullmatch(text) or not math.isfinite(float(text)):
        return None
    try:
        return Decimal(text)
    except InvalidOperation:  # an exponent beyond Decimal's
        return None


def same(a, b):
    """True when two cells hold the same value: equal as text, or both numbers and exactly equal (Excel drops leading
    zeros and writes long numbers in scientific notation)."""
    if a == b:
        return True
    x, y = cell_number(a), cell_number(b)
    return x is not None and y is not None and x == y


def delimiter(text):
    """The cell separator of a CSV text as Excel saves it: a semicolon when its first line holds more semicolons
    than commas (some locales), else a comma."""
    first = text.splitlines()[0] if text else ""
    return ";" if first.count(";") > first.count(",") else ","


def count(parsed):
    """The number of rows command.load_overrides read."""
    return sum(bool(e["choose"]) + bool(e["none"]) + len(e["exclude"]) for roles in parsed.values()
               for e in roles.values())


def _parse(data, shown, folder):
    """command.load_overrides of these bytes, through a temporary copy; messages name the shown path."""
    path = Path(folder) / ("check_" + uuid.uuid4().hex[:8] + ".csv")
    path.write_bytes(data)
    try:
        return command.load_overrides(path)
    except ValueError as e:
        raise Refused(str(e).replace(str(path), str(shown))) from None
    finally:
        path.unlink(missing_ok=True)


def read_decisions(path, record, problems):
    """The decided lines of a decisions file, checked against the sheet; problems collects what is wrong."""
    text = decode(fsutil.retry_locked(Path(path).read_bytes))
    reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=delimiter(text))
    fields = [(f or "").strip() for f in reader.fieldnames or []]
    missing = [c for c in REQUIRED if c not in fields]
    if missing:
        raise Refused(f"{Path(path).name} lacks the columns {', '.join(missing)}: use the decisions.csv the sheet "
                      "wrote")
    reader.fieldnames = fields
    decided, undecided = [], 0
    for line, row in enumerate(reader, 2):
        values = {k: (row.get(k) or "").strip() for k in fields if k}
        action = values["action"].lower()
        token = values["review_row"].upper()
        if not action:
            undecided += bool(token)
            continue
        where = f"line {line}" + (f" ({token})" if token else "")
        if not same(values["sheet"], record["sheet"]):
            problems.append(f"{where}: the sheet column names another sheet, not {record['sheet']}: keep each "
                            "decisions file beside its own sheet.json")
            continue
        target = record["rows"].get(token)
        if target is None:
            problems.append(f"{where}: review_row is not a row of this sheet")
            continue
        if not target["decidable"]:
            problems.append(f"{where}: this row can't be decided on the sheet ({', '.join(target['flags'])}); "
                            "see its page")
            continue
        if not (same(values["subject_id"], target["subject_id"]) and same(values["session"], target["session"])
                and values["role"].upper() == target["role"]):
            problems.append(f"{where}: subject_id, session or role differ from the sheet's row; was the line moved "
                            "or edited?")
            continue
        if action not in ACTIONS:
            problems.append(f"{where}: action must be choose, exclude or none")
            continue
        typed, cid = values["candidate_id"], ""
        if action == "none":
            if typed:
                problems.append(f"{where}: clear candidate_id for none")
                continue
        elif not typed:
            problems.append(f"{where}: {action} needs a candidate letter in candidate_id")
            continue
        elif typed.upper() in target["letters"]:
            cid = target["letters"][typed.upper()]
        elif typed.lower() in target["letters"].values():
            cid = typed.lower()
        else:
            problems.append(f"{where}: candidate_id {typed!r} is not a letter or ID of this row's candidates; type "
                            "its letter from the page (a spreadsheet can change a typed ID)")
            continue
        # The IDs the row showed (0.21.0): for a choose or none, select tells a candidate that appeared since.
        seen = sorted(set(target["letters"].values())) if action in ("choose", "none") else []
        decided.append({"line": line, "token": token, "subject_id": target["subject_id"],
                        "session": target["session"], "role": target["role"], "action": action, "id": cid,
                        "note": values.get("note", ""), "seen": seen})
    return decided, undecided


def check_lines(decided, problems):
    """The lines of one file must agree with each other; identical repeats count once."""
    kept, seen, by_token = [], set(), {}
    for d in decided:
        key = (d["token"], d["action"], d["id"])
        if key in seen:
            continue
        seen.add(key)
        kept.append(d)
        by_token.setdefault(d["token"], []).append(d)
    for token, lines in by_token.items():
        decisive = [d for d in lines if d["action"] in ("choose", "none")]
        if len(decisive) > 1:
            problems.append(f"{token}: lines {', '.join(str(d['line']) for d in decisive)} give it two choose or "
                            "none decisions")
        chosen = {d["id"] for d in lines if d["action"] == "choose"}
        if any(d["action"] == "exclude" and d["id"] in chosen for d in lines):
            problems.append(f"{token}: one line chooses the candidate another line excludes")
    return kept


def check_reports(record, decided, problems):
    """When select has run since the sheet was made, each decided candidate must still be one in the reports."""
    try:
        current = sheet.read_reports(record["selection_root"])
    except (ValueError, OSError) as e:
        problems.append(f"the selection reports can't be read, so the IDs can't be confirmed: {e}")
        return
    if current["sha256"] == record["reports_sha256"]:
        return
    volumes = {}
    for v in current["volumes"]:
        volumes.setdefault((v["subject_id"], v["session"]), []).append(v)
    for d in decided:
        if d["id"] and d["id"] not in sheet.candidates(volumes.get((d["subject_id"], d["session"]), []), d["role"]):
            problems.append(f"line {d['line']} ({d['token']}): select has run since the sheet was made and this "
                            "candidate is no longer one: make a new sheet")


def check_overrides(existing, decided, problems):
    """Lines already in the overrides file are skipped; a line that contradicts one there is a problem."""
    new, recorded = [], 0
    for d in decided:
        entry = existing.get((d["subject_id"], d["session"]), {}).get(d["role"]) or \
            {"choose": None, "none": False, "exclude": set()}
        where = f"line {d['line']} ({d['token']})"
        if (d["action"] == "choose" and entry["choose"] == d["id"]) or (d["action"] == "none" and entry["none"]) \
                or (d["action"] == "exclude" and d["id"] in entry["exclude"]):
            recorded += 1
        elif d["action"] in ("choose", "none") and (entry["choose"] or entry["none"]):
            problems.append(f"{where}: the overrides file already has a choose or none row for this choice; "
                            "--apply only adds rows: edit the file by hand to change it")
        elif d["action"] == "choose" and d["id"] in entry["exclude"]:
            problems.append(f"{where}: the overrides file excludes the candidate this line chooses")
        elif d["action"] == "exclude" and entry["choose"] == d["id"]:
            problems.append(f"{where}: the overrides file chooses the candidate this line excludes")
        else:
            new.append(d)
    return new, recorded


def with_seen_column(original, ending):
    """The bytes of an overrides file without the seen_candidates column, with it added (0.21.0): the header gains
    it last, and each row an empty cell in its place (a row shorter than the header is padded with empty cells first;
    cells past the header stay after it). Values are unchanged; quoting is the csv module's, the line ending and byte
    order mark the file's."""
    bom = original.startswith(codecs.BOM_UTF8)
    rows = list(csv.reader(io.StringIO(original.decode("utf-8-sig"), newline="")))
    width = len(rows[0])
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator=ending)
    for n, row in enumerate(rows):
        if row:
            row = row[:width] + [""] * (width - len(row)) + [command.SEEN if n == 0 else ""] + row[width:]
        writer.writerow(row)
    return (codecs.BOM_UTF8 if bom else b"") + buffer.getvalue().encode("utf-8")


def compose(original, new, record):
    """(the new file, its part before the new rows): the original bytes unchanged, or with the seen_candidates column
    added (with_seen_column), then the new rows in its column order and line ending."""
    if original is None:
        header, ending, prefix = HEADER, "\n", (",".join(HEADER) + "\n").encode()
    else:
        text = original.decode("utf-8-sig")
        header = next(csv.reader(io.StringIO(text, newline="")))
        ending = "\r\n" if b"\r\n" in original else "\n"
        prefix = original if original.endswith(b"\n") else original + ending.encode()
        if command.SEEN not in header:
            prefix, header = with_seen_column(original, ending), header + [command.SEEN]
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator=ending)
    for d in new:
        values = {"subject_id": d["subject_id"], "session": d["session"], "role": d["role"], "action": d["action"],
                  "candidate_id": d["id"], "note": d["note"] or f"review sheet {record['sheet']} {d['token']}",
                  command.SEEN: " ".join(d.get("seen") or ())}
        writer.writerow([values.get(column, "") for column in header])
    return prefix + buffer.getvalue().encode("utf-8"), prefix


def _backup(target, original):
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    for k in range(1, 1000):
        path = target.with_name(f"{target.stem}.backup-{stamp}{'' if k == 1 else f'-{k}'}{target.suffix}")
        try:
            with path.open("xb") as f:
                f.write(original)
                f.flush()
                os.fsync(f.fileno())
        except FileExistsError:
            continue
        if path.read_bytes() != original:
            raise OSError(f"the backup {path.name} does not read back as written")
        return path
    raise OSError("no free backup name")


def _read(path):
    try:
        return fsutil.retry_locked(path.read_bytes)
    except FileNotFoundError:
        return None


def run(cfg, stopper):
    path = cfg.apply
    folder = path.parent
    try:
        record = fsutil.read_json(folder / "sheet.json")
    except (OSError, ValueError):
        print(f"ERROR: {folder / 'sheet.json'} not found or unreadable: keep decisions.csv in its sheet folder, "
              "beside sheet.json", flush=True)
        return 2
    if not isinstance(record, dict) or record.get("format") != sheet.FORMAT:
        print("ERROR: sheet.json is of another format version: make a new sheet with this version", flush=True)
        return 2
    target = cfg.overrides or Path(record["overrides"])
    problems = []
    try:
        decided, undecided = read_decisions(path, record, problems)
        decided = check_lines(decided, problems)
        if decided:
            check_reports(record, decided, problems)
        original = _read(target)
        with tempfile.TemporaryDirectory() as scratch:
            existing = _parse(original, target, scratch) if original is not None else {}
            new, recorded = check_overrides(existing, decided, problems)
            if problems:
                raise Refused("")
            if not new:
                print(f"Nothing to append: {undecided} lines undecided, {recorded} already recorded. "
                      f"{target.name} is unchanged.", flush=True)
                return 0
            combined, kept = compose(original, new, record)
            after = _parse(combined, target, scratch)
            if count(after) != count(existing) + len(new):
                raise Refused("the combined overrides file does not hold the existing rows plus the new ones")
    except Refused as e:
        if str(e):
            problems.append(str(e))
        print(f"Refused: {len(problems)} problem{'s' if len(problems) != 1 else ''}; nothing was written.",
              flush=True)
        for problem in problems:
            print(f"  {problem}", flush=True)
        return 2
    actions = {a: sum(d["action"] == a for d in new) for a in ACTIONS}
    tally = ", ".join(f"{a} {n}" for a, n in actions.items())
    rows_text = f"{len(new)} row{'s' if len(new) != 1 else ''} ({tally})"
    skipped = f"skipped {undecided} undecided and {recorded} already recorded"
    if cfg.dry_run:
        print(f"Dry run: would append {rows_text} to {target}; {skipped}: "
              f"{', '.join(d['token'] for d in new)}. Nothing was written.", flush=True)
        return 0
    if stopper.event.is_set():
        print("Stopped before writing; nothing was written.", flush=True)
        return 143 if stopper.signum == signal.SIGTERM else 130
    backup = _backup(target, original) if original is not None else None
    temp = target.with_name(f".tmp_review_{uuid.uuid4().hex[:12]}{target.suffix}")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with temp.open("xb") as f:
            f.write(combined)
            f.flush()
            os.fsync(f.fileno())
        if _read(target) != original:
            print(f"Refused: {target.name} changed while --apply ran; nothing was appended. Run --apply again."
                  + (f" The backup {backup.name} stays." if backup else ""), flush=True)
            return 2
        if original is None:
            try:
                os.link(temp, target)
            except FileExistsError:
                print(f"Refused: {target.name} appeared while --apply ran; nothing was appended. Run --apply "
                      "again.", flush=True)
                return 2
            except OSError:  # a filesystem without hard links
                with target.open("xb") as f:
                    f.write(combined)
                    f.flush()
                    os.fsync(f.fileno())
        else:
            try:
                fsutil.retry_locked(lambda: os.replace(temp, target))
            except OSError as e:
                raise OSError(f"could not replace {target} (is it open in another program?): {e}. It is "
                              f"unchanged; the backup is {backup.name}") from None
    finally:
        temp.unlink(missing_ok=True)
    written = _read(target)
    with tempfile.TemporaryDirectory() as scratch:
        if written is None or not written.startswith(kept) or \
                count(_parse(written, target, scratch)) != count(existing) + len(new):
            raise RuntimeError(f"{target} does not read back as written"
                               + (f"; the backup is {backup.name}" if backup else ""))
    note = f"backup {backup.name}" if backup else "new file"
    try:
        with (folder / "applied.log").open("a", encoding="utf-8") as log:
            log.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} appended {rows_text} to {target.name}; {skipped}; {note}; "
                      f"rows {' '.join(d['token'] for d in new)}\n")
    except OSError as e:
        print(f"Could not add to {folder / 'applied.log'}: {e}", flush=True)
    print(f"Appended {rows_text} to {target}; {skipped}; {note}. Run select again to use them.", flush=True)
    return 0
