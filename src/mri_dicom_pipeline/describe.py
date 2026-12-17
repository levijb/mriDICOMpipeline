"""Counts-only words and bins shared by the cohort and summarize commands and their plots (0.10.0).

Nothing here reads a file or holds a subject ID, a visit date or a path: the functions turn header facts and counts
into the words of a summary. ASCII only, so a summary prints the same in a console, a redirected Windows console and
a Slurm log.
"""

from __future__ import annotations

import math
import re

from .selection import rules

LABEL = 16  # width of the labels inside a block
# The order of modalities in the per-modality text and plots: select's report order with LOCALIZER last, so T1 takes
# the first color whenever it is plotted.
MODALITY_ORDER = tuple(r for r in rules.REPORT_ROLES if r != "LOCALIZER") + ("LOCALIZER",)
# The measure's span steps (0.17.0): "at least", as the funnel beside them counts: every subject with a pair (any
# span), then a span of 1, 2 and 5 years or more (SPAN_LIMITS). So a set inside another never has a higher bar. Until
# 0.16.1 they were bins, each subject in one (<1 y, 1-2 y, 2-5 y, 5+ y), and a set inside another could have one.
SPAN_STEPS = ("any", "1+ y", "2+ y", "5+ y")
# Sessions per subject (0.12.0): 1 to 9, then 10+.
VISIT_BINS = tuple(str(n) for n in range(1, 10)) + ("10+",)
# A subject's follow-up, first to last session (0.12.0): one session, then one-year bins to 10+ years. 0.24.0: the
# first bin is "1 session" ("1 visit" until 0.23.0).
FOLLOW_LABELS = ("1 session", "<1 y") + tuple(f"{k}-{k + 1} y" for k in range(1, 10)) + ("10+ y",)
# The bins of the sessions_follow_up plot (0.26.0): the same, on to 20+. The summary's blocks and the scan sets keep
# VISIT_BINS and FOLLOW_LABELS.
LONG_VISIT_BINS = tuple(str(n) for n in range(1, 20)) + ("20+",)
LONG_FOLLOW_LABELS = ("1 session", "<1 y") + tuple(f"{k}-{k + 1} y" for k in range(1, 20)) + ("20+ y",)
# The span bins use the duration options' whole-day lower bounds (summarize.chain.bound_days): N years of 365.25 days
# is floor(N x 365.25) days, so 1, 2 and 5 years are 365, 730 and 1826 days.
SPAN_LIMITS = tuple(math.floor(years * 365.25 + 1e-9) for years in (1, 2, 5))
FOLLOW_LIMITS = tuple(math.floor(years * 365.25 + 1e-9) for years in range(1, 11))
LONG_FOLLOW_LIMITS = tuple(math.floor(years * 365.25 + 1e-9) for years in range(1, 21))  # 0.26.0
# A visit's modality falls into the best of these bins among its acquisitions, in this order (unknown last). 0.14.0
# adds 3D <=1.5 mm, a largest native side over 1.3 and up to 1.5 mm: mostly pixels under 1 mm with slices of 1.4 to
# 1.5 mm, which select's 3D T1 tiers take since rules revision 6.
QUALITY_BINS = ("3D <=1.0 mm", "3D <=1.3 mm", "3D <=1.5 mm", "3D coarser", "2D", "unknown")
QUALITY_LIMITS_MM = (1.0, 1.3, 1.5)
# The sizes binned are select's 2-decimal native_mm texts (identity.native_text) in both summarize and cohort, so
# the tolerance only absorbs float noise in the comparison.
LIMIT_TOLERANCE_MM = 1e-6
NATIVE_MM = re.compile(r"([0-9]+(?:\.[0-9]+)?)x([0-9]+(?:\.[0-9]+)?)x([0-9]+(?:\.[0-9]+)?)")


def number(value):
    """3.0 -> 3, 1.5 -> 1.5, 1.2 -> 1.2."""
    return ("%g" % value) if isinstance(value, float) else str(value)


def plural(n, word, words=None):
    return f"{n} {word if n == 1 else words or word + 's'}"


def join_words(items, last="and"):
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + f" {last} " + items[-1]


def share_text(part, whole, percent=None):
    """A share in whole percent: '25%'; '<1%' when it rounds to 0 but part is not 0, '>99%' when it rounds to 100 but
    part is not whole (0.10.1). percent: the value to round, such as a table's percent, else 100 * part / whole."""
    if not whole:
        return "0%"
    shown = round(100 * part / whole if percent is None else percent)
    if part and shown == 0:
        return "<1%"
    if part != whole and shown == 100:
        return ">99%"
    return f"{shown}%"


def wrap_items(items, width):
    """Items joined by ', ' in lines of at most width characters, broken only between items, each line but the last
    ending with its comma; an item longer than a line has a line of its own (0.10.1)."""
    items = list(items)
    lines = []
    for i, item in enumerate(items):
        comma = 1 if i < len(items) - 1 else 0
        if lines and len(lines[-1]) + 2 + len(item) + comma <= width:
            lines[-1] += ", " + item
        else:
            if lines:
                lines[-1] += ","
            lines.append(item)
    return lines or [""]


def counts_text(counter, labels, unknown=True):
    """'a 1, b 0, unknown 2': every label, then any other key (unknown last), each with its count."""
    keys = list(labels) + sorted((k for k in counter if k not in labels and k != "unknown"),
                                 key=lambda k: (-counter[k], k))
    if unknown and counter.get("unknown"):
        keys.append("unknown")
    return ", ".join(f"{k} {counter.get(k, 0)}" for k in keys)


def ranked_items(counter):
    """['3 T 11', '1.5 T 2', 'unknown 1']: by count, then name; unknown last; ['none'] for none."""
    keys = sorted((k for k in counter if k != "unknown"), key=lambda k: (-counter[k], k))
    keys += ["unknown"] if counter.get("unknown") else []
    return [f"{k} {counter[k]}" for k in keys] or ["none"]


def ranked_text(counter):
    """'3 T 11, 1.5 T 2, unknown 1': ranked_items in one line."""
    return ", ".join(ranked_items(counter))


def bins_items(counter, labels):
    """['1: 3', '2: 0', ...]: every label with its count."""
    return [f"{k}: {counter.get(k, 0)}" for k in labels]


def bins_text(counter, labels):
    return ", ".join(bins_items(counter, labels))


def line(label, text):
    return f"  {label:<{LABEL}}{text}"


def largest_side(native_mm):
    """The largest side of a native_mm text (row x column x slice, mm), or None."""
    m = NATIVE_MM.fullmatch(native_mm or "")
    return max(float(x) for x in m.groups()) if m else None


def quality_bin(mr_acq, native_max_mm):
    """A scan's quality bin: 2D whatever its size; 3D by its largest native side; unknown without an acquisition
    type, or for a 3D scan without a native size."""
    if mr_acq == "2D":
        return "2D"
    if mr_acq != "3D" or native_max_mm is None:
        return "unknown"
    for limit, label in zip(QUALITY_LIMITS_MM, QUALITY_BINS):
        if native_max_mm <= limit + LIMIT_TOLERANCE_MM:
            return label
    return "3D coarser"


def best_quality(bins):
    """The best of some quality bins, in QUALITY_BINS order; unknown for none."""
    return min(bins, key=QUALITY_BINS.index, default="unknown")


def field_label(value):
    """Field strength in tesla, snapped to 1, 1.5, 3 or 7 T within the selection rules' tolerance, from a number or
    a selection.csv text."""
    try:
        field = rules.normalized_field(float(value))
    except (TypeError, ValueError):
        field = None
    if field is None or not math.isfinite(field):
        return "unknown"
    for standard in (1.0, 1.5, 3.0, 7.0):
        if abs(field - standard) <= rules.FIELD_TOLERANCE_T:
            return f"{number(standard)} T"
    return f"{field:.1f} T"


def maker_label(manufacturer):
    """A manufacturer in ASCII, or unknown."""
    return (manufacturer or "").encode("ascii", "replace").decode() or "unknown"


def scanner_label(field, manufacturer):
    """'SIEMENS 3 T', 'GE 1.5 T', 'unknown 3 T', 'GE (field unknown)' or 'unknown'. No comma, so a label reads as
    one item in a comma-separated list (0.10.1)."""
    tesla, maker = field_label(field), maker_label(manufacturer)
    if tesla == "unknown":
        return "unknown" if maker == "unknown" else f"{maker} (field unknown)"
    return f"{maker} {tesla}"


def span_steps(days):
    """The measure's span steps (SPAN_STEPS, 0.17.0) a pair days apart is in: any, then each N+ y whose SPAN_LIMITS
    bound it reaches. 365 days is in any and 1+ y; 1825 days in any, 1+ y and 2+ y."""
    return [step for step, limit in zip(SPAN_STEPS, (0, *SPAN_LIMITS)) if days >= limit]


def follow_bin(visits, days, labels=FOLLOW_LABELS):
    """A follow-up's bin (FOLLOW_LABELS): '1 session' for a single session, else the days from first to last in one-year
    bins, 10+ y past ten years; with labels LONG_FOLLOW_LABELS (0.26.0) to 20+ y past twenty."""
    if visits <= 1:
        return labels[0]
    for limit, label in zip(LONG_FOLLOW_LIMITS, labels[1:-1]):  # FOLLOW_LIMITS for FOLLOW_LABELS
        if days < limit:
            return label
    return labels[-1]


def visits_bin(n, most=10):
    """Sessions per subject (VISIT_BINS): 1 to 9, then 10+; with most 20 (0.26.0, LONG_VISIT_BINS) 1 to 19, then
    20+."""
    return f"{most}+" if n >= most else str(n)
