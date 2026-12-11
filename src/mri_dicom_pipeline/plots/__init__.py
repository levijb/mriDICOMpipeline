"""Plots for summarize and cohort (0.10.0): PNG files and a multi-page PDF, drawn with matplotlib when it is
installed (pip install "mri-dicom-pipeline[plots]"), and one CSV table per plot, written always.

tables.py computes every table with no matplotlib; draw.py and timelines.py draw from those tables only, and
style.py holds the look. matplotlib is imported only to draw, so both commands run without it: they write their text
and tables, say "plots skipped: install mri-dicom-pipeline[plots]", and exit 0.

Nothing here writes a subject ID to plots/ or tables/. The figures with IDs, a copy of the subject timelines (0.12.1,
write_data_timelines) and the measure timeline (measure_timeline.py), go to summarize's data/ folder only.
"""

from __future__ import annotations

from .. import reports
from . import tables  # noqa: F401  (plots.tables is the commands' entry to the tables)

SKIPPED = "plots skipped: install mri-dicom-pipeline[plots]"


def available():
    """True when matplotlib can be imported."""
    try:
        import matplotlib  # noqa: F401
    except ImportError:
        return False
    return True


def matplotlib_version():
    try:
        import matplotlib
    except ImportError:
        return None
    return matplotlib.__version__


def mode(dry_run, no_plots):
    """How a run treats its plots: dry_run (nothing written), no_plots (tables only), missing (tables only, no
    matplotlib) or draw."""
    if dry_run:
        return "dry_run"
    if no_plots:
        return "no_plots"
    return "draw" if available() else "missing"


def _files(plot):
    return 2 if plot.kind == "timelines" else 1


def _skips(found):
    """'gaps (no subject has two visits); the cohort's scans (no subject qualifies now)': plots with one label and
    one reason are named once."""
    groups = {}
    for plot in found:
        groups.setdefault((plot.label, plot.skip), None)
    return "; ".join(f"{label} ({reason})" for label, reason in groups)


def summary_line(found, how, notes=(), pages=0):
    """The summary's Plots line."""
    notes = "".join(f"; {note}" for note in notes)
    if how == "dry_run":
        return "Plots: not drawn (dry run)" + notes
    if how == "no_plots":
        return "Plots: not drawn (--no-plots); their tables are in tables/" + notes
    if how == "missing":
        return SKIPPED
    drawn = [p for p in found if not p.skip]
    skipped = [p for p in found if p.skip]
    skips = f"; skipped: {_skips(skipped)}" if skipped else ""
    if not drawn:
        return f"Plots: none drawn, their tables are in tables/{skips}{notes}"
    pdf = f" (timelines.pdf: {pages} page{'' if pages == 1 else 's'})" if pages else ""
    n = sum(_files(p) for p in drawn)
    return f"Plots: {n} written in plots/{pdf}, with their tables in tables/{skips}{notes}"


def timeline_pages(found):
    from .timelines import page_count
    return sum(page_count(p) for p in found if p.kind == "timelines" and not p.skip)


def write(folder, found, how):
    """tables/<name>.csv for every plot with a table (only its header when it is skipped); with how == 'draw' also
    plots/<name>.png for each plot that is not skipped, and the timelines' PDF and first page."""
    out = folder / "tables"
    out.mkdir()
    for plot in found:
        if plot.columns is not None:
            reports.write_csv(out / f"{plot.name}.csv", [] if plot.skip else plot.rows, plot.columns)
    if how != "draw" or all(plot.skip for plot in found):
        return
    from . import draw, style, timelines
    out = folder / "plots"
    out.mkdir()
    with style.context():
        for plot in found:
            if plot.skip:
                continue
            if plot.kind == "timelines":
                timelines.write(plot, out)
                continue
            fig = draw.DRAW[plot.kind](plot)
            style.save_png(fig, out / f"{plot.name}.png")


def write_data_timelines(folder, found):
    """The subject timelines again, each lane labelled with its subject ID (0.12.1): data/timelines.pdf and
    data/timelines_p1.png. folder is data/, which holds the IDs; plots/timelines.pdf keeps "row N". summarize calls
    it only when plots/timelines.pdf is drawn too. Returns the number of pages."""
    from . import style, timelines
    plot = next(p for p in found if p.kind == "timelines" and not p.skip)
    with style.context():
        return timelines.write(plot, folder, ids=True)
