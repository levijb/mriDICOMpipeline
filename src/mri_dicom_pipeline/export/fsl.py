"""FSL's flirt with pydeface's template and face mask, for export's defacing (0.18.0; deface.py).

The two steps are pydeface's own, run here directly rather than through pydeface's command or nipype, so the export
controls the mask's resampling, stops, time limits and logs, and nothing makes nipype's network version check from a
compute node:

- template (template_mask): flirt registers pydeface's template to the image with mutual information and FSL's
  defaults (12 degrees of freedom), as pydeface does; then pydeface's face mask is resampled into the image's grid
  through that matrix, by nearest neighbour, so it stays 0 or 1.
- rigid (rigid_mask): flirt registers the visit's reference image to another 3D image with 6 degrees of freedom,
  starting from the headers with no search (-usesqform -nosearch: scans of one exam share the scanner's space, so
  their headers agree to within the few mm a patient moves) and mutual information. On the second pilot's comparison
  it stayed closer to the headers than the correlation ratio (2c's cost), with fewer moves of 10 mm or more, at about
  40 s more per registration. The face mask is then resampled straight from the template into the image's grid
  through both matrices at once (template to reference, reference to image), so it never ends at the reference's
  field of view.

flirt fills every voxel outside its input's field of view with 0, and for the face mask 0 means "remove": a scan
that covers the neck would lose everything below the template's field. So each resampling's input is an edge-padded
copy of the face mask, written once per run (pad_face_mask): outside pydeface's field the mask continues from its
edges, so the face band goes on forward, sideways and down, and the back of the neck is kept. Every original voxel
keeps its world position, and a matrix for the face mask becomes one for the copy through one fixed matrix.

flirt never sees an image finer than about 1 mm (block_average): each axis whose voxel side is under FINE_MM is
averaged in blocks of round(1 mm / side) voxels, in a copy written to the work folder. Some scanners interpolate a
matrix to 0.23 mm in plane (hundreds of millions of voxels), flirt's time grows with it, and a face mask needs nothing
finer. A matrix found on copies is carried to the native images through world millimetres (native_matrix), and the face
mask is still resampled straight into the native grid in one step. The template is never copied.

Each call runs through convert.run_converter: its own process group, the run's stop, and FLIRT_TIMEOUT. Its output goes
to the private export.log. A non-zero exit, a timeout or a matrix that can't be read is Failed("deface_tool_failed").

pydeface's data files are found with importlib.util.find_spec, which does not run the package: pydeface_data.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import importlib.util
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess

from .. import convert
from .deface import FACE_MASK_PAD_MM, Failed, Stopped

LOGGER = logging.getLogger("mri_dicom_pipeline.export")
FLIRT_TIMEOUT = 30 * 60
TEMPLATE, FACEMASK = "mean_reg2mean.nii.gz", "facemask.nii.gz"
PADDED = "facemask_padded.nii.gz"  # pad_face_mask's copy, in the run's work folder
# 2b's rigid search, kept for tools/realdata/compare_registration.py: +-20 degrees about each axis.
SEARCH = ("-searchrx", "-20", "20", "-searchry", "-20", "20", "-searchrz", "-20", "20")
FINE_MM = 0.75  # a voxel side under this is block-averaged before flirt sees the image
COARSE_MM = 1.0  # ... in blocks of round(COARSE_MM / side) voxels
VERSION_TEXT = re.compile(r"[^0-9A-Za-z._ -]")


def pydeface_data():
    """(template, face mask) paths of the installed pydeface, found without importing it; None when it or either file
    is missing."""
    try:
        spec = importlib.util.find_spec("pydeface")
    except (ImportError, ValueError):
        return None
    for location in (spec.submodule_search_locations or []) if spec is not None else []:
        folder = Path(location) / "data"
        if (folder / TEMPLATE).is_file() and (folder / FACEMASK).is_file():
            return folder / TEMPLATE, folder / FACEMASK
    return None


def template_command(flirt, template, image, matrix):
    return [flirt, "-in", str(template), "-ref", str(image), "-omat", str(matrix), "-cost", "mutualinfo"]


def rigid_command(flirt, reference, image, matrix, cost="mutualinfo", search=False):
    """export's rigid registration: from the headers, no search, mutual information. Another cost (2c's corratio) and
    search (2b's +-20 degrees) are for compare_registration.py only."""
    return [flirt, "-in", str(reference), "-ref", str(image), "-omat", str(matrix), "-dof", "6", "-usesqform",
            *(SEARCH if search else ("-nosearch",)), "-cost", cost]


def resample_command(flirt, facemask, image, matrix, out):
    return [flirt, "-in", str(facemask), "-ref", str(image), "-applyxfm", "-init", str(matrix), "-interp",
            "nearestneighbour", "-out", str(out)]


def read_matrix(path):
    """A flirt matrix file: 4 rows of 4 finite numbers."""
    import numpy as np
    try:
        rows = [[float(x) for x in line.split()] for line in Path(path).read_text().splitlines() if line.strip()]
        matrix = np.array(rows, dtype=float)
    except (OSError, ValueError):
        raise Failed("deface_tool_failed") from None
    if matrix.shape != (4, 4) or not np.isfinite(matrix).all():
        raise Failed("deface_tool_failed")
    return matrix


def write_matrix(path, matrix):
    Path(path).write_text("".join("  ".join(f"{x:.10f}" for x in row) + "\n" for row in matrix))


def scaled(img):
    """(FSL's voxel-to-scaled-millimetre matrix, the voxel-to-world matrix) of a nibabel image. FSL scales each axis
    by its voxel size and, for an image stored in neurological order (a positive determinant), flips x."""
    import numpy as np
    affine = img.affine
    zooms = [abs(float(z)) for z in img.header.get_zooms()[:3]]
    matrix = np.diag(zooms + [1.0])
    if np.linalg.det(affine[:3, :3]) > 0:
        flip = np.eye(4)
        flip[0, 0], flip[0, 3] = -1.0, (img.shape[0] - 1) * zooms[0]
        matrix = flip @ matrix
    return matrix, affine


def world_transform(matrix, moving, fixed):
    """A flirt matrix (moving's scaled millimetres to fixed's) as a transform between the two headers' world
    millimetres. Identity means the registration kept what the headers say."""
    import nibabel as nib
    import numpy as np
    s_moving, a_moving = scaled(nib.load(str(moving)))
    s_fixed, a_fixed = scaled(nib.load(str(fixed)))
    return a_fixed @ np.linalg.inv(s_fixed) @ matrix @ s_moving @ np.linalg.inv(a_moving)


def flirt_matrix(world, moving, fixed):
    """world_transform's inverse: a transform between two headers' world millimetres as a flirt matrix (moving's
    scaled millimetres to fixed's)."""
    import nibabel as nib
    import numpy as np
    s_moving, a_moving = scaled(nib.load(str(moving)))
    s_fixed, a_fixed = scaled(nib.load(str(fixed)))
    return s_fixed @ np.linalg.inv(a_fixed) @ world @ a_moving @ np.linalg.inv(s_moving)


def native_matrix(matrix, moving_copy, fixed_copy, moving, fixed):
    """A flirt matrix found between two copies (block_average's, or the images themselves), as the matrix between the
    native images: through world millimetres, with the copies' headers and then the native ones. Unchanged when
    neither image was copied."""
    if Path(moving_copy) == Path(moving) and Path(fixed_copy) == Path(fixed):
        return matrix
    return flirt_matrix(world_transform(matrix, moving_copy, fixed_copy), moving, fixed)


def block_factors(zooms):
    """Each axis's block: round(COARSE_MM / side) for a voxel side under FINE_MM (0.23 mm by 4, 0.31 by 3, 0.45 and
    0.5 by 2), else 1."""
    return tuple(max(1, int(round(COARSE_MM / z))) if 0 < z < FINE_MM else 1 for z in zooms)


def block_average(image, out):
    """The image flirt registers: image itself when no voxel side is under FINE_MM, else a copy written to out whose
    voxels are the means of blocks of block_factors voxels (the voxels left over at an axis's far end are dropped),
    as float32 with the image's scaling applied. Its affine is the native one times a matrix that scales each axis by
    its block and moves the origin by (block - 1) / 2 voxels along it, so each copy voxel sits at its block's centre;
    the sform and qform keep the native codes, and the zooms are the native ones times the blocks. Read one block of
    slices at a time, so memory stays near the stored image's size. numpy only."""
    import nibabel as nib
    import numpy as np
    img = nib.load(str(image))
    if len(img.shape) < 3 or int(np.prod(img.shape[3:])) != 1:
        return Path(image)
    zooms = [abs(float(z)) for z in img.header.get_zooms()[:3]]
    k = block_factors(zooms)
    counts = [n // f for n, f in zip(img.shape[:3], k)]
    if k == (1, 1, 1) or min(counts) == 0:
        return Path(image)
    raw = np.asanyarray(img.dataobj.get_unscaled())
    raw = raw.reshape(raw.shape[:3])
    (nx, ny, nz), (kx, ky, kz) = counts, k
    data = np.empty(counts, dtype=np.float32)
    for j in range(nz):
        block = np.asarray(raw[:nx * kx, :ny * ky, j * kz:(j + 1) * kz], dtype=np.float64)
        data[:, :, j] = block.reshape(nx, kx, ny, ky, kz).mean(axis=(1, 3, 4))
    del raw
    slope, inter = float(img.dataobj.slope), float(img.dataobj.inter)
    if (slope, inter) != (1.0, 0.0):
        data *= np.float32(slope)
        data += np.float32(inter)
    np.nan_to_num(data, copy=False)
    blocks = np.diag([*map(float, k), 1.0])
    blocks[:3, 3] = [(f - 1) / 2 for f in k]
    affine = img.affine @ blocks
    copy = nib.Nifti1Image(data, affine)
    copy.set_sform(affine, code=int(img.header["sform_code"]))
    copy.set_qform(affine, code=int(img.header["qform_code"]))
    copy.header.set_zooms([z * f for z, f in zip(zooms, k)])
    copy.header.set_xyzt_units(*img.header.get_xyzt_units())
    nib.save(copy, str(out))
    return Path(out)


def pad_face_mask(facemask, out, pad_mm=FACE_MASK_PAD_MM):
    """An edge-padded copy of the face mask, written to out: (out, P).

    The mask (kept where its value is over 0.5, as deface.measure reads a mask) is padded by numpy.pad's "edge" mode,
    round(pad_mm / side) voxels on both sides of each axis, and stored as uint8. A voxel outside pydeface's field of
    view so takes the value of the nearest edge voxel; beyond the pad, flirt's zero fill still removes. The affine's
    origin moves back by the pad, so every original voxel keeps its world position; the sform and qform keep their
    codes, and the zooms are the face mask's. The copy is derived from pydeface's files and holds no face.

    P maps the copy's FSL scaled millimetres to the face mask's: P = S_mask A_mask^-1 A_copy S_copy^-1 (scaled), as
    both share world space. A flirt matrix that takes the face mask into an image takes the copy there as matrix @ P.
    pydeface's face mask shares its template's grid, so a matrix found for the template applies to the mask as it is."""
    import nibabel as nib
    import numpy as np
    img = nib.load(str(facemask))
    zooms = [abs(float(z)) for z in img.header.get_zooms()[:3]]
    pad = [int(round(pad_mm / z)) for z in zooms]
    keep = (img.get_fdata(dtype=np.float32).reshape(img.shape[:3]) > 0.5).astype(np.uint8)
    affine = img.affine.copy()
    affine[:3, 3] = img.affine[:3, :3] @ -np.array(pad, dtype=float) + img.affine[:3, 3]
    copy = nib.Nifti1Image(np.pad(keep, [(p, p) for p in pad], mode="edge"), affine)
    copy.set_sform(affine, code=int(img.header["sform_code"]))
    copy.set_qform(affine, code=int(img.header["qform_code"]))
    copy.header.set_zooms(zooms)
    copy.header.set_xyzt_units(*img.header.get_xyzt_units())
    nib.save(copy, str(out))
    s_mask, a_mask = scaled(img)
    s_copy, a_copy = scaled(nib.load(str(out)))
    return Path(out), s_mask @ np.linalg.inv(a_mask) @ a_copy @ np.linalg.inv(s_copy)


class FslTools:
    """deface's tools in a real run. stop: the run's stop (is_set and wait), shared by every worker; work: the run's
    work folder, where the edge-padded face mask is written once (pad_face_mask), before any worker starts."""

    def __init__(self, stop, work):
        found = pydeface_data()
        if found is None:
            raise ValueError("pydeface's template or face mask is missing")
        self.template, self.facemask = found
        self.flirt = shutil.which("flirt")
        self.stop = stop
        Path(work).mkdir(parents=True, exist_ok=True)
        self.padded, self.padded_to_mask = pad_face_mask(self.facemask, Path(work) / PADDED)

    @staticmethod
    def env():
        return dict(os.environ, FSLOUTPUTTYPE="NIFTI_GZ")

    def _run(self, command, work, name):
        log = Path(work) / f"{name}.log"
        code, reason = convert.run_converter(command, log, self.env(), self.stop, FLIRT_TIMEOUT)
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.exists() else []
        LOGGER.info("flirt %s: exit %s%s%s", name, code, f" ({reason})" if reason else "",
                    "".join("\n  " + line for line in lines[:50]))
        if reason == "stopped" or self.stop.is_set():
            raise Stopped
        if code != 0 or reason:
            raise Failed("deface_tool_failed")

    def _output(self, path):
        if not Path(path).is_file():
            raise Failed("deface_tool_failed")
        return Path(path)

    @staticmethod
    def coarse(image, work):
        """The copy of image that flirt registers (block_average's, or image itself), made once per work folder."""
        out = Path(work) / (Path(image).name[:-7] + "_coarse.nii.gz")
        return out if out.is_file() else block_average(image, out)

    def template_mask(self, image, work):
        """pydeface's face mask in image's grid: {"mask": its path, "matrix": the template-to-image matrix (native),
        "copy": the copy registered}. The mask is resampled from the edge-padded copy, through the template-to-image
        matrix times P (template_mask.mat)."""
        small = self.coarse(image, work)
        found, matrix = Path(work) / "template_coarse.mat", Path(work) / "template.mat"
        both, mask = Path(work) / "template_mask.mat", Path(work) / "template_mask.nii.gz"
        self._run(template_command(self.flirt, self.template, small, found), work, "template")
        native = native_matrix(read_matrix(found), self.template, small, self.template, image)
        write_matrix(matrix, native)
        write_matrix(both, native @ self.padded_to_mask)
        self._run(resample_command(self.flirt, self.padded, image, both, mask), work, "template_mask")
        return {"mask": self._output(mask), "matrix": matrix, "copy": small}

    def rigid_world(self, reference_copy, image_copy, work, cost="mutualinfo", search=False, name="rigid"):
        """flirt's rigid registration of the reference's copy to the image's copy (rigid_command), as a transform in
        world millimetres."""
        found = Path(work) / f"{name}.mat"
        self._run(rigid_command(self.flirt, reference_copy, image_copy, found, cost, search), work, name)
        return world_transform(read_matrix(found), reference_copy, image_copy)

    def carried_mask(self, world, reference, registered, image, work, name="rigid_mask"):
        """pydeface's face mask resampled into image's grid in one step, from the edge-padded copy, through P, the
        template-to-reference matrix and a reference-to-image transform in world millimetres, both carried to the
        native images."""
        both, mask = Path(work) / f"{name}.mat", Path(work) / f"{name}.nii.gz"
        write_matrix(both, flirt_matrix(world, reference, image) @ read_matrix(registered["matrix"])
                     @ self.padded_to_mask)
        self._run(resample_command(self.flirt, self.padded, image, both, mask), work, name)
        return self._output(mask)

    def rigid_mask(self, reference, registered, image, work):
        """pydeface's face mask in image's grid, through the reference: (its path, the reference-to-image transform
        in world millimetres). registered: template_mask's result for the reference."""
        world = self.rigid_world(registered["copy"], self.coarse(image, work), work)
        return self.carried_mask(world, reference, registered, image, work), world

    def versions(self):
        """pydeface's version and its two files' SHA-256, FSL's version and flirt's: for options.json and the README.
        Text only from digits, letters, dots, dashes and spaces."""
        def clean(text):
            return VERSION_TEXT.sub("", text.split(":")[0]).strip()[:40] or "unknown"
        try:
            pydeface = importlib.metadata.version("pydeface")
        except importlib.metadata.PackageNotFoundError:
            pydeface = "unknown"
        try:
            fsl = clean((Path(os.environ["FSLDIR"]) / "etc" / "fslversion").read_text().strip().splitlines()[0])
        except (KeyError, OSError, IndexError):
            fsl = "unknown"
        try:
            result = subprocess.run([self.flirt, "-version"], capture_output=True, text=True, timeout=60,
                                    env=self.env())
            flirt = clean(next((line for line in (result.stdout + result.stderr).splitlines() if line.strip()), ""))
        except (OSError, subprocess.SubprocessError):
            flirt = "unknown"
        return {"pydeface": clean(pydeface), "template_sha256": _sha256(self.template),
                "facemask_sha256": _sha256(self.facemask), "fsl": fsl, "flirt": flirt}


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()
