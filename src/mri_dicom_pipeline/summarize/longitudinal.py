"""summarize's plots across visits (0.12.0; the cohort command's, 0.10.0): the subject timelines of every subject in
scope, and with criteria the overview, the funnel, the sensitivity plot, the qualifying gaps and the plots of the
chain visits. Lanes are subjects.csv row numbers and time is years since a subject's first visit in scope: no subject
ID and no visit date reaches a plot or a table. Each lane also carries its subject ID ("subject", 0.12.1) for the copy
of the timelines that summarize draws into data/ (plots.write_data_timelines); nothing that writes plots/ or tables/
reads it.

A timeline cell (0.13.0), on the master data: filled when the visit has a 3D acquisition of the modality (any
acquisition or volume for a modality that is never 3D, such as DWI or ADC), hollow when every one is 2D, none (no box)
when it has none. On a select folder: filled for a chosen or kept scan, hollow for a chosen 2D scan of a modality that
can be 3D, review (a gray box) when it waits for review, none otherwise; a not-ready visit is a circle.

Since 0.13.0 there is also a timeline per scan set (set_lanes): only the subjects with at least one visit with the
set, every visit of theirs with the set's modalities as cells, and no chains or groups. Since 0.15.0 also the
seven-modality timeline: every subject in scope, as timelines.pdf without criteria, each visit with the seven cells of
plots.tables.MODALITY_CELLS, whatever --modalities lists; on a select folder only when select listed all seven.
Since 0.16.0, on the master data only, the problem timeline (summarize.health.problem_lanes) right after it.
"""

from __future__ import annotations

from ..plots import tables
from ..selection import rules
from . import criteria as crit
from . import health
from .derivative import PRESENT

MOST = 4  # timeline cells per visit, in timelines.pdf (the seven-modality timeline has its own seven)
THREE_D = frozenset(rules.THREE_D_ROLES)


def cell(v, m, kind):
    """A visit's cell for modality m: filled, hollow, review or none."""
    if kind == "master":
        units = v["modalities"].get(m)
        if not units:
            return "none"
        return "hollow" if m in THREE_D and all(u["acq"] == "2D" for u in units) else "filled"
    if v["status"] == "excluded":
        return "none"
    outcome = v["outcomes"].get(m)
    if outcome in PRESENT:
        units = v["modalities"].get(m) or [{}]
        return "hollow" if m in THREE_D and units[0].get("acq") == "2D" else "filled"
    return "review" if outcome == "review_required" else "none"


def _drawn(visits, plotted, kind):
    """A lane's visits: x in years since its first visit in scope, whether it waits for conversion, and its cells."""
    start = visits[0]["day"]
    return [{"x": tables.years(v["day"] - start), "not_ready": v["status"] == "not_ready",
             "cells": [cell(v, m, kind) for m in plotted]} for v in visits]


def set_lanes(scope, key, plotted, kind):
    """A scan set's timeline lanes (0.13.0): one per subject in scope with at least one visit with the set
    (tables.visit_sets, as the scan_sets plot counts them), in subjects.csv order, each of its visits drawn with the
    set's modalities; set_visits and set_span (years, first to last visit with the set) give the lane's label."""
    found = []
    for row, s in enumerate(scope, 1):
        visits = s["visits"]
        days = [v["day"] for v in visits if key in tables.visit_sets(v)]
        if not days:
            continue
        found.append({"row": row, "subject": s["subject_id"], "group": "",
                      "follow": tables.years(visits[-1]["day"] - visits[0]["day"]), "chain": None, "after": None,
                      "visits": _drawn(visits, plotted, kind), "set_visits": len(days),
                      "set_span": tables.years(days[-1] - days[0])})
    return found


def lanes(scope, plotted, kind, criteria_on):
    """One lane per subject in scope, in subjects.csv order: row is the subject's subjects.csv row, from 1; subject
    its ID, for data/timelines.pdf only."""
    found = []
    for row, s in enumerate(scope, 1):
        visits = s["visits"]
        start = visits[0]["day"]

        def x(day):
            return tables.years(day - start)

        def span(key):
            days = [v["day"] for v in visits if v["criteria"][key]]
            return (x(days[0]), x(days[-1])) if days else None

        if criteria_on:
            group = "qualifies" if s["qualifies"] else "after review" if s["qualifies_after_review"] \
                else tables.REASON_GROUP[s["reason"]]
            chain, after = span("in_chain"), span("in_chain_after_review") if kind == "derivative" else None
        else:
            group, chain, after = "", None, None
        found.append({"row": row, "subject": s["subject_id"], "group": group, "follow": x(visits[-1]["day"]),
                      "chain": chain, "after": after, "visits": _drawn(visits, plotted, kind)})
    return found


def build(cfg, kind, heads, scope, facts, listed, cells, has_family, skipped=None, present=None, problems=None):
    """The timelines, the seven-modality timeline (0.15.0), a timeline per scan set (0.13.0), and with criteria the
    overview, funnel, sensitivity, qualifying gaps and chain plots, in the order of the Plots line. heads: (the study
    plots' head lines, with the criteria line added when there are criteria); facts: criteria.result's counts, or None
    without criteria; listed: the chain plots' modalities; cells: the timeline cells' (the first MOST are drawn);
    skipped: a select folder's scan sets it can't count, whose timelines are skipped too; present: the modalities a
    select folder's select listed (None on the master data), for the seven-modality timeline. The seven-modality and
    the sets' timelines have no criteria line: they show no chain. problems (the master data, 0.16.0):
    (summarize.health.problems, how many more subjects could qualify once they are fixed or None without criteria),
    for the problem timeline, which takes the criteria line when there are criteria."""
    plotted = cells[:MOST]
    head, criteria_head = heads
    on = facts is not None
    skipped = skipped or {}
    found_lanes = lanes(scope, plotted, kind, on)
    found = [tables.timelines(found_lanes, plotted, criteria_head if on else head,
                              crit.window_words(cfg) if on else "", kind, on)]
    x_max = found[0].data["x_max"]
    unlisted = present is not None and not set(tables.MODALITY_CELLS) <= set(present)
    found.append(tables.modality_timeline([] if unlisted else lanes(scope, tables.MODALITY_CELLS, kind, False), head,
                                          kind, x_max, found[0], tables.MODALITY_TIMELINE_UNLISTED if unlisted else ""))
    if problems is not None:
        placed, more = problems
        found.append(tables.problem_timeline(health.problem_lanes(scope, placed["placed"]),
                                             criteria_head if on else head, found[0], placed["unplaced"], more))
    for key, _, others, _ in tables.SCAN_SETS:
        set_lanes_ = [] if key in skipped else set_lanes(scope, key, ["T1", *others], kind)
        found.append(tables.set_timeline(key, set_lanes_, head, kind, x_max,
                                         tables.SET_TIMELINE_UNLISTED if key in skipped else ""))
    if not on:
        return found
    days = crit.day_lists(scope)
    lo, hi = cfg.bounds["min_interval"] or 0, cfg.bounds["max_interval"]
    found += [tables.overview(found_lanes, criteria_head),
              tables.funnel(len(scope), facts["fail"], facts["now"], facts["after"] if kind == "derivative" else None,
                            cfg.min_visits, crit.interval_words(cfg), cfg.min_span or "", criteria_head),
              tables.sensitivity(days, cfg.min_visits, lo, hi, cfg.bounds["min_span"], cfg.min_span, facts["now"],
                                 criteria_head, crit.interval_words(cfg)),
              tables.qualifying_gaps(days, cfg.bounds["min_interval"], hi, crit.window_words(cfg), criteria_head)]
    chained = [v for s in scope if s["qualifies"] for v in s["visits"] if v["criteria"]["in_chain"]]
    subjects = len({v["subject"] for v in chained})
    scope_words = f"the {len(chained)} chain visit{'' if len(chained) == 1 else 's'} of the {subjects} " \
                  f"subject{'' if subjects == 1 else 's'} who qualify now"
    found += tables.chain_plots(chained, listed, criteria_head, scope_words,
                                "" if facts["now"] else "no subject qualifies now", has_family, kind == "derivative",
                                skipped)
    return found
