"""Exports already made: which of their files came from a screenshot, secondary capture or scanned document (0.32.0).

    python tools/realdata/burned_in_check.py --project-root <project> --private <a folder outside the project>
    python tools/realdata/burned_in_check.py --project-root <project> --private <folder> --read-headers
    python tools/realdata/burned_in_check.py --project-root <project> --private <folder> --report <report folder>

Until 0.32.0 a picture stored in an exam and described like a map ("ADC", "SWI", "TOF MRA") could be selected or
kept as that map and exported with it. Such a picture can show a name, an ID or a date in its pixels, which cleaning
headers does not remove. This script says whether that happened in the exports a project already made.

Read-only toward the project: it opens the state index, the inventories and sidecars of the converted sessions and
the private reports of past exports (<project>/Reports/export/*/files.csv, and each --report folder), and with
--read-headers the headers of extracted DICOM files. It reads no pixel and no exported file, and it refuses a
--private folder inside the project.

How it works:

1.  Every converted session's series are marked as select marks them (mri_dicom_pipeline.burned_in): from the marks
    prepare wrote in the extraction inventory, or, for a session prepared before 0.32.0, from the object classes that
    inventory records (secondary captures and documents), and from each converted volume's ImageType (screen saves).
    BurnedInAnnotation was not read for such a session. --read-headers reads it now, from every extracted DICOM header
    of those sessions (the pixels are skipped; on a large study this takes as long as select's first header pass).
2.  A file of an export is the converted file it was made from when files.csv gives it that file's SHA-256
    (source_sha256): select copies a converted image into the BIDS root byte for byte, and export records the hash of
    the copy it read. So the check needs no BIDS root, and holds after the root was published again.

Written to --private, which holds subject IDs and dates as Reports/ does:

*   burned_in_marked.csv: each converted volume that is marked (subject, session, file, reasons, tag_read: whether
    BurnedInAnnotation was read for its session).
*   burned_in_exported.csv: each exported file that came from a marked volume (report folder, what became of that
    export, the file in the export, whether it was defaced, its name in the BIDS root, the converted file, reasons).
    Empty when there is none.

Defaced exports are covered: their reports record each file's source hash in the same way. Defacing blanks the face
region and nothing else, so a picture that went through it still shows its text; until 0.32.0 a picture on its own
grid could pass as a scan with no face in view. The release column says what became of a defaced export
(awaiting_qc, approved, discarded): only an approved one was released. For an export without defacing it is the run's
outcome (ok).

Printed: counts only, and the names of the export report folders. Exit code 0 when no exported file came from a
marked volume, 3 when one did, 2 for a folder that can't be read.

Limits: a session converted again since an export has new files, so that export's files are not matched (counted as
"not matched to a converted file"); and a picture that no header fact marks is not found: no pixel is read.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "src"))

import common  # noqa: E402
from mri_dicom_pipeline import burned_in  # noqa: E402

MARKED_FIELDS = ["subject_id", "session", "file", "reasons", "tag_read"]
EXPORTED_FIELDS = ["report", "release", "export", "defaced", "source", "subject_id", "session", "file", "reasons"]
HEADER_TAGS = ["SOPClassUID", "SeriesInstanceUID", "BurnedInAnnotation", "ImageType", "ConversionType", "Modality"]


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def header_marks(extraction, inventory):
    """({series key: reasons}, files that could not be read) from every DICOM header of an extraction folder: what
    prepare's header pass records from 0.32.0 on (prepare.extract_archive), without the pixels."""
    import pydicom

    found, unread = {}, 0
    for item in inventory.get("files", []):
        try:
            ds = pydicom.dcmread(os.path.join(extraction, *item["name"].split("/")), stop_before_pixels=True,
                                 specific_tags=HEADER_TAGS)
            key = hashlib.sha256(str(ds.SeriesInstanceUID).encode()).hexdigest()[:20]
            reasons = burned_in.object_reasons(str(ds.SOPClassUID), ds.get("BurnedInAnnotation"), ds.get("ImageType"),
                                               ds.get("ConversionType"), ds.get("Modality"))
        except Exception:  # noqa: BLE001 - a file that can't be read is counted, never fatal for a diagnosis
            unread += 1
            continue
        found.setdefault(key, set()).update(reasons)
    return found, unread


def marked_volumes(project, read_headers=False):
    """(rows of burned_in_marked.csv with each image's "sha256", counts) over every converted session."""
    rows, counts = [], Counter()
    for subject, label, extraction, conversion in common.converted_sessions(project):
        counts["sessions"] += 1
        try:
            inventory = read_json(os.path.join(extraction, ".inventory.json"))
            listed = {item["name"]: item for item in read_json(os.path.join(conversion, ".inventory.json"))["files"]}
        except (OSError, ValueError, KeyError, TypeError):
            counts["sessions_unreadable"] += 1
            continue
        marks, tag_read = burned_in.inventory_marks(inventory)
        if not tag_read:
            counts["sessions_before"] += 1
            if read_headers:
                found, unread = header_marks(extraction, inventory)
                counts["headers_unread"] += unread
                for key, reasons in found.items():
                    marks[key] = burned_in.ordered(set(marks.get(key, ())) | reasons)
                tag_read = unread == 0
                counts["sessions_headers_read"] += 1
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
            if not reasons:
                continue
            counts["marked"] += 1
            for reason in reasons:
                counts["reason:" + reason] += 1
            rows.append({"subject_id": subject, "session": label, "file": name, "reasons": burned_in.words(reasons),
                         "tag_read": str(bool(tag_read)).lower(), "sha256": listed[name].get("sha256", "")})
    return rows, counts


def export_reports(project, extra=()):
    """The folders of past export reports that hold a files.csv: the project's own, then each extra one."""
    folders, home = [], os.path.join(project, "Reports", "export")
    if os.path.isdir(home):
        folders += [os.path.join(home, name) for name in sorted(os.listdir(home))]
    folders += [os.path.abspath(path) for path in extra]
    seen, out = set(), []
    for folder in folders:
        key = os.path.normcase(os.path.abspath(folder))
        if key not in seen and os.path.isfile(os.path.join(folder, "files.csv")):
            seen.add(key)
            out.append(folder)
    return out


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


def exported_from(marked, reports, known):
    """(rows of burned_in_exported.csv, {report folder: (image files, from a marked volume, not matched, release)}).
    known: the SHA-256 of every converted image of the project now."""
    by_hash = {row["sha256"]: row for row in marked if row["sha256"]}
    rows, per_report = [], {}
    for folder in reports:
        images = hits = unmatched = 0
        release = release_state(folder)
        for row in common.read_csv(os.path.join(folder, "files.csv")):
            if not (row.get("source") or "").endswith(".nii.gz"):
                continue
            images += 1
            digest = row.get("source_sha256") or ""
            if digest in by_hash:
                hits += 1
                origin = by_hash[digest]
                rows.append({"report": os.path.basename(folder), "release": release, "export": row.get("export", ""),
                             "defaced": row.get("defaced", ""), "source": row.get("source", ""),
                             "subject_id": origin["subject_id"], "session": origin["session"], "file": origin["file"],
                             "reasons": origin["reasons"]})
            elif digest not in known:
                unmatched += 1
        per_report[folder] = (images, hits, unmatched, release)
    return rows, per_report


def converted_hashes(project):
    known = set()
    for _subject, _label, _extraction, conversion in common.converted_sessions(project):
        try:
            known |= {item.get("sha256") for item in read_json(os.path.join(conversion, ".inventory.json"))["files"]
                      if item["name"].endswith(".nii.gz")}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return known


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--project-root", required=True)
    parser.add_argument("--private", required=True, help="output folder outside the project (subject IDs and dates)")
    parser.add_argument("--report", action="append", default=[],
                        help="another export report folder holding files.csv (repeatable)")
    parser.add_argument("--read-headers", action="store_true",
                        help="read BurnedInAnnotation from the extracted DICOM headers of sessions prepared before "
                             "0.32.0")
    args = parser.parse_args(argv)
    project, private = os.path.abspath(args.project_root), os.path.abspath(args.private)
    common.check_outputs(project, private)
    if not os.path.isfile(os.path.join(project, "Reports", ".state", "index.json")):
        print("refused: no Reports/.state/index.json in the project folder", file=sys.stderr)
        return 2

    marked, counts = marked_volumes(project, args.read_headers)
    reports = export_reports(project, args.report)
    exported, per_report = exported_from(marked, reports, converted_hashes(project))
    common.write_csv(os.path.join(private, "burned_in_marked.csv"), marked, MARKED_FIELDS)
    common.write_csv(os.path.join(private, "burned_in_exported.csv"), exported, EXPORTED_FIELDS)

    print(f"Converted sessions: {counts['sessions']} ({counts['sessions_unreadable']} with an inventory that can't be "
          f"read)")
    print(f"Prepared before 0.32.0 (BurnedInAnnotation not read by prepare): {counts['sessions_before']}")
    if args.read_headers:
        print(f"  headers read now for {counts['sessions_headers_read']} of them; {counts['headers_unread']} files "
              f"could not be read")
    elif counts["sessions_before"]:
        print("  marked by object class and ImageType only; --read-headers reads the tag from their DICOM headers")
    print(f"Converted volumes: {counts['volumes']}; marked as a screenshot, secondary capture or scanned document: "
          f"{counts['marked']}")
    for reason in burned_in.REASONS:
        if counts["reason:" + reason]:
            print(f"  {reason}: {counts['reason:' + reason]}")
    print(f"Export reports read: {len(reports)}")
    for folder in reports:
        images, hits, unmatched, release = per_report[folder]
        print(f"  {os.path.basename(folder)} ({release}): {images} image files, {hits} from a marked volume, "
              f"{unmatched} not matched to a converted file")
    print(f"Exported files that came from a marked volume: {len(exported)}")
    print(f"Written: {os.path.join(private, 'burned_in_marked.csv')} and "
          f"{os.path.join(private, 'burned_in_exported.csv')}")
    return 3 if exported else 0


if __name__ == "__main__":
    sys.exit(main())
