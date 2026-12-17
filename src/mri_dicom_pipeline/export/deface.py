"""Defacing for export (0.18.0): every scan of a visit, with pydeface's template and face mask and FSL's flirt.

pydeface registers its template to one image and multiplies its face mask, brought into that image's grid, into the
image. Its own command handles 4D images and other grids poorly, so the export runs the same two flirt steps itself
(fsl.FslTools) and does the rest here, per visit:

1. Left out before anything runs (plan): a projection (an angio with rec-mip holds projections, not a volume in the
   head's space: projection_not_defaceable), a file that can't be read as NIfTI (unreadable_nifti), and one whose data
   type isn't an integer or float type (unsupported_datatype).
2. Grid groups: files whose grids match (selection.bids.same_grid: the same matrix, every corner within half a voxel)
   share one mask. Each group's registration image is its first structural scan (T1, T1_POST, T2, FLAIR), else its
   first magnitude image, else its dwi, else another map. A phase image never is: a group of phase images only is left
   out (no_registrable_image).
3. The registration image in 3D: a 3D file as it is; of a 4D file its first volume, and of a dwi its first b0 (b at
   most B0_MOST in its .bval).
4. The reference: the first structural group, in role order, whose template registration (tools.template_mask)
   passes the checks below.
5. Every other group: the reference registered rigidly to the group's 3D image (6 degrees of freedom, starting from
   the headers, no search, mutual information), and pydeface's face mask carried through both transforms into the
   group's grid in one resampling (tools.rigid_mask). So a group's mask never ends at the reference's field of view;
   and outside the template's own field it continues from its edges (fsl.pad_face_mask, FACE_MASK_PAD_MM on every
   side), so the back of the neck is kept.
6. A rigid registration that fails (FALLBACK: flirt fails or times out, the move is implausible, or the mask removes
   too much) gets a second, independent chance: the template registered to the group's own 3D image, with the
   template checks (template_per_scan). A visit can join two exams of one day, with the patient repositioned. Only
   when that fails too is the group left out, with its reason; defacing.csv's first_try keeps the rigid one's. A
   structural group whose template registration already failed (before a later group became the reference) gets no
   second template registration: it would repeat the first.
7. A visit with no structural scan, or whose structural scans all fail: template registration on each group's own
   3D image (template_per_scan).
8. Every file gets evidence of its own (0.25.0, check_file): a grid in common does not mean the head stayed where it
   was between two acquisitions, or within a 4D series. Each file's head box and removed share are measured on its own
   data under its mask, for a 4D file on every volume. A file whose head is not where its group's image has it is taken
   out of the group and registered alone (steps 5 and 6), and the new registration must account for the move that was
   measured (confirmed); else it is left out. A 4D file with one volume that fails is left out whole
   (volume_check_failed). A phase image shows no anatomy: it takes the mask and the verdict of its magnitude partner,
   and without one on its grid it is left out (no_magnitude_partner).
9. Sets stay whole (cascade): a file left out takes the rest of its part or echo set with it (set_member_left_out),
   and a field map whose IntendedFor target is left out goes too (target_not_exported).

flirt registers copies no finer than about 1 mm (fsl.block_average); the masks, the checks and the copies' proof are
on the native grid; each file's own evidence is measured on block means of about BLOCK_MM.

The checks are fail-closed: a scan that fails one is left out of the export, never copied undefaced. "Head" is the
voxels of the 3D image at or above HEAD_FRACTION of its 99th percentile; "removed" is the head voxels the mask sets to
0. A template registration must remove at least MIN_REMOVED of the head, and the removed voxels' centre must lie at
least FACE_FRONT_MM in front of the head's centre (RAS, from the header): a registration that lands on the back of the
head would pass the size checks alone. Every mask may remove at most MAX_REMOVED of the head. A rigid registration may
move no corner of the reference's head box more than MAX_DISPLACEMENT_MM from where the headers put it (else step 6).
A rigidly registered group whose mask removes nothing is kept and counted: its field of view holds no part of the
face, as for a brain-only slab. Every flirt call has a time limit (fsl.FLIRT_TIMEOUT). The numbers are the pilot's
starting values; options.json records them (CHECKS).

The mask is resampled by nearest neighbour, so it is 0 or 1: every kept voxel is unchanged, and every removed voxel is
set to a stored 0 in the file's own data type, volume by volume (nifti.write_clean's volume hook). check_copy then reads
the source and the copy again and proves it.

Tests replace the tools (tools(stop, work) gives fsl.FslTools) and missing() with pytest's monkeypatch; no option,
variable or file selects anything else. numpy and nibabel are imported inside the functions, so export without
defacing needs neither.
"""

from __future__ import annotations

import gzip
import importlib.util
import os
from pathlib import Path
import re
import shutil
import struct
import sys
import time
import zlib

from .. import nifti
from ..selection import bids
from ..selection.metadata import nifti_grid

HEAD_FRACTION = 0.10
MIN_REMOVED = 0.01
MAX_REMOVED = 0.35
FACE_FRONT_MM = 20.0
MAX_DISPLACEMENT_MM = 20.0
B0_MOST = 50.0
FACE_MASK_PAD_MM = 80.0  # the face mask continues from its edges this far outside the template's field of view
# Each file's own evidence (0.25.0, check_file).
BLOCK_MM = 6.0  # the facts are measured on means over blocks of about this size
BOX_TAIL = 0.01  # the share of the head beyond each end of its box
SLICE_TAIL = 0.03  # ... and of a slice of it beyond each end of the outline there
SHIFT_MM = 8.0  # the most an end of the head box may move between two images under one mask
SHELL_MM = 5.0  # ... or both ends between a high b-value volume and the middle of its shell
CONFIRM_MM = 3.6  # ... or both ends from where a file's own registration puts them (or any end SHIFT_MM)
INSIDE_MM = 5.0  # the most a high b-value's head box may reach out of the b0's
FRONT_MM = 5.0  # the most the mask may move on the head between two template registrations
MIN_SIGNAL_SD = 8.0  # the least signal, in standard deviations of the air, that can be measured
IDENTITY = ((1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0), (0.0, 0.0, 0.0, 1.0))
OWN_FIELDS = ("volumes", "worst_volume", "worst_removed_percent", "worst_front_mm", "worst_shift_mm")
CHECKS = {"head_fraction_of_p99": HEAD_FRACTION, "min_removed": MIN_REMOVED, "max_removed": MAX_REMOVED,
          "face_front_mm": FACE_FRONT_MM, "max_displacement_mm": MAX_DISPLACEMENT_MM, "b0_most": B0_MOST,
          "face_mask_pad_mm": FACE_MASK_PAD_MM, "own_block_mm": BLOCK_MM, "own_box_tail": BOX_TAIL,
          "own_slice_tail": SLICE_TAIL, "own_shift_mm": SHIFT_MM, "own_shell_mm": SHELL_MM,
          "own_confirm_mm": CONFIRM_MM,
          "own_inside_mm": INSIDE_MM, "own_front_mm": FRONT_MM,
          "own_min_signal_sd": MIN_SIGNAL_SD}
# A rigid registration that fails for one of these reasons gets a second chance: the group's own template registration.
FALLBACK = ("deface_tool_failed", "registration_implausible", "mask_removes_too_much", "registration_not_confirmed")
STRUCTURAL = ("T1", "T1_POST", "T2", "FLAIR")
MAGNITUDE = ("T2starw", "MEGRE", "angio", "swi")
# NIfTI data type code -> numpy type (the integer and float types review/images.TYPES shows).
DTYPES = {2: "u1", 4: "i2", 8: "i4", 16: "f4", 64: "f8", 256: "i1", 512: "u2", 768: "u4", 1024: "i8", 1280: "u8"}
SET_ENTITIES = re.compile(r"_(?:part-[A-Za-z0-9]+|echo-[0-9]+)(?=_)")


class Stopped(Exception):
    """A stop signal arrived, or another worker failed."""


class Failed(Exception):
    """A defacing step failed: the scans it served are left out, with this reason."""
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


# ---- what defacing needs ---------------------------------------------------------------------------------------

def missing():
    """The defacing refusal's text, or None when everything defacing needs is here: Linux or macOS, numpy and
    nibabel, pydeface's template and face mask, flirt on PATH, and FSLDIR."""
    if sys.platform.startswith("win"):
        return "defacing needs Linux or macOS (FSL has no Windows build)"
    from . import fsl
    package = [] if all(_importable(name) for name in ("numpy", "nibabel")) else ["numpy and nibabel"]
    if fsl.pydeface_data() is None:
        package.append("pydeface (or its template or face mask)")
    tools = [] if shutil.which("flirt") else ["flirt on PATH"]
    if not os.environ.get("FSLDIR"):
        tools.append("FSLDIR")
    fixes = (["install mri-dicom-pipeline[deface]"] if package else []) + (
        ["load FSL (the module's name depends on the cluster: module avail lists it)"] if tools else [])
    if fixes:
        return f"defacing needs {_and(package + tools)}: {_and(fixes)}"
    return None


def _and(items):
    """'a', 'a and b', 'a, b and c'."""
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _importable(name):
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):  # ValueError: a module blocked with sys.modules[name] = None
        return False


def tools(stop, work):
    """The registration tools of a real run: FSL's flirt with pydeface's files. work: the run's private work folder,
    which gets the edge-padded face mask (fsl.pad_face_mask)."""
    from . import fsl
    return fsl.FslTools(stop, work)


# ---- the plan: what is defaced, in which groups -------------------------------------------------------------------

def suffix(name):
    return name[:-7].rsplit("_", 1)[1]


def rank(f):
    """A file's place as a registration image (lower first), or None for a phase image, which shows no anatomy."""
    name, role = f["export"], f["data"]["role"]
    if "_part-phase_" in name:
        return None
    if role in STRUCTURAL and name.startswith("anat/"):
        return (0, STRUCTURAL.index(role))
    if name.startswith("anat/") and suffix(name) in MAGNITUDE and not re.search(r"_part-(?!mag_)", name):
        return (1, 0)
    if name.startswith("dwi/") and suffix(name) == "dwi":
        return (2, 0)
    return (3, 0)


def plan(planned):
    """One visit's defacing plan: (groups, left out). groups: [{"files": the planned files sharing a grid, "grid",
    "image": its registration file, "structural": the role's index for a structural image, else None}], in the order
    of their first file; left out: {export name: reason} (cascade applied). The headers are read here, so a dry run
    counts what a run would leave out before defacing."""
    v = planned["visit"]
    left, groups = {}, []
    for f in planned["files"]:
        name, path = f["export"], v["folder"] / f["data"]["path"]
        if "_rec-mip_" in name and suffix(name) == "angio":
            left[name] = "projection_not_defaceable"
            continue
        try:
            with gzip.open(path, "rb") as src:
                header = nifti.read_header(src)
            grid = nifti_grid(path)
        except (ValueError, EOFError, zlib.error, struct.error, gzip.BadGzipFile):
            left[name] = "unreadable_nifti"
            continue
        code = header["fields"]["datatype"][0]
        if code not in DTYPES or int(DTYPES[code][1]) * 8 != header["bitpix"]:
            left[name] = "unsupported_datatype"
            continue
        f["endian"], f["datatype"] = header["endian"], code
        for g in groups:
            if bids.same_grid(g["grid"], grid):
                g["files"].append(f)
                break
        else:
            groups.append({"files": [f], "grid": grid})
    while True:  # a file the cascade takes may be a group's registration image: choose again until nothing changes
        cascade(planned, left)
        kept, changed = [], False
        for g in groups:
            g["files"] = [f for f in g["files"] if f["export"] not in left]
            ranked = sorted((rank(f), k) for k, f in enumerate(g["files"]) if rank(f) is not None)
            if not ranked:
                for f in g["files"]:
                    left[f["export"]], changed = "no_registrable_image", True
                continue
            (kind, role), k = ranked[0]
            g["image"], g["structural"] = g["files"][k], role if kind == 0 else None
            kept.append(g)
        groups = kept
        if not changed:
            return groups, left


def set_key(name):
    return SET_ENTITIES.sub("", name)


def cascade(planned, left):
    """Adds to left (export name: reason) what goes with a file left out: the rest of its part or echo set, and a
    field map whose IntendedFor target is left out; until nothing changes."""
    prefix = "bids::" + planned["folder"]
    changed = True
    while changed:
        changed = False
        sets = {}
        for f in planned["files"]:
            sets.setdefault(set_key(f["export"]), []).append(f["export"])
        for members in sets.values():
            if len(members) > 1 and any(m in left for m in members):
                for m in members:
                    if m not in left:
                        left[m], changed = "set_member_left_out", True
        for f in planned["files"]:
            targets = f["sidecar"].get("IntendedFor") or []
            if f["export"] not in left and any(t[len(prefix):] in left for t in targets if t.startswith(prefix)):
                left[f["export"]], changed = "target_not_exported", True


# ---- the 3D images and the checks --------------------------------------------------------------------------------

def b0_index(path):
    """The first volume of a dwi whose b-value is at most B0_MOST, from its .bval; 0 when it has none."""
    bval = Path(str(path)[:-7] + ".bval")
    try:
        values = [float(x) for x in bval.read_text().split()]
    except (OSError, ValueError):
        return 0
    return next((k for k, b in enumerate(values) if b <= B0_MOST), 0)


def volume_index(f, path):
    return b0_index(path) if f["export"].startswith("dwi/") and suffix(f["export"]) == "dwi" else 0


def image3d(f, path, work):
    """(the 3D registration image's path, the volume index used): the file itself when it has one volume, else its
    volume written to the work folder."""
    import nibabel as nib
    import numpy as np
    img = nib.load(str(path))
    if len(img.shape) <= 3 or int(np.prod(img.shape[3:])) == 1:
        return Path(path), 0
    k = volume_index(f, path)
    index = np.unravel_index(k, img.shape[3:], order="F")
    one = img.slicer[(slice(None),) * 3 + tuple(int(i) for i in index)]
    out = Path(work) / f"{f['export'].split('/')[-1][:-7]}_volume{k}.nii.gz"
    nib.save(one, str(out))
    return out, k


def _array3d(img):
    import numpy as np
    data = np.asanyarray(img.dataobj)
    return data.reshape(data.shape[:3]) if data.ndim > 3 and int(np.prod(data.shape[3:])) == 1 else data


def head_of(image):
    """(the head of an image: its voxels at or above HEAD_FRACTION of its 99th percentile, as booleans; its affine).
    Read as float32 with the scaling applied. Raises Failed("no_signal") when the 99th percentile is 0 or less."""
    import nibabel as nib
    import numpy as np
    img = nib.load(str(image))
    data = img.get_fdata(caching="unchanged", dtype=np.float32)
    if data.ndim > 3 and int(np.prod(data.shape[3:])) == 1:
        data = data.reshape(data.shape[:3])
    np.nan_to_num(data, copy=False)
    top = float(np.percentile(data, 99))
    if not top > 0:
        raise Failed("no_signal")
    return data >= HEAD_FRACTION * top, img.affine


def _profiles(mask):
    """A 3D mask's count of voxels at each index of each axis: three 1D arrays, small, and enough for its centre and
    its box without np.argwhere's (voxels x 3) array."""
    return [mask.sum(axis=tuple(b for b in range(3) if b != a)) for a in range(3)]


def _centre(profiles, affine):
    import numpy as np
    ijk = np.array([float(np.dot(p, np.arange(p.size))) / float(p.sum()) for p in profiles])
    return affine[:3, :3] @ ijk + affine[:3, 3]


def measure(image, mask_path):
    """The facts of a mask on a 3D image: {"keep": the mask as booleans (x, y, z), "head": head voxels, "removed":
    the share of them the mask removes, "front_mm": how far the removed voxels' centre lies in front of the head's
    (RAS; None when nothing is removed), "corners": the head box's 8 corners in world millimetres (4 x 8)}."""
    import nibabel as nib
    import numpy as np
    head, affine = head_of(image)
    keep = _array3d(nib.load(str(mask_path))) > 0.5
    if keep.shape != head.shape or head.ndim != 3:
        raise Failed("mask_grid_mismatch")
    removed = head & ~keep
    of_head, of_removed = _profiles(head), _profiles(removed)
    del removed
    count = int(of_head[0].sum())
    front = (float((_centre(of_removed, affine) - _centre(of_head, affine))[1]) if of_removed[0].any() else None)
    low = [int(np.flatnonzero(p)[0]) for p in of_head]
    high = [int(np.flatnonzero(p)[-1]) for p in of_head]
    corners = np.array([[x, y, z, 1.0] for x in (low[0], high[0]) for y in (low[1], high[1])
                        for z in (low[2], high[2])]).T
    return {"keep": keep, "head": count, "removed": float(of_removed[0].sum()) / float(count),
            "front_mm": front, "corners": affine @ corners}


def template_reason(facts):
    """Why a template-registered mask fails the checks, or None."""
    if facts["removed"] < MIN_REMOVED:
        return "mask_removes_nothing"
    if facts["removed"] > MAX_REMOVED:
        return "mask_removes_too_much"
    if facts["front_mm"] is None or facts["front_mm"] < FACE_FRONT_MM:
        return "mask_not_at_face"
    return None


def displacement(world, corners):
    """The farthest a corner (4 x 8, world millimetres) moves under a world transform (4 x 4)."""
    import numpy as np
    return float(np.max(np.linalg.norm((np.asarray(world) @ corners - corners)[:3], axis=0)))


def tried(method, reason, moved=None):
    """defacing.csv's first_try: '<method>: <reason>', with the displacement for an implausible move."""
    if reason == "registration_implausible" and moved is not None:
        return f"{method}: {reason} ({moved:.1f} mm)"
    return f"{method}: {reason}"


# ---- each file's own evidence (0.25.0) ------------------------------------------------------------------------------

def partner_name(name):
    """The magnitude image a phase image belongs to (the same acquisition and echo), or None for any other file."""
    return name.replace("_part-phase_", "_part-mag_") if "_part-phase_" in name else None


def np_inverse(matrix):
    import numpy as np
    return np.linalg.inv(matrix)


def block_mean(data, k):
    """A 3D array's means over blocks of k voxels, one block of slices at a time; leftover voxels are dropped."""
    import numpy as np
    n = [max(1, size // f) for size, f in zip(data.shape, k)]
    out = np.empty(n, dtype=np.float32)
    for z in range(n[2]):
        part = np.asarray(data[:n[0] * k[0], :n[1] * k[1], z * k[2]:(z + 1) * k[2]], dtype=np.float32)
        out[:, :, z] = part.reshape(n[0], k[0], n[1], k[1], -1).mean(axis=(1, 3, 4))
    return out


def volume_facts(blocks, kept, sides):
    """measure's facts of one volume, from its means over blocks of about BLOCK_MM: {"removed": the share of the head
    the mask removes, "front": how far the removed part's centre lies from the head's along each axis, in millimetres
    (None when nothing is removed), "box": where the head starts and ends along each axis (3 x 2, millimetres),
    "outline": {(axis, across): where it starts and ends along axis in each slice across (2 x slices; NaN in a slice
    with under a quarter of the fullest one's head)}}, or None when the volume has too little signal to measure.

    A high b-value leaves the face and much of the brain near the noise, and 10% of the 99th percentile, the head of the
    registration checks, is then noise too: the head would fill the field of view wherever it was. So here the head
    is what stands HEAD_FRACTION of the way from the air to the 99th percentile, and 4 standard deviations above the
    air. The air is the four darkest of the volume's eight corners. Its ends are where the running count of head
    blocks passes BOX_TAIL and 1 - BOX_TAIL, so a few bright blocks do not set them. blocks: the volume's block
    means; kept: the mask's; sides: the blocks' sides in millimetres."""
    import numpy as np
    ends = [(slice(0, c), slice(n - c, n)) for n in blocks.shape for c in (min(2, max(1, n // 8)),)]
    corners = sorted((blocks[x, y, z].ravel() for x in ends[0] for y in ends[1] for z in ends[2]), key=np.mean)
    air = np.concatenate(corners[:4])
    floor = float(np.median(air))
    spread = 1.4826 * float(np.median(np.abs(air - floor)))
    signal = float(np.percentile(blocks, 99)) - floor
    if not np.isfinite(signal) or signal <= 0 or signal < MIN_SIGNAL_SD * spread:
        return None
    head = blocks >= floor + max(HEAD_FRACTION * signal, 4 * spread)
    count = float(head.sum())
    removed = np.where(head, 1.0 - kept, 0.0)
    share = float(removed.sum()) / count
    box, front, outline = [], [], {}
    for axis, side in enumerate(sides):
        others = tuple(a for a in range(3) if a != axis)
        profile, gone = head.sum(axis=others).astype(float), removed.sum(axis=others)
        running = np.concatenate([[0.0], np.cumsum(profile)]) / count
        place = np.arange(profile.size + 1) * side
        box.append([float(np.interp(BOX_TAIL, running, place)), float(np.interp(1 - BOX_TAIL, running, place))])
        at = (np.arange(profile.size) + 0.5) * side
        front.append(float(at @ gone / gone.sum() - at @ profile / count) if share > 0 else None)
        for across in others:
            slices = head.sum(axis=3 - axis - across).astype(float)
            slices = slices if across < axis else slices.T
            full, ends_in = slices.sum(axis=1), np.full((2, len(slices)), np.nan)
            for j in np.flatnonzero(full >= max(1.0, 0.25 * full.max())):
                running = np.concatenate([[0.0], np.cumsum(slices[j])]) / full[j]
                ends_in[:, j] = np.interp([SLICE_TAIL, 1 - SLICE_TAIL], running, place)
            outline[(axis, across)] = ends_in
    return {"removed": share, "front": front if share > 0 else None, "box": box, "outline": outline,
            "fov": [n * float(s) for n, s in zip(blocks.shape, sides)], "sides": [float(s) for s in sides]}


def tolerance(sides, mm):
    """How far an end of the head may be off along each axis: mm, or one and a half blocks where the voxels are
    coarser than a block."""
    return [max(mm, 1.5 * side if side > BLOCK_MM else 0.0) for side in sides]


def shifts(own, base):
    """(the move of the box's start, of its end) along each axis, own minus base."""
    return [(a[0] - b[0], a[1] - b[1]) for a, b in zip(own["box"], base["box"])]


def own_shift(own, base):
    """The largest move of an end of the head, as first_try's text."""
    if own is None or base is None:
        return "not measurable"
    return f"{unexplained(own, base, strict=True) * SHIFT_MM:.1f} mm"


def unexplained(own, base, strict=False, carried=None):
    """How far the head's ends are from where base has them, in tolerances of SHIFT_MM: the box's, and slice by slice
    the outline's (the slices' 90th percentile, so a few odd ones don't count). A nod hardly moves the box, but moves
    the outline's upper and lower slices apart.

    strict: the farther of two ends. Otherwise what both ends agree on: a move takes the start and the end with it, and
    a head of another extent (a high b-value's holds little but the brain) leaves room between them.
    carried(points), with points in millimetres along the voxel axes (3 x n), gives how far a registration moves
    each: base's ends are moved so first, and an end that lies at the edge of the field of view, in either image,
    then says nothing."""
    import numpy as np
    most, centre = tolerance(own["sides"], SHIFT_MM), np.array([sum(ends) / 2 for ends in base["box"]])

    def expected(axis, across, place, ends):
        """Where base's ends along axis, at the places across, lie once carried."""
        points = np.repeat(centre[:, None], len(place), axis=1)
        points[axis] = ends
        if across is None:
            return ends + carried(points)[axis]
        points[across] = place
        known = np.isfinite(ends)
        if known.sum() < 2:
            return np.full(len(place), np.nan)
        points = points[:, known]
        points = points + carried(points)
        order = np.argsort(points[across])
        return np.interp(place, points[across][order], points[axis][order], left=np.nan, right=np.nan)

    def apart(axis, across, place, own_ends, base_ends):
        off = []
        for mine, theirs in zip(own_ends, base_ends):
            mine, theirs = np.asarray(mine, dtype=float), np.asarray(theirs, dtype=float)
            if carried is None:
                off.append(mine - theirs)
                continue
            at = expected(axis, across, place, theirs)
            edge, far = own["sides"][axis], own["fov"][axis] - own["sides"][axis]
            cut = (np.minimum(mine, at) < edge) | (np.maximum(mine, at) > far)
            off.append(np.where(cut, np.where(np.isfinite(at), 0.0, np.nan), mine - at))
        if strict:
            return np.maximum(np.abs(off[0]), np.abs(off[1]))
        return np.where(off[0] * off[1] > 0, np.minimum(np.abs(off[0]), np.abs(off[1])), off[0] * off[1] * 0.0)

    out = 0.0
    for axis in range(3):
        own_ends, base_ends = ([np.array([end]) for end in facts["box"][axis]] for facts in (own, base))
        out = max(out, float(apart(axis, None, np.zeros(1), own_ends, base_ends)[0]) / most[axis])
    for (axis, across), base_ends in base["outline"].items():
        own_ends = own["outline"][(axis, across)]
        place = (np.arange(own_ends.shape[1]) + 0.5) * own["sides"][across]
        off = apart(axis, across, place, own_ends, base_ends)
        off = off[np.isfinite(off)]
        if off.size >= 3:
            out = max(out, float(np.percentile(off, 90)) / most[axis])
    return out


def difference(own, base):
    """How far a volume's facts are from another's of the same contrast, 1 being the most allowed, or None when either
    can't be measured: every end of the head within SHIFT_MM (unexplained, strict), and the share the mask removes
    within half of the other's (or 2 points)."""
    if own is None or base is None:
        return None
    return max(unexplained(own, base, strict=True),
               abs(own["removed"] - base["removed"]) / max(0.02, 0.5 * base["removed"]))


def outside(own, base):
    """How far a weak volume's head box reaches out of the b0's, in tolerances of INSIDE_MM."""
    return max(max(-start, end) / most for (start, end), most in zip(shifts(own, base),
                                                                  tolerance(own["sides"], INSIDE_MM)))


def confirmed(own, base, world, grid):
    """Whether a file's own registration accounts for where its head is, against its former group's image. With a rigid
    one, world takes that image's head to the file's: moved so, every old end must be a new one within SHIFT_MM, or,
    for a head of another extent (a map that holds only the brain), both ends within CONFIRM_MM. On pydeface's template,
    nodded by 5 to 10 degrees or moved by 9 to 14 mm, a registration that says nothing moved passes neither. With a
    template
    registration the new mask must sit on the head as the old one did: the same share removed, within 30%, its centre
    as far from the head's, within FRONT_MM, and in the same direction, within twice that along each axis."""
    import numpy as np
    if own is None or base is None:
        return False
    if world is not None:
        affine = np.array([*grid[1], [0.0, 0.0, 0.0, 1.0]])
        sides = np.linalg.norm(affine[:3, :3], axis=0)[:, None]

        def carried(points):
            at = affine[:3, :3] @ (points / sides - 0.5) + affine[:3, 3:]
            moved = np.asarray(world)[:3, :3] @ at + np.asarray(world)[:3, 3:] - at
            return np.linalg.solve(affine[:3, :3], moved) * sides
        if unexplained(own, base, strict=True, carried=carried) <= 1:
            return True
        another_extent = any(start * end < 0 and abs(end - start) > SHIFT_MM for start, end in shifts(own, base))
        return another_extent and unexplained(own, base, carried=carried) * SHIFT_MM <= CONFIRM_MM
    if own["front"] is None or base["front"] is None:
        return False
    new, old = np.array(own["front"]), np.array(base["front"])
    most = np.array(tolerance(own["sides"], FRONT_MM))
    return bool(0.7 <= own["removed"] / base["removed"] <= 1.3
                and abs(np.linalg.norm(new) - np.linalg.norm(old)) <= most.max()
                and (np.abs(new - old) <= 2 * most).all())


def forward(front, rows):
    """The part of a vector along the voxel axes (volume_facts' front) that points to the face: RAS y."""
    return sum(mm * rows[1][j] / sum(row[j] ** 2 for row in rows) ** 0.5 for j, mm in enumerate(front))


def scaled_volumes(path, stop=None):
    """(the voxel sides, then each 3D volume in file order with its scaling applied, as float32)."""
    import numpy as np
    from contextlib import closing
    with closing(nifti.voxel_blocks(path)) as blocks:
        header = next(blocks)
        dims, fields = header["dims"], header["fields"]
        shape = [int(d) if k < dims[0] else 1 for k, d in enumerate(dims[1:4])]
        slope, inter = float(fields["scl_slope"][0]), float(fields["scl_inter"][0])
        _, count = nifti.volume_layout(header)
        yield [abs(float(p)) or 1.0 for p in fields["pixdim"][1:4]]
        for _ in range(count):
            if stop is not None and stop.is_set():
                raise Stopped
            data = np.frombuffer(next(blocks), dtype=dtype(header)).reshape(shape, order="F").astype(np.float32)
            if np.isfinite(slope) and slope != 0 and (slope, inter) != (1.0, 0.0):
                data = data * np.float32(slope) + np.float32(inter if np.isfinite(inter) else 0.0)
            yield np.nan_to_num(data, copy=False, nan=0.0, posinf=0.0, neginf=0.0)


def b_values(f, path, count):
    """A dwi's b-value per volume, or None for another file, or when its .bval does not list one per volume."""
    if not f["export"].startswith("dwi/") or suffix(f["export"]) != "dwi":
        return None
    try:
        values = [float(x) for x in Path(str(path)[:-7] + ".bval").read_text().split()]
    except (OSError, ValueError):
        return None
    return values if len(values) == count else None


def shell_middle(shell):
    """The facts of a shell's volumes, end by end the middle one's."""
    import numpy as np
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # a slice no volume fills: NaN, as it should be
        return {"box": np.median(np.array([own["box"] for own in shell]), axis=0).tolist(),
                "outline": {key: np.nanmedian(np.array([own["outline"][key] for own in shell]), axis=0)
                            for key in shell[0]["outline"]}}


def check_file(f, path, keep, stop=None):
    """One file's own facts, every volume on its own data under the file's mask: {"passed", "reference": the facts of
    its registration volume (volume_index), and OWN_FIELDS: "volumes", "worst_volume" (the index farthest from what it
    is compared with; one that can't be measured is the worst) and that volume's facts}.

    Every volume is compared with the file's registration volume (difference). A volume of a dwi with a b-value over
    B0_MOST shows little of the face, and is compared otherwise: no end of its head box outside the b0's by more
    than INSIDE_MM, no larger share removed than the b0's plus 5 points, and no move of both ends against the middle
    of its shell of more than SHELL_MM (b-values rounded to 100; shell_middle, unexplained). A volume that can't be
    measured fails, and a volume that fails fails the file: a 4D file is never partly defaced."""
    import numpy as np
    reading = scaled_volumes(path, stop)
    zooms = next(reading)
    k = [max(1, int(round(BLOCK_MM / z))) for z in zooms]
    keep3d = np.asarray(keep)
    k = [min(a, b) for a, b in zip(k, keep3d.shape)]
    sides, kept = [a * b for a, b in zip(zooms, k)], block_mean(keep3d, k)
    facts = [volume_facts(block_mean(data, k), kept, sides) for data in reading]
    values = b_values(f, path, len(facts))
    at = min(volume_index(f, path), len(facts) - 1)
    base, scores = facts[at], []
    shells = {}
    for j, own in enumerate(facts):
        if values is not None and values[j] > B0_MOST and own is not None:
            shells.setdefault(round(values[j], -2), []).append(own)
    middle = {b: shell_middle(shell) for b, shell in shells.items()}
    for j, own in enumerate(facts):
        if own is None or base is None:
            scores.append(float("inf"))
        elif values is not None and values[j] > B0_MOST:
            scores.append(max(outside(own, base), (own["removed"] - base["removed"]) / 0.05,
                              unexplained(own, middle[round(values[j], -2)]) * SHIFT_MM / SHELL_MM))
        else:
            scores.append(difference(own, base))
    worst = int(np.argmax(scores))
    own = facts[worst]
    out = {"passed": len(facts) == 1 or max(scores) <= 1, "reference": base, "volumes": len(facts),
           "worst_volume": worst}
    if own is not None and base is not None:
        out.update(worst_removed_percent=round(100 * own["removed"], 2), worst_shift_mm=round(
            unexplained(own, base, strict=True) * SHIFT_MM, 1),
            worst_front_mm="" if own["front"] is None else round(forward(own["front"], nifti_grid(path)[1]), 1))
    return out


# ---- one visit ---------------------------------------------------------------------------------------------------

def run_visit(planned, groups, tools, work, stop):
    """Deface one visit's groups (plan's). Returns (done, left, rows):
    - done: {export name: {"keep": the mask as booleans in file order, "method", "group", "image", "head", "removed",
      "displacement", "no_face", "first_try", "seconds", "volume": the volume the QC sheet shows, "own": the file's own
      facts (check_file)}} for each file to write;
    - left: {export name: reason} for each file left out here (cascade applied);
    - rows: defacing.csv's rows, one per file tried, named with the visit's folder as files.csv names them
      (sub-X/ses-Y/anat/...). method and outcome are the last try's; first_try is empty, or the tries that failed
      before it ('rigid: registration_implausible (41.3 mm)', 'template: mask_not_at_face', 'shared: head_moved
      (30.0 mm)'), and displacement_mm is a rigid registration's even when it failed.
    The work folder holds 3D images, copies, matrices and masks, which show faces: the caller removes it."""
    folder, work = planned["visit"]["folder"], Path(work)
    left, seconds, outcome = {}, {}, {}

    def check_stop():
        if stop.is_set():
            raise Stopped

    def timed(n, action):
        started = time.monotonic()
        try:
            return action()
        finally:
            seconds[n] = seconds.get(n, 0.0) + time.monotonic() - started

    def prepare(n, g):
        if "image3d" not in g:
            g["place"] = work / f"group_{n}"
            g["place"].mkdir(parents=True, exist_ok=True)
            try:
                g["image3d"], _ = image3d(g["image"], folder / g["image"]["data"]["path"], g["place"])
            except (ValueError, EOFError, zlib.error, struct.error, gzip.BadGzipFile) as e:
                raise Failed("unreadable_nifti") from e

    def by_template(n, g):
        prepare(n, g)
        result = tools.template_mask(g["image3d"], g["place"])
        check_stop()
        return result, measure(g["image3d"], result["mask"])

    def by_rigid(n, g):
        prepare(n, g)
        _, ref, result, facts = reference
        mask, world = tools.rigid_mask(ref["image3d"], result, g["image3d"], g["place"])
        check_stop()
        return mask, measure(g["image3d"], mask), world, displacement(world, facts["corners"])

    # The reference: the first structural group, in role order, whose template registration passes the checks.
    reference, failed = None, {}
    for n, g in sorted(((n, g) for n, g in enumerate(groups) if g["structural"] is not None),
                       key=lambda item: (item[1]["structural"], item[0])):
        check_stop()
        try:
            result, facts = timed(n, lambda: by_template(n, g))
        except Failed as e:
            failed[n] = (e.reason, None)
            continue
        reason = template_reason(facts)
        if reason is None:
            reference = (n, g, result, facts)
            break
        failed[n] = (reason, facts)

    def register(n, g, confirm=None):
        """One group's mask: the reference's; a rigid registration from the reference and, when that fails, a template
        registration of the group's own; or the template's alone when the visit has no reference. confirm(keep, world
        or None), for a file that left its group's mask, raises Failed when the new mask does not account for what was
        measured. Returns {"method", "mask", "facts", "moved", "world", "first", "reason": None when it passed}."""
        t = dict.fromkeys(("method", "mask", "facts", "moved", "world", "reason"), None)
        t["first"] = tried("template", failed[n][0]) if reference is not None and n in failed else ""

        def own_template():
            t.update(method="template_per_scan", facts=None, world=None)
            result, t["facts"] = timed(n, lambda: by_template(n, g))
            t["mask"], reason = result["mask"], template_reason(t["facts"])
            if reason is not None:
                raise Failed(reason)
            if confirm is not None:
                confirm(t["facts"]["keep"], None)
        try:
            if reference is not None and n == reference[0]:
                t.update(method="template", mask=reference[2]["mask"], facts=reference[3], world=IDENTITY)
            elif reference is not None:
                t["method"] = "rigid"
                try:
                    t["mask"], t["facts"], t["world"], t["moved"] = timed(n, lambda: by_rigid(n, g))
                    if t["moved"] > MAX_DISPLACEMENT_MM:
                        raise Failed("registration_implausible")
                    if t["facts"]["removed"] > MAX_REMOVED:
                        raise Failed("mask_removes_too_much")
                    if confirm is not None:
                        confirm(t["facts"]["keep"], t["world"])
                except Failed as e:
                    if e.reason not in FALLBACK or n in failed:  # n in failed: its own template already failed
                        raise
                    t["first"] = tried("rigid", e.reason, t["moved"])
                    own_template()
            elif n in failed:
                t.update(method="template", facts=failed[n][1])
                raise Failed(failed[n][0])
            else:
                own_template()
        except Failed as e:
            t["reason"] = e.reason
        return t

    def settle(n, g, f, t, reason=None, own=None):
        """One file's outcome under its group's registration t: written when reason is None."""
        facts, path = t["facts"], folder / f["data"]["path"]
        if reason is None and not bids.same_grid(nifti_grid(t["mask"]), nifti_grid(path)):
            reason = "mask_grid_mismatch"
        if reason is not None:
            left[f["export"]] = reason
        outcome[f["export"]] = {
            "method": "reference" if t["method"] == "template" and f is not g["image"] else t["method"] or "",
            "group": n, "image": g["image"]["export"], "head": facts["head"] if facts else None,
            "removed": facts["removed"] if facts else None, "displacement": t["moved"],
            "no_face": bool(facts) and not bool((~facts["keep"]).any()), "first_try": t["first"],
            "seconds": seconds.get(n, 0.0), "volume": volume_index(f, path), "own": own or {}}
        if reason is None:
            outcome[f["export"]]["keep"] = facts["keep"].ravel(order="F")

    def own_group(n, g, f, t, first, base):
        """A file whose head is not where its group's image has it: a registration of its own, as a group of one, which
        must account for the difference (confirmed)."""
        path, m = folder / f["data"]["path"], len(groups)
        alone = {"files": [f], "grid": g["grid"], "image": f, "structural": None}
        groups.append(alone)
        g["files"] = [other for other in g["files"] if other is not f]

        def confirm(keep, world):
            own = check_file(f, path, keep, stop)["reference"]
            if world is not None and t["world"] is not None:
                world = world @ np_inverse(t["world"])
            else:
                world = None
            if not confirmed(own, base, world, g["grid"]):
                raise Failed("registration_not_confirmed")
        again = register(m, alone, confirm)
        again["first"] = "; ".join(filter(None, (first, again["first"])))
        if again["reason"] is not None:
            settle(m, alone, f, again, again["reason"])
            return
        own = timed(m, lambda: check_file(f, path, again["facts"]["keep"], stop))
        settle(m, alone, f, again, None if own["passed"] else "volume_check_failed", own)

    for n, g in enumerate(list(groups)):
        check_stop()
        t = register(n, g)
        followers = [f for f in g["files"] if partner_name(f["export"]) is not None]
        shown = [f for f in g["files"] if f not in followers]
        if t["reason"] is not None:
            for f in g["files"]:
                settle(n, g, f, t, t["reason"])
            continue
        # Each file's own evidence, on its own data under its own mask, the registration image's first.
        base = None
        for f in sorted(shown, key=lambda f: f is not g["image"]):
            check_stop()
            own = timed(n, lambda: check_file(f, folder / f["data"]["path"], t["facts"]["keep"], stop))
            if f is g["image"]:
                base = own["reference"]
            else:
                moved = difference(own["reference"], base)
                if moved is None or moved > 1:
                    first = f"shared: head_moved ({own_shift(own['reference'], base)})"
                    own_group(n, g, f, t, first, base)
                    continue
            settle(n, g, f, t, None if own["passed"] else "volume_check_failed", own)
        # A phase image shows no anatomy to measure: it takes its magnitude partner's mask and verdict.
        for f in followers:
            with_it = next((o for o in shown if o["export"] == partner_name(f["export"])), None)
            if with_it is None:
                settle(n, g, f, t, "no_magnitude_partner")
                continue
            verdict = outcome[with_it["export"]]
            outcome[f["export"]] = dict(verdict, volume=volume_index(f, folder / f["data"]["path"]), method=(
                "reference" if verdict["method"] == "template" else verdict["method"]))
            if with_it["export"] in left:
                left[f["export"]] = "set_member_left_out"
    cascade(planned, left)
    rows, folder_name = [], planned["folder"]
    for f in planned["files"]:
        o = outcome.get(f["export"])
        if o is None:
            continue
        own = o["own"]
        rows.append({"export": folder_name + f["export"], "suffix": suffix(f["export"]), "group": o["group"],
                     "method": o["method"], "image": folder_name + o["image"],
                     "head_voxels": "" if o["head"] is None else o["head"],
                     "removed_percent": "" if o["removed"] is None else round(100 * o["removed"], 2),
                     "displacement_mm": "" if o["displacement"] is None else round(o["displacement"], 2),
                     "no_face_in_view": o["no_face"], "seconds": round(o["seconds"], 2),
                     "outcome": left.get(f["export"], "defaced"), "first_try": o["first_try"],
                     **{k: own.get(k, "") for k in OWN_FIELDS}})
    done = {name: o for name, o in outcome.items() if name not in left and "keep" in o}
    return done, left, rows


# ---- applying and checking ------------------------------------------------------------------------------------------

def dtype(header):
    import numpy as np
    return np.dtype(header["endian"] + DTYPES[header["fields"]["datatype"][0]])


def masker(keep, endian, code):
    """nifti.write_clean's volume hook: every voxel outside keep set to a stored 0."""
    import numpy as np
    kind = np.dtype(endian + DTYPES[code])

    def volume(data):
        values = np.frombuffer(data, dtype=kind).copy()
        if values.size != keep.size:
            raise ValueError("The face mask and the image differ in size")
        values[~keep] = 0
        return values.tobytes()
    return volume


def check_copy(source, copy, keep):
    """Proof that a defaced copy holds its source's image, except a stored 0 at every voxel outside keep: the same
    geometry, data type and scaling (nifti.same_geometry), every kept voxel bit for bit, and nothing after the last
    volume. Raises ValueError otherwise."""
    import numpy as np
    from contextlib import closing
    if not nifti.same_geometry(nifti.image_signature(source), nifti.image_signature(copy)):
        raise ValueError("a defaced image's geometry differs from its source")
    with closing(nifti.voxel_blocks(source)) as a, closing(nifti.voxel_blocks(copy)) as b:
        header, _ = next(a), next(b)
        kind = dtype(header)
        bits = np.dtype(f"u{kind.itemsize}")
        _, count = nifti.volume_layout(header)
        for _ in range(count):
            old, new = (np.frombuffer(x, dtype=bits) for x in (next(a), next(b)))
            if old.size != keep.size or not np.array_equal(old[keep], new[keep]) or new[~keep].any():
                raise ValueError("a defaced image differs from its source outside the face mask")
        if next(b):
            raise ValueError("a defaced image holds bytes after its last volume")
