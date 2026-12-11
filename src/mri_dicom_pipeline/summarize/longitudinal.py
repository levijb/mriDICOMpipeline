"""summarize's plots across visits (0.12.0; the cohort command's, 0.10.0): the subject timelines of every subject in
scope, and with criteria the overview, the funnel, the sensitivity plot, the qualifying gaps and the plots of the
chain visits. Lanes are subjects.csv row numbers and time is years since a subject's first visit in scope: no subject
ID and no visit date reaches a plot or a table. Each lane also carries its subject ID ("subject", 0.12.1) for the copy
of the timelines that summarize draws into data/ (plots.write_data_timelines); nothing that writes plots/ or tables/
reads it.

A timeline cell, on the master data: full colour when the visit has a 3D acquisition of the modality (any acquisition
or volume for a modality that is never 3D, such as DWI or ADC), a pale fill when every one is 2D, light gray for none.
On a select folder: full colour for a chosen or kept scan, a pale fill for a chosen 2D scan of a modality that can be
3D, an outline when it waits for review, light gray otherwise; a not-ready visit is a circle.
"""

from __future__ import annotations

from ..plots import tables
from ..selection import rules
from . import criteria as crit
from .derivative import PRESENT

MOST = 4  # timeline cells per visit
THREE_D = frozenset(rules.THREE_D_ROLES)


def cell(v, m, kind):
    """A visit's cell for modality m: filled, pale, outline or empty."""
    if kind == "master":
        units = v["modalities"].get(m)
        if not units:
            return "empty"
        return "pale" if m in THREE_D and all(u["acq"] == "2D" for u in units) else "filled"
    if v["status"] == "excluded":
        return "empty"
    outcome = v["outcomes"].get(m)
    if outcome in PRESENT:
        units = v["modalities"].get(m) or [{}]
        return "pale" if m in THREE_D and units[0].get("acq") == "2D" else "filled"
    return "outline" if outcome == "review_required" else "empty"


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
        drawn = [{"x": x(v["day"]), "not_ready": v["status"] == "not_ready",
                  "cells": [cell(v, m, kind) for m in plotted]} for v in visits]
        found.append({"row": row, "subject": s["subject_id"], "group": group, "follow": x(visits[-1]["day"]),
                      "chain": chain, "after": after, "visits": drawn})
    return found


def build(cfg, kind, heads, scope, facts, listed, cells, has_family, skipped=None):
    """The timelines, and with criteria the overview, funnel, sensitivity, qualifying gaps and chain plots, in the
    order of the Plots line. heads: (the study plots' head lines, with the criteria line added when there are
    criteria); facts: criteria.result's counts, or None without criteria; listed: the chain plots' modalities; cells:
    the timeline cells' (the first MOST are drawn); skipped: a select folder's scan sets it can't count."""
    plotted = cells[:MOST]
    head, criteria_head = heads
    on = facts is not None
    found_lanes = lanes(scope, plotted, kind, on)
    found = [tables.timelines(found_lanes, plotted, criteria_head if on else head,
                              crit.window_words(cfg) if on else "", kind, on)]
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
