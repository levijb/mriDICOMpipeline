"""The words of the summarize command's summary (0.10.0): counts only, never a subject ID, a visit date or a path,
so the owner can share it. ASCII only, as cohort's summary.
"""

from __future__ import annotations

import textwrap

from ..describe import (LABEL, QUALITY_BINS, SPAN_LABELS, VISIT_BINS, bins_text, join_words, line, plural,
                        ranked_text)
from ..plots.tables import units_text

REASON_WORDS = {"not_converted": "waiting for a conversion", "output_modified": "output modified",
                "needs_conversion": "needing a new conversion", "extraction_invalid": "extraction changed",
                "recovery_open": "waiting for an interrupted run's recovery",
                "accepted_partial": "accepted partial, not allowed", "metadata_read_failed": "headers unreadable",
                "undated": "no visit date"}
FAMILIES = 5  # past this many, the protocols line folds families into other
WIDTH = 118


def _wrapped(label, text):
    """A block line, wrapped under its text."""
    lines = textwrap.wrap(text, WIDTH - LABEL - 2) or [""]
    return [line(label, lines[0])] + [" " * (LABEL + 2) + rest for rest in lines[1:]]


def modalities_line(listed, source, localizer_named):
    words = join_words(listed) if listed else "none present"
    if source == "default":
        return f"modalities: {words} (default; --modalities all for every modality)"
    if source == "option":
        return f"modalities: {words} (--modalities)"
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
           line("conversion", conversion), line("ZIPs waiting", zips), line("described", described)]
    if f["outside"] is not None:
        out.append(line("outside dates", plural(f["outside"], "visit")))
    return out


def _modality(m, facts, n_visits):
    n = facts["visits"]
    share = f" ({round(100 * n / n_visits)}%)" if n_visits else ""
    if not n:
        return ["", f"{m}, 0 visits"]
    families = facts["families"]
    total = sum(families.values())
    ordered = sorted(families, key=lambda k: (-families[k], k))
    shown = [f"{k} {round(100 * families[k] / total)}%" for k in ordered[:FAMILIES]]
    rest = sum(families[k] for k in ordered[FAMILIES:])
    if rest:
        shown.append(f"other {round(100 * rest / total)}%")
    return ["", f"{m}, {plural(n, 'visit')}{share}",
            line("quality", bins_text(facts["quality"], QUALITY_BINS)),
            line("field strength", ranked_text(facts["field"])),
            line("manufacturer", ranked_text(facts["maker"])),
            *_wrapped("protocols", f"{units_text(total, m)}: " + ", ".join(shown))]


def render(f):
    """The summary text from what summarize counted (summarize.run)."""
    c = f["counts"]
    out = [f"mri-dicom-pipeline summarize {f['version']}", f"scope: {f['scope']}", f["modalities"]]
    out += _status(f)
    out += ["", f"Visits, {c['visits']} of {plural(c['subjects'], 'subject')}"]
    if c["visits"]:
        out += [line("visits each", bins_text(c["visits_each"], VISIT_BINS)),
                line("first to last", bins_text(c["first_to_last"], SPAN_LABELS)),
                *_wrapped("by year", ", ".join(f"{y} {c['by_year'][y]}" for y in sorted(c["by_year"])))]
    for m, facts in c["modalities"]:
        out += _modality(m, facts, c["visits"])
    out += ["", "Scanners", line("visits", ranked_text(c["scanners"]))]
    out += [""] + f["ending"]
    return "\n".join(out)
