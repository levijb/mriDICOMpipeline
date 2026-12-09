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
SPAN_LABELS = ("<1 y", "1-2 y", "2-5 y", "5+ y")
VISIT_BINS = ("1", "2", "3", "4", "5+")
# The span bins use the duration options' whole-day lower bounds (cohort.chain.bound_days): 1, 2 and 5 years of
# 365.25 days are 365, 730 and 1826 days.
SPAN_LIMITS = tuple(math.floor(years * 365.25 + 1e-9) for years in (1, 2, 5))
# A visit's modality falls into the best of these bins among its acquisitions, in this order (unknown last).
QUALITY_BINS = ("3D <=1.0 mm", "3D <=1.3 mm", "3D coarser", "2D", "unknown")
QUALITY_LIMITS_MM = (1.0, 1.3)
LIMIT_TOLERANCE_MM = 1e-6  # as the selection rules compare native sizes with their limits
NATIVE_MM = re.compile(r"([0-9]+(?:\.[0-9]+)?)x([0-9]+(?:\.[0-9]+)?)x([0-9]+(?:\.[0-9]+)?)")


def number(value):
    """3.0 -> 3, 1.5 -> 1.5, 1.2 -> 1.2."""
    return ("%g" % value) if isinstance(value, float) else str(value)


def plural(n, word, words=None):
    return f"{n} {word if n == 1 else words or word + 's'}"


def join_words(items, last="and"):
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + f" {last} " + items[-1]


def counts_text(counter, labels, unknown=True):
    """'a 1, b 0, unknown 2': every label, then any other key (unknown last), each with its count."""
    keys = list(labels) + sorted((k for k in counter if k not in labels and k != "unknown"),
                                 key=lambda k: (-counter[k], k))
    if unknown and counter.get("unknown"):
        keys.append("unknown")
    return ", ".join(f"{k} {counter.get(k, 0)}" for k in keys)


def ranked_text(counter):
    """'3 T 11, 1.5 T 2, unknown 1': by count, then name; unknown last."""
    keys = sorted((k for k in counter if k != "unknown"), key=lambda k: (-counter[k], k))
    keys += ["unknown"] if counter.get("unknown") else []
    return ", ".join(f"{k} {counter[k]}" for k in keys) or "none"


def bins_text(counter, labels):
    return ", ".join(f"{k}: {counter.get(k, 0)}" for k in labels)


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
    """'SIEMENS 3 T', 'GE 1.5 T', 'unknown 3 T', 'GE, field unknown' or 'unknown'."""
    tesla, maker = field_label(field), maker_label(manufacturer)
    if tesla == "unknown":
        return "unknown" if maker == "unknown" else f"{maker}, field unknown"
    return f"{maker} {tesla}"


def span_bin(days):
    for limit, label in zip(SPAN_LIMITS, SPAN_LABELS):
        if days < limit:
            return label
    return SPAN_LABELS[-1]


def visits_bin(n):
    return "5+" if n >= 5 else str(n)
