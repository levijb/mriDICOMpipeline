"""The look of every plot (0.10.0): the dataviz reference palette in light mode, one font, and the files.

matplotlib is imported inside the functions only, never at module level, so the package imports without it. Figures
are matplotlib.figure.Figure objects on an Agg canvas: no pyplot, no matplotlib.use, so the process-wide backend is
untouched, and every plot is drawn inside matplotlib.rc_context(rc()).

The palette was checked with the dataviz skill's validator: slots 1-4 pass as adjacent pairs (stacked scanners),
slots 1-3 pass as all pairs (the sensitivity lines, which cross), and the 650/450/350/250 ramp passes as an ordered
scale (quality bins; step 350 joined in 0.14.0). Since 0.16.1 every timeline colours a cell by its modality
(MODALITY_COLORS, cell_colors), the same in every timeline. Orange, aqua, yellow and magenta sit below 3:1 on white, so
every plot that uses them has a legend or direct labels, and its table in tables/ is the table view.
"""

from __future__ import annotations

import textwrap

from .. import describe

INK, INK2, GRID, AXIS, SURFACE = "#191919", "#666666", "#e7e7e7", "#c2c2c2", "#ffffff"
SLOTS = ("#257de0", "#f47230", "#00b894", "#f2a600")  # categorical slots 1-4: blue, orange, aqua, yellow
BLUE, ORANGE = SLOTS[0], SLOTS[1]
RAMP_650, RAMP_450, RAMP_350, RAMP_250 = "#0f4a96", "#257de0", "#519ced", "#84b9f3"
TWO_D, UNKNOWN_FILL = "#c9c9c9", "#ececec"
OTHER, MISSING = "#b3b3b3", "#f1f1f1"
# The 3D bins take the ramp from dark to light (0.14.0: step 350 for 3D <=1.5 mm, between <=1.3 and coarser; the
# four steps pass the validator as an ordinal ramp, with every adjacent lightness gap at least 0.06).
QUALITY_COLORS = dict(zip(describe.QUALITY_BINS, (RAMP_650, RAMP_450, RAMP_350, RAMP_250, TWO_D, UNKNOWN_FILL)))
# Text on each quality fill: white on the two dark ramp steps, ink elsewhere (ink on step 350 is 6.1:1, white 2.9:1).
QUALITY_TEXT = dict(zip(describe.QUALITY_BINS, (SURFACE, SURFACE, INK, INK, INK, INK)))
MAGENTA, GREEN, VIOLET = "#ee7fac", "#008a17", "#6a4ce2"  # the reference palette's categorical slots 5, 6 and 7
# The scan sets (0.12.0), by name, in their order (plots.tables.SCAN_SETS). Six colours side by side are past the
# four validated slots, so the reference palette's slots 5 and 6 (magenta, green) join, in an order that passes the
# dataviz validator as adjacent pairs in light mode (all six inside the lightness band, chroma floor; adjacent CVD and
# normal-vision separation). 96 of the 720 orders pass, none of them keeping 0.11.0's three set colours; this one keeps
# blue for 3D T1 + FLAIR, the set read most. Every plot that uses them names each set in text and has its table.
# 0.15.0: the seventh set, 3D T1 + FLAIR + T1_POST, takes the palette's next slot, 7 (violet), after QSM's green; the
# six keep theirs. All seven in this order pass the validator as adjacent pairs in light mode: inside the lightness
# band, chroma floor, worst adjacent CVD dE 11.8 (aqua and yellow, protan, as before), worst adjacent normal-vision dE
# 20.5 (magenta and yellow); green and violet: CVD dE 29.9 (deutan), normal 37.4. Violet is 5.6:1 on white.
SET_COLORS = {"3D T1": "#f47230", "3D T1 + FLAIR": "#257de0", "3D T1 + FLAIR + T2": "#00b894",
              "3D T1 + FLAIR + SWI": "#f2a600", "3D T1 + FLAIR + DWI": MAGENTA, "3D T1 + FLAIR + QSM": GREEN,
              "3D T1 + FLAIR + T1_POST": VIOLET}
AQUA, YELLOW = SLOTS[2], SLOTS[3]
RED = "#ec4647"  # the reference palette's categorical slot 8 (0.16.1)
# The timeline cells (0.16.1): one colour per modality, the same in every timeline (timelines.pdf, each scan set's,
# the seven-modality one, and their copies in data/), in plots.tables.MODALITY_CELLS' order. Until 0.16.0 a cell took
# its row's colour, so SWI was aqua in its set's timeline and magenta in the seven-modality one. T1 keeps blue and T2
# aqua; FLAIR is green (the owner's choice, 2026-12-12; it was orange), because FLAIR sits next to every other
# modality in the set timelines, and orange fails the validator against magenta (normal-vision dE 14.0), yellow
# (12.4) and green (protan 3.6). Green is 4.5:1 on white, so FLAIR's hollow 2D-only boxes keep a clear outline.
# Checked with the dataviz skill's validator (light mode, white surface), as adjacent pairs:
# - the seven in this order (timelines_modalities.pdf): inside the lightness band, chroma floor, worst CVD dE 11.8
#   (aqua and yellow, protan), worst normal-vision dE 17.2 (aqua and green);
# - each set's timeline, T1, FLAIR and the set's modality: T2 worst CVD 16.8 (deutan, aqua and green), SWI 18.1
#   (protan, magenta and green), DWI 15.6 (protan, yellow and green), QSM 27.2 (deutan, green and blue), T1_POST 8.3
#   (protan, red and green, the worst); normal-vision dE at least 17.2 in each;
# - aqua, yellow and magenta are below 3:1 on white: the legend names every row, and tables/ holds the counts.
# Only the pairs the default timelines draw are validated. A --modalities list can put any two next to each other
# (T2 above SWI: aqua and magenta, deutan dE 4.4), and a modality outside the seven is orange (cell_colors: next to
# FLAIR's green, protan dE 3.6); each row keeps a fixed place and the legend names it. --modalities all on data with
# every modality draws T1, T1_POST, T2 and FLAIR, which pass (worst CVD dE 10.2, deutan, aqua and red).
# Against the review box's gray (OTHER), aqua (protan 4.4) and magenta (deutan 2.9) come close under CVD, so the
# review box has an INK2 outline (plots.timelines.REVIEW_EDGE).
# SLOTS itself stays four: draw.py's sensitivity plot zips over it and the scanners plot indexes it. SET_COLORS is
# not this: a scan set is not a modality.
MODALITY_COLORS = {"T1": BLUE, "FLAIR": GREEN, "T2": AQUA, "DWI": YELLOW, "SWI": MAGENTA, "QSM": VIOLET,
                   "T1_POST": RED}
OUTSIDE_COLOR = ORANGE  # the first modality outside MODALITY_COLORS in a timeline
# 0.16.0, the plots of what holds data back and of what select did. Each set passes the dataviz validator in light
# mode (worst pairs below; orange, aqua, yellow and magenta sit below 3:1 on white, so each plot has a legend, counts
# and its table). The review gray (OTHER) stays "waiting for review" only.
# pipeline_status: who acts next on a session (two colours: CVD dE 26.6, normal 35.2), and the folder a ZIP waits in,
# in the other panel, so no colour means two things in one figure (violet, magenta, yellow, green pass as all pairs:
# CVD dE 15.6, normal 20.5).
WHO_COLORS = {"the next run": BLUE, "a person": ORANGE}
FOLDER_COLORS = {"HELD_FOR_REVIEW": VIOLET, "CORRUPTED_FILE": MAGENTA, "Uploads": YELLOW, "elsewhere": GREEN}
# date_gaps: prepared (the date: notes) and held.
GAP_COLORS = {"prepared": BLUE, "held": ORANGE}
# select_outcomes, in summary.OUTCOME_ORDER: review_required takes the review gray, as the timelines' "waiting for
# review" box. Its neighbours (kept_all, no_eligible_candidate, and selected_fallback when kept_all is 0, as it is
# for T1 and FLAIR) are among the six reference slots that pass against it (blue, orange, yellow, green, violet, red;
# aqua and magenta don't). The order passes as adjacent pairs, also with kept_all left out and any one more segment
# 0: worst CVD dE 12.6 (orange and aqua, deutan), normal 16.4 (yellow and the gray). The gray fails the chroma floor,
# as a neutral does.
OUTCOME_COLORS = {"selected": BLUE, "selected_fallback": YELLOW, "kept_all": GREEN, "review_required": OTHER,
                  "no_eligible_candidate": VIOLET, "missing": ORANGE, "session_excluded": AQUA}
OUTCOME_TEXT = {"selected": SURFACE, "selected_fallback": INK, "kept_all": SURFACE, "review_required": INK,
                "no_eligible_candidate": SURFACE, "missing": INK, "session_excluded": INK}
# The problem timeline: a described visit's plain box in a neutral light gray (the 2D gray's value, lighter than the
# review gray, which this plot never draws), and a mark per problem kind, its shape as well as its colour telling
# them apart: held an orange triangle, damaged a violet X, not converted the select folder timelines' "not converted
# yet" circle (INK2 outline), other an aqua diamond. Marks can sit side by side anywhere, so they pass as all pairs
# with INK2 and the box gray: worst CVD dE 10.2 (aqua and the box gray, protan), normal 19.4 (the same pair). The two
# grays fail the lightness band and chroma floor, as neutrals do.
DESCRIBED = TWO_D
PROBLEM_MARKS = {"held": (ORANGE, "^", 7.0), "damaged": (VIOLET, "X", 7.0), "not converted": (INK2, "o", 7.0),
                 "other": (AQUA, "D", 5.5)}
# The not-processed timeline (0.26.0): a listed session's mark by its status, (colour, marker, size, filled), the shape
# telling them apart without colour: processed a hollow dark-green ring, uploaded but not processed a filled deep-amber
# diamond, not uploaded a filled deep-red circle. The brief's starting colours (green #1F6E3A, amber #B86E00, red
# #9B1B1B) failed the dataviz validator as all pairs (red and green: deutan dE 4.2); the red is kept and the green and
# amber moved to the nearest set that passes, in light mode on white: lightness band, chroma floor, worst CVD dE 8.1
# (amber and green, protan), worst normal-vision dE 21.4 (red and amber), contrast 5.1, 3.5 and 8.2 to 1.
LISTED_GREEN, LISTED_AMBER, LISTED_RED = "#147e55", "#c27717", "#9b1b1b"
LISTED_MARKS = {"processed": (LISTED_GREEN, "o", 7.0, False), "uploaded_not_processed": (LISTED_AMBER, "D", 6.0, True),
                "not_uploaded": (LISTED_RED, "o", 7.0, True)}
LISTED_EDGE_PT = 1.6  # the processed ring's line
# The protocol names (0.28.0, plots.draw.protocol_names). Panel A colours a name's bar by its sequence family, in the
# protocols plot's order for the modality (plots.tables.family_order: at most five families, then other): the first
# family blue, as the protocols plot's bars are, then red, green, yellow and aqua; other families the light 2D gray;
# mixed (no family with more than half) a hollow bar with an INK2 outline. Bars of any two families can be neighbours,
# so the five pass the dataviz validator as all pairs, in light mode on white: inside the lightness band, chroma
# floor, worst CVD dE 8.3 (green and red, protan), worst normal-vision dE 17.2 (aqua and green). The gray against
# each: worst CVD dE 10.2, normal 17.3. Yellow (2.05:1), aqua (2.54:1) and the gray sit below 3:1 on white: each bar has
# its label and a legend key, and tables/ holds the family of every bar. Panel B, sessions per cell, takes the blue
# ramp's steps 250, 350, 450, 550 and 700, which pass the validator as an ordinal ramp (one hue, every adjacent
# lightness gap at least 0.06, the light end 2.06:1 on white); a cell's count is in ink or white, whichever contrasts
# more (ink on the first three).
NAME_FAMILY_COLORS = (BLUE, RED, GREEN, YELLOW, AQUA)
NAME_OTHER_FAMILY, NAME_MIXED_EDGE = TWO_D, INK2
NAME_RAMP = (RAMP_250, RAMP_350, RAMP_450, "#1b64be", "#0e3d7e")
FONT = "DejaVu Sans"  # ships with matplotlib, so every machine draws the same glyphs
WIDTH_IN, DPI = 10.0, 150  # PNG files are 1,500 px wide
BAR_PX = 24  # the thickest bar, in pixels
SUBTITLE_WIDTH = 150  # characters per subtitle line


def pale(color, share=0.35):
    """A colour mixed with the surface, share of it kept (0.12.0): the timelines' cell for a 2D-only modality."""
    rgb = [int(color[k:k + 2], 16) for k in (1, 3, 5)]
    return "#" + "".join(f"{round(255 - (255 - c) * share):02x}" for c in rgb)


def cell_colors(plotted):
    """A timeline's cell colours, top to bottom, for its plotted modalities (0.16.1): MODALITY_COLORS' for each of
    the seven; the first other modality orange, and each further one the first colour, in MODALITY_COLORS' order,
    that no other cell of the timeline uses. The legend (plots.timelines.cell_keys) and the boxes both take these. A
    timeline draws seven cells only of the seven, and at most four otherwise, so a colour is always free."""
    used = {MODALITY_COLORS[m] for m in plotted if m in MODALITY_COLORS}
    free = [c for c in MODALITY_COLORS.values() if c not in used]
    found, outside = [], False
    for m in plotted:
        if m in MODALITY_COLORS:
            found.append(MODALITY_COLORS[m])
        elif not outside:
            found.append(OUTSIDE_COLOR)
            outside = True
        else:
            found.append(free.pop(0))
    return found


def rc():
    return {"font.family": [FONT], "font.sans-serif": [FONT], "font.size": 9, "text.parse_math": False,
            "axes.edgecolor": AXIS, "axes.linewidth": 0.8, "axes.labelcolor": INK2, "axes.labelsize": 9,
            "xtick.color": INK2, "ytick.color": INK2, "xtick.labelsize": 8.5, "ytick.labelsize": 8.5,
            "axes.spines.top": False, "axes.spines.right": False, "figure.facecolor": SURFACE,
            "axes.facecolor": SURFACE, "savefig.facecolor": SURFACE, "axes.grid": False, "legend.frameon": False,
            "pdf.fonttype": 42}


def context():
    import matplotlib
    return matplotlib.rc_context(rc())


def figure(height_in):
    """A Figure on an Agg canvas, WIDTH_IN wide."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    fig = Figure(figsize=(WIDTH_IN, height_in), dpi=DPI)
    FigureCanvasAgg(fig)
    return fig


def y_at(fig, inches):
    """The figure fraction at this many inches below the top."""
    return 1 - inches / fig.get_figheight()


def subtitle_lines(subtitle):
    return [part for text in subtitle.split("\n") for part in (textwrap.wrap(text, SUBTITLE_WIDTH) or [""])]


def header_height(subtitle):
    """The inches header() takes from the top."""
    return 0.42 + 0.165 * len(subtitle_lines(subtitle))


def header(fig, title, subtitle):
    """The title (13 pt bold ink) and subtitle (8.5 pt secondary ink) at the top left. Returns the inches they
    take from the top."""
    fig.text(0.012, y_at(fig, 0.12), title, ha="left", va="top", fontsize=13, color=INK, weight="bold")
    fig.text(0.012, y_at(fig, 0.42), "\n".join(subtitle_lines(subtitle)), ha="left", va="top", fontsize=8.5,
             color=INK2, linespacing=1.35)
    return header_height(subtitle)


def header_inches(subtitle, legend=False):
    """The inches header() and a legend band take, so a figure's height can be set before it is drawn."""
    return header_height(subtitle) + (0.32 if legend else 0) + 0.18


def hgrid(ax, axis="y"):
    ax.grid(True, axis=axis, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def counts(ax, axis="y"):
    """Whole-number ticks on an axis of counts."""
    from matplotlib.ticker import MaxNLocator
    (ax.yaxis if axis == "y" else ax.xaxis).set_major_locator(MaxNLocator(integer=True))


def text_width(fig, artist):
    """An artist's width as a figure fraction."""
    return artist.get_window_extent(fig.canvas.get_renderer()).width / fig.bbox.width


LEGEND_ROW_IN = 0.24  # a legend band's second line, when its keys don't fit in one (0.12.0)


def legend_band(fig, top_in, items, start=0.012, lead=None):
    """A row of keys in one band, top_in inches from the top. items: (color, label, kind), kind 'box', 'line',
    'dotted' or 'outline'. lead: bold words before the keys. Keys that would run past the figure's right edge go on a
    new line under the first key (0.12.0: six scan sets side by side). Returns the band's bottom in inches."""
    from matplotlib.lines import Line2D
    from matplotlib.patches import Rectangle
    rows = 0
    y = y_at(fig, top_in + 0.12)
    x = start
    box_w = 0.11 / WIDTH_IN
    box_h = 0.11 / fig.get_figheight()
    if lead:
        t = fig.text(x, y, lead, fontsize=8.5, color=INK, va="center", weight="bold")
        x += text_width(fig, t) + 0.012
    indent = x
    for color, label, kind in items:
        t = fig.text(x, y, label, fontsize=8.5, color=INK, va="center")
        key = box_w + 0.006 if kind in ("box", "outline") else 0.036
        if x > indent and x + key + text_width(fig, t) > 0.988:
            rows += 1
            x, y = indent, y_at(fig, top_in + 0.12 + LEGEND_ROW_IN * rows)
        t.set_position((x + key, y))
        if kind in ("box", "outline"):
            fig.patches.append(Rectangle((x, y - box_h / 2), box_w, box_h, transform=fig.transFigure,
                                         fc=color if kind == "box" else SURFACE, ec=color if kind == "outline"
                                         else color, lw=1.2 if kind == "outline" else 0, figure=fig))
            x += box_w + 0.006
        else:
            style = (0, (1.2, 1.2)) if kind == "dotted" else "-"
            width = 2.6 if kind in ("line", "dotted") and color == INK else 2.5
            fig.lines.append(Line2D([x, x + 0.03], [y, y], transform=fig.transFigure, color=color, lw=width,
                                    ls=style, figure=fig))
            x += 0.036
        x += text_width(fig, t) + 0.022
    return top_in + 0.32 + LEGEND_ROW_IN * rows


def marker_band(fig, top_in, items, lead):
    """A row of marker and line keys, top_in inches from the top (0.11.0, the measure timeline). items: (label, kind,
    matplotlib Line2D keywords), kind 'marker' or 'line'. Returns the band's bottom in inches."""
    from matplotlib.lines import Line2D
    y = y_at(fig, top_in + 0.12)
    t = fig.text(0.012, y, lead, fontsize=8.5, color=INK, va="center", weight="bold")
    x = 0.012 + text_width(fig, t) + 0.012
    for label, kind, keywords in items:
        if kind == "line":
            fig.lines.append(Line2D([x, x + 0.03], [y, y], transform=fig.transFigure, figure=fig, **keywords))
            x += 0.036
        else:
            fig.lines.append(Line2D([x + 0.007], [y], transform=fig.transFigure, figure=fig, ls="none", **keywords))
            x += 0.018
        t = fig.text(x, y, label, fontsize=8.5, color=INK, va="center")
        x += text_width(fig, t) + 0.022
    return top_in + 0.3


def bar_size(ax, fig, data_span, px=BAR_PX, horizontal=False, most=0.6):
    """A bar's thickness in data units: px pixels, at most `most` of a category step."""
    position = ax.get_position()
    pixels = (position.height * fig.get_figheight() if horizontal else position.width * WIDTH_IN) * DPI
    return min(most, px * data_span / pixels) if pixels > 0 else most


def figure_text(fig):
    """The text of every text artist of a figure (titles, tick labels, legends, annotations), after a draw."""
    from matplotlib.text import Text
    fig.canvas.draw()
    return [t.get_text() for t in fig.findobj(Text) if t.get_text()]


def save_png(fig, path):
    """A PNG with no text chunk (no Software or other metadata)."""
    fig.savefig(path, dpi=DPI, metadata={"Software": None})


def save_pdf(figures, path):
    """One PDF, a page per figure, with no creation date, so the same data gives the same bytes."""
    from matplotlib.backends.backend_pdf import PdfPages
    with PdfPages(path, metadata={"CreationDate": None}) as pdf:
        for fig in figures:
            pdf.savefig(fig)
