"""What export reads (0.18.0): a BIDS root made by select --bids --publish.

A visit is a sub-<code>/ses-<date> folder with a complete select receipt (kind select, layout bids, its own subject and
session, and the SHA-256 of its manifest, .selection.json). The manifest lists each data file with its role and export
status (standard or conventional), its sidecar and, for dwi, its .bval and .bvec; the inventory gives each file's size
and SHA-256.

Only the current selection is read (0.25.0): select never moves or deletes a visit folder, so a root can hold visits the
last select run no longer selected. Its three reports prove which are current (current_selection): selection_run.json
must record a finished select --bids --publish without --session, with the SHA-256 of the selection.csv and the
not_current.csv beside it, and as many visits published or found unchanged as the root holds. A folder outside that set
is left out, counted on the console, and listed with its reason in the private report's not_current.csv. Nothing else in
the root is read: not its tables, README, dataset_description.json or code/, and no other hidden file. So nothing a
person added to the root reaches an export.

The sidecars are small: they are read and checked against the inventory here, once, for the scanner columns and the
IntendedFor targets. The images and the gradient files are checked while they are copied (export.copy_visit).

Burned-in text (0.32.0): a screenshot, a secondary capture or a scanned document can show a name or a date in its
pixels, which no header cleaning or defacing removes. Since exporter revision 3 select leaves every volume marked as
one out of the root (burned_in.py; its manifest lists it as omitted, burned_in_text, with why it was marked), and
since revision 4 (0.33.2) a workstation's capture stored as an MR image too. Since revision 5 (0.33.3) the manifest
also names the signs of a capture that an image in the root has: too little to leave it out, so it is exported, and
someone has to look at it; revision 6 (0.33.4) knows more of them. A root or a visit of an earlier revision was not
checked, or not for all of these, so it is refused (check_marker, read_root): select --bids --publish makes it again.
Each visit gives the marked volumes its manifest lists and each image's signs, for the private report's burned_in.csv,
and how its sessions were checked.
"""

from __future__ import annotations

from collections import Counter
import csv
from datetime import date
import hashlib
import io
import json
import math
from pathlib import Path
import re

from .. import burned_in, fsutil, nifti, receipts
from ..selection import bids
from ..selection.command import NOT_CURRENT, RUN_RECORD, fmt, load_subjects
from ..summarize import measure

AGAIN = ": run select --bids --publish again, without --session"
UNSCREENED = ("leave out every screenshot, secondary capture and scanned document and name the other images to look at "
              "(they can hold burned-in text)")
# The first exporter revision whose roots hold no volume that burned_in.py marks now: a screenshot, a secondary capture,
# a scanned document or a capture stored as an MR image; and whose manifests name the signs of the images to look at.
SCREENED_REVISION = 6
DATE = re.compile(r"([0-9]{4})([0-9]{2})([0-9]{2})")
PATH = re.compile(r"(anat|dwi|fmap)/[A-Za-z0-9_.-]+\.nii\.gz")
# What select adds to a converted sidecar (bids.plan_visit): a phase image's Units, a field map's IntendedFor and a
# post-contrast T1w's ContrastBolusIngredient. A sidecar keeps these and nifti.TECH_FIELDS, nothing else.
ADDED = ("Units", "IntendedFor", "ContrastBolusIngredient")
SCANNER = (("scanner_manufacturer", "Manufacturer"), ("scanner_model", "ManufacturersModelName"),
           ("field_strength", "MagneticFieldStrength"))
MIXED = "mixed"  # a scanner column whose values differ among a visit's scanners


# ---- what a public sidecar's values may be (0.25.0) ----------------------------------------------------------------

def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _number(low, high):
    return lambda value: _is_number(value) and low <= value <= high


def _whole(low, high):
    return lambda value: _is_number(value) and value == int(value) and low <= value <= high


def _numbers(count, low, high):
    return lambda value: isinstance(value, list) and len(value) == count and all(map(_number(low, high), value))


def _one_of(*values):
    return lambda value: isinstance(value, str) and value in values


def _text(pattern):
    found = re.compile(pattern)
    return lambda value: isinstance(value, str) and found.fullmatch(value) is not None


def _codes(*codes):
    """DICOM code strings, as dcm2niix joins them (GR_IR), as DICOM does (GR\\IR), or as a list."""
    def check(value):
        parts = re.split(r"[_\\]", value) if isinstance(value, str) else value
        return isinstance(parts, list) and 0 < len(parts) <= len(codes) and all(
            isinstance(p, str) and p in codes for p in parts)
    return check


def _image_type(value):
    token = _text(r"[A-Z0-9][A-Z0-9_+.-]{0,23}( [A-Z0-9_+.-]{1,12}){0,2}")
    return isinstance(value, list) and 0 < len(value) <= 24 and all(map(token, value))


def _manufacturer(value):
    return isinstance(value, str) and " ".join(value.replace("_", " ").split()).lower() in MANUFACTURERS


# The scanner makers as dcm2niix and DICOM write them, in lower case.
MANUFACTURERS = frozenset((
    "ge", "ge medical systems", "ge healthcare", "siemens", "siemens healthineers", "siemens healthcare",
    "siemens healthcare gmbh", "philips", "philips medical systems", "philips healthcare", "canon",
    "canon medical systems", "canon mec", "toshiba", "toshiba mec", "toshiba medical systems", "hitachi",
    "hitachi medical corporation", "fujifilm", "fujifilm healthcare", "uih", "united imaging",
    "united imaging healthcare", "bruker", "bruker biospin", "bruker biospin mri gmbh", "hyperfine", "mediso",
    "mr solutions", "mrsolutions", "time medical systems", "esaote"))
# A model is made of the words of the makers' product names, split at spaces, _, - and /, and of type numbers (MR750w,
# 3T, 1.5T, 790): SIGNA Premier, Skyra_fit, Ingenia Elition X. Any other word, so any free text, drops the value.
MODEL_WORDS = frozenset("""
    magnetom signa discovery optima brivo genesis excite hdxt hdx hde hdi lx premier architect artist hero voyager
    pioneer explorer creator victor prime uhp champion pet mr petmr
    skyra prisma trio triotim verio vida aera avanto espree symphony symphonytim sonata allegra biograph mmr terra sola
    lumina altea amira cima essenza spectra free max star flow viato mosaic connectom harmony concerto fit tim
    investigational device plus
    achieva ingenia intera gyroscan panorama multiva prodiva evolution elition ambition dstream cx x xt xr tx quasar
    dual
    vantage titan galan orian elan fortian excelart echelon oasis airis smart oval synergy umr omega jupiter swoop
    biospec pharmascan nanoscan ultima""".split())
TYPE_NUMBER = re.compile(r"[a-z]{0,2}[0-9]{1,3}(\.[0-9])?[a-z]{0,2}")


def _model(value):
    words = re.split(r"[ _/-]+", value.strip().lower().replace("terra.x", "terra x")) if isinstance(value, str) else []
    return 0 < len(words) <= 5 and any(w in MODEL_WORDS for w in words) and all(
        w in MODEL_WORDS or TYPE_NUMBER.fullmatch(w) for w in words)


# Every key a sidecar keeps has one rule in public mode: its type, and for text a list of values or a short pattern. A
# value that breaks its rule is dropped and counted, never copied: a key on the allowlist says nothing about what a
# site or a converter wrote in it. The numbers' bounds are wide; a date (20160415) is outside every one.
PUBLIC_VALUES = {
    "Modality": _one_of("MR"), "Manufacturer": _manufacturer, "ManufacturersModelName": _model,
    "MagneticFieldStrength": _number(0.01, 25), "SeriesNumber": _whole(0, 99_999), "EchoNumber": _whole(0, 999),
    "EchoTime": _number(0, 10), "RepetitionTime": _number(0, 100), "InversionTime": _number(0, 100),
    "FlipAngle": _number(0, 360), "ImageType": _image_type, "ImageOrientationPatientDICOM": _numbers(6, -1.01, 1.01),
    "PixelSpacing": _numbers(2, 0, 100), "SliceThickness": _number(0, 500), "SpacingBetweenSlices": _number(-500, 500),
    "MRAcquisitionType": _one_of("1D", "2D", "3D"), "ScanningSequence": _codes("SE", "IR", "GR", "EP", "RM"),
    "SequenceVariant": _codes("SK", "MTC", "SS", "TRSS", "SP", "MP", "OSP", "TOF", "NONE"),
    "PhaseEncodingDirection": _one_of("i", "j", "k", "i-", "j-", "k-"), "TotalReadoutTime": _number(0, 10),
    "EffectiveEchoSpacing": _number(0, 1), "DiffusionBValue": _number(0, 100_000),
    "ConversionSoftware": _one_of("dcm2niix"),
    "ConversionSoftwareVersion": _text(r"v[0-9]{1,2}\.[0-9]{1,2}\.[0-9]{8}[a-z]{0,2}"),
    "Units": _one_of("arbitrary", "rad", "Hz", "rad/s", "T", "ppm"),
    "ContrastBolusIngredient": _text(r"[A-Z0-9]{1,24}( DIOXIDE)?")}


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
    if revision < SCREENED_REVISION:
        raise ValueError(f"{root} was made by a select older than 0.33.4, which did not {UNSCREENED}{AGAIN}")
    return marker


def marked_volumes(manifest):
    """[(the converted file, its reasons)] of the volumes a visit's manifest lists as left out for burned-in text."""
    found = []
    for item in manifest.get("omitted") or ():
        if isinstance(item, dict) and item.get("reason") == burned_in.OMITTED:
            reasons = item.get("burned_in") if isinstance(item.get("burned_in"), list) else []
            found.append((str(item.get("source") or ""), burned_in.words(map(str, reasons))))
    return sorted(found)


def _signs(value):
    """The signs of a capture a manifest names for an image, as burned_in.csv writes them; "" for none."""
    return ";".join(map(str, value)) if isinstance(value, list) else ""


def _clean_text(value):
    return " ".join(str(value).split())


def scanner_cells(sidecars, public=False):
    """The sessions table's scanner columns from a visit's sidecars (0.25.0): the manufacturer, model and field strength
    its files give together, n/a for one none gives. A file that only lacks a value another file has, and agrees
    with it otherwise, is the same scanner. With more than one scanner, each column that differs among them is
    mixed: no row shows a pair no file had. In public mode a value outside its rule (PUBLIC_VALUES) counts as
    missing."""
    scanners = []
    for data in sidecars:
        found = []
        for _, key in SCANNER:
            value = data.get(key)
            if public and not PUBLIC_VALUES[key](value):
                value = None
            if _is_number(value):
                found.append(fmt(float(value)))
            else:
                found.append(_clean_text(value) or None if isinstance(value, str) else None)
        if tuple(found) not in scanners:
            scanners.append(tuple(found))

    def within(a, b):
        return a != b and all(x is None or x == y for x, y in zip(a, b))
    scanners = [a for a in scanners if not any(within(a, b) for b in scanners)]
    columns = [set(values) for values in zip(*scanners)] or [{None}] * len(SCANNER)
    return {column: MIXED if len(values) > 1 else next(iter(values)) or "n/a"
            for (column, _), values in zip(SCANNER, columns)}


def _visit(folder, code, label, problems, log, public):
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
    revision = manifest.get("exporter_revision")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < SCREENED_REVISION \
            or manifest.get("burned_in_check") not in (bids.CHECKED_BY_TAG, bids.CHECKED_BY_CLASS):
        problems["unscreened"] += 1
        log(f"Published before select left out scans that may hold burned-in text: {folder}")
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
                     "converted": str(f.get("source") or ""), "signs": _signs(f.get("capture_signs")),
                     "hashes": {m: listed[m][1] for m in members}})
    return {"code": code, "session": label, "day": day, "folder": folder, "data": data,
            "scanner": scanner_cells(sidecars, public), "burned_in": marked_volumes(manifest),
            "tag_read": manifest["burned_in_check"] == bids.CHECKED_BY_TAG}


def _report(root, name, expected=None):
    """A report select wrote in the root, whole; checked against the SHA-256 its run record holds."""
    try:
        raw = fsutil.retry_locked((root / name).read_bytes)
    except FileNotFoundError:
        raise ValueError(f"the BIDS root's {name} is missing" + AGAIN) from None
    except OSError as e:
        raise ValueError(f"the BIDS root's {name} can't be read ({e.strerror or type(e).__name__})" + AGAIN) from None
    if expected is not None and hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"the BIDS root's {name} is not the one its last select run wrote" + AGAIN)
    return raw


def current_selection(root):
    """The current selection as the last select run left it: {"visits": every (subject, session) of selection.csv,
    "not_current": {(subject, session): (reason, detail)} of the folders select listed as not current, "published": how
    many visits that run published or found unchanged}. Refuses when the reports don't prove it."""
    raw = _report(root, RUN_RECORD)
    try:
        record = json.loads(raw)
        if record["kind"] != "select_run" or record["layout"] != "bids":
            raise ValueError
        complete, publish, sessions = record["complete"], record["publish"], record["scope"]["sessions"]
        listed, selection = record["not_current"], record["selection_csv"]["sha256"]
        published = record["counts"]["published"] + record["counts"]["unchanged"]
        if not isinstance(selection, str) or listed is not None and not isinstance(listed["sha256"], str):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise ValueError(f"the BIDS root's {RUN_RECORD} can't be read" + AGAIN) from None
    if not publish:
        raise ValueError("the last select run on the BIDS root did not publish, so what is current isn't known" + AGAIN)
    if sessions is not None:
        raise ValueError("the last select run on the BIDS root was limited by --session, so what is current isn't "
                         "known" + AGAIN)
    if complete is not True:
        raise ValueError("the last select run on the BIDS root was stopped before its end" + AGAIN)
    if listed is None:
        raise ValueError(f"the last select run on the BIDS root lists no {NOT_CURRENT} (0.21.0 or later writes it)"
                         + AGAIN)
    try:
        rows = {name: list(csv.DictReader(io.StringIO(_report(root, name, digest).decode("utf-8-sig"), newline="")))
                for name, digest in (("selection.csv", selection), (NOT_CURRENT, listed["sha256"]))}
        return {"visits": {(r["subject_id"], r["session"]) for r in rows["selection.csv"]},
                "not_current": {(r["subject_id"], r["session"]): (r["reason"], r["detail"])
                                for r in rows[NOT_CURRENT]}, "published": published}
    except (UnicodeDecodeError, KeyError, csv.Error):
        raise ValueError("the BIDS root's selection reports can't be read" + AGAIN) from None


def listed_codes(listed, codes):
    """(the root's study codes --subjects lists, how many listed IDs match none). An ID matches a code as text, else as
    an equal number, as the other inputs' IDs do (measure.matches); one that matches two codes as a number refuses."""
    found, out, missing, many = measure.index(codes), set(), 0, 0
    for cell in listed:
        matched = {cell} if cell in codes else measure.matches(cell, found)
        many += len(matched) > 1
        missing += not matched
        out |= matched
    if many:
        raise ValueError(f"{_n(many, 'subject ID')} in the --subjects file "
                         f"{'matches' if many == 1 else 'each match'} more than one subject of the BIDS root as a "
                         "number: write the codes as the root has them")
    return out, missing


def read_root(cfg, log):
    """The root's current visits, checked (refusal 4 of the plan, after check_marker), and the subjects (refusal 5).

    Returns {"visits": the visits of exported subjects with a data file, "empty": visits with none (not exported),
    "codes": every study code with a folder in the root, current or not, "exported": the codes exported,
    "listed_missing": subjects --subjects lists that have no current visit, "not_current": the rows of the private
    report's not_current.csv, "burned_in": the rows of its burned_in.csv (0.32.0: each volume of an exported
    subject's visits that select left out as a screenshot, secondary capture or scanned document), "untagged": how
    many of those visits hold a session whose BurnedInAnnotation tag prepare did not read}."""
    root = cfg.bids_root
    current = current_selection(root)
    problems = Counter()
    visits, not_current, codes, held = [], [], set(), 0
    for folder in sorted(p for p in root.glob("sub-*/ses-*") if p.is_dir()):
        key = folder.parent.name[4:], folder.name[4:]
        codes.add(key[0])
        if key in current["not_current"] or key not in current["visits"]:
            reason, detail = current["not_current"].get(key, ("not_in_selection", ""))
            not_current.append({"source": f"sub-{key[0]}/ses-{key[1]}", "reason": reason, "detail": detail})
            log(f"Not in the current selection: {folder} ({reason})")
            continue
        held += 1
        visit = _visit(folder, *key, problems, log, cfg.mode == "public")
        if visit is not None:
            visits.append(visit)
    if held != current["published"]:
        raise ValueError(f"the last select run on the BIDS root published {_n(current['published'], 'visit')}, and the "
                         f"root holds {held}" + AGAIN)
    if not visits and not problems:
        raise ValueError(f"{root} holds no visit of the current selection")
    if problems["incomplete"]:
        raise ValueError(f"{_n(problems['incomplete'], 'ses- folder')} of the BIDS root "
                         f"{'lacks' if problems['incomplete'] == 1 else 'lack'} a complete select receipt: run "
                         "select --bids --publish again, or remove what isn't select's")
    if problems["unscreened"]:
        raise ValueError(f"{_n(problems['unscreened'], 'visit')} of the BIDS root "
                         f"{'was' if problems['unscreened'] == 1 else 'were'} published by a select older than "
                         "0.33.4, which did not " + UNSCREENED + AGAIN)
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
    listed_missing = 0
    if cfg.subjects is not None:
        try:
            listed = load_subjects(cfg.subjects, cfg.subject_column)
        except OSError as e:
            raise ValueError(f"--subjects: the file can't be read ({e.strerror or type(e).__name__})") from None
        wanted, listed_missing = listed_codes(listed, codes)
        chosen = [v for v in visits if v["code"] in wanted]
        listed_missing += len(wanted - {v["code"] for v in chosen})
        if not chosen:
            raise ValueError("No subject --subjects lists has a visit in the BIDS root's current selection")
    else:
        chosen = visits
    return {"visits": [v for v in chosen if v["data"]], "empty": sum(not v["data"] for v in chosen),
            "codes": codes, "exported": sorted({v["code"] for v in chosen if v["data"]}),
            "listed_missing": listed_missing, "not_current": not_current,
            "burned_in": [{"visit": f"sub-{v['code']}/ses-{v['session']}", "source": source, "reasons": reasons,
                           "outcome": "left_out", "export": ""}
                          for v in chosen for source, reasons in v["burned_in"]],
            "untagged": sum(not v["tag_read"] for v in chosen)}


def _n(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def sidecar(data, target, public=False):
    """The export's sidecar: nifti.TECH_FIELDS (through clean_metadata's type checks) and select's additions. target
    maps an IntendedFor URI to the new one, or gives None for a file that isn't exported. In public mode a value that
    breaks its key's rule (PUBLIC_VALUES) is dropped. Returns (sidecar, keys dropped, IntendedFor targets not exported,
    the keys dropped for their value)."""
    out = nifti.clean_metadata(data)
    for key in ("Units", "ContrastBolusIngredient"):
        if isinstance(data.get(key), str):
            out[key] = data[key]
    broken = sorted(key for key in out if not PUBLIC_VALUES[key](out[key])) if public else []
    for key in broken:
        del out[key]
    missing = 0
    if "IntendedFor" in data:
        uris = data["IntendedFor"] if isinstance(data["IntendedFor"], list) else [data["IntendedFor"]]
        mapped = [target(u) if isinstance(u, str) else None for u in uris]
        missing = sum(m is None for m in mapped)
        out["IntendedFor"] = [m for m in mapped if m is not None]
    return dict(sorted(out.items())), len(set(data) - set(out)), missing, broken
