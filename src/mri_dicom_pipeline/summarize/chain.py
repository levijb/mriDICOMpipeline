"""Durations and the chain search of summarize's criteria (0.12.0; the cohort command's, 0.9.0). Pure functions: no
I/O.

A chain is a subject's visits in date order, a subsequence of the visits that count, in which each gap between
consecutive chain visits is within [lo, hi] days. It qualifies with at least n_min visits and a first-to-last span of
at least span_min days. The best chain has the most visits, then the longest span, then the earliest first visit,
then the earliest second visit, and so on.
"""

from __future__ import annotations

from collections import deque
import math
import re

UNIT_DAYS = {"d": 1.0, "w": 7.0, "m": 30.4375, "y": 365.25}
DURATION = re.compile(r"(\d+(?:\.\d+)?)([dwmy])", re.I)
REASONS = ("no_qualifying_visit", "too_few_visits", "intervals", "span")


def parse_duration(text, option="duration"):
    """Days in a duration such as 400d, 6w, 9m, 1y or 1.5y: a month is 30.4375 days and a year 365.25."""
    m = DURATION.fullmatch(str(text).strip())
    if not m:
        raise ValueError(f"{option} must be a number and a unit d, w, m or y, for example 400d, 6w, 9m, 1y or 1.5y")
    return float(m[1]) * UNIT_DAYS[m[2].lower()]


def bound_days(days, lower):
    """A duration as whole days: rounded down for a lower bound, up for an upper bound, so that the same date a year
    later is exactly 1y apart whether or not 29 February falls between (365 or 366 days, both within [365, 366])."""
    return math.floor(days + 1e-9) if lower else math.ceil(days - 1e-9)


def best_chain(days, n_min=1, lo=0, hi=None, span_min=0):
    """(chain, reason) for one subject: chain is the tuple of the best qualifying chain's day numbers, or None with
    the reason it fails (REASONS). days: the sorted, distinct day numbers of the visits that count.

    For each start s, a forward pass sets f[e], the most visits of a valid chain from s to e: 1 + the largest f[j]
    over the j whose gap to e is within [lo, hi]. Those j form an index window whose ends only move right as e grows,
    so a monotonic deque gives each maximum in amortized O(1): O(n^2) per subject. The best (s, e) pair by (visits,
    span, -first) is exact, since any chain from s to e has at most f[e] visits and its span and first visit depend
    on s and e only. The chain between them is rebuilt with the earliest dates, visit by visit.
    """
    hi = math.inf if hi is None else hi
    n = len(days)
    if n == 0:
        return None, "no_qualifying_visit"
    if n < n_min:
        return None, "too_few_visits"
    best_key, best_pair, longest = None, None, 0
    for s in range(n):
        f = [0] * n
        f[s] = 1
        window = deque()  # indices j < e with days[e] - days[j] >= lo, f[j] > 0, f decreasing
        pushed = s
        for e in range(s + 1, n):
            while pushed < e and days[e] - days[pushed] >= lo:
                if f[pushed]:
                    while window and f[window[-1]] <= f[pushed]:
                        window.pop()
                    window.append(pushed)
                pushed += 1
            while window and days[e] - days[window[0]] > hi:
                window.popleft()
            f[e] = f[window[0]] + 1 if window else 0
        for e in range(s, n):
            if not f[e]:
                continue
            longest = max(longest, f[e])
            span = days[e] - days[s]
            if f[e] >= n_min and span >= span_min:
                key = (f[e], span, -days[s])
                if best_key is None or key > best_key:
                    best_key, best_pair = key, (s, e)
    if best_pair is None:
        return None, "intervals" if longest < n_min else "span"
    s, e = best_pair
    g = [0] * n  # g[j]: the most visits of a valid chain from j to e
    g[e] = 1
    for j in range(e - 1, s - 1, -1):
        g[j] = max((g[k] + 1 for k in range(j + 1, e + 1) if g[k] and lo <= days[k] - days[j] <= hi), default=0)
    chain, current = [s], s
    while current != e:
        current = next(k for k in range(current + 1, e + 1)
                       if g[k] and g[k] == g[current] - 1 and lo <= days[k] - days[current] <= hi)
        chain.append(current)
    return tuple(days[i] for i in chain), ""
