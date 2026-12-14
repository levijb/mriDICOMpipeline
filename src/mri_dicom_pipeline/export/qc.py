"""The defacing QC sheet (export, 0.18.0): one private PNG per visit, in the report folder's qc/.

A row per defaced scan, with two panels, so the owner can check that no face remains and no brain was cut:
- the mid-sagittal slice of the source, with the region the mask removes tinted;
- a side view: the maximum-intensity projection along left-right of the scan as exported (the mask applied).

A 4D scan shows the volume its registration used (deface.volume_index). The images are reoriented to RAS (nibabel's
as_closest_canonical), so the face is on the right, and shown from the 1st to the 99th percentile. Each row's title
gives the export name, the method, the % of the head removed, for a rigid registration the displacement, and the
first try that failed, if any (defacing.csv's first_try). The scans left out are listed at the foot by reason, with no
image.

The page names the visit by its study code and date: it is private, like the rest of the report, and never goes into
the export. Drawn in the worker thread with matplotlib's object API (Figure on an Agg canvas), not pyplot, which is
not thread-safe. Without matplotlib the sheet is skipped (SKIPPED) and the defacing goes on.
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path

from .. import nifti
from ..plots.style import FONT, INK, INK2, RED, SURFACE
from . import deface

SKIPPED = "QC sheet skipped: install mri-dicom-pipeline[plots]"
WIDTH_IN, ROW_IN, TOP_IN, LINE_IN = 7.5, 2.3, 0.55, 0.17


def available():
    """True when matplotlib can be imported."""
    try:
        import matplotlib  # noqa: F401
    except ImportError:
        return False
    return True


def read_volume(path, k):
    """(volume k of a gzipped NIfTI file as stored, in (x, y, z) order, and its header from nibabel)."""
    import nibabel as nib
    import numpy as np
    header = nib.load(str(path))
    with closing(nifti.voxel_blocks(path)) as blocks:
        raw = next(blocks)
        for _ in range(k):
            next(blocks)
        data = np.frombuffer(next(blocks), dtype=deface.dtype(raw))
    shape = [int(d) if i < raw["dims"][0] else 1 for i, d in enumerate(raw["dims"][1:4])]
    return data.reshape(shape, order="F").astype(np.float32), header


def _canonical(data, affine):
    import nibabel as nib
    import numpy as np
    img = nib.as_closest_canonical(nib.Nifti1Image(np.asarray(data), affine))
    return np.asanyarray(img.dataobj), [float(z) for z in img.header.get_zooms()[:3]]


def page(path, title, rows, left_out):
    """Draw one visit's page to path (PNG). rows: [{"name", "method", "removed", "displacement", "first_try",
    "no_face", "source", "volume", "keep"}]; left_out: [(export name, reason)]."""
    import numpy as np
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.colors import ListedColormap
    from matplotlib.figure import Figure
    height = TOP_IN + ROW_IN * len(rows) + LINE_IN * (len(left_out) + 2)
    fig = Figure(figsize=(WIDTH_IN, height), dpi=100, facecolor=SURFACE)
    FigureCanvasAgg(fig)
    fig.text(0.015, 1 - 0.12 / height, title, ha="left", va="top", fontsize=12, color=INK, weight="bold",
             family=FONT)
    fig.text(0.015, 1 - 0.36 / height, "Left: the mid-sagittal slice, the region removed in red. Right: the side "
             "view (maximum intensity) as exported.", ha="left", va="top", fontsize=8, color=INK2, family=FONT)
    tint = ListedColormap([RED])
    for k, row in enumerate(rows):
        data, img = read_volume(row["source"], row["volume"])
        keep = np.asarray(row["keep"]).reshape(data.shape, order="F")
        image, zooms = _canonical(data, img.affine)
        kept, _ = _canonical(keep.astype(np.uint8), img.affine)
        removed = kept < 1
        low, high = np.percentile(image, [1, 99])
        middle = image.shape[0] // 2
        aspect = zooms[2] / zooms[1] if zooms[1] else 1.0
        top = 1 - (TOP_IN + ROW_IN * k) / height
        text = f"{row['name']}  ·  {row['method']}  ·  {100 * row['removed']:.1f}% of the head removed"
        if row["displacement"] is not None and row["method"] == "rigid":
            text += f"  ·  moved {row['displacement']:.1f} mm"
        if row.get("first_try"):
            text += f"  ·  first try {row['first_try']}"
        if row["no_face"]:
            text += "  ·  no face in view"
        fig.text(0.015, top - 0.06 / height, text, ha="left", va="top", fontsize=8.5, color=INK, family=FONT)
        box_bottom, box_height = top - (ROW_IN - 0.1) / height, (ROW_IN - 0.4) / height
        for column, (shown, tinted) in enumerate((
                (image[middle].T, removed[middle].T),
                (np.where(kept > 0, image, low).max(axis=0).T, None))):
            ax = fig.add_axes([0.015 + 0.49 * column, box_bottom, 0.47, box_height])
            ax.imshow(shown, cmap="gray", vmin=low, vmax=high if high > low else low + 1, origin="lower",
                      aspect=aspect, interpolation="nearest")
            if tinted is not None and tinted.any():
                ax.imshow(np.ma.masked_where(~tinted, tinted), cmap=tint, alpha=0.45, origin="lower", aspect=aspect,
                          interpolation="nearest")
            ax.set_axis_off()
    lines = [f"Left out: {name} ({reason})" for name, reason in sorted(left_out)] or ["Left out: none"]
    for k, line in enumerate(lines):
        fig.text(0.015, (LINE_IN * (len(lines) - k)) / height, line, ha="left", va="bottom", fontsize=8, color=INK2,
                 family=FONT)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(str(path), format="png", facecolor=SURFACE)
