"""Every plot's table, title, subtitle and skip reason (0.10.0). Pure functions: no matplotlib, no I/O.

The drawing code (draw.py) reads only a plot's table rows, so each tables/<name>.csv holds exactly the numbers its
plot draws. No table holds a subject ID, a session date or a path: calendar time is the year, time across a subject's
sessions is years since the first or a gap in months, and a subject in the overview is its row number in
data/subjects.csv. The timelines' lanes (no table) also carry each subject's ID and day numbers, for the copy in plots/
labelled by subject ID on calendar years (0.17.0); plots/deidentified/'s copy reads neither.

The study plots (summarize's, over the master data or a select folder, and the plots of the chain visits) take visit
records:
    {"subject": an internal key, "day": a day number, "year": int, "scanner": a describe.scanner_label,
     "modalities": {modality: [unit, ...]}}, unit = {"quality": a describe.QUALITY_BINS bin, "family": str}, and in
    summarize's records also "acq": the acquisition type (2D, 3D or ""), which the scan sets read. On a select folder
    (0.12.0) a unit is a chosen or kept scan (summarize.derivative). The records carry more keys for summarize's data/
    files (summarize.data); no plot reads them.

0.24.0, the owner's words: a session is one subject's scans on one date (a "visit" until 0.23.0) and one prepared
upload of the pipeline an upload (a "session" until 0.23.0), in every title, subtitle, label, table column and table
word; the code keeps its own names (visit records, visits_follow_up). Every plot's subtitle starts with summarize's head
lines: the Included line, then on a select folder "Select: ..." and with criteria "Criteria: ...". The data set's
scope is in the Included line, so summarize gives the study and measure plots no scope ("") and their leads end with
their own counts (_lead). A figure with two or more data panels has a letter per panel (letters): Plot.data["letters"]
{panel: letter} in reading order, which draw.py draws before each panel's title and the subtitle uses to name a panel.

0.24.1: a subtitle that names panels by letter starts each lettered part on its own line (after the plot's own lead
line, when it has one), so style.subtitle_lines' wrap never leaves a letter at the end of a line; a note that names no
panel takes a line of its own after them. A lead no longer starts with a count that is, by construction, the Included
line's own number (the study's sessions or subjects): modality_combinations, scan_sets, select_outcomes, overview and
funnel. Every count that can differ from it stays, such as the chain plots' scope and each modality's count.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import math

from ..describe import (FOLLOW_LABELS, LONG_FOLLOW_LABELS, LONG_VISIT_BINS, QUALITY_BINS, SPAN_STEPS, VISIT_BINS,
                        best_quality, follow_bin, join_words, number, plural, share_text, visits_bin)
from ..selection import identity, rules

MONTH_DAYS = 30.4375
YEAR_DAYS = 365.25
TOP_FAMILIES = 5
TOP_SCANNERS = 4
GAP_FOLD_MONTHS = 120
SPAN_STEP_YEARS = 0.25
GROUPS = ("qualifies", "after review", "span", "intervals", "too few sessions", "no qualifying session")
REASON_GROUP = {"span": "span", "intervals": "intervals", "too_few_visits": "too few sessions",
                "no_qualifying_visit": "no qualifying session"}
GAP_COLUMNS = ["kind", "from_months", "to_months", "gaps", "from_days", "to_days", "inside", "total"]


@dataclass
class Plot:
    name: str  # plots/<name>.png and tables/<name>.csv
    kind: str  # the draw function (draw.DRAW, or timelines)
    label: str  # its name in the summary's Plots line
    title: str
    subtitle: str
    columns: list | None  # None: no table (the timelines: data/sessions.csv and data/subjects.csv hold their rows)
    rows: list
    skip: str = ""  # why it is not drawn; "" when it is
    data: dict = field(default_factory=dict)  # the timelines' lanes (no table); grouped_steps' display settings;
    # the panels' letters (0.24.0, letters)


def percent(part, whole):
    return round(100 * part / whole, 1) if whole else 0.0


def years(days):
    return round(days / YEAR_DAYS, 2)


def subtitle(head, text):
    return "\n".join(list(head) + [text])


def _lead(lead, scope):
    """A subtitle's last line: the plot's lead, then ' · ' and the scope when there is one (0.24.0: summarize's study
    and measure plots have none, the Included line says it; the chain plots keep theirs)."""
    return f"{lead} · {scope}" if scope else lead


def letters(panels):
    """{panel: letter} (0.24.0): A, B, C, ... in the order given, the panels drawn in reading order (left to right,
    then top to bottom); {} for a single panel, which has no letter."""
    panels = list(panels)
    return {panel: chr(ord("A") + k) for k, panel in enumerate(panels)} if len(panels) > 1 else {}


def letter_run(found):
    """'B', 'B and D', 'B, D and F', 'B, D, ..., N': some panels' letters, in order, for a subtitle."""
    found = list(found)
    return join_words(found) if len(found) <= 3 else f"{found[0]}, {found[1]}, ..., {found[-1]}"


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


# The scan sets (0.10.1; six since 0.12.0, seven since 0.15.0), in this order everywhere: (key, name, the modalities
# besides a 3D T1, what the scans may be). A visit has a set when that one visit has a 3D acquisition of T1
# (pre-contrast: identity splits off T1_POST) and an acquisition, 2D or 3D, of every other modality of the set (an SWI
# phase-only acquisition is no SWI unit). The sets that add a modality to 3D T1 + FLAIR are each inside it, and not
# inside each other. 3D T1 + FLAIR + T1_POST (0.15.0) is last, so the six keep their order and colours everywhere.
SCAN_SETS = (("t1", "3D T1", (), "T1 3D"),
             ("t1_flair", "3D T1 + FLAIR", ("FLAIR",), "T1 3D; FLAIR 2D or 3D"),
             ("t1_flair_t2", "3D T1 + FLAIR + T2", ("FLAIR", "T2"), "T1 3D; FLAIR and T2 2D or 3D"),
             ("t1_flair_swi", "3D T1 + FLAIR + SWI", ("FLAIR", "SWI"), "T1 3D; FLAIR and SWI 2D or 3D"),
             ("t1_flair_dwi", "3D T1 + FLAIR + DWI", ("FLAIR", "DWI"), "T1 3D; FLAIR 2D or 3D; DWI"),
             ("t1_flair_qsm", "3D T1 + FLAIR + QSM", ("FLAIR", "QSM"), "T1 3D; FLAIR and QSM 2D or 3D"),
             ("t1_flair_t1post", "3D T1 + FLAIR + T1_POST", ("FLAIR", "T1_POST"), "T1 3D; FLAIR and T1_POST 2D or 3D"))
SET_NAMES = {key: name for key, name, _, _ in SCAN_SETS}
# summarize --measure's sets (0.11.0) are the same seven: (key, name, the modalities besides a 3D T1).
MEASURE_SETS = tuple((key, name, others) for key, name, others, _ in SCAN_SETS)
MEASURE_SET_NAMES = SET_NAMES
THREE_D = frozenset(rules.THREE_D_ROLES)


def has_3d_t1(v):
    """Whether one visit has a 3D acquisition of the pre-contrast T1, whatever its size."""
    return any(u.get("acq") == "3D" for u in v["modalities"].get("T1", ()))


def visit_sets(v):
    """The keys of the scan sets one visit has, in SCAN_SETS order: a 3D T1 acquisition, and an acquisition of each
    other modality."""
    if not has_3d_t1(v):
        return []
    return [key for key, _, others, _ in SCAN_SETS if all(v["modalities"].get(m) for m in others)]


measure_visit_sets = visit_sets  # summarize --measure's name for it (0.11.0)


def scan_set_days(visits):
    """{set key: {subject: the sorted day numbers of its visits with the set}}, whatever modalities are listed."""
    found = {key: {} for key, _, _, _ in SCAN_SETS}
    for v in visits:
        for key in visit_sets(v):
            found[key].setdefault(v["subject"], []).append(v["day"])
    return {key: {s: sorted(days) for s, days in subjects.items()} for key, subjects in found.items()}


def scan_set_counts(visits):
    """Each set's (key, counts): its subjects, visits, visits each and first-to-last bins (describe.VISIT_BINS and
    FOLLOW_LABELS), for the summary blocks and the scan_sets plot."""
    found = []
    for key, days in scan_set_days(visits).items():
        found.append((key, {"subjects": len(days), "visits": sum(len(d) for d in days.values()),
                            "visits_each": Counter(visits_bin(len(d)) for d in days.values()),
                            "first_to_last": Counter(follow_bin(len(d), d[-1] - d[0]) for d in days.values())}))
    return found


# modality_combinations (0.12.0): a bar per scan set's modalities, whatever --modalities lists. A visit counts in a bar
# when it has an acquisition of each of its modalities, 3D T1 or not ("at least": a visit with T1, FLAIR and T2 counts
# in the first three bars), in one of these parts. The first two parts of a bar are the visits with its scan set.
COMBINATION_PARTS = ("all 3D", "3D T1, another only 2D", "no 3D T1")


def combination_part(v, others):
    """The part of a bar a visit is in: all 3D (a 3D T1, and a 3D acquisition of each other modality of the bar that
    can be 3D, rules.THREE_D_ROLES; DWI never is), 3D T1 with another modality 2D only, or no 3D T1 (2D, or an
    unknown acquisition type)."""
    if not has_3d_t1(v):
        return COMBINATION_PARTS[2]
    if all(any(u.get("acq") == "3D" for u in v["modalities"][m]) for m in others if m in THREE_D):
        return COMBINATION_PARTS[0]
    return COMBINATION_PARTS[1]


def combination_label(others):
    return " + ".join(("T1", *others))


def modality_combinations(visits, head, scope, chosen=False, skipped=None, name="modality_combinations",
                          title="Sessions with the modalities of each scan set, 3D or 2D"):
    """A bar per scan set, fixed (seven since 0.15.0): the sessions with an acquisition (or chosen scan) of every
    modality of a scan set, each split by combination_part. skipped (a select folder): {set key: why}, for a set with
    a modality select did not list; its bar is left out and named."""
    skipped = skipped or {}
    rows, left_out = [], []
    for key, set_name, others, _ in SCAN_SETS:
        if key in skipped:
            left_out.append(f"{combination_label(others)} not counted: {skipped[key]}")
            continue
        having = [v for v in visits if v["modalities"].get("T1") and all(v["modalities"].get(m) for m in others)]
        parts = Counter(combination_part(v, others) for v in having)
        for part in COMBINATION_PARTS:
            if part == COMBINATION_PARTS[1] and not others:
                continue  # the T1 bar has two parts
            rows.append({"combination": combination_label(others), "set": key, "part": part, "sessions": parts[part],
                         "percent": percent(parts[part], len(visits))})
    unit = "chosen scan" if chosen else "acquisition"
    # 0.24.1: no count first ("N sessions; a session counts ..." until 0.24.0): the study's is the Included line's, and
    # the chain copy's is in its scope, which ends the line. 0.26.0: the owner's shorter lead, word for word (until
    # 0.24.1 it also said that the bars nest only from T1 to T1 + FLAIR, and that the DWI bar's all-3D part can be
    # larger than T1 + FLAIR + T2's); "acquisition type" stays on a select folder, as it did.
    lead = f"A session counts in every bar whose modalities it has (at least one {unit} of each). All 3D: every " \
           f"modality of the bar that can be 3D has a 3D {unit} (DWI never does, so its bar needs only T1 and FLAIR " \
           "in 3D); an unknown acquisition type counts as 2D. The first two parts of a bar are the sessions with its " \
           "scan set."
    if left_out:
        lead += " " + "; ".join(left_out)
    reason = "no session" if not visits else "no session has a T1" if not any(r["sessions"] for r in rows) else ""
    return Plot(name, "stacked_bars", "modality combinations", title, subtitle(head, _lead(lead, scope)),
                ["combination", "set", "part", "sessions", "percent"], rows, skipped.get("t1", "") or reason)


def quality(visits, listed, head, scope, name="scan_quality",
            title="Scan quality: 3D or 2D, and native resolution (largest voxel side)",
            lead="each session's best acquisition of the modality"):
    rows, totals = [], []
    for m in listed:
        bins = Counter(best_quality(u["quality"] for u in v["modalities"][m]) for v in visits
                       if v["modalities"].get(m))
        n = sum(bins.values())
        if n:
            totals.append(f"{n} {m}")
            rows += [{"modality": m, "bin": b, "sessions": bins[b], "percent": percent(bins[b], n)}
                     for b in QUALITY_BINS]
    own = f"{join_words(totals)} sessions" + (f" of {scope}" if scope else "") if totals else scope
    text = _lead(lead, own)
    return Plot(name, "quality", "scan quality", title, subtitle(head, text),
                ["modality", "bin", "sessions", "percent"], rows, "" if rows else "no session has a listed modality")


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
    own = _totals(totals, chosen) + (f" in {scope}" if scope else "") if totals else scope
    text = _lead(lead, own)
    return Plot(name, "protocols", "protocols", title, subtitle(head, text), ["modality", "family", "units", "percent"],
                rows, "" if rows else "no acquisition of a listed modality",
                {"letters": letters(m for m, _ in totals)})


def scanners_by_year(visits, head, scope, name="scanners_by_year", title="Sessions per year, by scanner",
                     lead="scanner: manufacturer and field strength, the most common among the session's series"):
    totals = Counter(v["scanner"] for v in visits)
    ordered = sorted(totals, key=lambda s: (-totals[s], s))
    shown = ordered[:TOP_SCANNERS]
    keys = shown + (["other"] if len(ordered) > TOP_SCANNERS else [])
    rows = []
    for y in year_range(visits):
        here = Counter(v["scanner"] if v["scanner"] in shown else "other" for v in visits if v["year"] == y)
        rows += [{"year": y, "scanner": k, "sessions": here[k]} for k in keys]
    if len(ordered) > TOP_SCANNERS:
        lead += f"; past {TOP_SCANNERS} scanners, the rest are other"
    return Plot(name, "stacked_years", "scanners by year", title, subtitle(head, _lead(lead, scope)),
                ["year", "scanner", "sessions"], rows, "" if visits else "no session")


def _subject_days(visits):
    found = {}
    for v in visits:
        found.setdefault(v["subject"], []).append(v["day"])
    return {s: sorted(days) for s, days in found.items()}


def visits_follow_up(visits, head, scope, name="sessions_follow_up", title="Sessions and follow-up per subject"):
    """Subjects by sessions and by first-to-last span: panels A and B (0.24.0; visits_follow_up until 0.23.0), stacked
    since 0.26.0. Since 0.26.0 both run to 20+ (describe.LONG_VISIT_BINS: 1 to 19, then 20+; LONG_FOLLOW_LABELS: one
    session, then one-year bins to 20+ y); until 0.24.1 to 10+, as the summary's blocks and the scan sets still do."""
    days = _subject_days(visits)
    each = Counter(visits_bin(len(d), 20) for d in days.values())
    span = Counter(follow_bin(len(d), d[-1] - d[0], LONG_FOLLOW_LABELS) for d in days.values())
    rows = [{"panel": "sessions each", "bin": b, "subjects": each[b]} for b in LONG_VISIT_BINS]
    rows += [{"panel": "first to last", "bin": b, "subjects": span[b]} for b in LONG_FOLLOW_LABELS]
    marks = letters(["sessions each", "first to last"])
    lead = f"{marks['sessions each']}: sessions per subject\n{marks['first to last']}: years from each subject's " \
           "first session to the last"  # 0.24.1: a line per letter
    return Plot(name, "two_panels", "sessions and follow-up", title, subtitle(head, _lead(lead, scope)),
                ["panel", "bin", "subjects"], rows, "" if days else "no subject", {"letters": marks})


AT_LEAST = tuple(range(1, 21))  # sessions_at_least's bars: 1+ to 20+ sessions (0.26.0)


def sessions_at_least(visits, head, scope, name="sessions_at_least", title="Subjects with at least N sessions"):
    """One bar per AT_LEAST step (0.26.0): the subjects with at least that many sessions, so the bars never rise; the
    subjects of sessions_follow_up, counted "at least" (its 20+ bar is panel A's 20+)."""
    days = _subject_days(visits)
    rows = [{"bin": f"{n}+", "subjects": sum(len(d) >= n for d in days.values())} for n in AT_LEAST]
    lead = "Each bar counts the subjects with at least that many sessions"
    return Plot(name, "at_least", "sessions at least", title, subtitle(head, _lead(lead, scope)), ["bin", "subjects"],
                rows, "" if days else "no subject")


def scan_sets(visits, head, scope, name="scan_sets", title="Subjects with each scan set at one session",
              skipped=None):
    """The scan sets (0.12.0; seven since 0.15.0): one bar per set, its subjects with at least one session with it;
    then one row per set, in its colour, with its subjects by sessions with the set (1 to 9, then 10+) and by the span
    from their first such session to their last (one session, then one-year bins). skipped (a select folder): {set key:
    why}, for a set with a modality select did not list; it is left out and named, and the plot is skipped when every
    set is. The letters (0.24.0): A the top panel, then each set's row, left then right: the panels drawn only.
    0.24.1: the subtitle's lead line, then a line per lettered part, then the sets left out; no count of the subjects
    first (the Included line's, passed as n_subjects until 0.24.0)."""
    skipped = skipped or {}
    counts = scan_set_counts(visits)
    rows = []
    for key, c in counts:
        if key in skipped:
            continue
        set_name = SET_NAMES[key]
        rows.append({"set": set_name, "panel": "subjects", "bin": "", "subjects": c["subjects"]})
        rows += [{"set": set_name, "panel": "sessions each", "bin": b, "subjects": c["visits_each"][b]}
                 for b in VISIT_BINS]
        rows += [{"set": set_name, "panel": "first to last", "bin": b, "subjects": c["first_to_last"][b]}
                 for b in FOLLOW_LABELS]
    columns = ["set", "panel", "bin", "subjects"]
    if len(skipped) == len(SCAN_SETS):
        return Plot(name, "set_rows", "scan sets", title, subtitle(head, scope), columns, [], skipped["t1"])
    drawn = [SET_NAMES[key] for key, _ in counts if key not in skipped]
    marks = letters(["subjects"] + [(set_name, panel) for set_name in drawn
                                    for panel in ("sessions each", "first to last")])
    left = [marks[(set_name, "sessions each")] for set_name in drawn]
    right = [marks[(set_name, "first to last")] for set_name in drawn]
    if len(drawn) == 1:
        rows_words = f"{left[0]}: its subjects by their sessions with it\n{right[0]}: from their first such session " \
                     "to the last"
    else:
        rows_words = f"{left[0]} to {right[-1]}: one row per set: on the left ({letter_run(left)}) its subjects by " \
                     f"their sessions with the set, on the right ({letter_run(right)}) from their first such session " \
                     "to the last"
    lead = "A session has a set when it has a 3D T1 and an acquisition, 2D or 3D, of each other modality of the set " \
           f"(a phase-only SWI is no SWI)\n{marks['subjects']}: subjects with at least one such session\n{rows_words}"
    left_out = [f"{SET_NAMES[key]} not counted: {why}" for key, why in skipped.items()]
    if left_out:
        lead += "\n" + "; ".join(left_out)
    total = sum(r["subjects"] for r in rows if r["panel"] == "subjects")
    return Plot(name, "set_rows", "scan sets", title, subtitle(head, _lead(lead, scope)), columns, rows,
                "" if total else "no session has a 3D T1", {"letters": marks})


# ---- summarize --measure (0.11.0) --------------------------------------------------------------------------------
# The plots take summarize.measure.counts(): column sums of each subject's flags, so a number here is a count of
# subjects and nothing else. Since 0.12.0 there is one measure_pairs figure per scan set and one measure_spans figure
# per minimum span. The measure timeline holds subject IDs and dates, so it is drawn into plots/ beside the timelines
# labelled by subject ID, never into plots/deidentified/ (0.17.0; into data/ until 0.16.1; summarize.measure).

MEASURE_SIDE_WORDS = {"either": "before or after it", "before": "on or before it", "after": "on or after it"}
MEASURE_SIDE_SHORT = {"either": "before or after", "before": "test on or before", "after": "test on or after"}
# The funnel's bars, the owner's words: all subjects, then 1+ to 5+ sessions with the set (0.13.0: 3+ to 5+ join, and
# the test windows leave the funnel for the windows panel, which has them all).
FUNNEL_WORDS = ("all subjects",) + tuple(f"{n}+ sessions w/ scan set" for n in range(1, 6))
FUNNEL_KEYS = ("subjects",) + tuple(f"visits_{n}plus" for n in range(1, 6))


def _years_text(years):
    return f"{number(years)} y"


def measure_rule(s):
    """The rule in words, for the summary block and the plots' subtitles."""
    return f"a test within {s['main']} days of the later session, {MEASURE_SIDE_WORDS[s['side']]}; both sessions " \
           "have the scans; the earlier session is the subject's first with them and needs no test"


def measure_spans_words(s):
    """'3 y = 1095 d, 5 y = 1826 d', or '' for no span but 0."""
    return ", ".join(f"{_years_text(y)} = {d} d" for y, d in zip(s["min_years"], s["min_days"]) if y)


def span_title(s):
    """The span panel's title (0.17.0), on one line in the narrowest panel the options allow: 'Years apart, at 90
    d', the earlier and the later visit's, at the main window; the bars' labels (any, 1+ y, ...) say that it counts
    "at least". Until 0.16.1 'Span at 90 d, earlier to later visit', which wrapped before 'visit'."""
    return f"Years apart, at {s['main']} d"


ACRONYM_AN = frozenset("AEFHILMNORSX")  # capitals whose names start with a vowel sound: an SDMT, an MMSE, a UPDRS


def article(name):
    """'a' or 'an' before a measure's name (0.26.0): 'an' before a vowel, or before a name in capitals (an acronym,
    read letter by letter) whose first letter's name starts with a vowel sound (an SDMT); else 'a' (a MoCA)."""
    if name[:1].lower() in "aeio" or (name[:1].lower() == "u" and not name.isupper()):
        return "an"
    return "an" if name.isupper() and name[:1] in ACRONYM_AN else "a"


def measure_pairs_lead(s, marks):
    """measure_pairs' subtitle after the head lines (0.26.0, the owner's words): a lead line, then a line per panel,
    by its letter. B has the side's words only with --measure-side before or after. Until 0.24.1 it was
    measure_rule's, which the summary's measure block keeps."""
    side = "" if s["side"] == "either" else f", {MEASURE_SIDE_WORDS[s['side']]}"
    name, main = s["name"], s["main"]
    return "\n".join([
        "Two MRI sessions with the scan set: the later session requires a test within the time window",
        f"{marks['funnel']}: every subject, then those with 1+ to 5+ sessions with the scans; no test is needed",
        f"{marks['span']}: subjects whose later session has {article(name)} {name} test within {main} days{side}, by "
        "the years between the two sessions",
        f"{marks['windows']}: the same pairs at each test window, at any time span; {main} days, the main window, is "
        f"shaded and equals {marks['span']}'s \"any\""])


def measure_pairs(m, head, scope, skip=""):
    """One figure per scan set (0.12.0), its three panels: the funnel (every subject, then those with 1+ to 5+ visits
    with the set; 0.13.0: visits only, the windows panel has the tests), the span from the earlier visit to the later
    at the main window, and the subjects who qualify at each window, the main window marked (0.13.1: only it;
    the funnel no longer shows the other given windows). Since 0.17.0 the span panel counts "at least", as the funnel
    does (describe.SPAN_STEPS: any, 1+ y, 2+ y, 5+ y), so a set inside another never has a higher bar; its title is
    one line. Since 0.26.0 the subtitle has a line per panel (measure_pairs_lead)."""
    s = m["settings"]
    found = []
    for c in m["sets"]:
        steps = [(word, c[key]) for word, key in zip(FUNNEL_WORDS, FUNNEL_KEYS)]
        rows = [{"set": c["name"], "panel": "funnel", "bin": b, "subjects": n} for b, n in steps]
        rows += [{"set": c["name"], "panel": "span", "bin": b, "subjects": c["spans"][b]} for b in SPAN_STEPS]
        rows += [{"set": c["name"], "panel": "windows", "bin": f"{w} d", "subjects": c["windows"][w]}
                 for w in s["sensitivity"]]
        marks = letters(["funnel", "span", "windows"])
        data = {"panel": "panel", "bin": "bin", "share_y": False,
                "titles": {"funnel": "Subjects by sessions with the scans", "span": span_title(s),
                           "windows": f"At other windows, {MEASURE_SIDE_SHORT[s['side']]}"},
                "marked": {"windows": [f"{s['main']} d"]}, "letters": marks}
        found.append(Plot(f"measure_pairs_{c['key']}", "grouped_steps", f"{s['name']} pairs",
                          f"{s['name']} and {c['name']}: two MRI sessions and a test near the later",
                          subtitle(head, _lead(measure_pairs_lead(s, marks), scope)),
                          ["set", "panel", "bin", "subjects"], rows, skip, data))
    return found


def measure_spans(m, head, scope, skip=""):
    """One figure per minimum span (0.12.0): two sessions with the set at least the span apart (no test needed), then
    those whose later session has a test within each window, widest first; the sets side by side in each step."""
    s = m["settings"]
    found = []
    for k, (years, days) in enumerate(zip(s["min_years"], s["min_days"])):
        y = number(years)
        first = "2 sessions, any span" if not years else f"2 sessions {y}+ y apart"
        rows = []
        for c in m["sets"]:
            ms = c["min_spans"][k]
            rows.append({"set": c["name"], "min_years": y, "min_days": days, "step": first, "subjects": ms["pair"]})
            rows += [{"set": c["name"], "min_years": y, "min_days": days, "step": f"and a test within {w} d",
                      "subjects": ms["windows"][w]} for w in s["widest"]]
        apart = "any span" if not years else f"at least {y} year{'' if years == 1 else 's'} apart ({days} d)"
        lead = f"two MRI sessions with the scans, {apart}; the later session has a test within the window, " \
               f"{MEASURE_SIDE_WORDS[s['side']]}; the earlier session needs no test. The first bars need no test: " \
               "the first and last sessions with the scans are at least the span apart"
        data = {"panel": "min_years", "bin": "step", "share_y": True, "titles": {y: f"Two sessions, {apart}"},
                "marked": {}}
        found.append(Plot(f"measure_spans_{y}y", "grouped_steps", f"{s['name']} spans",
                          f"{s['name']}: two MRI sessions{' ' if years else ', '}{apart.split(' (')[0]}"
                          f"{'' if years else ','} and a test near the later",
                          subtitle(head, _lead(lead, scope)), ["set", "min_years", "min_days", "step", "subjects"],
                          rows, skip, data))
    return found


def measure_plots(m, head, scope, skip):
    """summarize --measure's plots, after the study plots: one measure_pairs figure per set, then one measure_spans
    figure per minimum span."""
    return measure_pairs(m, head, scope, skip) + measure_spans(m, head, scope, skip)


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


def visit_gaps(visits, head, scope, name="gaps", title="Gaps between a subject's consecutive sessions"):
    days = _subject_days(visits)
    gaps = [b - a for d in days.values() for a, b in zip(d, d[1:])]
    several = sum(len(d) > 1 for d in days.values())
    lead = f"{plural(len(gaps), 'gap')} in {plural(several, 'subject')} with two or more sessions"
    return Plot(name, "gaps", "gaps", title, subtitle(head, _lead(lead, scope)), GAP_COLUMNS, gap_rows(gaps),
                "" if gaps else "no subject has two sessions")


def study_plots(visits, listed, head, scope, every=False, chosen=False, has_family=True, skipped=None):
    """summarize's study plots (0.12.0; eight since 0.26.0, sessions_at_least after sessions_follow_up). chosen: a
    select folder's sessions, whose units are its chosen scans; then a
    selection.csv with no family column (before 0.8.0) skips the protocols, and skipped names the scan sets with a
    modality select did not list. every: --modalities all (no plot reads it since 0.12.0). scope: the words after each
    lead; summarize gives "" since 0.24.0, the Included line says it."""
    if not chosen:
        return [modality_combinations(visits, head, scope), quality(visits, listed, head, scope),
                protocols(visits, listed, head, scope), scanners_by_year(visits, head, scope),
                visits_follow_up(visits, head, scope), sessions_at_least(visits, head, scope),
                scan_sets(visits, head, scope), visit_gaps(visits, head, scope)]
    found = [modality_combinations(visits, head, scope, chosen=True, skipped=skipped),
             quality(visits, listed, head, scope, lead="the chosen scan of each session"),
             protocols(visits, listed, head, scope, True),
             scanners_by_year(visits, head, scope,
                              lead="scanner: manufacturer and field strength, the most common among the session's "
                                   "chosen scans"),
             visits_follow_up(visits, head, scope), sessions_at_least(visits, head, scope),
             scan_sets(visits, head, scope, skipped=skipped), visit_gaps(visits, head, scope)]
    if not has_family:
        found[2].skip = found[2].skip or "selection.csv has no family column"
    return found


# ---- the protocol names (0.28.0) ---------------------------------------------------------------------------------
# One figure per listed modality with a session, protocol_names_<modality>: the scanner's names of its scans
# (summarize.names reads, cleans and finalizes them; entries {"modality", "subject", "day", "year", "family", "raw",
# "name" (cleaned), "final"}, one per counted unit, or per NIfTI of a kept_all modality on a select folder). Panel A, a
# bar per final name (its synonyms in one spelling, its words in any order), the top NAMES_TOP by sessions, then the
# rest as OTHER_NAMES; panel B, the same rows by scan year. A session counts once per name, whatever its number of
# acquisitions with it; "other" counts its sessions and subjects once across its names.
# A bar's family is the protocols plot's (family_order: its top families, the rest "other") of most of its entries,
# MIXED when none has more than half.
# The names are free text typed at the scanner: the Plot's rows and subtitle (tables/ and plots/deidentified/) are the
# copy to share, where a final name used by fewer than RARE_SUBJECTS subjects folds into RARE_NAMES; data["private"]
# holds the full rows and subtitle, which plots.write draws into plots/ only. NO_NAME and UNREADABLE hold no scanner
# text and never fold as rare.

NAMES_TOP = 20  # panel A's names, by sessions; the rest are OTHER_NAMES
RARE_SUBJECTS = 5  # the copy to share folds a name used by fewer subjects than this (criteria.json records it)
NO_NAME, UNREADABLE = "(no name)", "(unreadable)"
OTHER_NAMES, RARE_NAMES = "other", "other (rare names)"
MIXED = "mixed"
NAME_COLUMNS = ["panel", "name", "family", "year", "sessions", "subjects"]
NAME_PANELS = ("names", "years")


def family_order(visits, m):
    """The protocols plot's families of modality m, in its order: the TOP_FAMILIES with the most units (ties by name),
    then other when there are more."""
    families = Counter(u["family"] or "unknown" for v in visits for u in v["modalities"].get(m, ()))
    ordered = sorted(families, key=lambda f: (-families[f], f))
    return ordered[:TOP_FAMILIES] + (["other"] if len(ordered) > TOP_FAMILIES else [])


def _name_group(entries, order):
    """One bar's sessions and subjects, its entries by family (as the protocols plot names them) and its sessions by
    year."""
    by_year = {}
    for e in entries:
        by_year.setdefault(e["year"], set()).add((e["subject"], e["day"]))
    return {"sessions": {(e["subject"], e["day"]) for e in entries}, "subjects": {e["subject"] for e in entries},
            "families": Counter(e["family"] if e["family"] in order else "other" for e in entries),
            "years": by_year}


def name_family(families, order):
    """A bar's family: the one with more than half of its entries (ties in order), else MIXED."""
    best = min(families, key=lambda f: (-families[f], order.index(f) if f in order else len(order)))
    return best if 2 * families[best] > sum(families.values()) else MIXED


def name_bars(entries, order, fold=False):
    """[(name, group)] of panel A: the final names by sessions (ties by name), the top NAMES_TOP, then OTHER_NAMES for
    the rest; with fold (the copy to share), a final name used by fewer than RARE_SUBJECTS subjects (but NO_NAME and
    UNREADABLE) goes into RARE_NAMES, after them."""
    order = [f for f in order if f != "other"]
    by = {}
    for e in entries:
        by.setdefault(e["final"], []).append(e)
    groups = {n: _name_group(found, order) for n, found in by.items()}
    names = sorted(groups, key=lambda n: (-len(groups[n]["sessions"]), n))
    rare = [n for n in names if fold and len(groups[n]["subjects"]) < RARE_SUBJECTS and n not in (NO_NAME, UNREADABLE)]
    kept = [n for n in names if n not in rare]
    bars = [(n, groups[n]) for n in kept[:NAMES_TOP]]
    for name, rest in ((OTHER_NAMES, kept[NAMES_TOP:]), (RARE_NAMES, rare)):
        if rest:
            bars.append((name, _name_group([e for n in rest for e in by[n]], order)))
    return bars


def _name_rows(bars, order, years):
    rows = [{"panel": "names", "name": n, "family": name_family(g["families"], order), "year": "",
             "sessions": len(g["sessions"]), "subjects": len(g["subjects"])} for n, g in bars]
    rows += [{"panel": "years", "name": n, "family": "", "year": y, "sessions": len(g["years"].get(y, ())),
              "subjects": ""} for n, g in bars for y in years]
    return rows


def fold_note():
    """The copy to share's last subtitle line (0.28.0)."""
    return f"Names used by fewer than {RARE_SUBJECTS} subjects are folded into {RARE_NAMES}"


def protocol_names(entries, visits, listed, head, chosen=False, skip=""):
    """One Plot per listed modality with a session among visits (0.28.0), a bar per final name: its rows and subtitle
    the copy to share (rare names folded, fold_note last), data["private"] the full rows and subtitle for plots/.
    data["families"]: family_order, which colours the bars; data["years"]: the scan years of every visit (year_range),
    so each modality's panel B has the same columns. skip: why none is drawn (a select folder without session
    folders)."""
    years = year_range(visits)
    marks = letters(NAME_PANELS)
    found = []
    for m in listed:
        having = [v for v in visits if v["modalities"].get(m)]
        if not having:
            continue
        own = [e for e in entries if e["modality"] == m]
        order = family_order(visits, m)
        holds = holds_line(len({v["subject"] for v in having}), len(having), m)
        lead = f"{marks['names']}: sessions with each protocol name (SeriesDescription, else ProtocolName; " \
               f"lowercased, without dates, long numbers and repeat counters; synonyms such as axial and ax in one " \
               f"spelling, the words in any order), the top {NAMES_TOP}, then the rest as {OTHER_NAMES}; a bar's " \
               f"colour is the sequence family of most of its {unit_word(m, chosen)}, {MIXED} when none has more " \
               f"than half\n" \
               f"{marks['years']}: the same names' sessions per scan year; a darker cell holds more sessions"
        private = subtitle(with_holds(head, holds), lead)
        data = {"letters": marks, "families": order, "modality": m, "years": years,
                "private": {"rows": _name_rows(name_bars(own, order), order, years), "subtitle": private}}
        found.append(Plot(f"protocol_names_{m.lower()}", "protocol_names", "protocol names", f"Protocol names, {m}",
                          f"{private}\n{fold_note()}", NAME_COLUMNS,
                          _name_rows(name_bars(own, order, fold=True), order, years), skip, data))
    return found


def private_copy(plot):
    """The figure plots/ holds of a protocol_names Plot (0.28.0): its full rows and subtitle, every name shown."""
    from dataclasses import replace
    private = plot.data["private"]
    return replace(plot, rows=private["rows"], subtitle=private["subtitle"])


# ---- what holds data back, and what select did (0.16.0) ----------------------------------------------------------
# pipeline_status and date_gaps (the master data only) take summarize.health's counts, which hold category and cause
# words, folder names and gaps in days: no reason text, path, subject ID or date. select_outcomes (a select folder
# only) takes the Availability block's counts.

STATUS_COLUMNS = ["panel", "cause", "acts", "folder", "count"]
STATUS_PANELS = ("uploads", "zips")  # 0.24.0: the uploads panel was "sessions"


def pipeline_status(c, head):
    """Two panels: A, the uploads not in the summary, by cause, with who acts next; B, the ZIPs not prepared (the open
    prepare: issues), by category and folder. Every cause and every category in every folder has its row, zeros
    included. c: summarize.health.pipeline_counts."""
    rows = [{"panel": "uploads", "cause": cause, "acts": who, "folder": "", "count": c["sessions"][cause]}
            for cause, who in c["causes"]]
    rows += [{"panel": "zips", "cause": category, "acts": "", "folder": name, "count": c["zips"][(category, name)]}
             for category in c["categories"] for name, _ in c["folders"]]
    others = sum(c["sessions"].values())
    zips = sum(c["zips"].values())
    outside = f"; {c['outside']} outside the dates" if c["outside"] is not None else ""
    duplicates = c["duplicates"]
    marks = letters(STATUS_PANELS)
    # 0.24.1: a line per letter, then the duplicate copies, which are in neither panel, on a line of their own
    text = f"{marks['uploads']}: {c['described']} of {plural(c['total'], 'upload')} described{outside}; the other " \
           f"{others} by cause, coloured by who acts next\n{marks['zips']}: {plural(zips, 'ZIP')} not prepared (open " \
           f"prepare issues), by why and where {'it waits' if zips == 1 else 'they wait'}\n" \
           f"{plural(duplicates, 'duplicate copy', 'duplicate copies')} of prepared uploads " \
           f"{'waits' if duplicates == 1 else 'wait'} in DUPLICATES/ to be deleted: leftovers, not problems"
    data = {"folders": [list(f) for f in c["folders"]], "other": c["categories"][-1], "letters": marks}
    return Plot("pipeline_status", "status_bars", "pipeline status", "Where every upload and ZIP stands",
                subtitle(head, text), STATUS_COLUMNS, rows, "", data)


GAP_PANELS = {"left": "DICOM StudyDate against the ZIP-name date", "right": "ZIP-name date against the reference CSV"}


def date_gaps(c, head, bins, extra, parts):
    """Two panels with the same gap bins: the DICOM StudyDate against the ZIP-name date (the date: notes, prepared,
    and the too-far holds, held), and the ZIP-name date against the reference CSV (the unlisted holds, by the gap to
    the subject's nearest listed date, then extra: not in the CSV, no dates listed). c: summarize.health.gap_counts;
    parts: (prepared, held)."""
    prepared, held = parts
    rows = [{"panel": "left", "bin": b, "part": p, "count": c["left"][(b, p)]} for b in bins for p in parts]
    rows += [{"panel": "right", "bin": b, "part": held, "count": c["right"][b]} for b in bins + extra]
    notes = sum(n for (_, p), n in c["left"].items() if p == prepared)
    too_far = sum(n for (_, p), n in c["left"].items() if p == held)
    unlisted = sum(c["right"].values())
    marks = letters(GAP_PANELS)  # the table keeps left and right (0.24.0)
    text = f"{marks['left']}: {plural(notes, 'prepared upload')} whose DICOM StudyDate differs from the ZIP-name " \
           f"date (the name's date kept) and {plural(too_far, 'ZIP')} held for it; a gap is the largest between a " \
           f"header StudyDate and the ZIP-name date, in whole days\n{marks['right']}: {plural(unlisted, 'ZIP')} held " \
           "because the reference CSV does not list the subject or date, by the gap from the ZIP-name date to the " \
           "subject's nearest listed date"
    skip = "" if notes or too_far or unlisted else "no dates differ"
    data = {"titles": dict(GAP_PANELS), "parts": list(parts), "letters": marks}
    return Plot("date_gaps", "gap_bins", "date gaps", "How far apart the dates are", subtitle(head, text),
                ["panel", "bin", "part", "count"], rows, skip, data)


def select_outcomes(a, head, outcomes):
    """One bar per modality select listed (the Availability block's, in its order), its segments the outcomes over the
    evaluated sessions, in outcomes' order, zeros included in the table. a: the Availability block's counts."""
    rows = [{"modality": role, "outcome": o, "sessions": counts.get(o, 0),
             "percent": percent(counts.get(o, 0), a["evaluated"])} for role, counts in a["roles"] for o in outcomes]
    # 0.24.1: no "N evaluated sessions; " first: the evaluated sessions are the Included line's
    text = f"{plural(a['not_ready'], 'session')} not ready (source_not_ready) not in the bars"
    skip = "select listed no modality" if not a["roles"] else "" if a["evaluated"] else "no evaluated session"
    return Plot("select_outcomes", "outcome_bars", "select outcomes", "What select did for each modality",
                subtitle(head, text), ["modality", "outcome", "sessions", "percent"], rows, skip)


def chain_plots(visits, listed, head, scope, skip, has_family=True, chosen=False, skipped=None):
    """The plots of the chain sessions of the subjects who qualify now (0.12.0; the cohort command's scans_* plots):
    summarize's builders, other names and words. chosen: a select folder's chosen scans; else the master's
    acquisitions."""
    prefix = "The qualifying chains: "
    found = [modality_combinations(visits, head, scope, chosen, skipped, "chain_modality_combinations",
                                   prefix + "sessions with the modalities of each scan set"),
             quality(visits, listed, head, scope, "chain_quality", prefix + "3D or 2D, and native resolution",
                     "the chosen scan of each chain session" if chosen else "each chain session's best acquisition"),
             protocols(visits, listed, head, scope, chosen, "chain_protocols", prefix + "sequence families"),
             scanners_by_year(visits, head, scope, "chain_scanners_by_year", prefix + "sessions per year, by scanner",
                              "scanner: manufacturer and field strength, the most common among the "
                              + ("chosen scans" if chosen else "session's series"))]
    for plot in found:
        plot.label = "the chains' scans"
        plot.skip = skip or plot.skip
    if not has_family and not skip:
        found[2].skip = "selection.csv has no family column"
        found[2].label = "the chains' protocols"
    return found


# ---- the plots across visits (summarize.longitudinal; the cohort command's until 0.11.0) ----------------------------
# A lane is one subject in scope: {"row": its data/subjects.csv row, "subject": its ID (0.12.1; read only to draw the
# copy labelled by subject ID: no table and no plot of plots/deidentified/ reads it), "group": a GROUPS name ("" without
# criteria), "follow": years from the first to the last visit in scope, "chain": (from, to) years of the qualifying
# chain or None, "after": the same for the chain after review (None on the master data), "visits": [{"x": years,
# "day": its day number (0.17.0), "not_ready": bool, "cells": [filled|hollow|review|none per modality]}]} (0.13.0:
# hollow, review and none were pale, outline and empty). Since 0.17.0 also the day numbers the calendar axis of
# plots/'s copy needs, read by nothing else: "follow_days", the follow-up line's (first, last), and "chain_days" and
# "after_days", the chains' (from, to) or None.
# A scan set's timeline (0.13.0) has a lane per subject with at least one visit with the set, which also carries
# "set_visits", its visits with the set, and "set_span", years from the first to the last. Since 0.17.0 its visits are
# only those with the set, and its follow-up line runs from the first to the last of them: "follow_from" and
# "follow", in years since the subject's first visit in scope. The seven-modality timeline (0.15.0) has timelines.pdf's
# lanes without criteria, each visit with MODALITY_CELLS' cells.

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
    # 0.24.1: no count first ("S subjects in scope, ..."): the subjects in scope are the Included line's
    text = "Subjects in scope, one thin row each, grouped by result, then by span; x is years since the subject's " \
           "first session"
    return Plot("overview", "overview", "overview", "Every subject at a glance", subtitle(head, text),
                ["row", "group", "follow_up_years", "chain_from_years", "chain_to_years", "after_from_years",
                 "after_to_years"], rows, "" if lanes else "no subject in scope")


def funnel(n_scope, fail, now, after, min_visits, interval_words, span_words, head):
    """In scope, then minus each failure reason in the chain search's order, a step only for a criterion that was
    set. The last criterion's bar is the subjects who qualify now. after: up to how many could after review, or None
    on the master data, which has nothing pending (0.12.0): no after-review row."""
    steps = [("subjects in scope", n_scope)]
    left = n_scope - fail.get("no_qualifying_visit", 0)
    steps.append(("with a qualifying session", left))
    if min_visits > 1:
        left -= fail.get("too_few_visits", 0)
        steps.append((f"with {min_visits}+ qualifying sessions", left))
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
    # 0.24.1: "Subjects in scope" without their count ("S subjects in scope" until 0.24.0), the Included line's
    words = ["Subjects in scope"] + [f"{n} {name}" for name, n in steps[1:-1]]
    text = ", ".join(words + [f"{now} qualify now"] + ([f"up to {after} after review"] if after is not None else []))
    return Plot("funnel", "funnel", "funnel", "How the criteria narrow the cohort", subtitle(head, text),
                ["step", "subjects"], rows, "" if n_scope else "no subject in scope")


def _span_step(days):
    """The first step of SPAN_STEP_YEARS at or past this many days."""
    return math.ceil(days / YEAR_DAYS / SPAN_STEP_YEARS - 1e-9)


def sensitivity(day_lists, min_visits, lo, hi, given_span, span_words, now, head, interval_words):
    """Subjects qualifying now against the minimum span, in steps of SPAN_STEP_YEARS, for --min-sessions N, N+1 and
    N+2, with the intervals as given; the N+1 and N+2 lines only when someone qualifies on them at span 0.
    day_lists: each subject's qualifying day numbers, sorted. The columns sessions_N were visits_N until 0.23.0.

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
    columns = ["kind", "min_span_years", "min_span_days"] + [f"sessions_{n}" for n in (min_visits, min_visits + 1,
                                                                                       min_visits + 2)]
    rows = [dict({"kind": "line", "min_span_years": y, "min_span_days": days},
                 **{f"sessions_{n}": counts[n][k] for n in shown}) for k, (y, days) in enumerate(grid)]
    rows.append({"kind": "marker", "min_span_years": years(marker), "min_span_days": marker,
                 f"sessions_{min_visits}": now})
    gaps = f"each gap {interval_words} as given" if interval_words else "no interval limits"
    span = f"--min-span {span_words}" if given_span else "no --min-span"
    text = f"{gaps}; one line per minimum number of qualifying sessions; marker: {span}, {plural(now, 'subject')}"
    return Plot("sensitivity", "sensitivity", "sensitivity", "How many subjects qualify as the minimum span grows",
                subtitle(head, text), columns, rows,
                "" if two else "no subject has two qualifying sessions")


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
    return Plot("qualifying_gaps", "gaps", "qualifying gaps",
                "Gaps between a subject's consecutive qualifying sessions", subtitle(head, text), GAP_COLUMNS, rows,
                "" if gaps else "no subject has two qualifying sessions")


# 0.26.0: every timeline's subtitle says what the plot holds across its pages, on the line directly after the Included
# line (data["holds"]; plots.timelines and plots.measure_timeline put it there).

def holds_line(subjects, sessions, what=""):
    """'In this plot: 120 subjects with 980 sessions', or with what (a scan set's timeline) '... 980 sessions with 3D
    T1 + FLAIR' (0.26.0)."""
    return f"In this plot: {plural(subjects, 'subject')} with {plural(sessions, 'session')}" + \
        (f" with {what}" if what else "")


def with_holds(head, holds):
    """The head lines with holds directly after the Included line, the first (0.26.0); head as it is without holds."""
    head = list(head)
    return head[:1] + [holds] + head[1:] if holds else head


def drawn_sessions(lanes):
    """The sessions a timeline draws across its lanes (0.26.0): each with a mark, a box of one of its cells or the
    circle of a session not converted yet; on the problem timeline each with its box or a mark, and on the
    not-processed timeline every listed session. A session with none of the cells' modalities has no mark: it is not
    counted, as the measure timeline does not draw a session with neither T1 nor FLAIR."""
    def marked(visit):
        if "status" in visit:  # a listed session
            return True
        if "described" in visit:  # the problem timeline's
            return visit["described"] or bool(visit["problems"])
        return visit["not_ready"] or any(state != "none" for state in visit["cells"])
    return sum(marked(visit) for lane in lanes for visit in lane["visits"])


def timelines(lanes, plotted, head, window_words, kind="derivative", criteria=True):
    """The subject timelines of every subject in scope (0.12.0): in subjects.csv order without criteria; with them
    grouped as the overview groups them (GROUPS), each group in subjects.csv order. kind (master or derivative) picks
    the legend. No table: data/sessions.csv and data/subjects.csv hold its rows."""
    if criteria:
        drawn = sorted(lanes, key=lambda lane: (GROUPS.index(lane["group"]), lane["row"]))
    else:
        drawn = sorted(lanes, key=lambda lane: lane["row"])
    groups = Counter(lane["group"] for lane in drawn)
    longest = max((lane["follow"] for lane in drawn), default=0)
    x_max = max(1, math.ceil(longest - 1e-9))
    data = {"lanes": drawn, "plotted": list(plotted), "x_max": x_max, "now": groups["qualifies"],
            "after": groups["after review"], "rest": len(drawn) - groups["qualifies"] - groups["after review"],
            "head": list(head), "window": window_words, "kind": kind, "criteria": criteria,
            "holds": holds_line(len(drawn), drawn_sessions(drawn))}
    return Plot("timelines", "timelines", "timelines", "Subject timelines", "", None, [],
                "" if drawn else "no subject in scope", data)


SET_TIMELINE_SKIP = "no subject has a session with the set"
# A select folder's set with a modality select did not list: one reason for every such set, so the Plots line names
# them together; the set's summary block names the modalities.
SET_TIMELINE_UNLISTED = "select did not list every modality of the set"


def set_timeline(key, lanes, head, kind, x_max, skip=""):
    """A scan set's subject timelines (0.13.0), timelines_<key>.pdf: the lanes of the subjects with at least one visit
    with the set, in subjects.csv order, each visit of theirs with the set drawn (0.17.0; every visit of theirs until
    0.16.1) with the set's modalities as cells; no chain lines and no groups, with or without criteria; x_max:
    timelines.pdf's, so the timelines compare. skip: a select folder's
    reason for a set with a modality select did not list (SET_TIMELINE_UNLISTED); else it is skipped when no subject
    has a visit with it."""
    _, name, others, scans = next(s for s in SCAN_SETS if s[0] == key)
    drawn = sorted(lanes, key=lambda lane: lane["row"])
    data = {"lanes": drawn, "plotted": ["T1", *others], "x_max": x_max, "now": 0, "after": 0, "rest": 0,
            "head": list(head), "window": "", "kind": kind, "criteria": False, "set": name, "scans": scans,
            "holds": holds_line(len(drawn), drawn_sessions(drawn), name)}
    return Plot(f"timelines_{key}", "timelines", f"{name} timeline", f"Subject timelines, {name}", "", None, [],
                skip or ("" if drawn else SET_TIMELINE_SKIP), data)


# The seven-modality timeline (0.15.0), timelines_modalities.pdf: its cells, top to bottom. T1, FLAIR and T2 keep the
# rows they have in the scan sets' timelines, and T1_POST is last. Since 0.16.1 every timeline colours a cell by its
# modality (style.MODALITY_COLORS, in this order), so a modality has one colour in every timeline. Changing the order
# is a change of this line; the title and the skip reason name the number of cells.
MODALITY_CELLS = ("T1", "FLAIR", "T2", "DWI", "SWI", "QSM", "T1_POST")
MODALITY_LANES = 18  # lanes per page: seven cells of the other timelines' size take about four fifths of a lane
# A select folder's reason when select did not list every one of MODALITY_CELLS.
MODALITY_TIMELINE_UNLISTED = "select did not list all seven modalities"


def modality_timeline(lanes, head, kind, x_max, like, skip=""):
    """The seven-modality timeline (0.15.0), timelines_modalities.pdf: a lane for every subject in scope, in
    subjects.csv order, every visit of theirs with MODALITY_CELLS as its cells, drawn as the other timelines draw
    them; no chain lines and no groups, with or without criteria; each lane's label its visits and span, as
    timelines.pdf's without criteria. x_max: timelines.pdf's, so the timelines compare. Its settings (plots.timelines):
    MODALITY_LANES lanes a page, and every box the outer size of like's (timelines.pdf's Plot), in inches. skip: a
    select folder's reason when select did not list every modality (MODALITY_TIMELINE_UNLISTED)."""
    drawn = sorted(lanes, key=lambda lane: lane["row"])
    data = {"lanes": drawn, "plotted": list(MODALITY_CELLS), "x_max": x_max, "now": 0, "after": 0,
            "rest": len(drawn), "head": list(head), "window": "", "kind": kind, "criteria": False,
            "lanes_per_page": MODALITY_LANES, "boxes_like": like,
            "holds": holds_line(len(drawn), drawn_sessions(drawn))}
    return Plot("timelines_modalities", "timelines", "seven-modality timeline", "Subject timelines, seven modalities",
                "", None, [], skip or ("" if drawn else "no subject in scope"), data)


# The problem timeline (0.16.0), timelines_problems.pdf, master data only: a lane per subject with a problem visit
# (summarize.health.problem_lanes), each visit a day of the subject's: a plain box when described, a mark per problem
# kind below it. Its lanes carry "counts" (described and per kind) for their right labels, and the subjects with no
# described visit "other": their number, "other N" in plots/.
PROBLEM_KINDS = ("held", "damaged", "not converted", "other")  # summarize.health.KINDS; the right labels' words
NO_PROBLEM = "no session has a problem"


def problem_timeline(lanes, head, like, unplaced, more=None):
    """timelines_problems.pdf: lanes from summarize.health.problem_lanes, in their order; its own x_max across them;
    every box the outer size of like's (timelines.pdf's Plot), in inches, 30 lanes a page. unplaced: the problems
    with no subject or date, not drawn; more: with criteria, how many more subjects could qualify once every problem
    visit qualified (None without criteria)."""
    longest = max((lane["follow"] for lane in lanes), default=0)
    listed = sum(lane["row"] is not None for lane in lanes)
    data = {"lanes": list(lanes), "plotted": ["described"], "x_max": max(1, math.ceil(longest - 1e-9)), "now": 0,
            "after": 0, "rest": len(lanes), "head": list(head), "window": "", "kind": "problems", "criteria": False,
            "boxes_like": like, "problems": {"listed": listed, "others": len(lanes) - listed, "unplaced": unplaced,
                                             "more": more},
            "holds": holds_line(len(lanes), drawn_sessions(lanes))}
    return Plot("timelines_problems", "timelines", "problem timeline", "Subject timelines, sessions with problems",
                "", None, [], "" if lanes else NO_PROBLEM, data)


def measure_holds(lanes, name):
    """The measure timeline's In this plot line (0.26.0): its subjects, its MRI sessions drawn (a session with neither
    T1 nor FLAIR is not) and its tests: 'In this plot: 120 subjects with 980 MRI sessions and 1400 SDMT tests'."""
    sessions = sum(icon is not None for lane in lanes for _, icon in lane["visits"])
    tests = sum(len(lane["tests"]) for lane in lanes)
    return f"In this plot: {plural(len(lanes), 'subject')} with {plural(sessions, 'MRI session')} and " \
           f"{plural(tests, f'{name} test')}"


# The not-processed timeline (0.26.0), timelines_not_processed.pdf, master data only: the sessions of the reference CSV
# (prepare's list of the study's sessions, summarize.listed) that have not come through the pipeline yet. A lane per
# subject with a listed session not processed, by subject ID; each listed session of the subject's is a mark by its
# status (LISTED_STATUSES; style.LISTED_MARKS), the processed ones included. Its lanes carry "counts" (per status) for
# their right labels.
LISTED_STATUSES = ("processed", "uploaded_not_processed", "not_uploaded")  # data/listed_sessions.csv's status words
LISTED_WORDS = {"processed": "processed", "uploaded_not_processed": "uploaded but not processed",
                "not_uploaded": "not uploaded"}
ALL_PROCESSED = "every listed session is processed"
NO_LISTED = "no listed session inside the dates"


def listed_counts_text(counts):
    """'940 processed, 20 uploaded but not processed, 40 not uploaded' (0.26.0)."""
    return ", ".join(f"{counts.get(s, 0)} {LISTED_WORDS[s]}" for s in LISTED_STATUSES)


def listed_note(unplaced, unlisted):
    """The not-processed timeline's note on what it can't place (0.26.0), or '': unplaced, the uploads not processed
    with no subject or date (summarize.health.problems); unlisted, {status: n} of the sessions, processed or uploaded
    but not processed, whose subject and date the reference CSV does not list."""
    parts = [f"{plural(unplaced, 'upload')} not processed with no subject or date"] if unplaced else []
    n = sum(unlisted.values())
    if n:
        parts.append(f"{plural(n, 'session')} whose subject and date the reference CSV does not list: " +
                     ", ".join(f"{unlisted.get(s, 0)} {LISTED_WORDS[s]}" for s in LISTED_STATUSES[:2]))
    return f"Not drawn: {'; '.join(parts)}" if parts else ""


def not_processed_timeline(lanes, head, unplaced=0, unlisted=None, skip=""):
    """timelines_not_processed.pdf (0.26.0): lanes from summarize.listed.lanes, by subject ID ("row N" is a lane's
    number in the copy to share); its own x_max across them, 30 lanes a page. Its In this plot line counts the plot's
    subjects and their listed sessions by status; a note names the uploads it can't place (listed_note). skip: why
    there is no plot (no reference CSV); else it is skipped when every listed session is processed."""
    longest = max((lane["follow"] for lane in lanes), default=0)
    counts = Counter(visit["status"] for lane in lanes for visit in lane["visits"])
    holds = f"In this plot: {plural(len(lanes), 'subject')} with {plural(sum(counts.values()), 'listed session')}: " \
            f"{listed_counts_text(counts)}"
    data = {"lanes": list(lanes), "plotted": ["listed"], "x_max": max(1, math.ceil(longest - 1e-9)), "now": 0,
            "after": 0, "rest": len(lanes), "head": list(head), "window": "", "kind": "listed", "criteria": False,
            "holds": holds, "note": listed_note(unplaced, unlisted or {}), "listed": True}
    return Plot("timelines_not_processed", "timelines", "not-processed timeline",
                "Subject timelines, listed sessions not processed yet", "", None, [],
                skip or ("" if lanes else ALL_PROCESSED), data)
