"""The subject timelines (0.10.0 in cohort; summarize's since 0.12.0): one lane per subject in scope, 30 lanes per
page, in one multi-page PDF, with page 1 also as a PNG. In plots/ a lane is labelled "row N", the subject's row in
data/subjects.csv, never its ID; x is years since the subject's first visit in scope. Called inside style.context().

Since 0.12.1 summarize draws the same pages into data/ too (ids=True): each lane is labelled with its subject ID, the
left margin grows to fit the widest ID, the same on every page, and the note names plots/timelines.pdf as the copy to
share. data/ holds the IDs already; plots/ never does.

The legend follows the data set (plot.data["kind"]): on the master data a cell is full for a 3D acquisition, pale
when the modality's acquisitions are all 2D, light gray for none; a select folder adds the outline (waiting for
review) and the circle (not converted yet). The lines (chain, chain after review, follow-up) come with criteria only,
and the chain after review on a select folder only.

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
LEFT, RIGHT = 0.085, 0.84  # the axes' edges, figure fractions: LEFT holds "row N"; data/'s copy may need more
X_FROM, X_TO, LABEL_X = -0.03, 1.02, -0.04  # the x limits and each lane label's right end, as shares of x_max
LABEL_PAD = 0.012  # the widest lane label's room from the page's left edge: the title's
FILES = ("timelines.pdf", "timelines_p1.png")
NOTES = {False: "\"row N\" is the subject's row in subjects.csv",
         True: "Lanes are labelled by subject ID; plots/timelines.pdf is the shareable copy, with row numbers"}
CELL_WORDS = {
    "master": "filled = a 3D acquisition (any, for a modality that is never 3D)    pale = 2D acquisitions only    "
              "light gray = none",
    "derivative": "filled = selected, fallback or kept    pale = selected, 2D    outline = waiting for review    "
                  "light gray = missing or not eligible    circle = not converted yet"}


def page_count(plot):
    return -(-len(plot.data["lanes"]) // LANES)


def lane_label(lane, ids):
    return lane["subject"] if ids else f"row {lane['row']}"


def label_left(plot, ids):
    """The axes' left edge, a figure fraction: LEFT, or for the subject IDs (0.12.1) enough for the widest ID among
    all the lanes, measured at the labels' 8 pt, so that every page has the same and the lanes line up across pages.
    An ID is never cut. A label's right end sits (X_FROM - LABEL_X) / (X_TO - X_FROM) of the axes' width left of
    the axes, which is where its room is found: left >= LABEL_PAD + widest + gap * (RIGHT - left)."""
    if not ids:
        return LEFT
    fig = style.figure(1.0)  # widths are figure fractions; the width is WIDTH_IN at any height
    probe = fig.text(0, 0, "", fontsize=8)
    widest = 0.0
    for text in {lane_label(lane, True) for lane in plot.data["lanes"]}:
        probe.set_text(text)
        widest = max(widest, style.text_width(fig, probe))
    gap = (X_FROM - LABEL_X) / (X_TO - X_FROM)
    return max(LEFT, (LABEL_PAD + widest + gap * RIGHT) / (1 + gap))


def _legend(fig, top, plotted, kind, criteria):
    from matplotlib.lines import Line2D
    keys = [(style.SLOTS[i], m, "box") for i, m in enumerate(plotted)]
    style.legend_band(fig, top, keys, lead="Cells, top to bottom:")
    fig.text(0.012, style.y_at(fig, top + 0.38), CELL_WORDS[kind], fontsize=8, color=INK2, va="center")
    if not criteria:
        return top + LEGEND_IN
    y = style.y_at(fig, top + 0.66)
    t = fig.text(0.012, y, "Lines:", fontsize=8.5, color=INK, va="center", weight="bold")
    x = 0.012 + style.text_width(fig, t) + 0.012
    lines = [("-", INK, 2.6, "qualifying chain")]
    if kind == "derivative":
        lines.append(((0, (1.2, 1.2)), INK, 2.6, "chain once reviews are done (up to)"))
    lines.append(("-", AXIS, 1.0, "follow-up"))
    for style_, color, width, text in lines:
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


def page(plot, k, ids=False, left=None):
    """Page k (from 0) of the timelines, as a figure: its lanes labelled "row N", or with ids their subject IDs (the
    copy in data/). left: the axes' left edge, label_left's when None."""
    from matplotlib.collections import LineCollection, PatchCollection
    from matplotlib.patches import Rectangle
    data = plot.data
    lanes = data["lanes"][k * LANES:(k + 1) * LANES]
    plotted, x_max = data["plotted"], data["x_max"]
    total, pages = len(data["lanes"]), page_count(plot)
    first, last = k * LANES + 1, k * LANES + len(lanes)
    kind, criteria = data.get("kind", "derivative"), data.get("criteria", True)
    if criteria:
        who = f"{data['now']} subjects who qualify now" if data["now"] != 1 else "1 subject who qualifies now"
        if data["after"]:
            who += f", then {data['after']} who could after review"
        if data.get("rest"):
            who += f", then {data['rest']} who {'does' if data['rest'] == 1 else 'do'} not"
    else:
        who = "every subject in scope, in subjects.csv order"
    numbers = f"lanes {first}-{last} of {total}: {who}; x is years since the subject's first visit"
    if data["window"]:
        numbers += f"; {data['window']}"
    subtitle = "\n".join(data["head"] + [numbers])
    rows = len(lanes)
    fig = style.figure(page_height(subtitle, rows))
    height = fig.get_figheight()
    top = style.header(fig, f"Subject timelines: page {k + 1} of {pages}", subtitle)
    bottom = _legend(fig, top, plotted, kind, criteria)
    left = label_left(plot, ids) if left is None else left
    fig.subplots_adjust(left=left, right=RIGHT, top=style.y_at(fig, bottom + GAP_IN), bottom=BOTTOM_IN / height)
    ax = fig.add_subplot()
    ax.set_xlim(X_FROM * x_max, x_max * X_TO)
    ax.set_ylim(0.4, rows + 0.6)
    width = CELL_WIDTH * x_max
    stack = len(plotted) * CELL_HEIGHT + (len(plotted) - 1) * CELL_GAP
    follow, after, chain, filled, outlined, empty, pale = [], [], [], [], [], [], []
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
                {"filled": filled, "outline": outlined, "pale": pale}.get(state, empty).append(cell)
        ax.text(LABEL_X * x_max, y, lane_label(lane, ids), ha="right", va="center", fontsize=8, color=INK2)
        if not criteria:
            n = sum(not visit["not_ready"] for visit in lane["visits"])
            label = f"{n} visit{'' if n == 1 else 's'} · {lane['follow']:.1f} y"
        elif lane["chain"]:
            label = f"qualifies · {lane['chain'][1] - lane['chain'][0]:.1f} y"
        elif lane["group"] == "after review":
            label = f"after review · up to {lane['after'][1] - lane['after'][0]:.1f} y"
        else:
            label = lane["group"]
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
    if pale:
        ax.add_collection(PatchCollection([c for c, _ in pale], facecolors=[style.pale(color) for _, color in pale],
                                          edgecolors=[color for _, color in pale], linewidths=1.0, zorder=3))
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
    fig.text(0.988, NOTE_IN / height, NOTES[ids], fontsize=8, color=INK2, ha="right")
    return fig


def write(plot, folder, ids=False):
    """plots/timelines.pdf, every page, and plots/timelines_p1.png; with ids (0.12.1) the same pages labelled with
    the subject IDs, for data/. Returns the number of pages."""
    left = label_left(plot, ids)
    pages = [page(plot, k, ids, left) for k in range(page_count(plot))]
    style.save_pdf(pages, folder / FILES[0])
    style.save_png(pages[0], folder / FILES[1])
    return len(pages)
