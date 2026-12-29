"""Preparation: discover, hash, extract and publish session ZIPs."""

from __future__ import annotations

from datetime import datetime
import hashlib
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
import uuid
import zipfile
import zlib

from . import burned_in, classify, config, fsutil, receipts, recovery, reports, roster, setaside
# The folders below DicomUploads, and the set-aside folders' layout by subject (0.20.0), are setaside's.
from .setaside import CORRUPTED, DUPLICATES, HELD, NO_SUBJECT, SUBJECTS, UNKNOWN, UPLOADS


SKIP_EXT = set(".jpg .jpeg .png .gif .bmp .tif .tiff .pdf .txt .xml .html .htm .csv .json .ini .log .dll .exe .ocx .config .manifest .css .js .ico .onnx .lic .profiles .mapping .bin .rlv .rlv_meta .rbv .rbv_meta .local .zip".split())


DICOM_TAGS = ["SOPClassUID", "SOPInstanceUID", "StudyInstanceUID", "SeriesInstanceUID",
    "SeriesNumber", "SeriesDescription", "ProtocolName", "Modality", "Rows", "Columns",
    "BitsAllocated", "SamplesPerPixel", "NumberOfFrames", "InstanceNumber", "StudyDate", "ImageType",
    # 0.32.0: what marks a screenshot, a secondary capture or a scanned document (burned_in.object_reasons).
    "BurnedInAnnotation", "ConversionType"]

DICOMDIR = "1.2.840.10008.1.3.10"  # media directory; always omitted

# Series with at least one object of these classes must convert (Q6, Q19).
MR_IMAGE_SOP_CLASSES = {
    "1.2.840.10008.5.1.4.1.1.4",    # MR Image Storage
    "1.2.840.10008.5.1.4.1.1.4.1",  # Enhanced MR Image Storage
    "1.2.840.10008.5.1.4.1.1.4.3",  # Enhanced MR Color Image Storage
    "1.2.840.10008.5.1.4.1.1.4.4",  # Legacy Converted Enhanced MR Image Storage
}


# A StudyDate this many days or more from the ZIP-name date is held rather than
# only reported; a smaller difference is a date: warning. Set by the user.
DEFAULT_DATE_TOLERANCE = 2  # days; --date-tolerance


def days_apart(header_dates, date):
    """Largest gap in days between the ZIP-name date and a header StudyDate; StudyDates that are not valid YYYYMMDD are skipped."""
    named, gaps = datetime.strptime(date, "%Y%m%d"), [0]
    for value in header_dates:
        if len(value) != 8 or not value.isdigit():
            continue  # strptime would read 202611 as 1 January 2026
        try:
            gaps.append(abs((datetime.strptime(value, "%Y%m%d") - named).days))
        except ValueError:
            pass
    return max(gaps)


def _valid_day(value):
    try:
        return len(value) == 8 and value.isdigit() and bool(datetime.strptime(value, "%Y%m%d"))
    except ValueError:
        return False


# The date texts prepare writes (0.16.0: moved into functions, byte for byte as before), each with the patterns that
# read its gap back: summarize's date_gaps plot reads the gaps from the issues' texts, the only place they are kept.
# Issues are never rewritten, so every wording in the history is read: the too-far hold came in f93ecfb and gained
# its tolerance in 6d41a92; it and the date: note gained their dates in 51fbb10 (all three first released in 0.3.0);
# the unlisted hold gained its dates and nearest listed date in 425269c (first released in 0.5.0). A text no pattern
# reads has no gap (None).

# The date: note of a prepared session whose header StudyDate differs from its ZIP-name date (not blocking).
OLD_DATE_NOTE = "Header dates differ from filename; filename date retained"  # before 51fbb10: no dates, no gap
DATE_NOTE = re.compile(r"^Header StudyDate (.*) differs from the ZIP-name date (\d{8}) for ")


def date_note(header_dates, date, sid):
    return (f"Header StudyDate {', '.join(header_dates)} differs from the ZIP-name date {date} for {sid}; "
            "ZIP-name date retained")


def date_note_gap(text):
    """The largest gap in days between the note's header StudyDates and its ZIP-name date, as days_apart computes
    it; None for the wording before 51fbb10, for a header date that is no valid date only, or for another text."""
    m = DATE_NOTE.match(text or "")
    if not m:
        return None
    dates = [d for d in m[1].split(", ") if _valid_day(d)]
    return days_apart(dates, m[2]) if dates else None


# The hold of a ZIP whose header StudyDate is more than --date-tolerance days from its ZIP-name date. Every wording
# since f93ecfb gives the gap: "DICOM StudyDate is 40 days from the ZIP-name date; ..." before 51fbb10.
TOO_FAR = re.compile(r"^DICOM StudyDate (?:.* )?is (\d+) days from the ZIP-name date")


def too_far_reason(header_dates, gap, date, sid, tolerance, listed):
    return (f"DICOM StudyDate {', '.join(header_dates)} is {gap} days from the ZIP-name date {date} for {sid} (more "
            f"than the {tolerance}-day tolerance); correct the ZIP name, or accept it with --accept-date-mismatch "
            "SUBJECT/SESSION" + listed_note(header_dates, listed, sid))


def too_far_gap(text):
    m = TOO_FAR.match(text or "")
    return int(m[1]) if m else None


# The opening words of the hold of a named ZIP that the reference CSV does not list (unlisted_reason);
# tools/realdata/held_zips_summary.py matches on them.
UNLISTED = "Subject/date absent from reference CSV"
# Its roster note (since 425269c; before, the text was the opening words and what to do, with no gap): the gap to
# the subject's nearest listed date, or why there is none.
UNLISTED_NEAREST = re.compile(r"; nearest listed date for .*: \d{8} \((\d+) days? away\); update the reference CSV")
UNLISTED_NO_DATES = re.compile(r"; no dates listed for .*; update the reference CSV")
UNLISTED_NOT_KNOWN = re.compile(r"; .* is not in the reference CSV; update the reference CSV")


def unlisted_gap(text):
    """(gap, why there is none) of an unlisted hold: (days, '') to the subject's nearest listed date; (None,
    'not_known') when the subject is not in the reference CSV; (None, 'no_dates') when it has no listed date; (None,
    '') for the wording before 425269c or another text."""
    text = text or ""
    m = UNLISTED_NEAREST.search(text)
    if m:
        return int(m[1]), ""
    if UNLISTED_NO_DATES.search(text):
        return None, "no_dates"
    if UNLISTED_NOT_KNOWN.search(text):
        return None, "not_known"
    return None, ""


def _days(a, b):
    return abs((datetime.strptime(a, "%Y%m%d") - datetime.strptime(b, "%Y%m%d")).days)


def listed_note(header_dates, listed, sid):
    """'; 20261108 is listed for S001' (or 'is not listed') for each header StudyDate; '' without the subject's
    listed dates. Tells a reviewer of a date-mismatch hold whether to rename the ZIP or accept the mismatch."""
    if listed is None or not header_dates:
        return ""
    return "; " + ", ".join(f"{d} is {'' if d in listed else 'not '}listed for {sid}" for d in header_dates)


def unlisted_reason(sid, date, header_dates, listed, known):
    """The hold of a named ZIP whose subject or ZIP-name date the reference CSV does not list, with the DICOM
    StudyDate beside the name's date (owner request, 2026-12-04): either may be the mistake.

    header_dates: the StudyDates of the ZIP's header sample (naming.zip_facts); listed: the subject's dates in
    the reference CSV; known: whether the subject is in it. The nearest listed date is the one nearest the
    ZIP-name date.
    """
    if not header_dates:
        dicom = "no StudyDate in the headers"
    else:
        dicom = f"DICOM StudyDate{'s' * (len(header_dates) > 1)} " + ", ".join(
            d + (f" ({'' if d in listed else 'not '}listed for {sid})" if known else "") for d in header_dates)
    if not known:
        roster_note = f"{sid} is not in the reference CSV"
    elif not listed:
        roster_note = f"no dates listed for {sid}"
    else:
        nearest = min(listed, key=lambda d: (_days(d, date), d))
        gap = _days(nearest, date)
        roster_note = f"nearest listed date for {sid}: {nearest} ({gap} day{'s' * (gap != 1)} away)"
    return (f"{UNLISTED}: ZIP-name date {date}; {dicom}; {roster_note}; update the reference CSV, rename the ZIP, "
            "or use --allow-unlisted-dates for known IDs")
AUDIT_HOLD = "Accepted canonical ZIP changed (found by --audit); the prepared session and its outputs are unchanged"
ENCRYPTED = "Encrypted ZIP; upload an unencrypted export"
UNSUPPORTED = ("The ZIP uses a compression method that cannot be read (NotImplementedError); re-export it with "
               "standard compression")

# Where move_aside leaves a named ZIP whose name is taken in its subject folder, and the clash reason's opening words.
CLASH = "stays (a ZIP with this name already waits in "
# A damaged ZIP leaves Uploads for CORRUPTED_FILE only once unchanged this long: a younger one may still be copying.
QUIET_SECONDS = 3600


class HoldError(ValueError):
    """The ZIP is held for review: nothing is published and no session entry changes."""


class ZipChanged(HoldError):
    """An accepted canonical ZIP's bytes changed (Q3). Its issue clears only once the bytes match again."""


class ZipDamaged(HoldError):
    """The ZIP itself cannot be read: cut short by a transfer, or damaged.

    Only the exception's type name is kept: zipfile's messages name members, and member paths can carry
    patient names (P8).
    """
    def __init__(self, kind):
        super().__init__(f"Cut short or damaged ZIP ({kind})")
        self.kind = kind


class Encrypted(HoldError):
    """A member preparation would read is encrypted (found from its flag bit, not from an error message)."""


def damage(error):
    """The ZipDamaged hold for an error raised by the ZIP layer (BadZipFile, zlib.error, EOFError, RuntimeError)."""
    return ZipDamaged("zlib.error" if isinstance(error, zlib.error) else type(error).__name__)


def skipped_member(member):
    """Viewer and other non-image members that preparation never opens."""
    parts = member.filename.replace("\\", "/").split("/")
    return "ddv" in [p.lower() for p in parts] or Path(member.filename).suffix.lower() in SKIP_EXT


def refuse_encrypted(archive):
    """Hold a ZIP in which a member preparation would open is encrypted (flag bit 0, APPNOTE 4.4.4).

    Encrypted viewer files alone do not count: they are never opened.
    """
    if any(m.flag_bits & 0x1 for m in archive.infolist() if not m.is_dir() and not skipped_member(m)):
        raise Encrypted(ENCRYPTED)


def hold_issue(issue_key, sid, label, error, path, reason=None, signature=None):
    """The prepare: issue for an error, with reason (default: the error's text).

    A changed-ZIP hold is marked so that plain runs check it by hash. A damaged ZIP keeps its error type and
    any other hold its own text, so that a later run that does not read the ZIP again can still word the
    issue for wherever the ZIP is then (the reason column can carry notes about its place).
    """
    issue = reports.problem(issue_key, "prepare", sid, label, str(error) if reason is None else reason, path)
    if isinstance(error, ZipChanged):
        issue["zip_changed"] = True
    if isinstance(error, ZipDamaged):
        issue["zip_damaged"] = error.kind
        if error.kind == "BadZipFile" and signature is not None:
            issue["zip_damaged_signature"] = signature
    elif isinstance(error, HoldError):
        issue["held_reason"] = str(error)
    return issue


def held_error(issue):
    """The hold an open issue records, for a ZIP held at an earlier run that is not read again."""
    if issue.get("zip_damaged"):
        return ZipDamaged(issue["zip_damaged"])
    if issue.get("zip_changed"):
        return ZipChanged(issue.get("reason", ""))
    # Issues written before 0.4.0 have no held_reason, and one of their reasons said where the ZIP was.
    return HoldError(issue.get("held_reason") or issue.get("reason", "").replace("; ZIP retained in Uploads. Use",
                                                                                 "; use"))


def upload_root(path, cfg):
    """(name, folder) of the folder below DicomUploads that path is in: Uploads, HELD_FOR_REVIEW or
    CORRUPTED_FILE; None anywhere else, such as SubjectsSorted."""
    for name in (UPLOADS, HELD, CORRUPTED):
        root = cfg.uploads / name
        if Path(path).is_relative_to(root):
            return name, root
    return None


def hold_folder(error):
    """The folder a held ZIP is set aside in: CORRUPTED_FILE for a damaged ZIP, HELD_FOR_REVIEW for every other
    hold, and None for a changed canonical ZIP and for errors that are not holds (they stay where they are)."""
    if isinstance(error, ZipChanged) or not isinstance(error, HoldError):
        return None
    return CORRUPTED if isinstance(error, ZipDamaged) else HELD


def quiet(path):
    """True when the file has not changed for QUIET_SECONDS.

    On POSIX the newer of mtime and ctime counts: a copy tool can set mtime back, but not ctime.
    """
    try:
        info = os.stat(path)
    except OSError:
        return False
    changed = info.st_mtime if os.name == "nt" else max(info.st_mtime, info.st_ctime)
    return time.time() - changed >= QUIET_SECONDS


def move_aside(source, folder, cfg, fingerprint, dry_run=False, ids=frozenset(), reason=""):
    """Move a ZIP into DicomUploads/folder/Subjects/<subject>/: the move all three kinds of setting aside share.

    Until 0.20.0 the ZIP kept its path below the folder it was in (Uploads/a/b.zip became FOLDER/a/b.zip); from
    0.20.0 every set-aside ZIP waits in its subject's folder (owner request, 2026-12-14). The subject is
    setaside.subject_of's: the ID in the ZIP's name; for an unnamed ZIP, its folder's name when the reference CSV
    lists that ID (ids); otherwise UNKNOWN_SUBJECT, where an unnamed ZIP waits in a folder with its folder's name
    (setaside.waiting_folder: Uploads/b/S003/a.zip becomes Subjects/UNKNOWN_SUBJECT/S003/a.zip, which naming reads
    as S003's once the reference CSV lists it). An unnamed ZIP whose name is taken there gets ' (2)' and so on; a
    named one stays where it is, apart from a copy in DUPLICATES, which takes ' (2)' too (setaside.keeps_name). Only
    ZIPs in Uploads, HELD_FOR_REVIEW or CORRUPTED_FILE move, never a link, and
    nothing ever overwrites a file. A ZIP already in the folder stays: anywhere below Subjects/ (the owner may have put
    it there), and outside it until the next run's move_into_subjects. The move is recorded for the folder's CSV first
    (reason: its reason column, setaside.record_move), then made by one rename on the filesystem of DicomUploads,
    checked like move_archive; a dry run records and moves nothing. Returns (the ZIP's path afterwards, where:
    '-> FOLDER/Subjects/<subject>' when it moved or would move, or 'stays ...'; '-> FOLDER/Subjects/UNKNOWN_SUBJECT'
    also for a ZIP in a folder below UNKNOWN_SUBJECT/).
    """
    found = upload_root(source, cfg)
    if found is None or source.is_symlink():
        return source, "stays"
    subject = setaside.subject_of(source, ids)
    target = cfg.uploads / folder / SUBJECTS / setaside.waiting_folder(source, ids, cfg, folder)
    here = f"{folder}/{SUBJECTS}/{subject}"
    keep = setaside.keeps_name(source.name, folder)
    if found[0] == folder:
        if keep and not setaside.in_subjects(source, found[1]) and os.path.lexists(target / source.name):
            return source, f"{CLASH}{here})"  # move_into_subjects leaves it outside Subjects/ too
        return source, f"stays in {folder}"
    # In a dry run of prepare (not record_duplicate's check), each name found is reserved, as the move would take it.
    reserved = setaside.attach(cfg).reserved if getattr(cfg, "dry_run", False) else None
    name = setaside.free_name(target, source.name, keep, reserved)
    if name is None:
        return source, f"{CLASH}{here})"
    if dry_run:
        return source, f"-> {here}"
    destination = target / name
    try:
        fsutil.owned(source, cfg.uploads)
        fsutil.owned(destination, cfg.uploads / folder)
        if fsutil.signature(source) != fingerprint:
            return source, "stays (it changed while being checked; checked again at the next run)"
        setaside.record_move(cfg, source, destination, folder, subject, reason, fingerprint)
        destination.parent.mkdir(parents=True, exist_ok=True)
        # The folders share the filesystem of Uploads: a failed rename is never replaced by a copy.
        fsutil.retry_locked(lambda: source.rename(destination))
    except (OSError, ValueError) as e:
        return source, f"stays (could not move it to {folder}: {type(e).__name__}; the next run tries again)"
    return destination, f"-> {here}"


def waits_without_subject(path, where, cfg):
    """True when a ZIP is set aside in, or already waits in, a folder's Subjects/UNKNOWN_SUBJECT/ or a folder directly
    below it (UNKNOWN_SUBJECT/<its upload folder's name>/, setaside.waiting_folder)."""
    if where.startswith("-> "):
        return where.endswith(f"/{SUBJECTS}/{UNKNOWN}")
    found = setaside.place(path, cfg)
    parent = Path(path).parent
    return found is not None and found[1] / SUBJECTS / UNKNOWN in (parent, parent.parent)


def set_aside(source, error, cfg, fingerprint, label="", dry_run=False, ids=frozenset()):
    """Set a held ZIP aside in HELD_FOR_REVIEW or CORRUPTED_FILE (owner request, 2026-12-03), by move_aside.

    A damaged ZIP leaves Uploads only once quiet. An unnamed ZIP held for another reason that waits in
    Subjects/UNKNOWN_SUBJECT/ or a folder directly below it has the reason NO_SUBJECT, which says what to do, while
    its folder's name is no listed ID; once the reference CSV lists it, the ZIP keeps its own hold (an unlisted date,
    say) where it waits. ids: the reference CSV's subject IDs, which place an unnamed ZIP. Returns (the ZIP's path
    afterwards, the issue reason, where it went: '-> FOLDER/Subjects/<subject>' when it moved, or 'stays ...').
    """
    source = Path(source)
    folder, found = hold_folder(error), upload_root(source, cfg)
    reason = str(error)
    if isinstance(error, ZipDamaged):
        if found is None:
            reason = f"Cut short or damaged ZIP ({error.kind}); replace it with a fresh copy"
        elif found[0] == UPLOADS and not quiet(source):
            return source, (f"Damaged or still-copying ZIP ({error.kind}); checked again at the next run, and moved "
                            f"to {CORRUPTED} once unchanged for an hour"), "stays (still copying?)"
        else:
            reason = (f"Cut short or damaged ZIP ({error.kind}); get a fresh copy into Uploads, and delete this one "
                      "once the fresh copy is prepared"
                      + (" (its session is not converted while this copy waits)" if label else ""))
    if folder is None:
        return source, reason, "stays"
    path, where = move_aside(source, folder, cfg, fingerprint, dry_run, ids, reason)
    if where.startswith(CLASH):
        waits = where[len(CLASH):-1]  # FOLDER/Subjects/<subject>
        reason = f"{reason}; a ZIP with this name already waits in {waits}; compare the two and delete one"
    elif (not isinstance(error, ZipDamaged) and setaside.named(source.name) is None
          and waits_without_subject(path, where, cfg) and setaside.subject_of(path, ids) == UNKNOWN):
        reason = NO_SUBJECT
    return path, reason, where


def record_duplicate(cfg, state, source, entry, moves, event=None):
    """Set a copy of a prepared session aside in DUPLICATES (0.8.0), with no issue; returns (path, where).

    entry: the ZIP's sources entry (its cached one, or the one the worker's event would record), whose signature
    the move checks. event: the worker's event, which this saves; None for a duplicate found in the cache.

    The state forgets the ZIP first, then the ZIP moves. A run killed in between leaves the ZIP where it was with
    no cache entry, and the next run reads it once more and moves it; a run killed after the move leaves nothing
    in the state that names either path. A ZIP that stays (a name clash, SubjectsSorted, a failed move) keeps its
    entry, so later runs find it cached and try again without reading it.
    """
    source = Path(source)
    path, where = move_aside(source, DUPLICATES, cfg, entry["signature"], dry_run=True)
    if cfg.dry_run or not setaside.moves_to(where, DUPLICATES):
        if event is not None and not cfg.dry_run:
            state.checkpoint(event)
        return path, where
    forget = {k: v for k, v in (event or {}).items() if k != "source"}
    forget["drop_sources"] = [str(source)]
    forget["clear_issues"] = list(dict.fromkeys(forget.get("clear_issues", []) + ["prepare:" + str(source)]))
    state.checkpoint(forget)
    # duplicates.csv's reason: the session it copies, and how (0.20.0: the sources entry keeps duplicate_of).
    reason = setaside.duplicate_reason(entry.get("key", ""), (event or entry).get("duplicate_of"))
    path, where = move_aside(source, DUPLICATES, cfg, entry["signature"], reason=reason)
    if path == source:
        state.checkpoint({"sources": [entry]})  # it stays: keep it cached
    else:
        moves.append((source, path))
    return path, where


def duplicate_note(cfg, source, path, where):
    """Where a duplicate went, or why it stays, for its log line."""
    if path != source:
        return f"moved to {Path(path).relative_to(cfg.uploads).as_posix()} (delete it)"
    if where.startswith("stays (a ZIP with this name"):
        return f"{where}: both are copies of the session; delete one"
    return where if where.startswith("stays (") else "skipped"  # in SubjectsSorted it stays, as before 0.8.0


def moved_state(state, old, new):
    """State event fields that move a set-aside ZIP's issue and cached sources entry to its new path."""
    event = {"clear_issues": ["prepare:" + str(old)], "drop_sources": [str(old)]}
    cached = state.data["sources"].get(str(old))
    if cached:
        event["sources"] = [dict(cached, path=str(new))]
    return event


def record_hold(cfg, state, logger, source, error, sid, label, fingerprint, moves, ids=frozenset()):
    """A hold found by the coordinator (naming or planning): set the ZIP aside (not in a dry run) and record
    its issue at the path it has afterwards; returns (path, reason, where). ids: the reference CSV's subject IDs.

    The rename comes first and the state event right after it. A run killed in between leaves the issue at the
    old path: the next run finds the ZIP at its new path, checks it again there (no cache entry matches that
    path), and the stale-issue cleanup at the end of planning clears the old issue.
    """
    path, reason, where = set_aside(source, error, cfg, fingerprint, label, cfg.dry_run, ids)
    if reason == NO_SUBJECT:
        error = HoldError(NO_SUBJECT)  # its category too: an unnamed ZIP with no subject folder
    if where.startswith("stays (could not"):
        logger.warning("Held %s %s", source, where)
    if cfg.dry_run:
        return path, reason, where
    issue = hold_issue("prepare:" + str(path), sid, label, error, path, reason, fingerprint)
    if path != source:
        moves.append((source, path))
        logger.info("MOVED %s -> %s", source.relative_to(cfg.uploads).as_posix(),
                    path.relative_to(cfg.uploads).as_posix())
        state.checkpoint(dict(moved_state(state, source, path), issues=[issue]))
    elif state.data["issues"].get(issue["key"]) != issue:
        state.checkpoint({"issues": [issue]})
    return path, reason, where


def move_into_subjects(cfg, state, facts, ids, logger, stop=None):
    """Move every ZIP that waits in HELD_FOR_REVIEW, CORRUPTED_FILE or DUPLICATES outside Subjects/ into
    Subjects/<subject>/ (0.20.0): the layout versions before 0.20.0 left, which mirrored the path below Uploads/, and a
    ZIP put there by hand. It runs before the naming step and opens no ZIP.

    Each ZIP moves as move_aside moves one: to setaside.waiting_folder's folder (an unnamed ZIP in a folder that is no
    listed ID, HELD_FOR_REVIEW/b/S003/a.zip in that layout, to UNKNOWN_SUBJECT/S003/), an unnamed ZIP whose name is
    taken there with ' (2)' and so on, recorded for the folder's CSV first, then one rename, never over a file. A
    named ZIP whose name is taken stays where it is (planning gives its hold the clash reason), apart from a copy in
    DUPLICATES, which takes ' (2)' too (setaside.keeps_name). In HELD_FOR_REVIEW and CORRUPTED_FILE,
    the state's issue and cached sources entry follow the ZIP (moved_state), and so do its cached header facts, as for
    any set-aside move; a run killed before that event leaves them at the old path, and the next run checks the ZIP
    again at its new one, as after record_hold. DUPLICATES/ has none: nothing ever reads it. A dry run moves and
    records nothing. Returns ({folder: [moved (or would move), stays]}, [(old path, new path)]).
    """
    record = setaside.attach(cfg)
    counts, moves, failed = {}, [], 0
    for folder in setaside.FOLDERS:
        root = cfg.uploads / folder
        counts[folder] = [0, 0]
        for source in setaside.zips_in(root, outside_only=True) if root.is_dir() else []:
            if stop is not None and stop.is_set():
                return counts, moves
            subject = setaside.subject_of(source, ids)
            target = root / SUBJECTS / setaside.waiting_folder(source, ids, cfg, folder)
            name = setaside.free_name(target, source.name, setaside.keeps_name(source.name, folder),
                                      record.reserved if cfg.dry_run else None)
            if name is None:
                counts[folder][1] += 1
                continue
            if cfg.dry_run:
                counts[folder][0] += 1
                continue
            destination = target / name
            issue = state.data["issues"].get("prepare:" + str(source)) if folder != DUPLICATES else None
            if issue:
                reason = issue.get("reason", "")
            else:
                reason = setaside.old_duplicate_reason(source) if folder == DUPLICATES and not record.existed else ""
            try:
                fingerprint = fsutil.signature(source)
                fsutil.owned(source, root)
                fsutil.owned(destination, root)
                setaside.record_move(cfg, source, destination, folder, subject, reason, fingerprint)
                destination.parent.mkdir(parents=True, exist_ok=True)
                fsutil.retry_locked(lambda: source.rename(destination))
            except (OSError, ValueError):
                failed += 1  # moved in at the next run
                continue
            counts[folder][0] += 1
            moves.append((source, destination))
            if folder != DUPLICATES:
                event = moved_state(state, source, destination)
                if issue:
                    event["issues"] = [dict(issue, key="prepare:" + str(destination), path=str(destination))]
                if issue or "sources" in event:
                    state.checkpoint(event)
                facts.move(source, destination)
    if not cfg.dry_run:  # counts only: the folders' CSVs say which ZIPs
        for folder, (moved, stays) in counts.items():
            if moved or stays:
                logger.info("Moved %s ZIP%s waiting in %s outside %s/ into %s/<ID>/%s", moved,
                            "" if moved == 1 else "s", folder, SUBJECTS, SUBJECTS,
                            f"; {stays} stay{'s' if stays == 1 else ''} outside it: a ZIP with the same name already "
                            "waits in the subject folder" if stays else "")
        if failed:
            logger.warning("Could not move %s ZIP%s into %s/ in the set-aside folders; the next run tries again",
                           failed, "" if failed == 1 else "s", SUBJECTS)
    return counts, moves


def discover(cfg):
    """ZIP paths under SubjectsSorted (accepted, canonical), Uploads (incoming), then HELD_FOR_REVIEW and
    CORRUPTED_FILE (held; checked again every run like incoming ZIPs, after them). Never DUPLICATES: a ZIP there
    is never read again."""
    result = []
    for root in (cfg.uploads / "SubjectsSorted", cfg.uploads / UPLOADS, cfg.uploads / HELD, cfg.uploads / CORRUPTED):
        for folder, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (Path(folder) / d).is_symlink())
            for name in sorted(files):
                if name.lower().endswith(".zip"):
                    result.append(Path(folder) / name)
    return result


def check_free_space(source, stage_root, dicom_root):
    """Refuse to extract a ZIP that would not fit with a reserve to spare (Q15).

    The reserve is the smaller of 5% of the filesystem or 50 GiB. The DICOM
    root is checked too when it is on a different filesystem.
    """
    with zipfile.ZipFile(source) as archive:
        needed = sum(member.file_size for member in archive.infolist() if not member.is_dir())
    roots = [Path(stage_root)]
    if os.stat(dicom_root).st_dev != os.stat(stage_root).st_dev:
        roots.append(Path(dicom_root))
    for root in roots:
        usage = shutil.disk_usage(root)
        reserve = min(usage.total * 5 // 100, 50 * 1024 ** 3)
        if needed + reserve > usage.free:
            raise ValueError(f"Not enough free space on {root}: the ZIP needs {needed} bytes plus a reserve of "
                             f"{reserve} bytes; {usage.free} bytes are free")


def series_key(uid):
    """A SeriesInstanceUID as the reports and the state keep it: a hash prefix."""
    return hashlib.sha256(str(uid).encode()).hexdigest()[:20]


def extract_archive(source, stage, stop=None, accept_multi_study=False):
    """Stream only DICOM objects, including extensionless objects; verify CRCs.

    Original member paths are never used as destination paths (ZIP traversal
    and duplicate-member overwrites cannot escape the staging directory).
    Byte-identical repeats of an object are stored once; a repeat with other
    bytes, or more than one study without acceptance, holds the ZIP (Q20).
    Since 0.32.0 each series row lists why its images may hold text in their
    pixels ("burned_in": burned_in.REASONS, empty for an ordinary scan), from
    the headers read here; no pixel is read.
    """
    import pydicom
    dicom_dir = stage / "dicom"
    dicom_dir.mkdir(parents=True)
    files, series, study_keys, dates, seen = [], {}, set(), set(), {}
    skipped, pixel_bytes, repeated = 0, 0, 0
    with zipfile.ZipFile(source) as archive:
        refuse_encrypted(archive)
        members = archive.infolist()
        for number, member in enumerate(members, 1):
            if stop is not None and stop.is_set():
                raise InterruptedError("Preparation interrupted")
            if member.is_dir():
                continue
            if skipped_member(member):
                skipped += 1
                continue
            # Where a refused object is, without its name: member paths can carry patient names (P8).
            where = f"member {number:,} of {len(members):,}, {member.file_size:,} bytes"
            with archive.open(member) as f:
                head = f.read(132)
                magic = head[128:132] == b"DICM"
                named = Path(member.filename).suffix.lower() == ".dcm"
                if not magic and head[:2] not in (b"\x02\x00", b"\x08\x00", b"\x00\x02", b"\x00\x08"):
                    # Without the mark, a DICOM object starts with group 0002 or 0008 (either byte
                    # order). Parsing other bytes is pointless, and slow for zeros (SB-22).
                    if named:
                        raise ValueError(f"Unreadable DICOM header in archive ({where})")
                    skipped += 1
                    continue
                f.seek(0)
                try:
                    ds = pydicom.dcmread(f, force=not magic, stop_before_pixels=True, specific_tags=DICOM_TAGS)
                except (zipfile.BadZipFile, zlib.error):
                    raise  # only the ZIP layer raises these: the ZIP is damaged, not the object
                except Exception as e:
                    if magic or named:
                        raise ValueError(f"Unreadable DICOM header in archive ({where})") from e
                    skipped += 1
                    continue
                meta = getattr(ds, "file_meta", None) or {}
                media_class = str(meta.get("MediaStorageSOPClassUID", ""))
                if DICOMDIR in (str(ds.get("SOPClassUID", "")), media_class):
                    skipped += 1
                    continue
                if not ds.get("SOPClassUID"):
                    # Left out like other non-image files, unless it looks like an object cut off inside
                    # its header: a DICM file without a complete file meta group, or an MR image class in
                    # the file meta with no SOP Class UID in the data set (SB-18, SB-26).
                    if magic and (not media_class or not meta.get("TransferSyntaxUID")
                                  or media_class in MR_IMAGE_SOP_CLASSES):
                        raise ValueError(f"Unreadable DICOM header in archive ({where})")
                    skipped += 1
                    continue
                if not (ds.get("SeriesInstanceUID") or ds.get("Modality")):
                    skipped += 1
                    continue
                if str(ds.SOPClassUID) in MR_IMAGE_SOP_CLASSES and not (ds.get("Rows") and ds.get("Columns")):
                    raise ValueError(f"Unreadable DICOM header in archive: an image object without Rows or "
                                     f"Columns ({where})")
                sop_uid = str(ds.get("SOPInstanceUID", ""))
                if not sop_uid:
                    raise ValueError(f"DICOM object missing SOPInstanceUID ({where})")
                filename = f"{len(files)+1:08d}.dcm"
                dest = dicom_dir / filename
                f.seek(0)
                digest, size = hashlib.sha256(), 0
                with dest.open("wb") as out:
                    for block in iter(lambda: f.read(1024 * 1024), b""):
                        if stop is not None and stop.is_set():
                            raise InterruptedError("Preparation interrupted")
                        digest.update(block)
                        size += len(block)
                        out.write(block)
                fingerprint = (digest.hexdigest(), size)
                if sop_uid in seen:
                    if seen[sop_uid] != fingerprint:
                        raise HoldError("Two objects share a SOP Instance UID but have different bytes; "
                                        "split the ZIP or upload a corrected export as a new _N session")
                    # Names come from the inventory length, so numbering stays continuous.
                    dest.unlink()
                    repeated += 1
                    continue
                seen[sop_uid] = fingerprint
                files.append({"name": "dicom/" + filename, "size": size, "sha256": fingerprint[0]})
                try:
                    expected_pixels = int(ds.get("Rows", 0)) * int(ds.get("Columns", 0)) * int(ds.get("SamplesPerPixel", 1)) * int(ds.get("BitsAllocated", 16)) // 8 * int(ds.get("NumberOfFrames", 1))
                    syntax = getattr(ds.file_meta, "TransferSyntaxUID", None)
                    # A private or unknown transfer syntax (GE's 1.2.840.113619.5.2) says nothing about compression,
                    # and pydicom raises a ValueError when asked (0.29.3).
                    if syntax and syntax.is_transfer_syntax and not syntax.is_compressed and not syntax.is_deflated and size < expected_pixels:
                        raise ValueError(f"Uncompressed DICOM is smaller than its declared pixel dimensions ({where})")
                except (AttributeError, TypeError):
                    expected_pixels = 0
                uid = str(ds.get("SeriesInstanceUID", ""))
                if not uid:
                    raise ValueError(f"DICOM object missing SeriesInstanceUID ({where})")
                key = series_key(uid)
                row = series.setdefault(key, {"series_key": key, "series_number": str(ds.get("SeriesNumber", "")),
                    "scan_type": classify.classify(str(ds.get("SeriesDescription", "")), str(ds.get("ProtocolName", "")),
                                                   ds.get("ImageType")),
                    "instances": 0, "sop_classes": set(), "burned_in": set()})
                row["instances"] += 1
                row["sop_classes"].add(str(ds.SOPClassUID))
                row["burned_in"] |= burned_in.object_reasons(
                    str(ds.SOPClassUID), ds.get("BurnedInAnnotation"), ds.get("ImageType"), ds.get("ConversionType"),
                    ds.get("Modality"))
                if ds.get("StudyInstanceUID"):
                    study_keys.add(hashlib.sha256(str(ds.StudyInstanceUID).encode()).hexdigest())
                if ds.get("StudyDate"):
                    dates.add(str(ds.StudyDate))
                try:
                    pixel_bytes += expected_pixels
                except (ValueError, TypeError):
                    pass
    if not files:
        raise ValueError("No DICOM objects found in archive")
    if len(study_keys) > 1 and not accept_multi_study:
        raise HoldError(f"The ZIP holds {len(study_keys)} studies; split it into separate _N sessions, "
                        "or accept it with --accept-multi-study SUBJECT/SESSION")
    for row in series.values():
        row["sop_classes"] = sorted(row["sop_classes"])
        row["required"] = any(sop_class in MR_IMAGE_SOP_CLASSES for sop_class in row["sop_classes"])
        row["burned_in"] = burned_in.ordered(row["burned_in"])
    content = hashlib.sha256("\n".join(sorted(f"{r['sha256']}:{r['size']}" for r in files)).encode()).hexdigest()
    return {"files": files, "series": list(series.values()), "n_dicom": len(files), "n_series": len(series),
            "content_sha256": content, "dicom_bytes": sum(x["size"] for x in files),
            "pixel_bytes": pixel_bytes, "skipped_files": skipped, "study_count": len(study_keys),
            "study_keys": sorted(study_keys), "header_dates": sorted(dates), "repeated_identical": repeated}


def burned_in_note(inventory):
    """What a prepared session's note says about its marked series (0.32.0): a count only, or nothing."""
    marked = sum(bool(row.get("burned_in")) for row in inventory["series"])
    if not marked:
        return ""
    kinds = ("a screenshot, secondary capture or scanned document" if marked == 1
             else "screenshots, secondary captures or scanned documents")
    return f"; {marked} series marked as {kinds} (may hold burned-in text; never exported)"


def move_archive(source, destination, cfg, fingerprint):
    """Move an accepted ZIP to its canonical path; return whether it moved (False when already there)."""
    if source == destination:
        return False
    fsutil.owned(source, cfg.uploads)
    fsutil.owned(destination, cfg.uploads / "SubjectsSorted")
    if fsutil.signature(source) != fingerprint:
        raise ValueError("Upload changed while being processed; retry after transfer completes")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError("Canonical ZIP already exists; refusing to overwrite it")
    # Both locations are inside DicomUploads. Refuse cross-device moves rather
    # than silently copying/deleting sources on a differently mounted filesystem.
    fsutil.retry_locked(lambda: source.rename(destination))
    return True


def _plain_folder(path):
    """A real folder: not a link, and on Windows not a junction or another reparse point (fsutil.plain_folder)."""
    return fsutil.plain_folder(path)


def _remove_empty(folder):
    """Delete the empty folders in folder, deepest first, then folder itself if it is left empty; return the count."""
    if not _plain_folder(folder):
        return 0
    try:
        with os.scandir(folder) as entries:
            names = [entry.path for entry in entries if not entry.name.startswith(".")]
    except OSError:
        return 0
    removed = sum(_remove_empty(name) for name in names)  # files and links count 0
    try:
        # rmdir deletes only an empty folder: anything that arrived meanwhile keeps it.
        fsutil.retry_locked(lambda: os.rmdir(folder))
    except OSError:
        return removed  # not empty, held open, or already gone
    return removed + 1


def emptied_top(path, cfg):
    """(folder name, the folder to clean up) once a ZIP has left path: its top-level folder below Uploads/, or below
    a set-aside folder outside Subjects/ (the layout before 0.20.0), or its subject folder below Subjects/, which for
    a ZIP in a folder below UNKNOWN_SUBJECT/ is that folder (UNKNOWN_SUBJECT/S003/); None for a ZIP straight in one of
    these, which leaves no folder behind."""
    path = Path(path)
    for name in (UPLOADS,) + setaside.FOLDERS:
        root = cfg.uploads / name
        if path.is_relative_to(root):
            parts = path.relative_to(root).parts
            if name != UPLOADS and len(parts) > 1 and parts[0] == SUBJECTS:
                root, parts = root / SUBJECTS, parts[1:]
                if len(parts) > 2 and parts[0] == UNKNOWN:
                    root, parts = root / UNKNOWN, parts[1:]
            return (name, root / parts[0]) if len(parts) > 1 else None
    return None


def remove_emptied_folders(cfg, moved, logger):
    """Delete the folders that ZIPs leaving them left empty (owner requests, 2026-11-24, 2026-12-03 and 2026-12-14).

    moved: the paths ZIPs left, in Uploads, HELD_FOR_REVIEW, CORRUPTED_FILE or DUPLICATES: those this run moved (to
    SubjectsSorted, set aside, or into Subjects/), and those the set-aside record knew that hold no ZIP now (prepared
    after a fix, or moved or deleted by the owner). In each folder emptied_top gives, every empty folder is deleted,
    deepest first, then that folder itself if nothing is left. A folder holding any file (a held ZIP, desktop.ini,
    notes) stays, as do hidden folders, links, the four folders themselves and their Subjects/. A folder below
    Subjects/UNKNOWN_SUBJECT/ that goes takes UNKNOWN_SUBJECT/ with it once that is empty. In the set-aside folders the
    log gives counts only: one line per folder, and one for the folders that stay for other files.
    """
    tops = {}
    for path in moved:
        found = emptied_top(path, cfg)
        if found:
            tops[found[1]] = found[0]
    removed_in, kept, unknown = dict.fromkeys(setaside.FOLDERS, 0), 0, {}
    for top, name in sorted(tops.items()):
        removed = _remove_empty(top)
        if name != UPLOADS:
            removed_in[name] += removed
            kept += _plain_folder(top) and not setaside.zips_in(top)
            if top.parent == cfg.uploads / name / SUBJECTS / UNKNOWN:
                unknown[top.parent] = name
        elif removed:
            logger.info("Removed %s empty folder%s left in %s after ZIPs moved out of it",
                        removed, "" if removed == 1 else "s", top)
    for folder, name in sorted(unknown.items()):
        try:
            if _plain_folder(folder):
                fsutil.retry_locked(lambda: os.rmdir(folder))  # only an empty one: anything left keeps it
                removed_in[name] += 1
        except OSError:
            pass
    for name, removed in removed_in.items():
        if removed:
            logger.info("Removed %s empty folder%s in %s after ZIPs left them", removed, "" if removed == 1 else "s",
                        cfg.uploads / name)
    if kept:
        logger.info("%s folder%s in the set-aside folders hold%s no ZIP but other files, so %s: delete %s by hand "
                    "when not needed", kept, "" if kept == 1 else "s", "s" if kept == 1 else "",
                    "it stays" if kept == 1 else "they stay", "it" if kept == 1 else "them")


def prepare_one(candidate, previous, cfg, stop=None):
    """Prepare one ZIP. candidate: (path, subject, ZIP-name date, label, file signature[, the subject's listed
    dates, for the date-mismatch reason])."""
    source, sid, date, label, fingerprint = candidate[:5]
    listed = candidate[5] if len(candidate) > 5 else None
    key, issue_key = f"{sid}/{label}", "prepare:" + str(source)
    active_source = source
    stage = Path(tempfile.mkdtemp(prefix="prepare_", dir=cfg.work))
    # mkdtemp's folder is its owner's only (0700), and a rename keeps the mode: what is published is a folder made
    # inside it with the ordinary umask, as convert does (0.29.4).
    built = stage / "session"
    event = {"key": key, "clear_issues": [issue_key], "issues": [], "outcome": "prepared"}
    try:
        digest = fsutil.sha256(source, stop)
        if fsutil.signature(source) != fingerprint:
            raise ValueError("Upload changed during hashing; wait for transfer completion")
        destination = cfg.dicoms / "Subjects" / sid / label
        canonical = cfg.uploads / "SubjectsSorted" / sid / f"{sid}_{label}.zip"
        if canonical == source:
            # On Windows the same file can be spelled with other letter cases (S001_20260725.ZIP, or a
            # folder s001). Record the spelling discovery lists, so later runs find the ZIP cached.
            canonical = source
        valid_previous = (previous and previous.get("status") == "ready"
                          and previous.get("extraction", {}).get("root") == str(destination)
                          and receipts.fast_valid(previous["extraction"], "extract", cfg.audit))
        # As paths: on Windows a canonical ZIP renamed in letter case is still the same file.
        is_canonical = bool(previous) and bool(previous.get("archive")) and source == Path(previous["archive"])
        found, recorded = receipts.receipt_id(destination), (previous or {}).get("extraction", {}).get("receipt_id")
        if is_canonical and digest != previous.get("archive_sha256"):
            # Q3: an accepted canonical ZIP is immutable.
            raise ZipChanged("Accepted canonical ZIP changed; the prepared session and its outputs are unchanged. "
                            "Restore the original ZIP, or upload the new export as a new _N session")
        if is_canonical and valid_previous and not cfg.force_reextract:
            # The same bytes with a new size or mtime (for example restored from a backup).
            event.update(outcome="refresh", session=dict(previous, archive=str(source), archive_signature=fingerprint),
                         note="canonical ZIP unchanged; its new file signature is recorded")
        elif found is not None and found != recorded and not cfg.force_reextract:
            # A published extraction that state does not record (Q12 adoption rule, D6).
            if not receipts.adoptable(destination, "extract", digest, cfg.audit):
                raise HoldError("The extraction on disk does not match this ZIP and was left untouched")
            if move_archive(source, canonical, cfg, fingerprint):
                event["moved_from"] = str(source)  # its emptied folders are deleted after the run
            active_source = canonical
            inventory = fsutil.read_json(destination / receipts.INVENTORY)
            event.update(outcome="adopted", note="published extraction adopted after checking every listed file",
                         session=receipts.prepared_entry(sid, date, label, canonical, digest, inventory, destination,
                                                         previous.get("conversion", {}) if previous else {}))
            event["sources"] = [{"path": str(canonical), "signature": fsutil.signature(canonical), "key": key,
                                 "outcome": "prepared", "against": digest, "version": config.SCHEMA_VERSION}]
        elif valid_previous and previous["archive_sha256"] == digest and not (cfg.force_reextract and is_canonical):
            # The coordinator sets it aside in DUPLICATES (record_duplicate).
            event.update(outcome="duplicate", duplicate_of="archive")
        else:
            accept = key in cfg.accept_multi_study or bool((previous or {}).get("accepted_multi_study"))
            try:
                check_free_space(source, cfg.work, cfg.dicoms)
                inventory = extract_archive(source, built, stop, accept)
            except NotImplementedError:
                raise ValueError(UNSUPPORTED) from None  # a RuntimeError, but the ZIP is not damaged
            except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError) as e:
                # A hold, set aside in CORRUPTED_FILE once quiet. zipfile's messages name the member, and member
                # paths can carry patient names (P8), so only the error type is kept.
                raise damage(e) from None
            if fsutil.signature(source) != fingerprint:
                raise ValueError("Upload changed during extraction; wait for transfer completion")
            if valid_previous and not is_canonical:
                if inventory["content_sha256"] != previous["content_sha256"]:
                    raise HoldError("Different DICOM contents for an existing session; use an explicit _2 session "
                                    "or resolve the conflict")
                event.update(outcome="duplicate", duplicate_of="content")
            else:
                if destination.exists() and not (destination / receipts.RECEIPT).exists():
                    raise ValueError("Extracted destination is not owned by this pipeline; refusing replacement")
                gap = days_apart(inventory["header_dates"], date)
                accepted = key in cfg.accept_date_mismatch or (previous or {}).get("archive_sha256") == digest
                if gap > cfg.date_tolerance and not accepted:
                    raise HoldError(too_far_reason(inventory["header_dates"], gap, date, sid, cfg.date_tolerance,
                                                   listed))
                if stop is not None and stop.is_set():
                    raise InterruptedError("Preparation interrupted")
                if move_archive(source, canonical, cfg, fingerprint):
                    event["moved_from"] = str(source)
                active_source = canonical
                receipt_id = uuid.uuid4().hex
                fsutil.atomic_json(built / receipts.INVENTORY, inventory)
                fsutil.atomic_json(built / receipts.RECEIPT, {"version": config.SCHEMA_VERSION, "archive_sha256": digest,
                                                             "receipt_id": receipt_id, "run_id": cfg.run_id})
                incoming, aside = fsutil.swap_names(destination)
                intent = recovery.write_intent(cfg.reports, stage="prepare", key=key, run_id=cfg.run_id,
                    stage_dir=str(stage), destination=str(destination), incoming=str(incoming),
                    previous=str(aside), ownership_root=str(cfg.dicoms), receipt_id=receipt_id,
                    expected_digest=digest, attempt=False, subject_id=sid, date=date, label=label,
                    archive=str(canonical))
                cleaned = fsutil.publish_tree(built, destination, cfg.dicoms, incoming, aside)
                if not cleaned:
                    # Later runs only retry deleting the previous folder; they never roll it back (SB-16).
                    recovery.mark_cleanup_only(cfg.reports, intent)
                event["session"] = receipts.prepared_entry(sid, date, label, canonical, digest, inventory, destination,
                                                           previous.get("conversion", {}) if previous else {})
                # An open intent makes later runs retry deleting the previous folder.
                event["intents"] = [intent] if cleaned else []
                event["sources"] = [{"path": str(canonical), "signature": fsutil.signature(canonical), "key": key,
                    "outcome": "prepared", "against": digest, "version": config.SCHEMA_VERSION}]
                event["note"] = (f"{inventory['n_dicom']} DICOMs, {inventory['n_series']} series; "
                                 f"{inventory['skipped_files']} viewer/non-DICOM files omitted"
                                 + (f"; {inventory['repeated_identical']} repeated objects stored once"
                                    if inventory["repeated_identical"] else "")
                                 + burned_in_note(inventory)
                                 + ("" if cleaned else f"; previous folder {aside} not deleted yet, later runs retry"))
                if inventory["header_dates"] and inventory["header_dates"] != [date]:
                    event["issues"].append(reports.problem("date:" + key, "prepare", sid, label,
                                                           date_note(inventory["header_dates"], date, sid), canonical))
                else:
                    event["clear_issues"].append("date:" + key)
        event["source"] = {"path": str(source), "signature": fingerprint, "key": key, "outcome": event["outcome"],
                            "against": (event.get("session") or previous)["archive_sha256"], "version": config.SCHEMA_VERSION}
        if event.get("duplicate_of"):
            # Kept with the cached entry (0.20.0), so a copy set aside from the cache says how it matched.
            event["source"]["duplicate_of"] = event["duplicate_of"]
    except Exception as e:
        held, interrupted = isinstance(e, HoldError), isinstance(e, InterruptedError)
        outcome = "held" if held else "interrupted" if interrupted else "failed"
        path, reason, where = active_source, str(e), "stays"
        if held:
            # The worker sets its own holds aside. The coordinator saves this event right after: see
            # record_hold for a run killed in between.
            path, reason, where = set_aside(active_source, e, cfg, fingerprint, label)
        note = reason if path == active_source else f"{reason}; moved to {path}"
        event.update(outcome=outcome, note=note + (f" ({where})" if where.startswith("stays (could not") else ""))
        event.pop("session", None)
        if path != active_source:
            # The issue and the cached sources entry follow the ZIP.
            event["clear_issues"].append("prepare:" + str(active_source))
            event["drop_sources"] = [str(active_source)]
            event["set_aside"] = [str(active_source), str(path)]
        issue_key = "prepare:" + str(path)
        event["clear_issues"].append(issue_key)
        event["issues"] = [hold_issue(issue_key, sid, label, e, path, reason, fingerprint)]
        event["source"] = {"path": str(path), "signature": fingerprint, "key": key, "outcome": outcome,
                            "against": previous.get("archive_sha256", "") if previous else "", "version": config.SCHEMA_VERSION}
        if not previous and not held:
            event["session"] = {"subject_id": sid, "date": date, "label": label, "status": outcome, "version": config.SCHEMA_VERSION}
    finally:
        fsutil.remove_tree(stage, cfg.work)
    return event


def header_dates(facts, source):
    """The StudyDates of a ZIP's header sample, read once per path and file signature (naming.Facts).

    Damage found while reading holds the ZIP as damaged (ZipDamaged: it needs a fresh copy whatever its name
    says); an encrypted member holds it as encrypted.
    """
    try:
        return facts.get(source)["dates"]
    except NotImplementedError:
        raise ValueError(UNSUPPORTED) from None  # a RuntimeError, but the ZIP is not damaged
    except (zipfile.BadZipFile, RuntimeError, EOFError) as e:
        raise damage(e) from None  # damaged, or still copying: set_aside tells which


def plan_prepare(cfg, state, ids, pairs, logger, skip=frozenset(), held=None, stop=None, moves=None, facts=None,
                 duplicates=None):
    """Work items per subject: (path, subject, ZIP-name date, label, file signature, the subject's listed dates).

    skip: unnamed ZIPs the naming step held or (in a dry run) would rename.
    held: a list that collects (subject, path, reason, where) for each held ZIP, for the dry-run summary.
    stop: the run's stop event, checked between ZIPs; a stop ends planning (the caller then starts no work).
    moves: a list that collects (old path, new path) for each held ZIP set aside.
    facts: the run's naming.Facts, shared with the naming step and saved by the caller: the header samples
    of named ZIPs the reference CSV does not list are cached there too, so each is read once.
    duplicates: a list that collects (subject, old path, new path, where) for each cached copy of a prepared
    session in an upload folder, set aside in DUPLICATES from the cache without reading it (in a dry run: where
    it would go).
    """
    tasks, counts = {}, {"cached": 0, "held": 0}
    held = [] if held is None else held
    moves = [] if moves is None else moves
    duplicates = [] if duplicates is None else duplicates
    if facts is None:
        from . import naming  # naming imports this module
        facts = naming.Facts(cfg)
    listed = {}
    for listed_sid, listed_date in pairs:
        listed.setdefault(listed_sid, set()).add(listed_date)
    recovering = recovery.blocked_keys(state)
    discovered = discover(cfg)
    progress = reports.Progress(logger, "Planning", len(discovered), "ZIPs checked")

    def hold(path, reason, where="stays"):
        counts["held"] += 1
        held.append((sid, path, reason, where))

    for number, source in enumerate(discovered):
        if stop is not None and stop.is_set():
            return tasks, counts  # the stale-issue cleanup below waits for a run that plans everything
        progress(number)
        if source in skip:
            continue
        issue_key = "prepare:" + str(source)
        sid = label = ""
        fingerprint = None
        try:
            try:
                sid, date, label = roster.parse_name(source.name)
            except ValueError as e:
                if cfg.sessions is not None:
                    continue  # no named session's ZIP: --session leaves it alone (0.29.4)
                if not source.is_symlink():
                    raise HoldError(str(e)) from None
            key = f"{sid}/{label}"
            if cfg.sessions is not None and key not in cfg.sessions:
                continue
            if source.is_symlink():
                raise ValueError("Symbolic-link ZIPs are not accepted")
            fingerprint = fsutil.signature(source)
            prior = state.data["sessions"].get(key, {})
            cached = state.data["sources"].get(str(source), {})
            unchanged = cached.get("signature") == fingerprint and cached.get("version") == config.SCHEMA_VERSION
            valid = prior.get("status") == "ready" and prior.get("extraction", {}).get("root") == str(cfg.dicoms / "Subjects" / sid / label) and receipts.fast_valid(prior["extraction"], "extract", cfg.audit)
            if not cfg.force_reextract and unchanged:
                issue = state.data["issues"].get(issue_key)
                if valid and str(source) == prior.get("archive") and fingerprint == prior.get("archive_signature"):
                    if cfg.audit or (issue or {}).get("zip_changed"):
                        # --audit catches an edit that kept the size and mtime (Q3), in dry runs too (P7).
                        # An open changed-ZIP hold is checked the same way until the bytes match again.
                        if fsutil.sha256(source, stop) != prior.get("archive_sha256"):
                            if (issue or {}).get("zip_changed"):
                                hold(source, issue.get("reason", ""))
                                continue
                            raise ZipChanged(AUDIT_HOLD)
                    if issue and not cfg.dry_run:
                        # Left by a failed attempt that kept the valid extraction (for example a
                        # --force-reextract that failed), or a changed-ZIP hold whose bytes match again.
                        state.checkpoint({"clear_issues": [issue_key]})
                    counts["cached"] += 1
                    continue
                if (cached.get("outcome") == "held" and issue
                        and key not in cfg.accept_multi_study | cfg.accept_date_mismatch):
                    # Not hashed again until the ZIP changes; its issue stays open. It is set aside here when
                    # it was held in Uploads: by a version before 0.4.0, or while it was still copying. Without
                    # its open issue the cache is not trusted (the ZIP left this path and came back, or a run
                    # was killed right after setting it aside), and the ZIP is checked again.
                    hold(*record_hold(cfg, state, logger, source, held_error(issue), sid, label, fingerprint, moves,
                                      ids))
                    continue
                if cached.get("against", "") == prior.get("archive_sha256", "") and cached.get("outcome") in ("duplicate", "failed"):
                    if (cached["outcome"] == "duplicate" and valid) or (cached["outcome"] == "failed" and not cfg.retry_failed):
                        counts["cached"] += 1
                        if cached["outcome"] == "duplicate":
                            # Set aside from the cache: no ZIP is read (0.8.0; duplicates found before stay cached).
                            path, where = record_duplicate(cfg, state, source, dict(cached), moves)
                            if where != "stays":
                                duplicates.append((sid, source, path, where))
                                note = duplicate_note(cfg, source, path, where)
                                if path != source:
                                    logger.info("MOVED %s -> %s (a copy of prepared session %s; delete it)",
                                                source.relative_to(cfg.uploads).as_posix(),
                                                path.relative_to(cfg.uploads).as_posix(), key)
                                elif not where.startswith("->"):
                                    logger.warning("Duplicate %s of prepared session %s %s", source, key, note)
                        continue
            if setaside.known_bad_zip(cfg, state, source, fingerprint):
                raise ZipDamaged("BadZipFile")
            # Only ZIPs about to be worked on are checked against the roster: an issue on a cached ZIP
            # could never clear, and convert checks the roster again before converting.
            if sid not in ids or ((sid, date) not in pairs and not cfg.allow_unlisted_dates):
                # A held ZIP is checked here again at every run (planning keeps no cache entry for it), so its
                # reason follows the reference CSV; its headers are read once (facts).
                raise HoldError(unlisted_reason(sid, date, header_dates(facts, source), listed.get(sid, set()),
                                                sid in ids))
            if key in recovering:
                # A folder crash recovery would not touch waits for a person (Q12); the ZIP itself is fine.
                hold(source, f"unresolved crash-recovery issue for {key}; see issues.csv")
                logger.warning("Held %s: unresolved crash-recovery issue for %s; see issues.csv", source, key)
                continue
            tasks.setdefault(sid, []).append((source, sid, date, label, fingerprint, frozenset(listed.get(sid, ()))))
        except InterruptedError:  # an OSError: the stop arrived during --audit hashing
            return tasks, counts
        except (OSError, ValueError) as e:
            if fingerprint is None:
                try:
                    fingerprint = fsutil.signature(source)
                except OSError:
                    pass  # it cannot be set aside: set_aside compares the signature first
            path, reason, where = record_hold(cfg, state, logger, source, e, sid, label, fingerprint, moves, ids)
            if path != source:
                facts.move(source, path)  # its cached header sample, if any, follows it
            logger.warning("Held %s: %s", path, reason)
            hold(path, reason, where)
    if not cfg.dry_run:
        # Removed/renamed incoming conflicts must not remain permanently unresolved.
        stale = [k for k, v in state.data["issues"].items() if k.startswith("prepare:") and v.get("path") and not Path(v["path"]).exists()]
        # R18: a prepared session whose canonical ZIP is not listed gets a nonblocking issue.
        # normcase: on Windows a canonical ZIP renamed in letter case is still listed.
        listed, missing = {os.path.normcase(path) for path in discovered}, []
        for key, entry in state.data["sessions"].items():
            issue = "missing:" + key
            if entry.get("status") != "ready" or not entry.get("archive"):
                continue
            found = os.path.normcase(entry["archive"]) in listed
            if found and issue in state.data["issues"]:
                stale.append(issue)
            elif not found and issue not in state.data["issues"]:
                missing.append(reports.problem(issue, "prepare", entry["subject_id"], entry["label"],
                                               "Canonical ZIP is missing; the extracted DICOM objects are intact",
                                               entry["archive"]))
        if stale or missing:
            state.checkpoint({"clear_issues": stale, "issues": missing})
    return tasks, counts


def forget_failed(cfg, state, logger):
    """Drops the state's record of each session whose only upload failed and is gone (0.29.3).

    Such a session was never prepared: its record holds a status and no extraction or archive. Without its ZIP it could
    never become ready, so select waited for it for good and its name stayed taken. A ZIP counts as there when the
    state's source record still finds it, or a ZIP planning looks at (discover) has the session's name. In a dry run the
    records are dropped in memory only."""
    never = {key for key, e in state.data["sessions"].items() if e.get("status") in ("failed", "interrupted")
             and not e.get("extraction") and not e.get("archive") and (cfg.sessions is None or key in cfg.sessions)}
    if not never or not cfg.uploads.is_dir():
        return
    there, sources = set(), []
    for path, source in state.data["sources"].items():
        if source.get("key") in never:
            sources.append(path)
            if os.path.lexists(path):
                there.add(source["key"])
    for path in discover(cfg):
        try:
            sid, _, label = roster.parse_name(path.name)
        except ValueError:
            continue
        there.add(f"{sid}/{label}")
    gone = sorted(never - there)
    if not gone:
        return
    event = {"drop_sessions": gone,
             "drop_sources": [p for p in sources if state.data["sources"][p].get("key") in set(gone)]}
    for key in gone:
        logger.info("%s failed session %s: its ZIP is gone and nothing was prepared from it",
                    "WOULD FORGET" if cfg.dry_run else "Forgot", key)
    if cfg.dry_run:
        state.apply(event)
    else:
        state.checkpoint(event)


def dry_run_summary(tasks, counts, held, names, duplicates=(), tidy=None):
    """The block that ends prepare --dry-run: what would happen, then everything a person should look at.

    held: [(subject, path, reason, where)], where is '-> HELD_FOR_REVIEW/Subjects/<subject>',
    '-> CORRUPTED_FILE/Subjects/<subject>' or 'stays ...';
    names: [(subject, path, new name, note)] proposed by the naming step;
    duplicates: [(subject, path, path, where)] of cached copies of prepared sessions, where is
    '-> DUPLICATES/Subjects/<subject>' or 'stays (...)'. A new copy is found only by reading it, so a dry run counts
    it among the ZIPs to prepare.
    tidy: move_into_subjects' counts, {folder: [would move, would stay]}: one line per folder with ZIPs outside
    Subjects/ (0.20.0).
    """
    rule = "=" * 72
    checks = [n for n in names if n[3]]
    lines = ["", rule, "DRY RUN SUMMARY (nothing was changed)", rule, "",
             f"  {len(names):>5}  unnamed ZIPs would be named and prepared",
             f"  {sum(len(items) for items in tasks.values()):>5}  named ZIPs would be prepared",
             f"  {counts['cached']:>5}  already prepared (no work)"]
    if duplicates:
        aside = sum(setaside.moves_to(d[3], DUPLICATES) for d in duplicates)
        lines.append(f"         {len(duplicates)} of them are copies of prepared sessions: {aside} -> {DUPLICATES}, "
                     f"{len(duplicates) - aside} stay where they are")
    lines.append(f"  {len(held):>5}  HELD: not prepared until fixed (listed below)")
    if held:
        to_review, to_corrupted = (sum(setaside.moves_to(h[3], folder) for h in held) for folder in (HELD, CORRUPTED))
        lines.append(f"         {to_review} -> {HELD}, {to_corrupted} -> {CORRUPTED}, "
                     f"{len(held) - to_review - to_corrupted} stay where they are")
    for folder, (moving, staying) in (tidy or {}).items():
        if moving or staying:
            lines.append(f"  {moving:>5}  ZIPs in {folder} outside {SUBJECTS}/ would move into {SUBJECTS}/<ID>/"
                         + (f"; {staying} would stay (a ZIP with the same name already waits in the subject folder)"
                            if staying else ""))
    if held:
        lines += ["", "", f"HELD ({len(held)})"]
        for sid, path, reason, where in sorted(held, key=lambda h: (h[0], str(h[1]))):
            lines += ["", f"  {sid or '?'}  {path}", f"        {reason}", f"        {where}"]
    if duplicates:
        lines += ["", "", f"DUPLICATES ({len(duplicates)}: copies of prepared sessions; delete them once set aside)"]
        for sid, path, _, where in sorted(duplicates, key=lambda d: (d[0], str(d[1]))):
            lines += ["", f"  {sid}  {path}", f"        {where}"]
    if checks:
        lines += ["", "", f"CHECK THESE NAMES ({len(checks)}: near dates, extra sessions, parts of an exam, "
                          "re-exports)"]
        for sid, path, name, note in sorted(checks, key=lambda n: (n[0], n[2])):
            lines += ["", f"  {sid}  {path}", f"        -> {name}: {note}"]
    lines += ["", "", "Run without --dry-run to name and prepare everything that is not held.", rule]
    return "\n".join(lines)
