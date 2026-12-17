"""The measure timeline (0.11.0, summarize --measure): one row per described subject, with its MRI visits and its
tests at their calendar dates. It shows subject IDs and dates, so summarize draws it beside the timelines labelled by
subject ID: into plots/ since 0.17.0 (summarize.measure.timeline_plot), never into plots/deidentified/, and into data/
until 0.16.1. measure_subjects.csv in data/ has its rows in its order, in its row column (summarize.measure.timeline
builds its lanes). Since 0.12.1 each row is labelled
with its subject ID, no longer "row N", and the left margin grows to fit the widest ID, the same on every page, while
the right margin keeps its place. Up to ROWS rows a page, one PNG per page and one PDF of every page; the last page,
or the only one, is only as tall as its rows. Called inside style.context(); matplotlib is imported inside the
functions only.

Since 0.12.0 the scan sets (seven since 0.15.0) don't nest: subjects are grouped by the first set they qualify with in
measure.group_order, a visit's circle is the first set in that order it has, and each row's label names the other
sets the subject also qualifies with. The legend shows only the marks that can appear (measure.lead_sets).

Since 0.15.0 a row's label of other sets can name five ("+T2 +SWI +DWI +QSM +T1_POST"), wider than the room left of
the groups' brackets: the axes' right edge then moves left as far as the widest label needs (label_right), the same on
every page, and the brackets and the groups' names keep their place on the page. With no label that wide, the page is
0.14.0's.

Since 0.16.1 a group's name never runs off the page: when --measure-sets leaves out both 3D T1 and 3D T1 + FLAIR, a
group is named after an added set ("3D T1 + FLAIR + T1_POST, 37 subjects"), wider than the room right of the brackets.
When the widest group name of the whole timeline would end past the page's right edge, the brackets and the groups'
names move left until it ends at 1 - LABEL_PAD (group_overflow), and the axes' right edge with them; the labels of
other sets keep their rule against the moved brackets. Every page shares these places. With no group name past the
page, every place is 0.16.0's: the default sets' "3D T1 + FLAIR, 130 subjects" ends inside the page, a little past
1 - LABEL_PAD, and keeps its place.

0.24.0: its words say session for visit (one subject's scans on one date), and its subtitle starts with summarize's
head lines (data["head"]: the Included line, then on a select folder its Select line), as every plot's does.

0.26.0: directly after the Included line, what the whole timeline holds (data["holds"], plots.tables.measure_holds):
its subjects, its MRI sessions drawn and its tests.
"""

from __future__ import annotations

from collections import Counter
from datetime import date
import math

from . import style
from .style import INK, INK2, SURFACE
from ..describe import join_words
from .tables import MEASURE_SET_NAMES, MEASURE_SIDE_WORDS, with_holds

ROWS = 150
LANE_IN = 0.15  # a row's height
LEGEND_IN = 0.6  # the two legend bands
YEARS_IN = 0.42  # the year labels above the rows
BOTTOM_IN = 0.62
MRI_DY, TEST_DY = 0.2, -0.22  # within a row: MRI visits above its middle, tests below, so both show when close
OTHER_MRI = "#8c8c8c"
LEFT, RIGHT = 0.07, 0.69  # the axes' edges, figure fractions; LEFT grows for a long subject ID (0.12.1)
LABEL_PT, TICK_PAD = 7, 6  # the rows' labels: their size, and their gap from the axes, in points
LABEL_PAD = 0.012  # the widest row label's room from the page's left edge: the title's
# Right of the rows, as shares of the axes' width at LEFT: each row's other sets, and each group's bracket and name.
EXTRAS_AT, BRACKET_AT, GROUP_AT = 1.006, 1.21, 1.222
EXTRAS_PAD = 0.012  # the least room between the widest label of other sets and the brackets, a figure fraction
NOTE = "Rows are labelled by subject ID, in the order of measure_subjects.csv"
YEARS_EVERY = 18  # the most years an axis spans with every year labelled; past it, every second year (0.11.0)


def page_count(rows):
    return -(-rows // ROWS)


def year_x(day):
    """A day number as calendar years: 2016.0 is 1 January 2016."""
    d = date.fromordinal(day)
    start = date(d.year, 1, 1).toordinal()
    return d.year + (day - start) / (date(d.year + 1, 1, 1).toordinal() - start)


def year_ticks(first, last, years):
    """The years labelled on a calendar axis, from first to last (0.17.0, the measure timeline's rule of 0.11.0):
    every year when the axis spans YEARS_EVERY years or fewer, else every second year from first. years: what the
    axis spans. The measure timeline counts the years it labels; the timelines of plots/, whose axis runs from 1 January
    to 1 January, count the years between (2005 to 2023 is 18 years, 19 labels)."""
    step = 1 if years <= YEARS_EVERY else 2
    return [y for y in range(first, last + 1) if (y - first) % step == 0]


def year_label(value, _):
    """A calendar axis's tick label: 2016, never 2016.0."""
    return str(int(round(value)))


def marks(sets):
    """The Line2D keywords of every mark: a circle per scan set in its colour, a hollow grey circle for a visit with
    a T1 or a FLAIR but no given set, an open diamond per test and a filled one for a paired test."""
    found = {key: dict(marker="o", ms=4.8, mfc=style.SET_COLORS[MEASURE_SET_NAMES[key]], mec=SURFACE, mew=0.5)
             for key in sets}
    found.update(other=dict(marker="o", ms=3.6, mfc="none", mec=OTHER_MRI, mew=0.8),
                 test=dict(marker="D", ms=3.7, mfc="none", mec=INK, mew=0.8),
                 paired=dict(marker="D", ms=4.3, mfc=INK, mec=INK, mew=0.6))
    return found


def group_label(group, size):
    """A group's label in the right margin, on one line so a group of one row keeps it within its row."""
    return f"{MEASURE_SET_NAMES[group] if group else 'no set'}, {size} subject{'' if size == 1 else 's'}"


def _rows_words(first, last, total):
    return f" Row {first} of {total}." if first == last else f" Rows {first}-{last} of {total}."


def _range(lanes):
    days = [d for lane in lanes for d, icon in lane["visits"] if icon] + [d for lane in lanes for d, _ in lane["tests"]]
    lo, hi = year_x(min(days)), year_x(max(days))
    pad = max(0.015 * (hi - lo), 0.05)
    lo, hi = lo - pad, hi + pad
    if math.ceil(lo) > math.floor(hi):  # within one calendar year: start at its 1 January, so a year is labelled
        lo = math.floor(lo)
    return lo, hi


def label_left(lanes):
    """The axes' left edge, a figure fraction: LEFT, or more when the widest subject ID among all the rows needs it
    (0.12.1), measured at the labels' LABEL_PT; the same on every page. An ID is never cut."""
    fig = style.figure(1.0)  # widths are figure fractions; the width is WIDTH_IN at any height
    probe = fig.text(0, 0, "", fontsize=LABEL_PT)
    widest = 0.0
    for text in {lane["subject"] for lane in lanes}:
        probe.set_text(text)
        widest = max(widest, style.text_width(fig, probe))
    return max(LEFT, LABEL_PAD + widest + TICK_PAD / 72 / style.WIDTH_IN)


def margin_at(at, left, right=RIGHT, shift=0.0):
    """A place right of the rows, given as a share of the axes' width at LEFT, as a share of the axes' width from left
    to right: the right margin keeps its place on the page when a long ID widens the left one, or (0.15.0) a long
    label of other sets moves the right edge. shift (0.16.1): a figure fraction the place moves left by
    (group_overflow); the right edge is then less than RIGHT."""
    if right == RIGHT:
        return at if left == LEFT else (LEFT + at * (RIGHT - LEFT) - left) / (RIGHT - left)
    return (LEFT + at * (RIGHT - LEFT) - shift - left) / (right - left)


def extras_text(lane):
    """A row's label of the other sets it qualifies with: '+T2 +SWI', or '' for none."""
    return " ".join(f"+{m}" for m in lane.get("extras") or ())


def group_overflow(lanes):
    """How far the brackets, the groups' names and the axes' right edge move left, as a figure fraction (0.16.1):
    when the widest group name of the whole timeline, measured at its 8.5 pt with the names at GROUP_AT, would end
    past the page's right edge, as far as it then ends past 1 - LABEL_PAD; else 0.0, so a name that ends inside the
    page (the default sets' "3D T1 + FLAIR, 130 subjects", a little past 1 - LABEL_PAD) keeps 0.16.0's places."""
    sizes = Counter(lane["group"] for lane in lanes)
    fig = style.figure(1.0)
    probe = fig.text(0, 0, "", fontsize=8.5)
    widest = 0.0
    for group, size in sizes.items():
        probe.set_text(group_label(group, size))
        widest = max(widest, style.text_width(fig, probe))
    end = LEFT + GROUP_AT * (RIGHT - LEFT) + widest
    return end - (1 - LABEL_PAD) if end > 1 else 0.0


def label_right(lanes):
    """The axes' right edge, a figure fraction (0.15.0): RIGHT, or less when the widest label of other sets among all
    the rows, measured at its 6.5 pt, would come within EXTRAS_PAD of the groups' brackets; the same on every page. The
    label starts (EXTRAS_AT - 1) of the axes' width at RIGHT right of the axes. Since 0.16.1 the smaller of RIGHT and
    that limit moves left by group_overflow, with the brackets."""
    fig = style.figure(1.0)
    probe = fig.text(0, 0, "", fontsize=6.5)
    widest = 0.0
    for text in {extras_text(lane) for lane in lanes} - {""}:
        probe.set_text(text)
        widest = max(widest, style.text_width(fig, probe))
    shift = group_overflow(lanes)
    bracket = LEFT + BRACKET_AT * (RIGHT - LEFT) - shift
    return min(RIGHT - shift, bracket - EXTRAS_PAD - widest - (EXTRAS_AT - 1) * (RIGHT - LEFT))


def page(data, k, left=None, right=None, shift=None):
    """Page k (from 0) of the timeline, as a figure. Each series of marks is labelled with its key and each pair
    collection 'pair <set>', so what is drawn can be counted back. left and right: the axes' edges, label_left's and
    label_right's when None; shift: how far the brackets and the groups' names move left (0.16.1), group_overflow's
    when None."""
    from matplotlib.collections import LineCollection
    from matplotlib.transforms import blended_transform_factory
    every, sets, name = data["lanes"], data["sets"], data["name"]
    lanes = every[k * ROWS:(k + 1) * ROWS]
    n, total, pages = len(lanes), len(every), page_count(len(every))
    leads = data.get("leads", sets)
    groups = [g for g in [*sets, None] if any(lane["group"] == g for lane in every)]
    sizes = {g: sum(lane["group"] == g for lane in every) for g in groups}
    hidden = sum(icon is None for lane in every for _, icon in lane["visits"])
    who = ", ".join(f"{sizes[g]} with {MEASURE_SET_NAMES[g] if g else 'no set'}" for g in groups)
    order = ", then ".join(MEASURE_SET_NAMES[key] for key in leads)
    extras = [key for key in sets if key not in leads]
    text = (f"{total} subjects, grouped by the first scan set they qualify with at {data['main']} days, in the "
            f"order {order}: {who}."
            + (f" A row's label names the other sets it also qualifies with "
               f"({join_words(['+' + MEASURE_SET_NAMES[key].rsplit(' + ', 1)[-1] for key in extras])})."
               if extras else "")
            + f" For a qualifying subject, a line joins its earlier and later session with its group's scans, and "
            f"the filled diamond is the test paired with the later session (within {data['main']} days, "
            f"{MEASURE_SIDE_WORDS[data['side']]}). Rows by group, then first MRI session. {hidden} "
            f"session{'' if hidden == 1 else 's'} with neither T1 nor FLAIR {'is' if hidden == 1 else 'are'} not "
            "drawn." + (_rows_words(k * ROWS + 1, k * ROWS + n, total) if pages > 1 else ""))
    # 0.24.0: the Included line first; 0.26.0: then what the whole timeline holds (data["holds"])
    subtitle = "\n".join([*with_holds(data.get("head", ()), data.get("holds", "")), text])
    title = f"{name}: MRI sessions and tests, one row per subject" + (f": page {k + 1} of {pages}" if pages > 1
                                                                      else "")
    top_in = style.header_height(subtitle)
    axes_top = top_in + LEGEND_IN + YEARS_IN
    fig = style.figure(axes_top + LANE_IN * (n + 0.4) + BOTTOM_IN)
    height = fig.get_figheight()
    style.header(fig, title, subtitle)
    mark = marks(sets)
    band = style.marker_band(fig, top_in, [(MEASURE_SET_NAMES[key], "marker", mark[key]) for key in leads]
                             + [("T1 or FLAIR, no set", "marker", mark["other"])], "MRI sessions:")
    style.marker_band(fig, band, [("test", "marker", mark["test"]), ("paired with the later session", "marker",
                                                                     mark["paired"])]
                      + [(f"pair, {MEASURE_SET_NAMES[key]}", "line",
                          dict(color=style.SET_COLORS[MEASURE_SET_NAMES[key]], lw=1.2)) for key in leads],
                      f"{name}:")
    left = label_left(every) if left is None else left
    right = label_right(every) if right is None else right
    shift = group_overflow(every) if shift is None else shift
    fig.subplots_adjust(left=left, right=right, top=style.y_at(fig, axes_top), bottom=BOTTOM_IN / height)
    ax = fig.add_subplot()
    lo, hi = _range(every)
    ax.set_xlim(lo, hi)
    ax.set_ylim(0.3, n + 0.7)
    points = {key: ([], []) for key in mark}
    margin = blended_transform_factory(ax.transAxes, ax.transData)
    bracket_x, group_x = (margin_at(at, left, right, shift) for at in (BRACKET_AT, GROUP_AT))
    # The labels of other sets follow the axes' right edge; the brackets and the groups' names stay put, or move left
    # by shift (0.16.1).
    extras_x = margin_at(EXTRAS_AT, left) if right == RIGHT else 1 + (EXTRAS_AT - 1) * (RIGHT - LEFT) / (right - left)
    pairs = {key: [] for key in sets}
    for i, lane in enumerate(lanes):
        y = n - i
        if i % 2:
            ax.axhspan(y - 0.5, y + 0.5, color="#f6f6f6", lw=0, zorder=0)
        for day, icon in lane["visits"]:
            if icon:
                points[icon][0].append(year_x(day))
                points[icon][1].append(y + MRI_DY)
        for day, is_paired in lane["tests"]:
            key = "paired" if is_paired else "test"
            points[key][0].append(year_x(day))
            points[key][1].append(y + TEST_DY)
        if lane["pair"]:
            earlier, later = lane["pair"]
            pairs[lane["group"]].append([(year_x(earlier), y + MRI_DY), (year_x(later), y + MRI_DY)])
        if lane.get("extras"):
            ax.text(extras_x, y, extras_text(lane), va="center", ha="left", fontsize=6.5, color=INK2,
                    transform=margin, clip_on=False)
    for key in sets:
        ax.add_collection(LineCollection(pairs[key], colors=style.SET_COLORS[MEASURE_SET_NAMES[key]], linewidths=1.2,
                                         zorder=2, label=f"pair {key}"))
    for z, key in enumerate(["other", *sets, "test", "paired"]):
        xs, ys = points[key]
        ax.plot(xs, ys, ls="none", clip_on=False, zorder=3 + z, label=key, **mark[key])
    # Each group's part of the page: a separator above it, and its name and size in the right margin.
    start = 0
    while start < n:
        g = lanes[start]["group"]
        end = start
        while end < n and lanes[end]["group"] == g:
            end += 1
        upper, lower = n - start + 0.5, n - end + 0.5
        if start:
            ax.axhline(upper, color=INK2, lw=0.7, zorder=8)
        # Right of the rows' labels (0.12.0: up to four sets, "+T2 +SWI +DWI +QSM"; 0.15.0: five, label_right).
        ax.plot([bracket_x, bracket_x], [upper - 0.15, lower + 0.15], color=INK2, lw=0.8, transform=margin,
                clip_on=False)
        ax.text(group_x, (upper + lower) / 2, group_label(g, sizes[g]), va="center", ha="left", fontsize=8.5,
                color=INK, transform=margin)
        start = end
    ax.set_yticks([n - i for i in range(n)], [lane["subject"] for lane in lanes], fontsize=LABEL_PT, color=INK2)
    ax.tick_params(axis="y", length=0, pad=TICK_PAD)
    ax.spines["left"].set_visible(False)
    first, last = math.ceil(lo), math.floor(hi)
    ax.set_xticks(year_ticks(first, last, last - first + 1))
    ax.xaxis.set_major_formatter(year_label)
    ax.tick_params(axis="x", top=True, labeltop=True)
    ax.spines["top"].set_visible(True)
    style.hgrid(ax, "x")
    fig.text(0.988, 0.2 / height, NOTE, fontsize=8, color=INK2, ha="right")
    return fig


def write(data, folder):
    """measure_timeline.pdf, every page, and measure_timeline_p<k>.png for each page. Returns the number of pages."""
    left, right, shift = label_left(data["lanes"]), label_right(data["lanes"]), group_overflow(data["lanes"])
    pages = [page(data, k, left, right, shift) for k in range(page_count(len(data["lanes"])))]
    style.save_pdf(pages, folder / "measure_timeline.pdf")
    for k, fig in enumerate(pages, 1):
        style.save_png(fig, folder / f"measure_timeline_p{k}.png")
    return len(pages)
