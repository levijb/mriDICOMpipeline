"""Shared implementation for the study-agnostic DICOM commands (Python >= 3.11).

Only the coordinator updates permanent state/reports. Workers own distinct
subjects, staging directories and output sessions. No patient identity fields
are used or copied into state. A normal rerun never traverses old DICOM trees.
"""

from __future__ import annotations

import concurrent.futures as futures
import copy
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import queue
import shutil
import signal
import sys
import threading
import time

from . import config, convert, locks, naming, prepare, recovery, reports, roster, scan_info, setaside
from .selection import command as select_command
from .state import State, refuse_moved_project


class StopSignal:
    """The run's stop flag, shared by SIGTERM and Ctrl+C (Q12).

    The first signal sets the flag; later signals are ignored until the run
    ends. Workers stop at the flag, and nothing is published after it.
    """
    def __init__(self):
        self.event = threading.Event()
        self.signum = None

    def __call__(self, signum, frame):
        if self.signum is None:
            self.signum = signum
            self.event.set()


# Run-summary counter for each worker outcome; anything else counts as completed.
OUTCOME_COUNTERS = {"duplicate": "duplicate", "failed": "failed", "interrupted": "failed",
                    "held": "held", "refresh": "cached"}


def process_subject(items, cfg, phase, session_state, events, stop):
    local_sessions = session_state
    for item in items:
        if stop.is_set():
            break
        if phase == "prepare":
            key = f"{item[1]}/{item[3]}"
            event = prepare.prepare_one(item, local_sessions.get(key), cfg, stop)
            if event.get("session"):
                local_sessions[key] = event["session"]
        else:
            key = f"{item['subject_id']}/{item['label']}"
            entry = local_sessions.get(key, item)
            if item.get("add_scan_descriptions"):
                event = convert.add_scan_descriptions(entry, cfg, stop)
                if event is None:
                    continue
            else:
                event = convert.convert_one(entry, cfg, stop)
            if event.get("session"):
                local_sessions[key] = event["session"]
        events.put(event)


# cohort (0.9.0 to 0.11.0) became summarize --output-root in 0.12.0.
COHORT_GONE = ("ERROR: cohort is now summarize --output-root DIR: run mri-dicom-pipeline summarize --output-root DIR "
               "with the same criteria (--require, --min-sessions, --min-interval, --max-interval, --min-span)")


def main(phase, argv=None):
    if phase == "cohort":
        print(COHORT_GONE, file=sys.stderr)
        return 2
    args = config.config_parser(phase).parse_args(argv)
    stopper, previous_handlers = StopSignal(), {}
    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGTERM, signal.SIGINT):
            previous_handlers[signum] = signal.signal(signum, stopper)
    try:
        cfg = config.configure(args, phase)
        if phase == "review":
            # Read-only toward the project: no roster, no lock and no shared log (review/__init__.py).
            from . import review
            return review.run(cfg, stopper)
        if phase == "export":
            # No roster and no shared log: a private report folder of its own (export/__init__.py). select's lock on
            # the BIDS root, so no select --publish changes it mid-export; a dry run takes none. The root's marker is
            # checked first, so the lock never creates a folder or lock file in a folder that is no BIDS root.
            # The key has a lock of its own (0.25.0), as two roots' exports could share it. --approve, --reject,
            # --discard, --qc-sheets and --qc-status work on a checked copy and its private report, not on the BIDS
            # root.
            from . import export
            if cfg.settle:
                return export.release.settle(cfg, stopper)
            export.check_defacing(cfg)  # FSL and pydeface, with --deface and in public mode
            if cfg.dry_run:
                return export.run(cfg, stopper)
            export.check_marker(cfg)
            with locks.RootLocks(cfg.lock_roots, phase, cfg.run_id), export.key_lock(cfg.key):
                return export.run(cfg, stopper)
        if phase == "summarize":
            # No roster. On the master data, select's lock, as it reads what select reads and fills select's header
            # cache. A select folder (--output-root, 0.12.0) is read-only toward the project: no lock (lock_roots is
            # empty), so it never blocks a select run.
            from . import summarize
            if cfg.output is None:
                summarize.require_state(cfg)
            summarize.read_measure(cfg)  # before the lock and any header: a --measure problem costs nothing
            if cfg.dry_run or not cfg.lock_roots:
                return summarize.run(cfg, stopper)
            with locks.RootLocks(cfg.lock_roots, phase, cfg.run_id):
                return summarize.run(cfg, stopper)
        ids, pairs, roster_warnings = roster.load_roster(cfg.reference, cfg.subject_column, cfg.date_column)
        # A lock on every root the command touches, so commands that share any
        # root exclude each other whatever their project roots (Q13). Dry runs
        # take no lock.
        if phase == "select":
            target = select_command.run
        else:
            def target(cfg, ids, pairs, roster_warnings, stopper):
                return run(cfg, phase, ids, pairs, roster_warnings, stopper)
        if cfg.dry_run:
            return target(cfg, ids, pairs, roster_warnings, stopper)
        with locks.RootLocks(cfg.lock_roots, phase, cfg.run_id):
            return target(cfg, ids, pairs, roster_warnings, stopper)
    except (ValueError, RuntimeError, OSError) as e:
        logger = logging.getLogger("mri_dicom_pipeline")
        if logger.handlers:
            logger.error("RUN ABORTED: %s", e)
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    finally:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
        logger = logging.getLogger("mri_dicom_pipeline")
        for handler in logger.handlers[:]:
            logger.removeHandler(handler)
            handler.close()


def run(cfg, phase, ids, pairs, roster_warnings, stopper):
    logger = reports.setup_log(cfg.reports, phase, cfg.dry_run)
    started = time.monotonic()
    # Filled in as the run goes. A locked run that stops early still writes
    # its history row, with outcome "aborted" (R16).
    summary = {"run_id": cfg.run_id, "stage": phase, "outcome": "aborted", "reconciled": 0, "notes": ""}
    try:
        return _run(cfg, phase, ids, pairs, roster_warnings, stopper, logger, started, summary)
    finally:
        if not cfg.dry_run:
            summary["seconds"] = round(time.monotonic() - started, 2)
            reports.append_history(cfg, summary, logger)


def _run(cfg, phase, ids, pairs, roster_warnings, stopper, logger, started, summary):
    run_id = cfg.run_id
    logger.info("RUN %s START stage=%s workers=%s dry_run=%s", run_id, phase, cfg.workers, cfg.dry_run)
    if not cfg.dry_run:
        logger.info("Main log: %s | Details: %s", cfg.reports / "pipeline.log", cfg.reports / f"latest_{phase}.log")
        logger.info("Current status: %s | Problems: %s", cfg.reports / "session_status.csv", cfg.reports / "issues.csv")
    for warning in roster_warnings:
        logger.warning(warning)
    if phase == "prepare":
        # The set-aside folders' record (setaside.Record), loaded and checked first: one that exists but cannot be
        # used stops the run here (a ValueError: RUN ABORTED, exit 2), before naming, any move and any state write.
        setaside.attach(cfg)
    state = State(cfg.reports, run_id)
    if state.recovered_from_backup:
        logger.error("State index %s could not be read; loaded %s and its journals instead. "
                     "The unreadable file is moved aside at the next save.", state.path, state.backup)
        summary["notes"] = "state recovered from index.json.bak"
    refuse_moved_project(cfg, state)
    summary["reconciled"] = recovery.reconcile(cfg, phase, state, logger, cfg.dry_run)
    if summary["reconciled"] and not cfg.dry_run:
        logger.info("Resolved %s open operations (interrupted runs or pending cleanups)", summary["reconciled"])
    moves = []  # (old, new) for each ZIP set aside in HELD_FOR_REVIEW, CORRUPTED_FILE or DUPLICATES
    duplicates = []  # (subject, old, new, where) for each copy of a prepared session in an upload folder
    tidy, tidied = {}, []  # the set-aside ZIPs moved into Subjects/ (0.20.0): counts per folder, (old, new)
    if phase == "prepare":
        # Unnamed ZIPs in subject folders get their ID_YYYYMMDD name first (owner request, 2026-11-18).
        # Both steps stop between ZIPs at a stop signal (both can read many ZIPs before any work starts).
        # One header-sample cache for both, saved once: it keeps only the ZIPs this run looked at.
        facts = naming.Facts(cfg)
        prepare.forget_failed(cfg, state, logger)  # before naming, so a new upload gets the name of a deleted one
        # First, every set-aside ZIP outside Subjects/ moves into it (0.20.0), so naming and planning see the layout.
        # A --session run leaves the other uploads where they are (0.29.4).
        if cfg.sessions is None:
            tidy, tidied = prepare.move_into_subjects(cfg, state, facts, ids, logger, stopper.event)
        skip, held, names = naming.name_uploads(cfg, state, ids, pairs, logger, stopper.event, moves, facts)
        named_held = len(held)
        tasks, counts = prepare.plan_prepare(cfg, state, ids, pairs, logger, skip, held, stopper.event, moves,
                                             facts, duplicates)
        counts["held"] += named_held
        if not cfg.dry_run:
            # After a stop, and in a --session run, the ZIPs not looked at keep their entries.
            facts.save(prune=not stopper.event.is_set() and cfg.sessions is None)
    else:
        tasks, counts = convert.plan_convert(cfg, state, ids, pairs, logger)
    if cfg.limit:
        remaining, limited = cfg.limit, {}
        for sid, items in tasks.items():
            if remaining:
                limited[sid] = items[:remaining]
                remaining -= len(limited[sid])
        tasks = limited
    pending = sum(len(items) for items in tasks.values())
    # In a dry run the unnamed ZIPs are not renamed, so they are planned only once named.
    once_named = f" (plus {len(names)} unnamed ZIPs once named)" if phase == "prepare" and cfg.dry_run and names else ""
    logger.info("Plan: %s work items across %s subjects%s; %s cached; %s held for review. Cached checks did not read old DICOM headers.", pending, len(tasks), once_named, counts["cached"], counts["held"])
    if cfg.dry_run:
        if stopper.signum is not None:
            logger.warning("Stop requested; the dry run ends before its summary. Nothing was changed")
            return 143 if stopper.signum == signal.SIGTERM else 130
        for sid, items in tasks.items():
            for item in items:
                logger.info("WOULD %s %s/%s", phase, sid, item[3] if phase == "prepare" else item["label"])
        if phase == "prepare":
            print(prepare.dry_run_summary(tasks, counts, held, names, duplicates, tidy), flush=True)
        return 2 if counts["held"] else 0
    if phase == "convert" and pending and not (Path(cfg.dcm2niix_bin).is_file() or shutil.which(cfg.dcm2niix_bin)):
        raise ValueError("dcm2niix not found; load its module/environment or pass --dcm2niix-bin")
    if phase == "convert":
        updates = convert.plan_description_updates(cfg, state, logger, stopper.event)
        n_updates = sum(map(len, updates.values()))
        if n_updates:
            logger.info("Plan: check %s published conversions for scan descriptions", n_updates)
        for sid, items in updates.items():
            tasks.setdefault(sid, []).extend(items)
        pending += n_updates
    if phase == "prepare" and pending:
        try:
            import pydicom
        except ImportError as e:
            raise ValueError("pydicom is missing; install mri-dicom-pipeline before preparation") from e
    cfg.work.mkdir(parents=True, exist_ok=True)
    events, stop = queue.Queue(), stopper.event
    counts.update(completed=0, duplicate=0, failed=0)
    last_progress, last_report = time.monotonic(), time.monotonic()
    # Paths prepare moved ZIPs from: set aside, into Subjects/, or to SubjectsSorted.
    moved = [old for old, _ in moves] + [old for old, _ in tidied]
    if stop.is_set():
        # A stop that arrived before the workers started, for example during the naming scan or planning.
        logger.warning("Stop requested before any work started; no work items are started")
        tasks = {}

    def accept(event):
        detail = event.pop("detail", "")
        stays = False
        if event["outcome"] == "duplicate":
            # Set aside in DUPLICATES; record_duplicate saves the event (without the ZIP's cache entry if it moves).
            source = Path(event["source"]["path"])
            path, where = prepare.record_duplicate(cfg, state, source, event["source"], moves, event)
            if path != source:
                moved.append(str(source))
            if where != "stays":
                duplicates.append((event["key"].split("/")[0], source, path, where))
            kind = {"archive": "same archive", "content": "same DICOM objects, in another archive,"}.get(
                event.get("duplicate_of"), "same contents")
            event["note"] = f"{kind} as the prepared session; {prepare.duplicate_note(cfg, source, path, where)}"
            stays = where.startswith("stays (")  # a person has a copy to delete
        else:
            state.checkpoint(event)
        recovery.clear_intents(cfg.reports, event.get("intents", []))
        if event.get("moved_from"):
            moved.append(event["moved_from"])
        if event.get("set_aside"):
            old, new = event["set_aside"]
            moves.append((old, new))
            moved.append(old)
        outcome = event["outcome"]
        counts[OUTCOME_COUNTERS.get(outcome, "completed")] += 1
        level = (logging.ERROR if outcome in ("failed", "interrupted")
                 else logging.WARNING if outcome == "held" or stays else logging.INFO)
        logger.log(level, "%s %s: %s", outcome.upper(), event["key"], event.get("note", "identical archive/content; skipped"))
        if detail:
            # Keep converter output out of the state journal and identify its lines in the detailed log.
            for handler in logger.handlers:
                if isinstance(handler, logging.FileHandler) and not isinstance(handler, RotatingFileHandler):
                    for line in detail.splitlines():
                        record = logger.makeRecord(logger.name, logging.INFO, "", 0, "dcm2niix: %s", (line,), None)
                        handler.handle(record)

    pool = futures.ThreadPoolExecutor(max_workers=cfg.workers)
    jobs = [pool.submit(process_subject, items, cfg, phase, copy.deepcopy({k: v for k, v in state.data["sessions"].items() if k.startswith(sid + "/")}), events, stop) for sid, items in tasks.items()]
    save_failed, stop_logged = False, False
    try:
        while any(not job.done() for job in jobs) or not events.empty():
            try:
                accept(events.get(timeout=0.5))
            except queue.Empty:
                pass
            if stop.is_set() and not stop_logged:
                logger.warning("Stop requested; stopping workers. Completed sessions remain checkpointed")
                stop_logged = True
            if time.monotonic() - last_progress >= 30:
                logger.info("Progress: %s/%s work items finished; %ss elapsed", counts["completed"] + counts["duplicate"] + counts["failed"], pending, int(time.monotonic()-started))
                last_progress = time.monotonic()
            if time.monotonic() - last_report >= 15:
                reports.reports(state, cfg, pairs, logger)
                last_report = time.monotonic()
        for job in jobs:
            job.result()
    finally:
        stop.set()
        pool.shutdown(wait=True, cancel_futures=True)
        while not events.empty():
            accept(events.get_nowait())
        # Attempted, not guaranteed: the journals already hold every result.
        try:
            state.flush()
        except OSError as e:
            save_failed = True
            logger.error("Could not save state at the end of the run; the journals keep every result: %s", e)
        reports.reports(state, cfg, pairs, logger)
    if phase == "prepare":
        # Each set-aside folder's CSV and the record (0.20.0), from the ZIPs there now; it returns the places the
        # record knew that hold no ZIP now, whose subject folders may be empty.
        try:
            moved += setaside.finish(cfg, state, ids, pairs, logger)
        except (OSError, ValueError) as e:
            logger.warning("Could not list the set-aside ZIPs in their folders' CSVs (%s); the next run does",
                           type(e).__name__)
    else:
        try:
            scan_info.finish(cfg, state)
        except (OSError, ValueError, EOFError, KeyError, TypeError, AttributeError) as e:
            save_failed = True
            logger.error("Could not refresh the scan CSVs (%s); the next convert run retries", type(e).__name__)
    if moved:
        # After the workers, so no folder is deleted while a ZIP in it is still being worked on.
        prepare.remove_emptied_folders(cfg, moved, logger)
    if moves:
        try:
            naming.follow_moves(cfg, moves)
        except (OSError, ValueError) as e:
            logger.warning("Could not update %s for the ZIPs set aside: %s; their headers are read again when "
                           "needed", cfg.reports / naming.CACHE, e)
    aside = sum(setaside.moves_to(d[3], prepare.DUPLICATES) for d in duplicates)
    if duplicates:
        stays = len(duplicates) - aside
        logger.info("Set aside %s duplicate%s in %s (copies of prepared sessions; delete them)%s", aside,
                    "" if aside == 1 else "s", cfg.uploads / prepare.DUPLICATES,
                    f"; {stays} stay{'s' if stays == 1 else ''} where {'it is' if stays == 1 else 'they are'} "
                    "(see the lines above)" if stays else "")
    terminated, interrupted = stopper.signum == signal.SIGTERM, stopper.signum is not None
    unresolved = reports.unresolved(state)
    outcome = ("terminated" if terminated else "interrupted" if interrupted
               else "issues" if unresolved or counts["failed"] or counts["held"] or save_failed else "ok")
    elapsed = round(time.monotonic()-started, 2)
    summary.update(counts, outcome=outcome, unresolved=unresolved)
    logger.info("RUN %s END outcome=%s completed=%s cached=%s duplicates=%s failed=%s held=%s unresolved=%s elapsed=%ss", run_id, outcome, counts["completed"], counts["cached"], counts["duplicate"], counts["failed"], counts["held"], unresolved, elapsed)
    # Unresolved issues of every stage count toward each run's exit code; this says whose they are.
    logger.info("Unresolved issues by stage: %s", reports.unresolved_by_stage(state))
    logger.info("Read %s first; unresolved problems: %s", cfg.reports / "pipeline.log", cfg.reports / "issues.csv")
    return 143 if terminated else 130 if interrupted else 2 if outcome != "ok" else 0
