"""0.5.0 checks on real data: one image per structural folder, and the dates in the holds of named ZIPs.

    python tools/realdata/one_image_check.py output --root D:\\round4\\Selected_050 `
        --baseline D:\\round4\\Selected_rules4_b2 --private D:\\round4\\private
    python tools/realdata/one_image_check.py output --root D:\\round4\\BIDS_050 --bids `
        --baseline D:\\round4\\Selected_rules4_b2 --private D:\\round4\\private
    python tools/realdata/one_image_check.py output --root /path/to/output
    python tools/realdata/one_image_check.py held --reports /path/to/project/Reports

output: a select output root (the default Subjects/ layout, or a BIDS root with --bids), with its
selection.csv and selection_volumes.csv.
*   Images per structural folder (T1, T1_POST, T2, FLAIR; in BIDS, the T1w, ce-*_T1w, T2w and FLAIR files
    of each session): all 1, each with its .json and nothing else beside it.
*   The other roles keep their derived images: the selected_derived rows copied, by role, and the folders on
    disk holding more than one image.
*   selection_volumes.csv: the volumes a structural folder leaves out, by role and export_reason
    (derived_not_exported, secondary_echo), and one image row per structural selection.
*   --baseline DIR, a select output root from before 0.5.0: no decision changed. selection.csv is compared
    on every column but selector_version, profile_sha256 and n_files, selection_volumes.csv on every column
    but selected_path, export_status, export_reason and published. n_files and selected_path may change only
    where the one-image rule says so.

held: <Reports>/issues.csv of a prepared project. Counts the held ZIPs whose reason is "Subject/date absent
from reference CSV" and how many of them show the DICOM StudyDate (0.5.0), and the date-mismatch holds with
and without the listed note.

Read only: files are opened for reading and folders listed. Printed: counts, roles, column names and reasons
from fixed lists, and, with --private (visit_codes.json), the visit codes of findings; never a subject ID,
date, path, file name or series description. Exit code 3 when a check fails. Standard library only, so it
runs in a plain venv on the cluster.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import json
import os
import sys

STRUCTURAL = ("T1", "T1_POST", "T2", "FLAIR")
SELECTED = ("selected", "selected_fallback")
WITHHELD_REASONS = ("derived_not_exported", "secondary_echo")
SELECTION_SKIP = {"selector_version", "profile_sha256", "n_files"}
VOLUME_SKIP = {"selected_path", "export_status", "export_reason", "published"}
UNLISTED = "Subject/date absent from reference CSV"


def read_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


class Codes:
    """Visit codes from visit_codes.json, or none: findings are then counted, not named."""
    def __init__(self, private):
        self.visits = {}
        if private:
            with open(os.path.join(private, "visit_codes.json"), encoding="utf-8") as f:
                self.visits = json.load(f)["visits"]

    def __call__(self, subject, date):
        return self.visits.get(f"{subject}/{date[:8]}", "?") if self.visits else None


class Findings:
    def __init__(self, codes):
        self.codes, self.items = codes, defaultdict(list)

    def add(self, check, subject="", date=""):
        self.items[check].append(self.codes(subject, date) if subject else None)

    def report(self):
        if not self.items:
            print("\nFINDINGS: none")
            return 0
        print("\nFINDINGS")
        for check, codes in sorted(self.items.items()):
            named = sorted({c for c in codes if c})
            print(f"  {len(codes):>6}  {check}" + (f"  [{', '.join(named[:40])}{' ...' if len(named) > 40 else ''}]"
                                                   if named else ""))
        return 3


def files_in(folder):
    try:
        with os.scandir(folder) as entries:
            return [e.name for e in entries if e.is_file()]
    except OSError:
        return []


def folders_in(folder):
    try:
        with os.scandir(folder) as entries:
            return sorted(e.name for e in entries if e.is_dir() and not e.name.startswith("."))
    except OSError:
        return []


def check_default_tree(root, findings):
    """Images per role folder of every visit below <root>/Subjects."""
    per_role, other_roles = defaultdict(Counter), Counter()
    base = os.path.join(root, "Subjects")
    visits = 0
    for subject in folders_in(base):
        for visit in folders_in(os.path.join(base, subject)):
            visits += 1
            folder = os.path.join(base, subject, visit)
            for role in folders_in(folder):
                names = files_in(os.path.join(folder, role))
                images = [n for n in names if n.endswith(".nii.gz")]
                if role in STRUCTURAL:
                    sidecars = [n for n in names if n.endswith(".json")]
                    per_role[role][len(images)] += 1
                    if len(images) != 1:
                        findings.add(f"{role} folder holding {len(images)} images", subject, visit)
                    if sorted(n[:-5] for n in sidecars) != sorted(n[:-7] for n in images):
                        findings.add(f"{role} folder whose .json files do not match its images", subject, visit)
                    if len(names) != len(images) + len(sidecars):
                        findings.add(f"{role} folder holding other files", subject, visit)
                elif role != "OTHER":
                    other_roles[(role, "folders")] += 1
                    other_roles[(role, "with more than one image")] += len(images) > 1
    print(f"visit folders: {visits}")
    print("\nimages per structural folder (images: folders)")
    for role in STRUCTURAL:
        if per_role[role]:
            print(f"  {role:<8} " + ", ".join(f"{n}: {c}" for n, c in sorted(per_role[role].items())))
    print("\nother role folders")
    for role in sorted({r for r, _ in other_roles}):
        print(f"  {role:<10} folders {other_roles[(role, 'folders')]:>5}, with more than one image "
              f"{other_roles[(role, 'with more than one image')]:>5}")


def check_bids_tree(root, findings):
    """T1w, ce-*_T1w, T2w and FLAIR files per session of a BIDS root."""
    per_role, sessions = defaultdict(Counter), 0
    for sub in (s for s in folders_in(root) if s.startswith("sub-")):
        for ses in (s for s in folders_in(os.path.join(root, sub)) if s.startswith("ses-")):
            sessions += 1
            names = files_in(os.path.join(root, sub, ses, "anat"))
            counts = Counter()
            for name in names:
                if not name.endswith(".nii.gz"):
                    continue
                stem = name[:-7]
                role = ("T1_POST" if "_ce-" in stem else "T1") if stem.endswith("_T1w") else \
                    "T2" if stem.endswith("_T2w") else "FLAIR" if stem.endswith("_FLAIR") else None
                if role is None:
                    continue
                counts[role] += 1
                if stem + ".json" not in names:
                    findings.add(f"BIDS {role} file without its .json", sub[4:], ses[4:])
            for role in STRUCTURAL:
                if counts[role]:
                    per_role[role][counts[role]] += 1
                if counts[role] > 1:
                    findings.add(f"BIDS session holding {counts[role]} {role} files", sub[4:], ses[4:])
    print(f"BIDS sessions: {sessions}")
    print("\nstructural files per session (files: sessions)")
    for role in STRUCTURAL:
        if per_role[role]:
            print(f"  {role:<8} " + ", ".join(f"{n}: {c}" for n, c in sorted(per_role[role].items())))


def check_reports(root, bids, findings):
    selection = read_csv(os.path.join(root, "selection.csv"))
    volumes = read_csv(os.path.join(root, "selection_volumes.csv"))
    selected = {(r["subject_id"], r["session"], r["role"]) for r in selection
                if r["role"] in STRUCTURAL and r["outcome"] in SELECTED}
    print("\nselection.csv: n_files of structural selections")
    n_files = Counter((r["role"], r["n_files"]) for r in selection
                      if (r["subject_id"], r["session"], r["role"]) in selected)
    for (role, n), count in sorted(n_files.items()):
        print(f"  {role:<8} n_files {n}: {count}")
        if n != "1":
            findings.add(f"{role} selection with n_files {n}")
    reasons, images = Counter(), Counter()
    copied_derived = Counter()
    for v in volumes:
        role, fate, reason = v["role"], v["fate"], v["export_reason"]
        key = (v["subject_id"], v["session"], role)
        if role in STRUCTURAL and fate in ("selected", "selected_derived"):
            if reason in WITHHELD_REASONS:
                reasons[(role, reason)] += 1
                # Not copied (omitted), or with --extras copied to OTHER/<role>/ (export_status empty).
                extra = v["selected_path"].startswith("OTHER/") and not v["export_status"]
                if not extra and (v["selected_path"] or v["export_status"] != "omitted"):
                    findings.add(f"{role} volume left out ({reason}) but copied", v["subject_id"], v["session"])
                if (fate == "selected_derived") != (reason == "derived_not_exported"):
                    findings.add(f"{role} {fate} volume with export_reason {reason}", v["subject_id"], v["session"])
            elif fate == "selected_derived":
                findings.add(f"{role} derived volume copied into its folder", v["subject_id"], v["session"])
            elif v["selected_path"] and (not bids or v["export_status"] in ("standard", "conventional")):
                images[key] += 1
        elif fate == "selected_derived" and role not in STRUCTURAL and v["selected_path"]:
            copied_derived[role] += 1
    print("\nselection_volumes.csv: structural volumes left out, by role and export_reason")
    for role in STRUCTURAL:
        print(f"  {role:<8} " + ", ".join(f"{r} {reasons[(role, r)]}" for r in WITHHELD_REASONS))
    print(f"  secondary_echo rows in all: {sum(n for (_, r), n in reasons.items() if r == 'secondary_echo')}")
    print(f"  derived_not_exported rows in all: "
          f"{sum(n for (_, r), n in reasons.items() if r == 'derived_not_exported')}")
    print("\nselection_volumes.csv: selected_derived volumes copied in the other roles")
    for role, count in sorted(copied_derived.items()):
        print(f"  {role:<10} {count}")
    if not copied_derived:
        print("  none (no such role listed, or none selected)")
    for key in sorted(selected):
        if images[key] != 1:
            findings.add(f"{key[2]} selection with {images[key]} image rows", key[0], key[1])
    for key in sorted(set(images) - selected):
        findings.add(f"{key[2]} image row without a selection", key[0], key[1])
    return selection, volumes


def compare(baseline, selection, volumes, findings, paths=True):
    """No decision changed against a select output root from before 0.5.0. paths: compare selected_path too
    (not for a BIDS root, whose paths differ from the default layout's by design)."""
    before_sel = {(r["subject_id"], r["session"], r["role"]): r
                  for r in read_csv(os.path.join(baseline, "selection.csv"))}
    before_vol = {(r["subject_id"], r["session"], r["volume_id"]): r
                  for r in read_csv(os.path.join(baseline, "selection_volumes.csv"))}
    now_sel = {(r["subject_id"], r["session"], r["role"]): r for r in selection}
    now_vol = {(r["subject_id"], r["session"], r["volume_id"]): r for r in volumes}
    print(f"\nagainst the baseline: selection.csv rows {len(before_sel)} before, {len(now_sel)} now; "
          f"selection_volumes.csv rows {len(before_vol)} before, {len(now_vol)} now")
    for name, before, now in (("selection.csv", before_sel, now_sel), ("selection_volumes.csv", before_vol, now_vol)):
        for key in sorted(set(before) ^ set(now)):
            findings.add(f"{name} row only {'before' if key in before else 'now'}", key[0], key[1])
    changed = Counter()
    n_files_drop = Counter()
    for key in sorted(set(before_sel) & set(now_sel)):
        a, b = before_sel[key], now_sel[key]
        for column in sorted(set(a) | set(b)):
            if column in SELECTION_SKIP or a.get(column, "") == b.get(column, ""):
                continue
            changed[("selection.csv", column)] += 1
            findings.add(f"selection.csv {column} changed", key[0], key[1])
        if a.get("n_files") != b.get("n_files"):
            if key[2] in STRUCTURAL and b.get("n_files") == "1" and int(a.get("n_files") or 0) > 1:
                n_files_drop[key[2]] += 1
            else:
                findings.add(f"selection.csv n_files changed outside the one-image rule ({key[2]})", key[0], key[1])
    path_cleared = Counter()
    for key in sorted(set(before_vol) & set(now_vol)):
        a, b = before_vol[key], now_vol[key]
        for column in sorted(set(a) | set(b)):
            if column in VOLUME_SKIP or a.get(column, "") == b.get(column, ""):
                continue
            changed[("selection_volumes.csv", column)] += 1
            findings.add(f"selection_volumes.csv {column} changed", key[0], key[1])
        if paths and a.get("selected_path", "") != b.get("selected_path", ""):
            if b.get("export_reason") in WITHHELD_REASONS and (not b.get("selected_path")
                                                                or b["selected_path"].startswith("OTHER/")):
                path_cleared[(b["role"], b["export_reason"])] += 1  # not copied, or with --extras in OTHER/
            else:
                findings.add(f"selected_path changed outside the one-image rule ({b.get('role')})", key[0], key[1])
    print(f"  decision cells changed: {sum(changed.values())}"
          + "".join(f"\n    {f} {c}: {n}" for (f, c), n in sorted(changed.items())))
    print("  n_files lowered to 1 by the one-image rule: "
          + (", ".join(f"{r} {n}" for r, n in sorted(n_files_drop.items())) or "none"))
    print("  volumes no longer in their role folder: "
          + (", ".join(f"{r} {reason} {n}" for (r, reason), n in sorted(path_cleared.items())) or "none"))


def output(args):
    codes = Codes(args.private)
    findings = Findings(codes)
    print(f"layout: {'BIDS' if args.bids else 'default (Subjects/)'}")
    (check_bids_tree if args.bids else check_default_tree)(args.root, findings)
    selection, volumes = check_reports(args.root, args.bids, findings)
    if args.baseline:
        compare(args.baseline, selection, volumes, findings, paths=not args.bids)
    return findings.report()


def held(args):
    rows = [r for r in read_csv(os.path.join(args.reports, "issues.csv")) if r.get("key", "").startswith("prepare:")]
    unlisted = [r["reason"] for r in rows if r["reason"].startswith(UNLISTED)]
    shown = [t for t in unlisted if "DICOM StudyDate" in t or "no StudyDate in the headers" in t]
    mismatch = [r["reason"] for r in rows if r["reason"].startswith("DICOM StudyDate ")
                and "days from the ZIP-name date" in r["reason"]]
    noted = [t for t in mismatch if t.rsplit("--accept-date-mismatch SUBJECT/SESSION", 1)[-1].startswith("; ")]
    print(f"prepare issues: {len(rows)}")
    print(f"named ZIPs held as '{UNLISTED}': {len(unlisted)}")
    print(f"  showing a DICOM date (0.5.0): {len(shown)}")
    print(f"    DICOM date listed for the subject: {sum('(listed for ' in t for t in shown)}")
    print(f"    DICOM date not listed for the subject: {sum('(not listed for ' in t for t in shown)}")
    print(f"    several DICOM dates: {sum('DICOM StudyDates ' in t for t in shown)}")
    print(f"    no StudyDate in the headers: {sum('no StudyDate in the headers' in t for t in shown)}")
    print(f"    subject not in the reference CSV: {sum('is not in the reference CSV' in t for t in shown)}")
    print(f"  old text (no DICOM date): {len(unlisted) - len(shown)}")
    print(f"date-mismatch holds: {len(mismatch)}; with the listed note: {len(noted)}")
    return 3 if len(shown) != len(unlisted) else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    o = sub.add_parser("output", help="a select output root")
    o.add_argument("--root", required=True)
    o.add_argument("--bids", action="store_true", help="the root is a BIDS export")
    o.add_argument("--baseline", help="a select output root from before 0.5.0, for the decision comparison")
    o.add_argument("--private", help="the folder holding visit_codes.json, to name findings by visit code")
    h = sub.add_parser("held", help="the held ZIPs in a project's issues.csv")
    h.add_argument("--reports", required=True)
    args = parser.parse_args(argv)
    return output(args) if args.command == "output" else held(args)


if __name__ == "__main__":
    sys.exit(main())
