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
   the headers), and pydeface's face mask carried through both transforms into the group's grid in one resampling
   (tools.rigid_mask). So a group's mask never ends at the reference's field of view.
6. A visit with no structural scan, or whose structural scans all fail: template registration on each group's own
   3D image (template_per_scan).
7. Sets stay whole (cascade): a file left out takes the rest of its part or echo set with it (set_member_left_out),
   and a field map whose IntendedFor target is left out goes too (target_not_exported).

The checks are fail-closed: a scan that fails one is left out of the export, never copied undefaced. "Head" is the
voxels of the 3D image at or above HEAD_FRACTION of its 99th percentile; "removed" is the head voxels the mask sets to
0. A template registration must remove at least MIN_REMOVED of the head, and the removed voxels' centre must lie at
least FACE_FRONT_MM in front of the head's centre (RAS, from the header): a registration that lands on the back of the
head would pass the size checks alone. Every mask may remove at most MAX_REMOVED of the head. A rigid registration may
move no corner of the reference's head box more than MAX_DISPLACEMENT_MM from where the headers put it. A rigidly
registered group whose mask removes nothing is kept and counted: its field of view holds no part of the face, as for a
brain-only slab. Every flirt call has a time limit (fsl.FLIRT_TIMEOUT). The numbers are starting values for the
owner's pilot; options.json records them (CHECKS).

The mask is resampled by nearest neighbour, so it is 0 or 1: every kept voxel is unchanged, and every removed voxel is
set to a stored 0 in the file's own data type, volume by volume (nifti.write_clean's volume hook). check_copy then reads
the source and the copy again and proves it.

Tests replace the tools (tools(stop) gives fsl.FslTools) and missing() with pytest's monkeypatch; no option, variable
or file selects anything else. numpy and nibabel are imported inside the functions, so export without defacing needs
neither.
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
CHECKS = {"head_fraction_of_p99": HEAD_FRACTION, "min_removed": MIN_REMOVED, "max_removed": MAX_REMOVED,
          "face_front_mm": FACE_FRONT_MM, "max_displacement_mm": MAX_DISPLACEMENT_MM, "b0_most": B0_MOST}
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
    lacking = []
    if not all(_importable(name) for name in ("numpy", "nibabel")):
        lacking.append("numpy and nibabel")
    if fsl.pydeface_data() is None:
        lacking.append("pydeface (or its template or face mask)")
    if shutil.which("flirt") is None:
        lacking.append("flirt on PATH")
    if not os.environ.get("FSLDIR"):
        lacking.append("FSLDIR")
    if lacking:
        return (f"defacing needs {', '.join(lacking)}: install mri-dicom-pipeline[deface] and load FSL "
                "(for example module load fsl)")
    return None


def _importable(name):
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):  # ValueError: a module blocked with sys.modules[name] = None
        return False


def tools(stop):
    """The registration tools of a real run: FSL's flirt with pydeface's files."""
    from . import fsl
    return fsl.FslTools(stop)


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


def measure(image, mask_path):
    """The facts of a mask on a 3D image: {"keep": the mask as booleans (x, y, z), "head": head voxels, "removed":
    the share of them the mask removes, "front_mm": how far the removed voxels' centre lies in front of the head's
    (RAS; None when nothing is removed), "corners": the head box's 8 corners in world millimetres (4 x 8)}."""
    import nibabel as nib
    import numpy as np
    img = nib.load(str(image))
    data = np.nan_to_num(np.asarray(_array3d(img), dtype=np.float64))
    keep = _array3d(nib.load(str(mask_path))) > 0.5
    if keep.shape != data.shape or data.ndim != 3:
        raise Failed("mask_grid_mismatch")
    top = float(np.percentile(data, 99))
    if not top > 0:
        raise Failed("no_signal")
    head = data >= HEAD_FRACTION * top
    removed = head & ~keep
    affine = img.affine
    centre = lambda mask: affine[:3, :3] @ np.argwhere(mask).mean(axis=0) + affine[:3, 3]  # noqa: E731
    front = float((centre(removed) - centre(head))[1]) if removed.any() else None
    low, high = np.argwhere(head).min(axis=0), np.argwhere(head).max(axis=0)
    corners = np.array([[x, y, z, 1.0] for x in (low[0], high[0]) for y in (low[1], high[1])
                        for z in (low[2], high[2])]).T
    return {"keep": keep, "head": int(head.sum()), "removed": float(removed.sum()) / float(head.sum()),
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


# ---- one visit ---------------------------------------------------------------------------------------------------

def run_visit(planned, groups, tools, work, stop):
    """Deface one visit's groups (plan's). Returns (done, left, rows):
    - done: {export name: {"keep": the mask as booleans in file order, "method", "group", "image", "head", "removed",
      "displacement", "no_face", "seconds", "volume": the volume the QC sheet shows}} for each file to write;
    - left: {export name: reason} for each file left out here (cascade applied);
    - rows: defacing.csv's rows, one per file tried.
    The work folder holds 3D images, matrices and masks, which show faces: the caller removes it."""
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
        return mask, measure(g["image3d"], mask), displacement(world, facts["corners"])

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
    # Every group: the reference's mask, a rigid registration from the reference, or a template registration of its
    # own when the visit has no reference.
    for n, g in enumerate(groups):
        check_stop()
        facts, moved, method, mask = None, None, None, None
        try:
            if reference is not None and n == reference[0]:
                method, mask, facts = "template", reference[2]["mask"], reference[3]
            elif reference is not None:
                method = "rigid"
                mask, facts, moved = timed(n, lambda: by_rigid(n, g))
                if moved > MAX_DISPLACEMENT_MM:
                    raise Failed("registration_implausible")
                if facts["removed"] > MAX_REMOVED:
                    raise Failed("mask_removes_too_much")
            elif n in failed:
                method, facts = "template", failed[n][1]
                raise Failed(failed[n][0])
            else:
                method = "template_per_scan"
                result, facts = timed(n, lambda: by_template(n, g))
                mask = result["mask"]
                reason = template_reason(facts)
                if reason is not None:
                    raise Failed(reason)
        except Failed as e:
            for f in g["files"]:
                left[f["export"]] = e.reason
        else:
            keep, grid = facts["keep"].ravel(order="F"), nifti_grid(mask)
            for f in g["files"]:
                path = folder / f["data"]["path"]
                if not bids.same_grid(grid, nifti_grid(path)):
                    left[f["export"]] = "mask_grid_mismatch"
                    continue
                outcome[f["export"]] = {
                    "keep": keep, "method": "reference" if method == "template" and f is not g["image"] else method,
                    "group": n, "image": g["image"]["export"], "head": facts["head"], "removed": facts["removed"],
                    "displacement": moved, "no_face": not bool((~facts["keep"]).any()),
                    "seconds": seconds.get(n, 0.0), "volume": volume_index(f, path)}
        for f in g["files"]:
            outcome.setdefault(f["export"], {"method": method or "", "group": n, "image": g["image"]["export"],
                                             "head": facts["head"] if facts else None,
                                             "removed": facts["removed"] if facts else None, "displacement": moved,
                                             "no_face": bool(facts) and not bool((~facts["keep"]).any()),
                                             "seconds": seconds.get(n, 0.0)})
    cascade(planned, left)
    rows = []
    for n, g in enumerate(groups):
        for f in g["files"]:
            o = outcome[f["export"]]
            rows.append({"export": f["export"], "suffix": suffix(f["export"]), "group": n,
                         "method": "reference" if o["method"] == "template" and f is not g["image"] else o["method"],
                         "image": o["image"], "head_voxels": "" if o["head"] is None else o["head"],
                         "removed_percent": "" if o["removed"] is None else round(100 * o["removed"], 2),
                         "displacement_mm": "" if o["displacement"] is None else round(o["displacement"], 2),
                         "no_face_in_view": o["no_face"], "seconds": round(o["seconds"], 2),
                         "outcome": left.get(f["export"], "defaced")})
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
    geometry, data type and scaling (nifti.same_geometry), every kept voxel bit for bit, and the bytes after the last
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
        if next(a) != next(b):
            raise ValueError("a defaced image differs from its source after its last volume")
