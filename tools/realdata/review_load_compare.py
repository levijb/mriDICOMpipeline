"""Rules revision 5, step 3: a select run's decisions against the run before it and against the approved simulation.

    python tools/realdata/review_load_compare.py --before OLD/selection.csv --after NEW/selection.csv \\
        --expected final_code.json [--private D:\\round4\\private]
    python tools/realdata/review_load_compare.py --before OLD/selection.csv --after-decisions base.json \\
        --expected final_code.json

--before   the selection.csv of the run before (0.5.0).
--after    the new run's selection.csv; or --after-decisions, the decisions a diagnostic run saved with --save-base
           against the same --before file (a check that needs no select run).
--expected the FINAL-CODE decisions that review_load_diagnose.py saved with --save-final-code, run with the package
           before (0.5.0) and the same profile, against the same --before file.

Printed:
1. Every change from before to after, counted as review_load_diagnose.py's section F counts them (role | change |
   reasons before), so the block can be laid beside run 2's FINAL-CODE block.
2. contrast_evidence changes and the warnings added or removed, by role.
3. With --expected: every row whose decision (outcome, decided_by, candidate_id, rule_recommendation, reasons)
   differs from the expected one, by role and pattern, and with --private (visit_codes.json) their visit codes.

Exit code 3 when a row differs from --expected or the files don't line up. Read only. Printed: counts, roles,
outcomes, reasons, warnings, evidence values, and visit codes with --private; never a subject ID, date or path.
Standard library only.
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import json
import os
import sys

CELLS = ("outcome", "decided_by", "candidate_id", "rule_recommendation", "reasons")
NOT_EVALUATED = {"source_not_ready", "session_excluded"}


def read_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def key(r):
    return r["subject_id"], r["session"], r["role"]


def rows_key(rows):
    """The digest review_load_diagnose.py writes: one sha256 over selection.csv's row order."""
    return hashlib.sha256("\n".join("/".join(key(r)) for r in rows).encode()).hexdigest()


def names(reasons):
    return ";".join(r.split("(", 1)[0] for r in reasons.split(";") if r)


def show(title, counter):
    print(f"\n{title}")
    for k, n in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"  {n:5d}  {' | '.join(k) if isinstance(k, tuple) else k}")
    if not counter:
        print("  (none)")


def load_saved(path, before, kind):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if data.get("kind") != kind or data.get("cells") != list(CELLS):
        raise SystemExit(f"{os.path.basename(path)} is not a {kind} file of review_load_diagnose.py")
    if data.get("rows") != len(before) or data.get("rows_sha256") != rows_key(before):
        raise SystemExit(f"{os.path.basename(path)} was saved against another selection.csv than --before")
    return data


def change(b, a):
    """The F-section change of one row, or None when it doesn't change."""
    if b["outcome"] == "review_required":
        if a["outcome"] == "review_required":
            moved = "" if a["reasons"] == b["reasons"] else f" (reasons now {names(a['reasons'])})"
            return "still review" + moved if moved else None
        return f"decided: {a['outcome']}"
    if (b["outcome"], b["candidate_id"]) != (a["outcome"], a["candidate_id"]):
        other = " (other scan)" if b["candidate_id"] and a["candidate_id"] and b["candidate_id"] != a["candidate_id"] \
            else ""
        return f"CHANGED outside review: {b['outcome']} -> {a['outcome']}{other}"
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--before", required=True)
    after = ap.add_mutually_exclusive_group(required=True)
    after.add_argument("--after")
    after.add_argument("--after-decisions")
    ap.add_argument("--expected")
    ap.add_argument("--private", help="a folder holding visit_codes.json, to name the differing visits by code")
    args = ap.parse_args(argv)
    before = read_csv(args.before)
    if args.after:
        after_rows = {key(r): r for r in read_csv(args.after)}
    else:
        saved = load_saved(args.after_decisions, before, "base")
        after_rows = {key(r): dict(zip(CELLS, cells), warnings=r["warnings"], contrast_evidence=r["contrast_evidence"])
                      for r, cells in zip(before, saved["decisions"]) if cells is not None}
    expected = load_saved(args.expected, before, "final_code")["decisions"] if args.expected else None
    codes = {}
    if args.private:
        with open(os.path.join(args.private, "visit_codes.json"), encoding="utf-8") as f:
            codes = json.load(f)["visits"]

    print(f"before: {len(before)} rows; after: {len(after_rows)} rows"
          + (f"; expected: {sum(e is not None for e in expected)} rows" if expected else ""))
    changes, evidence, added, removed, missing = Counter(), Counter(), Counter(), Counter(), Counter()
    review = Counter()
    for b in before:
        a = after_rows.get(key(b))
        if a is None:
            missing["row not in after"] += 1
            continue
        review[b["role"], "before"] += b["outcome"] == "review_required"
        review[b["role"], "after"] += a["outcome"] == "review_required"
        if b["outcome"] in NOT_EVALUATED:
            if a["outcome"] not in NOT_EVALUATED:
                missing["not evaluated before, evaluated now"] += 1
            continue
        found = change(b, a)
        if found:
            changes[b["role"], found, names(b["reasons"]) if b["outcome"] == "review_required" else ""] += 1
        if b["contrast_evidence"] != a["contrast_evidence"]:
            evidence[b["role"], f"{b['contrast_evidence'] or '-'} -> {a['contrast_evidence'] or '-'}"] += 1
        old, new = set(filter(None, b["warnings"].split(";"))), set(filter(None, a["warnings"].split(";")))
        for w in new - old:
            added[b["role"], w] += 1
        for w in old - new:
            removed[b["role"], w] += 1
    new_rows = len(set(after_rows) - {key(b) for b in before})
    print("review_required rows: " + ", ".join(f"{role} {review[role, 'before']} -> {review[role, 'after']}"
                                                for role in sorted({r for r, _ in review})))
    show("1. CHANGES (role | change | reasons before), as review_load_diagnose.py section F counts them", changes)
    total = Counter("decided" if c.startswith("decided") else "CHANGED outside review" if c.startswith("CHANGED")
                    else "still review, reasons changed" for (_r, c, _b) in changes.elements())
    print("  totals: " + (", ".join(f"{k} {n}" for k, n in sorted(total.items())) or "none"))
    show("2a. contrast_evidence changes (role | before -> after)", evidence)
    show("2b. warnings added (role | warning)", added)
    show("2c. warnings removed (role | warning)", removed)
    if missing or new_rows:
        show("rows not compared", missing + Counter({"row only in after": new_rows} if new_rows else {}))

    status = 0
    if expected is not None:
        differ, named = Counter(), Counter()
        for b, e in zip(before, expected):
            if e is None:
                continue
            a = after_rows.get(key(b))
            if a is None:
                differ[b["role"], "row missing in after", "", ""] += 1
                continue
            got = [a[c] for c in CELLS]
            if got != e:
                fields = ",".join(c for c, x, y in zip(CELLS, got, e) if x != y)
                differ[b["role"], fields, f"expected {e[0]} [{names(e[4])}]", f"after {got[0]} [{names(got[4])}]"] += 1
                if codes:
                    named[codes.get(f"{b['subject_id']}/{b['session'][:8]}", "?"), b["role"]] += 1
        show("3. DIFFERENCES FROM THE EXPECTED DECISIONS (role | fields | expected | after)", differ)
        if named:
            show("   by visit code", named)
        compared = sum(1 for b, e in zip(before, expected) if e is not None)
        print(f"\n{compared - sum(differ.values())} of {compared} rows as expected")
        status = 3 if differ else 0
    return status


if __name__ == "__main__":
    sys.exit(main())
