"""The defacing QC sheet (export, 0.18.0): one private PNG per visit, in the report folder's qc/.

A row per defaced scan, with two panels, so the owner can check that no face remains and no brain was cut:
- the mid-sagittal slice of the source, with the region the mask removes tinted;
- a side view: the maximum-intensity projection along left-right of the scan as exported (the mask applied).

A 4D scan shows the volume its registration used (deface.volume_index). The images are reoriented to RAS (nibabel's
as_closest_canonical), so the face is on the right, and shown from the 1st to the 99th percentile. Each row's title
gives the export name, the method, the % of the head removed, for a rigid registration the displacement, and the
first try that failed, if any (defacing.csv's first_try). A title too long for one line goes on to the next, broken
between its parts (wrap), and its row grows by a line. The scans left out are listed at the foot by reason, with no
image.

The page names the visit by its study code and date: it is private, like the rest of the report, and never goes into
the export. Drawn in the worker thread with matplotlib's object API (Figure on an Agg canvas), not pyplot, which is
not thread-safe. Without matplotlib the sheet is skipped (SKIPPED) and the defacing goes on.
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import textwrap

from .. import nifti
from ..plots.style import FONT, INK, INK2, RED, SURFACE
from . import deface

SKIPPED = "QC sheet skipped: install mri-dicom-pipeline[plots]"
WIDTH_IN, ROW_IN, TOP_IN, LINE_IN = 7.5, 2.3, 0.55, 0.17
# The most characters drawn on one line at TITLE_PT, and in proportion at another size. DejaVu Sans at 8.5 pt fits
# about 120 of a row title's characters across the page (about 110 in capitals), so 105 leaves a margin.
LINE_CHARS, TITLE_PT, SEPARATOR = 105, 8.5, "  ·  "


def fits(size):
    """The most characters on one line of text drawn at size points."""
    return int(LINE_CHARS * TITLE_PT / size)


def wrap(parts, size):
    """parts joined by SEPARATOR into lines of at most fits(size) characters, broken between parts; a part longer
    than a line is broken by textwrap."""
    width, lines = fits(size), []
    for part in parts:
        if lines and len(lines[-1]) + len(SEPARATOR) + len(part) <= width:
            lines[-1] += SEPARATOR + part
        else:
            lines += textwrap.wrap(part, width, break_on_hyphens=False) or [""]
    return lines


def title_parts(row):
    """A row's title, as the parts wrap joins."""
    parts = [row["name"], row["method"], f"{100 * row['removed']:.1f}% of the head removed"]
    if row["displacement"] is not None and row["method"] == "rigid":
        parts.append(f"moved {row['displacement']:.1f} mm")
    if row.get("first_try"):
        parts.append(f"first try {row['first_try']}")
    if row["no_face"]:
        parts.append("no face in view")
    return parts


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


def page(path, title, rows, left_out, note=None):
    """Draw one visit's page to path (PNG). rows: [{"name", "method", "removed", "displacement", "first_try",
    "no_face", "source", "volume", "keep"}]; left_out: [(export name, reason)]. keep None (0.27.0: a page drawn from
    the release, sheets.py) tints nothing, and note then says what the panels show. Returns the lines of text drawn,
    as (text, points), each at most fits(points) characters long."""
    import numpy as np
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.colors import ListedColormap
    from matplotlib.figure import Figure
    titles = [wrap(title_parts(row), TITLE_PT) for row in rows]
    feet = [line for name, reason in sorted(left_out) for line in wrap([f"Left out: {name} ({reason})"], 8)]
    feet = feet or ["Left out: none"]
    heights = [ROW_IN + LINE_IN * (len(lines) - 1) for lines in titles]
    height = TOP_IN + sum(heights) + LINE_IN * (len(feet) + 2)
    fig = Figure(figsize=(WIDTH_IN, height), dpi=100, facecolor=SURFACE)
    FigureCanvasAgg(fig)
    drawn = []

    def text(y, line, size, va="top", **style):
        fig.text(0.015, y, line, ha="left", va=va, fontsize=size, family=FONT, **style)
        drawn.append((line, size))

    text(1 - 0.12 / height, title, 12, color=INK, weight="bold")
    text(1 - 0.36 / height, note or "Left: the mid-sagittal slice, the region removed in red. Right: the side view "
         "(maximum intensity) as exported.", 8, color=INK2)
    tint = ListedColormap([RED])
    for k, row in enumerate(rows):
        data, img = read_volume(row["source"], row["volume"])
        keep = (np.ones(data.shape, dtype=bool) if row["keep"] is None
                else np.asarray(row["keep"]).reshape(data.shape, order="F"))
        image, zooms = _canonical(data, img.affine)
        kept, _ = _canonical(keep.astype(np.uint8), img.affine)
        removed = kept < 1
        low, high = np.percentile(image, [1, 99])
        middle = image.shape[0] // 2
        aspect = zooms[2] / zooms[1] if zooms[1] else 1.0
        top = 1 - (TOP_IN + sum(heights[:k])) / height
        for j, line in enumerate(titles[k]):
            text(top - (0.06 + LINE_IN * j) / height, line, TITLE_PT, color=INK)
        extra = LINE_IN * (len(titles[k]) - 1)
        box_bottom, box_height = top - (ROW_IN - 0.1 + extra) / height, (ROW_IN - 0.4) / height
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
    for k, line in enumerate(feet):
        text((LINE_IN * (len(feet) - k)) / height, line, 8, va="bottom", color=INK2)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(str(path), format="png", facecolor=SURFACE)
    return drawn
