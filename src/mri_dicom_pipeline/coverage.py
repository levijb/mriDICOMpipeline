"""Brain coverage of converted volumes (0.29.0): which scans don't cover the whole brain.

Pure functions over a NIfTI header (nifti.read_header's result) and the converter's sidecar; nothing here reads a
file. convert files a partial volume in <session>/partial_coverage/<scan type>/ under its usual name and writes the
block (assess) into every volume's sidecar; scan_info writes the six columns (cells) from the block, or, for a
conversion made before 0.29.0, from a block computed here from its headers and sidecars (those are never moved).

Measuring: each volume's grid comes from its sform, else its qform, else its voxel sizes alone (as
selection.metadata.nifti_grid, which select keeps for itself). A voxel axis's length is its voxel count times its
voxel size; the voxel axes are assigned to LR, AP and SI by the best-aligned permutation, so an oblique slab is
measured across its own thickness. A length of 0 or not a number means the header states no geometry: the volume is
not measured and gets no verdict.

Which volumes are assessed (the owner's list, 2026-12-18): the types in ASSESSED, unless the volume is a localizer by
its ImageType or a single slice. Every other volume is measured and recorded, never assessed and never moved, so a
type classify adds later is recorded until someone decides.

Partial when either rule finds a reason:
1. absolute: a length under MINIMUM_MM;
2. relative (the overlap reading, review of 2026-12-18): with a reference, the conversion's largest 3D T1 or T1_POST
   that passes rule 1, the length the scan shares with the reference along each of its own axes, as a fraction of the
   reference's length capped at the nominal brain (NOMINAL_MM), is under RELATIVE. The reference is per conversion
   (one upload): a one-scan ZIP has none, so only rule 1 applies there.
Clues (fixed words, never description text) are evidence only: they never decide.
"""

from __future__ import annotations

import itertools
import math
import re

CHECK_REVISION = 1
FOLDER = "partial_coverage"
AXES = ("LR", "AP", "SI")
MINIMUM_MM = {"LR": 100.0, "AP": 120.0, "SI": 90.0}
NOMINAL_MM = {"LR": 140.0, "AP": 170.0, "SI": 130.0}
RELATIVE = 0.60
SMALL_FOV_MM = 180.0
OBLIQUE_DEG = 10.0
# The owner's list (2026-12-18). Every other type (LOCALIZER, MRA, MRV, PERFUSION, SWI_MINIP, OTHER, ...) is never
# assessed.
ASSESSED = frozenset({"T1", "T1_POST", "FLAIR", "T2", "DWI", "SWI", "SWI_PHASE", "ADC", "EADC", "QSM", "GRE"})
REFERENCE_TYPES = frozenset({"T1", "T1_POST"})
PLANES = {"SI": "axial", "AP": "coronal", "LR": "sagittal"}
ORBIT = frozenset({"ORBIT", "ORBITS", "ORB"})
FAT_SAT = frozenset({"FS", "FATSAT", "SPIR", "SPAIR", "STIR"})
# The scan CSVs' columns (scan_info), in their order, after the existing ones.
COLUMNS = ("coverage_mm", "slice_plane", "fov_mm", "t1_fraction", "partial_coverage", "coverage_clues")
# NIfTI spatial units (xyzt_units & 7): metres and micrometres; anything else is taken as millimetres.
UNITS = {1: 1000.0, 3: 0.001}


def scan_folder(name):
    """The scan-type folder of a file's name inside a session folder ("T1/x.nii.gz" and "partial_coverage/T1/x.nii.gz"
    give "T1"; a name with no folder gives ""). select reads a volume's type from it, so its labels don't change."""
    parts = name.split("/")
    if len(parts) > 2 and parts[0] == FOLDER:
        return parts[1]
    return parts[0] if len(parts) > 1 else ""


def grid(header):
    """(sizes, columns, origin, source) of a read_header result, in millimetres.

    sizes: the voxel counts of the three spatial axes (a 2D image has 1 slice; dims 4 to 7 are left out); columns:
    each voxel axis's step in world space; origin: the first voxel's centre; source: "sform", "qform" or "pixdim".
    """
    fields, dims = header["fields"], header["dims"]
    sizes = [int(dims[i]) if i <= dims[0] else 1 for i in (1, 2, 3)]
    scale = UNITS.get(int(fields["xyzt_units"][0]) & 7, 1.0)
    pixdim = fields["pixdim"]
    if fields["sform_code"][0] > 0:
        rows = (fields["srow_x"], fields["srow_y"], fields["srow_z"])
        return (sizes, [[rows[r][c] * scale for r in range(3)] for c in range(3)],
                [rows[r][3] * scale for r in range(3)], "sform")
    if fields["qform_code"][0] > 0:
        b, c, d = fields["quatern_bcd"]
        a = math.sqrt(max(0.0, 1 - b * b - c * c - d * d))
        rotation = [[a * a + b * b - c * c - d * d, 2 * (b * c - a * d), 2 * (b * d + a * c)],
                    [2 * (b * c + a * d), a * a + c * c - b * b - d * d, 2 * (c * d - a * b)],
                    [2 * (b * d - a * c), 2 * (c * d + a * b), a * a + d * d - c * c - b * b]]
        zoom = (pixdim[1], pixdim[2], pixdim[3] * (-1 if pixdim[0] < 0 else 1))
        return (sizes, [[rotation[r][c] * zoom[c] * scale for r in range(3)] for c in range(3)],
                [x * scale for x in fields["qoffset_xyz"]], "qform")
    return sizes, [[pixdim[c + 1] * scale if r == c else 0.0 for r in range(3)] for c in range(3)], [0.0] * 3, "pixdim"


def dicom_normal(sidecar):
    """The slice normal of the converter's ImageOrientationPatientDICOM (the DICOM row and column directions), or
    None. dcm2niix rotates a 3D acquisition to the nearest orthogonal orientation, so an isotropic grid alone can't
    say which axis held the slices."""
    values = sidecar.get("ImageOrientationPatientDICOM") if isinstance(sidecar, dict) else None
    try:
        row, column = [float(x) for x in values[:3]], [float(x) for x in values[3:6]]
    except (TypeError, ValueError, IndexError):
        return None
    if len(column) != 3:
        return None
    normal = [row[1] * column[2] - row[2] * column[1], row[2] * column[0] - row[0] * column[2],
              row[0] * column[1] - row[1] * column[0]]
    size = math.sqrt(sum(x * x for x in normal))
    return [x / size for x in normal] if math.isfinite(size) and size > 0 else None


def measure(header, normal=None):
    """A volume's measurements, or None when its header states no geometry (a length of 0 or not a number).

    Returns {"grid", "sizes", "columns", "origin", "coverage_mm": {axis: mm}, "slice_plane", "obliquity_deg",
    "fov_mm", "directions": {axis: unit vector}}. Lengths are rounded to 0.1 mm, and the rules compare the rounded
    value, so a printed length and its verdict agree. The slice axis has the largest voxel size. When two or three
    axes share it (an isotropic 3D scan), the DICOM slice normal decides (dicom_normal: normal, from the sidecar),
    and without one the later voxel axis (dcm2niix stores 2D slices along the third). A grid from the voxel sizes
    alone states no orientation, so its plane is "unknown". fov_mm: the two other lengths, in LR, AP, SI order.
    """
    sizes, columns, origin, source = grid(header)
    numbers = [x for column in columns for x in column] + list(origin)
    if not all(math.isfinite(x) for x in numbers):
        return None
    voxel = [math.sqrt(sum(x * x for x in column)) for column in columns]
    lengths = [n * v for n, v in zip(sizes, voxel)]
    if not all(math.isfinite(x) and x > 0 for x in lengths):
        return None
    # The best-aligned assignment of voxel axes to world axes; max keeps the first of equals (the identity first).
    order = max(itertools.permutations(range(3)),
                key=lambda p: sum(abs(columns[j][p[j]]) / voxel[j] for j in range(3)))
    axis_of = {AXES[order[j]]: j for j in range(3)}
    coverage = {w: round(lengths[axis_of[w]], 1) for w in AXES}
    across = max(range(3), key=lambda j: (round(voxel[j], 4), j))
    plane_axis = AXES[order[across]]
    cosine = min(1.0, abs(columns[across][order[across]]) / voxel[across])
    shared = sum(round(v, 4) == round(voxel[across], 4) for v in voxel) > 1
    if shared and normal is not None:
        w = max(range(3), key=lambda i: abs(normal[i]))
        plane_axis, cosine = AXES[w], min(1.0, abs(normal[w]))
    directions = {}
    for w, j in axis_of.items():
        unit = [x / voxel[j] for x in columns[j]]
        directions[w] = [-x for x in unit] if unit[AXES.index(w)] < 0 else unit
    return {"grid": source, "sizes": sizes, "columns": columns, "origin": list(origin), "coverage_mm": coverage,
            "slice_plane": "unknown" if source == "pixdim" else PLANES[plane_axis],
            "obliquity_deg": round(math.degrees(math.acos(cosine)), 1),
            "fov_mm": [coverage[w] for w in AXES if w != plane_axis], "directions": directions}


def interval(measured, unit):
    """(low, high) of a measured volume's box along a unit direction: the box runs from voxel index -0.5 to n - 0.5
    on each axis, so it holds every voxel whole."""
    low = high = sum(o * u for o, u in zip(measured["origin"], unit))
    for n, column in zip(measured["sizes"], measured["columns"]):
        step = sum(c * u for c, u in zip(column, unit))
        ends = (-0.5 * step, (n - 0.5) * step)
        low, high = low + min(ends), high + max(ends)
    return low, high


def _number(value):
    return format(value, "g")


def absolute_reasons(measured):
    """Rule 1: a reason for each length under its minimum, in LR, AP, SI order (for example "SI 52 mm < 90")."""
    lengths = measured["coverage_mm"]
    return [f"{w} {_number(lengths[w])} mm < {_number(MINIMUM_MM[w])}" for w in AXES if lengths[w] < MINIMUM_MM[w]]


def reference_fractions(measured, reference):
    """Rule 2's measure: along each of the scan's own axes, the length its box shares with the reference's box, as a
    fraction of the reference's length on that axis capped at the nominal brain; at most 1, rounded to 0.01."""
    fractions = {}
    for w in AXES:
        unit = measured["directions"][w]
        low, high = interval(measured, unit)
        reference_low, reference_high = interval(reference, unit)
        shared = max(0.0, min(high, reference_high) - max(low, reference_low))
        fractions[w] = round(min(1.0, shared / min(reference["coverage_mm"][w], NOMINAL_MM[w])), 2)
    return fractions


def relative_reasons(fractions):
    """Rule 2: a reason for each axis under RELATIVE, in LR, AP, SI order (for example "SI 23% of T1 < 60%")."""
    return [f"{w} {fractions[w] * 100:.0f}% of T1 < {RELATIVE * 100:.0f}%" for w in AXES if fractions[w] < RELATIVE]


def _tokens(text):
    """Upper-case words of letters and digits of one description, as classify splits them."""
    return [t for t in re.split(r"[^A-Z0-9]+", text.upper()) if t] if isinstance(text, str) else []


def clues(sidecar, fov_mm):
    """The clue words of a volume, sorted: evidence only, never a verdict, and never the description's own text."""
    names = [_tokens(sidecar.get(k)) for k in ("SeriesDescription", "ProtocolName")]
    studies = [_tokens(sidecar.get(k)) for k in ("StudyDescription", "ProcedureStepDescription")]
    found = set()
    if any(ORBIT & set(words) for words in names):
        found.add("orbit_name")
    if any(ORBIT & set(words) for words in studies):
        found.add("orbit_study")
    if any(FAT_SAT & set(words) or ("FAT", "SAT") in zip(words, words[1:]) for words in names):
        found.add("fat_sat_name")
    if fov_mm and any(x < SMALL_FOV_MM for x in fov_mm):
        found.add("small_fov")
    return sorted(found)


def _image_type(sidecar):
    value = sidecar.get("ImageType")
    values = value.split("\\") if isinstance(value, str) else value if isinstance(value, list) else []
    return {str(x).strip().upper() for x in values}


def assessed(volume, measured):
    """True when a volume gets a verdict: measured, of an ASSESSED type, not a localizer by its ImageType, and not a
    single slice (one slice can't be a brain volume: screen saves, secondary captures, reports)."""
    return (measured is not None and volume["scan_type"] in ASSESSED
            and "LOCALIZER" not in _image_type(volume["sidecar"]) and min(measured["sizes"]) > 1)


def choose_reference(volumes, measured, judged):
    """The conversion's reference: of the assessed 3D T1 and T1_POST volumes with no rule 1 reason, the largest
    LR x AP x SI box, a tie going to the first key; None without one. judged: {key: rule 1 reasons} of the assessed
    volumes."""
    candidates = [key for key in sorted(judged) if not judged[key]
                  and volumes[key]["scan_type"] in REFERENCE_TYPES
                  and str(volumes[key]["sidecar"].get("MRAcquisitionType") or "").strip().upper() == "3D"]
    return max(candidates, key=lambda key: math.prod(measured[key]["coverage_mm"].values()), default=None)


def assess(volumes):
    """{key: block} for the volumes of one conversion (one upload's converter output, or one session folder).

    volumes: {key: {"header": a read_header result, "scan_type": convert's folder for it, "sidecar": the converter's
    sidecar (or the published one)}}. Derived copies (_ROI, _Eq_, _Tilt_, _ADC) are left out by the caller: they
    follow their volume. A block: {"revision", "grid", "coverage_mm" [LR, AP, SI], "slice_plane", "obliquity_deg",
    "fov_mm", "reference_fraction" [LR, AP, SI] or None, "partial" (None when not assessed), "reasons", "clues"};
    the measurements are None when the volume is not measured.
    """
    measured = {key: measure(v["header"], dicom_normal(v["sidecar"])) for key, v in volumes.items()}
    judged = {key: absolute_reasons(measured[key]) for key, v in volumes.items() if assessed(v, measured[key])}
    reference = choose_reference(volumes, measured, judged)
    blocks = {}
    for key in sorted(volumes):
        m, reasons, fractions = measured[key], list(judged.get(key, ())), None
        if key in judged and reference is not None:
            fractions = reference_fractions(m, measured[reference])
            reasons += relative_reasons(fractions)
        blocks[key] = {
            "revision": CHECK_REVISION, "grid": grid(volumes[key]["header"])[3],
            "coverage_mm": [m["coverage_mm"][w] for w in AXES] if m else None,
            "slice_plane": m["slice_plane"] if m else None, "obliquity_deg": m["obliquity_deg"] if m else None,
            "fov_mm": m["fov_mm"] if m else None,
            "reference_fraction": [fractions[w] for w in AXES] if fractions else None,
            "partial": bool(reasons) if key in judged else None, "reasons": reasons,
            "clues": clues(volumes[key]["sidecar"], m["fov_mm"] if m else None)}
    return blocks


def is_partial(block):
    """True for a block whose volume goes to partial_coverage/."""
    return isinstance(block, dict) and block.get("partial") is True


def cells(block):
    """The six scan-CSV cells (COLUMNS) of a block; every cell empty for None or a block that can't be read."""
    empty = dict.fromkeys(COLUMNS, "")
    if not isinstance(block, dict):
        return empty
    try:
        def mm(values):
            return " × ".join(_number(float(x)) for x in values) if values else ""

        plane = str(block.get("slice_plane") or "")
        if plane and plane != "unknown" and float(block.get("obliquity_deg") or 0) > OBLIQUE_DEG:
            plane += f" oblique {float(block['obliquity_deg']):.0f}°"
        fractions = block.get("reference_fraction")
        return {"coverage_mm": mm(block.get("coverage_mm")), "slice_plane": plane, "fov_mm": mm(block.get("fov_mm")),
                "t1_fraction": " × ".join(f"{float(x):.2f}" for x in fractions) if fractions else "",
                "partial_coverage": "; ".join(map(str, block.get("reasons") or ())) if is_partial(block) else "",
                "coverage_clues": "; ".join(map(str, block.get("clues") or ()))}
    except (TypeError, ValueError, KeyError):
        return empty
