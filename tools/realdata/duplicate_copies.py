"""Rules revision 4 validation: report runs with duplicate copies selected automatically, against a baseline.

    python tools/realdata/duplicate_copies.py --private D:\\round4\\private --before D:\\round4\\Selected `
        --review D:\\round4\\Selected_rules4_a --evidence D:\\round4\\evidence\\rules4
    python tools/realdata/duplicate_copies.py --private D:\\round4\\private --before D:\\round4\\Selected `
        --review D:\\round4\\Selected_rules4_a --after D:\\round4\\Selected_rules4_b `
        --timing a=D:\\round4\\evidence\\rules4\\timing_a.json --timing b=... --timing c=... `
        --log b=D:\\round4\\private\\rules4\\select_b.log --log c=... --evidence D:\\round4\\evidence\\rules4

--before, --review and --after are select output roots holding selection.csv and selection_volumes.csv:
the baseline, a run with duplicate_policy review, and a run with the default profile. Read only: writes
duplicate_copies.json to --evidence and prints counts, roles, reasons, column names, manufacturers and visit
codes (visit_codes.json in --private), never a subject ID, date, path or series description.

*   --review: every cell of selection.csv and selection_volumes.csv that differs from the baseline, apart from
    selector_version and profile_sha256, by file, column, visit code and role; each is a finding, and the
    script then exits 3. The review run must reproduce the baseline.
*   --after: review_required counts per role and the overall review rate, before and after, by round 4's
    definition (measure.py: role decisions with at least one candidate, outcomes missing, session_excluded
    and source_not_ready left out), against the 10% ceiling; the automatic picks (decided_by duplicate_copy)
    and picks a later check sent to review (warning duplicate_copy_tiebreak on a review_required row);
    duplicate_copies_differ decisions by manufacturer with their visit codes; and every decision that changed,
    classed as a duplicate change, a role following a changed parent (ADC, EADC, SWI_MINIP, QSM) or other.
    "Other" changes are findings.
*   --timing LABEL=FILE: wall time from timed.py evidence. --log LABEL=FILE: the "Duplicate copies:" cost line
    and the count of unreadable files from a copy of Reports/latest_select.log (keep such copies in the
    private folder: a log names subjects).

A visit missing from visit_codes.json prints as "?"; the script counts them, since new sessions since the
baseline would need a new table.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import os
import sys

import common

CEILING = 0.10
EXCLUDED = {"missing", "session_excluded", "source_not_ready"}
IGNORED_COLUMNS = {"selector_version", "profile_sha256"}
FOLLOWING = {"ADC": ("DWI",), "EADC": ("DWI",), "SWI_MINIP": ("SWI",), "QSM": ("SWI", "GRE")}
DUPLICATE_REASONS = {"duplicate_series", "duplicate_copies_differ"}
DECISION_COLUMNS = ("outcome", "decided_by", "reasons", "candidate_id")
LIVE = os.path.normcase(os.path.abspath(r"D:\mri_project"))


def split(cell):
    return [x for x in (cell or "").split(";") if x]


def reasons(row):
    return [r.split("(")[0] for r in split(row.get("reasons"))]


def load(root):
    """(role rows by (subject, session, role), volume rows by (subject, session, volume_id)) of one output root."""
    roles = {(r["subject_id"], r["session"], r["role"]): r
             for r in common.read_csv(os.path.join(root, "selection.csv"))}
    volumes = {(r["subject_id"], r["session"], r["volume_id"]): r
               for r in common.read_csv(os.path.join(root, "selection_volumes.csv"))}
    return roles, volumes


def review_rate(rows):
    base = [r for r in rows if r["outcome"] not in EXCLUDED and int(r.get("n_candidates") or 0) >= 1]
    overall = common.wilson(sum(1 for r in base if r["outcome"] == "review_required"), len(base))
    return {"role_decisions": len(base), "overall": overall,
            "within_ceiling": bool(overall and overall["rate"] <= CEILING),
            "review_by_role": dict(sorted(Counter(r["role"] for r in base if r["outcome"] == "review_required").items())),
            "reasons": dict(sorted(Counter(x for r in base if r["outcome"] == "review_required"
                                           for x in reasons(r)).items()))}


def touches_duplicates(row):
    return bool(set(reasons(row)) & DUPLICATE_REASONS) or row.get("decided_by") == "duplicate_copy" \
        or "duplicate_copy_tiebreak" in split(row.get("warnings"))


def summary(row):
    return {"outcome": row["outcome"], "decided_by": row.get("decided_by", ""), "reasons": reasons(row)}


def transition(change):
    def text(s):
        return f"{s['outcome']}/{s['decided_by'] or ','.join(s['reasons']) or '-'}"
    return f"{text(change['before'])} -> {text(change['after'])}"


def decision_changes(before, after, code):
    """Every (visit, role) in both runs whose outcome, decided_by, reasons or chosen candidate changed, classed."""
    changed = {k: (before[k], after[k]) for k in sorted(set(before) & set(after))
               if [before[k][c] for c in DECISION_COLUMNS] != [after[k][c] for c in DECISION_COLUMNS]}

    def duplicate(key):
        return key in changed and (touches_duplicates(changed[key][0]) or touches_duplicates(changed[key][1]))

    out = []
    for (subject, session, role), (b, a) in changed.items():
        if duplicate((subject, session, role)):
            kind = "duplicate"
        elif any(duplicate((subject, session, parent)) for parent in FOLLOWING.get(role, ())):
            kind = "follows_parent"
        else:
            kind = "other"
        out.append({"visit": code(subject, session), "role": role, "class": kind, "before": summary(b),
                    "after": summary(a)})
    return out


def cell_differences(name, before, other, code, role_of):
    """Cells of one report that differ between two runs, apart from IGNORED_COLUMNS: file, column, visit, role."""
    out = []
    for key in sorted(set(before) | set(other)):
        b, o = before.get(key), other.get(key)
        where = {"file": name, "visit": code(key[0], key[1]), "role": role_of(b or o)}
        if b is None or o is None:
            out.append(dict(where, column="(row only in the " + ("review run)" if b is None else "baseline)")))
            continue
        out += [dict(where, column=c) for c in sorted((set(b) | set(o)) - IGNORED_COLUMNS) if b.get(c) != o.get(c)]
    return out


def labelled(values, what):
    out = {}
    for value in values or ():
        label, sep, path = value.partition("=")
        if not sep or not label or not path:
            raise SystemExit(f"--{what} takes LABEL=FILE")
        out[label] = path
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--private", required=True)
    p.add_argument("--before", required=True, help="baseline output root")
    p.add_argument("--review", help="output root of the report run with duplicate_policy review")
    p.add_argument("--after", help="output root of the report run with the default profile")
    p.add_argument("--timing", action="append", help="LABEL=timed.py evidence file (repeatable)")
    p.add_argument("--log", action="append", help="LABEL=copy of latest_select.log (repeatable)")
    p.add_argument("--evidence", required=True)
    a = p.parse_args(argv)
    if not (a.review or a.after):
        p.error("give --review, --after or both")
    if os.path.normcase(os.path.abspath(a.evidence)).startswith(LIVE):
        p.error("the evidence folder must not be inside the live project")
    codes = common.Codes(a.private)
    unknown = set()

    def code(subject, session):
        found = codes.visit(subject, session)
        if found == "?":
            unknown.add((subject, session))
        return found

    before, before_volumes = load(a.before)
    result, findings = {}, 0
    if a.review:
        review, review_volumes = load(a.review)
        diffs = cell_differences("selection.csv", before, review, code, lambda r: r["role"])
        diffs += cell_differences("selection_volumes.csv", before_volumes, review_volumes, code, lambda r: r["role"])
        findings += len(diffs)
        result["review_run"] = {"role_rows": len(review), "volume_rows": len(review_volumes),
                                "differing_cells": len(diffs),
                                "by_file_and_column": dict(Counter(f"{d['file']}:{d['column']}" for d in diffs)),
                                "findings": diffs}
    if a.after:
        after, after_volumes = load(a.after)
        makers = defaultdict(Counter)
        for v in after_volumes.values():
            if v.get("manufacturer"):
                makers[(v["subject_id"], v["session"])][v["manufacturer"]] += 1

        def maker(key):
            found = makers.get((key[0], key[1]))
            return found.most_common(1)[0][0] if found else "?"

        visits_before, visits_after = {k[:2] for k in before}, {k[:2] for k in after}
        picked = sorted(k for k, r in after.items() if r.get("decided_by") == "duplicate_copy")
        overruled = sorted(k for k, r in after.items() if r["outcome"] == "review_required"
                           and "duplicate_copy_tiebreak" in split(r.get("warnings")))
        differ = sorted(k for k, r in after.items() if "duplicate_copies_differ" in reasons(r))
        changes = decision_changes(before, after, code)
        others = [c for c in changes if c["class"] == "other"]
        findings += len(others)
        result.update({
            "visits": {"before": len(visits_before), "after": len(visits_after),
                       "only_before": sorted(code(*k) for k in visits_before - visits_after),
                       "only_after": sorted(code(*k) for k in visits_after - visits_before)},
            "review_rate": {"before": review_rate(before.values()), "after": review_rate(after.values()),
                            "ceiling": CEILING},
            "automatic_picks": {"count": len(picked), "by_role": dict(Counter(k[2] for k in picked)),
                                "by_manufacturer": dict(Counter(maker(k) for k in picked)),
                                "sent_to_review_by_a_later_check": [
                                    {"visit": code(k[0], k[1]), "role": k[2], "reasons": reasons(after[k])}
                                    for k in overruled]},
            "duplicate_copies_differ": {"count": len(differ), "by_manufacturer": dict(Counter(maker(k) for k in differ)),
                                        "decisions": [[code(k[0], k[1]), k[2], maker(k)] for k in differ]},
            "changes": {"by_class": dict(Counter(c["class"] for c in changes)),
                        "transitions": dict(Counter(transition(c) for c in changes)), "other": others},
        })
    timing = {}
    for label, path in labelled(a.timing, "timing").items():
        with open(path, encoding="utf-8") as f:
            record = json.load(f)
        timing[label] = {k: record.get(k) for k in ("wall_seconds", "exit_code", "peak_working_set_bytes")}
    logs = {}
    for label, path in labelled(a.log, "log").items():
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
        logs[label] = {"cost": [l.split("Duplicate copies: ", 1)[1] for l in lines if "Duplicate copies: " in l],
                       "unreadable_files": sum("to compare duplicate copies" in l for l in lines)}
    result.update(timing=timing, select_logs=logs, unknown_visit_codes=len(unknown), findings=findings)
    os.makedirs(a.evidence, exist_ok=True)
    with open(os.path.join(a.evidence, "duplicate_copies.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(result, f, indent=1, sort_keys=True)

    if a.review:
        rr = result["review_run"]
        if rr["differing_cells"]:
            print(f"REVIEW RUN DIFFERS from the baseline: {rr['differing_cells']} cell(s) {rr['by_file_and_column']}")
            for d in rr["findings"]:
                print(f"  FINDING {d['file']} {d['visit']} {d['role']}: {d['column']}")
        else:
            print(f"review run identical to the baseline apart from {', '.join(sorted(IGNORED_COLUMNS))} "
                  f"({rr['role_rows']} role rows, {rr['volume_rows']} volume rows)")
    if a.after:
        v = result["visits"]
        print(f"visits: {v['before']} baseline, {v['after']} after; only in the baseline {v['only_before'] or 'none'}, "
              f"only after {v['only_after'] or 'none'}")
        rb, ra = result["review_rate"]["before"], result["review_rate"]["after"]
        for name, r in (("before", rb), ("after", ra)):
            o = r["overall"] or {"k": 0, "n": 0, "rate": 0.0, "low": 0.0, "high": 0.0}
            print(f"review rate {name}: {o['k']}/{o['n']} = {o['rate']:.4f} [{o['low']:.4f}, {o['high']:.4f}]; "
                  f"within the {CEILING:.0%} ceiling: {r['within_ceiling']}")
        roles = sorted(set(rb["review_by_role"]) | set(ra["review_by_role"]))
        print("review by role (before -> after): " + ", ".join(
            f"{role} {rb['review_by_role'].get(role, 0)}->{ra['review_by_role'].get(role, 0)}" for role in roles))
        print(f"review reasons before: {rb['reasons']}")
        print(f"review reasons after:  {ra['reasons']}")
        ap = result["automatic_picks"]
        print(f"picked automatically (duplicate_copy): {ap['count']} by role {ap['by_role']}, "
              f"by manufacturer {ap['by_manufacturer']}")
        print(f"automatic picks sent to review by a later check: {ap['sent_to_review_by_a_later_check'] or 'none'}")
        dd = result["duplicate_copies_differ"]
        print(f"duplicate_copies_differ: {dd['count']} by manufacturer {dd['by_manufacturer']}")
        for visit, role, make in dd["decisions"]:
            print(f"  {visit} {role} {make}")
        print(f"changed decisions: {result['changes']['by_class']}")
        for text, n in sorted(result["changes"]["transitions"].items()):
            print(f"  {n:4d}  {text}")
        for c in result["changes"]["other"]:
            print(f"  FINDING {c['visit']} {c['role']}: {transition(c)}")
    for label, t in timing.items():
        print(f"wall time {label}: {t['wall_seconds']} s (exit {t['exit_code']})")
    for label, log in logs.items():
        print(f"log {label}: {log['cost'] or ['no duplicate copies compared']}; unreadable files {log['unreadable_files']}")
    if unknown:
        print(f"WARNING: {len(unknown)} visit(s) have no code in visit_codes.json (shown as ?)")
    print(f"findings: {findings}")
    return 3 if a.review and result["review_run"]["differing_cells"] else 0


if __name__ == "__main__":
    sys.exit(main())
