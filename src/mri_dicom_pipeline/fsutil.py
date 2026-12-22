"""Filesystem primitives: atomic JSON, hashing, ownership checks and publication."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import time
import uuid

# On Windows a virus scanner or the search indexer briefly opens files that
# were just written. A rename, replace, delete or read of them, or of a folder
# that holds them, then fails with Access denied or a sharing violation; both
# are PermissionError. The operations below retry it for up to this long.
LOCKED_RETRY_SECONDS = 30
MODES = os.name != "nt"  # whether files have POSIX modes; on Windows every mode check below is skipped


def plain_folder(path):
    """A real folder: not a link, and on Windows not a junction or another reparse point."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT


def retry_locked(action):
    """Return action(), retrying while it raises PermissionError, for up to LOCKED_RETRY_SECONDS.

    On Linux and macOS no scanner holds a file open against us: a PermissionError there is about modes and stays, so it
    is raised at once (0.29.4)."""
    deadline, delay = time.monotonic() + LOCKED_RETRY_SECONDS, 0.05
    while True:
        try:
            return action()
        except PermissionError:
            if MODES or time.monotonic() + delay > deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 1.0)


def atomic_json(path, data, indent=None):
    """Write JSON through a temporary file, fsync and replace; compact unless indent is given (files people read)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(".tmp_" + uuid.uuid4().hex[:12])
    try:
        with temp.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=True, separators=(",", ": ") if indent else (",", ":"), indent=indent,
                      allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        retry_locked(lambda: os.replace(temp, path))
    finally:
        temp.unlink(missing_ok=True)


def read_json(path):
    return json.loads(retry_locked(lambda: Path(path).read_text(encoding="utf-8")))


def signature(path):
    s = Path(path).stat()
    return [s.st_size, s.st_mtime_ns]


def sha256(path, stop=None):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(4 * 1024 * 1024), b""):
            if stop is not None and stop.is_set():
                raise InterruptedError("Preparation interrupted")
            h.update(block)
    return h.hexdigest()


def owned(path, root):
    path, root = Path(path).resolve(), Path(root).resolve()
    if path == root or not path.is_relative_to(root):
        raise ValueError(f"Refusing operation outside owned directory: {path}")
    return path


def remove_tree(path, root):
    path = owned(path, root)
    entered = set()

    def make_writable(function, failed, error):
        error = error[1] if isinstance(error, tuple) else error  # onerror (3.11) gives sys.exc_info()
        if isinstance(error, FileNotFoundError):
            return  # already gone, for example removed by the second try below
        # A read-only folder (POSIX) or file (Windows) inside the tree, for example outputs someone
        # protected: the tree is the pipeline's own, so make it writable and retry. Nothing a link points
        # to is touched (SB-28): links are skipped, POSIX files never need it (deleting an entry needs
        # write permission on its folder only), and a Windows file with other hard links is left alone.
        for target in {Path(failed), Path(failed).parent} - {path.parent}:
            try:
                info = target.lstat()
                if stat.S_ISDIR(info.st_mode):
                    target.chmod(info.st_mode | stat.S_IRWXU)
                elif os.name == "nt" and stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    target.chmod(info.st_mode | stat.S_IWRITE)
            except OSError:
                pass
        if function in (os.unlink, os.remove, os.rmdir):
            function(failed)
        elif failed in entered:
            raise error
        else:
            # The folder could not be opened or listed (os.open, os.scandir): those can't be called again with the
            # path alone, so the folder is removed anew, once (0.29.4).
            entered.add(failed)
            shutil.rmtree(failed, **hook)

    hook = {"onexc": make_writable} if sys.version_info >= (3, 12) else {"onerror": make_writable}
    if path.exists():
        retry_locked(lambda: shutil.rmtree(path, **hook))


@contextlib.contextmanager
def new_folder(root, stem):
    """A new folder root/<stem>, or root/<stem>_2 and so on when that name is taken, for a command's dated report
    folder (review, cohort, summarize). It is built as root/.building_<name>: yields (building folder, name), and
    renames it when the block ends; any exception, a stop included, removes it instead."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    name, k = stem, 1
    while (root / name).exists() or (root / f".building_{name}").exists():
        k += 1
        name = f"{stem}_{k}"
    building = root / f".building_{name}"
    building.mkdir()
    try:
        yield building, name
        retry_locked(lambda: building.rename(root / name))
    except BaseException:
        remove_tree(building, root)
        raise


def building_name(destination):
    """The folder building() builds destination in: <parent>/.building_<name>."""
    destination = Path(destination)
    return destination.with_name(".building_" + destination.name)


def waiting_name(destination):
    """Where a defaced export waits for its QC approval (0.25.0): <parent>/.awaiting_qc_<name>."""
    destination = Path(destination)
    return destination.with_name(".awaiting_qc_" + destination.name)


@contextlib.contextmanager
def private_umask():
    """Everything the process creates meanwhile is for its owner only (export, 0.25.0). Yields the umask before."""
    if not MODES:
        yield 0
        return
    before = os.umask(0o077)
    try:
        yield before
    finally:
        os.umask(before)


def others_can_read(path):
    """Whether the group or other users have any permission on a file or folder."""
    return MODES and bool(stat.S_IMODE(os.stat(path).st_mode) & 0o077)


def world_can_read(path):
    """Whether users outside the group can read a file or list a folder (0.27.0: the key and its folder)."""
    return MODES and bool(stat.S_IMODE(os.stat(path).st_mode) & 0o004)


def outside_group(path):
    """Whether users outside the group have any permission on a file."""
    return MODES and bool(stat.S_IMODE(os.stat(path).st_mode) & 0o007)


def share_with_group(path, folder):
    """Gives a file its folder's group and mode 0640 (0.27.0: the key, its lock and its marker in a lab folder): the
    group first, while the file is still 0600, so it is never readable by another group. True when done; False when
    the group can't be set (the user is not in the folder's group): the file then stays 0600."""
    if not MODES:
        return True
    path = Path(path)
    try:
        os.chown(path, -1, os.stat(folder).st_gid)
    except OSError:
        path.chmod(0o600)
        return False
    path.chmod(0o640)
    return True


def owner_only(path):
    """Gives a file mode 0600 or a folder 0700, whatever the umask, and checks that the file system kept it."""
    if not MODES:
        return
    path = Path(path)
    path.chmod(0o700 if path.is_dir() else 0o600)
    if others_can_read(path):
        raise OSError(errno.EPERM, "a file or folder can't be made private to its owner here: the file system ignores "
                                   "its mode")


def ordinary_contents(folder, umask):
    """What umask allows for everything inside a folder private_umask made, before it is put in place: the folder's
    own mode keeps it private until ordinary_folder."""
    if MODES:
        for path in Path(folder).rglob("*"):
            path.chmod((0o777 if path.is_dir() else 0o666) & ~umask)


def ordinary_folder(folder, umask):
    if MODES:
        Path(folder).chmod(0o777 & ~umask)


@contextlib.contextmanager
def building(destination, final=None):
    """new_folder's pattern for a fixed name (export, 0.18.0): yields <parent>/.building_<name>, which must not exist.
    When the block ends well, an empty destination folder is removed and the building folder renamed to it, or to
    final (0.25.0, waiting_name), which leaves destination as it is; any exception, a stop included, removes the
    building folder instead."""
    destination = Path(destination)
    parent = destination.parent
    parent.mkdir(parents=True, exist_ok=True)
    folder = building_name(destination)
    folder.mkdir()
    target = destination if final is None else Path(final)
    try:
        yield folder
        if target.exists():
            retry_locked(target.rmdir)  # only an empty folder can be removed
        retry_locked(lambda: folder.rename(target))
    except BaseException:
        remove_tree(folder, parent)
        raise


def swap_names(destination):
    """The sibling .incoming_ and .previous_ paths used to publish destination."""
    destination = Path(destination)
    # Keep swap names short: nested files may already approach Windows limits.
    return (destination.with_name(".incoming_" + uuid.uuid4().hex[:12]),
            destination.with_name(".previous_" + uuid.uuid4().hex[:12]))


def publish_tree(stage, destination, ownership_root, incoming, previous, *, copy_function=None):
    """Copy to a sibling, then swap; retain the previous version until committed.

    The caller picks the swap names (swap_names) and records them in its
    intent first, so crash recovery knows where to look (Q12).
    Returns False when the new folder is in place but the previous one could
    not be deleted (for example a file in it is held open); the caller keeps
    the intent, and reconciliation retries the deletion on later runs.
    """
    destination = owned(destination, ownership_root)
    destination.parent.mkdir(parents=True, exist_ok=True)
    incoming, previous = Path(incoming), Path(previous)
    try:
        try:
            retry_locked(lambda: Path(stage).rename(incoming))
        except OSError as e:
            if e.errno != errno.EXDEV and getattr(e, "winerror", None) != 17:
                raise
            if copy_function is None:
                shutil.copytree(stage, incoming)
            else:
                shutil.copytree(stage, incoming, copy_function=copy_function)
        if destination.exists():
            retry_locked(lambda: destination.rename(previous))
        try:
            retry_locked(lambda: incoming.rename(destination))
        except BaseException:
            if previous.exists():
                retry_locked(lambda: previous.rename(destination))
            raise
        try:
            remove_tree(previous, ownership_root)
        except OSError:
            return False
        return True
    finally:
        remove_tree(incoming, ownership_root)
