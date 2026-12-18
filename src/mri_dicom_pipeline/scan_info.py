"""Maintain scan CSVs from published conversion inventories, under convert's locks."""

from __future__ import annotations

import csv
import gzip
import math
import os
from pathlib import Path
import uuid

from . import convert, coverage, fsutil, nifti, receipts

NAME = "sessions_scan_info.csv"
INDEX = ".scan_info.json"
DESCRIPTION_COLUMNS = ("series_description", "protocol_name", "study_description", "procedure_step_description")
SIDE_COLUMNS = {
    "scan_type": "scan_type", "series_number": "SeriesNumber",
    **dict(zip(DESCRIPTION_COLUMNS, nifti.DESCRIPTION_FIELDS)),
    "image_type": "ImageType", "mr_acquisition_type": "MRAcquisitionType", "manufacturer": "Manufacturer",
    "model": "ManufacturersModelName", "field_strength_t": "MagneticFieldStrength", "tr_ms": "RepetitionTime",
    "te_ms": "EchoTime", "ti_ms": "InversionTime", "flip_deg": "FlipAngle", "slice_thickness_mm": "SliceThickness",
}
# 0.29.0 adds coverage.COLUMNS at the end. read_rows refuses any other header, so the first convert after the upgrade
# rewrites every subject CSV once (finish), with the brain coverage of older conversions computed from their headers.
COLUMNS = ("subject_id", "session", "file", *SIDE_COLUMNS, "voxel_mm", "matrix", "n_volumes", "echo_number",
           *coverage.COLUMNS)


def coverage_cells(sidecars, headers):
    """{sidecar name: the six coverage cells} of one session folder's volumes (0.29.0).

    A sidecar written since 0.29.0 holds convert's block, which is used as it is. For an older conversion (never
    moved) coverage.assess runs over the session's volumes that have their own sidecar, from the headers already
    read, the published scan type, MRAcquisitionType and descriptions: the session folder is one conversion.
    """
    blocks = {name: raw.get("coverage") for name, raw in sidecars.items()}
    older = {name: {"header": headers[name], "scan_type": raw.get("scan_type") or "", "sidecar": raw}
             for name, raw in sidecars.items() if not isinstance(blocks[name], dict) and name in headers}
    blocks.update(coverage.assess(older) if older else {})
    return {name: coverage.cells(block) for name, block in blocks.items()}


def row_order(row):
    try:
        number = float(row["series_number"])
    except (TypeError, ValueError, OverflowError):
        number = float("inf")
    return row["session"], number if math.isfinite(number) else float("inf"), row["file"]


def rows_for_session(root, sid, label, folder, include_descriptions):
    listed = {item["name"] for item in fsutil.read_json(folder / receipts.INVENTORY)["files"]}
    sidecars, found = {}, []
    for name in sorted(listed):
        if not name.endswith(".nii.gz") or not (folder / name).is_file():
            continue
        stem = name[:-7]
        sidecar = stem + ".json"
        # Derived NIfTIs with no own JSON use the source volume's metadata and their own geometry.
        if sidecar not in listed and (match := convert.OVERLAY.fullmatch(stem)):
            sidecar = match[1] + ".json"
        if sidecar not in sidecars:
            path = fsutil.owned(folder / sidecar, folder)
            sidecars[sidecar] = fsutil.read_json(path) if path.is_file() else {}
        with gzip.open(fsutil.owned(folder / name, folder), "rb") as stream:
            found.append((name, sidecar, nifti.read_header(stream)))
    # A derived copy is filed by its volume's verdict, so its row has its volume's coverage cells.
    own = {sidecar: header for name, sidecar, header in found if sidecar == name[:-7] + ".json"}
    covered = coverage_cells({k: v for k, v in sidecars.items() if isinstance(v, dict)}, own)
    for name, sidecar, header in found:
        raw = sidecars[sidecar]
        tech = nifti.clean_metadata(raw)
        fields = dict(tech, scan_type=raw.get("scan_type") or coverage.scan_folder(name))
        if include_descriptions:
            fields.update(nifti.descriptions(raw))
        row = {column: fields.get(field, "") for column, field in SIDE_COLUMNS.items()}
        if isinstance(row["image_type"], list):
            row["image_type"] = "\\".join(map(str, row["image_type"]))
        for column in ("tr_ms", "te_ms", "ti_ms"):
            try:
                value = float(row[column]) * 1000
            except (TypeError, ValueError, OverflowError):
                value = math.nan
            row[column] = format(value, ".9g") if math.isfinite(value) else ""
        dims, geometry = header["dims"], header["fields"]
        # NIfTI spatial units: meters, millimeters, or micrometers. Unspecified uses the pipeline's mm convention.
        scale = {1: 1000, 3: 0.001}.get(geometry["xyzt_units"][0] & 7, 1)
        voxel = [format(abs(geometry["pixdim"][i]) * scale, ".7g") if i <= dims[0] else "1" for i in range(1, 4)]
        matrix = [str(dims[i]) if i <= dims[0] else "1" for i in range(1, 4)]
        yield dict(row, subject_id=sid, session=label, file=(folder / name).relative_to(root).as_posix(),
                   voxel_mm=" × ".join(voxel), matrix=" × ".join(matrix), n_volumes=dims[4] if dims[0] >= 4 else 1,
                   echo_number=tech.get("EchoNumber", ""),
                   **covered.get(sidecar, dict.fromkeys(coverage.COLUMNS, "")))


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if reader.fieldnames != list(COLUMNS):
            raise ValueError("Unexpected scan CSV header")
        rows = list(reader)
        if any(None in row or None in row.values() for row in rows):
            raise ValueError("Unexpected scan CSV row")
        return rows


def write_rows(path, rows):
    temp = path.with_name(".tmp_" + uuid.uuid4().hex[:12])
    try:
        with temp.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, fieldnames=COLUMNS, lineterminator="\r\n")
            writer.writeheader()
            writer.writerows(rows)
            stream.flush()
            os.fsync(stream.fileno())
        fsutil.retry_locked(lambda: os.replace(temp, path))
    finally:
        temp.unlink(missing_ok=True)


def signatures(record):
    """Track directory changes so a removed inventory member invalidates the CSV too."""
    stamps = []
    for path in sorted(record["directories"]):
        try:
            stamps.append(Path(path).stat().st_mtime_ns)
        except FileNotFoundError:
            stamps.append(None)
    return stamps


def finish(cfg, state):
    """Refresh subject CSVs when their publication set changes, then rebuild the combined CSV."""
    subjects = cfg.niftis / "Subjects"
    index_path = cfg.reports / INDEX
    try:
        old = fsutil.read_json(index_path)
        prior = old["subjects"] if old["root"] == str(cfg.niftis) and isinstance(old["subjects"], dict) else {}
    except (OSError, ValueError, KeyError, TypeError):
        prior = {}
    published, snapshot, known = {}, {}, set()
    for entry in state.data["sessions"].values():
        sid, label = entry["subject_id"], entry["label"]
        known.add(sid)
        folder = subjects / sid / label
        record = convert.complete_record(entry, folder)
        if not record or not (folder / receipts.RECEIPT).is_file():
            continue
        include = bool(record.get(receipts.SCAN_DESCRIPTIONS)) and convert.extraction_matches(entry, record, cfg)
        published.setdefault(sid, {})[label] = (folder, include)
        snapshot.setdefault(sid, {})[label] = [record["receipt_id"], include, signatures(record)]

    combined = []
    for sid in sorted(known | set(prior)):
        path = fsutil.owned(subjects / sid / NAME, cfg.niftis)
        if sid not in published:
            path.unlink(missing_ok=True)
            continue
        rows = None
        if snapshot[sid] == prior.get(sid):
            try:
                rows = read_rows(path)
            except (OSError, ValueError, csv.Error):
                pass
        if rows is None:
            rows = [row for label, (folder, include) in published[sid].items()
                    for row in rows_for_session(cfg.niftis, sid, label, folder, include)]
            write_rows(path, sorted(rows, key=row_order))
        combined.extend(rows)
    cfg.niftis.mkdir(parents=True, exist_ok=True)
    write_rows(cfg.niftis / NAME, sorted(combined, key=row_order))
    if snapshot != prior or not index_path.exists():
        fsutil.atomic_json(index_path, {"root": str(cfg.niftis), "subjects": snapshot})
