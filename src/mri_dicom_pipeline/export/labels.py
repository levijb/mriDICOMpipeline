"""Subject labels, the key, and session numbers (export, 0.18.0).

With --renumber, and always in public mode, every exported subject gets a new label, sub-001, sub-002, ..., and the
key (--key FILE, two columns: study_code, export_label) maps it to the study code. The key is private: it never goes
into the export, and the run refuses a key inside the export or the BIDS root (config.configure_export).

- An existing key's labels are reused, so a later export to the same recipient keeps each subject's label. A subject
  in the key but not in this export keeps its number: the key has no gaps, but one export can skip numbers.
- New subjects get the next free numbers, in a random order (secrets.SystemRandom), so a label says nothing about the
  study code it replaces. Each label is zero-padded to three digits, or more from 1000 on, when it is made, and never
  padded again.
- A new label never equals a study code, as text or as a number (0.25.0): with a code 1 or 001, the first label is
  sub-002. The codes are those of every subject folder in the BIDS root, exported or not, and of the key. A number
  passed over is a row of the key too, its study code "(not used)", so the key still has no gap and a lost row is
  still found. A key whose label is a study code is refused.
- The key is written last, once the release is in place (release.write_key_last), through a temporary file beside it.

Without --renumber (collaborator mode) the labels are the study codes, and no key is read or written.
"""

from __future__ import annotations

import csv
import io
import os
from pathlib import Path
import re
from secrets import SystemRandom
import uuid

from .. import fsutil
from ..review.apply import cell_number
from ..summarize import measure

HEADER = ["study_code", "export_label"]
LABEL = re.compile(r"sub-([0-9]+)")
NOT_USED = "(not used)"  # no subject ID: roster.valid_id allows no bracket or space


def _n(n, word, words=None):
    return f"{n} {word if n == 1 else words or word + 's'}"


def _numbers(codes):
    """The numbers study codes hold: no label may be one of them."""
    return {cell_number(code) for code in codes if code != NOT_USED} - {None}


def read_key(path, subjects):
    """The key's rows [(study code as written, label number, label text)], checked, and {subject: label text} for the
    subjects (every code of the root) it names (a code matches as text, or as an equal number, as summarize matches
    a measure's subjects: a spreadsheet can drop leading zeros). An empty list when the file doesn't exist."""
    path = Path(path)
    if not path.exists():
        return {"rows": [], "by_subject": {}}
    table = measure.read_table(measure.read_bytes(path, "--key"), "--key",
                               {"code": (HEADER[0], "--key"), "label": (HEADER[1], "--key")})
    if table["header"] != HEADER:
        raise ValueError("the --key file's header must be exactly study_code,export_label")
    rows, blank, malformed = [], 0, 0
    for r in table["rows"]:
        found = LABEL.fullmatch(r["label"])
        if not r["code"] or not r["label"]:
            blank += 1
        elif not found:
            malformed += 1
        else:
            rows.append((r["code"], int(found[1]), found[1]))
    if blank:
        raise ValueError(f"{_n(blank, 'row')} of the --key file {'lacks' if blank == 1 else 'lack'} a study code or "
                         "a label")
    if malformed:
        raise ValueError(f"{_n(malformed, 'label')} of the --key file {'is' if malformed == 1 else 'are'} not sub- "
                         "and digits")
    codes = [code for code, _, _ in rows if code != NOT_USED]
    numbers = sorted(number for _, number, _ in rows)
    if len(set(codes)) < len(codes):
        raise ValueError(f"{_n(len(codes) - len(set(codes)), 'study code')} of the --key file "
                         f"{'appears' if len(codes) - len(set(codes)) == 1 else 'appear'} twice")
    if len(set(numbers)) < len(numbers):
        raise ValueError("a label of the --key file appears twice")
    if numbers != list(range(1, len(numbers) + 1)):
        raise ValueError("the --key file's labels are not numbered 1 to N without gaps")
    taken = _numbers([*subjects, *codes])
    clash = sum(number in taken for code, number, _ in rows if code != NOT_USED)
    if clash:
        raise ValueError(f"{_n(clash, 'label')} of the --key file {'is' if clash == 1 else 'are'} also a study code, "
                         "so a release would show the code: give a new --key file, which gives every subject a new "
                         "label, and tell whoever has an earlier export")
    found = measure.index(subjects)
    by_subject, many = {}, 0
    for code, _, label in rows:
        matched = measure.matches(code, found)
        if len(matched) > 1:
            many += 1
        for subject in matched:
            by_subject.setdefault(subject, []).append(label)
    if many:
        raise ValueError(f"{_n(many, 'study code')} of the --key file "
                         f"{'matches' if many == 1 else 'each match'} more than one subject of the BIDS root (as text "
                         "or as numbers): make them unique")
    twice = sum(len(labels) > 1 for labels in by_subject.values())
    if twice:
        raise ValueError(f"{_n(twice, 'subject')} of the BIDS root {'matches' if twice == 1 else 'match'} two rows of "
                         "the --key file (as text or as numbers): make them unique")
    return {"rows": rows, "by_subject": {s: labels[0] for s, labels in by_subject.items()}}


def assign(codes, key, root_codes=()):
    """{study code: label text} for the exported codes, the key's rows after this export, and the counts of labels
    reused and made. key: read_key's, or None without --renumber, when the labels are the codes. root_codes: every
    study code of the BIDS root; no new label equals one, nor a code of the key."""
    if key is None:
        return {code: code for code in codes}, None, {"reused": 0, "made": 0}
    labels = {code: key["by_subject"][code] for code in codes if code in key["by_subject"]}
    new = sorted(code for code in codes if code not in labels)
    SystemRandom().shuffle(new)
    rows = list(key["rows"])
    taken = _numbers([*root_codes, *codes, *(code for code, _, _ in rows)])
    for code in new:
        while len(rows) + 1 in taken:
            rows.append((NOT_USED, len(rows) + 1, f"{len(rows) + 1:03d}"))
        labels[code] = f"{len(rows) + 1:03d}"
        rows.append((code, len(rows) + 1, labels[code]))
    return labels, rows, {"reused": len(codes) - len(new), "made": len(new)}


def key_text(rows):
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(HEADER)
    for code, _, label in sorted(rows, key=lambda r: r[1]):
        writer.writerow([code, "sub-" + label])
    return buffer.getvalue().encode("utf-8")


def write_key(path, data):
    """The key (key_text's bytes), as a new file beside the old one, synced and then put in its place. Since 0.27.0 it
    gets its folder's group and mode 0640, as the owner keeps the key in a lab folder (fsutil.share_with_group). Returns
    False when the group could not be set: the key is then owner-only (0600), and the caller says so."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(".tmp_" + uuid.uuid4().hex[:12])
    try:
        with fsutil.private_umask(), temp.open("wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        fsutil.owner_only(temp)
        shared = fsutil.share_with_group(temp, path.parent)
        fsutil.retry_locked(lambda: os.replace(temp, path))
    finally:
        temp.unlink(missing_ok=True)
    return shared


def sessions(visits):
    """{(code, session label): "01", ...}: each subject's exported visits numbered in date order, zero-padded to two
    digits, or more when a subject has 100 visits or more; one width for the whole export, so the names sort."""
    by_subject = {}
    for v in visits:
        by_subject.setdefault(v["code"], []).append(v)
    width = max([2] + [len(str(len(own))) for own in by_subject.values()])
    numbers = {}
    for own in by_subject.values():
        for k, v in enumerate(sorted(own, key=lambda v: v["day"]), 1):
            numbers[(v["code"], v["session"])] = f"{k:0{width}d}"
    return numbers
