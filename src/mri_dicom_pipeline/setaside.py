"""The set-aside folders by subject, with a CSV each (0.20.0, owner request 2026-12-14).

prepare sets ZIPs aside in three folders below DicomUploads: HELD_FOR_REVIEW (holds), CORRUPTED_FILE (damaged ZIPs)
and DUPLICATES (copies of prepared sessions, to delete). In each, a ZIP waits in Subjects/<subject>/: the ID in its
name; for an unnamed ZIP, its folder's name when the reference CSV lists that ID; otherwise UNKNOWN_SUBJECT. Beside
Subjects/, a CSV lists the ZIPs in the folder now, wherever they are in it: held_for_review.csv, corrupted_file.csv
and duplicates.csv.

The CSVs' machine fields come from a record the pipeline keeps in Reports/ (RECORD), never from a CSV: each move into
a folder is recorded before it is made, so a run killed between the two loses nothing. Only the notes column is read
back. A note follows its ZIP by the ZIP's path below the folder, or by its file signature when the owner moved or
renamed it within the folder, and leaves with its row when the ZIP leaves the folder.
"""

from __future__ import annotations

import csv
from datetime import datetime
import io
import os
from pathlib import Path
import threading
import uuid

from . import fsutil, roster

# Folders below DicomUploads (owner request, 2026-12-03): incoming ZIPs, and the ZIPs held for a person, which are set
# aside so that Uploads empties completely. Every run checks the held ones again like incoming ones.
UPLOADS, HELD, CORRUPTED = "Uploads", "HELD_FOR_REVIEW", "CORRUPTED_FILE"
# Copies of sessions already prepared (0.8.0): the same archive, or the same DICOM objects in another archive. They
# are leftovers to delete, not problems: no issue, and nothing ever reads them again (discover never walks here).
DUPLICATES = "DUPLICATES"
FOLDERS = (HELD, CORRUPTED, DUPLICATES)
SUBJECTS, UNKNOWN = "Subjects", "UNKNOWN_SUBJECT"
CSV_NAMES = {HELD: "held_for_review.csv", CORRUPTED: "corrupted_file.csv", DUPLICATES: "duplicates.csv"}
COLUMNS = ["subject_id", "file", "original_folder", "original_name", "set_aside", "reason", "notes"]
RECORD = ".set_aside_record.json"
# The hold of an unnamed ZIP that waits in Subjects/UNKNOWN_SUBJECT/. Its opening words are those of the naming step's
# hold of a ZIP in a folder that is no listed ID, which summarize and tools/realdata/held_zips_summary.py match on.
NO_SUBJECT = ("Unnamed ZIP in a folder that is not a subject ID in the reference CSV; no subject folder: move it into "
              "Subjects/<ID>/ here, or name it ID_YYYYMMDD.zip")
DUPLICATE_KINDS = {"archive": "the same archive", "content": "the same DICOM objects, in another archive"}
_ATTACH = threading.Lock()


def duplicate_reason(key, kind):
    """The reason column of a copy of prepared session key (S001/20260725), with how it matched (kind: archive or
    content; None when not known, as for a copy found in the cache before 0.20.0)."""
    return f"a copy of prepared session {key}: {DUPLICATE_KINDS.get(kind, 'the same archive or the same contents')}"


def old_duplicate_reason(path):
    """The reason column of a ZIP moved in from DUPLICATES/ as a version before 0.20.0 left it, which recorded
    nothing: the session its name gives."""
    found = named(Path(path).name)
    which = f"copy of prepared session {found[0]}/{found[2]}" if found else "copy of a prepared session"
    return f"a {which} (set aside before 0.20.0, which did not record how it matched)"


def named(name):
    """(subject, date, label) of an ID_YYYYMMDD[_N].zip name; None for an unnamed ZIP."""
    try:
        return roster.parse_name(name)
    except ValueError:
        return None


def subject_of(path, ids):
    """The subject folder a set-aside ZIP waits in: the ID in its name; for an unnamed ZIP, its folder's name when the
    reference CSV lists that ID (ids); otherwise UNKNOWN."""
    path = Path(path)
    found = named(path.name)
    if found:
        return found[0]
    return path.parent.name if path.parent.name in ids and path.parent.name != UNKNOWN else UNKNOWN


def place(path, cfg):
    """(name, folder) of the set-aside folder below DicomUploads that path is in; None anywhere else."""
    for name in FOLDERS:
        root = cfg.uploads / name
        if Path(path).is_relative_to(root):
            return name, root
    return None


def in_subjects(path, root):
    """True for a path anywhere below root/Subjects/."""
    parts = Path(path).relative_to(root).parts
    return len(parts) > 1 and parts[0] == SUBJECTS


def moves_to(where, folder):
    """True for a destination ('-> HELD_FOR_REVIEW/Subjects/S001') in this folder."""
    return where.startswith(f"-> {folder}/")


def keeps_name(name, folder):
    """True when a ZIP whose name is taken in its subject folder must stay where it is rather than take ' (2)': a
    named ZIP in HELD_FOR_REVIEW or CORRUPTED_FILE, whose name gives its session (a suffix would make it an unnamed
    ZIP that naming reads and may name otherwise). In DUPLICATES, which nothing reads, a named copy takes ' (2)' too:
    copies of one session from several upload batches all share one subject folder there, and Uploads empties."""
    return folder != DUPLICATES and named(name) is not None


def free_name(folder, name, keep, reserved=None):
    """The name a ZIP takes in folder: its own while that is free. A named ZIP (keep) whose name is taken gets None:
    it stays where it is. An unnamed one gets 'name (2).zip', 'name (3).zip' and so on, which the name grammar never
    reads as a name (naming ignores an unnamed ZIP's name anyway). reserved: in a dry run, the run's Record.reserved,
    the places earlier ZIPs would take; the name found is added to it."""
    folder = Path(folder)

    def taken(candidate):
        path = folder / candidate
        return os.path.lexists(path) or (reserved is not None and os.path.normcase(str(path)) in reserved)
    found = name
    if taken(name):
        if keep:
            return None
        stem, suffix = os.path.splitext(name)
        k = 2
        while taken(f"{stem} ({k}){suffix}"):
            k += 1
        found = f"{stem} ({k}){suffix}"
    if reserved is not None:
        reserved.add(os.path.normcase(str(folder / found)))
    return found


def zips_in(root, outside_only=False):
    """Every ZIP file below root, in path order, never through a link or a hidden folder; with outside_only, only
    those outside root/Subjects/."""
    root, found = Path(root), []
    for folder, dirs, files in os.walk(root, followlinks=False):
        here = Path(folder)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (here / d).is_symlink()
                         and not (outside_only and here == root and d == SUBJECTS))
        for name in sorted(files):
            path = here / name
            if name.lower().endswith(".zip") and not path.is_symlink():
                found.append(path)
    return found


def first_origin(path, root, cfg, existed):
    """(original_folder, original_name) of a ZIP in a set-aside folder that has no record. Outside Subjects/ while no
    record was kept yet (before 0.20.0's first run), it was set aside in the layout that mirrored its path below
    Uploads/, so it came from that Uploads/ folder; anywhere else it was put there by hand: its folder now."""
    path = Path(path)
    if not existed and not in_subjects(path, root):
        return (Path(UPLOADS) / path.relative_to(root).parent).as_posix(), path.name
    return path.parent.relative_to(cfg.uploads).as_posix(), path.name


class Record:
    """The machine fields of every ZIP in the set-aside folders, in Reports/RECORD: {folder: {file: entry}}, file being
    the ZIP's path below the folder (Subjects/S001/S001_20260725.zip) and entry {subject_id, original_folder,
    original_name, set_aside, reason, signature}.

    One per prepare run (attach), loaded before the run's first move: `before` is the record as the previous run left
    it, beside the CSVs it wrote. Workers set holds aside too, so every change takes the lock.
    """

    def __init__(self, cfg):
        self.uploads = cfg.uploads
        self.path = cfg.reports / RECORD
        self.existed = os.path.lexists(self.path)
        try:
            data = fsutil.read_json(self.path)
        except (OSError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        self.entries = {folder: {str(file): dict(entry) for file, entry in (data.get(folder) or {}).items()
                                 if isinstance(entry, dict)}
                        for folder in FOLDERS}
        self.before = {folder: dict(entries) for folder, entries in self.entries.items()}
        # (folder, file) of each ZIP this run moved into a folder: its file before when it was in the same folder
        # (moved into Subjects/), so its note stays with it; None when it came from elsewhere.
        self.arrived = {}
        # In a dry run, the places ZIPs would take, so that a second ZIP with the same name is shown as it would go.
        self.reserved = set()
        self.time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.lock = threading.Lock()

    def find(self, folder, file, signature):
        """The entry of a ZIP in folder at file: by its path, else by its signature among the entries whose ZIP is no
        longer at their path (moved or renamed within the folder by the owner, or named in place)."""
        with self.lock:
            entries = self.entries[folder]
            if file in entries:
                return entries[file]
            root = self.uploads / folder
            return next((entry for other, entry in sorted(entries.items()) if signature is not None
                         and entry.get("signature") == list(signature) and not os.path.lexists(root / other)), None)

    def add(self, folder, file, entry, came_from=None):
        """Record a ZIP about to move into folder at file. Called before the move, and saved at once."""
        with self.lock:
            self.entries[folder][file] = entry
            self.arrived[(folder, file)] = came_from
            fsutil.atomic_json(self.path, self.entries)


def attach(cfg):
    """The prepare run's Record, kept on cfg. The runner makes it before the run's first move."""
    with _ATTACH:
        record = getattr(cfg, "set_aside_record", None)
        if record is None:
            record = cfg.set_aside_record = Record(cfg)
        return record


def record_move(cfg, source, destination, folder, subject, reason, signature):
    """Record a ZIP about to move from source into folder at destination, before the move (as naming records its
    renames, R4-F-002), with its file signature.

    original_folder and original_name: from Uploads/, the folder it is in (below DicomUploads) and its name; from
    another set-aside folder, or into Subjects/ within its own, its record's (first_origin's when it has none).
    set_aside: this run, apart from a move into Subjects/ within its own folder, which keeps its time there; reason:
    the one given, else its record's."""
    record = attach(cfg)
    source = Path(source)
    found, entry, came_from = place(source, cfg), None, None
    if found is None:
        original = source.parent.relative_to(cfg.uploads).as_posix(), source.name
    else:
        file = source.relative_to(found[1]).as_posix()
        entry = record.find(found[0], file, signature)
        if entry and entry.get("original_folder"):
            original = entry["original_folder"], entry.get("original_name") or source.name
        else:
            original = first_origin(source, found[1], cfg, record.existed)
        came_from = file if found[0] == folder else None
    entry = entry or {}
    record.add(folder, Path(destination).relative_to(cfg.uploads / folder).as_posix(),
               {"subject_id": subject, "original_folder": original[0], "original_name": original[1],
                "set_aside": entry.get("set_aside") if came_from and entry.get("set_aside") else record.time,
                "reason": reason or entry.get("reason", ""), "signature": list(signature)}, came_from)


def read_notes(path):
    """{file: note} of a folder's CSV, read as review --apply reads what Excel and LibreOffice Calc save (UTF-8 with or
    without a byte order mark, else Windows-1252; commas, or semicolons). {} when there is none. Raises OSError or
    ValueError when it cannot be read, or lacks the file or notes column."""
    try:
        raw = fsutil.retry_locked(Path(path).read_bytes)
    except FileNotFoundError:
        return {}
    from .review.apply import decode, delimiter  # standard library only, like this module
    text = decode(raw)
    if not text.strip():
        return {}
    reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=delimiter(text))
    try:
        fields = [(f or "").strip() for f in reader.fieldnames or []]
        if "file" not in fields or "notes" not in fields:
            raise ValueError("it has no file or notes column")
        reader.fieldnames = fields
        notes = {}
        for row in reader:
            file, note = (row.get("file") or "").strip().replace("\\", "/"), (row.get("notes") or "").strip()
            if file and note:
                notes[file] = note
    except csv.Error as e:
        raise ValueError(f"it is not a CSV file ({e})") from None
    return notes


def write_csv(path, rows):
    """Write a folder's CSV atomically: UTF-8 with a byte order mark, as Excel reads it, and CRLF line endings."""
    path = Path(path)
    temp = path.with_name(".tmp_" + uuid.uuid4().hex[:12])
    try:
        with temp.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
            f.flush()
            os.fsync(f.fileno())
        fsutil.retry_locked(lambda: os.replace(temp, path))
    finally:
        temp.unlink(missing_ok=True)


def _lineage(files, signatures, record, folder):
    """{file now: the record key it continues} for the ZIPs in a folder: a ZIP moved in by this run continues its own
    entry; one at a path the record knew continues that path's; any other continues, by its signature, an entry whose
    ZIP is no longer at its path (moved or renamed within the folder). Ties go in path order."""
    before, current = record.before[folder], record.entries[folder]
    arrived = {file: came for (where, file), came in record.arrived.items() if where == folder}
    claimed = {came for came in arrived.values() if came}  # moved into Subjects/: the arrival continues them
    known = {file: (current.get(file) or before.get(file)) for file in set(before) | set(current)}
    pool = [file for file in sorted(known) if file not in files and file not in claimed]
    found = {}
    for file in sorted(files):
        if file in arrived or file in known:
            found[file] = file
            continue
        match = next((other for other in pool if signatures.get(file) is not None
                      and known[other].get("signature") == signatures[file]), None)
        if match is not None:
            pool.remove(match)
            found[file] = match
    return found, known, arrived


def folder_rows(cfg, state, ids, folder, notes):
    """(rows of the folder's CSV, its new record entries, the paths the record knew that hold no ZIP now)."""
    record = attach(cfg)
    root = cfg.uploads / folder
    present = {path.relative_to(root).as_posix(): path for path in zips_in(root)}
    signatures = {}
    for file, path in present.items():
        try:
            signatures[file] = fsutil.signature(path)
        except OSError:
            pass  # gone meanwhile: listed as it was found
    with record.lock:
        lineage, known, arrived = _lineage(present, signatures, record, folder)
    rows, entries = [], {}
    for file, path in present.items():
        key = lineage.get(file)
        entry = dict(known.get(key) or {}) if key is not None else {}
        if not entry.get("original_folder"):
            original_folder, original_name = first_origin(path, root, cfg, record.existed)
            entry.update(original_folder=original_folder, original_name=original_name, set_aside=record.time,
                         reason=entry.get("reason", ""))
        if key in arrived:
            note_from = arrived[key]  # its file before, when it moved into Subjects/ within the folder
            note = notes.get(note_from, "") if note_from else ""
        else:
            note = notes.get(key, "") if key is not None else ""
            note = note or notes.get(file, "")
        issue = state.data["issues"].get("prepare:" + str(path)) if folder != DUPLICATES else None
        reason = issue.get("reason", "") if issue else entry.get("reason", "")
        subject = subject_of(path, ids)
        entry.update(subject_id=subject, reason=reason, signature=signatures.get(file, entry.get("signature")))
        entries[file] = entry
        rows.append({"subject_id": subject, "file": file, "original_folder": entry["original_folder"],
                     "original_name": entry["original_name"], "set_aside": entry.get("set_aside", ""),
                     "reason": reason, "notes": note})
    rows.sort(key=lambda row: (row["subject_id"], row["file"]))
    gone = [root / file for file in sorted(known) if file not in present]
    return rows, entries, gone


def finish(cfg, state, ids, logger):
    """Each set-aside folder's CSV and the record, from the ZIPs in the folders now: at the end of every prepare run
    that is not a dry run, also when nothing moved. A folder that does not exist gets no CSV. A CSV that cannot be
    read or written is a warning: that folder's CSV and record entries stay as they are, and the next run writes
    them. Returns the paths the record knew that hold no ZIP now, whose folders may be empty."""
    record = attach(cfg)
    gone, listed = [], []
    for folder in FOLDERS:
        root = cfg.uploads / folder
        if not root.is_dir():
            continue
        path = root / CSV_NAMES[folder]
        try:
            notes = read_notes(path)
        except (OSError, ValueError) as e:
            logger.warning("Could not read %s (%s); it is left as it is, notes included, and the next run writes it",
                           path, e if isinstance(e, ValueError) else type(e).__name__)
            continue
        rows, entries, left = folder_rows(cfg, state, ids, folder, notes)
        try:
            write_csv(path, rows)
        except OSError as e:
            logger.warning("Could not write %s (%s; is it open in another program?); the next run writes it", path,
                           type(e).__name__)
            continue
        with record.lock:
            record.entries[folder] = entries
        gone += left
        listed.append(f"{len(rows)} in {folder}")
    try:
        with record.lock:
            if record.existed or any(record.entries.values()):  # a project that never set a ZIP aside gets none
                fsutil.atomic_json(record.path, record.entries)
    except OSError as e:
        logger.warning("Could not write %s (%s); the next run writes it", record.path, type(e).__name__)
    if listed:
        logger.info("Set-aside ZIPs listed in the folders' CSVs: %s", ", ".join(listed))
    return gone
