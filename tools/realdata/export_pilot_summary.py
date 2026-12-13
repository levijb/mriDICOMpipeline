"""Counts from the private report folder of an `export` run, for the defacing pilot (0.18.0).

    python tools/realdata/export_pilot_summary.py <Reports/export/<date_time> folder>

Read-only: it reads options.json, defacing.csv and omitted.csv. Those files name study codes, dates and export paths,
so no name, path or label is ever printed. Printed: the run's outcome and counts, the seconds of each phase, the
defacing tools' versions and check numbers, and by scan type (the BIDS suffix): the scans defaced and left out by
reason, the time per scan by method (median and longest), the % of the head removed and the displacement in bins,
and the scans with no face in view. A suffix or reason outside the known lists is counted as "other". Standard
library only, so it runs in a plain venv on the cluster.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
import re
from statistics import median
import sys

SUFFIXES = ("T1w", "T2w", "FLAIR", "T2starw", "MEGRE", "angio", "swi", "minIP", "QSM", "dwi", "ADC", "expADC", "trace",
            "epi")
REASONS = ("projection_not_defaceable", "unreadable_nifti", "unsupported_datatype", "no_registrable_image",
           "deface_tool_failed", "no_signal", "mask_grid_mismatch", "mask_removes_nothing", "mask_removes_too_much",
           "mask_not_at_face", "registration_implausible", "set_member_left_out", "target_not_exported")
METHODS = ("template", "reference", "rigid", "template_per_scan")
REMOVED_BINS = (0, 1, 5, 10, 15, 20, 25, 35)
MOVED_BINS = (0, 2, 5, 10, 20)
PHASES = ("plan", "copy", "tables", "leak_check")


def known(value, allowed):
    return value if value in allowed else "other"


def suffix_of(path):
    found = re.search(r"_([A-Za-z0-9]+)\.nii\.gz$", path or "")
    return known(found[1] if found else "", SUFFIXES)


def read_csv(path):
    if not path.is_file():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def number(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def bin_label(value, edges):
    for low, high in zip(edges, edges[1:]):
        if low <= value < high:
            return f"{low}-{high}"
    return f">={edges[-1]}"


def table(title, counts, columns):
    """counts: {row: Counter(column: n)}, printed as a small text table."""
    print(f"\n{title}")
    if not counts:
        print("  (none)")
        return
    width = max(len(str(r)) for r in counts) + 2
    print("  " + "".ljust(width) + "".join(str(c).rjust(max(8, len(str(c)) + 2)) for c in columns))
    for row in sorted(counts):
        print("  " + str(row).ljust(width) + "".join(str(counts[row][c]).rjust(max(8, len(str(c)) + 2))
                                                      for c in columns))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report", type=Path, help="An export report folder: Reports/export/<date_time>")
    args = parser.parse_args(argv)
    folder = args.report
    try:
        options = json.loads((folder / "options.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print("No readable options.json in that folder.", file=sys.stderr)
        return 2
    given = options.get("options", {})
    outcome = known(options.get("outcome"), ("ok", "leak_found", "error", "interrupted", "terminated", "aborted"))
    print(f"Export: mode {known(given.get('mode'), ('dua', 'public'))}, defacing {bool(given.get('defacing'))}, "
          f"workers {given.get('workers')}, outcome {outcome}")
    counts = options.get("counts", {})
    print("Counts: " + ", ".join(f"{k} {counts[k]}" for k in ("subjects", "sessions", "files", "defaced", "omitted")
                                 if isinstance(counts.get(k), int)))
    phases = options.get("seconds_by_phase", {})
    print("Seconds: " + ", ".join(f"{k} {phases[k]}" for k in PHASES if isinstance(phases.get(k), (int, float)))
          + (f", total {options['seconds']}" if isinstance(options.get("seconds"), (int, float)) else ""))
    tools = options.get("defacing") or {}
    if tools:
        clean = {k: re.sub(r"[^0-9A-Za-z._ -]", "", str(tools.get(k, "")))[:40]
                 for k in ("pydeface", "fsl", "flirt", "template_sha256", "facemask_sha256")}
        print(f"Tools: pydeface {clean['pydeface']}, FSL {clean['fsl']}, {clean['flirt']}; template "
              f"{clean['template_sha256'][:12]}..., face mask {clean['facemask_sha256'][:12]}...")
        checks = tools.get("checks") or {}
        print("Checks: " + ", ".join(f"{k} {v}" for k, v in sorted(checks.items())
                                     if isinstance(v, (int, float))))
    rows = read_csv(folder / "defacing.csv")
    omitted = read_csv(folder / "omitted.csv")
    outcomes = defaultdict(Counter)
    for r in rows:
        outcome = r.get("outcome")
        outcomes[suffix_of(r.get("export"))][outcome if outcome == "defaced" else known(outcome, REASONS)] += 1
    tried = {r.get("export") for r in rows}
    for o in omitted:
        if o.get("export") not in tried:  # left out before defacing ran
            outcomes[suffix_of(o.get("export"))][known(o.get("reason"), REASONS)] += 1
    columns = ["defaced"] + [r for r in REASONS + ("other",) if any(c[r] for c in outcomes.values())]
    table("Scans by type: defaced, and left out by reason", outcomes, columns)
    seconds = defaultdict(list)
    for r in rows:
        value = number(r.get("seconds"))
        if r.get("outcome") == "defaced" and value is not None:
            seconds[known(r.get("method"), METHODS)].append(value)
    print("\nSeconds per defaced scan, by method (its registration and its writing)")
    for method in METHODS:
        if seconds[method]:
            print(f"  {method}: {len(seconds[method])} scans, median {median(seconds[method]):.1f}, "
                  f"longest {max(seconds[method]):.1f}")
    removed, moved, no_face = defaultdict(Counter), defaultdict(Counter), Counter()
    for r in rows:
        share, shift = number(r.get("removed_percent")), number(r.get("displacement_mm"))
        method = known(r.get("method"), METHODS)
        if share is not None:
            removed[method][bin_label(share, REMOVED_BINS)] += 1
        if shift is not None:
            moved[suffix_of(r.get("export"))][bin_label(shift, MOVED_BINS)] += 1
        if r.get("outcome") == "defaced" and r.get("no_face_in_view") == "true":
            no_face[suffix_of(r.get("export"))] += 1
    removed_columns = [bin_label(low, REMOVED_BINS) for low in REMOVED_BINS]
    table("% of the head removed, by method (every scan tried)", removed, removed_columns)
    table("Displacement of rigid registrations in mm, by type", moved,
          [bin_label(low, MOVED_BINS) for low in MOVED_BINS])
    print("\nDefaced with no face in view: " + (", ".join(f"{k} {n}" for k, n in sorted(no_face.items())) or "none"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
