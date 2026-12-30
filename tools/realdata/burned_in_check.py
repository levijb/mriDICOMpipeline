"""Exports already made: which of their files came from a screenshot, a secondary capture, a scanned document or a
workstation's capture (0.32.0; exports from before 0.29.1 and captures stored as MR images since 0.33.2).

    python tools/realdata/burned_in_check.py --project-root <project> --private <folder outside it> --read-headers
    ... the same, with --report <folder> for each export report that is not in the project

Until 0.32.0 a picture stored in an exam and described like a map ("ADC", "SWI", "TOF MRA") could be selected or
kept as that map and exported with it, and until 0.33.2 one that was stored as an MR image still could. Such a picture
can show a name, an ID or a date in its pixels, which cleaning headers does not remove. This script says whether that
happened in the exports a project already made, and which exported files it can't tell this of.

Read-only toward the project: it opens the state index, the inventories, receipts and sidecars of the converted
sessions, the private reports of past exports (<project>/Reports/export/*/, and each --report folder) and the visit
manifests of the BIDS root an export was made from, with --read-headers the headers of extracted DICOM files, and some
converted images (step 2). It writes no image, reads no exported file, and refuses a --private folder inside the
project.

How it works:

1.  Every converted session's series are marked as select marks them (mri_dicom_pipeline.burned_in): from the marks
    prepare wrote in the extraction inventory, or, for a session prepared before 0.32.0, from the object classes that
    inventory records (secondary captures and documents), and from each converted volume's ImageType (screen saves).
    The other header facts (BurnedInAnnotation, and since 0.33.2 the signs of a capture stored as an MR image) were not
    all read for a session prepared before 0.33.2. --read-headers reads them now, from every extracted DICOM header of
    those sessions (the pixels are skipped; on a large study this takes as long as select's first header pass). Without
    it no file of such a session counts as checked.
2.  Each exported image is traced to the converted file it was made from, by content:
    -   by files.csv's source_sha256: select copies a converted image into the BIDS root byte for byte, and export
        records the hash of the copy it read. The reports of 0.18.0 to 0.29.0 do not have it.
    -   else by the BIDS root, when the visit in it is still the one that was exported, published before the export and
        not since: its manifest holds the hash of each converted image it copied. This also traces a defaced scan of an
        export of 0.18.0 to 0.29.0, which nothing else does, so run the check before select publishes the root again.
    -   else by files.csv's sha256, the exported file's own hash. Without defacing, an exported image is its converted
        file with the header's text cleared, and always the same bytes for the same file, so the script works out that
        hash for the converted files of the same visit and compares (copy_sha256; nothing is written). It also holds for
        a scan that went through defacing with nothing removed, as a picture with no face in view did.
3.  An exported image that none of the three traces is not checked, and is listed with the reason, also when no scan of
    its visit is marked: the visit may have been prepared or converted again since the root was published, and an image
    that is gone from the project can have been a picture.
4.  A report's list counts as whole only when files.csv holds as many files as options.json says were exported, each
    with its hash, and at least one image. The rows of any other are checked, and the check is not complete.

Written to --private, which holds subject IDs and dates as Reports/ does:

*   burned_in_marked.csv: each converted volume that is marked (subject, session, file, reasons, tag_read: whether every
    header fact was read for its session).
*   burned_in_exported.csv: each exported file that came from a marked volume (report folder, what became of that
    export, the file in the export, whether it was defaced, its name in the BIDS root, the converted file, reasons,
    and matched_by: source_hash, bids_root or copy_hash). Empty when there is none.
*   burned_in_unchecked.csv: each exported file that could not be checked, why (UNCHECKED), and the marked files of its
    visit, which are the ones to compare it with by eye. Empty when there is none.

Defaced exports are covered in the same way. Defacing blanks the face region and nothing else, so a picture that went
through it still shows its text; until 0.32.0 a picture on its own grid could pass as a scan with no face in view. The
release column says what became of a defaced export (awaiting_qc, approved, discarded): only an approved one was
released. For an export without defacing it is the run's outcome (ok).

Printed: counts only, and the names of the export report folders. Exit code:

    0   every exported image was checked, and none came from a marked volume
    3   at least one came from a marked volume (others may be unchecked: the last lines say so)
    4   none was found, but the check is not complete: an exported image could not be checked, a report has no whole
        list of its files, or there was no report at all
    2   the project folder can't be read

A run that ended without an export (NOT_RELEASED) needs no whole list, and is left out when it has none.

Limits: a picture that no header fact marks is not found, because no pixel is read (burned_in.py says which facts, and
that a colour or workstation-made MR image with a scan's own settings and position is not marked). The hash of an old
export can only be worked out again where Python's gzip compresses as it did then; where it does not, its files are
reported as not checked, never as checked.
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
import gzip
import hashlib
import json
import math
import os
import re
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "src"))

import common  # noqa: E402
from mri_dicom_pipeline import burned_in, nifti, receipts  # noqa: E402
from mri_dicom_pipeline.selection import bids  # noqa: E402

MARKED_FIELDS = ["subject_id", "session", "file", "reasons", "tag_read"]
EXPORTED_FIELDS = ["report", "release", "export", "defaced", "source", "subject_id", "session", "file", "reasons",
                   "matched_by"]
UNCHECKED_FIELDS = ["report", "release", "export", "defaced", "source", "why", "marked_in_visit"]
HEADER_TAGS = ["SeriesInstanceUID", *burned_in.TAGS]
# Why an exported image could not be checked, in the order they are printed.
UNCHECKED = {
    "not_traced": "nothing says which converted file it was made from, or that file is not in the project now; look at "
                  "the image",
    "visit_has_marked_scan": "its visit holds a marked scan, which it may have been made from; look at these first",
    "headers_not_read": "not every DICOM header of its session was read; run again with --read-headers",
    "headers_unreadable": "a DICOM header of its session could not be read",
    "visit_not_in_project": "its visit is not in the project now",
    "session_not_converted": "a session of its visit is not converted now",
    "inventory_unreadable": "the inventory of a session of its visit can't be read"}
# The outcomes of a run that ended without an export: it wrote none, or removed the unfinished one.
NOT_RELEASED = frozenset({"error", "aborted", "terminated", "interrupted", "leak_found", "nothing_released"})
HASH = re.compile(r"[0-9a-f]{64}")
ORIGIN = re.compile(r"sub-([^/]+)/ses-([0-9]{8})[^/]*/")
STAMP = re.compile(r"[0-9]{8}_[0-9]{6}")


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def header_marks(extraction, inventory):
    """({series key: reasons}, files that could not be read) from every DICOM header of an extraction folder: what
    prepare's header pass records (prepare.extract_archive), without the pixels."""
    import pydicom

    found, unread = {}, 0
    for item in inventory.get("files", []):
        try:
            ds = pydicom.dcmread(os.path.join(extraction, *item["name"].split("/")), stop_before_pixels=True,
                                 specific_tags=HEADER_TAGS)
            key = hashlib.sha256(str(ds.SeriesInstanceUID).encode()).hexdigest()[:20]
            reasons = burned_in.dataset_reasons(ds)
        except Exception:  # noqa: BLE001 - a file that can't be read is counted, never fatal for a diagnosis
            unread += 1
            continue
        found.setdefault(key, set()).update(reasons)
    return found, unread


def stamp(text):
    """The YYYYMMDD_HHMMSS a run ID or a report folder's name starts with, or ""."""
    found = STAMP.match(str(text or ""))
    return found.group() if found else ""


def read_sessions(project, read_headers=False):
    """({(subject, day): [session, ...]} of every session in the state index, counts).

    A session: "problems", what is known of a session that a file which can't be traced may be from (UNCHECKED's keys),
    and "volumes", its converted images: subject_id, session, file, path, sha256, reasons and tag_read (whether every
    header fact was read), and "unread", why not."""
    visits, counts = {}, Counter()
    index = read_json(os.path.join(project, "Reports", ".state", "index.json"))
    converted = {(subject, label): folders for subject, label, *folders in common.converted_sessions(project)}
    for _key, entry in sorted(index.get("sessions", {}).items()):
        subject, label = entry["subject_id"], entry["label"]
        session = {"problems": set(), "volumes": []}
        visits.setdefault((subject, label[:8]), []).append(session)
        if (subject, label) not in converted:
            session["problems"].add("session_not_converted")
            continue
        counts["sessions"] += 1
        extraction, conversion = converted[subject, label]
        try:
            inventory = read_json(os.path.join(extraction, ".inventory.json"))
            listed = {item["name"]: item for item in read_json(os.path.join(conversion, ".inventory.json"))["files"]}
            marks, tag_read = burned_in.inventory_marks(inventory)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            counts["sessions_unreadable"] += 1
            session["problems"].add("inventory_unreadable")
            continue
        unread = "" if tag_read else "headers_not_read"
        if not tag_read:
            counts["sessions_before"] += 1
            if read_headers:
                found, failed = header_marks(extraction, inventory)
                counts["headers_unread"] += failed
                for key, reasons in found.items():
                    marks[key] = burned_in.ordered(set(marks.get(key, ())) | reasons)
                unread = "headers_unreadable" if failed else ""
                counts["sessions_headers_read"] += 1
        if unread:
            session["problems"].add(unread)
        # An encapsulated document is no image: no converter makes a scan of it.
        documents = {row["series_key"] for row in inventory["series"]
                     if row.get("sop_classes") and set(row["sop_classes"]) <= burned_in.DOCUMENT_CLASSES}
        if any(reasons for key, reasons in marks.items() if key not in documents):
            session["problems"].add("visit_has_marked_scan")
        for name in sorted(listed):
            if not name.endswith(".nii.gz") or name[:-7] + ".json" not in listed:
                continue
            counts["volumes"] += 1
            try:
                sidecar = read_json(os.path.join(conversion, *(name[:-7] + ".json").split("/")))
            except (OSError, ValueError):
                sidecar = None
            if not isinstance(sidecar, dict):
                sidecar = {}
            reasons = burned_in.volume_reasons(marks, sidecar.get("source_series_key"), sidecar.get("ImageType"))
            session["volumes"].append({
                "subject_id": subject, "session": label, "file": name,
                "path": os.path.join(conversion, *name.split("/")),
                "sha256": listed[name].get("sha256", ""), "reasons": burned_in.words(reasons),
                "tag_read": str(not unread).lower(), "unread": unread})
            if reasons:
                session["problems"].add("visit_has_marked_scan")
                counts["marked"] += 1
                for reason in reasons:
                    counts["reason:" + reason] += 1
    return visits, counts


def copy_sha256(path):
    """The SHA-256 of the file export writes for a converted image when it removes no voxel, or None when the image
    can't be read. As nifti.write_clean has written it since 0.18.0: the header without its text, the voxel data, gzip
    with no name, no time and level 6. Nothing is written."""
    digest = hashlib.sha256()

    class Hashed:
        def write(self, data):
            digest.update(data)
            return len(data)

        def flush(self):
            pass

    try:
        with gzip.open(path, "rb") as src, gzip.GzipFile(filename="", fileobj=Hashed(), mode="wb", mtime=0,
                                                         compresslevel=6) as out:
            header = nifti.read_header(src)
            skip = header["vox_offset"] - header["size"]
            if len(src.read(skip)) != skip:
                return None
            out.write(nifti.clean_header(header))
            dims = header["dims"]
            left = (math.prod(dims[1:dims[0] + 1]) * header["bitpix"] + 7) // 8
            while left:
                block = src.read(min(left, 1024 * 1024))
                if not block:
                    return None
                out.write(block)
                left -= len(block)
    except (OSError, ValueError, EOFError, zlib.error, struct.error):
        return None
    return digest.hexdigest()


def export_reports(project, extra=()):
    """([the folders of past export reports that hold a files.csv: the project's own, then each extra one], [the
    folders without one, whose export can't be checked]). A run that failed or was stopped before it had copied
    everything has no files.csv and made no export (NOT_RELEASED): it is in neither list."""
    folders, home = [], os.path.join(project, "Reports", "export")
    if os.path.isdir(home):
        folders += [os.path.join(home, name) for name in sorted(os.listdir(home))]
    folders += [os.path.abspath(path) for path in extra]
    seen, out, unlisted = set(), [], []
    for folder in folders:
        key = os.path.normcase(os.path.abspath(folder))
        if key in seen or common.inside(folder, home) and not os.path.isdir(folder):
            continue
        seen.add(key)
        if os.path.isfile(os.path.join(folder, "files.csv")):
            out.append(folder)
        elif release_state(folder) not in NOT_RELEASED:
            unlisted.append(folder)
    return out, unlisted


def release_state(folder):
    """What became of a report's export: a defaced one's release.json state (awaiting_qc, approved or discarded: only
    an approved one was released), else the outcome options.json records (ok for an export that was written), else
    "unknown"."""
    for name, field in (("release.json", "state"), ("options.json", "outcome")):
        try:
            value = read_json(os.path.join(folder, name)).get(field)
        except (OSError, ValueError, AttributeError):
            continue
        if value:
            return str(value)
    return "unknown"


def options(folder):
    """A report's options.json, or {} when it can't be read."""
    try:
        found = read_json(os.path.join(folder, "options.json"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def report_rows(folder):
    """(files.csv's rows for images, why the list can't be taken for whole or ""): step 4."""
    try:
        with open(os.path.join(folder, "files.csv"), newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            rows, fields = list(reader), reader.fieldnames or []
    except (OSError, ValueError, csv.Error):
        return [], "it can't be read"
    if not {"source", "export", "sha256"} <= set(fields):
        return [], "it is empty or no list of files"
    images = [row for row in rows if row["export"] and row["source"].endswith(".nii.gz")]
    if release_state(folder) in NOT_RELEASED:
        return images, ""
    if any(None in row or None in row.values() or not HASH.fullmatch(row["sha256"]) for row in rows):
        return images, "a line is cut short or damaged"
    count = options(folder).get("counts")
    count = count.get("files") if isinstance(count, dict) else None
    if not isinstance(count, int):
        return images, "options.json does not say how many files were exported"
    if count != len(rows):
        return images, f"it lists {len(rows)} files, and {count} were exported"
    return images, "" if images else "it lists no image"


def made_at(folder):
    """When a report's export was made (stamp), from its run ID or its folder's name; "" when neither says."""
    return stamp(options(folder).get("run_id")) or stamp(os.path.basename(os.path.normpath(folder)))


class Origins:
    """Which converted file an exported image was made from (the module docstring's step 2)."""

    def __init__(self, visits):
        self.visits, self.by_hash, self.copies, self.manifests = visits, {}, {}, {}
        for sessions in visits.values():
            for session in sessions:
                for volume in session["volumes"]:
                    if volume["sha256"]:
                        self.by_hash.setdefault(volume["sha256"], []).append(volume)

    def copy(self, volume):
        if volume["path"] not in self.copies:
            self.copies[volume["path"]] = copy_sha256(volume["path"])
        return self.copies[volume["path"]]

    def visit(self, source):
        """The sessions of the visit a file of the BIDS root belongs to."""
        found = ORIGIN.match(source)
        return self.visits.get(found.groups(), []) if found else []

    def published(self, folder):
        """(when select published this visit folder of a BIDS root, {path in it: the hash of the converted image it is a
        copy of}), or ("", {}) when the folder is not there or not whole."""
        if folder not in self.manifests:
            when, copied = "", {}
            try:
                receipt = read_json(os.path.join(folder, receipts.RECEIPT))
                with open(os.path.join(folder, bids.MANIFEST), "rb") as f:
                    raw = f.read()
                if receipt["complete"] is True and receipt["selection_sha256"] == hashlib.sha256(raw).hexdigest():
                    copied = {item["path"]: item["source_sha256"] for item in json.loads(raw)["files"]
                              if item["path"].endswith(".nii.gz")}
                    when = stamp(receipt["run_id"])
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                when, copied = "", {}
            self.manifests[folder] = when, copied
        return self.manifests[folder]

    def of(self, row, root, made):
        """(the marked volume a files.csv row came from or None, how it was traced, why it can't be checked). root: the
        BIDS root the export read, or ""; made: when it did (stamp)."""
        same, how = self.by_hash.get(row.get("source_sha256") or "", []), "source_hash"
        if not same and root and made and ORIGIN.match(row["source"]):
            subject, session, *name = row["source"].split("/")
            when, copied = self.published(os.path.join(root, subject, session))
            if when and when < made:
                same, how = self.by_hash.get(copied.get("/".join(name)), []), "bids_root"
        if not same:
            sessions, digest, how = self.visit(row["source"]), row.get("sha256") or "", "copy_hash"
            candidates = sorted((v for s in sessions for v in s["volumes"]), key=lambda v: not v["reasons"])
            same = next(([v] for v in candidates if digest and self.copy(v) == digest), [])
            if not same:
                known = set().union(*(s["problems"] for s in sessions)) if sessions else {"visit_not_in_project"}
                return None, "", known | {"not_traced"}
        marked = next((v for v in same if v["reasons"]), None)
        if marked is not None:
            return marked, how, set()
        # Two sessions can hold the same bytes: one whose headers were read is enough.
        return None, how, set() if any(not v["unread"] for v in same) else {v["unread"] for v in same}


def check(reports, origins):
    """(rows of burned_in_exported.csv, rows of burned_in_unchecked.csv, {report folder: (image files, from a marked
    volume, not checked, release)}, {report folder: why its files.csv can't be taken for whole})."""
    exported, unchecked, per_report, not_whole = [], [], {}, {}
    for folder in reports:
        (rows, why), release, made = report_rows(folder), release_state(folder), made_at(folder)
        given = options(folder).get("options")
        root = given.get("bids_root") if isinstance(given, dict) else None
        if why:
            not_whole[folder] = why
        hits = left = 0
        for row in rows:
            found = {"report": os.path.basename(folder), "release": release, "export": row["export"],
                     "defaced": row.get("defaced", ""), "source": row["source"]}
            marked, how, problems = origins.of(row, str(root or ""), made)
            if marked is not None:
                hits += 1
                exported.append(found | {k: marked[k] for k in ("subject_id", "session", "file", "reasons")}
                                | {"matched_by": how})
            elif problems:
                left += 1
                beside = [v["file"] for s in origins.visit(row["source"]) for v in s["volumes"] if v["reasons"]]
                unchecked.append(found | {"why": ";".join(k for k in UNCHECKED if k in problems),
                                          "marked_in_visit": ";".join(beside)})
        per_report[folder] = (len(rows), hits, left, release)
    return exported, unchecked, per_report, not_whole


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--project-root", required=True)
    parser.add_argument("--private", required=True, help="output folder outside the project (subject IDs and dates)")
    parser.add_argument("--report", action="append", default=[],
                        help="another export report folder holding files.csv (repeatable)")
    parser.add_argument("--read-headers", action="store_true",
                        help="read the extracted DICOM headers of sessions prepared before 0.33.2; without it their "
                             "files are not fully checked")
    args = parser.parse_args(argv)
    project, private = os.path.abspath(args.project_root), os.path.abspath(args.private)
    common.check_outputs(project, private)
    if not os.path.isfile(os.path.join(project, "Reports", ".state", "index.json")):
        print("refused: no Reports/.state/index.json in the project folder", file=sys.stderr)
        return 2

    visits, counts = read_sessions(project, args.read_headers)
    reports, unlisted = export_reports(project, args.report)
    exported, unchecked, per_report, not_whole = check(reports, Origins(visits))
    marked = [v for sessions in visits.values() for s in sessions for v in s["volumes"] if v["reasons"]]
    written = [os.path.join(private, name) for name in ("burned_in_marked.csv", "burned_in_exported.csv",
                                                        "burned_in_unchecked.csv")]
    for path, rows, fields in zip(written, (marked, exported, unchecked), (MARKED_FIELDS, EXPORTED_FIELDS,
                                                                          UNCHECKED_FIELDS)):
        common.write_csv(path, rows, fields)

    print(f"Converted sessions: {counts['sessions']} ({counts['sessions_unreadable']} with an inventory that can't be "
          f"read)")
    print(f"Prepared before 0.33.2 (prepare did not read every header fact): {counts['sessions_before']}")
    if args.read_headers:
        print(f"  headers read now for {counts['sessions_headers_read']} of them; {counts['headers_unread']} files "
              f"could not be read")
    elif counts["sessions_before"]:
        print("  marked by what prepare recorded and by ImageType only; --read-headers reads their DICOM headers")
    print(f"Converted volumes: {counts['volumes']}; marked as a screenshot, secondary capture or scanned document: "
          f"{counts['marked']}")
    for reason in burned_in.REASONS:
        if counts["reason:" + reason]:
            print(f"  {reason}: {counts['reason:' + reason]}")
    print(f"Export reports read: {len(per_report)}")
    for folder, (images, hits, left, release) in per_report.items():
        print(f"  {os.path.basename(folder)} ({release}): {images} image files, {hits} from a marked volume, "
              f"{left} not checked")
        if folder in not_whole:
            print(f"    its list of files (files.csv) is NOT WHOLE: {not_whole[folder]}; the rest was NOT CHECKED")
    for folder in unlisted:
        print(f"  {os.path.basename(os.path.normpath(folder))}: no list of files (files.csv), so its export was NOT "
              "CHECKED")
    print(f"Written: {', '.join(written[:2])} and {written[2]}")
    print(f"Exported files that came from a marked volume: {len(exported)}")
    print(f"Exported files that could NOT BE CHECKED: {len(unchecked)}")
    why = Counter(k for row in unchecked for k in row["why"].split(";"))
    for key, text in UNCHECKED.items():
        if why[key]:
            print(f"  {why[key]}: {text}")
    complete = bool(per_report) and not unchecked and not unlisted and not not_whole
    if exported:
        print("RESULT: FOUND. burned_in_exported.csv lists the files" + (
            "." if complete else ", and the check is NOT COMPLETE: others were not checked."))
        return 3
    if not complete:
        missing = ["burned_in_unchecked.csv lists the files that were not checked"] if unchecked else []
        if unlisted or not_whole:
            missing.append("a report above has no whole list of its files")
        elif not per_report:
            missing.append("no export report was found, so nothing was checked. Name each report folder with --report")
        print(f"RESULT: NOT COMPLETE. Nothing was found, but this is no all-clear: {', and '.join(missing)}.")
        return 4
    print("RESULT: CLEAR. Every exported image was checked, and none came from a marked volume. (An MR image with only "
          "one sign of a capture is not marked: guide, \"No screenshots in a BIDS root\".)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
