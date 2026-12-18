"""Plots for summarize and cohort (0.10.0): PNG files and a multi-page PDF, drawn with matplotlib when it is
installed (pip install "mri-dicom-pipeline[plots]"), and one CSV table per plot, written always.

tables.py computes every table with no matplotlib; draw.py and timelines.py draw from those tables only, and
style.py holds the look. matplotlib is imported only to draw, so both commands run without it: they write their text
and tables, say "plots skipped: install mri-dicom-pipeline[plots]", and exit 0.

The folders (0.17.0, write): plots/ holds every plot, for the team: the timelines labelled by subject ID on calendar
years (timelines.py) and summarize's measure timeline (measure_timeline.py), so it holds subject IDs and visit dates.
plots/deidentified/ is the copy to share, complete on its own: each timeline labelled "row N", x in years since the
subject's first visit, and every other plot of plots/ copied byte for byte. Nothing here writes a subject ID or a date
to plots/deidentified/ or tables/. With ids=False (summarize --no-data) plots/ leaves out the figures with IDs and
dates. Until 0.16.1 plots/ held what plots/deidentified/ holds now, and the figures with IDs were in data/
(write_data_timelines). Since 0.28.0 the protocol_names figures are drawn twice too: plots/ with every protocol name
(left out with --no-data), plots/deidentified/ and tables/ with the names used by few subjects folded.
"""

from __future__ import annotations

from .. import reports
from ..describe import join_words, plural
from . import tables  # noqa: F401  (plots.tables is the commands' entry to the tables)

SKIPPED = "plots skipped: install mri-dicom-pipeline[plots]"
SHARED = "deidentified"  # plots/'s subfolder to share (0.17.0)
# The figures whose plots/ copy is private (left out with --no-data): with subject IDs and dates, and (0.28.0) the
# protocol names with every name, whose copy to share folds the rare ones.
PRIVATE_KINDS = ("timelines", "measure_timeline", "protocol_names")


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
    """The files a plot writes into one folder: a timeline's PDF and first page, the measure timeline's PDF and a PNG
    per page (0.17.0), else a PNG."""
    if plot.kind == "measure_timeline":
        from .measure_timeline import page_count
        return page_count(len(plot.data["lanes"])) + 1
    return 2 if plot.kind == "timelines" else 1


def drawn(found, ids=True):
    """The plots a run draws: those not skipped; with ids False (--no-data) not the measure timeline, which shows
    subject IDs and dates and has no copy to share (0.17.0)."""
    return [p for p in found if not p.skip and (ids or p.kind != "measure_timeline")]


def _set_timelines(names):
    """'3D T1 + FLAIR + QSM timeline', '3D T1 + FLAIR + T2 and 3D T1 + FLAIR + QSM timelines'."""
    return f"{join_words(names)} timeline{'' if len(names) == 1 else 's'}"


def _skips(found):
    """'gaps (no subject has two sessions); the cohort's scans (no subject qualifies now)': plots with one label and
    one reason are named once. The scan sets' timelines (0.13.0) skipped for one reason are named together, where the
    first of them is: '3D T1 + FLAIR + SWI and 3D T1 + FLAIR + QSM timelines (no subject has a session with the set)';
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


def summary_line(found, how, notes=(), ids=True):
    """The summary's Plots line (0.17.0): the files in plots/ and in plots/deidentified/, the timelines' PDFs and pages
    (0.13.0: '(timelines: 7 PDFs, 31 pages)'), the measure timeline's pages, that plots/ holds subject IDs and session
    dates and that plots/deidentified/ is the copy to share: 'Plots: 31 written in plots/ (subject IDs and session
    dates; timelines: 8 PDFs, 30 pages; measure timeline: 1 page), 29 in plots/deidentified/ to share, with their tables
    in tables/'. ids False (--no-data): plots/ holds no subject ID or date, and the timelines are named with
    plots/deidentified/. Until 0.16.1: 'Plots: 20 written in plots/ (timelines: 6 PDFs, 6 pages), with their tables in
    tables/'."""
    notes = "".join(f"; {note}" for note in notes)
    if how == "dry_run":
        return "Plots: not drawn (dry run)" + notes
    if how == "no_plots":
        return "Plots: not drawn (--no-plots); their tables are in tables/" + notes
    if how == "missing":
        return SKIPPED
    every = drawn(found)
    skipped = [p for p in found if p.skip]
    skips = f"; skipped: {_skips(skipped)}" if skipped else ""
    shared = [p for p in every if p.kind != "measure_timeline"]
    if not shared:
        return f"Plots: none drawn, their tables are in tables/{skips}{notes}"
    pages = timeline_pages(found)
    timelines = f"timelines: {timeline_words(timeline_pdfs(found), pages)}" if pages else ""
    private = [p for p in every if p.kind in PRIVATE_KINDS]
    if ids:
        n = sum(_files(p) for p in every)
        what = [timelines] if timelines else []
        what += [f"measure timeline: {plural(_files(p) - 1, 'page')}" for p in private if p.kind == "measure_timeline"]
        held = f" (subject IDs and session dates; {'; '.join(what)})" if what else ""
        share = ""
    else:
        n = sum(_files(p) for p in shared if p.kind not in PRIVATE_KINDS)
        held = " (no subject IDs or dates: --no-data)" if private else ""
        share = f" ({timelines})" if timelines else ""
    to_share = sum(_files(p) for p in shared)
    return f"Plots: {n} written in plots/{held}, {to_share} in plots/{SHARED}/ to share{share}, with their tables in " \
           f"tables/{skips}{notes}"


def timeline_pdfs(found):
    """The timelines drawn: timelines.pdf, the seven-modality timeline (0.15.0) and each scan set's (0.13.0)."""
    return sum(p.kind == "timelines" and not p.skip for p in found)


def timeline_pages(found):
    from .timelines import page_count
    return sum(page_count(p) for p in found if p.kind == "timelines" and not p.skip)


def write(folder, found, how, ids=True):
    """tables/<name>.csv for every plot with a table (only its header when it is skipped); with how == 'draw' also,
    for each plot that is not skipped (0.17.0):
    - a timeline: its PDF and first page in plots/deidentified/, labelled "row N" with x in years since each subject's
      first visit; with ids also in plots/, labelled by subject ID on the run's calendar axis
      (timelines.year_range, one for every timeline);
    - the measure timeline (summarize --measure): with ids its PDF and a PNG per page in plots/ only;
    - a protocol_names figure (0.28.0): plots/deidentified/<name>.png from its rows, the rare names folded, and with ids
      plots/<name>.png from its private rows (tables.private_copy), every name shown;
    - any other plot: plots/<name>.png, copied byte for byte into plots/deidentified/.
    ids False (--no-data): plots/ holds no subject ID or date. Until 0.16.1 plots/ held the copy to share, and
    write_data_timelines drew the copy with IDs into data/."""
    out = folder / "tables"
    out.mkdir()
    for plot in found:
        if plot.columns is not None:
            reports.write_csv(out / f"{plot.name}.csv", [] if plot.skip else plot.rows, plot.columns)
    every = drawn(found, ids)
    if how != "draw" or all(plot.kind == "measure_timeline" for plot in every):  # as summary_line's "none drawn"
        return
    from . import draw, measure_timeline, style, timelines
    private = folder / "plots"
    shared = private / SHARED
    shared.mkdir(parents=True)
    lanes = [plot for plot in every if plot.kind == "timelines"]
    years = timelines.year_range(lanes) if ids and lanes else None
    with style.context():
        for plot in every:
            if plot.kind == "timelines":
                timelines.write(plot, shared)
                if ids:
                    timelines.write(plot, private, ids=True, years=years)
            elif plot.kind == "measure_timeline":
                measure_timeline.write(plot.data, private)
            elif plot.kind == "protocol_names":  # 0.28.0: every name in plots/, the rare ones folded in the copy
                name = f"{plot.name}.png"
                if ids:
                    style.save_png(draw.DRAW[plot.kind](tables.private_copy(plot)), private / name)
                style.save_png(draw.DRAW[plot.kind](plot), shared / name)
            else:
                name = f"{plot.name}.png"
                style.save_png(draw.DRAW[plot.kind](plot), private / name)
                (shared / name).write_bytes((private / name).read_bytes())
