"""From a checked copy to a release (export, 0.25.0): the manifest, the key's place in the order, and the recorded QC
approval of a defaced release.

An export without defacing is put in place at once, and its key (with --renumber) is written after it. A defaced one,
always in public mode, is never released by the run that builds it:

1. The build ends with the checked release in <parent>/.awaiting_qc_<name>, owner-only, and the outcome awaiting_qc.
   The run's private report holds release.json (what waits, where, and the SHA-256 of manifest.csv, the list of every
   file the final check passed) and, with a key, key_pending.csv, the key as the approval will write it. Beside the key
   a marker, .<key>.awaiting_qc, names the run.
2. The QC (0.27.0, sheets.py and decisions.py): flagged sessions with their full pages and contact sheets for every
   other session, made at the end of the build or with export --qc-sheets RUN_ID; a decision recorded for each sheet
   and page (--approve or --reject with --sheet or --page); --qc-status counts them.
3. export --approve RUN_ID --approved-by NAME, once every sheet and flagged page is approved and nothing was rejected
   (decisions.gate), compares the waiting folder with the manifest (every file's size and SHA-256, no file or folder
   added or removed), renames it to the output folder, writes the key, and records the approval in approval.json: who,
   when, the manifest's SHA-256, whether QC pages were drawn, and every decision.
4. export --discard RUN_ID removes the waiting release and the pending key, and records that.

The key (0.27.0) lives in a lab folder: it, its lock and its marker get the folder's group and mode 0640
(fsutil.share_with_group). A key that users outside its group can read is refused; a folder they can read is warned
about. One waiting release per key: while the marker is there, an export with that key is refused. Two waiting releases
built from one key would give one new label to two subjects. An approval that was interrupted is finished by running it
again: a release already in place is compared with the manifest, and a key already written is recognised.

--withhold leaves out scans the owner rejected, by the names an earlier run gave them (withheld). The names belong to
that run: a discarded run writes no key, so the next build draws new labels, and sub-003 is then another subject. So
--withhold-run names the run, and each name is turned into its source through that run's private files.csv.
"""

from __future__ import annotations

import contextlib
import csv
from datetime import datetime
import hashlib
import os
from pathlib import Path
import shlex
import signal

from .. import __version__, fsutil, locks, reports
from ..summarize import measure
from . import labels

FORMAT = 1
RECORD, APPROVAL, PENDING_KEY, MANIFEST = "release.json", "approval.json", "key_pending.csv", "manifest.csv"
MANIFEST_FIELDS = ["export", "kind", "size", "sha256"]
AWAITING, APPROVED, DISCARDED = "awaiting_qc", "approved", "discarded"


def _n(n, word):
    return f"{n:,} {word}{'' if n == 1 else 's'}"


# ---- names, locks and permissions --------------------------------------------------------------------------------

def key_lock_path(key):
    return Path(key).with_name(f".{Path(key).name}.lock")


def marker_path(key):
    return Path(key).with_name(f".{Path(key).name}.awaiting_qc")


@contextlib.contextmanager
def key_lock(key):
    """The key's own lock, for a whole export or approval: the BIDS root's lock does not keep two exports of two
    roots from using one key. Nothing without a key. The lock file gets the key's folder's group (0.27.0)."""
    if key is None:
        yield
        return
    with _held(key_lock_path(key), "another export is using the --key file: wait until it ends", Path(key).parent):
        yield


@contextlib.contextmanager
def _held(path, busy, shared=None):
    lock = locks.ProjectLock(path)
    try:
        with fsutil.private_umask():
            lock.__enter__()
    except RuntimeError:
        raise locks.LockBusy(busy) from None
    if shared is not None:
        try:
            fsutil.share_with_group(path, shared)
        except OSError:
            pass  # another user's lock file: it keeps its mode
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def check_private(key, export_reports):
    """Refuses, with the command that fixes it (POSIX), an existing key file that users outside its group can read
    (0.27.0: its group may, as the owner keeps it in a lab folder), or a report folder that anyone but its owner can
    read."""
    if key is not None and key.exists() and fsutil.outside_group(key):
        raise ValueError(f"the --key file can be read by users outside its group: run chmod 640 {_quote(key)}")
    if export_reports is not None and export_reports.exists() and fsutil.others_can_read(export_reports):
        raise ValueError(f"the export report folder can be read by other users: run chmod 700 {_quote(export_reports)}")


def key_folder_warning(key):
    """The warning for a key whose folder users outside its group can read (0.27.0), or None."""
    folder = Path(key).parent if key is not None else None
    if folder is not None and folder.is_dir() and fsutil.world_can_read(folder):
        return (f"Warning: the --key file's folder can be read by users outside its group; the key is meant for a lab "
                f"folder that only the lab group can read: chmod o-rwx {_quote(folder)}")
    return None


def _quote(path):
    return shlex.quote(str(path))


def check_waiting(key):
    """Refuses a key that a waiting release was built from."""
    marker = marker_path(key)
    if not marker.exists():
        return
    try:
        waits = fsutil.read_json(marker)
        run, folder = waits["run_id"], waits["reports"]
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError(f"a release built from this --key file waits for its QC approval, but {marker} can't be "
                         "read") from None
    raise ValueError(f"run {run} built a release from this --key file that waits for its QC approval: first run "
                     f"{command('approve', run, folder)}, or {command('discard', run, folder)}")


def command(action, run_id, export_reports, item=""):
    """The command that does an action for a run (approve, discard, reject, qc-sheets or qc-status), ready to paste;
    item: ' --sheet N' or ' --page LABEL' for one decision."""
    extra = {"approve": " --approved-by NAME", "reject": " --reason TEXT"}.get(action, "")
    root = shlex.quote(str(Path(export_reports).parent)) if os.name != "nt" else f'"{Path(export_reports).parent}"'
    return f"mri-dicom-pipeline export --{action} {run_id}{item}{extra} --report-root {root}"


# ---- the manifest ------------------------------------------------------------------------------------------------

def inventory(folder, kinds=None):
    """manifest.csv's rows for a folder: each file's path, kind, size and SHA-256, in path order. A link is refused."""
    folder, rows = Path(folder), []
    for path in folder.rglob("*"):
        if path.is_symlink():
            raise ValueError("the release holds a link")
        if path.is_file():
            rel = path.relative_to(folder).as_posix()
            rows.append({"export": rel, "kind": (kinds or {}).get(rel, "table"), "size": str(path.stat().st_size),
                         "sha256": fsutil.sha256(path)})
    return sorted(rows, key=lambda r: r["export"])


def write_manifest(report, rows):
    """manifest.csv, every run's list of the files it released (none when it released nothing); its SHA-256."""
    return reports.write_csv(report / MANIFEST, rows, MANIFEST_FIELDS)


def differences(folder, rows):
    """How many files and folders of folder differ from the manifest's rows: added, removed or changed."""
    planned = {r["export"]: (r["size"], r["sha256"]) for r in rows}
    found = {r["export"]: (r["size"], r["sha256"]) for r in inventory(folder)}
    parents = {p.as_posix() for rel in planned for p in Path(rel).parents} - {"."}
    folders = {p.relative_to(folder).as_posix() for p in Path(folder).rglob("*") if p.is_dir()}
    return {"added": len(set(found) - set(planned)) + len(folders - parents),
            "removed": len(set(planned) - set(found)),
            "changed": sum(found[rel] != planned[rel] for rel in set(found) & set(planned))}


# ---- putting a release in place ----------------------------------------------------------------------------------

def write_key_last(cfg_key, data, output, back):
    """The key, once the release is at output. When it can't be written the release goes back to the folder back, so
    there is never a release whose labels no key explains; the old key is as it was. Returns labels.write_key's
    answer: False when the key could not get its folder's group, and stays owner-only."""
    try:
        return labels.write_key(cfg_key, data)
    except BaseException:
        fsutil.retry_locked(lambda: output.rename(back))
        raise


NOT_SHARED = "The key could not be given its folder's group (you are not in it), so it is owner-only (0600)"


def record_waiting(report, cfg, manifest_sha256, files, key_text, qc):
    """release.json, key_pending.csv and the key's marker, written before the checked copy takes its waiting name."""
    if key_text is not None:
        (report / PENDING_KEY).write_bytes(key_text)
    fsutil.atomic_json(report / RECORD, {
        "format": FORMAT, "run_id": cfg.run_id, "state": AWAITING, "package_version": __version__,
        "output": str(cfg.output), "waiting": str(fsutil.waiting_name(cfg.output)),
        "manifest_sha256": manifest_sha256, "files": files, "qc": qc,
        "key": str(cfg.key) if cfg.key is not None else None, "key_sha256": _digest(cfg.key),
        "pending_key_sha256": hashlib.sha256(key_text).hexdigest() if key_text is not None else None}, indent=1)
    if cfg.key is not None:
        with fsutil.private_umask():
            fsutil.atomic_json(marker_path(cfg.key), {"run_id": cfg.run_id, "reports": str(cfg.export_reports)})
        fsutil.share_with_group(marker_path(cfg.key), cfg.key.parent)


def forget_waiting(key):
    if key is not None:
        marker_path(key).unlink(missing_ok=True)


def _digest(path):
    """The SHA-256 of a file, or None when there is none."""
    if path is None or not Path(path).exists():
        return None
    return hashlib.sha256(fsutil.retry_locked(Path(path).read_bytes)).hexdigest()


# ---- approve and discard -----------------------------------------------------------------------------------------

def find(export_reports, run_id, name=RECORD):
    """(report folder, the JSON file name in it) of one run, or None. A report that a killed run left unfinished
    (.building_) is found too, so its release can be discarded."""
    folders = sorted(Path(export_reports).iterdir()) if Path(export_reports).is_dir() else []
    for folder in folders:
        try:
            data = fsutil.read_json(folder / name)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("run_id") == run_id:
            return folder, data
    return None


def releases(export_reports, mode):
    """How many releases of a mode (dua or public) the report root records (0.27.0, the default name's N): runs whose
    outcome was ok, and defaced runs whose release was approved."""
    folders = sorted(Path(export_reports).iterdir()) if Path(export_reports).is_dir() else []
    count = 0
    for folder in folders:
        if folder.name.startswith("."):
            continue
        try:
            options = fsutil.read_json(folder / "options.json")
            if options.get("options", {}).get("mode") != mode:
                continue
            count += options.get("outcome") == "ok" or (
                (folder / RECORD).is_file() and fsutil.read_json(folder / RECORD).get("state") == APPROVED)
        except (OSError, ValueError, AttributeError):
            continue
    return count


def settle(cfg, stopper=None):
    """export --approve, --reject, --discard, --qc-sheets or --qc-status (cfg.settle, for the run cfg.run): the exit
    code. A decision on one sheet or page and --qc-sheets take the run's own lock; a release or a discard the key's
    too."""
    from . import decisions
    found = find(cfg.export_reports, cfg.run)
    if found is None:
        raise ValueError(f"no run {cfg.run} with a release under {cfg.export_reports}: check the run ID, and give the "
                         "--report-root the export was given")
    report, record = found
    if record.get("format") != FORMAT:
        raise ValueError("release.json was written by another version of mri-dicom-pipeline")

    def run_command(action, item=""):
        return command(action, record["run_id"], cfg.export_reports, item)
    if cfg.settle == "qc_status":
        return decisions.status(report, record, run_command)
    one = cfg.settle == "reject" or (cfg.settle == "approve" and (cfg.sheet is not None or cfg.page is not None))
    key = Path(record["key"]) if record["key"] is not None and not one and cfg.settle != "qc_sheets" else None
    with key_lock(key), fsutil.private_umask() as umask, _held(
            report / ".release.lock", "another command is working on this run: wait until it ends"):
        record = fsutil.read_json(report / RECORD)  # again, now that no other command can change it
        if record["state"] != AWAITING:
            raise ValueError(f"run {record['run_id']} is already {record['state']}")
        if one:
            return decisions.record(cfg, report, record, run_command)
        if cfg.settle == "qc_sheets":
            return _qc_sheets(cfg, report, record, stopper, run_command)
        check_private(key, None)
        warning = key_folder_warning(key)
        if warning:
            print(warning, flush=True)
        return (approve if cfg.settle == "approve" else discard)(cfg, report, record, key, umask, run_command)


def _qc_sheets(cfg, report, record, stopper, run_command):
    """export --qc-sheets: the flagged sessions, their pages and the contact sheets of a waiting run, made again or for
    the first time (a run built by 0.25.0 or 0.26.0); only the report's qc/ folder is written."""
    from . import deface, sheets
    lacking = sheets.available()
    if lacking:
        raise ValueError(lacking)
    try:
        counts = sheets.make(report, record, cfg.workers, stopper.event if stopper is not None else None)
    except deface.Stopped:
        print("Stopped; the contact sheets are as they were.", flush=True)
        return 143 if stopper is not None and stopper.signum == signal.SIGTERM else 130
    print(review_lines(counts, report / "qc", run_command), flush=True)
    return 0


def review_lines(counts, qc_folder, run_command):
    """The console's lines on a run's sheets and flagged pages, and the commands that record the decisions."""
    from . import sheets
    n = sheets._n
    lines = [f"Contact sheets: {n(counts['sheets'], 'sheet')} of {n(counts['on_sheets'], 'session')} "
             f"({n(counts['scans'], 'scan')}), in {qc_folder / 'sheets'}",
             f"Flagged: {n(counts['flagged'], 'session')}, each with its full QC page in {qc_folder / 'flagged'} "
             "(qc/flagged.csv says why)" + (f"; {counts['pages_missing']:,} could not be drawn"
                                           if counts["pages_missing"] else ""),
             "Look at every sheet and every flagged page, and record a decision for each:",
             "  " + run_command("approve", " --sheet N"),
             "  " + run_command("approve", " --page sub-LABEL/ses-NN"),
             "  " + run_command("reject", " --sheet N") + "   (or --page; a rejection is final for the run)",
             "  " + run_command("qc-status") + "   (counts what waits)"]
    return "\n".join(lines)


def manifest_rows(report, record):
    """manifest.csv's rows, checked against the SHA-256 release.json recorded."""
    return _manifest(report, record)


def _manifest(report, record):
    raw = fsutil.retry_locked((report / MANIFEST).read_bytes)
    if hashlib.sha256(raw).hexdigest() != record["manifest_sha256"]:
        raise ValueError("manifest.csv is not the one the final check passed: discard the run and export again")
    return list(csv.DictReader(raw.decode("utf-8").splitlines()))


def _place(record):
    """(waiting folder, output folder, whether an interrupted approval already renamed the one to the other)."""
    waiting, output = Path(record["waiting"]), Path(record["output"])
    return waiting, output, not waiting.exists() and output.is_dir() and any(output.iterdir())


def _in_place(output, why):
    """The refusal of --approve and --discard when an interrupted approval already moved the release (0.29.5): both name
    the way out that always works, never each other alone."""
    return ValueError(f"the release is already in place at {output}, but {why}: put that back as it was and run --approve "
                      "again to finish it. If that can't be done, or it is another release or not wanted, move that "
                      "folder away and run --discard")


def _another_runs(report, record, output):
    """Whether output holds the release of another run of this report root, approved into it: a run of the same data
    without a key writes the same scans. Files added to it since don't count. A run approved before this one started is
    not it: an export starts only when its output folder is empty."""
    started = record["run_id"][:15]
    for path in report.parent.glob(f"*/{RECORD}"):
        try:
            other = fsutil.read_json(path)
            settled = other["settled"][:19].replace("-", "").replace(":", "").replace("T", "_")
            if (other["state"], other["output"]) == (APPROVED, record["output"]) and settled > started:
                found = differences(output, _manifest(path.parent, other))
                if not found["removed"] and not found["changed"]:
                    return True
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return False


def _holds(output, rows):
    """Whether output holds this release, whatever else changed in it: a scan of it, byte for byte."""
    for r in rows:
        path = output / r["export"]
        if r["export"].endswith(".nii.gz") and path.is_file() and not path.is_symlink() \
                and path.stat().st_size == int(r["size"]) and fsutil.sha256(path) == r["sha256"]:
            return True
    return False


def approve(cfg, report, record, key, umask, run_command):
    from . import decisions
    waiting, output, moved = _place(record)
    if not moved and not waiting.is_dir():
        raise ValueError(f"the waiting release is gone from {waiting}: discard the run and export again")
    if not moved and output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError(f"{output} exists and is not an empty folder")
    try:
        rows = _manifest(report, record)
    except ValueError:
        if moved:
            raise _in_place(output, "manifest.csv in the run's report has changed") from None
        raise
    review, decided = decisions.gate(report, record, rows, run_command)
    differ = differences(output if moved else waiting, rows)
    if moved and any(differ.values()) and _holds(output, rows):
        raise _in_place(output, "it is not what the final check passed ("
                        + ", ".join(f"{n} {what}" for what, n in differ.items() if n) + ")")
    if any(differ.values()):
        raise ValueError("the waiting release is not what the final check passed ("
                         + ", ".join(f"{n} {what}" for what, n in differ.items() if n)
                         + "): nothing was released; discard the run and export again")
    pending, written = None, False
    if key is not None:
        pending = (report / PENDING_KEY).read_bytes()
        if hashlib.sha256(pending).hexdigest() != record["pending_key_sha256"]:
            if moved:
                raise _in_place(output, "key_pending.csv in the run's report has changed")
            raise ValueError("key_pending.csv has changed since the export: discard the run and export again")
        now = _digest(key)
        written = now == record["pending_key_sha256"]
        if not written and now != record["key_sha256"]:
            if moved:
                raise _in_place(output, "the --key file has changed since the export")
            raise ValueError("the --key file has changed since the export: discard the run and export again")
    if not moved:
        fsutil.ordinary_contents(waiting, umask)
        if output.exists():
            fsutil.retry_locked(output.rmdir)
        fsutil.retry_locked(lambda: waiting.rename(output))
    shared = True
    if pending is not None and not written:
        shared = write_key_last(key, pending, output, waiting)
    fsutil.ordinary_folder(output, umask)
    qc = record["qc"]
    fsutil.atomic_json(report / APPROVAL, {
        "run_id": record["run_id"], "approved_by": cfg.approved_by, "approved": _now(),
        "manifest_sha256": record["manifest_sha256"], "files": record["files"], "qc_pages_drawn": qc["pages"] > 0,
        "qc": qc, "contact_sheets": len(review["sheets"]), "flagged_pages": len(review["pages"]),
        "review_made": review["made"], "review_package_version": review["package_version"], "decisions": decided,
        "output": str(output), "package_version": __version__}, indent=1)
    _close(report, record, key, APPROVED)
    print(f"Approved run {record['run_id']}: {_n(len(rows), 'file')} as the final check passed them, after "
          f"{_n(len(review['sheets']), 'contact sheet')} and {_n(len(review['pages']), 'flagged page')} were "
          "approved.\n"
          + ("" if qc["pages"] else "No QC page was drawn by the build; the approval records that.\n")
          + (f"The key is written: {key}\n" if key is not None else "")
          + ("" if shared else NOT_SHARED + ".\n") + f"Released: {output}", flush=True)
    return 0


def discard(cfg, report, record, key, umask, run_command=None):
    waiting, output, moved = _place(record)
    if moved and not (key is None and _another_runs(report, record, output)):
        try:
            rows = _manifest(report, record)
        except ValueError:
            raise _in_place(output, "manifest.csv in the run's report has changed") from None
        if not any(differences(output, rows).values()):
            raise ValueError(f"an approval of run {record['run_id']} was interrupted after the release was put in "
                             f"place at {output}: run --approve again to finish it. If that is refused, or the "
                             "release is not wanted, move that folder away and run --discard again")
        if _holds(output, rows):  # 0.29.1: its key rows are only in key_pending.csv
            raise _in_place(output, "files in it have changed since")
    if waiting.exists():
        fsutil.remove_tree(waiting, waiting.parent)
    _close(report, record, key, DISCARDED)
    print(f"Discarded run {record['run_id']}: the waiting release is removed, and the key is unchanged.", flush=True)
    return 0


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _close(report, record, key, state):
    """The last step of either: the key's marker, when it names this run, then the record's state, then the pending
    key. A crash in between leaves a run that the same command finishes."""
    if key is not None:
        try:
            ours = fsutil.read_json(marker_path(key)).get("run_id") == record["run_id"]
        except (OSError, ValueError, AttributeError):
            ours = False
        if ours:
            marker_path(key).unlink(missing_ok=True)
    fsutil.atomic_json(report / RECORD, dict(record, state=state, settled=_now()), indent=1)
    (report / PENDING_KEY).unlink(missing_ok=True)


# ---- --withhold ----------------------------------------------------------------------------------------------------

def withheld(cfg):
    """{source: SHA-256 or None} of the scans --withhold lists by their names in --withhold-run's export: the source as
    files.csv names it, and the published scan's content (None for a run before 0.29.1, which did not record it).
    A name that run did not give a scan refuses the export: a typing error must not release a rejected scan."""
    found = find(cfg.export_reports, cfg.withhold_run, "options.json")
    if found is None:
        raise ValueError(f"--withhold-run: no export run {cfg.withhold_run} under {cfg.export_reports}")
    # What that run itself left out stays out: its names are not in files.csv, so the new list can't hold them.
    kept_out = {}
    if (found[0] / "omitted.csv").is_file():
        with (found[0] / "omitted.csv").open(newline="", encoding="utf-8") as f:
            kept_out = {r["source"]: r.get("source_sha256") or None for r in csv.DictReader(f)
                        if r["reason"] == "withheld_at_qc"}
    with (found[0] / "files.csv").open(newline="", encoding="utf-8") as f:
        sources = {r["export"]: (r["source"], r.get("source_sha256") or None)
                   for r in csv.DictReader(f) if r["kind"] == "data"}
    listed = measure.read_table(measure.read_bytes(cfg.withhold, "--withhold"), "--withhold",
                                {"name": ("export_name", "--withhold")})
    names = {r["name"] for r in listed["rows"] if r["name"]}
    if not names:
        raise ValueError("--withhold: the file names no scan")
    unknown = len(names - set(sources))
    if unknown:
        raise ValueError(f"{_n(unknown, 'name')} of the --withhold file {'is' if unknown == 1 else 'are'} not a scan "
                         "in that run's files.csv (the export column, with its folders)")
    return kept_out | dict(sources[name] for name in names)
