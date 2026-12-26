"""The image check (0.31.0): four numbers measured on each scan's image, and a sheet of the scans whose number is
unusual for their kind, for someone to look at. A flag is a warning only: nothing here chooses, ranks, leaves out or
moves a scan, and no other command reads a flag. Nobody rates anything (the owner's words, 2026-12-26: automatic, and
just a sheet of the flagged scans that someone can look at).

Which scans: on the master data, every scan summarize counts (study.units: each acquisition's first-echo magnitude
volume) of a type in MEASURED, the magnitude images of a head. Phase images and the derived maps (QSM, ADC, minIP)
have no air and no head signal to compare, the kept types (localizers, angiograms, perfusion) no whole head, so
they are not measured. A select folder is not checked: its scans were checked in the master data.

The four numbers (measure), each from the image alone, with numpy only (no brain extraction, no registration):
- snr: the head's mean signal over the noise of the air around it. The head is every voxel brighter than Otsu's
  threshold, on the image averaged in blocks of about BLOCK_MM; the air is everything outside the head's filled
  outline, AIR_MARGIN blocks away from it. The noise is the air's median over 1.1774 (the median of Rayleigh noise).
  An image whose air the scanner blanked (a median of 0) has no snr.
- air_signal_pct: what the air holds beyond noise, in percent of the head's signal: its mean minus 1.0645 times
  its median (the mean of Rayleigh noise). Ghosts, motion ripples and wrap-around put signal in the air in places,
  which lifts the mean and not the median. About 0 on a clean image.
- edge_pct: the largest share of an outer face of the image that the head covers, in percent, the face toward the
  feet left out (the neck always crosses it) when the header states an orientation: a head cut off by the image's
  edge, or wrapped around it. edge_side names the face (L, R, A, P, S, I).
- dark_slice_pct: the darkest slice's mean signal in percent of its darker neighbour's, 100 at most. Slices run
  along the axis with the largest voxel size; the two end slices and slices between nearly empty ones are not
  judged. Every volume of a 4D scan is read (a diffusion scan loses slices in its weighted volumes), and the
  worst counts. dark_slice names it (slice, or volume:slice, counted from 1).

What "unusual" is (flag): scans are compared within their group only: scan type, 2D or 3D, and field strength. In a
group of at least MIN_GROUP measured scans, a number is flagged when it lies on its bad side of the group's median
(low snr, high air signal, high edge share, low dark slice) by more than Z_LIMIT robust standard deviations of the
group (the modified z-score of Iglewicz and Hoaglin: 0.6745 (x - median) / MAD; with a MAD of 0, the mean absolute
deviation times 1.2533 in the MAD's place) and by more than the measure's least difference (LEAST), so that a group
whose scans all agree does not flag a difference nobody would see. snr is compared on a log scale, its least
difference a share of the median. most_unusual is a scan's largest distance over its four numbers, in units in which
Z_LIMIT is the limit: the robust standard deviation, or the least difference over Z_LIMIT when that is larger. Smaller
groups are measured and listed, never flagged. The limits are fixed: the same data gives the same sheet.

The numbers are kept in REPORT_ROOT/.image_check_cache/<subject>/<upload>.json, one file per upload, by each scan's
NIfTI path and its SHA-256 of the conversion's inventory, so a later run reads only new scans. The cache holds
NIfTI paths and numbers: no date and no description.

numpy is needed (it comes with the plots extra, or the image-check extra); without it the check is skipped and says
so, and the two files have their header only.
"""

from __future__ import annotations

import concurrent.futures as futures
import importlib.util
import itertools
import math
import sys
import time

from .. import coverage, fsutil, nifti
from ..describe import field_label, plural

REVISION = 1
CACHE = ".image_check_cache"
FLAGGED = "flagged_scans.csv"
MEASURES = "image_measures.csv"
# The scan types measured: the magnitude images of a head that summarize counts by acquisition.
MEASURED = ("T1", "T1_POST", "T2", "FLAIR", "DWI", "SWI", "GRE")
BLOCK_MM = 4.0  # the side of the blocks the head is outlined on
AIR_MARGIN = 2  # blocks between the head's outline and the air that is measured
MIN_AIR = 200  # the fewest air voxels a noise estimate needs
MIN_SIDE = 16  # the fewest voxels across each of the two largest axes, and
MIN_SLICES = 3  # along the third, for a scan to be measured at all
MIN_DARK_SLICES = 5  # the fewest slices for the dark slice number
NEIGHBOUR_FLOOR = 0.10  # a slice is judged when both neighbours' means reach this share of the brightest slice's
MAX_VOLUME_BYTES = 1024 * 1024 * 1024  # as review's images
RAYLEIGH_MEDIAN = 1.1774  # the median of Rayleigh noise over its sigma
RAYLEIGH_MEAN_OVER_MEDIAN = 1.0645  # the mean of Rayleigh noise over its median
MIN_GROUP = 10
Z_LIMIT = 3.5
# measure: (flag, bad side, scale, least difference from the group's median, the unit of the difference)
MEASURES_OF = {
    "snr": ("noise", "low", "log", 0.25, "share lower"),
    "air_signal_pct": ("ghosting_or_motion", "high", "linear", 0.3, "points higher"),
    "edge_pct": ("head_at_edge", "high", "linear", 10.0, "points higher"),
    "dark_slice_pct": ("dark_slice", "low", "linear", 10.0, "points lower"),
}
LEAST = {name: spec[3] for name, spec in MEASURES_OF.items()}
FLAGS = tuple(spec[0] for spec in MEASURES_OF.values())
FLAG_WORDS = {"noise": "noise", "ghosting_or_motion": "ghosting or motion", "head_at_edge": "head at the image edge",
              "dark_slice": "dark slice"}
NUMBERS = ("snr", "air_signal_pct", "edge_pct", "edge_side", "dark_slice_pct", "dark_slice")
# NIfTI data type code -> numpy type (export.deface.DTYPES).
DTYPES = {2: "u1", 4: "i2", 8: "i4", 16: "f4", 64: "f8", 256: "i1", 512: "u2", 768: "u4", 1024: "i8", 1280: "u8"}
# Why a scan has no numbers (not_measured), in the order the summary lists them.
REASONS = ("too_small", "not_an_intensity_image", "too_large", "blank", "unreadable", "missing")
REASON_WORDS = {"too_small": "too small", "not_an_intensity_image": "colour or complex", "too_large": "too large",
                "blank": "blank", "unreadable": "unreadable", "missing": "file missing"}
PROGRESS_SECONDS = 30
SIDES = (("L", "R"), ("P", "A"), ("I", "S"))  # the faces at the low and the high end of a world axis (RAS)

MEASURE_FIELDS = ["subject_id", "session", "date", "scan_type", "mr_acq", "field_t", "group", "group_scans",
                  "compared", *NUMBERS, "flags", "most_unusual", "not_measured", "source"]
FLAGGED_FIELDS = ["subject_id", "session", "date", "scan_type", "flags", "why", "most_unusual", "group",
                  "group_scans", "source"]


def available():
    """Whether numpy can be imported (a module blocked with sys.modules[name] = None counts as missing)."""
    try:
        return importlib.util.find_spec("numpy") is not None
    except (ImportError, ValueError):
        return False


# ---- one scan's numbers ------------------------------------------------------------------------------------------

def _axes(header):
    """(voxel sizes in mm, the slice axis, {voxel axis: (world axis, whether its index grows toward R, A or S)} or
    None without an orientation) of a read_header result. A voxel size the header does not state counts as 1 mm."""
    _, columns, _, source = coverage.grid(header)
    voxel = [math.sqrt(sum(x * x for x in column)) for column in columns]
    stated = all(math.isfinite(v) and v > 0 for v in voxel)
    sizes = voxel if stated else [1.0, 1.0, 1.0]
    across = max(range(3), key=lambda j: (round(sizes[j], 4), j))
    if not stated or source == "pixdim":
        return sizes, across, None
    order = max(itertools.permutations(range(3)),
                key=lambda p: sum(abs(columns[j][p[j]]) / voxel[j] for j in range(3)))
    return sizes, across, {j: (order[j], columns[j][order[j]] > 0) for j in range(3)}


def _otsu(np, values):
    """Otsu's threshold of some values: the cut of a 256-bin histogram (up to the 99.9th percentile, so a few
    bright voxels don't stretch it) with the largest variance between its two sides; None for constant values."""
    low, high = float(values.min()), float(np.percentile(values, 99.9))
    if not high > low:
        return None
    counts, edges = np.histogram(np.clip(values, low, high), bins=256, range=(low, high))
    centres = (edges[:-1] + edges[1:]) / 2
    weight = np.cumsum(counts).astype("f8")
    total = np.cumsum(counts * centres)
    below, above = weight[:-1], weight[-1] - weight[:-1]
    valid = (below > 0) & (above > 0)
    if not valid.any():
        return None
    mean_below = np.where(valid, total[:-1] / np.maximum(below, 1), 0)
    mean_above = np.where(valid, (total[-1] - total[:-1]) / np.maximum(above, 1), 0)
    between = np.where(valid, below * above * (mean_below - mean_above) ** 2, -1)
    return float(edges[int(np.argmax(between)) + 1])


def _filled(np, head):
    """The head's filled outline: a block is inside when, along each of the three axes, head blocks lie on both of
    its sides (or it is one), so the ventricles, the sinuses and the skull are inside and the air around is not."""
    inside = np.ones_like(head)
    for axis in range(3):
        forward = np.maximum.accumulate(head, axis=axis)
        backward = np.flip(np.maximum.accumulate(np.flip(head, axis), axis=axis), axis)
        inside &= forward & backward
    return inside | head


def _grown(np, mask, steps):
    """A mask grown by steps blocks along the three axes."""
    for _ in range(steps):
        grown = mask.copy()
        for axis in range(3):
            lower = [slice(None)] * 3
            upper = [slice(None)] * 3
            lower[axis], upper[axis] = slice(None, -1), slice(1, None)
            grown[tuple(upper)] |= mask[tuple(lower)]
            grown[tuple(lower)] |= mask[tuple(upper)]
        mask = grown
    return mask


def _dark(np, means):
    """(the darkest slice's mean in percent of its darker neighbour's, at most 100; its index from 0) of one volume's
    slice means, or None when no slice can be judged."""
    if len(means) < MIN_DARK_SLICES:
        return None
    floor = NEIGHBOUR_FLOOR * float(means.max())
    darker = np.minimum(means[:-2], means[2:])
    judged = darker >= floor
    if floor <= 0 or not judged.any():
        return None
    ratio = np.where(judged, means[1:-1] / np.where(judged, darker, 1), np.inf)
    k = int(np.argmin(ratio))
    return min(100.0, 100.0 * float(ratio[k])), k + 1


def _volume(np, data, header, shape):
    """One stored volume as a float32 array in its world values (scl_slope and scl_inter applied when they are
    usable), voxels that are not numbers as 0."""
    code = int(header["fields"]["datatype"][0])
    raw = np.frombuffer(data, dtype=np.dtype(DTYPES[code]).newbyteorder(header["endian"]),
                        count=math.prod(shape)).reshape(shape, order="F")
    volume = raw.astype("f4")
    slope, inter = header["fields"]["scl_slope"][0], header["fields"]["scl_inter"][0]
    if math.isfinite(slope) and slope != 0 and math.isfinite(inter) and (slope != 1 or inter != 0):
        volume = volume * np.float32(slope) + np.float32(inter)
    return np.nan_to_num(volume, copy=False, nan=0.0, posinf=0.0, neginf=0.0)


def measure_first(np, volume, sizes, world):
    """The numbers of a scan's first volume (a float array of three axes) but the dark slice: {"snr",
    "air_signal_pct", "edge_pct", "edge_side"}, a number None when it can't be measured; None for a blank image.
    sizes: the voxel sizes in mm; world: _axes' orientation, or None."""
    block = [max(1, min(n, round(BLOCK_MM / size))) for n, size in zip(volume.shape, sizes)]
    blocks = [n // b for n, b in zip(volume.shape, block)]
    trimmed = volume[:blocks[0] * block[0], :blocks[1] * block[1], :blocks[2] * block[2]]
    coarse = trimmed.reshape(blocks[0], block[0], blocks[1], block[1], blocks[2], block[2]).mean(axis=(1, 3, 5),
                                                                                                 dtype="f8")
    threshold = _otsu(np, coarse)
    if threshold is None:
        return None
    head = coarse > threshold
    if not head.any() or head.all():
        return None
    signal = float(coarse[head].mean())
    found = {"snr": None, "air_signal_pct": None, "edge_pct": None, "edge_side": ""}
    air = ~_grown(np, _filled(np, head), AIR_MARGIN)
    for axis in range(3):
        air = np.repeat(air, block[axis], axis=axis)
    values = trimmed[air]
    if values.size >= MIN_AIR and signal > 0:
        median, mean = float(np.median(values)), float(values.mean(dtype="f8"))
        if median > 0:
            found["snr"] = signal * RAYLEIGH_MEDIAN / median
        found["air_signal_pct"] = 100.0 * (mean - RAYLEIGH_MEAN_OVER_MEDIAN * max(median, 0.0)) / signal
    faces = []
    for axis in range(3):
        if head.shape[axis] < 2:
            continue
        for end in (0, 1):
            if world is not None:
                w, grows = world[axis]
                side = SIDES[w][end if grows else 1 - end]
            else:
                side = "xyz"[axis] + "-+"[end]
            if side != "I":
                faces.append((100.0 * float(np.take(head, -end, axis=axis).mean()), side))
    if faces:
        share, side = max(faces, key=lambda f: f[0])
        found["edge_pct"], found["edge_side"] = share, side if share > 0 else ""
    return found


def measure(path):
    """A scan's numbers, from its gzipped NIfTI: {"snr", "air_signal_pct", "edge_pct", "edge_side",
    "dark_slice_pct", "dark_slice", "not_measured"}. A scan that can't be measured has not_measured, one of REASONS,
    and no number. Never raises for a file: a file that is missing or can't be read is not_measured."""
    import numpy as np

    result = dict.fromkeys(NUMBERS, None) | {"edge_side": "", "dark_slice": "", "not_measured": ""}
    try:
        reading = nifti.voxel_blocks(path)
        header = next(reading)
        dims = header["dims"]
        shape = tuple(int(dims[i]) if i <= dims[0] else 1 for i in (1, 2, 3))
        code = int(header["fields"]["datatype"][0])
        if code not in DTYPES or header["bitpix"] != 8 * np.dtype(DTYPES[code]).itemsize:
            return result | {"not_measured": "not_an_intensity_image"}
        if sorted(shape)[1] < MIN_SIDE or min(shape) < MIN_SLICES:
            return result | {"not_measured": "too_small"}
        size, count = nifti.volume_layout(header)
        if size > MAX_VOLUME_BYTES:
            return result | {"not_measured": "too_large"}
        sizes, across, world = _axes(header)
        other = tuple(axis for axis in range(3) if axis != across)
        worst = None
        for index in range(count):
            volume = _volume(np, next(reading), header, shape)
            if index == 0:
                first = measure_first(np, volume, sizes, world)
                if first is None:
                    return result | {"not_measured": "blank"}
                result.update(first)
            dark = _dark(np, volume.mean(axis=other, dtype="f8"))
            if dark is not None and (worst is None or dark[0] < worst[0]):
                worst = (dark[0], index, dark[1])
        if worst is not None:
            result["dark_slice_pct"] = worst[0]
            result["dark_slice"] = f"{worst[1] + 1}:{worst[2] + 1}" if count > 1 else str(worst[2] + 1)
    except FileNotFoundError:
        return dict.fromkeys(NUMBERS, None) | {"edge_side": "", "dark_slice": "", "not_measured": "missing"}
    except (OSError, ValueError, EOFError, StopIteration, MemoryError):
        return dict.fromkeys(NUMBERS, None) | {"edge_side": "", "dark_slice": "", "not_measured": "unreadable"}
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in result.items()}


# ---- the study's scans, their numbers and the cache ----------------------------------------------------------------

def group_of(modality, acq, field):
    """A scan's group: its type, 2D or 3D, and field strength, for example 'T1 3D 3 T' ('T2 2D unknown field' when
    the headers state none, 'DWI unknown 1.5 T' without an acquisition type)."""
    strength = field_label(field)
    return f"{modality} {acq if acq in ('2D', '3D') else 'unknown'} " \
           f"{'unknown field' if strength == 'unknown' else strength}"


def scans_of(visits):
    """The scans to measure: one entry per counted unit of a MEASURED type of the counted visits (study.units), in
    the visits' order: {"subject", "session", "day", "scan_type", "mr_acq", "field", "group", "relpath", "sha256"}."""
    found = []
    for v in visits:
        for m in MEASURED:
            for unit in v["modalities"].get(m, ()):
                acq = unit.get("acq") if unit.get("acq") in ("2D", "3D") else ""
                found.append({"subject": v["subject"], "session": v.get("session", ""), "day": v["day"],
                              "scan_type": m, "mr_acq": acq, "field": unit.get("field"),
                              "group": group_of(m, acq, unit.get("field")), "relpath": unit.get("relpath") or "",
                              "sha256": unit.get("sha256") or ""})
    return found


def _cache_path(reports, relpath):
    """The cache file of a scan's upload, <subject>/<upload>.json: its NIfTI path is <subject>/<upload>/<scan
    type>/<file> below the NIfTI root's Subjects folder, or .../<upload>/partial_coverage/<scan type>/<file>. None
    for any other path, whose scan is measured each time."""
    upload = relpath.split("/")[:-2]
    if upload and upload[-1] == coverage.FOLDER:
        upload = upload[:-1]
    if len(upload) < 2 or any(part in ("", ".", "..") for part in upload[-2:]):
        return None
    return reports / CACHE / upload[-2] / f"{upload[-1]}.json"


def _cached(path):
    """{NIfTI path: {"sha256", the numbers}} of a cache file of this revision; empty for any other file."""
    try:
        data = fsutil.read_json(path)
        if data["revision"] == REVISION and isinstance(data["scans"], dict):
            return {k: v for k, v in data["scans"].items() if isinstance(v, dict)}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


def _numbers(niftis, scan):
    try:
        return measure(niftis / scan["relpath"]) if scan["relpath"] else _not_measured("missing")
    except Exception:  # noqa: BLE001  (numpy on an odd image: this scan only, never the summary)
        return _not_measured("unreadable")


def _not_measured(reason):
    return dict.fromkeys(NUMBERS, None) | {"edge_side": "", "dark_slice": "", "not_measured": reason}


def _upload(cfg, path, scans, stop):
    """Give each scan of one upload its numbers, from the cache (the same SHA-256 and every field) or measured now;
    the cache file is written when a scan was measured. Returns the scans measured now. A scan not reached before a
    stop keeps no numbers."""
    cached = _cached(path) if path is not None else {}
    kept, fresh = {}, 0
    for scan in scans:
        entry = cached.get(scan["relpath"])
        if entry is None or not scan["sha256"] or entry.get("sha256") != scan["sha256"] or \
                any(key not in entry for key in (*NUMBERS, "not_measured")):
            if stop is not None and stop.is_set():
                break
            entry = dict(_numbers(cfg.niftis, scan), sha256=scan["sha256"])
            fresh += 1
        scan.update({key: entry[key] for key in (*NUMBERS, "not_measured")})
        kept[scan["relpath"]] = entry
    # A file that is missing or can't be read now may be there the next time: it is not kept.
    kept = {k: v for k, v in kept.items() if v["sha256"] and v["not_measured"] not in ("missing", "unreadable")}
    if fresh and path is not None and kept:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fsutil.atomic_json(path, {"revision": REVISION, "scans": dict(cached, **kept)})
        except OSError:
            pass  # the numbers are still in this run's files; the next run measures again
    return fresh


def read(cfg, visits, stop=None):
    """Every scan to check of the counted visits, with its numbers: (scans, measured now). The uploads are read
    cfg.workers at once (the files are decompressed and measured outside the interpreter's lock). A stderr line every
    PROGRESS_SECONDS while scans are measured. Stops early when stop is set (summarize then writes nothing; the cache
    keeps the uploads finished)."""
    scans = scans_of(visits)
    uploads = {}
    for scan in scans:
        path = _cache_path(cfg.reports, scan["relpath"])
        uploads.setdefault(path if path is not None else scan["relpath"], (path, []))[1].append(scan)
    started = last = time.monotonic()
    fresh = done = 0
    with futures.ThreadPoolExecutor(max_workers=max(1, int(getattr(cfg, "workers", 1) or 1))) as pool:
        waiting = [pool.submit(_upload, cfg, path, own, stop) for path, own in uploads.values()]
        for finished in futures.as_completed(waiting):
            fresh += finished.result()
            done += 1
            now = time.monotonic()
            if fresh and now - last >= PROGRESS_SECONDS:
                minutes = int((now - started) // 60)
                print(f"Measuring images: {done} of {len(uploads)} uploads; "
                      f"{f'{minutes} min' if minutes else 'under 1 min'} elapsed", file=sys.stderr, flush=True)
                last = now
    return scans, fresh


# ---- what is unusual -------------------------------------------------------------------------------------------------

def _median(values):
    ordered = sorted(values)
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


def _spread(values, centre):
    """A group's robust standard deviation: MAD / 0.6745, or with a MAD of 0 the mean absolute deviation times
    1.2533 (Iglewicz and Hoaglin); 0 when every value is the same."""
    away = [abs(x - centre) for x in values]
    mad = _median(away)
    return mad / 0.6745 if mad > 0 else 1.2533 * sum(away) / len(away)


def _why(name, scan, typical):
    """A flag's reason in words, with the scan's number and its group's typical one (the median)."""
    value = scan[name]
    if name == "snr":
        return f"signal to noise {value:.1f} (typical {typical:.1f})"
    if name == "air_signal_pct":
        return f"signal in the air {value:.1f}% of the head's (typical {typical:.1f}%)"
    if name == "edge_pct":
        return f"head covers {value:.0f}% of the {scan['edge_side']} face (typical {typical:.0f}%)"
    return f"slice {scan['dark_slice']} at {value:.0f}% of its neighbour (typical {typical:.0f}%)"


def flag(scans):
    """Compare every scan with its group, in place: each scan gains "group_scans" (the group's measured scans),
    "compared" (whether the group has MIN_GROUP of them), "flags" (FLAGS names, in that order), "why" (a reason per
    flag) and "most_unusual" (its largest distance on a bad side, over Z_LIMIT when it is flagged; None when nothing
    was compared). Returns {group: measured scans}."""
    groups = {}
    for scan in scans:
        scan.update(flags=[], why=[], most_unusual=None, group_scans=0, compared=False)
        groups.setdefault(scan["group"], []).append(scan)
    sizes = {}
    for key, members in groups.items():
        measured = [s for s in members if not s["not_measured"]]
        sizes[key] = len(measured)
        for scan in members:
            scan.update(group_scans=len(measured), compared=len(measured) >= MIN_GROUP and not scan["not_measured"])
        if len(measured) < MIN_GROUP:
            continue
        for name, (word, side, scale, least, _) in MEASURES_OF.items():
            having = [s for s in measured if s[name] is not None and (scale != "log" or s[name] > 0)]
            if len(having) < MIN_GROUP:
                continue
            values = [math.log(s[name]) if scale == "log" else s[name] for s in having]
            centre = _median(values)
            # The least difference as a floor under the spread: past Z_LIMIT, a scan is past both limits.
            spread = max(_spread(values, centre), (-math.log(1 - least) if scale == "log" else least) / Z_LIMIT)
            typical = math.exp(centre) if scale == "log" else centre
            for scan, x in zip(having, values):
                distance = (centre - x if side == "low" else x - centre) / spread
                if scan["most_unusual"] is None or distance > scan["most_unusual"]:
                    scan["most_unusual"] = distance
                if distance > Z_LIMIT:
                    scan["flags"].append(word)
                    scan["why"].append(_why(name, scan, typical))
    return sizes


# ---- the files and the summary's block -------------------------------------------------------------------------------

def _order(scan):
    return scan["subject"], scan["day"], scan["session"], scan["relpath"]


def _number(value, digits):
    return "" if value is None else f"{value:.{digits}f}"


def measure_rows(scans, day_text):
    """data/image_measures.csv: a row per scan checked, by subject, date and NIfTI path: its group, whether it was
    compared, its numbers, its flags and why it has no numbers. day_text: a day ordinal as the CSV's date."""
    rows = []
    for s in sorted(scans, key=_order):
        rows.append({"subject_id": s["subject"], "session": s["session"], "date": day_text(s["day"]),
                     "scan_type": s["scan_type"], "mr_acq": s["mr_acq"],
                     "field_t": "" if s["field"] is None else f"{s['field']:g}", "group": s["group"],
                     "group_scans": str(s["group_scans"]), "compared": "true" if s["compared"] else "false",
                     "snr": _number(s["snr"], 1), "air_signal_pct": _number(s["air_signal_pct"], 2),
                     "edge_pct": _number(s["edge_pct"], 1), "edge_side": s["edge_side"],
                     "dark_slice_pct": _number(s["dark_slice_pct"], 1), "dark_slice": s["dark_slice"],
                     "flags": ";".join(s["flags"]), "most_unusual": _number(s["most_unusual"], 1),
                     "not_measured": s["not_measured"], "source": s["relpath"]})
    return rows


def flagged_rows(scans, day_text):
    """data/flagged_scans.csv, the sheet to look through: a row per flagged scan, by subject, date and NIfTI path:
    its flags, the reason of each in words, how unusual it is and its group."""
    rows = []
    for s in sorted((s for s in scans if s["flags"]), key=_order):
        rows.append({"subject_id": s["subject"], "session": s["session"], "date": day_text(s["day"]),
                     "scan_type": s["scan_type"], "flags": ";".join(s["flags"]), "why": "; ".join(s["why"]),
                     "most_unusual": _number(s["most_unusual"], 1), "group": s["group"],
                     "group_scans": str(s["group_scans"]), "source": s["relpath"]})
    return rows


def counts(scans, sizes):
    """The summary's Image check block, counts only: the scans measured, flagged (and per flag), the groups compared
    and those too small with their scans, and the scans not measured by reason."""
    measured = [s for s in scans if not s["not_measured"]]
    small = {key: n for key, n in sizes.items() if n < MIN_GROUP}
    return {"scans": len(scans), "measured": len(measured), "flagged": sum(bool(s["flags"]) for s in scans),
            "flags": {word: sum(word in s["flags"] for s in scans) for word in FLAGS},
            "groups": len(sizes) - len(small), "small_groups": sum(n > 0 for n in small.values()),
            "small_scans": sum(small.values()),
            "not_measured": {reason: n for reason in REASONS
                             if (n := sum(s["not_measured"] == reason for s in scans))}}


def run(cfg, visits, stop=None):
    """The image check of the master data's counted visits: {"skip": why it did not run, or "", "scans", "counts",
    "fresh": scans measured now}. Skipped on a dry run, with --no-image-check and without numpy."""
    skip = "dry run" if cfg.dry_run else "--no-image-check" if not getattr(cfg, "image_check", True) else \
        "" if available() else "numpy is not installed: install mri-dicom-pipeline[image-check]"
    if skip:
        return {"skip": skip, "scans": [], "counts": None, "fresh": 0}
    scans, fresh = read(cfg, visits, stop)
    if stop is not None and stop.is_set():
        return {"skip": "stopped", "scans": [], "counts": None, "fresh": fresh}
    sizes = flag(scans)
    return {"skip": "", "scans": scans, "counts": counts(scans, sizes), "fresh": fresh}


def summary_lines(check, prose, data=True):
    """The summary's Image check block (0.31.0), counts only. prose: summary's writer of a block line of running
    text; data: whether data/ is written."""
    if check["skip"]:
        return ["", f"Image check: not run ({check['skip']})"]
    c = check["counts"]
    out = ["", f"Image check, {plural(c['measured'], 'scan')} measured"]
    kinds = ", ".join(f"{FLAG_WORDS[word]} {n}" for word, n in c["flags"].items())
    out += prose("flagged", f"{plural(c['flagged'], 'scan')} to look at" + (f": {kinds}" if c["flagged"] else "")
                 + "; a flag is a warning only: nothing is chosen or left out")
    compared = f"{plural(c['groups'], 'group')} of scan type, 2D or 3D and field strength"
    if c["small_groups"]:
        compared += f"; {plural(c['small_scans'], 'scan')} in {plural(c['small_groups'], 'group')} of fewer than " \
                    f"{MIN_GROUP} not compared"
    out += prose("compared", compared)
    if c["not_measured"]:
        out += prose("not measured", f"{plural(sum(c['not_measured'].values()), 'scan')}: " + ", ".join(
            f"{n} {REASON_WORDS[reason]}" for reason, n in c["not_measured"].items()))
    if data:
        out += prose("files", f"the flagged scans in data/{FLAGGED}, every scan's numbers in data/{MEASURES}")
    return out


def criteria():
    """criteria.json's image_check (0.31.0): the scan types measured and the fixed limits of the comparison."""
    return {"revision": REVISION, "scan_types": list(MEASURED), "groups": ["scan_type", "mr_acq", "field_t"],
            "min_group": MIN_GROUP, "robust_z_limit": Z_LIMIT,
            "measures": {name: {"flag": word, "bad_side": side, "scale": scale, "least_difference": least,
                                "least_difference_unit": unit}
                         for name, (word, side, scale, least, unit) in MEASURES_OF.items()}}
