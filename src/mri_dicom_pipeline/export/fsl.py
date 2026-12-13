"""FSL's flirt with pydeface's template and face mask, for export's defacing (0.18.0; deface.py).

The two steps are pydeface's own, run here directly rather than through pydeface's command or nipype, so the export
controls the mask's resampling, stops, time limits and logs, and nothing makes nipype's network version check from a
compute node:

- template (template_mask): flirt registers pydeface's template to the image with mutual information and FSL's
  defaults (12 degrees of freedom), as pydeface does; then pydeface's face mask is resampled into the image's grid
  through that matrix, by nearest neighbour, so it stays 0 or 1.
- rigid (rigid_mask): flirt registers the visit's reference image to another 3D image with 6 degrees of freedom,
  starting from the headers (-usesqform; scans of one visit share the scanner's space) and searching only +-20
  degrees, which absorbs head motion. The face mask is then resampled straight from the template into the image's
  grid through both matrices at once (template to reference, reference to image), so it never ends at the
  reference's field of view.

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
from .deface import Failed, Stopped

LOGGER = logging.getLogger("mri_dicom_pipeline.export")
FLIRT_TIMEOUT = 30 * 60
TEMPLATE, FACEMASK = "mean_reg2mean.nii.gz", "facemask.nii.gz"
SEARCH = ("-searchrx", "-20", "20", "-searchry", "-20", "20", "-searchrz", "-20", "20")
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


def rigid_command(flirt, reference, image, matrix):
    return [flirt, "-in", str(reference), "-ref", str(image), "-omat", str(matrix), "-dof", "6", "-cost",
            "mutualinfo", "-usesqform", *SEARCH]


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


class FslTools:
    """deface's tools in a real run. stop: the run's stop (is_set and wait), shared by every worker."""

    def __init__(self, stop):
        found = pydeface_data()
        if found is None:
            raise ValueError("pydeface's template or face mask is missing")
        self.template, self.facemask = found
        self.flirt = shutil.which("flirt")
        self.stop = stop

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

    def template_mask(self, image, work):
        """pydeface's face mask in image's grid: {"mask": its path, "matrix": the template-to-image matrix}."""
        matrix, mask = Path(work) / "template.mat", Path(work) / "template_mask.nii.gz"
        self._run(template_command(self.flirt, self.template, image, matrix), work, "template")
        read_matrix(matrix)
        self._run(resample_command(self.flirt, self.facemask, image, matrix, mask), work, "template_mask")
        return {"mask": self._output(mask), "matrix": matrix}

    def rigid_mask(self, reference, registered, image, work):
        """pydeface's face mask in image's grid, through the reference: (its path, the reference-to-image transform
        in world millimetres). registered: template_mask's result for the reference."""
        rigid, both = Path(work) / "rigid.mat", Path(work) / "template_rigid.mat"
        mask = Path(work) / "rigid_mask.nii.gz"
        self._run(rigid_command(self.flirt, reference, image, rigid), work, "rigid")
        to_image = read_matrix(rigid)
        write_matrix(both, to_image @ read_matrix(registered["matrix"]))
        self._run(resample_command(self.flirt, self.facemask, image, both, mask), work, "rigid_mask")
        return self._output(mask), world_transform(to_image, reference, image)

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
