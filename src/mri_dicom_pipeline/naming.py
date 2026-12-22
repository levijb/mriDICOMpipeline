"""Name unnamed upload ZIPs from their subject folder and DICOM StudyDate (owner request, 2026-11-18).

A ZIP whose name is not ID_YYYYMMDD.zip, inside DicomUploads/Uploads/.../<subject ID>/,
is renamed in place before preparation plans its work:

* the subject is the ZIP's folder, which must be an ID in the reference CSV
  (headers cannot say: PatientID is a new random value per exam);
* the date is the StudyDate in its DICOM headers, matched to the subject's dates
  in the reference CSV: an exact match, or the one listed date within --date-tolerance days;
* a different study on a date that already has a session gets the next _N suffix,
  and the run says so; the same study gets the existing name, so preparation
  treats it as a duplicate or a conflict as usual.

Anything else is held with an issue and left unnamed, and set aside in HELD_FOR_REVIEW or
CORRUPTED_FILE (prepare.set_aside), in Subjects/<subject ID>/ there (0.20.0), or in
Subjects/UNKNOWN_SUBJECT/<its folder's name>/ when its folder is no listed ID (Subjects/UNKNOWN_SUBJECT/
itself when it has none). Unnamed ZIPs there are read again like those in Uploads, with the folder they
wait in as their subject folder (Subjects/<subject ID>/, or UNKNOWN_SUBJECT/<name>/, so a roster fix
releases them), and are named in place once they can be; ZIPs in DUPLICATES are never read. Each rename
is appended to Reports/renamed_uploads.csv. Preparation then checks every DICOM object as usual.
"""

from __future__ import annotations

import csv
from datetime import datetime
import hashlib
from pathlib import Path
import zipfile
import zlib

from . import fsutil, prepare, reports, roster, setaside

NAME_LOG = "renamed_uploads.csv"
NAME_FIELDS = ["run_id", "subject_id", "session", "old_path", "new_path", "study_date", "listed_date", "note"]
CACHE = ".naming_cache.json"
# Key in the naming cache: the log rows of renames recorded before they are made, so a run killed between a
# rename and its log row leaves the row for the next run to write (R4-F-002).
PENDING = "pending_renames"
SAMPLE = 100  # DICOM headers read per ZIP; preparation later reads every object


def candidates(cfg):
    """Unnamed ZIPs inside a folder below DicomUploads/Uploads, HELD_FOR_REVIEW or CORRUPTED_FILE (never
    directly in one of them)."""
    found = []
    for path in prepare.discover(cfg):
        place = prepare.upload_root(path, cfg)
        if place is None or path.parent == place[1]:
            continue
        try:
            roster.parse_name(path.name)
        except ValueError:
            found.append(path)
    return found


def zip_facts(path):
    """StudyDates and studies (hashed StudyInstanceUID -> StudyTime) from a sample of the ZIP's DICOM headers.

    Corrupt compressed data in a member is reported as zipfile.BadZipFile, like the ZIP's other damage (R4-F-001).
    An encrypted member that preparation would read raises prepare.Encrypted.
    """
    try:
        return _zip_facts(path)
    except zlib.error:
        raise zipfile.BadZipFile("corrupt compressed data in a member") from None


def _zip_facts(path):
    import pydicom
    dates, studies = set(), {}
    with zipfile.ZipFile(path) as archive:
        prepare.refuse_encrypted(archive)
        members = [m for m in archive.infolist() if not m.is_dir() and not prepare.skipped_member(m)]
        for member in members[::max(1, len(members) // SAMPLE)]:
            with archive.open(member) as f:
                head = f.read(132)
            if head[128:132] != b"DICM" and head[:2] not in (b"\x02\x00", b"\x08\x00", b"\x00\x02", b"\x00\x08"):
                continue
            try:
                with archive.open(member) as f:
                    ds = pydicom.dcmread(f, stop_before_pixels=True, force=True,
                                         specific_tags=["StudyInstanceUID", "StudyDate", "StudyTime"])
            except Exception:
                continue  # preparation reports damaged objects with their position
            uid, date = str(ds.get("StudyInstanceUID", "")), str(ds.get("StudyDate", ""))
            if not uid:
                continue
            if len(date) == 8 and date.isdigit():
                dates.add(date)
            studies.setdefault(hashlib.sha256(uid.encode()).hexdigest(), str(ds.get("StudyTime", "")))
    return {"dates": sorted(dates), "studies": studies}


def _days(a, b):
    return abs((datetime.strptime(a, "%Y%m%d") - datetime.strptime(b, "%Y%m%d")).days)


def resolve_date(header_dates, listed, allow_unlisted, tolerance=prepare.DEFAULT_DATE_TOLERANCE,
                 subject="this subject"):
    """(date, note) for the ZIP name, or (None, reason to hold).

    tolerance: --date-tolerance, the gap preparation's date check accepts with a warning.
    """
    if not header_dates:
        return None, "No StudyDate in the DICOM headers; name the ZIP ID_YYYYMMDD.zip by hand"
    if len(header_dates) > 1:
        return None, (f"The DICOM headers hold {len(header_dates)} StudyDates ({', '.join(header_dates)}); "
                      "split the ZIP, or name it ID_YYYYMMDD.zip by hand")
    date = header_dates[0]
    try:
        datetime.strptime(date, "%Y%m%d")
    except ValueError:
        return None, f"The DICOM StudyDate {date} is not a valid date; name the ZIP ID_YYYYMMDD.zip by hand"
    if date in listed:
        return date, ""
    near = sorted(d for d in listed if _days(d, date) <= tolerance)
    if len(near) == 1:
        gap = _days(near[0], date)
        return near[0], f"StudyDate {date} is {gap} day{'s' * (gap != 1)} from the listed date {near[0]}"
    if len(near) > 1:
        return None, (f"StudyDate {date} is within {tolerance} days of {len(near)} listed dates for {subject} "
                      f"({', '.join(near)}); name the ZIP ID_YYYYMMDD.zip by hand")
    if allow_unlisted:
        return date, "StudyDate not in the reference CSV (--allow-unlisted-dates)"
    nearest = min(listed, key=lambda d: (_days(d, date), d), default=None)
    return None, (f"StudyDate {date} is not listed for {subject} in the reference CSV"
                  + (f"; the nearest listed date is {nearest} ({_days(nearest, date)} days away)" if nearest
                     else " (no dates listed)")
                  + "; update the reference CSV or use --allow-unlisted-dates")


def _session_studies(entry):
    """Hashed StudyInstanceUIDs of a prepared session, from its inventory or one extracted header."""
    try:
        inventory = fsutil.read_json(entry["extraction"]["inventory"])
        if "study_keys" in inventory:
            return set(inventory["study_keys"])
        import pydicom
        first = Path(entry["extraction"]["root"]) / inventory["files"][0]["name"]
        uid = str(pydicom.dcmread(first, stop_before_pixels=True, force=True,
                                  specific_tags=["StudyInstanceUID"]).get("StudyInstanceUID", ""))
        return {hashlib.sha256(uid.encode()).hexdigest()} if uid else set()
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return set()


class Facts:
    """Header facts per ZIP, cached by path and file signature in Reports/.naming_cache.json.

    One instance serves a prepare run's naming step and its planning (the header dates of named ZIPs the
    reference CSV does not list, prepare.header_dates); save() keeps only the entries the run used.
    """
    def __init__(self, cfg):
        self.path = cfg.reports / CACHE
        try:
            self.data = fsutil.read_json(self.path)
            if not isinstance(self.data, dict):
                self.data = {}
        except (OSError, ValueError):
            self.data = {}
        pending = self.data.pop(PENDING, [])
        self.pending = [p for p in pending if isinstance(p, dict)] if isinstance(pending, list) else []
        self.used = set()

    def get(self, path):
        signature = fsutil.signature(path)
        cached = self.data.get(str(path))
        if cached and cached.get("signature") == signature:
            self.used.add(str(path))
            return cached
        facts = zip_facts(path)
        if fsutil.signature(path) != signature:
            # Still being copied: held where it is, and read again at the next run.
            raise ValueError("Upload changed while its headers were read; wait for the transfer to finish")
        self.data[str(path)] = dict(facts, signature=signature)
        self.used.add(str(path))
        return self.data[str(path)]

    def move(self, old, new):
        """The ZIP was renamed or set aside: its cached facts, if any, follow it."""
        if str(old) in self.data:
            self.data[str(new)] = dict(self.data.pop(str(old)), signature=fsutil.signature(new))
        self.used.discard(str(old))
        self.used.add(str(new))

    def save(self, prune=True):
        """Write the cache: with prune, only the ZIPs this run looked at; pending renames always."""
        data = {k: v for k, v in sorted(self.data.items()) if not prune or k in self.used}
        if self.pending:
            data[PENDING] = self.pending
        fsutil.atomic_json(self.path, data)


def follow_moves(cfg, moves):
    """Move the cached facts of ZIPs that planning or a worker set aside after the naming step saved its cache.

    moves: (old path, new path) pairs. A rename keeps the file signature, so the entry still matches. A ZIP set
    aside in DUPLICATES is never read again, so its facts are dropped.
    """
    facts = Facts(cfg)
    found = [(str(old), str(new)) for old, new in moves if str(old) in facts.data]
    for old, new in found:
        entry = facts.data.pop(old)
        if prepare.upload_root(new, cfg) is not None:
            facts.data[new] = entry
    if found:
        facts.save(prune=False)


def _taken(state, facts, named, sid, date, assigned):
    """{label: hashed studies (empty when unknown)} of sessions and named ZIPs already using this subject and date."""
    labels = {}
    for entry in state.data["sessions"].values():
        if entry.get("subject_id") == sid and entry.get("date") == date and entry.get("label"):
            labels[entry["label"]] = _session_studies(entry) if entry.get("status") == "ready" else set()
    for path in named:
        try:
            other_sid, other_date, label = roster.parse_name(path.name)
        except ValueError:
            continue
        if (other_sid, other_date) == (sid, date) and not labels.get(label):
            try:
                labels[label] = set(facts.get(path)["studies"])
            except (OSError, ValueError, RuntimeError, EOFError, zipfile.BadZipFile):
                labels.setdefault(label, set())
    for label, studies in assigned.get((sid, date), {}).items():
        labels[label] = labels.get(label, set()) | studies
    return labels


def _append_log(cfg, rows, logger):
    """Append rows to renamed_uploads.csv; False when it cannot be written (the rows stay pending)."""
    path = cfg.reports / NAME_LOG
    try:
        with path.open("a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=NAME_FIELDS)
            if f.tell() == 0:
                writer.writeheader()
            writer.writerows(rows)
    except OSError as e:
        logger.error("Could not append to %s (is it open in another program?): %s; the renames were %s; the next "
                     "run logs them", path, e, rows)
        return False
    return True


def _finish_pending(cfg, facts, logger):
    """Log the renames a killed run made but did not log, and forget the ones it never made (R4-F-002).

    A pending rename was made when its new name exists and its old name does not. Its row is written unless
    the log already holds it (the run was killed after logging, before clearing the record).
    """
    if not facts.pending:
        return
    try:
        with (cfg.reports / NAME_LOG).open(newline="", encoding="utf-8") as f:
            logged = {(r.get("run_id"), r.get("old_path"), r.get("new_path")) for r in csv.DictReader(f)}
    except FileNotFoundError:
        logged = set()
    except OSError as e:
        logger.warning("Could not read %s to finish interrupted renames: %s; the next run tries again",
                       cfg.reports / NAME_LOG, e)
        return
    rows = []
    for row in facts.pending:
        old, new = cfg.uploads / str(row.get("old_path")), cfg.uploads / str(row.get("new_path"))
        if new.exists() and not old.exists() and (row.get("run_id"), row.get("old_path"), row.get("new_path")) \
                not in logged:
            rows.append({k: row.get(k, "") for k in NAME_FIELDS})
            logger.info("RENAMED %s -> %s (by an interrupted run; logged now)", row.get("old_path"), new.name)
    if not rows or _append_log(cfg, rows, logger):
        facts.pending = []
        facts.save(prune=False)


def name_uploads(cfg, state, ids, pairs, logger, stop=None, moves=None, facts=None):
    """Rename unnamed upload ZIPs.

    stop: the run's stop event, checked between ZIPs. A stop ends the scan; the cache keeps what was read.
    moves: a list that collects (old path, new path) for each held ZIP set aside.
    facts: the run's Facts, shared with planning; the caller then saves it. Without it, the step uses its own
    and saves it.
    With --session (0.29.4) only the ZIPs that get the name of a named session are renamed. Every other one is left as
    it is, unread when its subject is not named, and never held.
    Returns (paths preparation must leave alone this run, held [(subject, path, reason, where)],
    names [(subject, path, new name, note)], renamed or in a dry run proposed).
    """
    moves = [] if moves is None else moves
    own = facts is None
    facts = Facts(cfg) if own else facts
    if not cfg.dry_run:
        _finish_pending(cfg, facts, logger)
    found = candidates(cfg)
    if not found:
        return set(), [], []

    def stopped():
        return stop is not None and stop.is_set()

    named = [p for p in prepare.discover(cfg) if p not in set(found)]
    skip, holds, resolved, names, held = set(), [], [], [], []
    listed = {}
    for sid, date in pairs:
        listed.setdefault(sid, set()).add(date)
    wanted = None if cfg.sessions is None else {key.split("/")[0] for key in cfg.sessions}
    if wanted is not None:
        skip.update(p for p in found if p.parent.name not in wanted)
        found = [p for p in found if p.parent.name in wanted]
    progress = reports.Progress(logger, "Naming scan", len(found), "unnamed ZIPs read")
    for number, path in enumerate(found):
        if stopped():
            break
        progress(number)
        sid, fingerprint = path.parent.name, None
        try:
            if path.is_symlink():
                raise ValueError("Symbolic-link ZIPs are not accepted")  # never set aside
            fingerprint = fsutil.signature(path)
            if not roster.valid_id(sid) or sid not in ids or sid == setaside.UNKNOWN:
                # In Subjects/UNKNOWN_SUBJECT/ or a folder directly below it, its reason becomes
                # setaside.NO_SUBJECT (prepare.set_aside).
                raise prepare.HoldError(f"Unnamed ZIP in a folder that is not a subject ID in the reference CSV "
                                        f"({sid!r}); put it in a folder named after its subject, or name it "
                                        "ID_YYYYMMDD.zip by hand")
            if setaside.known_bad_zip(cfg, state, path, fingerprint):
                raise prepare.ZipDamaged("BadZipFile")
            try:
                info = facts.get(path)
            except NotImplementedError:
                raise ValueError(prepare.UNSUPPORTED) from None  # a RuntimeError, but the ZIP is not damaged
            except (zipfile.BadZipFile, RuntimeError, EOFError) as e:
                raise prepare.damage(e) from None  # damaged, or still copying: prepare.set_aside tells which
            if not info["studies"]:
                raise prepare.HoldError("No DICOM objects with a StudyInstanceUID found; name the ZIP by hand")
            date, note = resolve_date(info["dates"], listed.get(sid, set()), cfg.allow_unlisted_dates,
                                      cfg.date_tolerance, sid)
            if date is None:
                raise prepare.HoldError(note)
            first_time = min(info["studies"].values()) if info["studies"] else ""
            resolved.append((sid, date, first_time, str(path), path, info, note))
        except (OSError, ValueError) as e:
            skip.add(path)
            if wanted is None:
                holds.append((sid, path, e, fingerprint))
            else:
                logger.warning("Left an unnamed ZIP of %s as it is, since its session can't be told: %s", sid, e)
    assigned, renamed, extra_sessions = {}, 0, 0
    for sid, date, _, _, path, info, note in sorted(resolved, key=lambda r: r[:4]):
        if stopped():
            break
        studies = set(info["studies"])
        labels = _taken(state, facts, named, sid, date, assigned)
        same = sorted(label for label, keys in labels.items() if keys & studies)
        if same:
            label = same[0]
            note = "; ".join(filter(None, [note, f"same study as session {label}"]))
        else:
            label, n = date, 1
            while label in labels:
                n += 1
                label = f"{date}_{n}"
            if n > 1:
                extra_sessions += 1
                note = "; ".join(filter(None, [note, f"a second session on this date: named _{n} (a different study "
                                                     f"from {sid}_{date})"]))
        if wanted is not None and f"{sid}/{label}" not in cfg.sessions:
            skip.add(path)
            assigned.setdefault((sid, date), {}).setdefault(label, set()).update(studies)  # its name is not another's
            continue
        target = path.parent / f"{sid}_{label}.zip"
        if target.exists():
            skip.add(path)
            holds.append((sid, path, prepare.HoldError(
                f"{target.name} already exists in this folder; move one of the two ZIPs or name it by hand"),
                info["signature"]))
            continue
        assigned.setdefault((sid, date), {}).setdefault(label, set()).update(studies)
        names.append((sid, path, target.name, note))
        relative_old, relative_new = path.relative_to(cfg.uploads).as_posix(), target.relative_to(cfg.uploads).as_posix()
        if cfg.dry_run:
            skip.add(path)
            logger.info("WOULD RENAME %s -> %s%s", relative_old, target.name, f" ({note})" if note else "")
            continue
        row = {"run_id": cfg.run_id, "subject_id": sid, "session": label, "old_path": relative_old,
               "new_path": relative_new, "study_date": info["dates"][0],
               "listed_date": date if date in listed.get(sid, set()) else "", "note": note}
        # On record before it is made, logged right after: a kill in between leaves the row to the next run.
        facts.pending.append(row)
        facts.save(prune=False)
        fsutil.retry_locked(lambda: path.rename(target))
        facts.move(path, target)
        renamed += 1
        (logger.warning if "second session" in note else logger.info)(
            "RENAMED %s -> %s%s", relative_old, target.name, f" ({note})" if note else "")
        if _append_log(cfg, [row], logger):
            facts.pending.remove(row)
        state.checkpoint({"clear_issues": ["prepare:" + str(path)]})
    for sid, path, error, fingerprint in holds:
        if stopped():
            break
        new, reason, where = prepare.record_hold(cfg, state, logger, path, error, sid, "", fingerprint, moves, ids)
        if new != path:
            facts.move(path, new)
            skip.add(new)  # planning would find it again in its new folder
        logger.warning("Held %s: %s", new, reason)
        held.append((sid, new, reason, where))
    if stopped():
        skip.update(found)  # planning stops too; nothing it has not checked is touched
    if own and not cfg.dry_run:
        facts.save(prune=not stopped())  # after a stop, the ZIPs not reached keep their entries
    if renamed:
        logger.info("Named %s upload ZIP(s) from their subject folder and StudyDate%s; see %s", renamed,
                    f", {extra_sessions} as a further session on a date that already had one" if extra_sessions else "",
                    cfg.reports / NAME_LOG)
    return skip, held, names
