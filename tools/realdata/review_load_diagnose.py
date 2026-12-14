"""Rules revision 5 diagnosis: why select leaves T1 and FLAIR choices for a person (review-load, step 1).

    python tools/realdata/review_load_diagnose.py --project /path/to/project --output /path/to/output
    python tools/realdata/review_load_diagnose.py --project D:\\mri_project --output D:\\round4\\Selected_050

Reads the last select run's selection.csv (in --output, or the file --selection names), the project's state
index (Reports/.state/index.json) and select's header cache (Reports/.selection_cache), and runs the
installed package's identity and rules again on every evaluated visit, as select does. Duplicate copies are
compared by reading their NIfTI files, as select does (--no-images: identical files only). The DICOM headers
of the few sessions that need them are read once (--no-dicom: skip): for the descriptions of label conflicts
(tested in memory, never kept), the stacks of mixed series and the series of volumes without a record.

Sections:
  A  Reproduction: the review rows of selection.csv, and whether the run here makes the same decisions.
  B  contrast_unknown: where the visit's post evidence comes from (evidence, roles, acquired or secondary
     images), the T1's time and series number against the anchor and against every post-evidence series,
     whether its series numbers can order series at all (0, reused), minutes to the first post series, phase
     words in its description tokens, and each case listed without identifiers; the same facts for T1
     decisions made by timing; and the timing rules tried on T1s whose phase their own series give.
  C  label_parameter_conflict: label, parameter family, description tokens, TI, TR, TE and mr_acq per pattern,
     and description tests (FLAIR, a T1 or T2 token, dark-fluid) from the headers.
  D  metadata_unavailable: which trigger fired, by manufacturer and model; why a series record is missing;
     the parameters of volumes whose parameters name no family.
  E  mixed_series: what differs between the stacks of each mixed series.
  F  Candidate rules (variants()): how many review rows each would decide, and every decision outside them it
     would change. K0 runs this script's copy of today's contrast rule and must change nothing. Run 2 adds the
     gap and naming combinations of the proposed contrast rule (R5), the label-scoped families with stated
     ranges (U2), the MPRAGE boundary (B1) and the proposed final combinations (FINAL).
  H  Changes explained: for the variants marked for it, every decision whose outcome, candidate or reasons
     change, with the mechanism (winners' contrast, acquisitions changing role, phase changes, secondary post
     evidence, candidates acquired at one time).

Step 3 (rules revision 5) uses two options, with review_load_compare.py:
  --save-final-code FILE, run with the package before (0.5.0) and the profile the new select run will use, writes
  the FINAL-CODE decisions (gap 5 min, naming all + L1 + L2 + U2 + B1) that the implemented select must reproduce;
  --save-base FILE writes the decisions of the installed package. Each file holds one entry per selection.csv row,
  in its order, and a digest of that order: no subject, session, path or description.

Read only: files are opened for reading, and nothing is written but those two files. Printed: counts, roles,
reasons, families, vocabulary tokens (identity.VOCABULARY), ImageType values, sequence fields, timings in ms,
minutes and series number differences relative to a T1, manufacturers and models; never a subject ID, date, time
of day, path, file name, UID or series description. Needs the installed package (pydicom for the headers). On a cluster, run
it as a job: it reads every visit's cache and some sessions' DICOM headers.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import copy
import csv
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sys
import time
import types

from mri_dicom_pipeline import __version__, fsutil
from mri_dicom_pipeline.selection import command, identity, rules
from mri_dicom_pipeline.selection import metadata as meta

SELECTED = ("selected", "selected_fallback")
NOT_EVALUATED = {"source_not_ready", "session_excluded"}
SCANNER_REASONS = {"field_strength_unknown", "manufacturer_unknown"}
PHASE_TOKENS = {"PRE", "POST", "GAD", "GADO", "CONTRAST", "C"}
KNOWN_EVIDENCE = ("bolus_time", "agent_tag", "description", "reformat_description")
STACK_FIELDS = ("rows", "cols", "pixel", "iop", "tr", "ti", "flip", "image_type")


# ---- small helpers ------------------------------------------------------------------------------------------

def read_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def names(reasons):
    """Reason names of a selection.csv reasons cell, without their counts: metadata_unavailable(2) -> name."""
    return [r.split("(", 1)[0] for r in reasons.split(";") if r]


def num(value, digits=0):
    if value is None:
        return "-"
    value = round(float(value), digits)
    return str(int(value)) if digits == 0 else f"{value:.{digits}f}"


def show(title, counter, indent="  ", limit=None):
    print(f"{indent}{title}" if title else "", end="\n" if title else "")
    items = sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0])))
    for key, n in items[:limit]:
        label = " | ".join(map(str, key)) if isinstance(key, tuple) else str(key)
        print(f"{indent}  {n:5d}  {label}")
    if limit and len(items) > limit:
        print(f"{indent}  ({len(items) - limit} more patterns, {sum(n for _, n in items[limit:])} rows)")
    if not items:
        print(f"{indent}  (none)")


def rel(a, b):
    if a is None or b is None:
        return "missing"
    return "before" if a < b else "after" if a > b else "equal"


def over_all(x, values):
    """Where x lies against every known value: before_all, after_all, equal_some, between, missing."""
    known = [v for v in values if v is not None]
    if x is None:
        return "t1_missing"
    if not known:
        return "posts_missing"
    if all(x < v for v in known):
        return "before_all"
    if all(x > v for v in known):
        return "after_all"
    return "equal_some" if any(x == v for v in known) else "between"


def seconds_bin(dt):
    if dt is None:
        return "-"
    for limit, label in ((-3600, "< -60 min"), (-600, "-60..-10 min"), (-60, "-10..-1 min"), (0, "-1..0 min")):
        if dt < limit:
            return label
    if dt == 0:
        return "0"
    for limit, label in ((60, "0..1 min"), (600, "1..10 min"), (3600, "10..60 min")):
        if dt <= limit:
            return label
    return "> 60 min"


def scanner(series):
    """(manufacturer, model) of a visit: the most common pair among its series records."""
    pairs = Counter((s.get("manufacturer") or "?", s.get("model") or "?") for s in series.values())
    return sorted(pairs, key=lambda p: (-pairs[p], p))[0] if pairs else ("?", "?")


def params(v):
    """The parameter set setup_volume classifies a volume by (identity.setup_volume)."""
    sc = v.sidecar
    if v.mixed or v.series is None:
        return {"mr_acq": sc.get("MRAcquisitionType"), "scan_seq": identity._sequence_tokens(sc.get("ScanningSequence")),
                "seq_var": identity._sequence_tokens(sc.get("SequenceVariant")), "scan_opt": [],
                "tr": identity._ms(sc.get("RepetitionTime")), "te": v.te, "ti": identity._ms(sc.get("InversionTime"))}
    return {"mr_acq": v.s("mr_acq"), "scan_seq": v.s("scan_seq") or [], "seq_var": v.s("seq_var") or [],
            "scan_opt": v.s("scan_opt") or [], "tr": v.s("tr_ms"), "te": v.te, "ti": v.s("ti_ms")}


def param_text(p):
    return (f"{p['mr_acq'] or '-'} seq={'/'.join(p['scan_seq']) or '-'} var={'/'.join(p['seq_var']) or '-'} "
            f"TR={num(p['tr'])} TE={num(p['te'], 1)} TI={num(p['ti'])}")


# ---- the visit, as select builds it ----------------------------------------------------------------------------

class Visit:
    def __init__(self, project, subject, labels):
        self.subject, self.labels = subject, sorted(labels, key=command.session_order)
        self.parts = [fsutil.read_json(Path(project) / "Reports" / ".selection_cache" / subject / f"{label}.json")
                      for label in self.labels]
        self.series = command.visit_series([d["series"] for d in self.parts])
        self.records = [r for d in self.parts for r in d["volumes"]]
        self.scanner = scanner(self.series)

    def part_of(self, relpath):
        label = relpath.split("/")[2] if relpath.count("/") >= 3 else ""
        return self.labels.index(label) if label in self.labels else 0

    def by_number(self, record):
        """Keys of the non-mixed series of the record's own session whose series number is its sidecar's."""
        number = record["sidecar"].get("SeriesNumber")
        try:
            number = int(number)
        except (TypeError, ValueError):
            return []
        own = self.parts[self.part_of(record["relpath"])]["series"]
        return sorted(k for k, s in own.items() if not s.get("mixed") and s.get("series_number") == number)

    def analyze(self, profile, hook=None, tweak=None, patches=None):
        volumes = []
        for r in self.records:
            series = self.series.get(r["sidecar"].get("source_series_key"))
            if hook is not None:
                series = hook(self, r, series)
            volumes.append(identity.Volume(relpath=r["relpath"], sha256=r["sha256"], folder=r["folder"],
                                           token=r["token"], companions=r["companions"], sidecar=r["sidecar"],
                                           dims=r["dims"], gradients=r["gradients"], series=series,
                                           json_sha256=r["json_sha256"]))
        originals = {name: getattr(identity, name) for name in patches or {}}
        for name, function in (patches or {}).items():
            setattr(identity, name, function)
        try:
            session = identity.analyze(self.series, volumes, profile["roles"]["DWI"].get("min_tensor_directions", 6),
                                       profile["contrast_unknown"])
        finally:
            for name, function in originals.items():
                setattr(identity, name, function)
        if tweak is not None:
            tweak(session, self.series)
        return session


# ---- contrast (identity.assign_phases, rule 5) -------------------------------------------------------------

def acquired(s):
    """A series acquired on the scanner: no secondary image (ImageType value 1 or 2 SECONDARY: a screen save or a
    scanned document, whose time is not a scan time), and it has acquisition parameters (an MR acquisition type or
    a scanning sequence; old Philips headers give the sequence without the type)."""
    return "SECONDARY" not in (s.get("image_type") or [])[:2] and bool(s.get("mr_acq") or s.get("scan_seq"))


def post_word(s):
    """True when a series' own description says post: a description phase of post (POST, +C, GAD, GADO,
    CONTRAST) or the vocabulary token C."""
    s = s or {}
    return s.get("desc_phase") == "post" or "C" in (s.get("desc_tokens") or [])


def naming(items, own_word, mode):
    """The exam's naming condition. mode None: no condition. 'all': every post series named, the T1 not. 'first':
    the earliest post series (by time) named, the T1 not."""
    if mode is None:
        return True
    if own_word or not items:
        return False
    if mode == "all":
        return all(it["word"] for it in items)
    timed = [it for it in items if it["t"] is not None]
    return bool(timed) and min(timed, key=lambda it: it["t"])["word"]


def anchor_items(series_records, acquisitions, first, exclude=frozenset()):
    """Every series with post evidence from rules 1-4, as assign_phases builds its anchor list (rule 5): time,
    series number, evidence, session part and whether it was acquired. exclude: series keys left out."""
    items = []
    for s in series_records:
        if s.get("mixed") or s["series_key"] in exclude:
            continue
        found = first.get(s["series_key"])
        if found and found[0] == "post":
            items.append({"key": s["series_key"], "t": s.get("acq_rel_s"), "n": s.get("series_number"),
                          "evidence": found[1], "part": identity.sitting_of(s), "acquired": acquired(s), "acq": None,
                          "word": post_word(s)})
    for a in acquisitions:
        keys = {m.series["series_key"] for m in a.members if m.series and not m.mixed}
        if a.phase == "post" and a.evidence == "reformat_description" and not keys & exclude:
            items.append({"key": None, "t": a.primary.s("acq_rel_s"), "n": a.primary.s("series_number"),
                          "evidence": "reformat_description", "part": sitting(a.primary), "acquired": True,
                          "acq": a, "word": post_word(None if a.primary.mixed else a.primary.series)})
    return items


def post_items(session, series, exclude=frozenset()):
    """anchor_items with the roles of each series' volumes ('no_volume' when it has none)."""
    first = identity.series_phases(list(series.values()))
    roles = defaultdict(set)
    for v in session.volumes:
        if v.series and not v.mixed:
            roles[v.series["series_key"]].add((v.role or "no_role") + ("" if v.kind == "native" else "/" + v.kind))
    items = anchor_items(list(series.values()), session.acquisitions, first, exclude)
    for it in items:
        it["roles"] = {it["acq"].role} if it["acq"] is not None else roles.get(it["key"]) or {"no_volume"}
    return items


def sitting(v):
    """A volume's sitting in its visit (identity.sitting_of; 0 for a mixed series or one without a record)."""
    return identity.sitting_of(None if v.mixed else v.series)


def clean_numbers(series_records, spread_s=60):
    """{series_key: series number or None}: None when the number can't order series: missing, 0 (a placeholder:
    real exports share it between many series), or shared with a series of the same sitting acquired more than
    spread_s apart (numbering restarted). Copies at one time keep their number."""
    times = defaultdict(list)
    for s in series_records:
        times[(identity.sitting_of(s), s.get("series_number"))].append(s.get("acq_rel_s"))
    out = {}
    for s in series_records:
        n, part = s.get("series_number"), identity.sitting_of(s)
        known = [t for t in times[(part, n)] if t is not None]
        bad = n is None or n - part * command.VISIT_NUMBER_GAP == 0 or (
            len(known) > 1 and max(known) - min(known) > spread_s)
        out[s["series_key"]] = None if bad else n
    return out


def number_status(s, series):
    if not s or s.get("mixed"):
        return "no record"
    n, part = s.get("series_number"), identity.sitting_of(s)
    if n is None:
        return "missing"
    if n - part * command.VISIT_NUMBER_GAP == 0:
        return "zero"
    return "shared with a series at another time" if clean_numbers(list(series.values())).get(
        s["series_key"]) is None else "usable"


def gated(rule, min_gap_s, naming_mode=None, always=False):
    """A rule whose 'pre' by time alone (some post series compared by time only: no usable number on one side)
    needs the T1 at least min_gap_s before every post series, and the naming condition (naming()). always: the
    gates apply to every 'pre', also one that both measures give."""
    def gate_rule(t, n, items, own_word=False):
        found = rule(t, n, items)
        if found == "pre" and (always or not all(n is not None and it["n"] is not None for it in items)):
            times = [it["t"] for it in items if it["t"] is not None]
            if t is None or not times or min(times) - t < min_gap_s or not naming(items, own_word, naming_mode):
                return None
        return found
    return gate_rule


COMBOS = [(0, None), (5, None), (10, None), (0, "all"), (5, "all"), (10, "all"), (0, "first"), (5, "first"),
          (10, "first")]


def combo_name(gap, mode):
    return f"gap {gap:>2} min, naming {mode or 'none'}"


def combined(t, n, items, own_word=False):
    """Today's rule, then K2 where it says nothing."""
    return rule_today(t, n, items) or rule_every(t, n, items)


def r5_strict(gap, mode):
    """The strict variant: the gates apply to every pre by timing, today's included."""
    return phases_with(gated(combined, gap * 60, mode, always=True), acquired_only=True, clean=True)


def r5_rule(gap, mode):
    """The proposed rule 5: today's rule on cleaned numbers and acquired anchors, then K2 with the gates."""
    return phases_with(gated(rule_every, gap * 60, mode), acquired_only=True, keep_today=True, clean=True)


def gap_bin(t, items):
    """Minutes from the T1 to the first post series (by time), in bins."""
    times = [it["t"] for it in items if it["t"] is not None]
    if t is None or not times:
        return "-"
    gap = (min(times) - t) / 60
    if gap <= 0:
        return "after or at the first post"
    for limit, label in ((1, "0-1 min"), (3, "1-3 min"), (5, "3-5 min"), (10, "5-10 min"), (20, "10-20 min"),
                         (60, "20-60 min")):
        if gap < limit:
            return label
    return ">= 60 min"


def phases_with(rule, acquired_only=False, keep_today=False, clean=False):
    """identity.assign_phases with another rule 5, for section F. rule(t, number, items) -> 'pre', 'post' or None.
    acquired_only: the anchor list holds acquired series only (acquired()). keep_today: today's rule first, the
    other rule only where today's says nothing. clean: series numbers that can't order series count as missing
    (clean_numbers). Rules 1-4 and the presumed-pre fallback are unchanged."""
    def assign(acquisitions, groups, series_records, contrast_unknown):
        first = identity.series_phases(series_records)
        for acq in acquisitions:
            found = {first[m.series["series_key"]] for m in acq.members
                     if m.series and not m.mixed and m.series["series_key"] in first}
            phases = {p for p, _ in found}
            if len(phases) > 1:
                acq.phase, acq.evidence = "unknown", "members_disagree"
                acq.warnings.append("contrast_members_disagree")
            elif found:
                acq.phase, acq.evidence = sorted(found)[0]
            else:
                reformat = sorted({g.series.get("desc_phase") for g in groups if g.parent is acq and g.kind == "reformat"
                                   and g.series and g.series.get("desc_phase")})
                if len(reformat) == 1:
                    acq.phase, acq.evidence = reformat[0], "reformat_description"
        every = anchor_items(series_records, acquisitions, first)
        any_post = any(it["t"] is not None and it["n"] is not None for it in every) or any(
            p == "post" for p, _ in first.values())
        items = [it for it in every if it["acquired"]] if acquired_only else every
        numbers = clean_numbers(series_records) if clean else None
        if clean:
            items = [dict(it, n=numbers.get(it["key"] if it["acq"] is None else
                                            (it["acq"].primary.series or {}).get("series_key"))) for it in items]

        def number(s):
            s = s or {}
            return numbers.get(s.get("series_key")) if clean else s.get("series_number")

        def fallback(item, t, number, own_word):
            timed = rule(t, number, items, own_word=own_word)
            if keep_today:
                timed = rule_today(t, number, items) or timed
            if timed:
                item.phase, item.evidence = timed, "timing"
            elif not any_post and contrast_unknown == "presume_pre":
                item.phase, item.evidence = "pre", "presumed"
            else:
                item.phase, item.evidence = "unknown", "none"

        for acq in acquisitions:
            if acq.evidence == "none" and acq.phase == "unknown":
                p = acq.primary
                fallback(acq, p.s("acq_rel_s"), number(None if p.mixed else p.series),
                         post_word(None if p.mixed else p.series))
        for group in groups:
            if group.series and group.series["series_key"] in first:
                group.phase, group.evidence = first[group.series["series_key"]]
            else:
                fallback(group, (group.series or {}).get("acq_rel_s"), number(group.series), post_word(group.series))
    return assign


def anchor_of(items):
    both = [(it["t"], it["n"]) for it in items if it["t"] is not None and it["n"] is not None]
    return min(both) if both else None


def anchor_item(items):
    both = [it for it in items if it["t"] is not None and it["n"] is not None]
    return min(both, key=lambda it: (it["t"], it["n"])) if both else None


def rule_today(t, n, items, own_word=False):
    """identity.assign_phases' by_timing: against the earliest post series that has both fields."""
    anchor = anchor_of(items)
    if anchor is None or t is None or n is None:
        return None
    if t > anchor[0] and n > anchor[1]:
        return "post"
    if t < anchor[0] and n < anchor[1]:
        return "pre"
    return None


def rule_every(t, n, items, own_word=False):
    """Candidate K2: against every post-evidence series, on each measure both have (at least one per series).
    pre when every comparison says before; post when, against some series, every comparison says after and no
    series contradicts; anything else (a contradiction, an equal value, a series with nothing to compare) None."""
    if not items:
        return None
    after = False
    for it in items:
        pairs = [(x, y) for x, y in ((t, it["t"]), (n, it["n"])) if x is not None and y is not None]
        if not pairs:
            return None
        if all(x < y for x, y in pairs):
            continue
        if all(x > y for x, y in pairs):
            after = True
            continue
        return None
    return "post" if after else "pre"


def rule_one(measure):
    """Candidates K3 (time only) and K4 (series number only): before every post series by that measure, or after
    the earliest; series without the measure are ignored."""
    def rule(t, n, items, own_word=False):
        x = t if measure == "t" else n
        known = [it[measure] for it in items if it[measure] is not None]
        if x is None or not known:
            return None
        if all(x < y for y in known):
            return "pre"
        return "post" if x > min(known) else None
    return rule


def basis(t, n, items):
    """What rule_every compared: both measures against every series, or one measure against some."""
    kinds = set()
    for it in items:
        kinds.add(("time" if t is not None and it["t"] is not None else "") +
                  ("+number" if n is not None and it["n"] is not None else ""))
    if kinds == {"time+number"}:
        return "both, every series"
    return "one measure for some series: " + ",".join(sorted(k.strip("+") or "nothing" for k in kinds))


def contrast_facts(acq, session, series, exclude_own=False):
    p = acq.primary
    own = {m.series["series_key"] for m in acq.members if m.series and not m.mixed} if exclude_own else set()
    items = post_items(session, series, frozenset(own))
    t, n = p.s("acq_rel_s"), p.s("series_number")
    anchor = anchor_of(items)
    item = anchor_item(items)
    acq_items = [it for it in items if it["acquired"]]
    numbers = clean_numbers(list(series.values()))
    clean_items = [dict(it, n=numbers.get(it["key"] if it["acq"] is None else
                                          (it["acq"].primary.series or {}).get("series_key"))) for it in acq_items]
    n_clean = numbers.get((p.series or {}).get("series_key")) if not p.mixed else None
    k7 = rule_today(t, n_clean, clean_items) or rule_every(t, n_clean, clean_items)
    k8 = rule_today(t, n_clean, clean_items) or gated(rule_every, 600)(t, n_clean, clean_items)
    own_word = post_word(None if p.mixed else p.series)
    timeless = [dict(it, n=None) for it in acq_items]
    combos = {}
    for gap, mode in COMBOS:
        rule = gated(rule_every, gap * 60, mode)
        combos[combo_name(gap, mode)] = (
            rule_today(t, n_clean, clean_items) or rule(t, n_clean, clean_items, own_word=own_word) or "none",
            rule(t, None, timeless, own_word=own_word) or "none",
            gated(combined, gap * 60, mode, always=True)(t, n_clean, clean_items, own_word=own_word) or "none")
    # The T1's exam is its sitting (rules revision 7): its session, or the sessions of one exam's separate exports.
    own_part = sitting(p)
    session_series = [s for s in series.values() if identity.sitting_of(s) == own_part]
    zeros = sum(1 for s in session_series if s.get("series_number") is not None
                and s["series_number"] - own_part * command.VISIT_NUMBER_GAP == 0)
    restarted = sum(1 for s in session_series if numbers.get(s["series_key"]) is None and s.get("series_number")
                    and s["series_number"] - own_part * command.VISIT_NUMBER_GAP != 0)
    part = sitting(p)
    n_parts = len({s.get("visit_part", 0) for s in series.values()})
    return {
        "visit_sessions": n_parts,
        "anchor_source": f"{item['evidence']}:{','.join(sorted(item['roles']))}" if item else "-",
        "anchor_session": "-" if item is None else "same sitting" if item["part"] == part else (
            "anchor in an earlier sitting" if item["part"] < part else "anchor in a later sitting"),
        "anchor_kind": "-" if item is None else "acquired" if item["acquired"] else "secondary or no MR type",
        "post_kinds": (f"acquired {len(acq_items)}, secondary or no MR type {len(items) - len(acq_items)}"),
        "post_sources": ", ".join(sorted({f"{it['evidence']}:{r}" for it in items for r in it["roles"]})) or "none",
        "post_evidence": ", ".join(sorted({it["evidence"] for it in items})) or "none",
        "n_posts": len(items),
        "posts_missing": (f"time {sum(it['t'] is None for it in items)}, "
                          f"number {sum(it['n'] is None for it in items)} of {len(items)}"),
        "t1_fields": f"time {'known' if t is not None else 'missing'}, number {'known' if n is not None else 'missing'}",
        "anchor": "none (no post series has both)" if anchor is None else "found",
        "vs_anchor": (rel(t, anchor[0] if anchor else None), rel(n, anchor[1] if anchor else None)),
        "vs_every_post": (over_all(t, [it["t"] for it in items]), over_all(n, [it["n"] for it in items])),
        "time_to_anchor": seconds_bin(t - anchor[0] if anchor and t is not None else None),
        "phase_tokens": ",".join(sorted(PHASE_TOKENS & set(p.s("desc_tokens") or []))) or "none",
        "desc_tokens": " ".join(p.s("desc_tokens") or []) or "(none)",
        "own_agent_tag": bool(p.s("contrast_agent")),
        "manufacturer": p.s("manufacturer") or "?",
        "family": acq.family, "label": p.folder,
        "today": rule_today(t, n, items) or "none",
        "K2_every": rule_every(t, n, items) or "none",
        "K2_basis": basis(t, n, items) if rule_every(t, n, items) else "-",
        "K3_time": rule_one("t")(t, n, items) or "none",
        "K4_number": rule_one("n")(t, n, items) or "none",
        "K5_acquired": rule_today(t, n, acq_items) or "none",
        "K6_acq+every": rule_today(t, n, acq_items) or rule_every(t, n, acq_items) or "none",
        "t1_number": number_status(p.series, series),
        "numbers_in_session": f"zero {'some' if zeros else 'none'}, reused at another time "
                              f"{'some' if restarted else 'none'}",
        "gap_to_acquired_post": gap_bin(t, acq_items),
        "K7_clean": k7 or "none",
        "K8_clean_gap10": k8 or "none",
        "own_word": own_word,
        "acq_position": over_all(t, [it["t"] for it in acq_items]),
        "N_all": naming(acq_items, own_word, "all"),
        "N_first": naming(acq_items, own_word, "first"),
        "combos": combos,
    }


def case_listing(acq, session, series):
    """One contrast_unknown case without identifiers: the T1, then each post series relative to it (minutes, series
    number difference), its evidence, roles, kind, vocabulary tokens and ImageType values."""
    p = acq.primary
    t, n = p.s("acq_rel_s"), p.s("series_number")
    lines = [f"{p.s('manufacturer') or '?'} {acq.family} number {number_status(p.series, series)} "
             f"[{' '.join(p.s('desc_tokens') or [])}] {'/'.join(p.image_type[:4])}"]
    items = post_items(session, series)
    for it in sorted(items, key=lambda it: (it["t"] is None, it["t"] or 0, str(it["n"]))):
        record = series.get(it["key"]) if it["key"] else (it["acq"].primary.series or {})
        dt = "?" if it["t"] is None or t is None else f"{(it['t'] - t) / 60:+.1f}"
        dn = "?" if it["n"] is None or n is None else f"{it['n'] - n:+d}"
        lines.append(f"      {dt:>7} min  {dn:>8}  {it['evidence']:<20} {','.join(sorted(it['roles'])):<24} "
                     f"{'acquired' if it['acquired'] else 'secondary'} [{' '.join(record.get('desc_tokens') or [])}] "
                     f"{'/'.join((record.get('image_type') or [])[:4])}")
    return "\n".join(lines)


CONTRAST_KEYS = ("manufacturer", "label", "family", "visit_sessions", "post_evidence", "post_sources",
                 "post_kinds", "posts_missing", "t1_fields", "anchor", "anchor_source", "anchor_kind", "anchor_session",
                 "vs_anchor", "vs_every_post", "time_to_anchor", "phase_tokens", "desc_tokens", "own_agent_tag", "today",
                 "K2_every", "K2_basis", "K3_time", "K4_number", "K5_acquired", "K6_acq+every", "t1_number",
                 "numbers_in_session", "gap_to_acquired_post", "K7_clean", "K8_clean_gap10")


def print_combinations(the63, known, winners):
    """Run 2: what each combination of gap and naming condition decides, on the 63, on the T1s whose phase is
    known, and on today's T1 decisions made by timing (pre)."""
    groups = [("the 63", the63)] + [(g, [f for f in known if f["group"] == g]) for g in (
        "known pre", "known post, the first acquired post series", "known post, after another acquired post series")]
    groups.append(("timing-pre winners today", winners))
    print("\n  RUN 2: naming condition (every acquired post series named and the T1 not | the earliest named and the"
          " T1 not | the T1 named), by group:")
    for label, facts in groups:
        print(f"    {label:<45} n {len(facts):4d}   N_all {sum(f['N_all'] for f in facts):4d}   N_first "
              f"{sum(f['N_first'] for f in facts):4d}   T1 named {sum(f['own_word'] for f in facts):4d}")
    print("    columns: the 63 | known pre | known post, first acquired post series | known post, after another |"
          " today's timing-pre winners")
    for title, index in (("FULL rule (today's rule on cleaned numbers and acquired anchors, then gated K2)", 0),
                         ("TIME-ALONE part only (as if no series number could be used)", 1),
                         ("STRICT rule (the gates apply to every pre by timing, today's included)", 2)):
        print(f"\n  RUN 2: {title}: pre / post / none")
        print("    " + " " * 30 + "".join(f"{f'({len(facts)})':>18}" for _label, facts in groups))
        for gap, mode in COMBOS:
            name = combo_name(gap, mode)
            cells = []
            for _label, facts in groups:
                c = Counter(f["combos"][name][index] for f in facts)
                cells.append(f"{c['pre']}/{c['post']}/{c['none']}")
            print(f"    {name:<30}" + "".join(f"{cell:>18}" for cell in cells))


def print_contrast(title, facts, keys=CONTRAST_KEYS, limit=12):
    print(f"\n  {title}: {len(facts)}")
    for key in keys:
        show(key, Counter(f[key] for f in facts), indent="    ", limit=limit)


# ---- metadata_unavailable (identity.setup_volume, rules.gate) ------------------------------------------------

def triggers(v, visit):
    out = []
    if v.series is None:
        key = v.sidecar.get("source_series_key")
        if not key:
            out.append("no_series_record: sidecar has no series key")
        elif key == v.token:
            out.append("no_series_record: converter name fallback (output not named after an image UID in the map)")
        else:
            out.append("no_series_record: series key not in the header cache")
    elif v.series.get("multiframe"):
        out.append("multiframe")
    if v.part == "unknown":
        out.append("part_unknown (several parts, sidecar names none)")
    if len(v.s("echoes") or []) > 1 and v.te is None:
        out.append("echo_unmatched (sidecar TE matches no echo)")
    if v.family == "UNCLASSIFIED":
        out.append("unclassified (role from the label, parameters name no family)")
    return out or ["none of these (acquisition-level)"]


# ---- headers (only for the sessions that need them) --------------------------------------------------------

def desc_tests(description, protocol):
    """Names of the description tests that hold, from the classifier's token rules; the text is discarded."""
    raw = f" {description or ''} {protocol or ''} ".upper()
    tokens = [t for t in re.split(r"[^A-Z0-9*]+", raw) if t]

    def word(*p):
        return any(x in tokens for x in p)

    def contains(*p):
        return any(x in t for t in tokens for x in p)

    def prefix(base):
        return any(re.fullmatch(base + r"[A-Z]*", t) for t in tokens)

    def sequence(*parts):
        return any(tuple(tokens[i:i + len(parts)]) == parts for i in range(len(tokens) - len(parts) + 1))

    tests = {"flair": contains("FLAIR"), "t1_token": prefix("T1"), "t1_inside_token": contains("T1") and not prefix("T1"),
             "t2_token": prefix("T2"), "dark_fluid": sequence("DA", "FL") or contains("DAFL", "DARKFL") or (
                 word("DARK") and word("FLUID")), "tirm": contains("TIRM"), "space_cube": word("SPC", "SPACE", "CUBE"),
             "ir_word": word("IR"), "mprage": contains("MPRAGE")}
    return "+".join(k for k, v in tests.items() if v) or "none"


def read_headers(entry, wanted, errors):
    """{series key: facts} for one session's extraction; instances kept for the wanted series only."""
    import pydicom
    from pydicom.errors import InvalidDicomError
    inventory = fsutil.read_json(entry["extraction"]["inventory"])
    root = Path(entry["extraction"]["root"])
    found = {}
    for item in inventory["files"]:
        path = root / item["name"]
        try:
            try:
                ds = pydicom.dcmread(path, stop_before_pixels=True, specific_tags=meta.SELECT_TAGS)
            except InvalidDicomError:
                ds = pydicom.dcmread(path, force=True, stop_before_pixels=True, specific_tags=meta.SELECT_TAGS)
        except Exception as e:  # noqa: BLE001 - counted by type only
            errors[type(e).__name__] += 1
            continue
        key = meta._hash(str(ds.get("SeriesInstanceUID") or ""))
        f = found.setdefault(key, {"n": 0, "media_uid": 0, "modality": Counter(), "rows": 0, "number": None,
                                   "instances": [], "desc": None})
        f["n"] += 1
        file_meta = getattr(ds, "file_meta", None)
        f["media_uid"] += bool(file_meta is not None and file_meta.get("MediaStorageSOPInstanceUID"))
        f["modality"][str(ds.get("Modality", "") or "")] += 1
        f["rows"] += "Rows" in ds
        if f["number"] is None and ds.get("SeriesNumber") is not None:
            f["number"] = int(float(ds.get("SeriesNumber")))
        if key in wanted:
            try:
                f["instances"].append(meta._instance(ds))
            except Exception as e:  # noqa: BLE001
                errors["instance:" + type(e).__name__] += 1
            if f["desc"] is None:
                f["desc"] = desc_tests(str(ds.get("SeriesDescription", "") or ""), str(ds.get("ProtocolName", "") or ""))
    return found


def stacks_of(instances):
    def key(i):
        return (i["rows"], i["cols"], tuple(i["pixel"] or ()), tuple(i["iop"] or ()), i["tr"], i["ti"], i["flip"],
                tuple(t for t in i["image_type"] if t not in identity.PART_TOKENS))
    stacks = defaultdict(list)
    for i in instances:
        stacks[key(i)].append(i)
    return stacks


def mixed_facts(instances):
    stacks = stacks_of(instances)
    keys = list(stacks)
    differ = [STACK_FIELDS[k] for k in range(len(STACK_FIELDS)) if len({s[k] for s in keys}) > 1]
    spread = []
    for k, name in enumerate(STACK_FIELDS):
        if name in ("tr", "ti", "flip") and name in differ:
            values = [s[k] for s in keys if s[k] is not None]
            if values and min(values):
                spread.append(f"{name} {min(values):g}..{max(values):g}")
            else:
                spread.append(f"{name} missing in some")
    tokens = [set(s[7]) for s in keys]
    common = set.intersection(*tokens) if tokens else set()
    extra = sorted({t for ts in tokens for t in ts - common})
    orient = sorted(identity.orientation(st[0]["iop_full"]) or "-" for st in stacks.values())
    tes = {round(i["te"], 2) for i in instances if i["te"] is not None}
    return {"n_stacks": len(stacks), "differ": "+".join(differ) or "none",
            "sizes": "+".join(str(n) for n in sorted((len(v) for v in stacks.values()), reverse=True)),
            "orientations": "/".join(orient), "n_te": len(tes), "spread": "; ".join(spread) or "-",
            "image_type_differs_by": " ".join(extra) or "-"}


# ---- candidate rules (section F) ---------------------------------------------------------------------------

def label_tweak(test):
    def tweak(session, series):
        for v in session.volumes:
            if "label_parameter_conflict" in v.warnings and test(v):
                v.warnings.remove("label_parameter_conflict")
    return tweak


def flair_t1ir(v):
    return v.folder == "FLAIR" and v.family == "T1_2D_IR"


def t2_flair(v):
    return v.folder == "T2" and v.family.startswith("FLAIR_")


def label_family(v):
    """Candidate U1, label-scoped families: a family for a volume whose role came from its label (rule 5) because
    its parameters name none. T1 SE/TSE in 3D (SPACE or CUBE T1), unprepared 2D T1 gradient echo, and FLAIR with an
    inversion time of 1000-1400 ms (below the 1400 ms bound). Times in ms."""
    p = params(v)
    seq, var = set(p["scan_seq"]), set(p["seq_var"])
    tr, te, ti = p["tr"], p["te"], p["ti"]
    inversion = "IR" in seq or bool(ti)
    if tr is None or te is None:
        return None
    if v.folder in ("T1", "T1_POST"):
        if p["mr_acq"] == "3D" and "SE" in seq and not inversion and tr <= 1000 and te <= 30:
            return "T1_3D_TSE"
        if p["mr_acq"] == "2D" and "GR" in seq and not inversion and "MP" not in var and tr <= 700 and te <= 10:
            return "T1_2D_GRE"
    if v.folder == "FLAIR" and inversion and not seq & {"GR", "EP"} and ti is not None and 1000 <= ti < 1400             and tr >= 4000 and te >= 70:
        return {"3D": "FLAIR_3D", "2D": "FLAIR_2D"}.get(p["mr_acq"])
    return None


def family_tweak(session, series):
    for v in session.volumes:
        if v.family == "UNCLASSIFIED" and v.role_rule == 5:
            v.family = label_family(v) or v.family


def family_profile(profile):
    out = copy.deepcopy(profile)
    for role in ("T1", "T1_POST"):
        for tier in out["roles"][role]["tiers"]:
            if tier["name"] == "any":
                tier["families"] = tier["families"] + ["T1_3D_TSE", "T1_2D_GRE"]
    return out


def label_family_r5(v):
    """The proposed label-scoped families (U1 with stated ranges), for a volume whose role came from its label
    (rule 5) because its parameters name no family. Times in ms.
      T1_3D_TSE: label T1 or T1_POST; 3D; SE; no IR, no TI, no GR or EP; TR 300-800; TE 5-25.
      T1_2D_GRE: label T1 or T1_POST; 2D; GR; no IR, no TI, no EP, no MP; TR 150-500; TE 5 or less.
      FLAIR_3D_LOWTI: label FLAIR; 3D; inversion spin echo (IR or a TI, no GR or EP); TI 1200-1400; TR 4000 or
      more; TE 70 or more."""
    p = params(v)
    seq, var = set(p["scan_seq"]), set(p["seq_var"])
    tr, te, ti = p["tr"], p["te"], p["ti"]
    if tr is None or te is None:
        return None
    if v.folder in ("T1", "T1_POST"):
        if p["mr_acq"] == "3D" and "SE" in seq and not seq & {"GR", "EP", "IR"} and not ti and 300 <= tr <= 800 \
                and 5 <= te <= 25:
            return "T1_3D_TSE"
        if p["mr_acq"] == "2D" and "GR" in seq and not seq & {"IR", "EP"} and not ti and "MP" not in var \
                and 150 <= tr <= 500 and te <= 5:
            return "T1_2D_GRE"
    if v.folder == "FLAIR" and p["mr_acq"] == "3D" and ("IR" in seq or ti) and not seq & {"GR", "EP"} \
            and ti is not None and 1200 <= ti < 1400 and tr >= 4000 and te >= 70:
        return "FLAIR_3D_LOWTI"
    return None


def family_tweak_r5(session, series):
    """label_family_r5 as setup_volume would apply it: a T1 family also marks the volume T1-family, so a post
    phase makes it T1_POST (split_t1)."""
    for v in session.volumes:
        if v.family == "UNCLASSIFIED" and v.role_rule == 5:
            found = label_family_r5(v)
            if found:
                v.family = found
                v.t1_family = found.startswith("T1_")
    identity.split_t1(session.acquisitions, session.groups)


def family_profile_r5(profile):
    out = copy.deepcopy(profile)
    for role, families in (("T1", ["T1_3D_TSE", "T1_2D_GRE"]), ("T1_POST", ["T1_3D_TSE", "T1_2D_GRE"]),
                           ("FLAIR", ["FLAIR_3D_LOWTI"])):
        for tier in out["roles"][role]["tiers"]:
            if tier["name"] == "any":
                tier["families"] = tier["families"] + families
    return out


ORIGINAL_FAMILY = identity.structural_family


def family_b1(p):
    """Candidate B1: a 3D inversion-prepared gradient echo with TR exactly 3000 ms is T1_3D_IRGRE (today tr < 3000)."""
    found = ORIGINAL_FAMILY(p)
    if found is None and p.get("tr") is not None and abs(p["tr"] - 3000) < 1e-6:
        return "T1_3D_IRGRE" if ORIGINAL_FAMILY(dict(p, tr=2999.999)) == "T1_3D_IRGRE" else None
    return found


def chain(*tweaks):
    def tweak(session, series):
        for t in tweaks:
            t(session, series)
    return tweak


def variants(profile):
    """(name, profile, record hook, session tweak, identity patches, explain) of every candidate rule."""
    later = copy.deepcopy(profile)
    later["repeat_policy"] = "later"
    labels = chain(label_tweak(flair_t1ir), label_tweak(t2_flair))
    out = [
        ("K0 check: today's rule 5 through this script's copy (must change nothing)", profile, None, None,
         {"assign_phases": phases_with(rule_today)}, False),
        ("K5 contrast: today's rule, anchored on acquired series only (no secondary images)", profile, None, None,
         {"assign_phases": phases_with(rule_today, acquired_only=True)}, True),
        ("K7 contrast: K5 + unusable numbers missing + K2 where today's says nothing (no gates)", profile, None, None,
         {"assign_phases": phases_with(rule_every, acquired_only=True, keep_today=True, clean=True)}, False),
    ]
    for gap, mode in COMBOS[1:]:
        out.append((f"R5 contrast: K7 with time-alone pre gated by {combo_name(gap, mode)}", profile, None, None,
                    {"assign_phases": r5_rule(gap, mode)}, False))
    out += [
        ("L1 label: FLAIR label + T1_2D_IR family is no conflict", profile, None, label_tweak(flair_t1ir), None, False),
        ("L2 label: T2 label + FLAIR family is no conflict", profile, None, label_tweak(t2_flair), None, False),
        ("U1 (run 1) label-scoped families, FLAIR TI 1000-1400 as FLAIR_3D", family_profile(profile), None,
         family_tweak, None, False),
        ("U2 label-scoped families with the stated ranges, 'any' tier only (label_family_r5)",
         family_profile_r5(profile), None, family_tweak_r5, None, True),
        ("B1 MPRAGE boundary: TR 3000 ms is T1_3D_IRGRE", profile, None, None, {"structural_family": family_b1}, True),
        ("R1 profile repeat_policy later", later, None, None, None, False),
    ]
    for gap, mode in ((5, "all"), (10, "all")):
        out.append((f"R5-STRICT contrast: every pre by timing gated by {combo_name(gap, mode)}", profile, None, None,
                    {"assign_phases": r5_strict(gap, mode)}, True))
    for gap, mode in ((5, "all"), (10, "all"), (5, "first"), (10, None)):
        out.append((f"FINAL R5 ({combo_name(gap, mode)}) + L1 + L2 + U2 + B1 + repeat_policy later",
                    family_profile_r5(later), None, chain(family_tweak_r5, labels),
                    {"assign_phases": r5_rule(gap, mode), "structural_family": family_b1}, True))
    for gap, mode in ((5, "all"), (10, "all")):
        out.append((f"FINAL-CODE R5 ({combo_name(gap, mode)}) + L1 + L2 + U2 + B1, profile as given (step 3 compares"
                    f" the implemented code with this)", family_profile_r5(profile), None, chain(family_tweak_r5, labels),
                    {"assign_phases": r5_rule(gap, mode), "structural_family": family_b1}, False))
    return out


def explain(role, before, after, session, s2, visit):
    """One changed decision, as a pattern: outcomes and reasons, the winners' contrast, acquisitions that changed
    role, the candidates' phase changes, secondary post evidence in the visit, candidates acquired at one time."""
    base = {a.id: a for a in session.acquisitions}
    new = {a.id: a for a in s2.acquisitions}
    ids = {i for acqs in (base, new) for i, a in acqs.items() if rules.selection_role(a.role) == role}
    moved, phases = Counter(), set()
    for i in ids:
        a, b = base.get(i), new.get(i)
        if a is None or b is None:
            moved["regrouped"] += 1
            continue
        if a.role != b.role:
            moved[f"{a.role}->{b.role}"] += 1
        if (a.phase, a.evidence) != (b.phase, b.evidence):
            phases.add(f"{a.phase}:{a.evidence}->{b.phase}:{b.evidence}")

    def winner(d):
        w = d["winner"]
        return "-" if w is None or not hasattr(w, "primary") else f"{w.phase}:{w.evidence}/{w.family}"

    times = sorted(a.primary.s("acq_rel_s") for a in new.values()
                   if rules.selection_role(a.role) == role and a.primary.s("acq_rel_s") is not None)
    same_time = any(b - a < 1 for a, b in zip(times, times[1:]))
    secondary = any(not it["acquired"] for it in post_items(session, visit.series))
    return (role, f"{before['outcome']} [{';'.join(names(command.fmt(before['reasons'])))}]",
            f"{after['outcome']} [{';'.join(names(command.fmt(after['reasons'])))}]",
            f"winner {winner(before)} -> {winner(after)}",
            "moved " + (", ".join(f"{k} {n}" for k, n in sorted(moved.items())) or "none"),
            "phases " + ("; ".join(sorted(phases)) or "unchanged"),
            f"secondary post evidence {'yes' if secondary else 'no'}",
            f"candidates at one time {'yes' if same_time else 'no'}")


def convention(session, series):
    """T1-family acquisitions acquired after a named acquired post series of their session: named, tagged only,
    or neither; and whether every other acquired post series of the visit is named (a naming-convention exam)."""
    out = Counter()
    first = identity.series_phases(list(series.values()))
    for acq in session.acquisitions:
        p = acq.primary
        if acq.role not in ("T1", "T1_POST") or p.mixed or p.series is None or p.s("acq_rel_s") is None:
            continue
        own = {m.series["series_key"] for m in acq.members if m.series and not m.mixed}
        items = [it for it in anchor_items(list(series.values()), session.acquisitions, first, frozenset(own))
                 if it["acquired"] and it["part"] == sitting(p)]
        if not any(it["word"] and it["t"] is not None and it["t"] < p.s("acq_rel_s") for it in items):
            continue
        own_word = post_word(p.series)
        kind = "named" if own_word else "tagged, not named" if acq.evidence in ("agent_tag", "bolus_time") else \
            "neither named nor tagged"
        out[("naming-convention exam" if all(it["word"] for it in items) else "mixed naming", kind)] += 1
    return out


DECISION_CELLS = ("outcome", "decided_by", "candidate_id", "rule_recommendation", "reasons")


def decision_cells(d):
    """A decision as selection.csv writes its decision columns."""
    return [command.fmt(d[k]) for k in DECISION_CELLS]


def rows_key(rows):
    """A digest of selection.csv's row order (subject, session, role), so a saved file is only ever read against the
    same selection.csv. One sha256 over every row's key: no row can be read back from it."""
    return hashlib.sha256("\n".join(f"{r['subject_id']}/{r['session']}/{r['role']}" for r in rows).encode()).hexdigest()


def save_decisions(path, rows, decisions, kind):
    """One entry per selection.csv row, in its order: the decision cells, or null for a row not decided here.
    No subject, session, path or description."""
    data = {"kind": kind, "selector": command.SELECTOR_VERSION, "cells": list(DECISION_CELLS), "rows": len(rows),
            "rows_sha256": rows_key(rows),
            "decisions": [decisions.get((r["subject_id"], r["session"], r["role"])) for r in rows]}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)


# ---- main ---------------------------------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--project", required=True, help="project root (holds Reports/)")
    ap.add_argument("--output", required=True, help="select output root holding selection.csv")
    ap.add_argument("--selection", help="a selection.csv to read instead of OUTPUT/selection.csv")
    ap.add_argument("--profile", help="the profile JSON the select run used, if any")
    ap.add_argument("--overrides", help="reviewer overrides; default PROJECT/selection_overrides.csv if present")
    ap.add_argument("--no-images", action="store_true", help="don't read NIfTI files to compare duplicate copies")
    ap.add_argument("--no-dicom", action="store_true", help="don't read DICOM headers (sections C-E lose detail)")
    ap.add_argument("--no-listing", action="store_true", help="leave out the per-case listing of section B")
    ap.add_argument("--save-final-code", metavar="FILE",
                    help="write the decisions of FINAL-CODE (gap 5 min, naming all) for review_load_compare.py: one "
                         "entry per selection.csv row, in its order, with no subject, session or path")
    ap.add_argument("--save-base", metavar="FILE",
                    help="write the decisions of the installed package (the run here) the same way")
    args = ap.parse_args(argv)
    started = time.monotonic()
    project = Path(args.project)
    data = json.loads(Path(args.profile).read_text(encoding="utf-8")) if args.profile else None
    profile = rules.load_profile(data)
    overrides = command.load_overrides(args.overrides or project / "selection_overrides.csv")
    rows = read_csv(args.selection or os.path.join(args.output, "selection.csv"))
    index = fsutil.read_json(project / "Reports" / ".state" / "index.json")
    entries = {(e.get("subject_id"), e.get("label")): e for e in index.get("sessions", {}).values()}
    quiet = logging.getLogger("review_load_diagnose")
    quiet.addHandler(logging.NullHandler())
    quiet.propagate = False
    nifti_cfg = types.SimpleNamespace(niftis=project / "Niftis")
    cost = {"pairs": 0, "files": 0, "seconds": 0.0}

    print(f"review_load_diagnose: package {__version__}, selector {command.SELECTOR_VERSION}")
    print(f"selection.csv: {len(rows)} rows, selector_version "
          f"{', '.join(sorted({r.get('selector_version', '') for r in rows}))}, profile "
          f"{', '.join(sorted({r.get('profile', '') for r in rows}))}")
    print(f"profile here: {profile['name']}, contrast_unknown {profile['contrast_unknown']}, repeat_policy "
          f"{profile['repeat_policy']}, duplicate_policy {profile['duplicate_policy']}; override sessions "
          f"{len(overrides)}; duplicate copies {'identical files only' if args.no_images else 'compared'}")

    visits = defaultdict(dict)
    for r in rows:
        visits[(r["subject_id"], r["session"])][r["role"]] = r
    roles_listed = sorted({r["role"] for r in rows})
    print(f"roles in selection.csv: {', '.join(roles_listed)}; visits {len(visits)}")

    # A. review rows ------------------------------------------------------------------------------------------
    print("\nA. REVIEW ROWS (selection.csv) AND REPRODUCTION")
    review = Counter((r["role"], ";".join(names(r["reasons"]))) for r in rows if r["outcome"] == "review_required")
    show("review_required by role and reasons:", review)
    decided = Counter(r["role"] for r in rows if r["outcome"] in SELECTED)
    show("selected or selected_fallback by role:", decided)

    variant_list = variants(profile)
    saved = {"base": {}, "final_code": {}}
    final_code = next(k for k, v in enumerate(variant_list) if v[0].startswith("FINAL-CODE")
                      and combo_name(5, "all") in v[0])
    repro, repro_diff, skipped, load_errors, visit_errors = Counter(), Counter(), Counter(), Counter(), Counter()
    sim = [Counter() for _ in variant_list]
    explained = [Counter() for _ in variant_list]
    conventions = Counter()
    contrast_rows, timing_rows, known_rows = [], defaultdict(list), []
    label_rows, meta_rows, mixed_rows, repeat_rows = [], [], [], []
    wanted = defaultdict(set)  # (subject, label) -> series keys whose headers are read

    def process(visit, subject, label, roles):
        same = None if args.no_images else command.image_comparer(nifti_cfg, quiet, "visit", cost)
        ov = overrides.get((subject, label))
        session = visit.analyze(profile)
        decisions, _fates, info = rules.decide_session(session, profile, ov, same_image=same)
        acqs = {a.id: a for a in session.acquisitions}
        for role, row in roles.items():
            d = decisions[role]
            mine = (d["outcome"], command.fmt(d["reasons"]), d["candidate_id"], d["rule_recommendation"])
            theirs = (row["outcome"], row["reasons"], row["candidate_id"], row["rule_recommendation"])
            if mine == theirs:
                repro[role, "same"] += 1
            else:
                repro[role, "differs"] += 1
                repro_diff[(role, row["outcome"], ";".join(names(row["reasons"])), d["outcome"],
                            ";".join(names(command.fmt(d["reasons"]))))] += 1
        # the review rows' facts
        for role, row in roles.items():
            reasons = names(row["reasons"])
            if row["outcome"] in SELECTED and row["contrast_evidence"] == "timing" and role in ("T1", "T1_POST"):
                acq = acqs.get(row["candidate_id"])
                if acq is not None:
                    timing_rows[row["contrast_phase"]].append(contrast_facts(acq, session, visit.series))
            if row["outcome"] != "review_required":
                continue
            rec = acqs.get(row["rule_recommendation"])
            if "contrast_unknown" in reasons:
                if rec is None:
                    skipped["contrast_unknown: recommendation not found"] += 1
                else:
                    f = contrast_facts(rec, session, visit.series)
                    f["role"] = role
                    f["evidence_here"] = rec.evidence
                    f["listing"] = case_listing(rec, session, visit.series)
                    contrast_rows.append(f)
            if "label_parameter_conflict" in reasons:
                if rec is None:
                    skipped["label_parameter_conflict: recommendation not found"] += 1
                for m in (rec.members if rec else []):
                    if "label_parameter_conflict" not in m.warnings:
                        continue
                    p = params(m)
                    key = m.series["series_key"] if m.series and not m.mixed else None
                    label_rows.append({"role": role, "label": m.folder, "family": m.family,
                                       "manufacturer": visit.scanner[0], "model": visit.scanner[1],
                                       "params": param_text(p), "desc_tokens": " ".join(m.s("desc_tokens") or []),
                                       "session": (subject, visit.labels[visit.part_of(m.relpath)]), "key": key,
                                       "phase": rec.phase})
                    if key:
                        wanted[label_rows[-1]["session"]].add(key)
            if "metadata_unavailable" in reasons:
                for acq in session.acquisitions:
                    if rules.selection_role(acq.role) != role or "metadata_unavailable" not in info.get(acq.id, {}).get(
                            "reasons", []):
                        continue
                    for m in acq.members:
                        found = triggers(m, visit)
                        entry = {"role": role, "manufacturer": visit.scanner[0], "model": visit.scanner[1],
                                 "triggers": found, "label": m.folder, "family": m.family,
                                 "params": param_text(params(m)), "single_member": len(acq.members) == 1,
                                 "session": (subject, visit.labels[visit.part_of(m.relpath)]),
                                 "number_matches": None, "key": m.sidecar.get("source_series_key"),
                                 "eligible_others": sum(1 for a in session.acquisitions if a is not acq
                                                        and rules.selection_role(a.role) == role
                                                        and info.get(a.id, {}).get("eligible"))}
                        if m.series is None:
                            record = next(r for r in visit.records if r["relpath"] == m.relpath)
                            matches = visit.by_number(record)
                            entry["number_matches"] = len(matches)
                            entry["matched_key"] = matches[0] if len(matches) == 1 else None
                            entry["matched_multiframe"] = bool(matches and visit.series[matches[0]].get("multiframe"))
                            entry["matched_used"] = bool(matches) and any(
                                r["sidecar"].get("source_series_key") in matches for r in visit.records)
                            wanted[entry["session"]].add(entry["key"] or "")
                        meta_rows.append(entry)
            if "mixed_series" in reasons:
                for acq in session.acquisitions:
                    if rules.selection_role(acq.role) != role or "mixed_series" not in info.get(acq.id, {}).get(
                            "reasons", []):
                        continue
                    for m in acq.members:
                        if m.mixed:
                            s = (subject, visit.labels[visit.part_of(m.relpath)])
                            mixed_rows.append({"role": role, "manufacturer": visit.scanner[0],
                                               "model": visit.scanner[1], "label": m.folder,
                                               "n_stacks": m.series.get("n_stacks"), "session": s,
                                               "key": m.series["series_key"], "eligible_others": sum(
                                                   1 for a in session.acquisitions if a is not acq
                                                   and rules.selection_role(a.role) == role
                                                   and info.get(a.id, {}).get("eligible"))})
                            wanted[s].add(m.series["series_key"])
            if "repeat_needs_review" in reasons and rec is not None:
                repeat_rows.append({"role": role, "manufacturer": visit.scanner[0], "family": rec.family,
                                    "phase": rec.phase})
        # T1s whose phase is known: what the timing rules would say without their own evidence
        for acq in session.acquisitions:
            if acq.role in ("T1", "T1_POST") and acq.evidence in KNOWN_EVIDENCE and acq.phase in ("pre", "post"):
                f = contrast_facts(acq, session, visit.series, exclude_own=True)
                if not f["n_posts"]:
                    continue
                f["known"] = f"{acq.evidence}:{acq.phase}"
                position = f["acq_position"]
                f["group"] = ("known pre" if acq.phase == "pre" else
                              "known post, time unknown" if position in ("t1_missing", "posts_missing") else
                              "known post, the first acquired post series" if position == "before_all" else
                              "known post, after another acquired post series")
                known_rows.append(f)
        conventions.update(convention(session, visit.series))
        for role in roles:
            saved["base"][(subject, label, role)] = decision_cells(decisions[role])
        # F. candidate rules
        for k, (_name, vprofile, hook, tweak, patches, wanted_explain) in enumerate(variant_list):
            s2 = visit.analyze(vprofile, hook, tweak, patches)
            d2, _f2, _i2 = rules.decide_session(s2, vprofile, ov, same_image=same)
            if k == final_code:
                for role in roles:
                    saved["final_code"][(subject, label, role)] = decision_cells(d2[role])
            for role, row in roles.items():
                if row["outcome"] in NOT_EVALUATED:
                    continue
                before, after = decisions[role], d2[role]
                changed = (before["outcome"], before["candidate_id"], before["reasons"]) != (
                    after["outcome"], after["candidate_id"], after["reasons"])
                if wanted_explain and changed:
                    explained[k][explain(role, before, after, session, s2, visit)] += 1
                if before["outcome"] == "review_required":
                    if after["outcome"] == "review_required":
                        change = "still review" + ("" if after["reasons"] == before["reasons"] else
                                                   " (reasons now " + ";".join(names(command.fmt(after["reasons"]))) + ")")
                    else:
                        change = f"decided: {after['outcome']}"
                    sim[k][role, change, ";".join(names(command.fmt(before["reasons"])))] += 1
                elif (before["outcome"], before["candidate_id"]) != (after["outcome"], after["candidate_id"]):
                    sim[k][role, f"CHANGED outside review: {before['outcome']} -> {after['outcome']}"
                           + (" (other scan)" if before["candidate_id"] and after["candidate_id"]
                              and before["candidate_id"] != after["candidate_id"] else ""), ""] += 1

    for (subject, label), roles in sorted(visits.items()):
        any_row = next(iter(roles.values()))
        if all(r["outcome"] in NOT_EVALUATED or set(names(r["reasons"])) & SCANNER_REASONS for r in roles.values()):
            skipped["not evaluated by select"] += 1
            continue
        try:
            visit = Visit(project, subject, [s for s in any_row["sessions"].split(";") if s] or [label])
        except (OSError, ValueError, KeyError) as e:
            load_errors[type(e).__name__] += 1
            continue
        try:
            process(visit, subject, label, roles)
        except Exception as e:  # noqa: BLE001 - counted by type only: a message could hold a value
            visit_errors[type(e).__name__] += 1

    show("reproduction (outcome, reasons, candidate_id, rule_recommendation):", repro)
    if repro_diff:
        show("differences (role | csv outcome | csv reasons | here outcome | here reasons):", repro_diff)
    if skipped or load_errors or visit_errors:
        show("skipped:", skipped + Counter({f"cache unreadable: {k}": n for k, n in load_errors.items()})
             + Counter({f"error while analysing (visit partly counted): {k}": n for k, n in visit_errors.items()}))
    if cost["pairs"]:
        print(f"  duplicate copies: {cost['pairs']} pairs compared, {cost['files']} files read in "
              f"{cost['seconds']:.0f} s (each visit is decided {len(variant_list) + 1} times; files read once)")

    # Headers, read once per session that needs them --------------------------------------------------------
    headers, header_errors = {}, Counter()
    if not args.no_dicom and wanted:
        t0 = time.monotonic()
        for session_key in sorted(wanted):
            entry = entries.get(session_key)
            if entry is None or not entry.get("extraction"):
                header_errors["session not in the state index"] += 1
                continue
            try:
                headers[session_key] = read_headers(entry, wanted[session_key], header_errors)
            except (OSError, ValueError, KeyError) as e:
                header_errors["extraction: " + type(e).__name__] += 1
        print(f"\nheaders: {len(headers)} sessions read in {time.monotonic() - t0:.0f} s; "
              f"errors {dict(header_errors) or 'none'}")

    # B. contrast_unknown --------------------------------------------------------------------------------------
    print("\nB. CONTRAST_UNKNOWN")
    print("  (the T1 the rules recommend; 'post evidence' = series that rules 1-4 call post, which rule 5 times"
          " against; the anchor is the earliest of them that has both a time and a series number)")
    show("rows by role and evidence here:", Counter((f["role"], f["evidence_here"]) for f in contrast_rows))
    print_contrast("contrast_unknown T1s", contrast_rows)
    show("joint: time vs anchor, number vs anchor | time vs every post, number vs every post:",
         Counter((f"{a[0]}/{a[1]}", f"{b[0]}/{b[1]}") for f in contrast_rows
                 for a, b in [(f["vs_anchor"], f["vs_every_post"])]), indent="    ")
    show("joint: K2 result | K2 basis | manufacturer:",
         Counter((f["K2_every"], f["K2_basis"], f["manufacturer"]) for f in contrast_rows), indent="    ")
    show("joint: T1 number | numbers in its session | minutes to the first acquired post | K7 | K8:",
         Counter((f["t1_number"], f["numbers_in_session"], f["gap_to_acquired_post"], f["K7_clean"],
                  f["K8_clean_gap10"]) for f in contrast_rows), indent="    ")
    if not args.no_listing:
        print("\n    each case (sorted by content; times in minutes and series numbers relative to the T1):")
        for text in sorted(f["listing"] for f in contrast_rows):
            print("    " + text.replace("\n", "\n    "))
    for phase, facts in sorted(timing_rows.items()):
        print_contrast(f"comparison: T1 decisions made by timing, phase {phase}", facts,
                       keys=("manufacturer", "post_evidence", "post_sources", "post_kinds", "posts_missing",
                             "anchor_kind", "vs_anchor", "vs_every_post", "time_to_anchor", "K2_every", "K3_time",
                             "K4_number", "K5_acquired", "K6_acq+every", "t1_number", "numbers_in_session",
                             "gap_to_acquired_post", "K7_clean", "K8_clean_gap10"))
    print(f"\n  timing rules tried on T1-family acquisitions whose phase is known from their own series (bolus time,"
          f" agent tag, description, reformat description), with their own series left out of the post list;"
          f" acquisitions with no other post series not counted: {len(known_rows)}")
    print("  (a known-post T1 that is the first acquired post series looks like a pre scan to every timing rule: that"
          " group measures the blind spot)")
    show("group | evidence:", Counter((f["group"], f["known"]) for f in known_rows), indent="    ")
    show("group | minutes to the first acquired post series:",
         Counter((f["group"], f["gap_to_acquired_post"]) for f in known_rows), indent="    ")
    for rule in ("today", "K2_every", "K3_time", "K4_number", "K5_acquired", "K6_acq+every", "K7_clean",
                 "K8_clean_gap10"):
        show(f"group | {rule}:", Counter((f["group"], f[rule]) for f in known_rows), indent="    ")
    show("group | rule says pre: today, K2 | time to the anchor:",
         Counter((f["group"], f"{f['today']}, {f['K2_every']}", f["time_to_anchor"]) for f in known_rows
                 if "pre" in (f["today"], f["K2_every"])), indent="    ")
    print_combinations(contrast_rows, known_rows, timing_rows.get("pre", []))
    show("post T1s acquired after a named acquired post series (exam kind | the T1's own evidence):", conventions,
         indent="    ")
    show("known pre called post by today's rule or K2 | visit sessions | anchor session | anchor source | kind:",
         Counter((f["visit_sessions"], f["anchor_session"], f["anchor_source"], f["anchor_kind"]) for f in known_rows
                 if f["group"] == "known pre" and "post" in (f["today"], f["K2_every"])), indent="    ")

    # C. label conflicts ---------------------------------------------------------------------------------------
    print("\nC. LABEL_PARAMETER_CONFLICT")
    for r in label_rows:
        h = headers.get(r["session"], {}).get(r["key"]) if r["key"] else None
        r["desc"] = h["desc"] if h and h["desc"] else ("(not read)" if args.no_dicom else "(no headers)")
    show("rows (volumes with the warning in the recommended acquisition):",
         Counter((r["role"], r["label"], r["family"], r["manufacturer"]) for r in label_rows))
    show("role | label -> family | model | parameters:",
         Counter((r["role"], f"{r['label']}->{r['family']}", r["model"], r["params"]) for r in label_rows))
    show("role | label -> family | description tokens (vocabulary):",
         Counter((r["role"], f"{r['label']}->{r['family']}", r["desc_tokens"] or "(none)") for r in label_rows))
    show("role | label -> family | description tests (headers, in memory):",
         Counter((r["role"], f"{r['label']}->{r['family']}", r["desc"]) for r in label_rows))
    show("role | label -> family | contrast phase of the recommended acquisition:",
         Counter((r["role"], f"{r['label']}->{r['family']}", r["phase"]) for r in label_rows))

    # D. metadata_unavailable ----------------------------------------------------------------------------------
    print("\nD. METADATA_UNAVAILABLE")
    print("  (every member volume of each candidate gated metadata_unavailable, in rows with that reason)")
    show("trigger | manufacturer | model:",
         Counter((t, r["manufacturer"], r["model"]) for r in meta_rows for t in r["triggers"]))
    show("trigger | role | single-member acquisition | other eligible candidates in the role:",
         Counter((t, r["role"], r["single_member"], r["eligible_others"]) for r in meta_rows for t in r["triggers"]))
    no_record = [r for r in meta_rows if r["number_matches"] is not None]
    for r in no_record:
        h = headers.get(r["session"], {})
        if r["key"] and r["key"] in h:
            f = h[r["key"]]
            r["in_headers"] = (f"key found: {f['n']} files, modality {'/'.join(sorted(f['modality']))}, rows in "
                               f"{f['rows']}, media UID in {f['media_uid']}")
        else:
            matched = h.get(r.get("matched_key") or "")
            r["in_headers"] = ("key not in headers" + (
                f"; series with its number: {matched['n']} files, media UID in {matched['media_uid']}, modality "
                f"{'/'.join(sorted(matched['modality']))}" if matched else "")) if h else "(not read)"
    show("no series record | series of its session with its number | that series multiframe | that series has a"
         " volume of its own:",
         Counter((r["triggers"][0], r["number_matches"], r.get("matched_multiframe"), r.get("matched_used"))
                 for r in no_record))
    show("no series record | what the headers show:",
         Counter((r["triggers"][0].split(": ", 1)[-1], r["in_headers"]) for r in no_record))
    show("unclassified | manufacturer | model | label | parameters:",
         Counter((r["manufacturer"], r["model"], r["label"], r["params"]) for r in meta_rows
                 if any(t.startswith("unclassified") for t in r["triggers"])))
    show("other triggers | label | family | parameters:",
         Counter((t.split(" (")[0], r["label"], r["family"], r["params"]) for r in meta_rows for t in r["triggers"]
                 if t.startswith(("part_unknown", "echo_unmatched", "multiframe"))))

    # E. mixed series --------------------------------------------------------------------------------------------
    print("\nE. MIXED_SERIES")
    for r in mixed_rows:
        h = headers.get(r["session"], {}).get(r["key"])
        r.update(mixed_facts(h["instances"]) if h and h["instances"] else {"differ": "(not read)"})
    show("volumes of mixed candidates: role | manufacturer | model | label | other eligible candidates:",
         Counter((r["role"], r["manufacturer"], r["model"], r["label"], r["eligible_others"]) for r in mixed_rows))
    show("what differs between the stacks | stacks | images per stack | orientations | echo times:",
         Counter((r["differ"], r.get("n_stacks"), r.get("sizes", "-"), r.get("orientations", "-"), r.get("n_te", "-"))
                 for r in mixed_rows))
    show("value spread | ImageType tokens that differ:",
         Counter((r.get("spread", "-"), r.get("image_type_differs_by", "-")) for r in mixed_rows))

    # Repeats ------------------------------------------------------------------------------------------------
    print("\nREPEAT_NEEDS_REVIEW")
    show("role | manufacturer | family | phase:",
         Counter((r["role"], r["manufacturer"], r["family"], r["phase"]) for r in repeat_rows))

    # F. candidate rules ----------------------------------------------------------------------------------------
    print("\nF. CANDIDATE RULES (each visit decided again with one change; rows of selection.csv's roles)")
    for k, (name, *_rest) in enumerate(variant_list):
        total = Counter()
        for (role, change, _before), n in sim[k].items():
            total[change.split(":")[0] if change.startswith(("decided", "CHANGED")) else "still review"] += n
        print(f"\n  {name}")
        print("    " + ", ".join(f"{key} {n}" for key, n in sorted(total.items())))
        show("", Counter({key: n for key, n in sim[k].items() if not key[1].startswith("still review")
                          or "reasons now" in key[1]}), indent="    ")
    print("\nH. CHANGES EXPLAINED (variants marked for it; every row whose outcome, candidate or reasons changed)")
    print("  role | before [reasons] | after [reasons] | winners' contrast | acquisitions that changed role |"
          " candidates' phase changes | secondary post evidence in the visit | candidates acquired at one time")
    for k, (name, *_rest) in enumerate(variant_list):
        if explained[k]:
            print(f"\n  {name}")
            show("", explained[k], indent="    ")
    for option, kind in ((args.save_final_code, "final_code"), (args.save_base, "base")):
        if option:
            save_decisions(option, rows, saved[kind], kind)
            done = sum(1 for r in rows if (r["subject_id"], r["session"], r["role"]) in saved[kind])
            print(f"saved {kind} decisions of {done} of {len(rows)} rows")
    print(f"\ndone in {time.monotonic() - started:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
