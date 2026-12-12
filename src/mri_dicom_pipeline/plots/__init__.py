"""Plots for summarize and cohort (0.10.0): PNG files and a multi-page PDF, drawn with matplotlib when it is
installed (pip install "mri-dicom-pipeline[plots]"), and one CSV table per plot, written always.

tables.py computes every table with no matplotlib; draw.py and timelines.py draw from those tables only, and
style.py holds the look. matplotlib is imported only to draw, so both commands run without it: they write their text
and tables, say "plots skipped: install mri-dicom-pipeline[plots]", and exit 0.

Nothing here writes a subject ID to plots/ or tables/. The figures with IDs, a copy of the subject timelines (0.12.1,
write_data_timelines; since 0.13.0 of each scan set's too, since 0.15.0 of the seven-modality timeline and since 0.16.0
of the problem timeline) and the measure timeline (measure_timeline.py), go to summarize's data/ folder only.
"""

from __future__ import annotations

from .. import reports
from ..describe import join_words, plural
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


def _set_timelines(names):
    """'3D T1 + FLAIR + QSM timeline', '3D T1 + FLAIR + T2 and 3D T1 + FLAIR + QSM timelines'."""
    return f"{join_words(names)} timeline{'' if len(names) == 1 else 's'}"


def _skips(found):
    """'gaps (no subject has two visits); the cohort's scans (no subject qualifies now)': plots with one label and
    one reason are named once. The scan sets' timelines (0.13.0) skipped for one reason are named together, where the
    first of them is: '3D T1 + FLAIR + SWI and 3D T1 + FLAIR + QSM timelines (no subject has a visit with the set)';
    all of them (seven since 0.15.0) as 'the scan sets' timelines'. The seven-modality timeline (0.15.0) is no scan
    set's: it is named alone, by its label."""
    groups = {}
    for plot in found:
        if plot.data.get("set"):
            groups.setdefault(("set", plot.skip), []).append(plot.data["set"])
        else:
            groups.setdefault((plot.label, plot.skip), None)
    parts = []
    for (label, reason), names in groups.items():
        if names is None:
            parts.append(f"{label} ({reason})")
        else:
            words = "the scan sets' timelines" if len(names) == len(tables.SCAN_SETS) else _set_timelines(names)
            parts.append(f"{words} ({reason})")
    return "; ".join(parts)


def timeline_words(pdfs, pages):
    """'1 PDF, 1 page', '7 PDFs, 31 pages': the timelines drawn (0.13.0)."""
    return f"{plural(pdfs, 'PDF')}, {plural(pages, 'page')}"


def summary_line(found, how, notes=(), pages=0):
    """The summary's Plots line. pages: the timelines' pages, every PDF's (0.13.0: '(timelines: 7 PDFs, 31 pages)',
    where 0.12.1 said '(timelines.pdf: 34 pages)')."""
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
    pdf = f" (timelines: {timeline_words(timeline_pdfs(found), pages)})" if pages else ""
    n = sum(_files(p) for p in drawn)
    return f"Plots: {n} written in plots/{pdf}, with their tables in tables/{skips}{notes}"


def timeline_pdfs(found):
    """The timelines drawn: timelines.pdf, the seven-modality timeline (0.15.0) and each scan set's (0.13.0)."""
    return sum(p.kind == "timelines" and not p.skip for p in found)


def timeline_pages(found):
    from .timelines import page_count
    return sum(page_count(p) for p in found if p.kind == "timelines" and not p.skip)


def timeline_files(found):
    """Every timelines file drawn, in plots/ and again in data/: each PDF, then its first page (0.13.0)."""
    from .timelines import files
    return [name for p in found if p.kind == "timelines" and not p.skip for name in files(p)]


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
    data/timelines_p1.png, and since 0.13.0 each scan set's drawn into plots/, data/timelines_<key>.pdf and its first
    page (0.15.0: the seven-modality timeline's, data/timelines_modalities.pdf, too; 0.16.0: the problem timeline's,
    data/timelines_problems.pdf). folder is data/, which holds the IDs; plots/ keeps "row N" (and the problem
    timeline's "other N"). summarize calls it whenever a timeline is drawn into plots/. Returns the number of
    pages."""
    from . import style, timelines
    with style.context():
        return sum(timelines.write(plot, folder, ids=True) for plot in found
                   if plot.kind == "timelines" and not plot.skip)
