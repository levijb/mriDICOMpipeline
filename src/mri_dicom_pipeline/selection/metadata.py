"""Scan selection: normalized header records and published-volume facts, cached per session (design: 5.1, 5.2, 7.3).

The header pass reads each extracted DICOM once, before pixel data, and keeps
technical fields only. Descriptions are reduced to vocabulary tokens and a
contrast hint in memory (D6); times of day become seconds relative to the
session's first series, on one clock across midnight (0.21.0, session_clock);
UIDs are kept only as hash prefixes. The session's sitting (its one StudyDate
and StudyTime, 0.19.0) is kept as the sitting key and as the first series'
seconds after the StudyTime. The sitting key is a hash of StudyDate and
StudyTime that can be reversed by trying every date and second, so the cache
holds them in that form.
"""

from __future__ import annotations

from collections import Counter
import gzip
import hashlib
import math
from pathlib import Path
import re
import struct
from statistics import median

from .. import burned_in, coverage, fsutil, receipts
from .identity import PART_TOKENS, description_phase, description_tokens, gradient_stats, orientation

# 2: positions on the full-precision slice normal (R4-F-023), one-position step and extent (R4-F-024), has_b_value.
# 0.19.0 adds two optional fields to every record (SITTING_FIELDS) and keeps 2: a session cached without them is read
# again only when its visit has more than one session (session_metadata). 0.21.0 keeps it too (a full header read on
# the cluster takes hours): an entry gains a top-level "clock" field (CLOCK), and one without it is read again only
# when its times are more than 12 h apart (session_metadata), the only entries the midnight clock changes.
# 3 (0.29.6): desc_phase by the new contrast words. The descriptions themselves are never kept, so every session's
# headers are read once more.
# 4 (0.33.2): the same for W_O, W O and W/0 in a name, and header_marks (below) by the signs of a capture stored as an
# MR image. A project that goes from before 0.29.6 straight to 0.33.2 reads its headers once, not twice.
CACHE_VERSION = 4
SITTING_FIELDS = ("sitting_key", "t0_after_study_s")
# The revision of the session clock (session_clock) a cache entry was written with (0.21.0).
CLOCK = 1
# The revision of the volume records' burned_in fields (0.32.0, mark_volumes). A cache entry carries it with the
# extraction receipt it read them from, and one without it gets them once, from the inventory alone: no header is read.
# 0.32.0 keeps CACHE_VERSION 3. Whenever the headers are read, the entry also gains "header_marks": each series' marks
# from the headers (read_series), so a session prepared before 0.32.0 has its BurnedInAnnotation read in the header
# pass that 0.29.6 already asks for, when that pass runs with 0.32.0 or later. 2 (0.33.2): burned_in.REVISION 2, read in
# the header pass of CACHE_VERSION 4. That pass also keeps "capture_signs": what burned_in.capture_signs found in each
# series, marked or not. 3 (0.33.3): the volume records have the signs too. 0.33.2 did not read those of Enhanced MR
# images, so an entry of a session that holds some is read again (signs_unread), and no other.
BURNED_IN = 3
DAY_S = 86400
HALF_DAY_S = 43200
IMAGE_TYPE_TEXT = 0x00211175  # Siemens XA ImageTypeText
GE_COMPLEX = 0x0043102F       # GE magnitude/phase/real/imaginary flag
GE_PARTS = {0: "mag", 1: "phase", 2: "real", 3: "imag"}
# Elements that state a diffusion b-value, where dcm2niix reads one: DiffusionBValue, Siemens B_value, GE
# slop_int_6 and Philips's b-value. Their presence tells a b0-only series from one whose gradient table was lost.
B_VALUE_TAGS = (0x00189087, 0x0019100C, 0x00431039, 0x20011003)
SELECT_TAGS = [
    "SOPInstanceUID", "SOPClassUID", "SeriesInstanceUID", "SeriesNumber", "InstanceNumber", "Modality", "Rows",
    "Columns", "PixelSpacing", "ImageType", "Manufacturer", "ManufacturerModelName", "MagneticFieldStrength",
    "SoftwareVersions", "MRAcquisitionType", "ScanningSequence", "SequenceVariant", "ScanOptions", "SequenceName",
    "RepetitionTime", "EchoTime", "InversionTime", "FlipAngle", "EchoTrainLength", "EchoNumbers", "SliceThickness",
    "SpacingBetweenSlices", "AcquisitionMatrix", "InPlanePhaseEncodingDirection", "PercentPhaseFieldOfView",
    "ImageOrientationPatient", "ImagePositionPatient", "FrameOfReferenceUID", "AcquisitionTime", "SeriesTime",
    "ContrastBolusAgent", "ContrastBolusStartTime", "NumberOfFrames", "SeriesDescription", "ProtocolName",
    "ReferencedImageSequence", "SourceImageSequence", "StudyDate", "StudyTime", *burned_in.TAGS, IMAGE_TYPE_TEXT,
    GE_COMPLEX, *B_VALUE_TAGS]
ENHANCED_MR = {"1.2.840.10008.5.1.4.1.1.4.1", "1.2.840.10008.5.1.4.1.1.4.3"}
SIDECAR_FIELDS = ("source_series_key", "SeriesNumber", "EchoTime", "EchoNumber", "ImageType", "RepetitionTime",
                  "InversionTime", "FlipAngle", "MRAcquisitionType", "ScanningSequence", "SequenceVariant",
                  "PhaseEncodingDirection", "TotalReadoutTime")
COMPANION = re.compile(r"_(ROI\d+|Eq_\d+|Tilt_\d+|ADC)\.nii\.gz")
COMPANION_KINDS = {"ROI": "roi", "Eq": "eq", "Tilt": "tilt", "ADC": "adc"}
MIXED_KEEP = ("series_key", "series_number", "manufacturer", "model", "field_t", "n_instances", "n_stacks")


def _hash(text):
    return hashlib.sha256(str(text).encode()).hexdigest()[:20]


def _float(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _floats(value):
    if value is None:
        return None
    if isinstance(value, (str, bytes)) or not hasattr(value, "__iter__"):
        value = [value]
    try:
        values = [float(x) for x in value]
    except (TypeError, ValueError):
        return None
    return values if all(math.isfinite(x) for x in values) else None


def _text(value):
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("ascii", errors="replace").strip("\0 ")
    return str(value).strip()


def _tokens(value):
    if value is None:
        return []
    if isinstance(value, bytes):
        value = _text(value)
    if isinstance(value, str):
        return [t.strip().upper() for t in value.split("\\") if t.strip()]
    return [str(t).strip().upper() for t in value if str(t).strip()]


def _seconds(value):
    """Seconds after midnight from a DICOM TM value, or None."""
    text = _text(value).replace(":", "")
    m = re.fullmatch(r"(\d{2})(\d{2})?(\d{2})?(\.\d+)?", text)
    if not m:
        return None
    return int(m[1]) * 3600 + int(m[2] or 0) * 60 + int(m[3] or 0) + float(m[4] or 0)


def _ge_part(value):
    if value is None:
        return None
    if isinstance(value, bytes):
        if len(value) < 2:
            return None
        value = struct.unpack("<h", value[:2])[0]
    try:
        return GE_PARTS.get(int(value[0] if isinstance(value, (list, tuple)) else value))
    except (TypeError, ValueError):
        return None


def _instance(ds):
    """Technical facts of one image object; free text stays in memory (D6)."""
    def get(keyword):
        try:
            return ds.get(keyword)
        except Exception:
            return None

    image_type = _tokens(get("ImageType"))
    element = ds.get(IMAGE_TYPE_TEXT)
    text_tokens = _tokens(element.value) if element is not None else []
    part_tokens = {PART_TOKENS[t] for t in image_type + text_tokens if t in PART_TOKENS}
    ge = ds.get(GE_COMPLEX)
    part = next(iter(part_tokens)) if len(part_tokens) == 1 else (_ge_part(ge.value) if ge is not None else None)
    refs = []
    for keyword in ("ReferencedImageSequence", "SourceImageSequence"):
        for item in get(keyword) or []:
            uid = item.get("ReferencedSOPInstanceUID")
            if uid:
                refs.append(str(uid))
    iop = _floats(get("ImageOrientationPatient"))
    pixel = _floats(get("PixelSpacing"))
    matrix = get("AcquisitionMatrix")
    description, protocol = _text(get("SeriesDescription")), _text(get("ProtocolName"))
    return {
        "sop": str(get("SOPInstanceUID") or ""), "series": str(get("SeriesInstanceUID") or ""), "refs": refs,
        "image_type": image_type, "image_type_text": text_tokens, "part": part or "mag",
        "rows": get("Rows"), "cols": get("Columns"),
        "pixel": [round(x, 6) for x in pixel] if pixel and len(pixel) == 2 else None,
        # Rounded for stack grouping only (5.1); orientation and positions use the full precision (R4-F-023).
        "iop": [round(x, 3) for x in iop] if iop and len(iop) == 6 else None,
        "iop_full": iop if iop and len(iop) == 6 else None,
        "b_value": any(get(tag) is not None for tag in B_VALUE_TAGS),
        "ipp": _floats(get("ImagePositionPatient")),
        "tr": _float(get("RepetitionTime")), "te": _float(get("EchoTime")), "ti": _float(get("InversionTime")),
        "flip": _float(get("FlipAngle")), "etl": _float(get("EchoTrainLength")),
        "echo_number": _float(get("EchoNumbers")), "thick": _float(get("SliceThickness")),
        "sbs": _float(get("SpacingBetweenSlices")),
        "matrix": [int(x) for x in matrix] if matrix is not None and len(list(matrix)) == 4 else None,
        "phase_dir": _text(get("InPlanePhaseEncodingDirection")).upper() or None,
        "pct_phase_fov": _float(get("PercentPhaseFieldOfView")),
        "manufacturer": _text(get("Manufacturer")), "model": _text(get("ManufacturerModelName")),
        "field_t": _float(get("MagneticFieldStrength")), "software": "\\".join(_tokens(get("SoftwareVersions"))),
        "mr_acq": _text(get("MRAcquisitionType")).upper() or None, "scan_seq": _tokens(get("ScanningSequence")),
        "seq_var": _tokens(get("SequenceVariant")), "scan_opt": _tokens(get("ScanOptions")),
        "seq_name": _text(get("SequenceName")), "for": _text(get("FrameOfReferenceUID")),
        "acq_t": _seconds(get("AcquisitionTime")), "ser_t": _seconds(get("SeriesTime")),
        "bolus_t": _seconds(get("ContrastBolusStartTime")), "agent": bool(_text(get("ContrastBolusAgent"))),
        # In memory only: read_series keeps the session's sitting as a hash and an offset (0.19.0).
        "study_date": _text(get("StudyDate")), "study_t": _seconds(get("StudyTime")),
        "series_number": int(_float(get("SeriesNumber"))) if _float(get("SeriesNumber")) is not None else None,
        "multiframe": (_float(get("NumberOfFrames")) or 1) > 1 or str(get("SOPClassUID") or "") in ENHANCED_MR,
        "desc": description_tokens(description, protocol)[0], "desc_phase": description_phase(description, protocol),
    }


def _manufacturer(text):
    upper = text.upper()
    for name in ("GE", "SIEMENS", "PHILIPS"):
        if upper.startswith(name) or (name == "GE" and "GENERAL ELECTRIC" in upper):
            return name
    return upper.split()[0] if upper.split() else ""


def _first(instances, key):
    return next((i[key] for i in instances if i[key] not in (None, "", [])), None)


def _stack_key(i):
    return (i["rows"], i["cols"], tuple(i["pixel"] or ()), tuple(i["iop"] or ()),
            i["tr"], i["ti"], i["flip"], tuple(t for t in i["image_type"] if t not in PART_TOKENS))


def _mixed(instances):
    """True when a series holds more than one stack: its record then keeps no times (MIXED_KEEP)."""
    return len({_stack_key(i) for i in instances}) > 1


def _record_times(instances):
    """The times of day a series record keeps, before t0 is taken off: its first acquisition time (its first series
    time when no instance has one; acq_rel_s) and its first series time (series_rel_s)."""
    acquired = [i["acq_t"] for i in instances if i["acq_t"] is not None]
    started = [i["ser_t"] for i in instances if i["ser_t"] is not None]
    return ([min(acquired or started)] if acquired or started else []) + ([min(started)] if started else [])


def session_clock(times):
    """The first time of day of a session that crossed midnight, or None (0.21.0).

    times: the times of day (seconds after midnight) the session's series records keep (_record_times). On the
    24-hour circle the largest gap between consecutive times is the night before the exam. When it is the gap from
    the last time back round to the first, the times are on one clock already and None is returned. Otherwise the
    exam crossed midnight: the time after that gap is its first, and every time before it is on the next day, so it
    gets 86,400 s added (read_series). The gap that wraps round is at least 12 h whenever the times are at most 12 h
    apart, and wins a tie, so only a session whose times are more than 12 h apart can change, and no StudyTime is
    needed. Of two internal gaps of the same size, the first is taken.
    """
    found = sorted(set(times))
    if len(found) < 2:
        return None
    gaps = [b - a for a, b in zip(found, found[1:])]
    k = max(range(len(gaps)), key=gaps.__getitem__)
    return found[k + 1] if gaps[k] > found[0] + DAY_S - found[-1] else None


def spans_half_day(series):
    """True when a cached session's records hold times more than 12 h apart (with 1 s to spare): the sessions the
    midnight clock (session_clock) can change, read again once when their entry has no clock field (0.21.0). The
    records keep each series' first acquisition and series times, the very times session_clock reads."""
    times = [r[field] for r in series.values() for field in ("acq_rel_s", "series_rel_s")
             if isinstance(r.get(field), (int, float))]
    return bool(times) and max(times) - min(times) >= HALF_DAY_S - 1


def _series_record(key, instances, t0):
    """One normalized record per series (5.1), from its instances."""
    stacks = Counter(_stack_key(i) for i in instances)
    record = {"series_key": key, "series_number": _first(instances, "series_number"),
              "manufacturer": _manufacturer(_first(instances, "manufacturer") or ""),
              "model": _first(instances, "model") or "", "field_t": _first(instances, "field_t"),
              "n_instances": len(instances), "n_stacks": len(stacks), "mixed": len(stacks) > 1}
    if record["mixed"]:
        return {k: record[k] for k in MIXED_KEEP} | {"mixed": True}
    image_type = []
    for i in instances:
        for t in i["image_type"] + i["image_type_text"]:
            if t not in image_type:
                image_type.append(t)
    tes = sorted({round(i["te"], 2) for i in instances if i["te"] is not None})
    echoes = []
    if len(tes) > 1:
        for te in tes:
            members = [i for i in instances if i["te"] is not None and round(i["te"], 2) == te]
            numbers = Counter(i["echo_number"] for i in members if i["echo_number"] is not None)
            echoes.append({"te_ms": te, "echo_number": int(numbers.most_common(1)[0][0]) if numbers else None,
                           "n_instances": len(members)})
    parts = Counter(i["part"] for i in instances)
    first_te = tes[0] if tes else None
    base = [i for i in instances if i["part"] == "mag" and (first_te is None or i["te"] is None
                                                             or round(i["te"], 2) == first_te)] or instances
    iop = _first(base, "iop_full")
    mosaic = "MOSAIC" in image_type
    positions = []
    if iop and not mosaic:
        # Projections on the unit slice normal at full precision (PS3.3 C.7.6.2.1.1); positions within
        # 0.001 mm of the previous one are the same slice (R4-F-023).
        r, c = iop[:3], iop[3:]
        n = (r[1] * c[2] - r[2] * c[1], r[2] * c[0] - r[0] * c[2], r[0] * c[1] - r[1] * c[0])
        norm = math.sqrt(sum(x * x for x in n))
        if norm:
            n = [x / norm for x in n]
            projected = sorted(sum(a * b for a, b in zip(i["ipp"], n)) for i in base
                               if i["ipp"] and len(i["ipp"]) == 3)
            for p in projected:
                if not positions or p - positions[-1] > 0.001:
                    positions.append(p)
    steps = [b - a for a, b in zip(positions, positions[1:])]
    thick = _first(instances, "thick")
    # 5.3: with one slice position the step is SpacingBetweenSlices, and the extent the thickness (R4-F-024).
    step = median(steps) if steps else _first(instances, "sbs") if len(positions) == 1 else None
    times = [i["acq_t"] for i in instances if i["acq_t"] is not None] or \
        [i["ser_t"] for i in instances if i["ser_t"] is not None]
    series_times = [i["ser_t"] for i in instances if i["ser_t"] is not None]
    bolus = _first(instances, "bolus_t")

    def rel(t):
        return round(t - t0, 3) if t is not None and t0 is not None else None

    record.update({
        "image_type": image_type, "localizer": "LOCALIZER" in image_type, "mosaic": mosaic,
        "software": _first(instances, "software") or "", "mr_acq": _first(instances, "mr_acq"),
        "scan_seq": _first(instances, "scan_seq") or [], "seq_var": _first(instances, "seq_var") or [],
        "scan_opt": _first(instances, "scan_opt") or [], "seq_name": _first(instances, "seq_name") or "",
        "tr_ms": _first(instances, "tr"), "te_ms": first_te if len(tes) == 1 else None,
        "ti_ms": _first(instances, "ti"), "flip_deg": _first(instances, "flip"), "etl": _first(instances, "etl"),
        "rows": _first(instances, "rows"), "cols": _first(instances, "cols"), "pixel_mm": _first(instances, "pixel"),
        "thick_mm": thick, "sbs_mm": _first(instances, "sbs"), "acq_matrix": _first(instances, "matrix"),
        "phase_dir": _first(instances, "phase_dir"), "pct_phase_fov": _first(instances, "pct_phase_fov"),
        "orientation": orientation(iop), "n_positions": len(positions) or None,
        "pos_min": round(positions[0], 4) if positions else None,
        "pos_max": round(positions[-1], 4) if positions else None,
        "step_mm": round(step, 4) if step is not None else None,
        "uniform_spacing": (max(steps) - min(steps) <= 0.05 + 0.01 * abs(step)) if steps else None,
        "extent_mm": round((len(positions) - 1) * step + thick, 3) if step is not None and thick is not None else None,
        "for_hash": _hash(_first(instances, "for")) if _first(instances, "for") else None,
        "acq_rel_s": rel(min(times) if times else None), "series_rel_s": rel(min(series_times) if series_times else None),
        "bolus_rel_s": rel(bolus), "contrast_agent": any(i["agent"] for i in instances),
        "parts": dict(sorted(parts.items())), "echoes": echoes,
        "desc_tokens": sorted({t for i in instances for t in i["desc"]}),
        "desc_phase": _first(instances, "desc_phase"),
        "multiframe": any(i["multiframe"] for i in instances),
        "has_image_type_text": any(i["image_type_text"] for i in instances),
        "has_b_value": any(i["b_value"] for i in instances),
    })
    return record


class UnreadableObject(ValueError):
    """An extracted object, which preparation accepted as DICOM, can no longer be read as DICOM (R4-F-007)."""


def read_series(root, inventory, stop=None, marks=None, signs=None):
    """{series_key: record} for one extraction (5.1). Non-MR objects and objects without Rows are skipped.

    marks, a dict, receives {series_key: reasons} for every series of the extraction, the skipped objects' too: why
    its images may hold text in their pixels (burned_in.dataset_reasons, 0.32.0), empty for an unmarked series.
    signs, a dict, receives {series_key: signs} for every series of MR images, Enhanced ones too (0.33.3), with an
    object that has one or more signs of a capture (burned_in.capture_signs, 0.33.2), marked or not.

    Every file in the inventory was a readable DICOM object when it was extracted. One that pydicom refuses,
    and that still holds neither SOPInstanceUID nor Modality when read with force, raises UnreadableObject:
    the session is then not ready (metadata_read_failed), never selected without it (R4-F-007).
    """
    import pydicom
    from pydicom.errors import InvalidDicomError
    by_series, sop_to_series = {}, {}
    total = len(inventory["files"])
    for number, item in enumerate(inventory["files"], 1):
        if stop is not None and stop.is_set():
            raise InterruptedError("Selection interrupted")
        path = Path(root) / item["name"]
        try:
            ds = pydicom.dcmread(path, stop_before_pixels=True, specific_tags=SELECT_TAGS)
        except InvalidDicomError:
            ds = pydicom.dcmread(path, force=True, stop_before_pixels=True, specific_tags=SELECT_TAGS)
        if "SOPInstanceUID" not in ds and "Modality" not in ds:
            # Its position only: extracted names are numbers, but the message reaches the log.
            raise UnreadableObject(f"extracted object {number:,} of {total:,} is not readable as DICOM")
        if marks is not None and ds.get("SeriesInstanceUID"):
            marks.setdefault(_hash(ds.SeriesInstanceUID), set()).update(burned_in.dataset_reasons(ds))
        if signs is not None and ds.get("SeriesInstanceUID") and (
                ds.get("SOPClassUID") == burned_in.MR_IMAGE_CLASS
                or ds.get("SOPClassUID") in burned_in.ENHANCED_MR_CLASSES):
            found = burned_in.capture_signs(ds)
            if found:
                signs.setdefault(_hash(ds.SeriesInstanceUID), set()).update(found)
        if "Rows" not in ds or str(ds.get("Modality", "MR")) != "MR":
            continue
        inst = _instance(ds)
        key = _hash(inst["series"])
        by_series.setdefault(key, []).append(inst)
        if inst["sop"]:
            sop_to_series[inst["sop"]] = key
    # One clock across midnight (0.21.0): the times of an exam that crossed it go on the next day before t0 is taken.
    first = session_clock([t for group in by_series.values() if not _mixed(group) for t in _record_times(group)])
    if first is not None:
        for group in by_series.values():
            for i in group:
                for field in ("acq_t", "ser_t", "bolus_t"):
                    if i[field] is not None and i[field] < first:
                        i[field] += DAY_S
    times = [i["acq_t"] if i["acq_t"] is not None else i["ser_t"] for group in by_series.values() for i in group]
    times = [t for t in times if t is not None]
    t0 = min(times) if times else None
    sitting = dict(zip(SITTING_FIELDS, _sitting([i for group in by_series.values() for i in group], t0)))
    records = {}
    for key, instances in sorted(by_series.items()):
        record = _series_record(key, instances, t0)
        if not record.get("mixed"):
            refs = {sop_to_series[uid] for i in instances for uid in i["refs"] if uid in sop_to_series}
            record["ref_series_keys"] = sorted(refs - {key})
        records[key] = record | sitting
    if marks is not None:
        for key in sorted(marks):
            marks[key] = burned_in.ordered(marks[key])
    for key in signs or ():
        signs[key] = sorted(signs[key])
    return records


def _sitting(instances, t0):
    """(sitting_key, t0_after_study_s) of a session, or (None, None) (0.19.0).

    A session has a sitting when every instance holds the same StudyDate and StudyTime, both set: separate exports
    of one exam keep them although each renames its UIDs. The key is a hash of the date and the time in seconds; the
    offset is the session's t0 (its first series, on the session's clock: session_clock, 0.21.0) in seconds after the
    StudyTime, None without a t0. An offset below -43,200 s means the exam crossed midnight after its StudyTime, so a
    day is added. The sitting key is a hash of StudyDate and StudyTime that can be reversed by trying every date and
    second, so the cache holds them in that form.
    """
    pairs = {(i["study_date"], i["study_t"]) for i in instances}
    if len(pairs) != 1:
        return None, None
    [(date, seconds)] = pairs
    if not date or seconds is None:
        return None, None
    offset = None
    if t0 is not None:
        offset = t0 - seconds
        if offset < -43200:
            offset += 86400
        offset = round(offset, 3)
    return _hash(f"{date} {seconds:.3f}"), offset


def nifti_header(path):
    """(dims, pixdim) from a gzipped single-file NIfTI-1 or NIfTI-2 header."""
    with gzip.open(path, "rb") as f:
        head = f.read(540)
    if len(head) < 348:
        raise ValueError("Truncated NIfTI header")
    endian = "<" if struct.unpack("<i", head[:4])[0] in (348, 540) else ">"
    if struct.unpack(endian + "i", head[:4])[0] == 348:
        return list(struct.unpack_from(endian + "8h", head, 40)), [round(x, 6) for x in struct.unpack_from(endian + "8f", head, 76)]
    if len(head) < 540:
        raise ValueError("Truncated NIfTI header")
    return list(struct.unpack_from(endian + "8q", head, 16)), [round(x, 6) for x in struct.unpack_from(endian + "8d", head, 104)]


def nifti_grid(path):
    """(spatial dims, voxel-to-world rows) of a gzipped NIfTI-1 or NIfTI-2 file.

    The rows are three [a, b, c, offset] lists from the sform, else the qform, else the voxel sizes.
    """
    with gzip.open(path, "rb") as f:
        head = f.read(540)
    if len(head) < 348:
        raise ValueError("Truncated NIfTI header")
    endian = "<" if struct.unpack("<i", head[:4])[0] in (348, 540) else ">"
    if struct.unpack(endian + "i", head[:4])[0] == 348:
        dims, pixdim = struct.unpack_from(endian + "8h", head, 40), struct.unpack_from(endian + "8f", head, 76)
        qcode, scode = struct.unpack_from(endian + "2h", head, 252)
        quatern, srows = struct.unpack_from(endian + "6f", head, 256), struct.unpack_from(endian + "12f", head, 280)
    else:
        if len(head) < 540:
            raise ValueError("Truncated NIfTI header")
        dims, pixdim = struct.unpack_from(endian + "8q", head, 16), struct.unpack_from(endian + "8d", head, 104)
        qcode, scode = struct.unpack_from(endian + "2i", head, 344)
        quatern, srows = struct.unpack_from(endian + "6d", head, 352), struct.unpack_from(endian + "12d", head, 400)
    size = [int(d) if i < dims[0] else 1 for i, d in enumerate(dims[1:4])]
    if scode > 0:
        return size, [list(srows[i * 4:i * 4 + 4]) for i in range(3)]
    zoom = [pixdim[1], pixdim[2], pixdim[3] * (-1 if pixdim[0] < 0 else 1)]
    if qcode <= 0:
        return size, [[zoom[i] if j == i else 0.0 for j in range(3)] + [0.0] for i in range(3)]
    b, c, d, *offset = quatern
    a = math.sqrt(max(0.0, 1 - b * b - c * c - d * d))
    rotation = [[a * a + b * b - c * c - d * d, 2 * (b * c - a * d), 2 * (b * d + a * c)],
                [2 * (b * c + a * d), a * a + c * c - b * b - d * d, 2 * (c * d - a * b)],
                [2 * (b * d - a * c), 2 * (c * d + a * b), a * a + d * d - c * c - b * b]]
    return size, [[rotation[i][j] * zoom[j] for j in range(3)] + [offset[i]] for i in range(3)]


def _numbers(path):
    return [float(x) for x in Path(path).read_text().split()]


def read_volumes(folder, nifti_root):
    """Facts of each published volume in a NIfTI session folder (5.2), from its inventory."""
    folder, nifti_root = Path(folder), Path(nifti_root)
    listed = {item["name"]: item for item in fsutil.read_json(folder / receipts.INVENTORY)["files"]}
    volumes = []
    for name in sorted(listed):
        if not name.endswith(".nii.gz") or name[:-7] + ".json" not in listed:
            continue
        stem = name[:-7]
        companions = []
        for other in sorted(listed):
            suffix = other[len(stem):] if other.startswith(stem) else None
            if not suffix or other == name or suffix == ".json":
                continue
            if suffix in (".bval", ".bvec"):
                kind = suffix[1:]
            elif (m := COMPANION.fullmatch(suffix)):
                kind = COMPANION_KINDS[re.match(r"[A-Za-z]+", m[1])[0]]
            else:
                continue
            companions.append({"name": other, "kind": kind, "sha256": listed[other]["sha256"]})
        raw = fsutil.read_json(folder / (stem + ".json"))
        sidecar = {k: raw[k] for k in SIDECAR_FIELDS if k in raw} if isinstance(raw, dict) else {}
        dims, pixdim = nifti_header(folder / name)
        gradients = None
        bval = next((c for c in companions if c["kind"] == "bval"), None)
        bvec = next((c for c in companions if c["kind"] == "bvec"), None)
        if bval and bvec:
            values = _numbers(folder / bval["name"])
            vectors = _numbers(folder / bvec["name"])
            rows = [vectors[i * len(values):(i + 1) * len(values)] for i in range(3)] \
                if values and len(vectors) == 3 * len(values) else [vectors]
            gradients = gradient_stats(values, rows, dims[4] if dims[0] >= 4 else 1)
        volumes.append({"relpath": (folder / name).relative_to(nifti_root).as_posix(), "name": name,
                        "sha256": listed[name]["sha256"], "json_sha256": listed[stem + ".json"]["sha256"],
                        # The scan type's folder, also below partial_coverage/ (0.29.0): select's labels stay.
                        "folder": coverage.scan_folder(name), "token": stem.rsplit("_", 1)[-1],
                        "companions": companions, "sidecar": sidecar, "dims": dims, "pixdim": pixdim,
                        "gradients": gradients})
    return volumes


def mark_volumes(volumes, inventory, header_marks=None, header_signs=None):
    """Gives each volume record its burned_in fields (0.32.0): "burned_in", why its images may hold text in their
    pixels (burned_in.volume_reasons: its series' marks in the extraction inventory and in header_marks, its own
    ImageType, and source_series_unknown for a series the inventory does not have), and "burned_in_tag_read", whether
    BurnedInAnnotation was read for the session: by prepare, or by select's header pass (header_marks, the cache
    entry's field; None when the headers were last read before 0.32.0). False for an inventory written before 0.32.0
    without header_marks, whose series are marked by their object classes only. And "capture_signs" (0.33.3), the signs
    of a capture it has (burned_in.volume_signs; header_signs: the cache entry's capture_signs), marked or not."""
    marks, tag_read = burned_in.inventory_marks(inventory, header_marks)
    series = {row["series_key"]: row for row in inventory.get("series") or ()}
    for v in volumes:
        key = v["sidecar"].get("source_series_key")
        v["burned_in"] = burned_in.volume_reasons(marks, key, v["sidecar"].get("ImageType"))
        v["burned_in_tag_read"] = tag_read
        v["capture_signs"] = burned_in.volume_signs(series.get(key, {}), (header_signs or {}).get(key), v["sidecar"])
    return volumes


def signs_unread(cached, inventory):
    """Whether a cache entry misses the signs of a capture of an Enhanced MR series: its headers were read before
    0.33.3, which reads them."""
    revision = (cached.get("burned_in") or {}).get("revision")
    return not (isinstance(revision, int) and revision >= 3) and any(
        burned_in.ENHANCED_MR_CLASSES & set(row.get("sop_classes") or ()) for row in inventory.get("series") or ())


def session_metadata(entry, conversion, cfg, stop=None, several=False):
    """(series, volumes, cached_series) for one ready session (7.3).

    several: the session's visit has more than one session. Its sitting fields (SITTING_FIELDS, 0.19.0) are then
    needed, so a cache entry written without them is read again, once, and written with them. A one-session visit
    never needs them and keeps its entry as it is.

    A changed conversion receipt refreshes only the volumes when the cached header facts still apply.

    Every entry written since 0.21.0 has the clock field (CLOCK). An entry without it whose times are more than 12 h
    apart (spans_half_day) may hold a session that crossed midnight on the old clock, so it is read again, once, and
    written with the field. Every other entry is right as it is (session_clock changes none of them) and is kept as
    it is: it gets the field the next time it is written for another reason, or never.

    Every volume record has its burned_in fields (0.32.0, mark_volumes). An entry written before, or for another
    extraction receipt (prepare --force-reextract writes a new inventory with the same contents), gets them from the
    extraction inventory, once, and is written with them; its header facts are kept. An entry whose headers were read
    by 0.32.0 or later also holds header_marks, each series' marks from those headers (read_series), and since 0.33.2
    capture_signs, the signs of a capture of each series that has any. The volumes get theirs from it (0.33.3), so an
    entry of 0.33.2 needs no other header pass, unless the session holds Enhanced MR images (signs_unread).
    """
    sid, label = entry["subject_id"], entry["label"]
    path = cfg.reports / ".selection_cache" / sid / f"{label}.json"
    keys = {"cache_version": CACHE_VERSION, "extraction_content_sha256": entry["content_sha256"],
            "conversion_receipt_id": conversion.get("receipt_id")}
    marked = {"revision": BURNED_IN, "extraction_receipt_id": entry["extraction"].get("receipt_id")}
    series, facts = None, {}
    if not cfg.audit:
        try:
            cached, inventory = fsutil.read_json(path), None
            current = current_series(cached, keys, several)
            if current and cached.get("burned_in") != marked:
                inventory = fsutil.read_json(entry["extraction"]["inventory"])
                current = not signs_unread(cached, inventory)
            if current and current_entry(cached, keys, several):
                if inventory is not None:
                    mark_volumes(cached["volumes"], inventory, cached.get("header_marks"), cached.get("capture_signs"))
                    if not cfg.dry_run:
                        fsutil.atomic_json(path, dict(cached, burned_in=marked))
                return cached["series"], cached["volumes"], True
            if current:
                series = cached["series"]
                facts = {k: cached[k] for k in ("header_marks", "capture_signs") if k in cached}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    cached_series = series is not None
    inventory = fsutil.read_json(entry["extraction"]["inventory"])
    if series is None:
        facts = {"header_marks": {}, "capture_signs": {}}
        series = read_series(entry["extraction"]["root"], inventory, stop, *facts.values())
    volumes = mark_volumes(read_volumes(Path(conversion["root"]), cfg.niftis), inventory, facts.get("header_marks"),
                           facts.get("capture_signs"))
    if not cfg.dry_run:
        fsutil.atomic_json(path, dict(keys, series=series, volumes=volumes, clock=CLOCK, burned_in=marked, **facts))
    return series, volumes, cached_series


def current_series(cached, keys, several=False):
    """Whether the extraction's cached header facts still apply."""
    series = cached["series"]
    return (cached.get("cache_version") == keys["cache_version"]
            and cached.get("extraction_content_sha256") == keys["extraction_content_sha256"]
            and isinstance(series, dict)
            and (cached.get("clock") == CLOCK or not spans_half_day(series))
            and (not several or all(f in r for r in series.values() for f in SITTING_FIELDS)))


def current_entry(cached, keys, several=False):
    """Whether both the header facts and the conversion's volume facts still apply."""
    return (cached.get("conversion_receipt_id") == keys["conversion_receipt_id"]
            and isinstance(cached.get("volumes"), list) and current_series(cached, keys, several))
