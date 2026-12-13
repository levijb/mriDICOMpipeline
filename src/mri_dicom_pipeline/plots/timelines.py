"""The subject timelines (0.10.0 in cohort; summarize's since 0.12.0): one lane per subject, 30 lanes per page, in one
multi-page PDF, with page 1 also as a PNG. In plots/ a lane is labelled "row N", the subject's row in
data/subjects.csv, never its ID; x is years since the subject's first visit in scope. Called inside style.context().

Since 0.12.1 summarize draws the same pages into data/ too (ids=True): each lane is labelled with its subject ID, the
left margin grows to fit the widest ID, the same on every page, and the note names the plots/ PDF as the copy to
share. data/ holds the IDs already; plots/ never does.

Since 0.13.0 there is a timeline per scan set too (plot.data["set"]; plots.tables.set_timelines): timelines_<key>.pdf,
whose lanes are only the subjects with at least one visit with the set, whose cells are the set's modalities, with
no chain lines and no groups, and whose lane labels at the right give the visits with the set and the span from the
first to the last. Its x axis is timelines.pdf's, so the timelines compare.

The cells (0.13.0). Every box has the same outer size on the page: a filled box has no edge, and a hollow box is
drawn inside the same outline, its line included (HOLLOW_PT). On the master data a box is filled in the modality's
colour for a 3D acquisition (any acquisition, for a modality that is never 3D) and hollow (white, with an outline in
the modality's colour) when every acquisition is 2D; a modality with none gets no box. On a select folder: filled
for a chosen or kept scan, hollow for a chosen 2D scan, gray for one waiting for review, no box when missing or not
eligible, and a circle for a visit not converted yet. Since 0.16.1 the gray box has an INK2 outline (REVIEW_EDGE),
drawn inside as the hollow box's is, so it never depends on its gray alone. The legend shows, for each modality top
to bottom, its name and its own symbols (cell_keys). The lines (chain, chain after review, follow-up) come with
criteria only, and the chain after review on a select folder only.

The colours (0.16.1): a cell takes its modality's colour (style.cell_colors, style.MODALITY_COLORS), the same in
every timeline: T1 blue, FLAIR green, T2 aqua, DWI yellow, SWI magenta, QSM violet, T1_POST red, and a modality
outside the seven orange. Until 0.16.0 a cell took its row's colour.

A full page is PAGE_IN tall. The last page, or the only one, is only as tall as its lanes need (0.10.1): its header,
legends, lane height and x axis are those of a full page, and every page has the same width. Since 0.13.0 the legends
take only the lines they need, and the axes' right edge leaves room for the widest right label (fit): the same on
every page of one PDF.

Since 0.15.0 there is also a timeline with seven modalities (plots.tables.modality_timeline):
timelines_modalities.pdf, timelines.pdf's lanes without criteria, each visit with seven cells. Two settings of a plot
make room for them, both read from plot.data and absent from every other timeline, which draws as before: its lanes a
page (lanes_per_page: 18, not LANES) and the outer size of its boxes (boxes_like: timelines.pdf's Plot, whose boxes'
width, height and gap in inches it takes, as a full page of timelines.pdf draws them).

Since 0.16.0 there is also the problem timeline (plots.tables.problem_timeline), on the master data:
timelines_problems.pdf, a lane per subject with a problem visit (summarize.health.problem_lanes), first the subjects
of subjects.csv ("row N"), then those with no described visit ("other N", their IDs in data/'s copy). Each visit has
a plain box in a neutral gray when it is described, and below it a mark per problem kind (style.PROBLEM_MARKS), so a
problem on a described visit's date leaves both visible. Its boxes take timelines.pdf's size (boxes_like), 30 lanes a
page; its x is years since the subject's first described or problem visit, with its own x_max. data["problems"] marks
it; every other timeline draws as before. Since 0.16.1 the marks of one visit sit side by side on the row of a single
mark, centred on the visit's x (_problem_marks).
"""

from __future__ import annotations

from . import style
from .style import AXIS, INK, INK2, OTHER, SURFACE
from .tables import THREE_D

LANES = 30
PAGE_IN = 11.0
LEGEND_LINE_IN = 0.24  # a line of the legends under the header: the cells' keys on one or two, then the lines'
GAP_IN = 0.1  # between the legends and the lanes
BOTTOM_IN = 0.77  # under the lanes: the x axis and its label
NOTE_IN = 0.22  # the note's baseline, above the bottom of the page
CELL_HEIGHT = 0.17  # of a lane
CELL_GAP = 0.02
CELL_WIDTH = 0.013  # of the x range
LEFT, RIGHT = 0.085, 0.84  # the axes' edges, figure fractions: LEFT holds "row N"; data/'s copy may need more, and
# RIGHT is less when the lanes' right labels need it (a scan set's)
X_FROM, X_TO, LABEL_X = -0.03, 1.02, -0.04  # the x limits and each lane label's right end, as shares of x_max
RIGHT_X = 1.04  # each lane's right label's left end, as a share of x_max
LABEL_PAD = 0.012  # the widest lane label's room from the page's left edge: the title's; and the right label's
# A select folder's box for a scan waiting for review (0.13.0). The brief named the light gray that "none" used
# (style.MISSING, #f1f1f1); at a cell's size it can't be told from the page, so it is style.OTHER's mid gray.
REVIEW = OTHER
HOLLOW_PT = 1.0  # a hollow box's outline, drawn inside the box's outer size; the review box's too (0.16.1)
REVIEW_EDGE = INK2  # the review box's outline (0.16.1): under CVD its gray comes close to T2's aqua and SWI's magenta
KEY_IN = 0.11  # a legend key's side
CELL_WORDS = {"master": {"filled": "3D", "hollow": "2D only", "never_3d": "acquired"},
              "derivative": {"filled": "selected", "hollow": "selected, 2D", "never_3d": "selected"}}
EXTRA_KEYS = (("review", REVIEW, "waiting for review"), ("circle", INK2, "not converted yet"))
# The problem timeline's legend (0.16.0): the described visit's box, then each kind's mark; not converted is the
# select folder timelines' "not converted yet" circle.
PROBLEM_WORDS = {"held": "held ZIP", "damaged": "damaged ZIP", "not converted": "not converted",
                 "other": "other problem"}
PROBLEM_KEYS = (("filled", style.DESCRIBED, "described visit"),
                *((kind if kind != "not converted" else "circle", style.PROBLEM_MARKS[kind][0], PROBLEM_WORDS[kind])
                  for kind in style.PROBLEM_MARKS))
MARK_STATES = {"held": "held", "damaged": "damaged", "other": "other"}  # legend states drawn as a kind's mark
MARK_GAP_PT = 1.0  # between one visit's problem marks, side by side (0.16.1)


def files(plot):
    """The PDF and its first page: timelines.pdf and timelines_p1.png; timelines_<key>.pdf and timelines_<key>_p1.png
    for a scan set's (0.13.0)."""
    return f"{plot.name}.pdf", f"{plot.name}_p1.png"


FILES = ("timelines.pdf", "timelines_p1.png")  # the subject timelines' files


def note(plot, ids):
    if ids:
        return f"Lanes are labelled by subject ID; plots/{files(plot)[0]} is the shareable copy, with row numbers"
    if plot.data.get("problems") and plot.data["problems"]["others"]:
        return "\"row N\" is the subject's row in subjects.csv; \"other N\" is a subject with no described visit"
    return "\"row N\" is the subject's row in subjects.csv"


def per_page(plot):
    """A plot's lanes a page: LANES, or its own setting (0.15.0: the seven-modality timeline's 18)."""
    return plot.data.get("lanes_per_page", LANES)


def page_count(plot):
    return -(-len(plot.data["lanes"]) // per_page(plot))


def lane_label(lane, ids):
    """A lane's label: its subject ID in data/'s copy, else "row N"; a problem timeline's subject with no described
    visit (0.16.0) is "other N"."""
    if ids:
        return lane["subject"]
    return f"other {lane['other']}" if lane.get("other") else f"row {lane['row']}"


def _widest(texts):
    """The widest of these texts at the lane labels' 8 pt, as a figure fraction (the width is WIDTH_IN at any
    height)."""
    fig = style.figure(1.0)
    probe = fig.text(0, 0, "", fontsize=8)
    widest = 0.0
    for text in set(texts):
        probe.set_text(text)
        widest = max(widest, style.text_width(fig, probe))
    return widest


def label_right(plot, left):
    """The axes' right edge, a figure fraction (0.13.0): RIGHT, or less when the widest of the lanes' right labels
    (a scan set's '15 visits with the set · 12.3 y') would run past the page; the same on every page. A right label
    starts (RIGHT_X - X_FROM) / (X_TO - X_FROM) of the axes' width right of its left edge."""
    widest = _widest(_right_label(plot.data, lane) for lane in plot.data["lanes"])
    share = (RIGHT_X - X_FROM) / (X_TO - X_FROM)
    return min(RIGHT, left + (1 - LABEL_PAD - widest - left) / share)


def legend_lines(plotted, kind):
    """How many lines the cells' keys take, one or two (0.13.0), measured as _cells_legend lays them out."""
    return _cells_legend(style.figure(PAGE_IN), 0, plotted, kind)


def legend_height(lines, criteria):
    """The inches of the legends under the header: the cells' keys, and with criteria a line of the lines' keys."""
    return 0.12 + LEGEND_LINE_IN * (lines - 1) + (LEGEND_LINE_IN + 0.06 if criteria else 0) + 0.18


def fit(plot, ids):
    """What every page of one PDF shares: the axes' left and right edges, the legend's height and (0.15.0) the boxes'
    size in inches when the plot takes another's (boxes_like), else None."""
    left = label_left(plot, ids)
    criteria = plot.data.get("criteria", True) and not plot.data.get("set")
    like = plot.data.get("boxes_like")
    return {"left": left, "right": label_right(plot, left),
            "legend": legend_height(legend_lines(plot.data["plotted"], plot.data.get("kind", "derivative")),
                                    criteria),
            "box": box_inches(like, ids) if like is not None else None}


def box_inches(plot, ids):
    """(width, height, gap) of a timeline's boxes, in inches, as a full page of it draws them (0.15.0): CELL_WIDTH of
    its x range, and CELL_HEIGHT and CELL_GAP of a full page's lane, the lane found from page 1's header and legends.
    The same with ids, whose left margin may be wider."""
    shared = fit(plot, ids)
    above = style.header_height(_subtitle(plot, 0)) + shared["legend"] + GAP_IN
    lane = (PAGE_IN - above - BOTTOM_IN) / (per_page(plot) + 0.2)
    width = CELL_WIDTH / (X_TO - X_FROM) * (shared["right"] - shared["left"]) * style.WIDTH_IN
    return width, CELL_HEIGHT * lane, CELL_GAP * lane


def label_left(plot, ids):
    """The axes' left edge, a figure fraction: LEFT, or for the subject IDs (0.12.1) enough for the widest ID among
    all the lanes, measured at the labels' 8 pt, so that every page has the same and the lanes line up across pages.
    An ID is never cut. A label's right end sits (X_FROM - LABEL_X) / (X_TO - X_FROM) of the axes' width left of
    the axes, which is where its room is found: left >= LABEL_PAD + widest + gap * (RIGHT - left)."""
    if not ids:
        return LEFT
    widest = _widest(lane_label(lane, True) for lane in plot.data["lanes"])
    gap = (X_FROM - LABEL_X) / (X_TO - X_FROM)
    return max(LEFT, (LABEL_PAD + widest + gap * RIGHT) / (1 + gap))


def cell_keys(plotted, kind):
    """The cells' legend (0.13.0): [(modality or None, [(state, colour, words)])], one group per plotted modality, top
    to bottom: filled and hollow for a modality that can be 3D, filled alone for one that never is; each in its
    modality's colour (0.16.1: style.cell_colors, as the boxes). A select folder ends with the review box and the
    not-converted circle, once. Nothing for no box."""
    if kind == "problems":  # 0.16.0: the problem timeline's box and marks, one group
        return [(None, list(PROBLEM_KEYS))]
    words = CELL_WORDS[kind]
    groups = []
    for m, color in zip(plotted, style.cell_colors(plotted)):
        keys = [("filled", color, words["filled"]), ("hollow", color, words["hollow"])] if m in THREE_D \
            else [("filled", color, words["never_3d"])]
        groups.append((m, keys))
    if kind == "derivative":
        groups.append((None, list(EXTRA_KEYS)))
    return groups


def _key(fig, x, y, state, color):
    """A cell's key with its left edge at x and its middle at y (figure fractions), KEY_IN on each side, outline
    included."""
    from matplotlib.lines import Line2D
    from matplotlib.patches import Rectangle
    w, h = KEY_IN / style.WIDTH_IN, KEY_IN / fig.get_figheight()
    if state in MARK_STATES:  # a problem kind's mark (0.16.0)
        color_, marker, size = style.PROBLEM_MARKS[state]
        fig.lines.append(Line2D([x + w / 2], [y], transform=fig.transFigure, ls="none", marker=marker, ms=size,
                                mfc=color_, mec=color_, mew=0.5, figure=fig))
        return
    if state == "circle":
        fig.lines.append(Line2D([x + w / 2], [y], transform=fig.transFigure, ls="none", marker="o", ms=7,
                                mfc=SURFACE, mec=color, mew=1, figure=fig))
        return
    if state in ("hollow", "review"):  # the outline's outer edge on the key's (0.16.1: the review box's too)
        dx, dy = HOLLOW_PT / 144 / style.WIDTH_IN, HOLLOW_PT / 144 / fig.get_figheight()
        face, edge = (SURFACE, color) if state == "hollow" else (color, REVIEW_EDGE)
        patch = Rectangle((x + dx, y - h / 2 + dy), w - 2 * dx, h - 2 * dy, fc=face, ec=edge, lw=HOLLOW_PT)
    else:
        patch = Rectangle((x, y - h / 2), w, h, fc=color, lw=0)
    patch.set(transform=fig.transFigure, figure=fig, joinstyle="miter")
    fig.patches.append(patch)


def _cells_legend(fig, top, plotted, kind):
    """The cells' keys under the header, top inches from the top: "Cells, top to bottom:" ("Visits:" on the problem
    timeline), then each group of cell_keys; a group that would run past the right edge starts a new line under the
    first. Returns the lines."""
    y = style.y_at(fig, top + 0.12)
    words = "Visits:" if kind == "problems" else "Cells, top to bottom:"
    lead = fig.text(0.012, y, words, fontsize=8.5, color=INK, va="center", weight="bold")
    indent = 0.012 + style.text_width(fig, lead) + 0.012
    x, line = indent, 0
    key_w = KEY_IN / style.WIDTH_IN
    for name, keys in cell_keys(plotted, kind):
        texts = []
        if name:
            texts.append(fig.text(0, 0, name, fontsize=8.5, color=INK, va="center", weight="bold"))
        texts += [fig.text(0, 0, words, fontsize=8.5, color=INK, va="center") for _, _, words in keys]
        widths = [style.text_width(fig, t) for t in texts]
        width = sum(widths) + len(keys) * (key_w + 0.005) + (len(texts) - 1) * 0.012
        if x > indent and x + width > 0.988:
            line += 1
            x, y = indent, style.y_at(fig, top + 0.12 + LEGEND_LINE_IN * line)
        k = 0
        if name:
            texts[0].set_position((x, y))
            x += widths[0] + 0.012
            k = 1
        for (state, color, _), text, w in zip(keys, texts[k:], widths[k:]):
            _key(fig, x, y, state, color)
            x += key_w + 0.005
            text.set_position((x, y))
            x += w + 0.012
        x += 0.018  # between groups
    return line + 1


def _legend(fig, top, plotted, kind, criteria):
    """The legends under the header: the cells' keys, then with criteria the lines'. Returns their bottom, in inches
    from the top."""
    from matplotlib.lines import Line2D
    lines = _cells_legend(fig, top, plotted, kind)
    if not criteria:
        return top + legend_height(lines, False)
    y = style.y_at(fig, top + 0.12 + LEGEND_LINE_IN * lines + 0.06)
    t = fig.text(0.012, y, "Lines:", fontsize=8.5, color=INK, va="center", weight="bold")
    x = 0.012 + style.text_width(fig, t) + 0.012
    keys = [("-", INK, 2.6, "qualifying chain")]
    if kind == "derivative":
        keys.append(((0, (1.2, 1.2)), INK, 2.6, "chain once reviews are done (up to)"))
    keys.append(("-", AXIS, 1.0, "follow-up"))
    for style_, color, width, text in keys:
        fig.lines.append(Line2D([x, x + 0.03], [y, y], transform=fig.transFigure, color=color, lw=width, ls=style_,
                                figure=fig))
        label = fig.text(x + 0.036, y, text, fontsize=8, color=INK2, va="center")
        x += 0.036 + style.text_width(fig, label) + 0.025
    return top + legend_height(lines, True)


def page_height(subtitle, lanes, legend, full=LANES):
    """A page's height in inches: PAGE_IN for a full page (full lanes), else the header and legends (legend inches),
    the lanes at a full page's lane height, and the x axis."""
    if lanes == full:
        return PAGE_IN
    above = style.header_height(subtitle) + legend + GAP_IN
    lane = (PAGE_IN - above - BOTTOM_IN) / (full + 0.2)
    return above + lane * (lanes + 0.2) + BOTTOM_IN


def _who(data):
    """Which subjects the lanes are, for the subtitle."""
    if data.get("problems"):
        p = data["problems"]
        who = f"the subjects with a problem visit: {p['listed']} in subjects.csv order"
        return who + (f", then {p['others']} with no described visit, by ID" if p["others"] else "")
    if data.get("set"):
        return f"the subjects with at least one visit with {data['set']} ({data['scans']}), in subjects.csv order"
    if not data.get("criteria", True):
        return "every subject in scope, in subjects.csv order"
    who = f"{data['now']} subjects who qualify now" if data["now"] != 1 else "1 subject who qualifies now"
    if data["after"]:
        who += f", then {data['after']} who could after review"
    if data.get("rest"):
        who += f", then {data['rest']} who {'does' if data['rest'] == 1 else 'do'} not"
    return who


def _right_label(data, lane):
    if data.get("problems"):  # 0.16.0: the described visits and each kind's problem visits, nonzero only
        counts = lane["counts"]
        return " · ".join(f"{counts[k]} {k}" for k in ("described", *style.PROBLEM_MARKS) if counts[k])
    if data.get("set"):  # 0.13.0: as the scan_sets plot counts them
        n = lane["set_visits"]
        return f"{n} visit{'' if n == 1 else 's'} with the set · {lane['set_span']:.1f} y"
    if not data.get("criteria", True):
        n = sum(not visit["not_ready"] for visit in lane["visits"])
        return f"{n} visit{'' if n == 1 else 's'} · {lane['follow']:.1f} y"
    if lane["chain"]:
        return f"qualifies · {lane['chain'][1] - lane['chain'][0]:.1f} y"
    if lane["group"] == "after review":
        return f"after review · up to {lane['after'][1] - lane['after'][0]:.1f} y"
    return lane["group"]


def _subtitle(plot, k):
    """Page k's subtitle: the head lines, then which lanes the page holds and who they are."""
    data = plot.data
    per, total = per_page(plot), len(data["lanes"])
    first, last = k * per + 1, k * per + len(data["lanes"][k * per:(k + 1) * per])
    numbers = f"lanes {first}-{last} of {total}: {_who(data)}; x is years since the subject's first visit"
    if data.get("problems"):
        numbers = numbers.replace("first visit", "first described or problem visit") + _problem_notes(data)
    if data["window"]:
        numbers += f"; {data['window']}"
    return "\n".join(data["head"] + [numbers])


def _problem_notes(data):
    """The problem timeline's subtitle notes (0.16.0): the problems not drawn, and with criteria how many more
    subjects could qualify."""
    p = data["problems"]
    text = ""
    if p["unplaced"]:
        text += f"; {p['unplaced']} problem{' has' if p['unplaced'] == 1 else 's have'} no subject or date and " \
                f"{'is' if p['unplaced'] == 1 else 'are'} not drawn"
    if p["more"] is not None:
        text += f"; up to {p['more']} more subject{'' if p['more'] == 1 else 's'} could qualify, if every problem " \
                "visit qualified"
    return text


def mark_edge(kind):
    """A problem kind's mark's edge width in points: the hollow circle's 1, the filled marks' 0.5."""
    return 1.0 if kind == "not converted" else 0.5


def mark_width(kind):
    """A problem kind's mark's width in points, its edge included (0.16.1): the marker's own extent at its size, so
    the diamond, whose corners reach past its size, takes its true width."""
    from matplotlib.markers import MarkerStyle
    _, marker, size = style.PROBLEM_MARKS[kind]
    shape = MarkerStyle(marker)
    return shape.get_path().transformed(shape.get_transform()).get_extents().width * size + mark_edge(kind)


def mark_offsets(kinds):
    """The x offsets in points, from the visit's x, of one visit's marks side by side (0.16.1): in kinds' order
    (style.PROBLEM_MARKS'), each MARK_GAP_PT from the one before, the row centred on the visit's x. A single mark's
    offset is 0."""
    widths = [mark_width(kind) for kind in kinds]
    left = -(sum(widths) + MARK_GAP_PT * (len(kinds) - 1)) / 2
    found = []
    for w in widths:
        found.append(left + w / 2)
        left += w + MARK_GAP_PT
    return found


def _problem_marks(ax, fig, marks, lane_in):
    """Each problem kind's marks (0.16.0): marks [(x, top of the marks, the visit's kinds in PROBLEM_MARKS' order)];
    lane_in: a lane's inches. Since 0.16.1 the marks of one visit sit side by side (mark_offsets) on the row of a
    single mark: each centred where a single mark of the visit's largest size is, so a single mark is where 0.16.0
    put it and no mark sits lower. Until 0.16.0 they were stacked downward, toward the next lane."""
    per_point = 1 / (lane_in * 72)
    position, (x0, x1) = ax.get_position(), ax.get_xlim()
    x_per_point = (x1 - x0) / (position.width * style.WIDTH_IN * 72)
    found = {}
    for x, top, kinds in marks:
        y = top - max(style.PROBLEM_MARKS[kind][2] for kind in kinds) * per_point * 0.5
        for kind, dx in zip(kinds, mark_offsets(kinds)):
            found.setdefault(kind, []).append((x + dx * x_per_point, y))
    for kind, (color, marker, size) in style.PROBLEM_MARKS.items():
        if kind not in found:
            continue
        hollow = kind == "not converted"
        ax.plot([x for x, _ in found[kind]], [y for _, y in found[kind]], marker, ms=size,
                mfc=SURFACE if hollow else color, mec=color, mew=mark_edge(kind), ls="none", zorder=4, clip_on=False,
                gid=f"problem {kind}")


def _cells(ax, fig, boxes, width, height):
    """Every box as one collection per state, none with a per-cell edge but the hollow boxes' outline, which is drawn
    inside the box (0.13.0): every box has the same outer size. boxes: {state: [(x middle, bottom, colour)]}; width
    and height: a box's, in data units."""
    from matplotlib.collections import PatchCollection
    from matplotlib.patches import Rectangle
    position = ax.get_position()
    (x0, x1), (y0, y1) = ax.get_xlim(), ax.get_ylim()
    dx = HOLLOW_PT / 2 / (position.width * style.WIDTH_IN * 72 / (x1 - x0))  # half the outline, in data units
    dy = HOLLOW_PT / 2 / (position.height * fig.get_figheight() * 72 / (y1 - y0))
    if boxes["filled"]:
        ax.add_collection(PatchCollection(
            [Rectangle((x - width / 2, y), width, height) for x, y, _ in boxes["filled"]],
            facecolors=[color for *_, color in boxes["filled"]], linewidths=0, zorder=3, gid="filled"))
    if boxes["review"]:  # 0.16.1: an REVIEW_EDGE outline, drawn inside as the hollow box's
        ax.add_collection(PatchCollection(
            [Rectangle((x - width / 2 + dx, y + dy), width - 2 * dx, height - 2 * dy) for x, y, _ in boxes["review"]],
            facecolors=REVIEW, edgecolors=REVIEW_EDGE, linewidths=HOLLOW_PT, joinstyle="miter", zorder=3,
            gid="review"))
    if boxes["hollow"]:
        ax.add_collection(PatchCollection(
            [Rectangle((x - width / 2 + dx, y + dy), width - 2 * dx, height - 2 * dy)
             for x, y, _ in boxes["hollow"]], facecolors=SURFACE, edgecolors=[color for *_, color in boxes["hollow"]],
            linewidths=HOLLOW_PT, joinstyle="miter", zorder=3, gid="hollow"))


def page(plot, k, ids=False, shared=None):
    """Page k (from 0) of the timelines, as a figure: its lanes labelled "row N", or with ids their subject IDs (the
    copy in data/). shared: what every page shares (fit), found when None."""
    from matplotlib.collections import LineCollection
    data = plot.data
    per = per_page(plot)
    lanes = data["lanes"][k * per:(k + 1) * per]
    plotted, x_max = data["plotted"], data["x_max"]
    pages = page_count(plot)
    kind, criteria = data.get("kind", "derivative"), data.get("criteria", True) and not data.get("set")
    subtitle = _subtitle(plot, k)
    rows = len(lanes)
    shared = shared or fit(plot, ids)
    fig = style.figure(page_height(subtitle, rows, shared["legend"], per))
    height = fig.get_figheight()
    top = style.header(fig, f"{plot.title}: page {k + 1} of {pages}", subtitle)
    bottom = _legend(fig, top, plotted, kind, criteria)
    fig.subplots_adjust(left=shared["left"], right=shared["right"], top=style.y_at(fig, bottom + GAP_IN),
                        bottom=BOTTOM_IN / height)
    ax = fig.add_subplot()
    ax.set_xlim(X_FROM * x_max, x_max * X_TO)
    ax.set_ylim(0.4, rows + 0.6)
    if shared.get("box") is None:
        width, cell, gap = CELL_WIDTH * x_max, CELL_HEIGHT, CELL_GAP
    else:  # another timeline's boxes, in inches (0.15.0), in this page's data units
        position, (x0, x1) = ax.get_position(), ax.get_xlim()
        lane_in = position.height * height / (rows + 0.2)
        box_w, box_h, box_gap = shared["box"]
        width, cell, gap = box_w / (position.width * style.WIDTH_IN) * (x1 - x0), box_h / lane_in, box_gap / lane_in
    stack = len(plotted) * cell + (len(plotted) - 1) * gap
    colors = style.cell_colors(plotted)  # 0.16.1: by modality, as the legend's (cell_keys)
    follow, after, chain, circles = [], [], [], []
    boxes = {"filled": [], "hollow": [], "review": []}
    problems, marks = data.get("problems"), []
    for i, lane in enumerate(lanes):
        y = rows - i
        follow.append([(0, y), (max(lane["follow"], 0.004 * x_max), y)])
        if lane["after"]:
            after.append([(lane["after"][0], y), (lane["after"][1], y)])
        if lane["chain"]:
            chain.append([(lane["chain"][0], y), (lane["chain"][1], y)])
        for visit in lane["visits"]:
            if problems is not None:  # 0.16.0: the box above the lane's line, the marks below it
                if visit["described"]:
                    boxes["filled"].append((visit["x"], y + gap / 2, style.DESCRIBED))
                if visit["problems"]:
                    marks.append((visit["x"], y - gap / 2, visit["problems"]))
                continue
            if visit["not_ready"]:
                circles.append((visit["x"], y))
                continue
            for j, state in enumerate(visit["cells"]):
                if state in boxes:  # "none": no box
                    cy = y + stack / 2 - j * (cell + gap) - cell
                    boxes[state].append((visit["x"], cy, colors[j]))
        ax.text(LABEL_X * x_max, y, lane_label(lane, ids), ha="right", va="center", fontsize=8, color=INK2)
        ax.text(x_max * RIGHT_X, y, _right_label(data, lane), ha="left", va="center", fontsize=8, color=INK2,
                clip_on=False)
    ax.add_collection(LineCollection(follow, colors=AXIS, linewidths=1, zorder=1))
    if after:
        ax.add_collection(LineCollection(after, colors=INK, linewidths=2.6, linestyles=[(0, (1.2, 1.2))], zorder=2))
    if chain:
        ax.add_collection(LineCollection(chain, colors=INK, linewidths=2.6, capstyle="round", zorder=2))
    _cells(ax, fig, boxes, width, cell)
    if marks:
        _problem_marks(ax, fig, marks, ax.get_position().height * height / (rows + 0.2))
    if circles:
        ax.plot([x for x, _ in circles], [y for _, y in circles], "o", ms=7, mfc=SURFACE, mec=INK2, mew=1,
                ls="none", zorder=4)
    ax.set_yticks([])
    ax.spines["left"].set_visible(False)
    ax.set_xticks(range(0, x_max + 1, 1 if x_max <= 12 else 2))
    ax.set_xlabel("years since the subject's first described or problem visit" if problems is not None
                  else "years since the subject's first visit")
    style.hgrid(ax, "x")
    fig.text(0.988, NOTE_IN / height, note(plot, ids), fontsize=8, color=INK2, ha="right")
    return fig


def write(plot, folder, ids=False):
    """<name>.pdf, every page, and <name>_p1.png (files) in folder: plots/, or with ids (0.12.1) the same pages
    labelled with the subject IDs, for data/. Returns the number of pages."""
    shared = fit(plot, ids)
    pages = [page(plot, k, ids, shared) for k in range(page_count(plot))]
    pdf, png = files(plot)
    style.save_pdf(pages, folder / pdf)
    style.save_png(pages[0], folder / png)
    return len(pages)
