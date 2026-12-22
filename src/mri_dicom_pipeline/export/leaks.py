"""The leak check (export, 0.18.0): every file of the unfinished export read again, before it is put in place.

It is a safety net: the writing code should never trip it. It looks at:
- the file list, exactly (0.25.0): each file is one the export planned, each planned file is there, no hidden file but
  .bidsignore, no link;
- every file and folder name: study codes (with --renumber and in public mode), and dates (public mode);
- every TSV, JSON, README and .bidsignore: absolute paths (both modes), study codes (with --renumber and in public
  mode), the exported subjects' dates and any calendar date from 1900 to today (public mode), and birth dates (both
  modes, since neither writes one);
- .bval and .bvec files: numbers only (nifti.check_companion);
- every NIfTI file: each header text field all zero bytes, no extension, vox_offset the header size plus 4, and no byte
  after the voxel data the header declares (0.25.0); and its gzip header: method 8, no flag (no file name, comment or
  extra field), an mtime of 0, and one member.

A study code is a whole token, a token being a run of letters and digits, so sub-S001 holds S001. A session number
this export uses, right after ses-, is no study code; a subject's label has no such exemption since 0.25.0, as no
label equals a code (labels.assign). Since 0.29.1 a BIDS run or echo index (_run-1_) is no study code either, and a
code of digits only is not searched for in the files the export writes itself (own: the README divides by 365.25),
whose only text from the user is the dataset's and the measure's names: those are searched in full (facts' given).
JSON numbers and TSV cells that are plain numbers are not searched for study codes: the export fills them from numbers
(days, ages, values, technical fields), and a numeric study code would otherwise match an age or a b-value. A TSV cell
of exactly eight digits is still searched for dates. ConversionSoftwareVersion's value skips the any-date search,
since dcm2niix's version looks like a date (v1.0.20261029); it is still searched for the subjects' own dates.

check returns the findings as (file, check, count): counts only, never the text found.
"""

from __future__ import annotations

from datetime import date
import io
import json
import math
import os
from pathlib import Path
import re
import struct
import zlib

from .. import nifti
from ..review.apply import cell_number

# Console words per check: (one, many).
WORDS = {
    "unplanned_file": ("file the export did not plan", "files the export did not plan"),
    "missing_file": ("planned file is missing", "planned files are missing"),
    "changed_file": ("file changed after it was written", "files changed after they were written"),
    "hidden_file": ("hidden file", "hidden files"),
    "link": ("link", "links"),
    "unreadable": ("file can't be read", "files can't be read"),
    "absolute_path": ("file holds an absolute path", "files hold an absolute path"),
    "study_code": ("file holds a study code", "files hold a study code"),
    "date": ("file holds a date", "files hold a date"),
    "birth_date": ("file holds a birth date", "files hold a birth date"),
    "companion_values": ("gradient file holds more than numbers", "gradient files hold more than numbers"),
    "nifti_header_text": ("NIfTI header holds text", "NIfTI headers hold text"),
    "nifti_extension": ("NIfTI file has a header extension", "NIfTI files have a header extension"),
    "trailing_bytes": ("NIfTI file holds bytes after its voxel data", "NIfTI files hold bytes after their voxel data"),
    "gzip_header": ("gzip header holds a name, a time or a second member",
                    "gzip headers hold a name, a time or a second member"),
}
TOKEN = re.compile(r"[a-z0-9]+")
SESSION = re.compile(r"ses-([a-z0-9]+)")
INDEX = re.compile(r"_(run|echo)-[0-9]{1,2}(?=_)")
DATES = re.compile(r"(?<![0-9])([0-9]{4})([-/]?)([0-9]{2})\2([0-9]{2})(?![0-9])")
# A drive letter and a slash, a UNC prefix, or a POSIX path of two or more segments after a space, a quote, a bracket
# or the start of the text.
ABSOLUTE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]|\\\\[A-Za-z0-9.$_-]|(?<![^\s\"'=(,;\[])/[^\s/\"']+/[^\s/\"']+")
EARLIEST = date(1900, 1, 1).toordinal()
NO_ANY_DATE = frozenset({"ConversionSoftwareVersion"})
GZIP_TRAILER = 8


def facts(mode, codes, sessions, dates, births, paths, given=()):
    """What check looks for. codes: the study codes to find (empty without --renumber in collaborator mode);
    sessions: the session numbers this export uses; dates: the exported subjects' visit, test and
    birth days (searched in public mode); births: their birth days (searched in both modes); paths: the absolute paths
    to find in any letter case and either slash; given: the names the user typed, searched in full in the export's own
    files."""
    forms = set()
    for p in paths:
        text = str(p).lower()
        if len(text) >= 4:
            forms |= {text, text.replace("\\", "/"), text.replace("/", "\\")}
    return {"public": mode == "public", "codes": {c.lower() for c in codes},
            "sessions": {x.lower() for x in sessions}, "own": False,
            "given": [g for g in given if g],
            "dates": set(dates), "births": set(births), "paths": sorted(forms), "today": date.today().toordinal()}


def _without_numbers(text, f):
    """text in small letters, without the session numbers this export uses and without run and echo indices."""
    text = SESSION.sub(lambda m: "ses-" if m[1] in f["sessions"] else m[0], text.lower())
    return INDEX.sub(lambda m: f"_{m[1]}-", text)


def _codes(text, f):
    if not f["codes"]:
        return 0
    text = _without_numbers(text, f)
    found = [token for token in TOKEN.findall(text) if token in f["codes"]]
    if f["own"]:
        given = [_without_numbers(g, f) for g in f["given"]]
        held = {token for g in given if g in text for token in TOKEN.findall(g)}
        found = [token for token in found if not token.isdigit() or token in held]
    return len(found)


def _dates(text, f, any_date=True):
    found = {"date": 0, "birth_date": 0}
    for m in DATES.finditer(text):
        try:
            day = date(int(m[1]), int(m[3]), int(m[4])).toordinal()
        except ValueError:
            continue
        if day in f["births"]:
            found["birth_date"] += 1
        elif f["public"] and (day in f["dates"] or any_date and EARLIEST <= day <= f["today"]):
            found["date"] += 1
    return found


def _paths(text, f):
    lowered = text.lower()
    return len(ABSOLUTE.findall(text)) + sum(lowered.count(p) for p in f["paths"])


def _text(text, f, hits, codes=True, any_date=True):
    """Every search of one string, added to hits."""
    hits["absolute_path"] += _paths(text, f)
    if codes:
        hits["study_code"] += _codes(text, f)
    for check, n in _dates(text, f, any_date).items():
        hits[check] += n


def _json(value, f, hits, key=None):
    if isinstance(value, dict):
        for k, v in value.items():
            _text(k, f, hits)
            _json(v, f, hits, k)
    elif isinstance(value, list):
        for v in value:
            _json(v, f, hits, key)
    elif isinstance(value, str):
        _text(value, f, hits, any_date=key not in NO_ANY_DATE)


def _tsv(text, f, hits):
    """Every cell. Of a table the export wrote (own), only the header is its own text: value_1 is no study code 1."""
    own = f
    for i, line in enumerate(text.splitlines()):
        f = own if i == 0 else dict(own, own=False)
        for cell in line.split("\t"):
            if cell_number(cell) is None:
                _text(cell, f, hits)
            elif re.fullmatch(r"[0-9]{8}", cell):
                _text(cell, f, hits, codes=False)


def _nifti(path, hits):
    """The gzip header and the NIfTI header of one file."""
    with open(path, "rb") as raw:
        head = raw.read(10)
        if len(head) < 10 or head[:3] != b"\x1f\x8b\x08":
            hits["unreadable"] += 1
            return
        if head[3] or struct.unpack("<I", head[4:8])[0]:
            hits["gzip_header"] += 1
            if head[3]:
                return  # a name, comment or extra field: the stream can't be read past it here, and it is a finding
        stream, start, size_out, after = zlib.decompressobj(-zlib.MAX_WBITS), bytearray(), 0, 0
        try:
            for block in iter(lambda: raw.read(1024 * 1024), b""):
                if stream.eof:
                    after += len(block)
                    continue
                data = stream.decompress(block)
                size_out += len(data)
                if len(start) < 544:
                    start += data[:544 - len(start)]
                if stream.eof:
                    after += len(stream.unused_data)
        except zlib.error:
            hits["unreadable"] += 1
            return
    if not stream.eof:
        hits["unreadable"] += 1
        return
    if after != GZIP_TRAILER:
        hits["gzip_header"] += 1
    if len(start) < 4:
        hits["unreadable"] += 1
        return
    endian = "<" if struct.unpack("<i", bytes(start[:4]))[0] in (348, 540) else ">"
    size = struct.unpack(endian + "i", bytes(start[:4]))[0]
    if size not in (348, 540) or len(start) < size + 4:
        hits["unreadable"] += 1
        return
    if any(start[a:b].strip(b"\0") for a, b in nifti.TEXT_FIELDS[size]):
        hits["nifti_header_text"] += 1
    offset = struct.unpack_from(endian + ("f" if size == 348 else "q"), bytes(start), 108 if size == 348 else 168)[0]
    if start[size:size + 4].strip(b"\0") or offset != size + 4:
        hits["nifti_extension"] += 1
    header = nifti.read_header(io.BytesIO(bytes(start)))  # ValueError: unreadable (check)
    dims = header["dims"]
    end = header["vox_offset"] + (math.prod(dims[1:dims[0] + 1]) * header["bitpix"] + 7) // 8
    hits["trailing_bytes"] += size_out > end
    hits["unreadable"] += size_out < end


def _names(rel, f, hits):
    for part in rel.split("/"):
        hits["study_code"] += _codes(part, f)
        for check, n in _dates(part, f).items():
            hits[check] += n


def check(folder, planned, f, own=frozenset()):
    """The findings in folder: [(file, check, count)], file relative to folder (posix). planned: the relative paths
    of the files the export planned; each must be there, and nothing else. own: those whose text the export wrote
    itself."""
    folder = Path(folder)
    findings = []
    seen = set()
    for top, dirs, files in os.walk(folder, followlinks=False):
        top = Path(top)
        for name in sorted(dirs + files):
            path = top / name
            rel = path.relative_to(folder).as_posix()
            hits = {}
            if path.is_symlink():
                hits["link"] = 1
            elif name.startswith(".") and rel != ".bidsignore":
                hits["hidden_file"] = 1
            elif name in files and rel not in planned:
                hits["unplanned_file"] = 1
            findings += [(rel, check_, n) for check_, n in hits.items()]
            if name in files:
                seen.add(rel)
        dirs[:] = [d for d in dirs if not (top / d).is_symlink()]
    findings += [(rel, "missing_file", 1) for rel in sorted(set(planned) - seen)]
    for rel in sorted(seen & set(planned)):
        hits = dict.fromkeys(WORDS, 0)
        _names(rel, f, hits)
        path = folder / rel
        try:
            if rel.endswith(".nii.gz"):
                _nifti(path, hits)
            elif rel.endswith((".bval", ".bvec")):
                try:
                    nifti.check_companion(path)
                except ValueError:
                    hits["companion_values"] += 1
            else:
                text, g = path.read_bytes().decode("utf-8"), dict(f, own=rel in own)
                if rel.endswith(".json"):
                    _json(json.loads(text), g, hits)
                elif rel.endswith(".tsv"):
                    _tsv(text, g, hits)
                else:
                    _text(text, g, hits)
        except (OSError, ValueError):
            hits["unreadable"] += 1
        findings += [(rel, check_, n) for check_, n in hits.items() if n]
    return findings


def summary(findings):
    """'2 files hold a study code, 1 NIfTI header holds text': files per check, in WORDS's order."""
    files = {}
    for rel, check_, _ in findings:
        files.setdefault(check_, set()).add(rel)
    return ", ".join(f"{len(files[c])} {WORDS[c][0] if len(files[c]) == 1 else WORDS[c][1]}"
                     for c in WORDS if c in files)
