"""Subject labels, the key, and session numbers (export, 0.18.0).

With --renumber, and always in public mode, every exported subject gets a new label, sub-001, sub-002, ..., and the
key (--key FILE, two columns: study_code, export_label) maps it to the study code. The key is private: it never goes
into the export, and the run refuses a key inside the export or the BIDS root (config.configure_export).

- An existing key's labels are reused, so a later export to the same recipient keeps each subject's label. A subject
  in the key but not in this export keeps its number: the key has no gaps, but one export can skip numbers.
- New subjects get the next free numbers, in a random order (secrets.SystemRandom), so a label says nothing about the
  study code it replaces. Each label is zero-padded to three digits, or more from 1000 on, when it is made, and never
  padded again.
- The key is written after the leak check passes, before the export is put in place, through a temporary file.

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
from ..summarize import measure

HEADER = ["study_code", "export_label"]
LABEL = re.compile(r"sub-([0-9]+)")


def _n(n, word, words=None):
    return f"{n} {word if n == 1 else words or word + 's'}"


def read_key(path, subjects):
    """The key's rows [(study code as written, label number, label text)], checked, and {subject: label text} for
    the root's subjects it names (a code matches as text, or as an equal number, as summarize matches a measure's
    subjects: a spreadsheet can drop leading zeros). An empty list when the file doesn't exist."""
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
    codes = [code for code, _, _ in rows]
    numbers = sorted(number for _, number, _ in rows)
    if len(set(codes)) < len(codes):
        raise ValueError(f"{_n(len(codes) - len(set(codes)), 'study code')} of the --key file "
                         f"{'appears' if len(codes) - len(set(codes)) == 1 else 'appear'} twice")
    if len(set(numbers)) < len(numbers):
        raise ValueError("a label of the --key file appears twice")
    if numbers != list(range(1, len(numbers) + 1)):
        raise ValueError("the --key file's labels are not numbered 1 to N without gaps")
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


def assign(codes, key):
    """{study code: label text} for the exported codes, the key's rows after this export, and the counts of labels
    reused and made. key: read_key's, or None without --renumber, when the labels are the codes."""
    if key is None:
        return {code: code for code in codes}, None, {"reused": 0, "made": 0}
    labels = {code: key["by_subject"][code] for code in codes if code in key["by_subject"]}
    new = sorted(code for code in codes if code not in labels)
    SystemRandom().shuffle(new)
    rows = list(key["rows"])
    for number, code in enumerate(new, len(rows) + 1):
        labels[code] = f"{number:03d}"
        rows.append((code, number, labels[code]))
    return labels, rows, {"reused": len(codes) - len(new), "made": len(new)}


def key_text(rows):
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(HEADER)
    for code, _, label in sorted(rows, key=lambda r: r[1]):
        writer.writerow([code, "sub-" + label])
    return buffer.getvalue().encode("utf-8")


def write_key(path, rows):
    """The key, through a temporary file beside it, synced and then put in place."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(".tmp_" + uuid.uuid4().hex[:12])
    try:
        with temp.open("wb") as f:
            f.write(key_text(rows))
            f.flush()
            os.fsync(f.fileno())
        fsutil.retry_locked(lambda: os.replace(temp, path))
    finally:
        temp.unlink(missing_ok=True)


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
