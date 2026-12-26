"""The protocol check (0.30.0): the scans whose TR, TE, inversion time or flip angle is the odd one out among the
scans of their type, for data/protocol_odd_scans.csv (the scans to look at), data/protocol_settings.csv (every value
of every scan type, so the rule can be checked) and the summary's Protocol check block. It only points: nothing is
rated, excluded or changed, and select reads none of it.

It reads no header and no file: the scans are the counted rows of data/scans.csv that summarize has already built
(the master data: each acquisition's first-echo magnitude volume, and each volume of a derived map or kept role; a
select folder: each chosen scan), of the listed modalities. On a select folder the four settings come from
selection_volumes.csv, so without one that matches selection.csv nothing is compared (the skip the caller passes).

A scan type is a modality and a sequence family (T1 and T1_3D_GRE_IR, say): the settings of two families differ by
design. Within a type, each setting is looked at alone, over the scans that record it:

1. The values are sorted, and a value joins the one below it when the two are one value by select's own rule for
   protocol_change (selection.command.setting_differs: within SETTING_TOLERANCE, 5%, of the larger). A run of values
   with no gap is then one value, however wide: a TR that follows the slice count has no odd one out.
2. A value is odd when at most 1 in ODD_ONE_IN (20) of the type's scans have it, or only one scan has it.
3. Nothing is odd in a type with fewer than MIN_SCANS (10) scans that record the setting (too_few_scans), or where
   more than 1 in NO_USUAL_ONE_IN (5) of them would be odd (no_usual_value): where every scanner had its own
   settings there is no usual value to be the odd one out of.

A scan that does not record a setting is counted (not_recorded) and never odd for it: some scanners write no
inversion time.

The files hold subject IDs, dates and paths, as the rest of data/ does; the summary block counts only.
"""

from __future__ import annotations

from collections import Counter
from itertools import accumulate

from .. import reports
from ..describe import MODALITY_ORDER, join_words, plural
from ..plots.tables import units_text
from ..selection.command import CHANGE_SETTINGS, SETTING_TOLERANCE, fmt, setting_differs

SETTINGS = CHANGE_SETTINGS  # tr_ms, te_ms, ti_ms, flip_deg: scans.csv's columns, and protocol_change's names
WORDS = {"tr_ms": "TR", "te_ms": "TE", "ti_ms": "TI", "flip_deg": "flip angle"}
MIN_SCANS = 10  # a type needs this many scans that record a setting for one of them to be odd
ODD_ONE_IN = 20  # a value at most 1 in 20 of them have is odd (and always a value only one of them has)
NO_USUAL_ONE_IN = 5  # more than 1 in 5 odd: the type has no usual value, and none is odd
USUAL, ODD, TOO_FEW, NO_USUAL, NOT_RECORDED = "usual", "odd", "too_few_scans", "no_usual_value", "not_recorded"

SETTINGS_FILE = "protocol_settings.csv"
SETTINGS_FIELDS = ["modality", "family", "setting", "value", "lowest", "highest", "scans", "sessions", "subjects",
                   "status"]
ODD_FILE = "protocol_odd_scans.csv"
ODD_FIELDS = ["subject_id", "session", "date", "modality", "family", "series_number", "source", "odd_settings",
              *[name for k in SETTINGS for name in (k, f"usual_{k}")], "scans_of_type", "manufacturer", "model",
              "field_t"]
FILES = (SETTINGS_FILE, ODD_FILE)


def _number(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _order(listed):
    """{modality: position} of the listed modalities, in MODALITY_ORDER (a modality not in it last, by name)."""
    order = {m: k for k, m in enumerate(MODALITY_ORDER)}
    return {m: k for k, m in enumerate(sorted(set(listed), key=lambda m: (order.get(m, len(order)), m)))}


def scans(visits, listed):
    """The scans to compare: the counted scans.csv rows of the counted visits whose role is a listed modality, each
    with its four settings as numbers (None when the row has none), in the visits' order."""
    found = []
    for v in visits:
        for row in v["scans"]:
            if row.get("counted") == "true" and row.get("role") in listed:
                found.append({"row": row, "type": (row["role"], row.get("family") or ""),
                              "subject": row["subject_id"], "visit": (row["subject_id"], row["session"]),
                              "values": {k: _number(row.get(k)) for k in SETTINGS}})
    return found


def value_groups(values):
    """The values as groups of one value each, lowest first: a value joins the group of the value below it when the
    two do not differ (selection.command.setting_differs), so a run of values with no gap is one group."""
    groups = []
    for x in sorted(values):
        if groups and not setting_differs(groups[-1][-1], x):
            groups[-1].append(x)
        else:
            groups.append([x])
    return groups


def _most_common(values):
    """A group's value: the one most of its scans have, the lowest of several."""
    counts = Counter(values)
    return min(counts, key=lambda x: (-counts[x], x))


def judge(sizes):
    """The status of each group of a type's setting, from the groups' sizes (their scans): USUAL or ODD for each, or
    TOO_FEW or NO_USUAL for all (the module's rules 2 and 3)."""
    n = sum(sizes)
    if n < MIN_SCANS:
        return [TOO_FEW] * len(sizes)
    most = max(1, n // ODD_ONE_IN)
    if NO_USUAL_ONE_IN * sum(size for size in sizes if size <= most) > n:
        return [NO_USUAL] * len(sizes)
    return [ODD if size <= most else USUAL for size in sizes]


def check(found):
    """The check over scans(): {"types": [type], "odd": [(scan, odd settings, usual values, scans of its type)]}.

    A type: {"modality", "family", "scans" (its scans, whatever they record), "settings": {setting: [group]}}, by
    modality and family as found; a group: {"value" (what most of its scans have), "lowest", "highest", "scans",
    "sessions", "subjects", "status"}, lowest first, and last the scans that do not record the setting (value None,
    NOT_RECORDED) when there are any. An odd scan's usual values: {setting: the values of the type's USUAL groups,
    the most common first}, of every setting that was compared; the odd scans are in the order of found."""
    by_type = {}
    for scan in found:
        by_type.setdefault(scan["type"], []).append(scan)
    types, flagged, usual, sizes = [], {}, {}, {}
    for (modality, family), own in by_type.items():
        entry = {"modality": modality, "family": family, "scans": len(own), "settings": {}}
        sizes[(modality, family)] = len(own)
        for k in SETTINGS:
            recorded = sorted((s for s in own if s["values"][k] is not None), key=lambda s: s["values"][k])
            groups = value_groups([s["values"][k] for s in recorded])
            ends = accumulate(len(g) for g in groups)
            members = [recorded[end - len(g):end] for g, end in zip(groups, ends)]  # the scans of each group
            rows = []
            for values, inside, status in zip(groups, members, judge([len(g) for g in groups])):
                rows.append({"value": _most_common(values), "lowest": values[0], "highest": values[-1],
                             "scans": len(inside), "sessions": len({s["visit"] for s in inside}),
                             "subjects": len({s["subject"] for s in inside}), "status": status})
                for s in inside if status == ODD else ():
                    flagged.setdefault(id(s), []).append(k)
            if any(r["status"] in (USUAL, ODD) for r in rows):
                common = sorted((r for r in rows if r["status"] == USUAL), key=lambda r: (-r["scans"], r["value"]))
                usual[(modality, family, k)] = [r["value"] for r in common]
            missing = [s for s in own if s["values"][k] is None]
            if missing:
                rows.append({"value": None, "lowest": None, "highest": None, "scans": len(missing),
                             "sessions": len({s["visit"] for s in missing}),
                             "subjects": len({s["subject"] for s in missing}), "status": NOT_RECORDED})
            entry["settings"][k] = rows
        types.append(entry)
    odd = [(s, flagged[id(s)], {k: usual[(*s["type"], k)] for k in SETTINGS if (*s["type"], k) in usual},
            sizes[s["type"]]) for s in found if id(s) in flagged]
    return {"types": types, "odd": odd}


def settings_rows(result, listed):
    """data/protocol_settings.csv: a row per scan type, setting and value, by modality (MODALITY_ORDER), family,
    setting (TR, TE, TI, flip angle) and value, the scans that do not record the setting last."""
    order = _order(listed)
    rows = []
    for t in sorted(result["types"], key=lambda t: (order[t["modality"]], t["family"])):
        for k in SETTINGS:
            for g in t["settings"][k]:
                rows.append({"modality": t["modality"], "family": t["family"], "setting": k, **g})
    return [{k: fmt(r[k]) for k in SETTINGS_FIELDS} for r in rows]


def odd_rows(result, listed):
    """data/protocol_odd_scans.csv: a row per scan with an odd setting, by subject, session and modality
    (MODALITY_ORDER), then as scans.csv orders a session's scans: its scans.csv columns, the settings that are odd,
    and beside each setting its type's usual values (the most common first; empty when the setting was not
    compared)."""
    order = _order(listed)
    ranked = sorted(enumerate(result["odd"]),
                    key=lambda item: (*item[1][0]["visit"], order[item[1][0]["type"][0]], item[0]))
    rows = []
    for _, (scan, odd, usual, size) in ranked:
        row = scan["row"]
        out = {"subject_id": row["subject_id"], "session": row["session"], "date": row.get("date", ""),
               "modality": scan["type"][0], "family": scan["type"][1], "series_number": row.get("series_number", ""),
               "source": row.get("source", ""), "odd_settings": fmt(odd), "scans_of_type": fmt(size),
               "manufacturer": row.get("manufacturer", ""), "model": row.get("model", ""),
               "field_t": row.get("field_t", "")}
        for k in SETTINGS:
            out[k] = row.get(k, "")
            out[f"usual_{k}"] = fmt(usual.get(k, []))
        rows.append({k: out[k] for k in ODD_FIELDS})
    return rows


def counts(result, listed):
    """The summary's Protocol check block (counts only): [(modality, {scans, types, odd (scans with an odd setting),
    by_setting: {setting: its odd scans}, too_few (types with fewer than MIN_SCANS scans), no_usual: {setting: types
    where it has no usual value}})] per listed modality, in MODALITY_ORDER."""
    found = []
    for m in sorted(_order(listed), key=_order(listed).get):
        own = [t for t in result["types"] if t["modality"] == m]
        odd = [settings for scan, settings, _, _ in result["odd"] if scan["type"][0] == m]
        found.append((m, {
            "scans": sum(t["scans"] for t in own), "types": len(own), "odd": len(odd),
            "by_setting": {k: sum(k in settings for settings in odd) for k in SETTINGS},
            "too_few": sum(t["scans"] < MIN_SCANS for t in own),
            "no_usual": {k: sum(any(g["status"] == NO_USUAL for g in t["settings"][k]) for t in own)
                         for k in SETTINGS}}))
    return found


def counts_text(c, modality, chosen=False):
    """'412 acquisitions of 3 types; 7 with an odd setting (TR 3, TE 2, TI 1, flip angle 2); not compared: 1 type
    with fewer than 10; no usual TE in 1 type': a modality's line of the Protocol check block."""
    if not c["scans"]:
        return "none"
    text = f"{units_text(c['scans'], modality, chosen)} of {plural(c['types'], 'type')}; "
    if c["odd"]:
        each = ", ".join(f"{WORDS[k]} {n}" for k, n in c["by_setting"].items() if n)
        text += f"{c['odd']} with an odd setting ({each})"
    else:
        text += "no odd setting"
    if c["too_few"]:
        text += f"; not compared: {plural(c['too_few'], 'type')} with fewer than {MIN_SCANS}"
    none = [f"{WORDS[k]} in {plural(n, 'type')}" for k, n in c["no_usual"].items() if n]
    if none:
        text += f"; no usual {join_words(none)}"
    return text


def criteria():
    """criteria.json's protocol_check: what is compared, in which groups, and the rule's numbers."""
    return {"settings": list(SETTINGS), "scan_type": ["modality", "family"], "one_value_within": SETTING_TOLERANCE,
            "min_scans": MIN_SCANS, "odd_at_most_one_in": ODD_ONE_IN, "no_usual_value_above_one_in": NO_USUAL_ONE_IN}


def write_data(folder, result, listed):
    """The two files, into the summary's data/ folder (reports.write_csv, as data.write writes the others)."""
    reports.write_csv(folder / SETTINGS_FILE, settings_rows(result, listed), SETTINGS_FIELDS)
    reports.write_csv(folder / ODD_FILE, odd_rows(result, listed), ODD_FIELDS)
