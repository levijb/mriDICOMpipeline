"""The words of the summarize command's summary (0.10.0): counts only, never a subject ID, a visit date or a path,
so the owner can share it. ASCII only, so it prints the same in a console, a redirected Windows console and a Slurm
log.

Since 0.12.0 it describes either data set. The master data's blocks are 0.10.1's; a select folder's add the cohort
command's Availability block and drop the pipeline status; with criteria, both end with the Result block. The
header's included line (0.13.0; the counted line before) says what was counted. Since 0.16.0 the Pipeline status block
says why the ZIPs not prepared are held ("held, why", summarize.health's categories, as the pipeline_status plot words
them), and the master data's Result block how many more subjects could qualify once every problem visit did ("once
fixed", only when there are any).
"""

from __future__ import annotations

import textwrap

from ..describe import (FOLLOW_LABELS, LABEL, MODALITY_ORDER, QUALITY_BINS, SPAN_STEPS, VISIT_BINS, bins_items,
                        bins_text, join_words, line, number, plural, ranked_items, share_text, wrap_items)
from ..plots.tables import SCAN_SETS, SET_NAMES, measure_rule, units_text

# The header line (0.13.0: "included", the owner's word, was "counted"), in summary.txt, the console and every plot's
# subtitle.
MASTER_COUNTED = "included: All data: every converted visit and every acquisition; each visit's best scan for quality"
DERIVATIVE_COUNTED = "included: select's choices: the scans select chose or kept, one per modality and visit; " \
                     "pending reviews apart"
STATUS_WORDS = (("qualifying", "qualifying"), ("pending", "pending review"), ("not_qualifying", "not qualifying"),
                ("not_ready", "not ready"), ("excluded", "excluded"))
MASTER_STATUS_WORDS = (("qualifying", "qualifying"), ("not_qualifying", "not qualifying"))
FAIL_WORDS = (("too_few_visits", "too few visits"), ("intervals", "intervals"), ("span", "span"),
              ("no_qualifying_visit", "no qualifying visit"))
OUTCOME_ORDER = ("selected", "selected_fallback", "kept_all", "review_required", "no_eligible_candidate", "missing",
                 "session_excluded")

REASON_WORDS = {"not_converted": "waiting for a conversion", "output_modified": "output modified",
                "needs_conversion": "needing a new conversion", "extraction_invalid": "extraction changed",
                "recovery_open": "waiting for an interrupted run's recovery",
                "held by prepare": "held by prepare", "held by convert": "held by convert",
                "accepted_partial": "accepted partial, not allowed", "metadata_read_failed": "headers unreadable",
                "undated": "no visit date"}
FAMILIES = 5  # past this many, the protocols line folds families into other
WIDTH = 118


def _wrapped(label, items):
    """A block line of items, wrapped under its text between items only, so a label keeps its count."""
    lines = wrap_items(items, WIDTH - LABEL - 2)
    return [line(label, lines[0])] + [" " * (LABEL + 2) + rest for rest in lines[1:]]


def _prose(label, text):
    """A block line of running text, wrapped between words under its text (0.11.0)."""
    lines = textwrap.wrap(text, WIDTH - LABEL - 2) or [""]
    return [line(label, lines[0])] + [" " * (LABEL + 2) + rest for rest in lines[1:]]


def modalities_line(listed, source, localizer_named, left_out=()):
    """left_out (a select folder, 0.12.0): the modalities asked for that select did not list."""
    words = join_words(listed) if listed else "none present"
    note = f"; {join_words(left_out)} left out: select did not list {'it' if len(left_out) == 1 else 'them'}" \
        if left_out else ""
    if source == "default":
        return f"modalities: {words} (default; --modalities all for every modality{note})"
    if source == "option":
        return f"modalities: {words} (--modalities{note})"
    if source == "required":
        return f"modalities: {words} (the required modalities{note})"
    tail = "" if localizer_named else "; LOCALIZER left out unless named"
    return f"modalities: every modality present: {words} (--modalities all{tail})"


def _status(f):
    s = f["status"]
    prepared = s["prepared"]
    others = sorted((k, n) for k, n in prepared.items() if k != "ready")
    text = str(prepared.get("ready", 0)) + ("; not prepared: " + ", ".join(f"{n} {k}" for k, n in others)
                                              if others else "")
    c = s["conversion"]
    accepted = f" ({s['accepted']} accepted partial)" if s["accepted"] else ""
    conversion = (f"{c['converted']} converted{accepted}, {c['partial']} partial, {c['failed']} failed, "
                  f"{c['not converted']} not converted, {c['output modified']} output modified")
    zips = ", ".join(plural(n, *label) if isinstance(label, tuple) else f"{n} {label}" for label, n in s["zips"])
    gone = sum(f["not_described"].values())
    reasons = ", ".join(f"{n} {REASON_WORDS.get(k, k)}" for k, n in sorted(f["not_described"].items(),
                                                                            key=lambda kv: (-kv[1], kv[0])))
    described = f"{plural(f['n_visits'], 'visit')} ({plural(f['sessions_described'], 'session')}); " \
                f"{gone} not described" + (f": {reasons}" if gone else "")
    out = ["", f"Pipeline status, {plural(s['sessions'], 'session')}", line("prepared", text),
           line("conversion", conversion), line("ZIPs waiting", zips),
           *_wrapped("held, why", f["held_why"] or ["none"]), *_shared(f.get("shared")), line("described", described)]
    if f["outside"] is not None:
        out.append(line("outside dates", plural(f["outside"], "visit")))
    return out


def _shared(shared):
    """The shared sittings line (0.21.0): the sitting keys (one StudyDate and StudyTime) found under two or more
    subjects, a count only; the pairs are in data/shared_sittings.csv."""
    if shared is None:
        return []
    n = shared["count"]
    where = "; check the pairs in data/shared_sittings.csv" if n and shared["data"] else ""
    return _prose("shared sittings", f"{n} (one StudyDate and StudyTime under two or more subjects){where}")


def _availability(f):
    """A select folder's Availability block (the cohort command's, 0.9.0): every listed modality's outcomes over the
    evaluated visits, then the visits not ready and, with dates, those outside them."""
    a = f["availability"]
    out = ["", f"Availability, {a['evaluated']} evaluated visits"]
    out += [line(role, ", ".join(f"{c[o]} {o}" for o in OUTCOME_ORDER if c.get(o))) for role, c in a["roles"]]
    if not a["roles"]:
        out.append(line("(none)", ""))
    out.append(line("not ready", f"{plural(a['not_ready'], 'visit')} (source_not_ready)"))
    if f.get("not_current") is not None:  # 0.21.0: select's not_current.csv
        out += _prose("not current", f"{plural(f['not_current'], 'visit folder')} in not_current.csv: these folders "
                                     "are not in the current selection, and analyses should use selection.csv")
    if a["outside"] is not None:
        visits, subjects = a["outside"]
        out.append(line("outside dates", f"{plural(visits, 'visit')}; {plural(subjects, 'subject')} with no visit "
                                         "inside the dates"))
    return out


def _result(r, master):
    """The Result block (the cohort command's): the visits by status, the subjects, why the others don't qualify, and
    the chain spans. The master data has nothing pending: no after-review words."""
    status, fail = r["status"], r["fail"]
    words = MASTER_STATUS_WORDS if master else STATUS_WORDS
    out = ["", "Result", line("visits", ", ".join(f"{status.get(k, 0)} {w}" for k, w in words))]
    subjects = f"{r['with_qualifying']} with a qualifying visit; {r['now']} qualify now"
    if not master:
        subjects += f"; up to {r['after']} could qualify after review ({r['after'] - r['now']} more)"
    out.append(line("subjects", subjects))
    if master and r.get("once_fixed"):
        n = r["once_fixed"]
        out.append(line("once fixed", f"up to {n} more subject{'' if n == 1 else 's'}, if every problem visit "
                                      "qualified"))
    out += [line("not now", f"{sum(fail.values())}: " + ", ".join(f"{w} {fail.get(k, 0)}" for k, w in FAIL_WORDS)),
            *_wrapped("chain span", bins_items(r["chain_span"], FOLLOW_LABELS))]
    return out


def _modality(m, facts, n_visits, chosen=False, has_family=True):
    n = facts["visits"]
    share = f" ({share_text(n, n_visits)})" if n_visits else ""
    if not n:
        return ["", f"{m}, 0 visits"]
    families = facts["families"]
    total = sum(families.values())
    ordered = sorted(families, key=lambda k: (-families[k], k))
    shown = [f"{k} {share_text(families[k], total)}" for k in ordered[:FAMILIES]]
    rest = sum(families[k] for k in ordered[FAMILIES:])
    if rest:
        shown.append(f"other {share_text(rest, total)}")
    shown[0] = f"{units_text(total, m, chosen)}: {shown[0]}"  # the total stays with the first family
    protocols = _wrapped("protocols", shown) if has_family else [line("protocols", "no family column in selection.csv")]
    return ["", f"{m}, {plural(n, 'visit')}{share}",
            *_wrapped("quality", bins_items(facts["quality"], QUALITY_BINS)),
            *_wrapped("field strength", ranked_items(facts["field"])),
            *_wrapped("manufacturer", ranked_items(facts["maker"])),
            *protocols]


def _scan_set(key, facts, n_subjects, skipped=""):
    """A scan set's block (0.10.1; six sets since 0.12.0, seven since 0.15.0): its subjects and visits, then the bins
    over its subjects (visits 1 to 9 and 10+; first to last, one visit, then yearly to 10+ y). skipped (a select
    folder): why the set is not counted, in one line."""
    name = SET_NAMES[key]
    if skipped:
        return ["", f"{name} at one visit: skipped ({skipped})"]
    share = f" ({share_text(facts['subjects'], n_subjects)})" if n_subjects else ""
    out = ["", f"{name} at one visit, {facts['subjects']} of {plural(n_subjects, 'subject')}{share}, "
               f"{plural(facts['visits'], 'visit')}",
           line("scans", next(words for set_key, _, _, words in SCAN_SETS if set_key == key))]
    if facts["subjects"]:
        out += [*_wrapped("visits each", bins_items(facts["visits_each"], VISIT_BINS)),
                *_wrapped("first to last", bins_items(facts["first_to_last"], FOLLOW_LABELS))]
    return out


def _measure(f):
    """The measure's blocks (0.11.0): what was read, then per scan set the numbers of the measure_pairs and
    measure_spans tables. Counts only: the name is --measure-name; no column name, file name, value, ID or date."""
    read, m = f["read"], f["counts"]
    s = m["settings"]
    name = s["name"]
    windows = ", ".join(f"{w} d" + (" (main)" if k == 0 else "") for k, w in enumerate(s["windows"]))
    spans = ", ".join("any span" if not y else f"{number(y)} y ({d} d)" for y, d in zip(s["min_years"], s["min_days"]))
    out = ["", f"{name}, an outside measure matched to the MRI visits",
           *_wrapped("rows", [f"{read['rows']} read: {plural(read['tests'], 'test')}",
                              plural(read["blank_value"], "blank value"),
                              f"{read['no_subject_id']} without a subject ID",
                              plural(read["unreadable_date"], "unreadable date"),
                              f"{plural(read['duplicate'], 'duplicate')} ({read['differing']} with a different "
                              "value)"]),
           *_wrapped("subjects", [f"{read['subjects']} in the file: {read['matched']} matched to a described subject",
                                  f"{read['unmatched']} unmatched"]),
           *_wrapped("tests", [f"{plural(read['described_tests'], 'test')} of "
                               f"{plural(read['with_test'], 'described subject')}",
                               f"{read['without_test']} of {plural(read['described'], 'described subject')} with "
                               "no test"]),
           *_prose("rule", measure_rule(s).replace(f"within {s['main']} days", "within the window", 1)),
           line("windows", f"{windows}; minimum spans {spans}")]
    if s.get("left_out"):  # a select folder only (0.12.0)
        out += _wrapped("sets", [f"{name} left out (select did not list {join_words(missing)})"
                                 for name, missing in s["left_out"]])
    for c in m["sets"]:
        qualify = c["windows"][s["main"]]
        funnel = [plural(c["subjects"], "subject"), f"{c['visits_1plus']} with 1+ visits with the scans",
                  f"{c['visits_2plus']} with 2+"]
        funnel += [f"{c['windows'][w]} {'with a test ' if k == 0 else ''}within {w} d"
                   for k, w in enumerate(s["widest"])]
        out += ["", f"{name} and {c['name']}, {qualify} of {plural(c['subjects'], 'subject')} "
                    f"{'qualifies' if qualify == 1 else 'qualify'} at {s['main']} d",
                *_wrapped("funnel", funnel),
                line(f"span at {s['main']} d", bins_text(c["spans"], SPAN_STEPS)),
                *_wrapped("windows", [f"{w} d: {n}" for w, n in c["windows"].items()])]
        for ms in c["min_spans"]:
            label = "any span" if not ms["years"] else f"{number(ms['years'])} y apart"
            items = [f"{plural(ms['pair'], 'subject')}; with a test within {s['widest'][0]} d "
                     f"{ms['windows'][s['widest'][0]]}"]
            items += [f"within {w} d {ms['windows'][w]}" for w in s["widest"][1:]]
            out += _wrapped(label, items)
    return out


def render(f):
    """The summary text from what summarize counted (summarize.run). f["kind"] is master (the default) or derivative."""
    c = f["counts"]
    master = f.get("kind", "master") == "master"
    chosen = not master
    out = list(f.get("warnings", ()))
    out += [f"mri-dicom-pipeline summarize {f['version']}", MASTER_COUNTED if master else DERIVATIVE_COUNTED,
            f"scope: {f['scope']}"]
    if not master:
        out += [f"selection.csv: {f['written']}; {plural(f['n_subjects_file'], 'subject')}, "
                f"{plural(f['n_visits_file'], 'visit')}", f"since select: {f['since']}", f"select: {f['select']}"]
    out += [f["modalities"], f["criteria_line"]]
    out += _status(f) if master else _availability(f)
    out += ["", f"Visits, {c['visits']} of {plural(c['subjects'], 'subject')}"]
    if c["visits"]:
        labels = (("0",) if c["visits_each"].get("0") else ()) + VISIT_BINS
        present = [f"{m} {c['presence'][m]}" for m in MODALITY_ORDER if c["presence"].get(m)]
        out += [*_wrapped("visits each", bins_items(c["visits_each"], labels)),
                *_wrapped("first to last", bins_items(c["first_to_last"], FOLLOW_LABELS)),
                *_wrapped("by year", [f"{y} {c['by_year'][y]}" for y in sorted(c["by_year"])]),
                *_wrapped("modalities", present or ["none"])]
    for m, facts in c["modalities"]:
        out += _modality(m, facts, c["visits"], chosen, f.get("has_family", True))
    skipped = f.get("skipped_sets") or {}
    for key, facts in c["scan_sets"]:
        out += _scan_set(key, facts, c["subjects"], skipped.get(key, ""))
    if "measure" in f:
        out += _measure(f["measure"])
    out += ["", "Scanners", *_wrapped("visits", ranked_items(c["scanners"]))]
    if f.get("result"):
        out += _result(f["result"], master)
    out += [""] + f["ending"]
    return "\n".join(out)
