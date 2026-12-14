"""What export reads (0.18.0): a BIDS root made by select --bids --publish.

A visit is a sub-<code>/ses-<date> folder with a complete select receipt (kind select, layout bids, its own subject and
session, and the SHA-256 of its manifest, .selection.json). The manifest lists each data file with its role and export
status (standard or conventional), its sidecar and, for dwi, its .bval and .bvec; the inventory gives each file's size
and SHA-256. Nothing else in the root is read: not its tables, README, dataset_description.json, code/ or reports, and
no other hidden file. So nothing a person added to the root reaches an export.

The sidecars are small: they are read and checked against the inventory here, once, for the scanner columns and the
IntendedFor targets. The images and the gradient files are checked while they are copied (export.copy_visit).
"""

from __future__ import annotations

from collections import Counter
from datetime import date
import hashlib
import json
from pathlib import Path
import re

from .. import fsutil, nifti, receipts
from ..selection import bids
from ..selection.command import fmt, load_subjects

DATE = re.compile(r"([0-9]{4})([0-9]{2})([0-9]{2})")
PATH = re.compile(r"(anat|dwi|fmap)/[A-Za-z0-9_.-]+\.nii\.gz")
# What select adds to a converted sidecar (bids.plan_visit): a phase image's Units, a field map's IntendedFor and a
# post-contrast T1w's ContrastBolusIngredient. A sidecar keeps these and nifti.TECH_FIELDS, nothing else.
ADDED = ("Units", "IntendedFor", "ContrastBolusIngredient")
SCANNER = (("scanner_manufacturer", "Manufacturer"), ("scanner_model", "ManufacturersModelName"),
           ("field_strength", "MagneticFieldStrength"))


def day_of(label):
    """The day number of a session label written YYYYMMDD, or None."""
    found = DATE.fullmatch(label)
    if not found:
        return None
    try:
        return date(*map(int, found.groups())).toordinal()
    except ValueError:
        return None


def check_marker(root):
    """The root's export marker, checked: select --bids made it, and no newer exporter revision than this one knows."""
    root = Path(root)
    if not root.is_dir():
        raise ValueError(f"--bids-root {root}: no such folder")
    try:
        marker = bids.read_marker(root)
    except ValueError:
        marker = None
    if marker is None:
        raise ValueError(f"{root} is not a BIDS root made by select --bids --publish (it has no readable "
                         f"{bids.MARKER})")
    revision = marker.get("exporter_revision")
    if not isinstance(revision, int) or isinstance(revision, bool):
        raise ValueError(f"{root}: its {bids.MARKER} records no exporter revision")
    if revision > bids.EXPORTER_REVISION:
        raise ValueError(f"{root} was made by a newer select (exporter revision {revision}): upgrade "
                         "mri-dicom-pipeline")
    return marker


def _clean_text(value):
    return " ".join(str(value).split())


def scanner_cells(sidecars):
    """The sessions table's scanner columns from a visit's sidecars, in path order: the most common value of each, a
    tie going to the first; n/a when none has it."""
    cells = {}
    for column, key in SCANNER:
        values = []
        for data in sidecars:
            value = data.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                values.append(fmt(float(value)))
            elif isinstance(value, str) and _clean_text(value):
                values.append(_clean_text(value))
        counts = Counter(values)
        cells[column] = max(values, key=lambda v: (counts[v], -values.index(v))) if values else "n/a"
    return cells


def _visit(folder, code, label, problems, log):
    """One visit's files from its manifest, or None (counted in problems)."""
    try:
        receipt = fsutil.read_json(folder / receipts.RECEIPT)
        listed = {item["name"]: (item["size"], item["sha256"])
                  for item in fsutil.read_json(folder / receipts.INVENTORY)["files"]}
        raw = fsutil.retry_locked((folder / bids.MANIFEST).read_bytes)
        manifest = json.loads(raw)
        complete = (isinstance(receipt, dict) and receipt.get("kind") == "select" and receipt.get("layout") == "bids"
                    and receipt.get("complete") is True and receipt.get("subject_id") == code
                    and receipt.get("session") == label
                    and receipt.get("selection_sha256") == hashlib.sha256(raw).hexdigest()
                    and isinstance(manifest, dict) and isinstance(manifest.get("files"), list))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        complete = False
    if not complete:
        problems["incomplete"] += 1
        log(f"No complete select receipt: {folder}")
        return None
    day = day_of(label)
    if day is None:
        problems["not_dates"] += 1
        log(f"The session label is not a date: {folder}")
        return None
    entries = {f["path"]: f for f in manifest["files"] if isinstance(f, dict) and isinstance(f.get("path"), str)}
    prefix = f"sub-{code}_ses-{label}_"
    data, sidecars = [], []
    for path, f in sorted(entries.items()):
        if "status" not in f:
            continue  # a sidecar or a gradient file: it goes with its data file
        datatype, _, name = path.partition("/")
        stem = path[:-7]
        if not PATH.fullmatch(path) or not name.startswith(prefix) or f["status"] not in ("standard", "conventional"):
            problems["names"] += 1
            log(f"Not named as select --bids names a file: {folder / path}")
            continue
        companions = [stem + ext for ext in (".bval", ".bvec") if stem + ext in entries]
        members = [path, stem + ".json", *companions]
        bad = [m for m in members if m not in listed or not (folder / m).is_file()
               or (folder / m).stat().st_size != listed[m][0]]
        sidecar = None
        if not bad:
            raw_sidecar = fsutil.retry_locked((folder / members[1]).read_bytes)
            if hashlib.sha256(raw_sidecar).hexdigest() != listed[members[1]][1]:
                bad = [members[1]]
            else:
                try:
                    sidecar = json.loads(raw_sidecar)
                except ValueError:
                    bad = [members[1]]
                if not isinstance(sidecar, dict):
                    bad = [members[1]]
        if bad:
            problems["missing"] += len(bad)
            for m in bad:
                log(f"Missing, or differs from its inventory: {folder / m}")
            continue
        sidecars.append(sidecar)
        data.append({"path": path, "datatype": datatype, "rest": name[len(prefix) - 1:], "role": f.get("role") or "",
                     "status": f["status"], "sidecar": sidecar, "companions": companions,
                     "hashes": {m: listed[m][1] for m in members}})
    return {"code": code, "session": label, "day": day, "folder": folder, "data": data,
            "scanner": scanner_cells(sidecars)}


def read_root(cfg, log):
    """The root's visits, checked (refusal 4 of the plan, after check_marker), and the subjects (refusal 5).

    Returns {"visits": the visits of exported subjects with a data file, "empty": visits with none (not exported),
    "subjects": every subject of the root with a complete visit, "exported": the codes exported, "listed_missing":
    subjects --subjects lists that have no visit}."""
    root = cfg.bids_root
    problems = Counter()
    visits = []
    for folder in sorted(p for p in root.glob("sub-*/ses-*") if p.is_dir()):
        visit = _visit(folder, folder.parent.name[4:], folder.name[4:], problems, log)
        if visit is not None:
            visits.append(visit)
    if not visits and not problems:
        raise ValueError(f"{root} holds no complete visit")
    if problems["incomplete"]:
        raise ValueError(f"{_n(problems['incomplete'], 'ses- folder')} of the BIDS root "
                         f"{'lacks' if problems['incomplete'] == 1 else 'lack'} a complete select receipt: run "
                         "select --bids --publish again, or remove what isn't select's")
    if problems["not_dates"]:
        raise ValueError(f"{_n(problems['not_dates'], 'session label')} of the BIDS root "
                         f"{'is' if problems['not_dates'] == 1 else 'are'} not a date (ses-YYYYMMDD)")
    if problems["names"]:
        raise ValueError(f"{_n(problems['names'], 'file')} of the BIDS root "
                         f"{'is' if problems['names'] == 1 else 'are'} not named as select --bids names them")
    if problems["missing"]:
        raise ValueError(f"{_n(problems['missing'], 'file')} of the BIDS root "
                         f"{'is' if problems['missing'] == 1 else 'are'} missing or "
                         f"{'differs' if problems['missing'] == 1 else 'differ'} from the inventory: run select --bids "
                         "--publish again")
    subjects = {v["code"] for v in visits}
    listed_missing = 0
    if cfg.subjects is not None:
        try:
            listed = load_subjects(cfg.subjects, cfg.subject_column)
        except OSError as e:
            raise ValueError(f"--subjects: the file can't be read ({e.strerror or type(e).__name__})") from None
        listed_missing = len(listed - subjects)
        if not listed & subjects:
            raise ValueError("No subject --subjects lists has a visit in the BIDS root")
        chosen = [v for v in visits if v["code"] in listed]
    else:
        chosen = visits
    return {"visits": [v for v in chosen if v["data"]], "empty": sum(not v["data"] for v in chosen),
            "subjects": subjects, "exported": sorted({v["code"] for v in chosen if v["data"]}),
            "listed_missing": listed_missing}


def _n(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def sidecar(data, target):
    """The export's sidecar: nifti.TECH_FIELDS (through clean_metadata's type checks) and select's additions. target
    maps an IntendedFor URI to the new one, or gives None for a file that isn't exported. Returns (sidecar, keys
    dropped, IntendedFor targets not exported)."""
    out = nifti.clean_metadata(data)
    for key in ("Units", "ContrastBolusIngredient"):
        if isinstance(data.get(key), str):
            out[key] = data[key]
    missing = 0
    if "IntendedFor" in data:
        uris = data["IntendedFor"] if isinstance(data["IntendedFor"], list) else [data["IntendedFor"]]
        mapped = [target(u) if isinstance(u, str) else None for u in uris]
        missing = sum(m is None for m in mapped)
        out["IntendedFor"] = [m for m in mapped if m is not None]
    return dict(sorted(out.items())), len(set(data) - set(out)), missing
