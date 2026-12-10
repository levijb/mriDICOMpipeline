"""Every plot's table, title, subtitle and skip reason (0.10.0). Pure functions: no matplotlib, no I/O.

The drawing code (draw.py) reads only a plot's table rows, so each tables/<name>.csv holds exactly the numbers its
plot draws. Nothing here holds a subject ID, a visit date or a path: calendar time is the year, time across a
subject's visits is years since the first or a gap in months, and a subject in the timelines and the overview is its
row number in data/subjects.csv.

The study plots (summarize's, over the master data or a select folder, and the plots of the chain visits) take visit
records:
    {"subject": an internal key, "day": a day number, "year": int, "scanner": a describe.scanner_label,
     "modalities": {modality: [unit, ...]}}, unit = {"quality": a describe.QUALITY_BINS bin, "family": str}, and in
    summarize's records also "acq": the acquisition type (2D, 3D or ""), which the scan sets read. On a select folder
    (0.12.0) a unit is a chosen or kept scan (summarize.derivative). The records carry more keys for summarize's data/
    files (summarize.data); no plot reads them.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import math

from ..describe import (QUALITY_BINS, SPAN_LABELS, VISIT_BINS, best_quality, join_words, number, plural, share_text,
                        span_bin, visits_bin)
from ..selection import identity

MONTH_DAYS = 30.4375
YEAR_DAYS = 365.25
TOP_COMBINATIONS = 8
TOP_FAMILIES = 5
TOP_SCANNERS = 4
GAP_FOLD_MONTHS = 120
SPAN_STEP_YEARS = 0.25
GROUPS = ("qualifies", "after review", "span", "intervals", "too few visits", "no qualifying visit")
REASON_GROUP = {"span": "span", "intervals": "intervals", "too_few_visits": "too few visits",
                "no_qualifying_visit": "no qualifying visit"}
GAP_COLUMNS = ["kind", "from_months", "to_months", "gaps", "from_days", "to_days", "inside", "total"]


@dataclass
class Plot:
    name: str  # plots/<name>.png and tables/<name>.csv
    kind: str  # the draw function (draw.DRAW, or timelines)
    label: str  # its name in the summary's Plots line
    title: str
    subtitle: str
    columns: list | None  # None: no table (the timelines, whose table is cohort's visits.csv)
    rows: list
    skip: str = ""  # why it is not drawn; "" when it is
    data: dict = field(default_factory=dict)  # the timelines' lanes (no table); grouped_steps' display settings


def percent(part, whole):
    return round(100 * part / whole, 1) if whole else 0.0


def years(days):
    return round(days / YEAR_DAYS, 2)


def subtitle(head, text):
    return "\n".join(list(head) + [text])


def unit_word(modality, chosen=False):
    """What a modality's units are: select's candidates (acquisitions) for the ranked roles, volumes for the maps and
    kept roles; chosen scans on a select folder."""
    if chosen:
        return "chosen scans"
    return "volumes" if modality in identity.DERIVED_ROLES | identity.KEPT_ROLES else "acquisitions"


def units_text(n, modality, chosen=False):
    """'812 acquisitions', '1 volume', '3 chosen scans'."""
    word = unit_word(modality, chosen)
    return f"{n} {word[:-1] if n == 1 else word}"


def _totals(counts, chosen):
    """'812 T1 and 701 FLAIR acquisitions', or each with its word when the words differ."""
    words = {unit_word(m, chosen) for m, _ in counts}
    if len(words) == 1 and sum(n for _, n in counts) > 1:
        return join_words([f"{n} {m}" for m, n in counts]) + f" {words.pop()}"
    return join_words([f"{n} {m} {units_text(n, m, chosen).split(' ', 1)[1]}" for m, n in counts])


# ---- the study plots ----------------------------------------------------------------------------------------------

def year_range(visits):
    found = [v["year"] for v in visits]
    return list(range(min(found), max(found) + 1)) if found else []


def modalities_by_year(visits, listed, head, scope, name="modalities_by_year",
                       title="Which modalities the visits have, by year",
                       lead="share of visits each year with at least one acquisition of the modality"):
    per_year = Counter(v["year"] for v in visits)
    rows = []
    for m in listed:
        having = Counter(v["year"] for v in visits if v["modalities"].get(m))
        for y in year_range(visits):
            n = per_year[y]
            rows.append({"modality": m, "year": y, "visits": n, "with_modality": having[y],
                         "percent": percent(having[y], n) if n else ""})
    return Plot(name, "years", "modalities by year", title, subtitle(head, f"{lead} · {scope}"),
                ["modality", "year", "visits", "with_modality", "percent"], rows, "" if visits else "no visit")


def combinations(visits, listed, head, scope, every=False, name="combinations",
                 title="Modality combinations per visit"):
    counts = Counter("+".join(m for m in listed if v["modalities"].get(m)) or "none" for v in visits)
    ordered = sorted(counts, key=lambda c: (-counts[c], c))
    rows = [{"combination": c, "visits": counts[c], "combinations": ""} for c in ordered[:TOP_COMBINATIONS]]
    rows.append({"combination": "total", "visits": len(visits), "combinations": len(counts)})
    what = (f"the {len(listed)} modalities present" if every else
            join_words(listed) if len(listed) <= 4 else f"the {len(listed)} modalities listed")
    if len(counts) > TOP_COMBINATIONS:
        lead = f"the {TOP_COMBINATIONS} most common of {len(counts)} combinations of {what}"
    elif len(counts) == 1:
        lead = f"the one combination of {what} in these visits"
    else:
        lead = f"the {len(counts)} combinations of {what} in these visits"
    return Plot(name, "combinations", "modality combinations", title, subtitle(head, f"{lead} · {scope}"),
                ["combination", "visits", "combinations"], rows, "" if visits else "no visit")


def quality(visits, listed, head, scope, name="scan_quality",
            title="Scan quality: 3D or 2D, and native resolution (largest voxel side)",
            lead="each visit's best acquisition of the modality"):
    rows, totals = [], []
    for m in listed:
        bins = Counter(best_quality(u["quality"] for u in v["modalities"][m]) for v in visits
                       if v["modalities"].get(m))
        n = sum(bins.values())
        if n:
            totals.append(f"{n} {m}")
            rows += [{"modality": m, "bin": b, "visits": bins[b], "percent": percent(bins[b], n)}
                     for b in QUALITY_BINS]
    text = f"{lead} · {join_words(totals)} visits of {scope}" if totals else f"{lead} · {scope}"
    return Plot(name, "quality", "scan quality", title, subtitle(head, text),
                ["modality", "bin", "visits", "percent"], rows, "" if rows else "no visit has a listed modality")


def protocols(visits, listed, head, scope, chosen=False, name="protocols",
              title="Protocols: the sequence families of each modality"):
    rows, totals = [], []
    for m in listed:
        families = Counter(u["family"] or "unknown" for v in visits for u in v["modalities"].get(m, ()))
        n = sum(families.values())
        if not n:
            continue
        totals.append((m, n))
        ordered = sorted(families, key=lambda f: (-families[f], f))
        rows += [{"modality": m, "family": f, "units": families[f], "percent": percent(families[f], n)}
                 for f in ordered[:TOP_FAMILIES]]
        rest = sum(families[f] for f in ordered[TOP_FAMILIES:])
        if rest:
            rows.append({"modality": m, "family": "other", "units": rest, "percent": percent(rest, n)})
    share = "share of chosen scans" if chosen else "share of acquisitions (of volumes for maps and kept roles)"
    lead = f"{share}; past {TOP_FAMILIES} families, the rest are other"
    text = f"{lead} · {_totals(totals, chosen)} in {scope}" if totals else f"{lead} · {scope}"
    return Plot(name, "protocols", "protocols", title, subtitle(head, text), ["modality", "family", "units", "percent"],
                rows, "" if rows else "no acquisition of a listed modality")


def scanners_by_year(visits, head, scope, name="scanners_by_year", title="Visits per year, by scanner",
                     lead="scanner: manufacturer and field strength, the most common among the visit's series"):
    totals = Counter(v["scanner"] for v in visits)
    ordered = sorted(totals, key=lambda s: (-totals[s], s))
    shown = ordered[:TOP_SCANNERS]
    keys = shown + (["other"] if len(ordered) > TOP_SCANNERS else [])
    rows = []
    for y in year_range(visits):
        here = Counter(v["scanner"] if v["scanner"] in shown else "other" for v in visits if v["year"] == y)
        rows += [{"year": y, "scanner": k, "visits": here[k]} for k in keys]
    if len(ordered) > TOP_SCANNERS:
        lead += f"; past {TOP_SCANNERS} scanners, the rest are other"
    return Plot(name, "stacked_years", "scanners by year", title, subtitle(head, f"{lead} · {scope}"),
                ["year", "scanner", "visits"], rows, "" if visits else "no visit")


def _subject_days(visits):
    found = {}
    for v in visits:
        found.setdefault(v["subject"], []).append(v["day"])
    return {s: sorted(days) for s, days in found.items()}


def visits_follow_up(visits, head, scope, name="visits_follow_up", title="Visits and follow-up per subject"):
    days = _subject_days(visits)
    each = Counter(visits_bin(len(d)) for d in days.values())
    span = Counter(span_bin(d[-1] - d[0]) for d in days.values())
    rows = [{"panel": "visits each", "bin": b, "subjects": each[b]} for b in VISIT_BINS]
    rows += [{"panel": "first to last", "bin": b, "subjects": span[b]} for b in SPAN_LABELS]
    lead = "visits each subject has, and the time from each subject's first visit to the last"
    return Plot(name, "two_panels", "visits and follow-up", title, subtitle(head, f"{lead} · {scope}"),
                ["panel", "bin", "subjects"], rows, "" if days else "no subject")


# The scan sets (0.10.1): (name, the modalities besides a 3D T1, what the scans may be). A visit has a set when that
# one visit has a 3D acquisition of T1 (pre-contrast: identity splits off T1_POST) and an acquisition, 2D or 3D, of
# every other modality of the set (an SWI phase-only acquisition is no SWI unit). Set B is a subset of set A.
SCAN_SETS = (("3D T1 + FLAIR", ("FLAIR",), "T1 3D; FLAIR 2D or 3D"),
             ("3D T1 + FLAIR + SWI", ("FLAIR", "SWI"), "T1 3D; FLAIR and SWI 2D or 3D"))


def has_3d_t1(v):
    """Whether one visit has a 3D acquisition of the pre-contrast T1, whatever its size."""
    return any(u.get("acq") == "3D" for u in v["modalities"].get("T1", ()))


def visit_sets(v):
    """The names of the scan sets one visit has: a 3D T1 acquisition, and an acquisition of each other modality."""
    if not has_3d_t1(v):
        return []
    return [name for name, others, _ in SCAN_SETS if all(v["modalities"].get(m) for m in others)]


# The scan sets summarize --measure matches (0.11.0), widest first: (option key, name, the modalities besides a 3D T1).
# They nest at every visit: a visit with the last has the others.
MEASURE_SETS = (("t1", "3D T1", ()), ("t1_flair", SCAN_SETS[0][0], SCAN_SETS[0][1]),
                ("t1_flair_swi", SCAN_SETS[1][0], SCAN_SETS[1][1]))
MEASURE_SET_NAMES = {key: name for key, name, _ in MEASURE_SETS}


def measure_visit_sets(v):
    """The keys of the MEASURE_SETS one visit has."""
    if not has_3d_t1(v):
        return []
    return [key for key, _, others in MEASURE_SETS if all(v["modalities"].get(m) for m in others)]


def scan_set_days(visits):
    """{set name: {subject: the sorted day numbers of its visits with the set}}, whatever modalities are listed."""
    found = {name: {} for name, _, _ in SCAN_SETS}
    for v in visits:
        for name in visit_sets(v):
            found[name].setdefault(v["subject"], []).append(v["day"])
    return {name: {s: sorted(days) for s, days in subjects.items()} for name, subjects in found.items()}


def scan_set_counts(visits):
    """Each set's subjects, visits, visits each and first-to-last bins: the summary block and the plot's table."""
    found = []
    for name, days in scan_set_days(visits).items():
        found.append((name, {"subjects": len(days), "visits": sum(len(d) for d in days.values()),
                             "visits_each": Counter(visits_bin(len(d)) for d in days.values()),
                             "first_to_last": Counter(span_bin(d[-1] - d[0]) for d in days.values())}))
    return found


def scan_sets(visits, head, scope, name="scan_sets",
              title="Subjects with 3D T1 and FLAIR at one visit, with and without SWI", skipped=None, n_subjects=None):
    """Two panels as visits_follow_up, the two sets side by side in every bin, over each set's subjects. skipped (a
    select folder, 0.12.0): {set name: why it is not counted}, for a set with a modality select did not list; the plot
    then draws the other set alone, or is skipped when set A is."""
    skipped = skipped or {}
    counts = scan_set_counts(visits)
    rows = []
    for set_name, c in counts:
        if set_name in skipped:
            continue
        rows += [{"set": set_name, "panel": "visits each", "bin": b, "subjects": c["visits_each"][b]}
                 for b in VISIT_BINS]
        rows += [{"set": set_name, "panel": "first to last", "bin": b, "subjects": c["first_to_last"][b]}
                 for b in SPAN_LABELS]
    (a_name, a), (b_name, b) = ((n, c["subjects"]) for n, c in counts)
    subjects = len({v["subject"] for v in visits}) if n_subjects is None else n_subjects
    columns = ["set", "panel", "bin", "subjects"]
    if a_name in skipped:
        return Plot(name, "grouped_panels", "scan sets", title, subtitle(head, scope), columns, [], skipped[a_name])
    if b_name in skipped:
        lead = f"{a} of {plural(subjects, 'subject')} {'has' if a == 1 else 'have'} a visit with 3D T1 and FLAIR. " \
               f"T1 must be 3D; FLAIR can be 2D or 3D. {b_name} not counted: {skipped[b_name]}"
    else:
        lead = f"{a} of {plural(subjects, 'subject')} {'has' if a == 1 else 'have'} a visit with 3D T1 and FLAIR; " \
               f"{b} of them also {'has' if b == 1 else 'have'} SWI at such a visit. T1 must be 3D; FLAIR and SWI " \
               "can be 2D or 3D"
    return Plot(name, "grouped_panels", "scan sets", title, subtitle(head, f"{lead} · {scope}"), columns, rows,
                "" if a else "no visit has 3D T1 and FLAIR")


# ---- summarize --measure (0.11.0) --------------------------------------------------------------------------------
# The two plots take summarize.measure.counts(): column sums of each subject's flags, so a number here is a count of
# subjects and nothing else. The measure timeline holds dates, so it is drawn into data/ (summarize.measure).

MEASURE_SIDE_WORDS = {"either": "before or after it", "before": "on or before it", "after": "on or after it"}
MEASURE_SIDE_SHORT = {"either": "before or after", "before": "test on or before", "after": "test on or after"}


def _years_text(years):
    return f"{number(years)} y"


def measure_rule(s):
    """The rule in words, for the summary block and the plots' subtitles."""
    return f"a test within {s['main']} days of the later visit, {MEASURE_SIDE_WORDS[s['side']]}; both visits have " \
           "the scans; the earlier visit is the subject's first with them and needs no test"


def measure_spans_words(s):
    """'3 y = 1095 d, 5 y = 1826 d', or '' for no span but 0."""
    return ", ".join(f"{_years_text(y)} = {d} d" for y, d in zip(s["min_years"], s["min_days"]) if y)


def measure_pairs(m, head, scope, skip=""):
    """Three panels, the sets side by side in each: the funnel (every subject, those with 1+ and 2+ visits with the
    set, then those who qualify at each window, widest first), the span from the earlier visit to the later at the
    main window, and the subjects who qualify at other windows, the given ones marked."""
    s = m["settings"]
    rows = []
    for c in m["sets"]:
        steps = [("all subjects", c["subjects"]), ("1+ visits", c["visits_1plus"]), ("2+ visits", c["visits_2plus"])]
        steps += [(f"test within {w} d", c["windows"][w]) for w in s["widest"]]
        rows += [{"set": c["name"], "panel": "funnel", "bin": b, "subjects": n} for b, n in steps]
        rows += [{"set": c["name"], "panel": "span", "bin": b, "subjects": c["spans"][b]} for b in SPAN_LABELS]
        rows += [{"set": c["name"], "panel": "windows", "bin": f"{w} d", "subjects": c["windows"][w]}
                 for w in s["sensitivity"]]
    data = {"panel": "panel", "bin": "bin", "share_y": False,
            "titles": {"funnel": "Visits with the scans, then a test", "span": f"Span at {s['main']} d, earlier to "
                       "later visit", "windows": f"At other windows, {MEASURE_SIDE_SHORT[s['side']]}"},
            "marked": {"windows": [f"{w} d" for w in s["windows"]]}}
    return Plot("measure_pairs", "grouped_steps", f"{s['name']} pairs",
                f"{s['name']}: subjects with two MRI visits with the scans and a test near the later one",
                subtitle(head, f"{measure_rule(s)} · {scope}"), ["set", "panel", "bin", "subjects"], rows, skip, data)


def measure_spans(m, head, scope, skip=""):
    """One panel per minimum span, on a shared y axis: two visits with the set at least the span apart (no test
    needed), then those whose later visit has a test within each window, widest first; one bar per set."""
    s = m["settings"]
    rows, titles = [], {}
    for c in m["sets"]:
        for ms in c["min_spans"]:
            y = number(ms["years"])
            titles[y] = "Two visits, any span" if not ms["years"] else \
                f"At least {y} year{'' if ms['years'] == 1 else 's'} apart"
            first = "2 visits, any span" if not ms["years"] else f"2 visits {y}+ y apart"
            rows.append({"set": c["name"], "min_years": y, "min_days": ms["days"], "step": first,
                         "subjects": ms["pair"]})
            rows += [{"set": c["name"], "min_years": y, "min_days": ms["days"], "step": f"and a test within {w} d",
                      "subjects": ms["windows"][w]} for w in s["widest"]]
    spans = measure_spans_words(s)
    lead = f"both visits have the scans; the later visit has a test within the window, " \
           f"{MEASURE_SIDE_WORDS[s['side']]}; the earlier visit needs no test. The first bars need no test: the " \
           "first and last visits with the scans are at least the span apart" + (f" ({spans})" if spans else "")
    data = {"panel": "min_years", "bin": "step", "share_y": True, "titles": titles, "marked": {}}
    return Plot("measure_spans", "grouped_steps", f"{s['name']} spans",
                f"{s['name']}: subjects with MRI visits years apart and a test near the later one",
                subtitle(head, f"{lead} · {scope}"), ["set", "min_years", "min_days", "step", "subjects"], rows, skip,
                data)


def measure_plots(m, head, scope, skip):
    """summarize --measure's two plots, after the study plots."""
    return [measure_pairs(m, head, scope, skip), measure_spans(m, head, scope, skip)]


def gap_rows(gaps_days):
    """1-month bins from 0 to the longest gap rounded up to 6 months; past GAP_FOLD_MONTHS one open bin."""
    months = [d / MONTH_DAYS for d in gaps_days]
    if not months:
        return []
    top = max(months)
    end = GAP_FOLD_MONTHS if top >= GAP_FOLD_MONTHS else 6 * (math.floor(top / 6) + 1)
    counts = Counter(min(math.floor(m), end) for m in months)
    rows = [{"kind": "bin", "from_months": k, "to_months": k + 1, "gaps": counts[k]} for k in range(end)]
    if top >= GAP_FOLD_MONTHS:
        rows.append({"kind": "bin", "from_months": GAP_FOLD_MONTHS, "to_months": "", "gaps": counts[end]})
    return rows


def visit_gaps(visits, head, scope, name="gaps", title="Gaps between a subject's consecutive visits"):
    days = _subject_days(visits)
    gaps = [b - a for d in days.values() for a, b in zip(d, d[1:])]
    several = sum(len(d) > 1 for d in days.values())
    lead = f"{plural(len(gaps), 'gap')} in {plural(several, 'subject')} with two or more visits"
    return Plot(name, "gaps", "gaps", title, subtitle(head, f"{lead} · {scope}"), GAP_COLUMNS, gap_rows(gaps),
                "" if gaps else "no subject has two visits")


def study_plots(visits, listed, head, scope, every=False, chosen=False, has_family=True, skipped=None,
                n_subjects=None):
    """summarize's eight plots. chosen: a select folder's visits (0.12.0), whose units are its chosen scans; then a
    selection.csv with no family column (before 0.8.0) skips the protocols, and skipped names the scan sets with a
    modality select did not list."""
    if not chosen:
        return [modalities_by_year(visits, listed, head, scope), combinations(visits, listed, head, scope, every),
                quality(visits, listed, head, scope), protocols(visits, listed, head, scope),
                scanners_by_year(visits, head, scope), visits_follow_up(visits, head, scope),
                scan_sets(visits, head, scope), visit_gaps(visits, head, scope)]
    found = [modalities_by_year(visits, listed, head, scope,
                                lead="share of visits each year with a chosen scan of the modality"),
             combinations(visits, listed, head, scope, every),
             quality(visits, listed, head, scope, lead="the chosen scan of each visit"),
             protocols(visits, listed, head, scope, True),
             scanners_by_year(visits, head, scope,
                              lead="scanner: manufacturer and field strength, the most common among the visit's "
                                   "chosen scans"),
             visits_follow_up(visits, head, scope),
             scan_sets(visits, head, scope, skipped=skipped, n_subjects=n_subjects), visit_gaps(visits, head, scope)]
    if not has_family:
        found[3].skip = found[3].skip or "selection.csv has no family column"
    return found


def chain_plots(visits, listed, head, scope, skip, has_family=True, chosen=False):
    """The plots of the chain visits of the subjects who qualify now (0.12.0; the cohort command's scans_* plots):
    summarize's builders, other names and words. chosen: a select folder's chosen scans; else the master's
    acquisitions."""
    prefix = "The qualifying chains: "
    what = "a chosen scan" if chosen else "an acquisition"
    found = [modalities_by_year(visits, listed, head, scope, "chain_modalities_by_year", prefix + "modalities by year",
                                f"share of chain visits each year with {what} of the modality"),
             combinations(visits, listed, head, scope, name="chain_combinations",
                          title=prefix + "modality combinations per visit"),
             quality(visits, listed, head, scope, "chain_quality", prefix + "3D or 2D, and native resolution",
                     "the chosen scan of each chain visit" if chosen else "each chain visit's best acquisition"),
             protocols(visits, listed, head, scope, chosen, "chain_protocols", prefix + "sequence families"),
             scanners_by_year(visits, head, scope, "chain_scanners_by_year", prefix + "visits per year, by scanner",
                              "scanner: manufacturer and field strength, the most common among the "
                              + ("chosen scans" if chosen else "visit's series"))]
    for plot in found:
        plot.label = "the chains' scans"
        plot.skip = skip or plot.skip
    if not has_family and not skip:
        found[3].skip = "selection.csv has no family column"
        found[3].label = "the chains' protocols"
    return found


# ---- the plots across visits (summarize.longitudinal; the cohort command's until 0.11.0) ----------------------------
# A lane is one subject in scope: {"row": its data/subjects.csv row, "group": a GROUPS name ("" without criteria),
# "follow": years from the first to the last visit in scope, "chain": (from, to) years of the qualifying chain or None,
# "after": the same for the chain after review (None on the master data), "visits": [{"x": years, "not_ready": bool,
# "cells": [filled|pale|outline|empty per modality]}]}.

def _span(lane):
    for key in ("chain", "after"):
        if lane[key]:
            return lane[key][1] - lane[key][0]
    return lane["follow"]


def overview(lanes, head):
    ordered = sorted(lanes, key=lambda lane: (GROUPS.index(lane["group"]), -_span(lane), lane["row"]))
    rows = []
    for lane in ordered:
        chain, after = lane["chain"] or ("", ""), lane["after"] or ("", "")
        rows.append({"row": lane["row"], "group": lane["group"], "follow_up_years": lane["follow"],
                     "chain_from_years": chain[0], "chain_to_years": chain[1], "after_from_years": after[0],
                     "after_to_years": after[1]})
    text = f"{plural(len(lanes), 'subject')} in scope, one thin row each, grouped by result, then by span; x is " \
           "years since the subject's first visit"
    return Plot("overview", "overview", "overview", "Every subject at a glance", subtitle(head, text),
                ["row", "group", "follow_up_years", "chain_from_years", "chain_to_years", "after_from_years",
                 "after_to_years"], rows, "" if lanes else "no subject in scope")


def funnel(n_scope, fail, now, after, min_visits, interval_words, span_words, head):
    """In scope, then minus each failure reason in the chain search's order, a step only for a criterion that was
    set. The last criterion's bar is the subjects who qualify now. after: up to how many could after review, or None
    on the master data, which has nothing pending (0.12.0): no after-review row."""
    steps = [("subjects in scope", n_scope)]
    left = n_scope - fail.get("no_qualifying_visit", 0)
    steps.append(("with a qualifying visit", left))
    if min_visits > 1:
        left -= fail.get("too_few_visits", 0)
        steps.append((f"with {min_visits}+ qualifying visits", left))
    if interval_words:
        left -= fail.get("intervals", 0)
        steps.append((f"with each gap {interval_words}", left))
    if span_words:
        left -= fail.get("span", 0)
        steps.append((f"spanning at least {span_words}", left))
    rows = [{"step": name, "subjects": n} for name, n in steps]
    rows.append({"step": "qualify now", "subjects": now})
    if after is not None:
        rows.append({"step": "up to, after review", "subjects": after})
    words = [f"{n_scope} subjects in scope"] + [f"{n} {name}" for name, n in steps[1:-1]]
    text = ", ".join(words + [f"{now} qualify now"] + ([f"up to {after} after review"] if after is not None else []))
    return Plot("funnel", "funnel", "funnel", "How the criteria narrow the cohort", subtitle(head, text),
                ["step", "subjects"], rows, "" if n_scope else "no subject in scope")


def _span_step(days):
    """The first step of SPAN_STEP_YEARS at or past this many days."""
    return math.ceil(days / YEAR_DAYS / SPAN_STEP_YEARS - 1e-9)


def sensitivity(day_lists, min_visits, lo, hi, given_span, span_words, now, head, interval_words):
    """Subjects qualifying now against the minimum span, in steps of SPAN_STEP_YEARS, for --min-visits N, N+1 and
    N+2, with the intervals as given; the N+1 and N+2 lines only when someone qualifies on them at span 0.
    day_lists: each subject's qualifying day numbers, sorted.

    The steps run from 0 to one step past the first where every drawn line is 0, or to the step of the --min-span
    marker when that is later, and never past the longest span (0.10.1): the table keeps the rows the plot draws."""
    from ..summarize import chain
    longest = max((d[-1] - d[0] for d in day_lists if d), default=0)
    two = any(len(d) > 1 for d in day_lists)
    steps = _span_step(longest)
    grid = [(k * SPAN_STEP_YEARS, chain.bound_days(k * SPAN_STEP_YEARS * YEAR_DAYS, True)) for k in range(steps + 1)]
    counts = {}
    for n in (min_visits, min_visits + 1, min_visits + 2):
        line = [sum(chain.best_chain(d, n, lo, hi, days)[0] is not None for d in day_lists) for _, days in grid]
        if line[0] or n == min_visits:
            counts[n] = line
    shown = list(counts)
    marker = given_span or 0
    zero = next((k for k in range(len(grid)) if not any(counts[n][k] for n in shown)), steps)
    grid = grid[:min(steps, max(zero + 1, _span_step(marker))) + 1]
    columns = ["kind", "min_span_years", "min_span_days"] + [f"visits_{n}" for n in (min_visits, min_visits + 1,
                                                                                     min_visits + 2)]
    rows = [dict({"kind": "line", "min_span_years": y, "min_span_days": days},
                 **{f"visits_{n}": counts[n][k] for n in shown}) for k, (y, days) in enumerate(grid)]
    rows.append({"kind": "marker", "min_span_years": years(marker), "min_span_days": marker,
                 f"visits_{min_visits}": now})
    gaps = f"each gap {interval_words} as given" if interval_words else "no interval limits"
    span = f"--min-span {span_words}" if given_span else "no --min-span"
    text = f"{gaps}; one line per minimum number of qualifying visits; marker: {span}, {plural(now, 'subject')}"
    return Plot("sensitivity", "sensitivity", "sensitivity", "How many subjects qualify as the minimum span grows",
                subtitle(head, text), columns, rows,
                "" if two else "no subject has two qualifying visits")


def qualifying_gaps(day_lists, lo, hi, window_words, head):
    gaps = [b - a for d in day_lists for a, b in zip(d, d[1:])]
    rows = gap_rows(gaps)
    if gaps and (lo is not None or hi is not None):
        inside = sum((lo or 0) <= g <= (hi if hi is not None else math.inf) for g in gaps)
        rows.append({"kind": "window", "from_days": lo if lo is not None else 0,
                     "to_days": hi if hi is not None else "", "inside": inside, "total": len(gaps)})
        text = f"{plural(len(gaps), 'gap')}; shaded: the {window_words} window, holding " \
               f"{share_text(inside, len(gaps))} of the gaps"
    else:
        text = f"{plural(len(gaps), 'gap')}; no interval window set"
    return Plot("qualifying_gaps", "gaps", "qualifying gaps", "Gaps between a subject's consecutive qualifying visits",
                subtitle(head, text), GAP_COLUMNS, rows, "" if gaps else "no subject has two qualifying visits")


def timelines(lanes, plotted, head, window_words, kind="derivative", criteria=True):
    """The subject timelines of every subject in scope (0.12.0): in subjects.csv order without criteria; with them
    grouped as the overview groups them (GROUPS), each group in subjects.csv order. kind (master or derivative) picks
    the legend. No table: data/visits.csv and data/subjects.csv hold its rows."""
    if criteria:
        drawn = sorted(lanes, key=lambda lane: (GROUPS.index(lane["group"]), lane["row"]))
    else:
        drawn = sorted(lanes, key=lambda lane: lane["row"])
    groups = Counter(lane["group"] for lane in drawn)
    longest = max((lane["follow"] for lane in drawn), default=0)
    x_max = max(1, math.ceil(longest - 1e-9))
    data = {"lanes": drawn, "plotted": list(plotted), "x_max": x_max, "now": groups["qualifies"],
            "after": groups["after review"], "rest": len(drawn) - groups["qualifies"] - groups["after review"],
            "head": list(head), "window": window_words, "kind": kind, "criteria": criteria}
    return Plot("timelines", "timelines", "timelines", "Subject timelines", "", None, [],
                "" if drawn else "no subject in scope", data)
