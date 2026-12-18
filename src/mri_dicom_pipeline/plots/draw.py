"""One draw function per plot kind (0.10.0). Each reads only its plot's table rows (tables.py), so the table in
tables/ is what is drawn. Called inside style.context(); matplotlib is imported through style only.

Since 0.24.0 a figure with two or more data panels draws each panel's letter (plot.data["letters"], tables.letters)
in bold before the panel's title, in the title's size and colour (panel_title, and status_bars' own titles), so the
subtitle can name a panel by its letter. Every letter is a text artist with gid "letter". Since 0.26.0 the title
starts four spaces further right (letter_gap), the letter where it was.
"""

from __future__ import annotations

import math
import textwrap

from ..describe import QUALITY_BINS, share_text
from . import style
from .style import AXIS, BLUE, INK, INK2, ORANGE, OTHER, RAMP_250, RAMP_650, SURFACE, TWO_D
from .tables import COMBINATION_PARTS

LEFT, RIGHT = 0.08, 0.97


def _numbers(rows, key):
    return [r[key] for r in rows]


def _in_order(names):
    """Distinct names in first-seen order."""
    return list(dict.fromkeys(names))


def _start(plot, area_in, legend=False, bottom_in=0.5):
    """(figure, inches below the top where the plot area starts): the header, then room for area_in inches."""
    height = style.header_inches(plot.subtitle, legend) + area_in + bottom_in
    fig = style.figure(height)
    top = style.header(fig, plot.title, plot.subtitle)
    return fig, top


def _year_ticks(ax, years, every=None):
    if not years:
        return
    if every is None:
        first, last = years[0], years[-1]
        ticks = sorted({first, last, (first + last) // 2}) if last - first >= 4 else years
    else:
        ticks = [y for y in years if (y - years[0]) % every == 0]
    ax.set_xticks(ticks, [str(y) for y in ticks])


def sparse_ticks(ax, labels, fontsize=8.5):
    """Bin labels every 2 (0.12.0), the first and always the last; the one before the last is dropped when the last
    takes the next slot, so two labels never sit in neighbouring bins at the end."""
    n = len(labels)
    shown = {k for k in range(0, n, 2)} | {n - 1}
    if n >= 2 and (n - 2) in shown:
        shown.discard(n - 2)
    ax.set_xticks(range(n), [b if k in shown else "" for k, b in enumerate(labels)], fontsize=fontsize)


def upper_year(label):
    """A first-to-last bin's drawn label (0.13.0): its upper year, so '1-2 y' reads '2 y' and '<1 y' '1 y'; '1 session'
    and '10+ y' stay. The tables keep the bin names."""
    if label.startswith("<"):
        return label[1:]
    _, dash, high = label.partition("-")
    return high if dash else label


FOLLOW_TITLE = "years from first to last session"  # the first-to-last panels' title (0.13.0; 0.24.0: "years between
# first and last visit" until 0.23.0, shorter for the letters, in the subtitles' words)
LETTER_GAP_PT = 4.0  # between a panel's letter and its title (0.24.0); since 0.26.0 the least gap
TITLE_SPACES = 4  # 0.26.0: the title moves this many spaces further right, the letter keeping its place
TITLE_EDGE_PX = 6  # 0.26.0: the least room between a moved title's end and the figure's right edge, in pixels


def spaces_inches(fig, fontsize, n=None):
    """The width of n spaces (TITLE_SPACES when None) in the titles' font at fontsize, in inches (0.26.0): 'x', the
    spaces and 'x', less 'xx'."""
    n = TITLE_SPACES if n is None else n
    return _text_inches(fig, "x" + " " * n + "x", fontsize)[0] - _text_inches(fig, "xx", fontsize)[0]


def letter_gap(fig, letter, title, fontsize, left_in, right_in=None):
    """The gap between a panel's letter and its title, in points (0.26.0): LETTER_GAP_PT and the width of TITLE_SPACES
    spaces; less of the spaces' width where the title, its letter at left_in inches from the figure's left edge, would
    end past right_in, and never less than LETTER_GAP_PT. right_in: TITLE_EDGE_PX inside the figure's right edge, or a
    panel's right edge for a title wrapped to its panel (grouped_steps). 0.24.0 and 0.24.1: LETTER_GAP_PT alone. A
    title of several lines ends at its widest."""
    extra = spaces_inches(fig, fontsize)
    end = left_in + _text_inches(fig, letter, fontsize, "bold")[0] + LETTER_GAP_PT / 72 + extra + \
        _text_inches(fig, title, fontsize)[0]
    over = end - (style.WIDTH_IN - TITLE_EDGE_PX / style.DPI if right_in is None else right_in)
    return LETTER_GAP_PT + max(0.0, extra - max(0.0, over)) * 72


def letter_inches(fig, letter, fontsize, gap_pt=LETTER_GAP_PT):
    """The room a panel's letter takes before its title, in inches: the bold letter and the gap (letter_gap)."""
    return _text_inches(fig, letter, fontsize, "bold")[0] + gap_pt / 72


def panel_title(ax, title, letter="", fontsize=9.5, right_in=None):
    """A panel's title at its top left, in ink (ax.set_title, loc left). With a letter (0.24.0) the title moves right
    by letter_inches, and the bold letter, in the title's size and colour, ends the gap before it, its top on the
    title's top: on the title's first line, at the panel's left edge, wherever matplotlib puts the title. 0.26.0: the
    gap is letter_gap's, four spaces wider than 0.24.0's LETTER_GAP_PT, so the title moves right and the letter stays
    where it was; right_in: letter_gap's."""
    t = ax.set_title(title, fontsize=fontsize, color=INK, loc="left")
    if letter:
        box = ax.get_position()
        gap = letter_gap(ax.figure, letter, title, fontsize, box.x0 * style.WIDTH_IN, right_in)
        t.set_x(letter_inches(ax.figure, letter, fontsize, gap) / (box.width * style.WIDTH_IN))
        ax.annotate(letter, xy=(0, 1), xycoords=t, xytext=(-gap, 0), textcoords="offset points",
                    ha="right", va="top", fontsize=fontsize, color=INK, weight="bold", gid="letter")
    return t


COMBINATION_COLORS = dict(zip(COMBINATION_PARTS, (RAMP_650, RAMP_250, TWO_D)))
COMBINATION_TEXT = dict(zip(COMBINATION_PARTS, (SURFACE, INK, INK)))


def stacked_bars(plot):
    """modality_combinations (0.12.0): one column per scan set's modalities, stacked by part, all 3D at the bottom,
    each part's count inside it when it fits and the column's total above it."""
    rows = plot.rows
    bars = _in_order(r["combination"] for r in rows)
    fig, top = _start(plot, 3.0, legend=True, bottom_in=0.62)
    band = style.legend_band(fig, top, [(COMBINATION_COLORS[p], p, "box") for p in COMBINATION_PARTS])
    height = fig.get_figheight()
    fig.subplots_adjust(left=LEFT, right=RIGHT, top=style.y_at(fig, band + 0.3), bottom=0.62 / height)
    ax = fig.add_subplot()
    ax.set_xlim(-0.6, len(bars) - 0.4)
    totals = {b: sum(r["sessions"] for r in rows if r["combination"] == b) for b in bars}
    most = max(totals.values()) or 1
    ax.set_ylim(0, most * 1.15)
    width = style.bar_size(ax, fig, len(bars) + 0.2, px=56)  # wide enough for a 4-digit count inside a part
    px_per_visit = ax.get_position().height * height * style.DPI / (most * 1.15)
    bottom = dict.fromkeys(bars, 0)
    for part in COMBINATION_PARTS:
        here = [r for r in rows if r["part"] == part]
        xs = [bars.index(r["combination"]) for r in here]
        ax.bar(xs, _numbers(here, "sessions"), bottom=[bottom[r["combination"]] for r in here], width=width,
               color=COMBINATION_COLORS[part], edgecolor=SURFACE, linewidth=1)
        for x, r in zip(xs, here):
            if r["sessions"] and r["sessions"] * px_per_visit >= 15:
                ax.text(x, bottom[r["combination"]] + r["sessions"] / 2, str(r["sessions"]), ha="center",
                        va="center", fontsize=7.5, color=COMBINATION_TEXT[part])
            bottom[r["combination"]] += r["sessions"]
    for x, b in enumerate(bars):
        ax.annotate(str(totals[b]), (x, totals[b]), xytext=(0, 3), textcoords="offset points", ha="center",
                    va="bottom", fontsize=8.5, color=INK)
    ax.set_xticks(range(len(bars)), [b.replace(" + FLAIR + ", " + FLAIR\n+ ") for b in bars], fontsize=8.5,
                  color=INK)
    ax.tick_params(axis="x", length=0)
    ax.set_ylabel("sessions")
    style.hgrid(ax)
    style.counts(ax)
    return fig


def quality(plot):
    """A 100% bar per modality, split by quality bin, with the number of sessions at the right."""
    modalities = _in_order(r["modality"] for r in plot.rows)
    fig, top = _start(plot, 0.5 * len(modalities) + 0.3, legend=True, bottom_in=0.45)
    band = style.legend_band(fig, top, [(style.QUALITY_COLORS[b], b, "box") for b in QUALITY_BINS])
    height = fig.get_figheight()
    # 0.24.0: room at the right for the totals' heading, "sessions" (it was "visits"): right was RIGHT - 0.03
    fig.subplots_adjust(left=LEFT, right=RIGHT - 0.045, top=style.y_at(fig, band + 0.05), bottom=0.45 / height)
    ax = fig.add_subplot()
    ax.set_xlim(0, 100)
    ax.set_ylim(-0.6, len(modalities) - 0.4)
    size = style.bar_size(ax, fig, len(modalities) + 0.2, horizontal=True)
    for i, m in enumerate(modalities):
        y = len(modalities) - 1 - i
        rows = [r for r in plot.rows if r["modality"] == m]
        left, total = 0.0, sum(_numbers(rows, "sessions"))
        for r in rows:
            if r["percent"]:
                ax.barh(y, r["percent"], left=left, height=size, color=style.QUALITY_COLORS[r["bin"]],
                        edgecolor=SURFACE, linewidth=1)
                if r["percent"] >= 7:
                    ax.text(left + 1, y, share_text(r["sessions"], total, r["percent"]), va="center", fontsize=8,
                            color=style.QUALITY_TEXT[r["bin"]])
            left += r["percent"]
        ax.text(101.5, y, str(total), va="center", fontsize=8, color=INK2, clip_on=False)
    ax.text(101.5, len(modalities) - 0.45, "sessions", va="bottom", fontsize=8, color=INK2, clip_on=False)
    ax.set_yticks(range(len(modalities)), modalities[::-1], fontsize=9, color=INK)
    ax.tick_params(axis="y", length=0)
    ax.set_xticks([0, 25, 50, 75, 100], ["0%", "25%", "50%", "75%", "100%"])
    ax.spines["left"].set_visible(False)
    return fig


SHARE_PAD, SHARE_EDGE_PX = 1.5, 6  # protocols: a share's text after its bar's tip, in percent; its least room to the
# figure's right edge, in pixels (0.24.1)


def share_limit(fig, ax, percent, text):
    """The x limit a protocols panel needs for a share's text, at percent + SHARE_PAD, to end SHARE_EDGE_PX inside the
    figure's right edge (0.24.1); 100 or less when it fits on the 0 to 100 axis."""
    box = ax.get_position()
    room = style.WIDTH_IN - SHARE_EDGE_PX / style.DPI - _text_inches(fig, text, 8)[0] - box.x0 * style.WIDTH_IN
    return (percent + SHARE_PAD) * box.width * style.WIDTH_IN / room if room > 0 else 100.0


def protocols(plot):
    """One panel per modality: a horizontal bar per family, its share at the tip; with two or more, each panel's
    letter before its title (0.24.0). The x axes run from 0 to 100, every panel's the same; since 0.24.1 past 100,
    every panel's equally, only when a share would end past the figure's right edge (share_limit: one modality with
    one family at 100% drew "100%" past it until 0.24.0)."""
    modalities = _in_order(r["modality"] for r in plot.rows)
    columns = min(len(modalities), 3)
    lines = math.ceil(len(modalities) / columns)
    most = max(sum(r["modality"] == m for r in plot.rows) for m in modalities)
    panel = 0.3 * most + 0.35
    fig, top = _start(plot, panel * lines + 0.35 * (lines - 1) + 0.22, bottom_in=0.3)
    height = fig.get_figheight()
    grid = fig.add_gridspec(lines, columns, left=0.13, right=0.96, top=style.y_at(fig, top + 0.42),
                            bottom=0.3 / height, wspace=0.75, hspace=0.6)
    axes = [fig.add_subplot(grid[i // columns, i % columns]) for i in range(len(modalities))]
    shares = {}
    for m in modalities:
        rows = [r for r in plot.rows if r["modality"] == m]
        units = sum(_numbers(rows, "units"))  # the top families and other: every unit of the modality
        shares[m] = [(r, share_text(r["units"], units, r["percent"])) for r in rows]
    x_max = max([100.0] + [share_limit(fig, ax, r["percent"], text) for ax, m in zip(axes, modalities)
                           for r, text in shares[m]])
    for ax, m in zip(axes, modalities):
        rows = [r for r, _ in shares[m]]
        ys = list(range(len(rows)))[::-1]
        ax.set_ylim(-0.6, most - 0.4)
        ax.set_xlim(0, x_max)
        ax.barh([y + most - len(rows) for y in ys], _numbers(rows, "percent"),
                height=style.bar_size(ax, fig, most + 0.2, horizontal=True), color=BLUE)
        for y, (r, text) in zip(ys, shares[m]):
            ax.text(r["percent"] + SHARE_PAD, y + most - len(rows), text, va="center", fontsize=8, color=INK)
        ax.set_yticks([y + most - len(rows) for y in ys], _numbers(rows, "family"), fontsize=8, color=INK)
        ax.tick_params(axis="y", length=0)
        ax.set_xticks([])
        ax.spines["bottom"].set_visible(False)
        ax.spines["left"].set_color(AXIS)
        panel_title(ax, f"{m}, {sum(_numbers(rows, 'units'))}", plot.data.get("letters", {}).get(m, ""))
    return fig


def stacked_years(plot):
    """Stacked columns per year, one segment per scanner, with a legend band."""
    names = _in_order(r["scanner"] for r in plot.rows)
    colors = {name: OTHER if name == "other" else style.SLOTS[i] for i, name in enumerate(names)}
    all_years = _in_order(r["year"] for r in plot.rows)
    fig, top = _start(plot, 2.8, legend=True, bottom_in=0.45)
    band = style.legend_band(fig, top, [(colors[n], n, "box") for n in names])
    height = fig.get_figheight()
    fig.subplots_adjust(left=LEFT, right=RIGHT, top=style.y_at(fig, band + 0.05), bottom=0.45 / height)
    ax = fig.add_subplot()
    ax.set_xlim(all_years[0] - 0.7, all_years[-1] + 0.7)
    width = style.bar_size(ax, fig, len(all_years) + 0.4)
    bottom = {y: 0 for y in all_years}
    for name in names:
        rows = [r for r in plot.rows if r["scanner"] == name]
        ax.bar(_numbers(rows, "year"), _numbers(rows, "sessions"), bottom=[bottom[r["year"]] for r in rows],
               width=width, color=colors[name], edgecolor=SURFACE, linewidth=1)
        for r in rows:
            bottom[r["year"]] += r["sessions"]
    _year_ticks(ax, all_years, every=1 if len(all_years) <= 16 else 2)
    ax.set_ylabel("sessions")
    style.hgrid(ax)
    style.counts(ax)
    return fig


TICK_ROOM_PX = 6  # the least room between two neighbouring bin labels when every bin is labelled (0.26.0)


def bin_ticks(ax, fig, labels, fontsize=8.5):
    """A label on every bin when the widest label and TICK_ROOM_PX fit in a bin's width; else sparse_ticks' every
    second bin (0.26.0)."""
    per_bin = ax.get_position().width * style.WIDTH_IN * style.DPI / (len(labels) + 0.2)
    widest = max(_text_inches(fig, label, fontsize)[0] for label in labels) * style.DPI
    if widest + TICK_ROOM_PX <= per_bin:
        ax.set_xticks(range(len(labels)), labels, fontsize=fontsize)
    else:
        sparse_ticks(ax, labels, fontsize)


def _columns(ax, fig, rows):
    """One panel's columns (two_panels, at_least_bars): a blue column per row, its count on top."""
    xs = list(range(len(rows)))
    counts = _numbers(rows, "subjects")
    ax.set_xlim(-0.6, len(rows) - 0.4)
    ax.bar(xs, counts, width=style.bar_size(ax, fig, len(rows) + 0.2), color=BLUE)
    for x, c in zip(xs, counts):
        ax.annotate(str(c), (x, c), xytext=(0, 3), textcoords="offset points", ha="center", va="bottom",
                    fontsize=7.5, color=INK)
    ax.set_ylim(0, max(counts) * 1.18 if max(counts) else 1)
    ax.set_ylabel("subjects")
    style.hgrid(ax)
    style.counts(ax)


FOLLOW_PANEL_IN, FOLLOW_GAP_IN = 2.2, 0.75  # sessions_follow_up's panels, stacked, and the room between them (0.26.0)


def two_panels(plot):
    """sessions_follow_up: two column charts, the count on each column; each panel's letter before its title (0.24.0).
    Since 0.26.0 they are stacked, A above B, each the full width, with 20 and 22 bins: every bin is labelled when
    the labels fit (bin_ticks; panel A's do), else every second (panel B's "1 session" is wider than a bin). Side by
    side until 0.24.1."""
    panels = _in_order(r["panel"] for r in plot.rows)
    fig, top = _start(plot, FOLLOW_PANEL_IN * len(panels) + FOLLOW_GAP_IN * (len(panels) - 1), bottom_in=0.5)
    height = fig.get_figheight()
    grid = fig.add_gridspec(len(panels), 1, left=LEFT, right=RIGHT, top=style.y_at(fig, top + 0.45),
                            bottom=0.5 / height, hspace=FOLLOW_GAP_IN / FOLLOW_PANEL_IN)
    titles = {"sessions each": "sessions per subject", "first to last": FOLLOW_TITLE}
    for i, name in enumerate(panels):
        ax = fig.add_subplot(grid[i, 0])
        rows = [r for r in plot.rows if r["panel"] == name]
        _columns(ax, fig, rows)
        bins = _numbers(rows, "bin")
        bin_ticks(ax, fig, [upper_year(b) for b in bins] if name == "first to last" else bins)
        panel_title(ax, titles.get(name, name), plot.data.get("letters", {}).get(name, ""))
    return fig


def at_least_bars(plot):
    """sessions_at_least (0.26.0): one column per bin (1+ to 20+), the subjects with at least that many sessions, the
    count on each; one panel, so no letter and no panel title."""
    fig, top = _start(plot, 2.6, bottom_in=0.5)
    height = fig.get_figheight()
    fig.subplots_adjust(left=LEFT, right=RIGHT, top=style.y_at(fig, top + 0.3), bottom=0.5 / height)
    ax = fig.add_subplot()
    _columns(ax, fig, plot.rows)
    bin_ticks(ax, fig, _numbers(plot.rows, "bin"))
    ax.tick_params(axis="x", length=0)
    ax.set_xlabel("sessions, at least")
    return fig


SET_ROW_IN = 1.45  # a scan set's row in set_rows


def set_rows(plot):
    """scan_sets (0.12.0): across the top, one column per scan set, its subjects; then a row per set, in its colour:
    its subjects by sessions with the set, and by first to last session with it. No panel has more than one column a
    bin, and each column has its count. Since 0.15.0 the top's set names break after "+ FLAIR", so seven fit. Since
    0.24.0 each panel's letter before its title: A the top, then each row left and right."""
    from matplotlib.ticker import MaxNLocator
    rows = plot.rows
    sets = _in_order(r["set"] for r in rows)
    each_bins = _in_order(r["bin"] for r in rows if r["panel"] == "sessions each")
    letters = plot.data.get("letters", {})
    span_bins = _in_order(r["bin"] for r in rows if r["panel"] == "first to last")
    fig, top = _start(plot, 1.9 + SET_ROW_IN * len(sets), bottom_in=0.5)
    height = fig.get_figheight()
    grid = fig.add_gridspec(1 + len(sets), 2, height_ratios=[1.45] + [1.0] * len(sets),
                            width_ratios=[len(each_bins) + 0.4, len(span_bins) + 0.4], left=LEFT, right=RIGHT,
                            top=style.y_at(fig, top + 0.3), bottom=0.5 / height, wspace=0.12, hspace=0.95)
    ax = fig.add_subplot(grid[0, :])
    totals = [next(r["subjects"] for r in rows if r["set"] == name and r["panel"] == "subjects") for name in sets]
    ax.set_xlim(-0.6, len(sets) - 0.4)
    ax.bar(range(len(sets)), totals, width=style.bar_size(ax, fig, len(sets) + 0.2),
           color=[style.SET_COLORS[name] for name in sets])
    for x, n in enumerate(totals):
        ax.annotate(str(n), (x, n), xytext=(0, 3), textcoords="offset points", ha="center", va="bottom", fontsize=8.5,
                    color=INK)
    # Seven names side by side (0.15.0) are wider than their columns: each breaks after "+ FLAIR", as
    # modality_combinations' do.
    ax.set_xticks(range(len(sets)), [name.replace(" + FLAIR + ", " + FLAIR\n+ ") for name in sets], fontsize=8.5,
                  color=INK)
    ax.tick_params(axis="x", length=0)
    ax.set_ylim(0, max(totals) * 1.2 if max(totals) else 1)
    panel_title(ax, "Subjects with at least one session with the set", letters.get("subjects", ""))
    ax.set_ylabel("subjects")
    style.hgrid(ax)
    style.counts(ax)
    for i, name in enumerate(sets):
        for j, (panel, bins, words) in enumerate((("sessions each", each_bins, "sessions with the set, per subject"),
                                                   ("first to last", span_bins, f"{FOLLOW_TITLE} with the set"))):
            ax = fig.add_subplot(grid[1 + i, j])
            here = [r for r in rows if r["set"] == name and r["panel"] == panel]
            counts = _numbers(here, "subjects")
            ax.set_xlim(-0.6, len(bins) - 0.4)
            ax.bar(range(len(bins)), counts, width=style.bar_size(ax, fig, len(bins) + 0.2),
                   color=style.SET_COLORS[name])
            for x, c in enumerate(counts):
                ax.annotate(str(c), (x, c), xytext=(0, 2), textcoords="offset points", ha="center", va="bottom",
                            fontsize=7, color=INK)
            sparse_ticks(ax, [upper_year(b) for b in bins] if panel == "first to last" else bins, fontsize=8)
            ax.set_ylim(0, max(counts) * 1.3 if max(counts) else 1)
            panel_title(ax, f"{name}: {words}", letters.get((name, panel), ""), fontsize=9)
            if j == 0:
                ax.set_ylabel("subjects")
            style.hgrid(ax)
            ax.yaxis.set_major_locator(MaxNLocator(nbins=3, integer=True))  # a short row: at most 3 ticks
    return fig


def step_text(label, width):
    """A bar label in lines of about width characters, broken between words only: before 'within' and after
    '2 sessions' first, and never inside a word. Joining the lines with a space gives the label back."""
    if len(label) <= width:
        return label
    if " within " in label:
        head, tail = label.split(" within ", 1)
        rest = f"within {tail}" if len(tail) + 7 <= width else f"within\n{tail}"
        return f"{step_text(head, width)}\n{rest}"
    if label.startswith("2 sessions "):
        return "2 sessions\n" + step_text(label[len("2 sessions "):], width)
    return "\n".join(textwrap.wrap(label, width, break_long_words=False, break_on_hyphens=False)) or label


def _text_inches(fig, text, fontsize, weight="normal"):
    """A text's width and height in inches, measured on the figure's renderer (the text is removed again)."""
    t = fig.text(0, 0, text, fontsize=fontsize, weight=weight)
    box = t.get_window_extent(fig.canvas.get_renderer())
    t.remove()
    return box.width / fig.dpi, box.height / fig.dpi


def _fit_words(fig, text, width_in, fontsize):
    """A text in lines broken between words, each no wider than width_in unless one word is."""
    lines = []
    for word in text.split():
        if lines and _text_inches(fig, f"{lines[-1]} {word}", fontsize)[0] <= width_in:
            lines[-1] += f" {word}"
        else:
            lines.append(word)
    return "\n".join(lines)


def _panel_widths(ratios, left, right, wspace):
    """The panels' widths in inches, as a one-row GridSpec lays them out."""
    cell = (right - left) * style.WIDTH_IN / (len(ratios) + wspace * (len(ratios) - 1))
    return [r * cell * len(ratios) / sum(ratios) for r in ratios]


COUNT_PT, LABEL_ROOM_PX = 7.5, 4  # count labels; the least space between two of them
WORD_ROOM_IN = 0.05  # the least space between two bin labels' longest words, grouped_steps (0.24.0)


def _word_ratios(fig, ratios, bins, right, wspace, rounds=4):
    """grouped_steps' width ratios (0.24.0): ratios as given, but a panel whose bins are narrower than the longest word
    of their labels at 8 pt, and WORD_ROOM_IN, gets a larger ratio, a few rounds, as the others then shrink. A bin's
    width is its panel's over its bins and 0.2 (the axis's range). ratios are returned unchanged when every word
    fits."""
    longest = [max(_text_inches(fig, word, 8)[0] for b in found for word in str(b).split()) + WORD_ROOM_IN
               for found in bins]
    for _ in range(rounds):
        widths = _panel_widths(ratios, LEFT, right, wspace)
        need = [max(1.0, word * (len(found) + 0.2) / width) for word, found, width in zip(longest, bins, widths)]
        if all(n == 1.0 for n in need):
            break
        ratios = [r * n for r, n in zip(ratios, need)]
    return ratios


def grouped_steps(plot):
    """Panels of grouped columns (0.11.0, summarize --measure): in every bin of a panel one column per set, side by
    side, with its count, zeros included. plot.data names the panel and bin columns and gives the panel titles, the
    marked bins (shaded, labelled 'main', in bold) and whether the panels share the y axis; a panel is as wide as
    its bins. The legend band names each set in its colour (style.SET_COLORS).

    No text overlaps another: the tick labels and panel titles wrap between words to their room, and the counts stand
    on end, all of them, when the widest is wider than the space between two neighbouring columns, with the y axis
    raised so they stay inside it. Since 0.24.0 a figure of two or more panels (measure_pairs) has each panel's letter
    before its title, whose room is less by the letter's; and a panel whose bins are narrower than the longest word of
    their labels ("sessions", in the funnel's "1+ sessions w/ scan set") is widened until each bin holds it
    (_word_ratios); with every word fitting, the panels are as wide as before. Since 0.26.0 a title moves right by as
    much of letter_gap's four spaces as its panel holds, its lines kept: a title that fills its panel (the span
    panel's "Years apart, at 365 d" in the narrowest) keeps 0.24.0's gap."""
    d = plot.data
    groups = _in_order(r["set"] for r in plot.rows)
    panels = _in_order(r[d["panel"]] for r in plot.rows)
    bins_of = {p: _in_order(r[d["bin"]] for r in plot.rows if r[d["panel"]] == p) for p in panels}
    share = d["share_y"]
    right, wspace = 0.985, 0.06 if share else 0.18
    sizes = style.figure(1.0)  # measures texts before the figure's height is known
    ratios = _word_ratios(sizes, [len(bins_of[p]) + 0.4 for p in panels], [bins_of[p] for p in panels], right, wspace)
    widths = dict(zip(panels, _panel_widths(ratios, LEFT, right, wspace)))
    ticks = {p: [step_text(b, max(6, int(widths[p] / (len(bins_of[p]) + 0.2) / 0.068))) for b in bins_of[p]]
             for p in panels}
    lines = max(text.count("\n") + 1 for p in panels for text in ticks[p])
    bottom_in = max(0.62, 0.24 + 0.135 * lines)
    letters = d.get("letters", {})
    room = {p: widths[p] - (letter_inches(sizes, letters[p], 9.5) if letters.get(p) else 0) for p in panels}
    titles = {p: _fit_words(sizes, d["titles"].get(p, str(p)), room[p], 9.5) for p in panels}
    extra = 0.17 * max(text.count("\n") for text in titles.values())  # a second title line
    label_w = max(_text_inches(sizes, str(n), COUNT_PT)[0] for n in set(_numbers(plot.rows, "subjects"))) * style.DPI
    label_h = _text_inches(sizes, "0", COUNT_PT)[1] * style.DPI
    given_h = _text_inches(sizes, "given", COUNT_PT)[1] * style.DPI
    fig, top = _start(plot, 2.8 + extra, legend=True, bottom_in=bottom_in)
    band = style.legend_band(fig, top, [(style.SET_COLORS[g], g, "box") for g in groups],
                             lead="Scans at both sessions:")
    height = fig.get_figheight()
    grid = fig.add_gridspec(1, len(panels), width_ratios=ratios, left=LEFT, right=right,
                            top=style.y_at(fig, band + 0.4 + extra), bottom=bottom_in / height, wspace=wspace)
    layout, first = {}, None
    for i, name in enumerate(panels):
        ax = fig.add_subplot(grid[0, i], sharey=first if share else None)
        first = first or ax
        bins = bins_of[name]
        ax.set_xlim(-0.6, len(bins) - 0.4)
        pixels = ax.get_position().width * style.WIDTH_IN * style.DPI
        per_pixel = (len(bins) + 0.2) / pixels if pixels > 0 else 0.01
        width = style.bar_size(ax, fig, len(bins) + 0.2, most=0.8 / len(groups))
        step = min(max(width * 4 / 3, 26 * per_pixel), 0.92 / len(groups))  # room for 3-digit counts side by side
        apart = min(step, 1 - (len(groups) - 1) * step) if len(groups) > 1 else 1.0  # neighbouring columns
        layout[name] = (ax, step, min(width, step * 0.86), apart / per_pixel)
    upright = label_w + LABEL_ROOM_PX > min(gap for *_, gap in layout.values())
    rise = (label_w if upright else label_h) + 2.5 / 72 * style.DPI + 4  # a count above its column, and its offset
    overall = max(_numbers(plot.rows, "subjects"))
    tops = {}
    for name, (ax, *_) in layout.items():
        most = overall if share else max(r["subjects"] for r in plot.rows if r[d["panel"]] == name)
        room = ax.get_position().height * height * style.DPI
        marked = any(d["marked"].values()) if share else bool(d["marked"].get(name))
        need = rise + (given_h + 6 if marked else 0)
        tops[name] = max(most * 1.2, most / max(1 - need / room, 0.2)) if most else 1
    if share:
        tops = dict.fromkeys(tops, max(tops.values()))
    for i, name in enumerate(panels):
        ax, step, width, _ = layout[name]
        here = [r for r in plot.rows if r[d["panel"]] == name]
        bins = bins_of[name]
        top_y = tops[name]
        ax.set_ylim(0, top_y)
        for b in d["marked"].get(name, ()):
            k = bins.index(b)
            ax.axvspan(k - 0.46, k + 0.46, color="#f1f1f1", lw=0, zorder=0, gid="marked")
            ax.text(k, top_y * 0.985, "main", ha="center", va="top", fontsize=COUNT_PT, color=INK2)
        for k, g in enumerate(groups):
            rows = [r for r in here if r["set"] == g]
            xs = [bins.index(r[d["bin"]]) + (k - (len(groups) - 1) / 2) * step for r in rows]
            counts = _numbers(rows, "subjects")
            ax.bar(xs, counts, width=width, color=style.SET_COLORS[g], zorder=2)
            for x, c in zip(xs, counts):
                ax.annotate(str(c), (x, c), xytext=(0, 2.5), textcoords="offset points", ha="center", va="bottom",
                            fontsize=COUNT_PT, color=INK, rotation=90 if upright else 0)
        ax.set_xticks(range(len(bins)), ticks[name], fontsize=8)
        for b in d["marked"].get(name, ()):
            ax.get_xticklabels()[bins.index(b)].set_fontweight("bold")
        ax.tick_params(axis="x", length=0)
        # 0.26.0: the title wraps as 0.24.0's did, and moves right by as much of the four spaces as its panel holds
        panel_title(ax, titles[name], letters.get(name, ""), right_in=ax.get_position().x1 * style.WIDTH_IN)
        if i == 0:
            ax.set_ylabel("subjects")
        elif share:
            ax.tick_params(axis="y", labelleft=False, length=0)
        style.hgrid(ax)
        style.counts(ax)
    return fig


def gaps(plot):
    """A histogram of gaps in 1-month bins, drawn on an axis in years (0.12.0): ticks at whole years, the bins past
    10 years folded into one marked 10+ (0.24.1: the whole-year ticks stop before it, at 9); with a window row, the
    window shaded and the share inside it."""
    bins = [r for r in plot.rows if r["kind"] == "bin"]
    window = next((r for r in plot.rows if r["kind"] == "window"), None)
    fig, top = _start(plot, 2.6, bottom_in=0.5)
    height = fig.get_figheight()
    fig.subplots_adjust(left=LEFT, right=RIGHT, top=style.y_at(fig, top + 0.3), bottom=0.5 / height)
    ax = fig.add_subplot()
    end = (bins[-1]["from_months"] + 1) / 12
    ax.set_xlim(0, end)
    if window:
        lo = window["from_days"] / 365.25
        hi = window["to_days"] / 365.25 if window["to_days"] != "" else end
        ax.axvspan(lo, min(hi, end), color=BLUE, alpha=0.10, lw=0, gid="window")
    ax.bar([(r["from_months"] + 0.5) / 12 for r in bins], _numbers(bins, "gaps"), width=0.8 / 12, color=BLUE)
    top_count = max(_numbers(bins, "gaps")) or 1
    ax.set_ylim(0, top_count * 1.15)
    if window:
        share = share_text(window["inside"], window["total"])
        ax.text(min(hi, end - 0.5 / 12), top_count * 1.1, f"  window: {share} of the gaps", ha="left", va="top",
                fontsize=8.5, color=INK, clip_on=False)
    folded = bins[-1]["to_months"] == ""
    # 0.24.1: with the folded bin, no whole-year tick at or past its start, so its "10+" stands alone (the "10" tick at
    # its left edge, 0.04 y from "10+", drew "1010+" until 0.24.0)
    ticks = list(range(0, math.ceil(bins[-1]["from_months"] / 12 - 1e-9))) if folded else \
        list(range(0, int(end + 1e-9) + 1))
    labels = [str(t) for t in ticks]
    if folded:
        ticks.append(end - 0.5 / 12)
        labels.append(f"{bins[-1]['from_months'] // 12}+")
    ax.set_xticks(ticks, labels)
    ax.set_xlabel("years")
    ax.set_ylabel("gaps")
    style.hgrid(ax)
    style.counts(ax)
    return fig


# ---- what holds data back, and what select did (0.16.0) ------------------------------------------------------------

STATUS_PANELS = ("uploads", "zips")  # 0.24.0: the uploads were "sessions"
STATUS_TITLES = {"uploads": "Uploads not in the summary", "zips": "ZIPs not prepared"}
STATUS_EMPTY = {"uploads": "every upload is in the summary", "zips": "no ZIP is held"}
STATUS_LEADS = {"uploads": "Who acts next:", "zips": "Where each waits:"}
STATUS_UNITS = {"uploads": "uploads", "zips": "ZIPs"}
LABEL_CHARS = 36  # a bar label's line, in characters, before it wraps between words
PANEL_GAP = 0.03  # between a panel's labels and the figure's middle or edge, figure fraction


def _wrapped(label):
    return "\n".join(textwrap.wrap(label, LABEL_CHARS, break_long_words=False)) or label


def _widest_label(fig, labels, fontsize=8.5):
    """The widest of these (wrapped) labels, as a figure fraction."""
    return max((_text_inches(fig, text, fontsize)[0] / style.WIDTH_IN for text in labels), default=0.0)


def _ordered_bars(totals, order, other):
    """The bars with a count, largest first, ties in the table's order, other last."""
    shown = [k for k in order if totals.get(k)]
    return sorted(shown, key=lambda k: (k == other, -totals[k], order.index(k)))


def status_bars(plot):
    """pipeline_status (0.16.0): two panels of horizontal bars. Left (A since 0.24.0), the uploads not in the summary
    by cause, each bar in the colour of who acts next; right (B), the ZIPs not prepared by category, each bar split by
    the folder it waits in. Only the bars with a count, largest first (other last), a count at each bar's end; an empty
    panel says so in words. Each panel has its legend above it, and is as tall as its bars, at the same pitch, from the
    same top. The panels' titles are figure texts, each after its bold letter."""
    d = plot.data
    folders = [name for name, _ in d["folders"]]
    folder_words = dict(d["folders"])
    uploads = [r for r in plot.rows if r["panel"] == "uploads"]
    zips = [r for r in plot.rows if r["panel"] == "zips"]
    causes = _in_order(r["cause"] for r in uploads)
    categories = _in_order(r["cause"] for r in zips)
    totals = {"uploads": {r["cause"]: r["count"] for r in uploads},
              "zips": {c: sum(r["count"] for r in zips if r["cause"] == c) for c in categories}}
    bars = {"uploads": _ordered_bars(totals["uploads"], causes, None),
            "zips": _ordered_bars(totals["zips"], categories, d["other"])}
    lines = {p: [_wrapped(b) for b in bars[p]] for p in STATUS_PANELS}
    rows = {p: max(len(bars[p]), 1) for p in STATUS_PANELS}
    rows_in = max(0.3, 0.13 * max((text.count("\n") + 1 for p in lines for text in lines[p]), default=1) + 0.1)
    starts = {"uploads": 0.012, "zips": 0.5 + PANEL_GAP / 2}
    acts = {r["cause"]: r["acts"] for r in uploads}
    keys = {"uploads": [(color, who, "box") for who, color in style.WHO_COLORS.items()],
            "zips": [(style.FOLDER_COLORS[f], folder_words[f], "box") for f in folders]}
    probe = style.figure(1.0)  # the legends' lines depend on the width only
    extra = max(style.legend_band(probe, 0, keys[p], start=starts[p], lead=STATUS_LEADS[p]) for p in STATUS_PANELS) \
        - 0.32
    fig, top = _start(plot, rows_in * (max(rows.values()) + 0.2) + 0.42 + extra, legend=True, bottom_in=0.55)
    height = fig.get_figheight()
    band = max(style.legend_band(fig, top, keys[p], start=starts[p], lead=STATUS_LEADS[p]) for p in STATUS_PANELS)
    letters = d.get("letters", {})
    for p in STATUS_PANELS:
        x, y = starts[p], style.y_at(fig, band + 0.08)
        if letters.get(p):  # 0.26.0: letter_gap's room, four spaces wider than 0.24.0's
            fig.text(x, y, letters[p], fontsize=9.5, color=INK, va="top", weight="bold", gid="letter")
            gap = letter_gap(fig, letters[p], STATUS_TITLES[p], 9.5, x * style.WIDTH_IN)
            x += letter_inches(fig, letters[p], 9.5, gap) / style.WIDTH_IN
        fig.text(x, y, STATUS_TITLES[p], fontsize=9.5, color=INK, va="top")
    ends = {"uploads": 0.5 - PANEL_GAP / 2, "zips": 0.975}
    for p in STATUS_PANELS:
        left = starts[p] + _widest_label(fig, lines[p]) + 0.012
        n = rows[p]
        tall = rows_in * (n + 0.2)
        ax = fig.add_axes([left, 1 - (band + 0.42 + tall) / height, max(ends[p] - left, 0.05), tall / height])
        ax.set_ylim(-0.6, n - 0.4)
        if not bars[p]:
            ax.text(0.5, 0.5, STATUS_EMPTY[p], transform=ax.transAxes, ha="center", va="center", fontsize=9,
                    color=INK2)
            ax.set_xticks([])
            ax.set_yticks([])
            ax.spines["left"].set_visible(False)
            ax.spines["bottom"].set_visible(False)
            continue
        ys = [n - 1 - k for k in range(len(bars[p]))]
        size = style.bar_size(ax, fig, n + 0.2, horizontal=True)
        most = max(totals[p][b] for b in bars[p])
        ax.set_xlim(0, most * 1.15)
        if p == "uploads":
            ax.barh(ys, [totals[p][b] for b in bars[p]], height=size,
                    color=[style.WHO_COLORS[acts[b]] for b in bars[p]])
        else:
            left_at = dict.fromkeys(bars[p], 0)
            for f in folders:
                counts = [next(r["count"] for r in zips if r["cause"] == b and r["folder"] == f) for b in bars[p]]
                ax.barh(ys, counts, left=[left_at[b] for b in bars[p]], height=size, color=style.FOLDER_COLORS[f],
                        edgecolor=SURFACE, linewidth=1)
                for b, c in zip(bars[p], counts):
                    left_at[b] += c
        for y, b in zip(ys, bars[p]):
            ax.annotate(str(totals[p][b]), (totals[p][b], y), xytext=(4, 0), textcoords="offset points",
                        va="center", fontsize=8.5, color=INK)
        ax.set_yticks(ys, lines[p], fontsize=8.5, color=INK)
        ax.tick_params(axis="y", length=0)
        ax.set_xlabel(STATUS_UNITS[p])
        style.hgrid(ax, "x")
        style.counts(ax, "x")
    return fig


GAP_EXTRA_STEP = 0.5  # the room between the gap bins and the right panel's two bars past them, in bars
BIN_CHARS = (7, 8)  # a label's line, in characters: a gap bin's, and a bar's past them


def gap_bins(plot):
    """date_gaps (0.16.0): two panels of columns over the same gap bins. Left (A since 0.24.0): each bin's column split
    into the prepared uploads (the ZIP-name date kept) at the bottom and the held ZIPs above; right (B): the unlisted
    holds, then two columns for a subject not in the reference CSV and one with no dates listed. Each column's count on
    top, each part's inside it when it fits; a legend above each panel; each panel's letter before its title."""
    d = plot.data
    prepared, held = d["parts"]
    left = [r for r in plot.rows if r["panel"] == "left"]
    right = [r for r in plot.rows if r["panel"] == "right"]
    bins = _in_order(r["bin"] for r in left)
    extra = [b for b in _in_order(r["bin"] for r in right) if b not in bins]
    fig, top = _start(plot, 2.7, legend=True, bottom_in=0.8)
    height = fig.get_figheight()
    xs_right = list(range(len(bins))) + [len(bins) + GAP_EXTRA_STEP + k for k in range(len(extra))]
    ratios = [len(bins) + 0.2, xs_right[-1] + 1.2]
    grid = fig.add_gridspec(1, 2, width_ratios=ratios, left=LEFT, right=RIGHT, top=style.y_at(fig, top + 0.32 + 0.3),
                            bottom=0.8 / height, wspace=0.12)
    axes = [fig.add_subplot(grid[0, 0]), fig.add_subplot(grid[0, 1])]
    style.legend_band(fig, top, [(style.GAP_COLORS[prepared], "prepared, ZIP-name date kept", "box"),
                                 (style.GAP_COLORS[held], "held: too far apart", "box")], start=0.012)
    style.legend_band(fig, top, [(style.GAP_COLORS[held], "held: not in the reference CSV", "box")],
                      start=axes[1].get_position().x0)
    columns = {"left": [(x, [r for r in left if r["bin"] == b]) for x, b in enumerate(bins)],
               "right": [(x, [r for r in right if r["bin"] == b]) for x, b in zip(xs_right, bins + extra)]}
    for ax, panel in zip(axes, ("left", "right")):
        cols = columns[panel]
        totals = [sum(r["count"] for r in parts) for _, parts in cols]
        most = max(totals) or 1
        ax.set_xlim(-0.6, cols[-1][0] + 0.6)
        ax.set_ylim(0, most * 1.2)
        px_per = ax.get_position().height * height * style.DPI / (most * 1.2)
        width = style.bar_size(ax, fig, cols[-1][0] + 1.2)
        for x, parts in cols:
            bottom = 0
            for r in sorted(parts, key=lambda r: d["parts"].index(r["part"])):
                if r["count"]:
                    ax.bar(x, r["count"], bottom=bottom, width=width, color=style.GAP_COLORS[r["part"]],
                           edgecolor=SURFACE, linewidth=1)
                    if panel == "left" and r["count"] * px_per >= 15 and len(parts) > 1 and \
                            all(p["count"] for p in parts):
                        ax.text(x, bottom + r["count"] / 2, str(r["count"]), ha="center", va="center", fontsize=7.5,
                                color=SURFACE if r["part"] == prepared else INK)
                bottom += r["count"]
            ax.annotate(str(bottom), (x, bottom), xytext=(0, 3), textcoords="offset points", ha="center",
                        va="bottom", fontsize=8, color=INK)
        labels = [parts[0]["bin"] for _, parts in cols]
        ax.set_xticks([x for x, _ in cols], ["\n".join(textwrap.wrap(b, BIN_CHARS[b in extra],
                                                                    break_long_words=False)) for b in labels],
                      fontsize=8)
        ax.tick_params(axis="x", length=0)
        if panel == "right" and extra:
            ax.axvline(len(bins) - 1 + (1 + GAP_EXTRA_STEP) / 2, color=AXIS, lw=0.8, ls=(0, (2, 2)))
        panel_title(ax, d["titles"][panel], d.get("letters", {}).get(panel, ""))
        ax.set_ylabel("uploads and ZIPs" if panel == "left" else "ZIPs")
        style.hgrid(ax)
        style.counts(ax)
    return fig


OUTCOME_COUNT_PX = 6  # a segment's count needs its text's width and this much more, in pixels


def outcome_bars(plot):
    """select_outcomes (0.16.0): one horizontal bar per modality, its segments select's outcomes in their order,
    each in its colour (review_required in the review gray); a segment's count inside it when it fits, the evaluated
    sessions at the right; the legend names the outcomes drawn."""
    modalities = _in_order(r["modality"] for r in plot.rows)
    outcomes = _in_order(r["outcome"] for r in plot.rows)
    shown = [o for o in outcomes if any(r["sessions"] for r in plot.rows if r["outcome"] == o)]
    fig, top = _start(plot, 0.42 * len(modalities) + 0.3, legend=True, bottom_in=0.5)
    band = style.legend_band(fig, top, [(style.OUTCOME_COLORS[o], o, "box") for o in shown])
    height = fig.get_figheight()
    fig.subplots_adjust(left=LEFT + 0.03, right=RIGHT - 0.05, top=style.y_at(fig, band + 0.05), bottom=0.5 / height)
    ax = fig.add_subplot()
    totals = {m: sum(r["sessions"] for r in plot.rows if r["modality"] == m) for m in modalities}
    most = max(totals.values()) or 1
    ax.set_xlim(0, most)
    ax.set_ylim(-0.6, len(modalities) - 0.4)
    size = style.bar_size(ax, fig, len(modalities) + 0.2, horizontal=True)
    px_per = ax.get_position().width * style.WIDTH_IN * style.DPI / most
    for i, m in enumerate(modalities):
        y = len(modalities) - 1 - i
        left = 0
        for r in (r for r in plot.rows if r["modality"] == m):
            if r["sessions"]:
                ax.barh(y, r["sessions"], left=left, height=size, color=style.OUTCOME_COLORS[r["outcome"]],
                        edgecolor=SURFACE, linewidth=1)
                text = str(r["sessions"])
                if r["sessions"] * px_per >= _text_inches(fig, text, 8)[0] * style.DPI + OUTCOME_COUNT_PX:
                    ax.text(left + r["sessions"] / 2, y, text, ha="center", va="center", fontsize=8,
                            color=style.OUTCOME_TEXT[r["outcome"]])
            left += r["sessions"]
        ax.annotate(str(totals[m]), (most, y), xytext=(6, 0), textcoords="offset points", va="center", fontsize=8,
                    color=INK2, annotation_clip=False)
    ax.annotate("sessions", (most, len(modalities) - 0.45), xytext=(6, 0), textcoords="offset points",
                va="bottom", fontsize=8, color=INK2, annotation_clip=False)
    ax.set_yticks(range(len(modalities)), modalities[::-1], fontsize=9, color=INK)
    ax.tick_params(axis="y", length=0)
    ax.set_xlabel("evaluated sessions")
    ax.spines["left"].set_visible(False)
    style.hgrid(ax, "x")
    style.counts(ax, "x")
    return fig


GROUP_ORDER = ("qualifies", "after review", "span", "intervals", "too few sessions", "no qualifying session")


def overview(plot):
    """Every subject as a thin row: gray follow-up, orange chain after review, blue qualifying chain on top. The
    master data has nothing pending (0.12.0): its table has no chain after review, and the legend no key for it."""
    from matplotlib.collections import LineCollection
    n = len(plot.rows)
    area = min(7.0, max(2.0, 0.6 + 0.12 * n))
    fig, top = _start(plot, area, legend=True, bottom_in=0.5)
    keys = [(BLUE, "qualifying chain", "line")]
    if any(r["after_from_years"] != "" for r in plot.rows):
        keys.append((ORANGE, "chain once reviews are done (up to)", "line"))
    band = style.legend_band(fig, top, keys + [(AXIS, "follow-up", "line")])
    height = fig.get_figheight()
    fig.subplots_adjust(left=0.05, right=0.78, top=style.y_at(fig, band + 0.05), bottom=0.5 / height)
    ax = fig.add_subplot()
    x_max = max(1, math.ceil(max(_numbers(plot.rows, "follow_up_years")) - 1e-9))
    ax.set_xlim(0, x_max)
    ax.set_ylim(-0.5, n - 0.5)
    points = ax.get_position().height * height * 72 / max(n, 1)
    width = min(6.0, max(0.4, 0.55 * points))
    follow, after, chain = [], [], []
    for i, r in enumerate(plot.rows):
        y = n - 1 - i
        follow.append([(0, y), (max(r["follow_up_years"], x_max * 0.004), y)])
        if r["after_from_years"] != "":
            after.append([(r["after_from_years"], y), (r["after_to_years"], y)])
        if r["chain_from_years"] != "":
            chain.append([(r["chain_from_years"], y), (r["chain_to_years"], y)])
    for segments, color in ((follow, AXIS), (after, ORANGE), (chain, BLUE)):
        ax.add_collection(LineCollection(segments, colors=color, linewidths=width, capstyle="butt"))
    top_row = n
    trim = 2.5 / points  # 2.5 points between brackets, in rows
    for name in GROUP_ORDER:
        k = sum(r["group"] == name for r in plot.rows)
        if not k:
            continue
        upper, lower = top_row - 0.5, top_row - k - 0.5
        ax.plot([x_max * 1.015] * 2, [upper - trim, lower + trim], color=INK2, lw=0.8, clip_on=False)
        ax.text(x_max * 1.03, (upper + lower) / 2, f"{name}  {k}", va="center", fontsize=8.5, color=INK,
                clip_on=False)
        top_row -= k
    ax.set_yticks([])
    ax.spines["left"].set_visible(False)
    ax.set_xticks(range(0, x_max + 1, 1 if x_max <= 12 else 2))
    ax.set_xlabel("years since the subject's first session")
    style.hgrid(ax, "x")
    return fig


def funnel(plot):
    """Horizontal bars: the subjects left after each criterion; the last bar extends to 'up to N after review'. The
    master data's table has no after-review row (0.12.0): nothing extends."""
    steps = [r for r in plot.rows if r["step"] not in ("qualify now", "up to, after review")]
    now = next(r["subjects"] for r in plot.rows if r["step"] == "qualify now")
    after = next((r["subjects"] for r in plot.rows if r["step"] == "up to, after review"), now)
    fig, top = _start(plot, 0.45 * len(steps) + 0.3, bottom_in=0.5)
    height = fig.get_figheight()
    fig.subplots_adjust(left=0.27, right=0.9, top=style.y_at(fig, top + 0.25), bottom=0.5 / height)
    ax = fig.add_subplot()
    most = max(_numbers(steps, "subjects") + [after]) or 1
    ax.set_xlim(0, most * 1.12)
    ax.set_ylim(-0.6, len(steps) - 0.4)
    size = style.bar_size(ax, fig, len(steps) + 0.2, horizontal=True)
    ys = list(range(len(steps)))[::-1]
    ax.barh(ys, _numbers(steps, "subjects"), height=size, color=BLUE)
    if after > now:
        ax.barh(ys[-1], after - now, left=now, height=size, color=RAMP_250)
    for y, r in zip(ys[:-1], steps[:-1]):
        ax.annotate(str(r["subjects"]), (r["subjects"], y), xytext=(4, 0), textcoords="offset points",
                    va="center", fontsize=9, color=INK)
    label = ax.annotate(f"{now} qualify now" + (f", up to {after} once reviews are done" if after > now else ""),
                        (max(after, now), ys[-1]), xytext=(4, 0), textcoords="offset points", va="center",
                        fontsize=8.5, color=INK)
    if label.get_window_extent(fig.canvas.get_renderer()).x1 > fig.bbox.x1 - 6:
        # No room at the bar's end: under the bar, from its start.
        label.xy, label.xyann = (0, ys[-1] - size / 2), (0, -3)
        label.set_va("top")
        ax.set_ylim(-1.0, len(steps) - 0.4)
    ax.set_yticks(ys, _numbers(steps, "step"), fontsize=9, color=INK)
    ax.tick_params(axis="y", length=0)
    ax.set_xlabel("subjects")
    style.hgrid(ax, "x")
    style.counts(ax, "x")
    return fig


def sensitivity(plot):
    """Subjects qualifying against the minimum span, a line per minimum number of sessions, and a marker at the given
    --min-span."""
    lines = [r for r in plot.rows if r["kind"] == "line"]
    marker = next(r for r in plot.rows if r["kind"] == "marker")
    keys = [c for c in plot.columns if c.startswith("sessions_") and lines[0].get(c, "") != ""]
    fig, top = _start(plot, 3.0, legend=True, bottom_in=0.5)
    band = style.legend_band(fig, top, [(color, f"{k.split('_')[1]}+ qualifying sessions ({lines[0][k]} at 0 y)",
                                         "line") for k, color in zip(keys, style.SLOTS)])
    height = fig.get_figheight()
    fig.subplots_adjust(left=LEFT, right=RIGHT, top=style.y_at(fig, band + 0.1), bottom=0.5 / height)
    ax = fig.add_subplot()
    xs = _numbers(lines, "min_span_years")
    most = max(max(_numbers(lines, k)) for k in keys) or 1
    for k, color in zip(keys, style.SLOTS):
        ys = _numbers(lines, k)
        ax.plot(xs, ys, color=color, lw=2, solid_capstyle="round", zorder=3)
        ax.plot([xs[0]], [ys[0]], "o", ms=6, color=color, mec=SURFACE, mew=1.5, clip_on=False, zorder=4)
    ax.set_xlim(0, max(xs[-1], 0.25))
    ax.set_ylim(0, most * 1.18)
    first = keys[0] if keys else None
    if first and marker.get(first, "") != "":
        ax.plot([marker["min_span_years"]], [marker[first]], "o", ms=9, mfc=SURFACE, mec=INK, mew=1.6, zorder=5,
                clip_on=False)
        point = (marker["min_span_years"], marker[first])
        # Under the marker, or above it when the marker is too near the x axis for its label to clear the ticks.
        room = (ax.transData.transform(point)[1] - ax.transAxes.transform((0, 0))[1]) * 72 / fig.dpi
        dy, va = (-12, "baseline") if room >= 20 else (5, "bottom")
        label = ax.annotate(f"{marker[first]} qualify now", point, xytext=(8, dy), textcoords="offset points",
                            fontsize=8.5, color=INK, va=va)
        if label.get_window_extent(fig.canvas.get_renderer()).x1 > fig.bbox.x1 - 6:
            # A marker near the axis's end: its label to the left, inside the figure.
            label.xyann = (-8, dy)
            label.set_ha("right")
    ax.set_xlabel("minimum span, first to last session of the chain (years)")
    ax.set_ylabel("subjects")
    style.hgrid(ax)
    style.counts(ax)
    return fig


# ---- the protocol names (0.28.0) -----------------------------------------------------------------------------------

NAME_CHARS, NAME_LINES = 32, 2  # a name's label: lines of at most this many characters, at most this many lines
NAME_PT, NAME_COUNT_PT, CELL_PT = 8.0, 7.5, 6.5  # the names, the bars' labels, the cells' counts
NAME_ROW_IN = (0.25, 0.36)  # a row's height when every label has one line, else
NAME_BARS_IN, NAME_GAP_IN, NAME_EDGE_IN = 2.75, 0.32, 0.18  # panel A's width, the room between the panels, B's right
CELL_MOST_IN = 0.5  # a year's column, at most
NAME_TITLE_IN = 0.36  # from the legend band to the panels, their titles between
NAME_LEAD = "Sequence family:"
YEAR_STEPS = (1, 2, 5, 10)  # panel B labels every year, else every second, fifth or tenth, the first that fits


def name_label(name):
    """A name's label: wrapped between words into lines of NAME_CHARS (a longer word broken), at most NAME_LINES of
    them; a name that needs more is cut, its last line ending '...'."""
    lines = textwrap.wrap(name, NAME_CHARS, break_on_hyphens=False) or [name]
    if len(lines) > NAME_LINES:
        lines = lines[:NAME_LINES]
        lines[-1] = lines[-1][:NAME_CHARS - 3].rstrip() + "..."
    return "\n".join(lines)


def name_colors(order):
    """{family: colour} of a modality's families in the protocols plot's order (tables.family_order): the chromatic
    slots in turn, other the gray."""
    slots = iter(style.NAME_FAMILY_COLORS)
    return {f: style.NAME_OTHER_FAMILY if f == "other" else next(slots) for f in order}


def name_cell(n, most):
    """A cell's ramp step: the five steps of style.NAME_RAMP spread over 1 to the most sessions of any cell, on a log
    scale (counts run from 1 to hundreds)."""
    if most <= 1:
        return style.NAME_RAMP[-1]
    k = math.floor(len(style.NAME_RAMP) * math.log(n) / math.log(most) - 1e-9)
    return style.NAME_RAMP[max(0, min(k, len(style.NAME_RAMP) - 1))]


def _ink_on(color):
    """INK or SURFACE, whichever contrasts more with color."""
    def luminance(c):
        rgb = [int(c[k:k + 2], 16) / 255 for k in (1, 3, 5)]
        rgb = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
        return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
    cell = luminance(color)
    ink = (cell + 0.05) / (luminance(INK) + 0.05)
    white = (luminance(SURFACE) + 0.05) / (cell + 0.05)
    return INK if ink >= white else SURFACE


def protocol_names(plot):
    """protocol_names_<modality> (0.28.0): A, a horizontal bar per name (tables.protocol_names' rows, in their order),
    its length the sessions, labelled '412 sess / 96 subj', in its family's colour (name_colors; mixed hollow); B,
    the same rows by scan year, a cell per year with sessions (ramp steps, name_cell), its count inside when it fits,
    an empty cell blank. One label per row, left of A; the legend names the families drawn, in the protocols plot's
    order, then mixed. Each panel's letter before its title."""
    from matplotlib.patches import Rectangle
    from matplotlib.ticker import MaxNLocator
    d = plot.data
    bars = [r for r in plot.rows if r["panel"] == "names"]
    years = list(d["years"])
    labels = [name_label(r["name"]) for r in bars]
    counts = [f"{r['sessions']} sess / {r['subjects']} subj" for r in bars]
    colors = name_colors(d["families"])
    shown = [f for f in d["families"] if any(r["family"] == f for r in bars)]
    keys = [(colors[f], f, "box") for f in shown]
    if any(r["family"] == "mixed" for r in bars):
        keys.append((style.NAME_MIXED_EDGE, "mixed", "outline"))
    probe = style.figure(1.0)
    label_in = max(_text_inches(probe, text, NAME_PT)[0] for text in labels)
    extra = style.legend_band(probe, 0, keys, lead=NAME_LEAD) - 0.32  # a legend's second line
    row_in = NAME_ROW_IN[max(text.count("\n") for text in labels) > 0]
    n = len(bars)
    area = row_in * n
    fig, top = _start(plot, area + extra + NAME_TITLE_IN, legend=True, bottom_in=0.62)
    band = style.legend_band(fig, top, keys, lead=NAME_LEAD)
    height = fig.get_figheight()
    left = 0.12 + label_in + 0.1
    b_left = left + NAME_BARS_IN + NAME_GAP_IN
    cell = min(CELL_MOST_IN, (style.WIDTH_IN - NAME_EDGE_IN - b_left) / max(len(years), 1))
    bottom = 1 - (band + NAME_TITLE_IN + area) / height
    ax = fig.add_axes([left / style.WIDTH_IN, bottom, NAME_BARS_IN / style.WIDTH_IN, area / height])
    heat = fig.add_axes([b_left / style.WIDTH_IN, bottom, cell * len(years) / style.WIDTH_IN, area / height])
    ys = [n - 1 - k for k in range(n)]
    for a in (ax, heat):
        a.set_ylim(-0.5, n - 0.5)
    # A: room at each bar's end for its label, NAME_COUNT_PT, 4 pt after the tip and 6 px inside the panel
    room = [NAME_BARS_IN - 4 / 72 - 6 / style.DPI - _text_inches(fig, text, NAME_COUNT_PT)[0] for text in counts]
    most = max(r["sessions"] for r in bars) or 1
    x_max = max([most * 1.02] + [r["sessions"] * NAME_BARS_IN / w for r, w in zip(bars, room) if w > 0])
    ax.set_xlim(0, x_max)
    size = style.bar_size(ax, fig, n, horizontal=True, most=0.7)
    for y, r, text in zip(ys, bars, counts):
        if r["family"] == "mixed":
            ax.barh(y, r["sessions"], height=size, color=SURFACE, edgecolor=style.NAME_MIXED_EDGE, linewidth=1.2)
        else:
            ax.barh(y, r["sessions"], height=size, color=colors.get(r["family"], style.NAME_OTHER_FAMILY))
        ax.annotate(text, (r["sessions"], y), xytext=(4, 0), textcoords="offset points", va="center",
                    fontsize=NAME_COUNT_PT, color=INK)
    ax.set_yticks(ys, labels, fontsize=NAME_PT, color=INK)
    ax.tick_params(axis="y", length=0)
    ax.xaxis.set_major_locator(MaxNLocator(nbins=4, integer=True))
    ax.set_xlabel("sessions")
    style.hgrid(ax, "x")
    letters = d.get("letters", {})
    panel_title(ax, "Sessions per protocol name", letters.get("names", ""))
    # B: a cell per name and year with sessions
    cells = {(r["name"], r["year"]): r["sessions"] for r in plot.rows if r["panel"] == "years"}
    top_cell = max(cells.values(), default=0)
    heat.set_xlim(-0.5, len(years) - 0.5)
    cell_px, row_px = cell * style.DPI, row_in * style.DPI
    for y in range(n + 1):
        heat.axhline(y - 0.5, color=style.GRID, lw=0.6, zorder=0)
    for y, r in zip(ys, bars):
        for x, year in enumerate(years):
            count = cells.get((r["name"], year), 0)
            if not count:
                continue
            fill = name_cell(count, top_cell)
            heat.add_patch(Rectangle((x - 0.5, y - 0.5), 1, 1, facecolor=fill, edgecolor=SURFACE, linewidth=1,
                                     gid="cell"))
            width, tall = _text_inches(fig, str(count), CELL_PT)
            if width * style.DPI + 4 <= cell_px and tall * style.DPI + 2 <= row_px:
                heat.text(x, y, str(count), ha="center", va="center", fontsize=CELL_PT, color=_ink_on(fill))
    year_px = _text_inches(fig, "2000", 8)[0] * style.DPI + TICK_ROOM_PX
    every = next((k for k in YEAR_STEPS if k * cell_px >= year_px), YEAR_STEPS[-1])
    ticks = [x for x, year in enumerate(years) if every == 1 or year % every == 0]
    heat.set_xticks(ticks, [str(years[x]) for x in ticks], fontsize=8)
    heat.tick_params(axis="x", length=0)
    heat.set_yticks([])
    heat.spines["left"].set_visible(False)
    heat.set_xlabel("scan year")
    panel_title(heat, "Sessions per scan year", letters.get("years", ""))
    return fig



DRAW = {"stacked_bars": stacked_bars, "quality": quality, "protocols": protocols, "stacked_years": stacked_years,
        "two_panels": two_panels, "set_rows": set_rows, "gaps": gaps, "overview": overview, "funnel": funnel,
        "sensitivity": sensitivity, "grouped_steps": grouped_steps, "status_bars": status_bars, "gap_bins": gap_bins,
        "outcome_bars": outcome_bars, "at_least": at_least_bars, "protocol_names": protocol_names}
