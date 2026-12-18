"""Sentinels (plan 3.2) and a scanner over outputs (plan 2.1 item 9; R4-PRV-01/02/06, R4-OR-09).

The scanner reads every file as bytes and also, for ``.gz`` files, the decompressed bytes (NIfTI
header text such as descrip and aux_file lives there). It reports which needles each file holds.
"""

from __future__ import annotations

import csv
import gzip
import html
import json
import os
from pathlib import Path
import re

from helpers import dicom_builder

PREFIX = "R4SENT_"
UID_ROOT = dicom_builder.UID_ROOT
FIELD_SENTINELS = tuple(dicom_builder.sentinel_value(k) for k in dicom_builder.SENTINEL_FIELDS
                        if k != "PatientBirthDate")
PATH_SENTINELS = ("R4SENT_FOLDER", "R4SENT_ZIP", "R4SENT_MEMBER/")
DATE_SENTINEL = dicom_builder.SENTINEL_DATE
DESCRIPTION_CHANNELS = {
    dicom_builder.sentinel_value(tag): (json_key, column) for tag, json_key, column in (
        ("SeriesDescription", "SeriesDescription", "series_description"),
        ("ProtocolName", "ProtocolName", "protocol_name"),
        ("StudyDescription", "StudyDescription", "study_description"),
        ("PerformedProcedureStepDescription", "ProcedureStepDescription", "procedure_step_description"),
    )
}
SCAN_CSV = re.compile(r"Niftis/(?:Subjects/[^/]+/)?sessions_scan_info\.csv$")
# A published scan's sidecar; since 0.29.0 a conversion's may be below partial_coverage/<TYPE>/.
SCAN_SIDECAR = re.compile(
    r"(?:Niftis/Subjects/[^/]+/[^/]+/(?:partial_coverage/)?[^/]+|Selected/Subjects/[^/]+/[^/]+/(?:OTHER/)?[^/]+"
    r"|BIDS/sub-[^/]+/ses-[^/]+/[^/]+)/[^/.][^/]*\.json$")
CONVERTER_DIAGNOSTIC = re.compile(r"\d{8} \d{2}:\d{2}:\d{2} INFO dcm2niix: ")
CONVERTER_OUTPUT_UID = re.compile(
    r"(?:^|[\\/ ])raw[\\/]series_" + re.escape(UID_ROOT) + r"[0-9.]+_-?\d+_\d+(?=[\s._]|$)")
REVIEW_PAGE = re.compile(r"Reports/review/[^/]+/rows/R\d+\.html$")
REVIEW_NAME = re.compile(r'<span class="series-description">[^<]*</span>')
REVIEW_SENTINELS = {dicom_builder.sentinel_value(field) for field in ("SeriesDescription", "ProtocolName")}
# summarize's data/protocol_names.csv (0.28.0): a scan's raw name, its SeriesDescription or else its ProtocolName, in
# the raw_name column only (its cleaned name is lowercased, so it never matches a sentinel), on the master data
# (Reports/summary/) and a select folder (Selected/ or BIDS/summary/).
SUMMARY_NAMES = re.compile(r"(?:Reports|Selected|BIDS)/summary/[^/]+/data/protocol_names\.csv$")
NAME_SENTINELS = REVIEW_SENTINELS
# data/protocol_names.txt (0.28.0), the same names as a text table: a raw name on a raw name's line only, its three
# counts then the name six spaces in (a final name's two, a cleaned name's four).
SUMMARY_NAMES_TEXT = re.compile(r"(?:Reports|Selected|BIDS)/summary/[^/]+/data/protocol_names\.txt$")
RAW_NAME_LINE = re.compile(r" *\d+ +\d+ +\d+ {6}\S.*")


def needles_for_prv01():
    """Every field sentinel, the member-path sentinel and the UID root; not R4SENT_FOLDER or
    R4SENT_ZIP, which R4-PRV-02 checks (plan 3.2 expected exceptions)."""
    return FIELD_SENTINELS + ("R4SENT_MEMBER/", UID_ROOT)


def _contents(path, max_bytes=None):
    with open(path, "rb") as f:
        data = f.read() if max_bytes is None else f.read(max_bytes)
    out = [data]
    if path.lower().endswith(".gz"):
        try:
            with gzip.open(path, "rb") as g:
                out.append(g.read() if max_bytes is None else g.read(max_bytes))
        except (OSError, EOFError):
            pass
    return out


def scan_file(path, needles, max_bytes=None):
    found = set()
    encoded = [(n, n.encode("utf-8")) for n in needles]
    for blob in _contents(path, max_bytes):
        for text, raw in encoded:
            if raw in blob:
                found.add(text)
    return sorted(found)


def forbidden_output_values(rel, path):
    """Find sentinels outside the approved fields, diagnostic lines, and private review names."""
    path = Path(path)
    needles = needles_for_prv01()
    # Image header bytes are preserved by conversion. Still check these images for the four new fields.
    if rel.endswith((".nii", ".nii.gz")):
        needles = DESCRIPTION_CHANNELS
    if rel.endswith(".html"):
        raw = path.read_text(encoding="utf-8", errors="replace")
        remaining = REVIEW_NAME.sub("", raw) if REVIEW_PAGE.fullmatch(rel) else raw
        all_text = html.unescape(raw).replace("\u200b", "")
        outside_names = html.unescape(remaining).replace("\u200b", "")
        return sorted(hit for hit in needles if hit in (outside_names if hit in REVIEW_SENTINELS else all_text))
    hits = scan_file(str(path), needles)
    try:
        if rel == "Reports/latest_convert.log" and hits:
            diagnostics, pipeline = [], []
            for line in path.read_text(encoding="utf-8").splitlines():
                (diagnostics if CONVERTER_DIAGNOSTIC.match(line) else pipeline).append(line)
            outside = "\n".join(pipeline)
            # The converter reports its own %o-based raw filenames. This is the documented UID channel.
            other_uids = any(UID_ROOT in CONVERTER_OUTPUT_UID.sub("", line) for line in diagnostics)
            exemptions = DESCRIPTION_CHANNELS.keys() | ({UID_ROOT} if not other_uids else set())
            return [hit for hit in hits if hit not in exemptions or hit in outside]
        if not set(hits) & DESCRIPTION_CHANNELS.keys():
            return hits
        if SCAN_SIDECAR.fullmatch(rel) and path.with_suffix(".nii.gz").is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            return [hit for hit in hits if hit not in DESCRIPTION_CHANNELS
                    or hit in json.dumps({k: v for k, v in data.items()
                                          if k != DESCRIPTION_CHANNELS[hit][0] or not isinstance(v, str)})]
        if SUMMARY_NAMES.fullmatch(rel):
            with path.open(newline="", encoding="utf-8") as f:
                reader = csv.DictReader(f, strict=True)
                fields = reader.fieldnames
                rows = list(reader)
            return [hit for hit in hits if hit not in NAME_SENTINELS or any(hit in field for field in fields)
                    or any(hit in (v or "") for row in rows for k, v in row.items() if k != "raw_name")]
        if SUMMARY_NAMES_TEXT.fullmatch(rel):
            lines = path.read_text(encoding="utf-8").split("\n")
            outside = "\n".join(line for line in lines if not RAW_NAME_LINE.fullmatch(line))
            return [hit for hit in hits if hit not in NAME_SENTINELS or hit in outside]
        if SCAN_CSV.fullmatch(rel):
            with path.open(newline="", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f, strict=True)
                fields = reader.fieldnames
                rows = list(reader)
            return [
                hit for hit in hits if hit not in DESCRIPTION_CHANNELS or any(hit in field for field in fields)
                or any(hit in (v or "") for row in rows for k, v in row.items()
                       if k != DESCRIPTION_CHANNELS[hit][1])]
    except (OSError, ValueError, TypeError, AttributeError, csv.Error):
        pass
    return hits


def scan_tree(root, needles, skip=lambda rel: False, max_bytes=None):
    """{relative path: [needles found]} for every file below ``root`` that holds one."""
    hits = {}
    for dirpath, _dirs, files in os.walk(root, followlinks=False):
        for name in files:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if skip(rel):
                continue
            found = scan_file(full, needles, max_bytes)
            if found:
                hits[rel] = found
    return hits
