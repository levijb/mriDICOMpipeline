"""Ownership receipts, the metadata-only cache check, and the adoption rule."""

from __future__ import annotations

from pathlib import Path

from . import config, fsutil

RECEIPT, INVENTORY = ".pipeline_complete.json", ".inventory.json"
SCAN_DESCRIPTIONS = "scan_descriptions"
# Classes that are no image but can declare Rows and Columns.
NOT_IMAGES = frozenset({
    "1.2.840.10008.5.1.4.1.1.4.2",  # MR Spectroscopy Storage
    "1.3.12.2.1107.5.9.1",          # Siemens CSA Non-Image Storage
})


def fast_valid(entry, kind, audit=False):
    """O(directories), never O(DICOM instances), unless explicitly audited."""
    try:
        if entry.get("version") != config.SCHEMA_VERSION or not entry.get("receipt"):
            return False
        if fsutil.signature(entry["receipt"]) != entry["receipt_signature"]:
            return False
        for path, expected in entry["directories"].items():
            if Path(path).stat().st_mtime_ns != expected:
                return False
        if audit:
            inventory = fsutil.read_json(entry["inventory"])
            for item in inventory["files"]:
                p = Path(entry["root"]) / item["name"]
                if fsutil.signature(p)[0] != item["size"] or fsutil.sha256(p) != item["sha256"]:
                    return False
        return True
    except (OSError, KeyError, ValueError):
        return False


def receipt_info(root, receipt, inventory):
    dirs = {str(p): p.stat().st_mtime_ns for p in root.rglob("*") if p.is_dir()}
    dirs[str(root)] = root.stat().st_mtime_ns
    data = fsutil.read_json(receipt)
    return {"version": config.SCHEMA_VERSION, "root": str(root), "receipt": str(receipt),
            "receipt_signature": fsutil.signature(receipt), "directories": dirs, "inventory": str(inventory),
            "receipt_id": data.get("receipt_id"),
            **({SCAN_DESCRIPTIONS: True} if data.get(SCAN_DESCRIPTIONS) is True else {})}


def receipt_id(root):
    """The receipt_id of the receipt in root, or None if there is no readable receipt."""
    try:
        return fsutil.read_json(Path(root) / RECEIPT).get("receipt_id")
    except (OSError, ValueError, AttributeError):
        return None


def adoptable(root, kind, expected_digest, audit=False):
    """The Q12 adoption rule, for a folder whose receipt state does not record.

    The receipt must match the prepared content (``archive_sha256`` for an
    extraction; ``complete`` and ``source_sha256`` for a conversion), and every
    inventory file must exist at its recorded size. Costs one stat per file.
    With audit (--audit, 0.21.0) every inventory file must also hash to its
    recorded SHA-256, so a damaged file of the recorded size is not adopted.
    """
    root = Path(root)
    try:
        receipt, inventory = fsutil.read_json(root / RECEIPT), fsutil.read_json(root / INVENTORY)
        if receipt.get("version") != config.SCHEMA_VERSION:
            return False
        if kind == "extract":
            matches = receipt.get("archive_sha256") == expected_digest
        else:
            matches = receipt.get("complete") is True and receipt.get("source_sha256") == expected_digest
        if not matches or not all((root / item["name"]).stat().st_size == item["size"] for item in inventory["files"]):
            return False
        return not audit or all(fsutil.sha256(root / item["name"]) == item["sha256"] for item in inventory["files"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def prepared_entry(sid, date, label, canonical, digest, inventory, destination, conversion):
    """The state entry for a session whose extraction is published at destination."""
    destination = Path(destination)
    return {"subject_id": sid, "date": date, "label": label, "status": "ready", "version": config.SCHEMA_VERSION,
            "archive": str(canonical), "archive_signature": fsutil.signature(canonical), "archive_sha256": digest,
            "content_sha256": inventory["content_sha256"], "n_dicom": inventory["n_dicom"],
            "n_series": inventory["n_series"], "dicom_bytes": inventory["dicom_bytes"],
            "pixel_bytes": inventory["pixel_bytes"],
            # A published ZIP with several studies was accepted explicitly (Q20).
            "accepted_multi_study": inventory.get("study_count", 1) > 1,
            "extraction": receipt_info(destination, destination / RECEIPT, destination / INVENTORY),
            "conversion": conversion}


def conversion_record(destination, status, n_volumes, source_sha256, provenance=None, coverage=None,
                      accepted_errors=None):
    """The state record for a conversion published at destination.

    accepted_errors lists the errors a person accepted with --accept-partial.
    """
    destination = Path(destination)
    record = receipt_info(destination, destination / RECEIPT, destination / INVENTORY)
    record.update(status=status, output=str(destination), n_volumes=n_volumes, source_sha256=source_sha256)
    if provenance is not None:
        record["provenance"] = provenance
    if coverage is not None:
        record["coverage"] = coverage
    if accepted_errors:
        record["accepted_errors"] = list(accepted_errors)
    return record


def adopted_conversion(destination, source_sha256):
    """The state record for an adopted conversion folder, rebuilt from its receipt and inventory."""
    destination = Path(destination)
    receipt = fsutil.read_json(destination / RECEIPT)
    volumes = receipt.get("n_volumes")
    if volumes is None:
        volumes = sum(item["name"].endswith(".nii.gz") for item in fsutil.read_json(destination / INVENTORY)["files"])
    return conversion_record(destination, "converted", volumes, source_sha256,
                             receipt.get("provenance"), receipt.get("coverage"), receipt.get("accepted_errors"))


def required_series(inventory):
    """(required, excused) series keys of an extraction inventory (Q19).

    A series is required when it holds an MR image object.
    """
    every = {row["series_key"] for row in inventory["series"]}
    required = {row["series_key"] for row in inventory["series"] if row.get("required", True)}
    return required, every - required


def no_images(inventory):
    """Whether an extraction inventory holds no image at all, such as a report exported alone (0.33.1): no object
    declares pixels, or every one is of a class that is no image whatever it declares."""
    return not required_series(inventory)[0] and (
        inventory.get("pixel_bytes") == 0
        or all(set(row.get("sop_classes") or [""]) <= NOT_IMAGES for row in inventory["series"]))


def coverage(required, excused, converted):
    """Series coverage of a conversion: sorted key lists, with the required keys it missed (Q6)."""
    return {"required": sorted(required), "converted": sorted(converted & (required | excused)),
            "excused": sorted(excused), "missing": sorted(required - converted)}
