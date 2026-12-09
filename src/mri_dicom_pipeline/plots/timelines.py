"""cohort's subject timelines (0.10.0): one lane per subject, 30 lanes per page, in one multi-page PDF, with page 1
also as a PNG. A lane is labelled "row N", the subject's row in subjects.csv, never its ID; x is years since the
subject's first visit in scope. Called inside style.context().

A full page is PAGE_IN tall. The last page, or the only one, is only as tall as its lanes need (0.10.1): its header,
legends, lane height and x axis are those of a full page, and every page has the same width.
"""

from __future__ import annotations

from . import style
from .style import AXIS, INK, INK2, MISSING, SURFACE

LANES = 30
PAGE_IN = 11.0
LEGEND_IN = 0.84  # the legends under the header
GAP_IN = 0.1  # between the legends and the lanes
BOTTOM_IN = 0.77  # under the lanes: the x axis and its label
NOTE_IN = 0.22  # the note's baseline, above the bottom of the page
CELL_HEIGHT = 0.17  # of a lane
CELL_GAP = 0.02
CELL_WIDTH = 0.013  # of the x range
CELLS = (("filled", "selected or fallback"), ("outline", "waiting for review"),
         ("empty", "missing or not eligible"))


def page_count(plot):
    return -(-len(plot.data["lanes"]) // LANES)


def _legend(fig, top, plotted):
    from matplotlib.lines import Line2D
    keys = [(style.SLOTS[i], m, "box") for i, m in enumerate(plotted)]
    style.legend_band(fig, top, keys, lead="Cells, top to bottom:")
    fig.text(0.012, style.y_at(fig, top + 0.38), "filled = selected or fallback    outline = waiting for review    "
             "light gray = missing or not eligible    circle = not converted yet", fontsize=8, color=INK2, va="center")
    y = style.y_at(fig, top + 0.66)
    t = fig.text(0.012, y, "Lines:", fontsize=8.5, color=INK, va="center", weight="bold")
    x = 0.012 + style.text_width(fig, t) + 0.012
    for style_, color, width, text in (("-", INK, 2.6, "qualifying chain"),
                                       ((0, (1.2, 1.2)), INK, 2.6, "chain once reviews are done (up to)"),
                                       ("-", AXIS, 1.0, "follow-up")):
        fig.lines.append(Line2D([x, x + 0.03], [y, y], transform=fig.transFigure, color=color, lw=width, ls=style_,
                                figure=fig))
        label = fig.text(x + 0.036, y, text, fontsize=8, color=INK2, va="center")
        x += 0.036 + style.text_width(fig, label) + 0.025
    return top + LEGEND_IN


def page_height(subtitle, lanes):
    """A page's height in inches: PAGE_IN for a full page, else the header and legends, the lanes at a full page's
    lane height, and the x axis."""
    if lanes == LANES:
        return PAGE_IN
    above = style.header_height(subtitle) + LEGEND_IN + GAP_IN
    lane = (PAGE_IN - above - BOTTOM_IN) / (LANES + 0.2)
    return above + lane * (lanes + 0.2) + BOTTOM_IN


def page(plot, k):
    """Page k (from 0) of the timelines, as a figure."""
    from matplotlib.collections import LineCollection, PatchCollection
    from matplotlib.patches import Rectangle
    data = plot.data
    lanes = data["lanes"][k * LANES:(k + 1) * LANES]
    plotted, x_max = data["plotted"], data["x_max"]
    total, pages = len(data["lanes"]), page_count(plot)
    first, last = k * LANES + 1, k * LANES + len(lanes)
    who = f"{data['now']} subjects who qualify now" if data["now"] != 1 else "1 subject who qualifies now"
    if data["after"]:
        who += f", then {data['after']} who could after review"
    numbers = f"lanes {first}-{last} of {total}: {who}; x is years since the subject's first visit"
    if data["window"]:
        numbers += f"; {data['window']}"
    subtitle = "\n".join(data["head"] + [numbers])
    rows = len(lanes)
    fig = style.figure(page_height(subtitle, rows))
    height = fig.get_figheight()
    top = style.header(fig, f"Subject timelines: page {k + 1} of {pages}", subtitle)
    bottom = _legend(fig, top, plotted)
    fig.subplots_adjust(left=0.085, right=0.84, top=style.y_at(fig, bottom + GAP_IN), bottom=BOTTOM_IN / height)
    ax = fig.add_subplot()
    ax.set_xlim(-0.03 * x_max, x_max * 1.02)
    ax.set_ylim(0.4, rows + 0.6)
    width = CELL_WIDTH * x_max
    stack = len(plotted) * CELL_HEIGHT + (len(plotted) - 1) * CELL_GAP
    follow, after, chain, filled, outlined, empty = [], [], [], [], [], []
    circles = []
    for i, lane in enumerate(lanes):
        y = rows - i
        follow.append([(0, y), (max(lane["follow"], 0.004 * x_max), y)])
        if lane["after"]:
            after.append([(lane["after"][0], y), (lane["after"][1], y)])
        if lane["chain"]:
            chain.append([(lane["chain"][0], y), (lane["chain"][1], y)])
        for visit in lane["visits"]:
            if visit["not_ready"]:
                circles.append((visit["x"], y))
                continue
            for j, state in enumerate(visit["cells"]):
                cy = y + stack / 2 - j * (CELL_HEIGHT + CELL_GAP) - CELL_HEIGHT
                cell = (Rectangle((visit["x"] - width / 2, cy), width, CELL_HEIGHT), style.SLOTS[j])
                {"filled": filled, "outline": outlined}.get(state, empty).append(cell)
        ax.text(-0.04 * x_max, y, f"row {lane['row']}", ha="right", va="center", fontsize=8, color=INK2)
        if lane["chain"]:
            label = f"qualifies · {lane['chain'][1] - lane['chain'][0]:.1f} y"
        else:
            label = f"after review · up to {lane['after'][1] - lane['after'][0]:.1f} y"
        ax.text(x_max * 1.04, y, label, ha="left", va="center", fontsize=8, color=INK2, clip_on=False)
    ax.add_collection(LineCollection(follow, colors=AXIS, linewidths=1, zorder=1))
    ax.add_collection(LineCollection(after, colors=INK, linewidths=2.6, linestyles=[(0, (1.2, 1.2))], zorder=2))
    ax.add_collection(LineCollection(chain, colors=INK, linewidths=2.6, capstyle="round", zorder=2))
    if empty:
        ax.add_collection(PatchCollection([c for c, _ in empty], facecolors=MISSING, edgecolors=SURFACE,
                                          linewidths=1, zorder=3))
    if filled:
        ax.add_collection(PatchCollection([c for c, _ in filled], facecolors=[color for _, color in filled],
                                          edgecolors=SURFACE, linewidths=1, zorder=3))
    if outlined:
        ax.add_collection(PatchCollection([c for c, _ in outlined], facecolors=SURFACE,
                                          edgecolors=[color for _, color in outlined], linewidths=1.4, zorder=3))
    if circles:
        ax.plot([x for x, _ in circles], [y for _, y in circles], "o", ms=7, mfc=SURFACE, mec=INK2, mew=1,
                ls="none", zorder=4)
    ax.set_yticks([])
    ax.spines["left"].set_visible(False)
    ax.set_xticks(range(0, x_max + 1, 1 if x_max <= 12 else 2))
    ax.set_xlabel("years since the subject's first visit")
    style.hgrid(ax, "x")
    fig.text(0.988, NOTE_IN / height, "\"row N\" is the subject's row in subjects.csv", fontsize=8, color=INK2,
             ha="right")
    return fig


def write(plot, folder):
    """plots/timelines.pdf, every page, and plots/timelines_p1.png. Returns the number of pages."""
    pages = [page(plot, k) for k in range(page_count(plot))]
    style.save_pdf(pages, folder / "timelines.pdf")
    style.save_png(pages[0], folder / "timelines_p1.png")
    return len(pages)
