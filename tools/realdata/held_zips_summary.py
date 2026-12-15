"""Counts from the log of a `prepare --dry-run` on a real project: where each held ZIP would go, and why (0.4.0);
from 0.20.0 also how many ZIPs set aside before it, outside Subjects/, would move into Subjects/<ID>/, per folder.

    python tools/realdata/held_zips_summary.py <the dry run's output file>

Read-only: it opens one log file for reading. The log names ZIP paths, which hold subject IDs and dates, so
it is never printed. Printed: the plan line (counts), the summary's counts and its destination line, the
per-folder counts of the move into Subjects/, and a table of held ZIPs counted by destination and by reason
category. A destination's subject folder (0.20.0: -> HELD_FOR_REVIEW/Subjects/<ID>) is never shown, only its
folder. Reasons are matched to fixed categories, and a reason that matches none is counted as "other", never
shown. Standard library only, so it runs in a plain venv on the cluster.
"""

from __future__ import annotations

import argparse
from collections import Counter
import re
import sys

# Reason categories, first match wins. Patterns follow the issue texts in prepare.py and naming.py.
REASONS = [
    (r"^Cut short or damaged ZIP \(([\w.]+)\)", "cut short or damaged ({})"),
    (r"^Damaged or still-copying ZIP \(([\w.]+)\)", "damaged or still copying ({})"),
    (r"^Encrypted ZIP", "encrypted"),
    (r"^Subject/date absent from reference CSV", "named ZIP: subject/date not in sessions.csv"),
    (r"is not listed for .* in the reference CSV", "unnamed ZIP: StudyDate not in sessions.csv"),
    (r"^DICOM StudyDate .* days from the ZIP-name date", "StudyDate too far from the ZIP-name date"),
    (r"is within \d+ days of \d+ listed dates", "unnamed ZIP: StudyDate near two listed dates"),
    (r"^No StudyDate in the DICOM headers", "unnamed ZIP: no StudyDate"),
    (r"^The DICOM headers hold \d+ StudyDates", "unnamed ZIP: several StudyDates"),
    (r"is not a valid date", "unnamed ZIP: invalid StudyDate"),
    (r"^Unnamed ZIP in a folder that is not a subject ID", "unnamed ZIP: folder not a subject ID"),
    (r"already exists in this folder", "unnamed ZIP: its name is taken in the folder"),
    (r"^No DICOM objects with a StudyInstanceUID", "unnamed ZIP: no StudyInstanceUID"),
    (r"^The ZIP holds \d+ studies", "several studies"),
    (r"share a SOP Instance UID", "SOP Instance UID conflict"),
    (r"^Different DICOM contents for an existing session", "different contents for a prepared session"),
    (r"^The extraction on disk does not match", "extraction on disk does not match"),
    (r"^(Expected ID_YYYYMMDD|Subject ID is a reserved|Additional session suffix)", "file name not ID_YYYYMMDD.zip"),
    (r"^Symbolic-link ZIPs", "symbolic link"),
    (r"^unresolved crash-recovery issue", "waiting for crash recovery"),
    (r"^Accepted canonical ZIP changed", "changed canonical ZIP"),
    (r"^Upload changed", "changed while being read"),
    (r"compression method that cannot be read", "unsupported compression"),
]
CLASH = "a ZIP with this name already waits in"
# Since 0.20.0 a destination names the subject folder too (-> HELD_FOR_REVIEW/Subjects/<ID>): only the folder is kept.
WHERE = [
    (r"^-> (HELD_FOR_REVIEW|CORRUPTED_FILE)(?:/Subjects/.*)?$", "-> {}"),
    (r"^stays in (HELD_FOR_REVIEW|CORRUPTED_FILE)$", "already in {}"),
    (r"^stays \(still copying\?\)$", "stays (still copying?)"),
    (r"^stays \(a ZIP with this name already waits in (HELD_FOR_REVIEW|CORRUPTED_FILE)(?:/Subjects/.*)?\)$",
     "stays (name clash in {})"),
    (r"^stays \(it changed while being checked", "stays (changed while checked)"),
    (r"^stays \(could not move", "stays (could not move)"),
    (r"^stays$", "stays (never moved)"),
]
COUNTS = re.compile(r"^\s+(\d+)\s+(unnamed ZIPs would be named and prepared|named ZIPs would be prepared|"
                    r"already prepared \(no work\)|HELD: not prepared until fixed)")
BREAKDOWN = re.compile(r"^\s+(\d+ -> HELD_FOR_REVIEW, \d+ -> CORRUPTED_FILE, \d+ stay where they are)$")
# The move into Subjects/ (0.20.0): one line per set-aside folder with ZIPs outside Subjects/.
TIDY = re.compile(r"^\s+(\d+)\s+ZIPs in (HELD_FOR_REVIEW|CORRUPTED_FILE|DUPLICATES) outside Subjects/ would move into "
                  r"Subjects/<ID>/(?:; (\d+) would stay .*)?$")
DUPLICATE_BREAKDOWN = re.compile(r"^\s+\d+ of them are copies of prepared sessions: (\d+ -> DUPLICATES, \d+ stay where "
                                 r"they are)$")


def category(text, table):
    for pattern, label in table:
        m = re.search(pattern, text)
        if m:
            return label.format(*m.groups())
    return "other"


def held_entries(lines):
    """(reason, where) for each entry of the summary's HELD list: a path line, then two indented lines."""
    start = next((i for i, line in enumerate(lines) if re.match(r"^HELD \(\d+\)$", line)), None)
    if start is None:
        return [], None
    listed = int(re.match(r"^HELD \((\d+)\)$", lines[start]).group(1))
    entries, block = [], []
    for line in lines[start + 1:] + [""]:
        if line.startswith(("DUPLICATES (", "CHECK THESE NAMES", "Run without --dry-run")):
            break
        if line.strip():
            block.append(line)
            continue
        if block:
            entries.append(block)
            block = []
    out = []
    for block in entries:
        details = [line.strip() for line in block[1:] if line.startswith("        ")]
        out.append((details[0] if details else "", details[1] if len(details) > 1 else ""))
    return out, listed


def main(argv=None):
    p = argparse.ArgumentParser(description="Counts from a prepare --dry-run log; never prints paths, IDs or dates")
    p.add_argument("log", help="the dry run's output file (the Slurm job's --output)")
    a = p.parse_args(argv)
    with open(a.log, encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()
    messages = [m.group(2) for m in (re.match(r"^\d{8} \d\d:\d\d:\d\d (\w+) (.*)$", line) for line in lines) if m]
    levels = Counter(m.group(1) for m in (re.match(r"^\d{8} \d\d:\d\d:\d\d (\w+) ", line) for line in lines) if m)
    start = next((m for m in messages if re.match(r"^RUN \S+ START stage=prepare ", m)), None)
    plan = next((m for m in messages if m.startswith("Plan: ")), None)
    print("prepare --dry-run summary (counts only)")
    print(f"  run started: {'yes' if start else 'no START line found'}; "
          f"dry run: {'yes' if start and 'dry_run=True' in start else 'NO' if start else '?'}")
    print(f"  {plan or 'no Plan line found'}")
    print(f"  log lines: WARNING {levels['WARNING']}, ERROR {levels['ERROR']}, "
          f"WOULD RENAME {sum(m.startswith('WOULD RENAME ') for m in messages)}, "
          f"MOVED {sum(m.startswith('MOVED ') for m in messages)} (0 expected), "
          f"RENAMED {sum(m.startswith('RENAMED ') for m in messages)} (0 expected), "
          f"stop requested: {'yes' if any(m.startswith('Stop requested') for m in messages) else 'no'}, "
          f"aborted: {'yes' if any(m.startswith('RUN ABORTED') for m in messages) else 'no'}")
    if "DRY RUN SUMMARY (nothing was changed)" not in lines:
        print("  no DRY RUN SUMMARY in the log: the run did not finish (see the counts above)")
        return 1
    for line in lines:
        m = COUNTS.match(line)
        if m:
            print(f"  {int(m.group(1)):>5}  {m.group(2)}")
    breakdown = next((m.group(1) for m in map(BREAKDOWN.match, lines) if m), None)
    print(f"  destinations: {breakdown or 'no breakdown line (nothing held)'}")
    tidy = [m for m in map(TIDY.match, lines) if m]
    print("  set aside before 0.20.0, outside Subjects/: " + ("; ".join(
        f"{m.group(1)} in {m.group(2)} would move into Subjects/<ID>/"
        + (f", {m.group(3)} would stay (name taken)" if m.group(3) else "") for m in tidy) or "none"))
    duplicates = next((re.match(r"^DUPLICATES \((\d+):", line) for line in lines if line.startswith("DUPLICATES (")),
                      None)
    copies = next((m.group(1) for m in (DUPLICATE_BREAKDOWN.match(line) for line in lines) if m), None)
    print(f"  cached copies of prepared sessions (0.8.0): {duplicates.group(1) if duplicates else 0}"
          + (f" ({copies})" if copies else ""))
    checks = next((re.match(r"^CHECK THESE NAMES \((\d+):", line) for line in lines
                   if line.startswith("CHECK THESE NAMES")), None)
    print(f"  names to check: {checks.group(1) if checks else 0}")
    entries, listed = held_entries(lines)
    if listed is None:
        print("  no HELD list")
        return 0
    table = Counter()
    for reason, where in entries:
        label = category(reason, REASONS) + (" + name clash" if CLASH in reason else "")
        table[(category(where, WHERE), label)] += 1
    width = max([len(w) for w, _ in table] + [len("destination")])
    print()
    print(f"  {'destination':<{width}}  {'reason':<52} count")
    for (where, label), n in sorted(table.items()):
        print(f"  {where:<{width}}  {label:<52} {n:>5}")
    print(f"  {'total':<{width}}  {'':<52} {len(entries):>5}   (HELD list says {listed}: "
          f"{'match' if listed == len(entries) else 'MISMATCH'})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
