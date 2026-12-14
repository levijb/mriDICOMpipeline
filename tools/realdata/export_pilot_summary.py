"""Counts from the private report folder of an `export` run, for the defacing pilot (0.18.0).

    python tools/realdata/export_pilot_summary.py <Reports/export/<date_time> folder> [--export DIR] [--bids-root DIR]

Read-only: it reads options.json, defacing.csv and omitted.csv. Those files name study codes, dates and export paths,
so no name, path or label is ever printed. It reads Step 2b's reports too, whose defacing.csv named a scan without its
visit's folder (full_name). Printed: the run's outcome and counts, the seconds of each phase, the
defacing tools' versions and check numbers, and by scan type (the BIDS suffix): the scans defaced and left out by
reason, the first tries that failed (defacing.csv's first_try) by method and reason and what followed, the time per
scan by method (median and longest), the % of the head removed and the displacement in bins, and the scans with no
face in view. A suffix, method or reason outside the known lists is counted as "other".

With --export (the export folder) and --bids-root (the BIDS root it was made from), it also reads each registered
grid's size from the NIfTI header of its registration image (defacing.csv's image): a defaced one from the export, a
left-out one from the BIDS root through omitted.csv's source. It then prints each registered grid by type and method
(outcomes, median and longest seconds, median million voxels, median thickest voxel side), the rigid displacement by
the grid's thickest side, and the 8 slowest grids with their shapes and voxel sizes. A grid whose header can't be read
is counted as "size unknown". Counts, seconds, shapes and millimetres only.

Standard library only, so it runs in a plain venv on the cluster.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import gzip
import json
from pathlib import Path
import re
from statistics import median
import struct
import sys
import zlib

SUFFIXES = ("T1w", "T2w", "FLAIR", "T2starw", "MEGRE", "angio", "swi", "minIP", "QSM", "dwi", "ADC", "expADC", "trace",
            "epi")
REASONS = ("projection_not_defaceable", "unreadable_nifti", "unsupported_datatype", "no_registrable_image",
           "deface_tool_failed", "no_signal", "mask_grid_mismatch", "mask_removes_nothing", "mask_removes_too_much",
           "mask_not_at_face", "registration_implausible", "set_member_left_out", "target_not_exported")
METHODS = ("template", "reference", "rigid", "template_per_scan")
GRID_METHODS = ("template", "rigid", "template_per_scan", "rigid, then template")
REMOVED_BINS = (0, 1, 5, 10, 15, 20, 25, 35)
MOVED_BINS = (0, 2, 5, 10, 20)
THICKEST = ("up to 1.5 mm", "1.5 to 3 mm", "over 3 mm", "size unknown")
PHASES = ("plan", "copy", "tables", "leak_check")
SLOWEST = 8


def known(value, allowed):
    return value if value in allowed else "other"


def suffix_of(path):
    found = re.search(r"_([A-Za-z0-9]+)\.nii\.gz$", path or "")
    return known(found[1] if found else "", SUFFIXES)


def full_name(path):
    """A defacing.csv name as files.csv and omitted.csv write it (sub-X/ses-Y/anat/...). Step 2b's reports wrote it
    without the visit's folder; the file name holds the folder's two labels."""
    path = path or ""
    if path.count("/") >= 3:
        return path
    found = re.match(r"sub-([A-Za-z0-9]+)_ses-([A-Za-z0-9]+)_", path.rsplit("/", 1)[-1])
    return f"sub-{found[1]}/ses-{found[2]}/{path}" if found else path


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


def table(title, counts, columns, order=None):
    """counts: {row: Counter(column: n)}, printed as a small text table: the rows sorted, or every row of order."""
    print(f"\n{title}")
    if not counts:
        print("  (none)")
        return
    rows = list(order) if order else sorted(counts)
    width = max(len(str(r)) for r in rows) + 2
    print("  " + "".ljust(width) + "".join(str(c).rjust(max(8, len(str(c)) + 2)) for c in columns))
    for row in rows:
        print("  " + str(row).ljust(width) + "".join(str(counts[row][c]).rjust(max(8, len(str(c)) + 2))
                                                      for c in columns))


def first_try_of(text):
    """(method, reason) of a first_try cell ('rigid: registration_implausible (41.3 mm)'), or None when empty."""
    if not text:
        return None
    found = re.match(r"([a-z_]+): ([a-z_]+)", text)
    if not found:
        return "other", "other"
    return known(found[1], ("template", "rigid")), known(found[2], REASONS)


def grid_of(path):
    """(shape (x, y, z), voxel sizes in mm) from a gzipped NIfTI-1 or NIfTI-2 header; None when it can't be read."""
    try:
        with gzip.open(path, "rb") as f:
            head = f.read(540)
    except (OSError, EOFError, zlib.error):
        return None
    for endian in "<>":
        size = struct.unpack(endian + "i", head[:4])[0] if len(head) >= 4 else 0
        if size == 348 and len(head) >= 348:
            dim, pixdim = struct.unpack(endian + "8h", head[40:56]), struct.unpack(endian + "8f", head[76:108])
            break
        if size == 540 and len(head) >= 540:
            dim, pixdim = struct.unpack(endian + "8q", head[16:80]), struct.unpack(endian + "8d", head[104:168])
            break
    else:
        return None
    return tuple(int(n) for n in dim[1:4]), tuple(abs(float(p)) for p in pixdim[1:4])


def thickest_bin(side):
    if side is None:
        return THICKEST[3]
    return THICKEST[0] if side <= 1.5 else THICKEST[1] if side <= 3 else THICKEST[2]


def mm(value):
    return f"{value:.2f}".rstrip("0").rstrip(".")


def grids(rows, omitted, export, bids_root):
    """One entry per registered grid (a visit's group): its registration image's row, with its size read from a
    header. A grid is keyed by its visit folder and group; its row is the one whose export is its image."""
    sources = {o.get("export"): o.get("source") for o in omitted}
    out = []
    for r in rows:
        name = r.get("export") or ""
        if name != r.get("image") or name.count("/") < 3:
            continue
        found = None
        if r.get("outcome") == "defaced" and export is not None:
            found = grid_of(export / name)
        if found is None and bids_root is not None and sources.get(name):
            found = grid_of(bids_root / sources[name])
        method = known(r.get("method"), GRID_METHODS)
        if method == "template_per_scan" and (r.get("first_try") or "").startswith("rigid:"):
            method = "rigid, then template"
        out.append({"type": suffix_of(name), "method": method, "outcome": r.get("outcome") or "",
                    "seconds": number(r.get("seconds")), "moved": number(r.get("displacement_mm")),
                    "shape": found[0] if found else None, "voxels": found[1] if found else None})
    return out


def print_grids(found):
    print(f"\nRegistered grids by type and method ({len(found)} grids; seconds are the registration image's, its "
          "registrations and its writing)")
    groups = defaultdict(list)
    for g in found:
        groups[(g["type"], g["method"])].append(g)
    header = ("grids", "defaced", "left out", "median s", "longest s", "median Mvox", "thickest mm")
    width = max([len(f"{t}, {m}") for t, m in groups] + [10]) + 2
    print("  " + "".ljust(width) + "".join(h.rjust(13) for h in header))
    for (kind, method), members in sorted(groups.items()):
        seconds = [g["seconds"] for g in members if g["seconds"] is not None]
        sized = [g for g in members if g["shape"] is not None]
        cells = [len(members), sum(g["outcome"] == "defaced" for g in members),
                 sum(g["outcome"] != "defaced" for g in members),
                 f"{median(seconds):.0f}" if seconds else "-", f"{max(seconds):.0f}" if seconds else "-",
                 f"{median(g['shape'][0] * g['shape'][1] * g['shape'][2] / 1e6 for g in sized):.2f}" if sized else "-",
                 mm(median(max(g["voxels"]) for g in sized)) if sized else "-"]
        print("  " + f"{kind}, {method}".ljust(width) + "".join(str(c).rjust(13) for c in cells))
    moved = defaultdict(Counter)
    for g in found:
        if g["moved"] is not None:
            moved[thickest_bin(max(g["voxels"]) if g["voxels"] else None)][bin_label(g["moved"], MOVED_BINS)] += 1
    table("Rigid displacement in mm (grids), by the grid's thickest voxel side", moved,
          [bin_label(low, MOVED_BINS) for low in MOVED_BINS], order=THICKEST)
    slow = sorted((g for g in found if g["seconds"] is not None), key=lambda g: -g["seconds"])[:SLOWEST]
    print(f"\nThe {len(slow)} slowest grids")
    for g in slow:
        size = (f"{' x '.join(str(n) for n in g['shape'])}, {' x '.join(mm(v) for v in g['voxels'])} mm"
                if g["shape"] else "size unknown")
        outcome = "defaced" if g["outcome"] == "defaced" else known(g["outcome"], REASONS)
        moved_text = f", moved {g['moved']:.1f} mm" if g["moved"] is not None else ""
        print(f"  {g['type']}, {g['method']}: {size}: {g['seconds']:.0f} s, {outcome}{moved_text}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report", type=Path, help="An export report folder: Reports/export/<date_time>")
    parser.add_argument("--export", type=Path, help="The export folder that run wrote")
    parser.add_argument("--bids-root", type=Path, help="The BIDS root that run read")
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
    for r in rows:
        r["export"], r["image"] = full_name(r.get("export")), full_name(r.get("image"))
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
    firsts = defaultdict(Counter)
    for r in rows:
        first = first_try_of(r.get("first_try"))
        if first is not None:
            firsts[f"{first[0]}: {first[1]}"]["then defaced" if r.get("outcome") == "defaced" else "then left out"] += 1
    table("First tries that failed (scans), by method and reason, and what followed", firsts,
          ["then defaced", "then left out"])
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
    table("Displacement of rigid registrations in mm, by type (scans; failed ones too)", moved,
          [bin_label(low, MOVED_BINS) for low in MOVED_BINS])
    print("\nDefaced with no face in view: " + (", ".join(f"{k} {n}" for k, n in sorted(no_face.items())) or "none"))
    if args.export is not None or args.bids_root is not None:
        print_grids(grids(rows, omitted, args.export, args.bids_root))
    return 0


if __name__ == "__main__":
    sys.exit(main())
