"""cohort's plots (0.10.0), from its own results: the lanes of the subject timelines and the overview, and every
plot's table (plots.tables). Lanes are subjects.csv row numbers and time is years since a subject's first visit in
scope: no subject ID and no visit date reaches a plot or a table.
"""

from __future__ import annotations

from datetime import date

from ..describe import MODALITY_ORDER, join_words, largest_side, quality_bin, scanner_label
from ..plots import tables
from ..selection import rules

FILLED = frozenset({"selected", "selected_fallback", "kept_all"})
DEFAULT = ("T1", "FLAIR")
MOST = 4  # timeline cells per visit


def plot_modalities(cfg, required, rows):
    """(plotted, notes): --plot-modalities, else the required modalities (the first 4), else T1 and FLAIR; a
    modality select did not list is left out, with a note."""
    present = {r["role"] for r in rows}
    notes = []
    if cfg.plot_list is not None:
        wanted = list(cfg.plot_list)
    elif required:
        ordered = sorted(required, key=MODALITY_ORDER.index)
        wanted = ordered[:MOST]
        if len(ordered) > MOST:
            notes.append(f"plotting the first {MOST} required modalities ({join_words(wanted)})")
    else:
        wanted = list(DEFAULT)
    absent = [m for m in wanted if m not in present]
    if absent:
        notes.append(f"{join_words(absent)} not plotted (select didn't list {'it' if len(absent) == 1 else 'them'})")
    return [m for m in wanted if m in present], notes


def _cell(row, status):
    """A timeline cell: filled for a chosen or kept scan, outlined when it waits for review (a scanner review too),
    empty for anything else."""
    if row is None or status == "excluded":
        return "empty"
    if row["outcome"] in FILLED:
        return "filled"
    return "outline" if row["outcome"] == "review_required" else "empty"


def lanes(subjects, plotted):
    """One lane per subject in scope, in subjects.csv order: row is the subject's subjects.csv row, from 1."""
    found = []
    for row, s in enumerate(subjects, 1):
        visits = [v for v in s["visits"] if v["status"] != "outside_dates"]
        start = visits[0]["day"]

        def x(day):
            return tables.years(day - start)

        def span(key):
            days = [v["day"] for v in visits if v[key]]
            return (x(days[0]), x(days[-1])) if days else None

        group = "qualifies" if s["qualifies"] else "after review" if s["qualifies_after_review"] \
            else tables.REASON_GROUP[s["reason"]]
        drawn = []
        for v in visits:
            by_role = {r["role"]: r for r in v["rows"]}
            drawn.append({"x": x(v["day"]), "not_ready": v["status"] == "not_ready",
                          "cells": [_cell(by_role.get(m), v["status"]) for m in plotted]})
        found.append({"row": row, "group": group, "follow": x(visits[-1]["day"]), "chain": span("in_chain"),
                      "after": span("in_chain_after_review"), "visits": drawn})
    return found


def _number(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def scan_records(subjects, plotted):
    """The chain visits of the subjects who qualify now, as visit records for the study plots: a modality counts when
    select chose a scan of it, with that scan's facts from selection.csv."""
    found = []
    for s in subjects:
        if not s["qualifies"]:
            continue
        for v in s["visits"]:
            if not v["in_chain"]:
                continue
            chosen = [r for r in v["rows"] if r["outcome"] in FILLED]
            field, maker = rules.scanner([{"field_t": _number(r["field_t"]), "manufacturer": r["manufacturer"]}
                                          for r in chosen])
            modalities = {r["role"]: [{"quality": quality_bin(r["mr_acq"], largest_side(r["native_mm"])),
                                       "family": r.get("family") or "unknown"}]
                          for r in chosen if r["role"] in plotted}
            found.append({"subject": s["subject_id"], "day": v["day"], "year": date.fromordinal(v["day"]).year,
                          "scanner": scanner_label(field, maker), "modalities": modalities})
    return found


def interval_words(cfg):
    lo, hi = cfg.min_interval, cfg.max_interval
    if lo and hi:
        return f"{lo} to {hi}"
    return f"at least {lo}" if lo else f"at most {hi}" if hi else ""


def window_words(cfg):
    lo, hi = cfg.min_interval, cfg.max_interval
    if lo and hi:
        return f"{lo} to {hi}"
    return f"{lo} or longer" if lo else f"{hi} or shorter" if hi else ""


def build(cfg, head, subjects, facts, plotted, has_family):
    """Every cohort plot, in the order of the Plots line: timelines, overview, funnel, sensitivity, gaps, then the
    plots of the cohort's chosen scans."""
    found_lanes = lanes(subjects, plotted)
    day_lists = [[v["day"] for v in s["visits"] if v["status"] == "qualifying"] for s in subjects]
    lo, hi = cfg.bounds["min_interval"] or 0, cfg.bounds["max_interval"]
    found = [tables.timelines(found_lanes, plotted, head, ""), tables.overview(found_lanes, head),
             tables.funnel(len(subjects), facts["fail"], facts["now"], facts["after"], cfg.min_visits,
                           interval_words(cfg), cfg.min_span or "", head),
             tables.sensitivity(day_lists, cfg.min_visits, lo, hi, cfg.bounds["min_span"], cfg.min_span,
                                facts["now"], head, interval_words(cfg)),
             tables.qualifying_gaps(day_lists, cfg.bounds["min_interval"], hi, window_words(cfg), head)]
    records = scan_records(subjects, plotted)
    chain_subjects = len({r["subject"] for r in records})
    scope = f"the {len(records)} chain visit{'' if len(records) == 1 else 's'} of the {chain_subjects} " \
            f"subject{'' if chain_subjects == 1 else 's'} who qualify now"
    found += tables.scans_plots(records, plotted, head, scope, "" if facts["now"] else "no subject qualifies now",
                                has_family)
    return found
