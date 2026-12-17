"""From a checked copy to a release (export, 0.25.0): the manifest, the key's place in the order, and the recorded QC
approval of a defaced release.

An export without defacing is put in place at once, and its key (with --renumber) is written after it. A defaced one,
always in public mode, is never released by the run that builds it:

1. The build ends with the checked release in <parent>/.awaiting_qc_<name>, owner-only, and the outcome awaiting_qc.
   The run's private report holds release.json (what waits, where, and the SHA-256 of manifest.csv, the list of every
   file the final check passed) and, with a key, key_pending.csv, the key as the approval will write it. Beside the key
   a marker, .<key>.awaiting_qc, names the run.
2. export --approve RUN_ID --approved-by NAME compares the waiting folder with the manifest (every file's size and
   SHA-256, no file or folder added or removed), renames it to the output folder, writes the key, and records the
   approval in approval.json: who, when, the manifest's SHA-256 and whether QC pages were drawn.
3. export --discard RUN_ID removes the waiting release and the pending key, and records that.

One waiting release per key: while the marker is there, an export with that key is refused. Two waiting releases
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
    roots from using one key. Nothing without a key."""
    if key is None:
        yield
        return
    with _held(key_lock_path(key), "another export is using the --key file: wait until it ends"):
        yield


@contextlib.contextmanager
def _held(path, busy):
    lock = locks.ProjectLock(path)
    try:
        with fsutil.private_umask():
            lock.__enter__()
    except RuntimeError:
        raise locks.LockBusy(busy) from None
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def check_private(key, export_reports):
    """Refuses an existing key or report folder that others can read, with the command that fixes it (POSIX)."""
    for path, mode, what in ((key, 600, "the --key file"), (export_reports, 700, "the export report folder")):
        if path is not None and path.exists() and fsutil.others_can_read(path):
            raise ValueError(f"{what} can be read by other users: run chmod {mode} {shlex.quote(str(path))}")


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


def command(action, run_id, export_reports):
    """The command that approves or discards a run, ready to paste."""
    by = " --approved-by NAME" if action == "approve" else ""
    root = shlex.quote(str(Path(export_reports).parent)) if os.name != "nt" else f'"{Path(export_reports).parent}"'
    return f"mri-dicom-pipeline export --{action} {run_id}{by} --report-root {root}"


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
    there is never a release whose labels no key explains; the old key is as it was."""
    try:
        labels.write_key(cfg_key, data)
    except BaseException:
        fsutil.retry_locked(lambda: output.rename(back))
        raise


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


def settle(cfg):
    """export --approve or --discard: the exit code."""
    found = find(cfg.export_reports, cfg.approve or cfg.discard)
    if found is None:
        raise ValueError(f"no run {cfg.approve or cfg.discard} with a release under {cfg.export_reports}: check the "
                         "run ID, and give the --report-root the export was given")
    report, record = found
    if record.get("format") != FORMAT:
        raise ValueError("release.json was written by another version of mri-dicom-pipeline")
    key = Path(record["key"]) if record["key"] is not None else None
    with key_lock(key), fsutil.private_umask() as umask, _held(
            report / ".release.lock", "another command is approving or discarding this run"):
        record = fsutil.read_json(report / RECORD)  # again, now that no other command can change it
        if record["state"] != AWAITING:
            raise ValueError(f"run {record['run_id']} is already {record['state']}")
        check_private(key, None)
        return (approve if cfg.approve else discard)(cfg, report, record, key, umask)


def _manifest(report, record):
    raw = fsutil.retry_locked((report / MANIFEST).read_bytes)
    if hashlib.sha256(raw).hexdigest() != record["manifest_sha256"]:
        raise ValueError("manifest.csv is not the one the final check passed: discard the run and export again")
    return list(csv.DictReader(raw.decode("utf-8").splitlines()))


def _place(record):
    """(waiting folder, output folder, whether an interrupted approval already renamed the one to the other)."""
    waiting, output = Path(record["waiting"]), Path(record["output"])
    return waiting, output, not waiting.exists() and output.is_dir() and any(output.iterdir())


def approve(cfg, report, record, key, umask):
    waiting, output, moved = _place(record)
    if not moved and not waiting.is_dir():
        raise ValueError(f"the waiting release is gone from {waiting}: discard the run and export again")
    if not moved and output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError(f"{output} exists and is not an empty folder")
    rows = _manifest(report, record)
    differ = differences(output if moved else waiting, rows)
    if any(differ.values()):
        raise ValueError("the waiting release is not what the final check passed ("
                         + ", ".join(f"{n} {what}" for what, n in differ.items() if n)
                         + "): nothing was released; discard the run and export again")
    pending, written = None, False
    if key is not None:
        pending = (report / PENDING_KEY).read_bytes()
        if hashlib.sha256(pending).hexdigest() != record["pending_key_sha256"]:
            raise ValueError("key_pending.csv has changed since the export: discard the run and export again")
        now = _digest(key)
        written = now == record["pending_key_sha256"]
        if not written and now != record["key_sha256"]:
            raise ValueError("the --key file has changed since the export: discard the run and export again")
    if not moved:
        fsutil.ordinary_contents(waiting, umask)
        if output.exists():
            fsutil.retry_locked(output.rmdir)
        fsutil.retry_locked(lambda: waiting.rename(output))
    if pending is not None and not written:
        write_key_last(key, pending, output, waiting)
    fsutil.ordinary_folder(output, umask)
    qc = record["qc"]
    fsutil.atomic_json(report / APPROVAL, {
        "run_id": record["run_id"], "approved_by": cfg.approved_by, "approved": _now(),
        "manifest_sha256": record["manifest_sha256"], "files": record["files"], "qc_pages_drawn": qc["pages"] > 0,
        "qc": qc, "output": str(output), "package_version": __version__}, indent=1)
    _close(report, record, key, APPROVED)
    print(f"Approved run {record['run_id']}: {_n(len(rows), 'file')} as the final check passed them.\n"
          + ("" if qc["pages"] else "No QC page was drawn for this release; the approval records that.\n")
          + (f"The key is written: {key}\n" if key is not None else "") + f"Released: {output}", flush=True)
    return 0


def discard(cfg, report, record, key, umask):
    waiting, output, moved = _place(record)
    if moved and not any(differences(output, _manifest(report, record)).values()):
        raise ValueError(f"an approval of run {record['run_id']} was interrupted after the release was put in place: "
                         "run --approve again to finish it")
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
    """The sources (as files.csv names them) of the scans --withhold lists by their names in --withhold-run's export.
    A name that run did not give a scan refuses the export: a typing error must not release a rejected scan."""
    found = find(cfg.export_reports, cfg.withhold_run, "options.json")
    if found is None:
        raise ValueError(f"--withhold-run: no export run {cfg.withhold_run} under {cfg.export_reports}")
    with (found[0] / "files.csv").open(newline="", encoding="utf-8") as f:
        sources = {r["export"]: r["source"] for r in csv.DictReader(f) if r["kind"] == "data"}
    listed = measure.read_table(measure.read_bytes(cfg.withhold, "--withhold"), "--withhold",
                                {"name": ("export_name", "--withhold")})
    names = {r["name"] for r in listed["rows"] if r["name"]}
    if not names:
        raise ValueError("--withhold: the file names no scan")
    unknown = len(names - set(sources))
    if unknown:
        raise ValueError(f"{_n(unknown, 'name')} of the --withhold file {'is' if unknown == 1 else 'are'} not a scan "
                         "in that run's files.csv (the export column, with its folders)")
    return {sources[name] for name in names}
