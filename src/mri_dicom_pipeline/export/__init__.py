"""The export command (0.18.0): a copy of a BIDS root made by select --bids --publish, to give away.

Two modes (the owner's decisions, 2026-12-13):
- dua: for a collaborator under a data use agreement, a HIPAA limited data set. The study codes stay, or with
  --renumber become new labels; the sessions files give each visit's real date; --deface defaces every scan.
- public: HIPAA Safe Harbor de-identification. New labels always, no date anywhere (days since the first visit only),
  ages of 90 or more written as 90, and every scan defaced.

The steps (run): every refusal first, while nothing is written (make_plan: the BIDS root and its current selection,
--subjects, the key, --withhold, --demographics, --measure and, when defacing, each visit's grid groups and the scans
left out before defacing, deface.plan); then a private report folder, REPORT_ROOT/export/<date_time>/
(fsutil.new_folder), which is kept whatever the outcome; then the export itself, built as <parent>/.building_<name>
(fsutil.building): each visit defaced (deface.run_visit, with fsl.FslTools) and copied by --workers threads, its QC
page drawn (qc.page), the tables written new, the leak check (leaks.check), the manifest, the rename, and the key last
(0.25.0). A defaced export is renamed to .awaiting_qc_<name> instead, and only --approve releases it and writes the
key (release). An export with no scan left releases nothing. A stop, an error or a leak removes the unfinished folder
and leaves the key unchanged. The defacing work folders, which hold faces, are removed after each visit and at the end
of the run whatever happens. The report, the key and the unfinished or waiting folder are for their owner only.

What reaches the export: NIfTI files whose header text is cleared and extensions dropped, in a gzip stream with no
name and an mtime of 0 (nifti.write_clean); an undefaced copy is checked to hold its source's image (same_image), a
defaced one to differ from it only by a stored 0 under the face mask (deface.check_copy). Sidecars with technical
fields only (source.sidecar); .bval and .bvec unchanged; and tables written new (tables). No hidden file, no table,
README, code/ or report of the root. The console prints counts and the two folders only. The private report holds
study codes and dates, as Reports/ does: export.log, options.json (with the defacing tools' versions and checks, and
the seconds of each phase), files.csv (each file's source and export path), manifest.csv (each file released, or
waiting for its approval, with its size and SHA-256), not_current.csv (each visit folder of the root that is not in its
current selection, with the reason), burned_in.csv (0.32.0: each scan select left out of the root as a screenshot,
secondary capture or scanned document, with why it was marked, and since 0.33.3 each exported scan with a sign of one,
to be looked at; source.py), omitted.csv (each scan left out, with its reason), defacing.csv (each scan defacing tried,
named as files.csv names it: its group, method, head voxels, % removed, displacement, seconds, outcome, first failed
try, and the worst volume by its own facts, deface.check_file), release.json and approval.json (a defaced export's
approval, release), qc/ (a page per visit) and, after a failed leak check, leaks.csv.

0.27.0: a defaced build ends with its QC at its full size (sheets.py): the flagged sessions, each with its full page
(qc/flagged.csv, qc/flagged/), and every other session on a contact sheet (qc/sheets/, qc/sheets.csv); --approve
releases it only once every sheet and flagged page has an approving decision (decisions.py). --name is optional: the
default is 'MRI <modalities>, collaborator release <N>' or 'MRI <modalities>, public release <N>' (default_name),
recorded in export.log and options.json and read by the leak check as every field is. The key may be read by its
folder's group (release.py).

0.32.0: no scan that may hold burned-in text is exported. select leaves screenshots, secondary captures and scanned
documents out of the BIDS root, and since 0.33.2 a workstation's captures that are stored as MR images (exporter
revision 4); a root or a visit published before that is refused (refusal 4, source.check_marker and source.read_root).
The console counts what select left out, and the visits whose BurnedInAnnotation tag was not read. 0.33.3: a scan with a
sign of a capture that is no proof of one (burned_in.SIGNS) is exported, counted on the console and listed in
burned_in.csv with its name in the export, so that someone looks at it before the copy is shared.
"""

from __future__ import annotations

from collections import Counter
import concurrent.futures as futures
import hashlib
import json
import logging
import os
from pathlib import Path
import platform
import re
import signal
from statistics import median
import sys
import threading
import time
import uuid

from .. import __version__, burned_in, fsutil, nifti, reports
from ..selection import rules
from ..selection.command import fmt
from . import deface, labels as labelling, leaks, qc, release, sheets, source, tables
from .deface import Stopped
from .release import key_lock, key_lock_path  # noqa: F401  (runner.main takes the key's lock)

LOGGER = logging.getLogger("mri_dicom_pipeline.export")
FILE_FIELDS = ["source", "export", "kind", "defaced", "sha256", "source_sha256"]
OMITTED_FIELDS = ["source", "export", "reason", "source_sha256"]
NOT_CURRENT_FIELDS = ["source", "reason", "detail"]
# reasons: why the scan was marked, or for outcome look_at its signs; export: its name in the export, as in files.csv.
BURNED_IN_FIELDS = ["visit", "source", "reasons", "outcome", "export"]
LEAK_FIELDS = ["file", "check", "count"]
DEFACING_FIELDS = ["export", "suffix", "group", "method", "image", "head_voxels", "removed_percent",
                   "displacement_mm", "no_face_in_view", "seconds", "outcome", "first_try", *deface.OWN_FIELDS]


class LeakFound(Exception):
    """The leak check found something: the unfinished export is removed and the run exits 1."""


class NothingReleased(Exception):
    """Every scan was left out: an export of tables only is no release, and the run exits 1."""


def check_defacing(cfg):
    """Refusal 3: with --deface, and in public mode, everything defacing needs (deface.missing), before anything is
    read or locked; a dry run runs it too, so a dry run on a node without FSL says so."""
    if cfg.defacing:
        lacking = deface.missing()
        if lacking:
            raise ValueError(f"{'--mode public' if cfg.mode == 'public' else '--deface'}: {lacking}")


def check_marker(cfg):
    """The root's marker, before select's lock is taken on it (runner.main)."""
    source.check_marker(cfg.bids_root)


def _n(n, word, words=None):
    return f"{n:,} {word if n == 1 else words or word + 's'}"


# ---- the plan: every refusal, nothing written ---------------------------------------------------------------------

def make_plan(cfg, log):
    """Everything the export will write, from its inputs; every refusal is raised here, before anything is written."""
    source.check_marker(cfg.bids_root)
    release.check_private(cfg.key, cfg.export_reports)
    warning = release.key_folder_warning(cfg.key)
    if cfg.key is not None:
        release.check_waiting(cfg.key)
    withheld = release.withheld(cfg) if cfg.withhold is not None else {}
    root = source.read_root(cfg, log)
    visits, exported = root["visits"], root["exported"]
    key = labelling.read_key(cfg.key, root["codes"]) if cfg.renumbered else None
    names, key_rows, label_counts = labelling.assign(exported, key, root["codes"])
    numbers = labelling.sessions(visits)
    people = tables.read_demographics(cfg, root["codes"], exported) if cfg.demographics is not None else None
    tests = tables.read_measure(cfg, root["codes"], exported) if cfg.measure is not None else None
    ages, age_counts = tables.ages(people, visits, cfg.mode == "public",
                                    tests["tests"] if tests is not None else None) if people is not None else ({}, {})
    withheld = _still_there(withheld, visits)
    firsts = {}
    for v in visits:
        firsts[v["code"]] = min(firsts.get(v["code"], v["day"]), v["day"])
    plan = {"root": root, "visits": [], "names": names, "key_rows": key_rows, "label_counts": label_counts,
            "people": people, "tests": tests, "age_counts": age_counts, "firsts": firsts, "omitted": [],
            "sessions": {}, "values_dropped": Counter(), "warnings": [warning] if warning else [],
            "release_number": release.releases(cfg.export_reports, cfg.mode) + 1}
    for v in visits:
        label, number = names[v["code"]], numbers[(v["code"], v["session"])]
        planned = _plan_visit(v, label, number, plan["omitted"], cfg.mode == "public")
        plan["values_dropped"].update(planned["values_dropped"])
        planned["left_before"] = _withhold(planned, withheld, plan["omitted"])
        if cfg.defacing:
            planned["groups"], left = deface.plan(planned)
            planned["left_before"] += _omit(planned, left, plan["omitted"])
        plan["visits"].append(planned)
        plan["sessions"].setdefault(v["code"], []).append({
            "session_id": f"ses-{number}", "days_since_first_visit": v["day"] - firsts[v["code"]],
            "visit_date": tables.iso(v["day"]), "age": ages.get((v["code"], v["session"]), "n/a"), **v["scanner"]})
    plan["look_at"] = [{"visit": f"sub-{planned['visit']['code']}/ses-{planned['visit']['session']}",
                        "source": f["data"]["converted"], "reasons": f["data"]["signs"], "outcome": "look_at",
                        "export": planned["folder"] + f["export"]}
                       for planned in plan["visits"] for f in planned["files"] if f["data"]["signs"]]
    return plan


def modalities(plan):
    """The modalities of the scans the plan exports, in the package's order: 'T1 and FLAIR', 'T1, FLAIR, DWI and
    SWI'."""
    roles = {f["data"]["role"] for planned in plan["visits"] for f in planned["files"]} - {""}
    ordered = [r for r in rules.REPORT_ROLES if r in roles] + sorted(roles - set(rules.REPORT_ROLES))
    return deface._and(ordered) if ordered else "scans"


def default_name(cfg, plan):
    """The dataset's Name without --name (0.27.0): 'MRI T1 and FLAIR, public release 1'. N is one more than the
    releases of the mode this report root records (release.releases)."""
    kind = "public" if cfg.mode == "public" else "collaborator"
    return f"MRI {modalities(plan)}, {kind} release {plan['release_number']}"


def _source(v, d):
    return f"sub-{v['code']}/ses-{v['session']}/{d['path']}"


def _still_there(withheld, visits):
    """The scans to leave out, by their names in the root now, from release.withheld's {source: SHA-256 or None}.

    select can give a rejected scan another name (a second scan of its kind adds run-1) or its visit another date, so
    since 0.29.1 a scan is found by its content: on its date first, else at the subject's other visits. Its old name
    counts when its date holds no such content (the scan was converted again), unless the visit has another scan of
    its kind that is exported, which could be the rejected one now (0.29.5); an echo or a part of the same scan goes
    with it (deface.cascade). A listed scan of an exported subject that is found in
    neither way could be there under a name nobody listed, so it refuses the export; so does one whose visit is still
    there while only a copy at another visit has its content."""
    def kind(source):
        return source.rsplit("/", 1)[0], source.rsplit("_", 1)[-1]

    def exported_too(source):
        return any(kind(s) == kind(source) and deface.set_key(s) != deface.set_key(source) for s in here - left)
    here, contents, days = set(), {}, set()
    for v in visits:
        days.add((v["code"], v["session"][:8]))
        for d in v["data"]:
            here.add(_source(v, d))
            contents.setdefault((v["code"], d["hashes"][d["path"]]), []).append((v["session"][:8], _source(v, d)))
    codes = {code for code, _ in days}
    left, by_name, lost = set(), [], 0
    for source, sha in withheld.items():
        code, day = re.match(r"sub-([^/]+)/ses-([^/]{8})", source).groups()
        same = contents.get((code, sha), [])
        found = {s for d, s in same if d == day}
        if not found:
            found = {s for _, s in same} | ({source} & here)
            if source in here:
                by_name.append(source)
            else:
                lost += code in codes and (not found or (code, day) in days)
        left |= found
    lost += sum(map(exported_too, by_name))
    if lost:
        raise ValueError(f"{_n(lost, 'scan')} of the --withhold file {'was' if lost == 1 else 'were'} not found in the "
                         "BIDS root, by content or by name, and could be there under another name (converted again and "
                         "renamed, so that another scan may have its name now, or rejected in a run before 0.29.1, "
                         "which did not record the content). Take the name out of the --withhold file (or, when that "
                         "run itself withheld the scan, build without "
                         "--withhold), look for the scan at QC, and list it by its name in the new run")
    return left


def _withhold(planned, withheld, omitted):
    """Leaves out the scans the owner rejected at QC, and what goes with each (deface.cascade)."""
    v = planned["visit"]
    left = {f["export"]: "withheld_at_qc" for f in planned["files"]
            if _source(v, f["data"]) in withheld}
    if left:
        deface.cascade(planned, left)
    return _omit(planned, left, omitted)


def _plan_visit(v, label, number, omitted, public=False):
    """One visit's files under their new names, and its sidecars as the export writes them."""
    old_prefix, new_prefix = f"sub-{v['code']}/ses-{v['session']}/", f"sub-{label}/ses-{number}/"
    new_name = f"sub-{label}_ses-{number}"
    renamed = {d["path"]: f"{d['datatype']}/{new_name}{d['rest']}" for d in v["data"]}

    def target(uri):
        old = f"bids::{old_prefix}"
        return f"bids::{new_prefix}{renamed[uri[len(old):]]}" if uri.startswith(old) and uri[len(old):] in renamed \
            else None

    files, dropped, values_dropped = [], 0, Counter()
    for d in v["data"]:
        new = renamed[d["path"]]
        sidecar, lost, missing, broken = source.sidecar(d["sidecar"], target, public)
        if missing:
            omitted.append({"source": f"sub-{v['code']}/ses-{v['session']}/{d['path']}", "export": new_prefix + new,
                            "reason": "target_not_exported", "source_sha256": d["hashes"][d["path"]]})
            continue
        dropped += lost
        values_dropped.update(broken)
        files.append({"data": d, "export": new, "sidecar": sidecar,
                      "companions": [(c, new[:-7] + c[len(d["path"]) - 7:]) for c in d["companions"]]})
    return {"visit": v, "folder": new_prefix, "prefix": new_name, "files": files, "dropped_keys": dropped,
            "values_dropped": values_dropped}


def _omit(planned, left, omitted):
    """Moves the files left (export name: reason) from a planned visit's files to omitted; returns the rows added."""
    v = planned["visit"]
    added = [{"source": f"sub-{v['code']}/ses-{v['session']}/{f['data']['path']}",
              "export": planned["folder"] + f["export"], "reason": left[f["export"]],
              "source_sha256": f["data"]["hashes"][f["data"]["path"]]}
             for f in planned["files"] if f["export"] in left]
    omitted += added
    planned["files"] = [f for f in planned["files"] if f["export"] not in left]
    return added


# ---- writing -----------------------------------------------------------------------------------------------------

def copy_visit(planned, building, stop, defacing=None):
    """Write one visit's files into the building folder, defaced when defacing is given ({"tools", "work": the
    folder for work folders, "qc": the QC sheet's folder or None}). Returns {"rows": files.csv's rows, "omitted": the
    scans left out while defacing, "defacing": defacing.csv's rows, "qc": pages drawn, "qc_failed": pages that could
    not be drawn}. Stops between files at a stop or another worker's failure."""
    v, folder = planned["visit"], building / planned["folder"]
    origin = f"sub-{v['code']}/ses-{v['session']}/"
    out = {"rows": [], "omitted": [], "defacing": [], "qc": 0, "qc_failed": 0}
    done, work = None, None
    try:
        if defacing is not None:
            if stop.is_set():
                raise Stopped
            work = defacing["work"] / uuid.uuid4().hex[:12]
            work.mkdir(parents=True)
            done, left, out["defacing"] = deface.run_visit(planned, planned["groups"], defacing["tools"], work, stop)
            _omit(planned, left, out["omitted"])
        by_name = {r["export"]: r for r in out["defacing"]}
        for f in planned["files"]:
            if stop.is_set():
                raise Stopped
            d = f["data"]
            destination = folder / f["export"]
            destination.parent.mkdir(parents=True, exist_ok=True)
            started = time.monotonic()
            if done is not None:
                keep = done[f["export"]]["keep"]
                result = nifti.write_clean(v["folder"] / d["path"], destination, d["hashes"][d["path"]],
                                           volume=deface.masker(keep, f["endian"], f["datatype"]))
                deface.check_copy(v["folder"] / d["path"], destination, keep)
                row = by_name[planned["folder"] + f["export"]]
                row["seconds"] = round(row["seconds"] + time.monotonic() - started, 2)
            else:
                result = nifti.write_clean(v["folder"] / d["path"], destination, d["hashes"][d["path"]])
                if not nifti.same_image(result["signature"], nifti.image_signature(destination)):
                    raise ValueError("an exported image differs from its source")
            out["rows"].append({"source": origin + d["path"], "export": planned["folder"] + f["export"],
                                "kind": "data", "defaced": done is not None, "sha256": result["sha256"],
                                "source_sha256": d["hashes"][d["path"]]})
            sidecar = (json.dumps(f["sidecar"], sort_keys=True, indent=1, ensure_ascii=True, allow_nan=False) + "\n")
            out["rows"].append(_write(folder, f["export"][:-7] + ".json", sidecar.encode("utf-8"),
                                      origin + d["path"][:-7] + ".json", planned["folder"], "sidecar"))
            for old, new in f["companions"]:
                raw = fsutil.retry_locked((v["folder"] / old).read_bytes)
                if _sha256(raw) != d["hashes"][old]:
                    raise nifti.SourceChanged("the file differs from its inventory")
                out["rows"].append(_write(folder, new, raw, origin + old, planned["folder"], old.rsplit(".", 1)[1]))
                nifti.check_companion(folder / new)
        left_out = planned.get("left_before", []) + out["omitted"]
        if defacing is not None and defacing["qc"] is not None and (done or left_out):
            out["qc"], out["qc_failed"] = _qc_page(planned, done, left_out, defacing["qc"])
    finally:
        if work is not None:
            fsutil.remove_tree(work, defacing["work"])
    return out


def _qc_page(planned, done, omitted, folder):
    """(1, 0) when the visit's QC page is drawn; (0, 1) when it can't be: the defacing is checked anyway, so a QC
    failure is logged and counted, never fatal."""
    v = planned["visit"]
    rows = [{"name": f["export"].split("/")[-1], "source": v["folder"] / f["data"]["path"], **done[f["export"]]}
            for f in planned["files"] if f["export"] in done]
    rows.sort(key=lambda r: (r["group"], r["method"] not in ("template", "template_per_scan"), r["name"]))
    left = [(o["export"].split("/")[-1], o["reason"]) for o in omitted]
    try:
        qc.page(folder / f"{v['code']}_{v['session']}.png", f"sub-{v['code']}  ses-{v['session']}", rows, left)
    except Exception:  # noqa: BLE001  (matplotlib or nibabel on an odd header: the page only)
        LOGGER.exception("QC page not drawn: sub-%s ses-%s", v["code"], v["session"])
        return 0, 1
    return 1, 0


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _write(folder, rel, data, origin, prefix, kind):
    path = folder / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return {"source": origin, "export": prefix + rel, "kind": kind, "defaced": False, "sha256": _sha256(data),
            "source_sha256": ""}


def copy_all(cfg, plan, building, stop, defacing=None):
    """Every visit's files, --workers visits at once; the first failure stops the others. Returns copy_visit's
    results merged, the rows sorted by export path."""
    merged = {"rows": [], "omitted": [], "defacing": [], "qc": 0, "qc_failed": 0}
    with futures.ThreadPoolExecutor(max_workers=cfg.workers) as pool:
        jobs = [pool.submit(copy_visit, planned, building, stop, defacing) for planned in plan["visits"]]
        try:
            for job in futures.as_completed(jobs):
                result = job.result()
                for k in merged:
                    merged[k] += result[k]
        except BaseException:
            stop.halt.set()
            for job in jobs:
                job.cancel()
            raise
    for k in ("rows", "omitted", "defacing"):
        merged[k].sort(key=lambda r: r["export"])
    return merged


class _Stop:
    """The workers' stop: the run's stop signal, or another worker's failure (halt). is_set() and wait(), as
    convert.run_converter needs."""
    def __init__(self, event):
        self.event, self.halt = event, threading.Event()

    def is_set(self):
        return self.event.is_set() or self.halt.is_set()

    def wait(self, timeout):
        deadline = time.monotonic() + timeout
        while not self.is_set():
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            self.event.wait(min(left, 0.05))
        return True


def write_tables(cfg, plan, building, defaced_lines=None):
    """Every table and text file, written new: the paths written, relative to the building folder."""
    written = {}
    mode = cfg.mode
    people, tests = plan["people"], plan["tests"]
    names = plan["names"]
    written["dataset_description.json"] = tables.description(plan["name"], mode)
    written["participants.tsv"] = tables.participants(names, people)
    written["participants.json"] = tables.participants_json(people is not None)
    header = tables.sessions_header(mode, people is not None)
    for code, rows in plan["sessions"].items():
        subject = f"sub-{names[code]}"
        written[f"{subject}/{subject}_sessions.tsv"] = tables.tsv(
            header, [[row[c] for c in header] for row in sorted(rows, key=lambda r: r["session_id"])])
        written[f"{subject}/{subject}_sessions.json"] = tables.sessions_json(mode, people is not None)
    for planned in plan["visits"]:
        standard = [f["export"] for f in planned["files"] if f["data"]["status"] == "standard"]
        if standard:
            written[f"{planned['folder']}{planned['prefix']}_scans.tsv"] = tables.scans(standard)
    exported = [f for planned in plan["visits"] for f in planned["files"]]
    if any("_ce-" in f["export"] and f["export"].endswith("_T1w.nii.gz") for f in exported):
        written["code/bids_filter_precontrast.json"] = tables.filter_file()
    if tests is not None:
        name = cfg.measure_name
        written[f"measures/{name}.tsv"] = tables.measure_long(name, tests["tests"], names, plan["firsts"], mode)
        written[f"measures/{name}.json"] = tables.measure_long_json(name, mode)
        wide, most = tables.phenotype(tests["tests"], names, plan["firsts"], mode)
        written[f"phenotype/{name}.tsv"] = wide
        written[f"phenotype/{name}.json"] = tables.phenotype_json(name, mode, most)
    written["README"] = tables.readme(mode, cfg.renumbered, people, cfg.measure_name if tests is not None else None,
                                      defaced=defaced_lines,
                                      conventional=any(f["data"]["status"] == "conventional" for f in exported))
    written[".bidsignore"] = tables.bidsignore(tests is not None)
    for rel, data in written.items():
        path = building / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return list(written)


def planned_files(plan):
    """The paths the plan says the visits' files have once the copy is done: what the final check expects, whatever
    the copy reports (0.25.0)."""
    return {planned["folder"] + name for planned in plan["visits"] for f in planned["files"]
            for name in (f["export"], f["export"][:-7] + ".json", *(new for _, new in f["companions"]))}


def leak_facts(cfg, plan):
    exported = set(plan["root"]["exported"])
    days = {v["visit"]["day"] for v in plan["visits"]}
    births = {p["birth"] for p in (plan["people"] or {}).values() if p["birth"] is not None}
    if plan["tests"] is not None:
        days |= {day for own in plan["tests"]["tests"].values() for day, _ in own}
    return leaks.facts(cfg.mode, exported if cfg.renumbered else (),
                       {s["session_id"][4:] for rows in plan["sessions"].values() for s in rows}, days | births,
                       births, [cfg.bids_root, cfg.project_root, cfg.reports, cfg.output,
                                fsutil.building_name(cfg.output), fsutil.waiting_name(cfg.output),
                                *([cfg.key] if cfg.key else []), Path.home()],
                       # The default name's release number is no study code; the rest of it is searched as a given one.
                       [cfg.name or re.sub(r" [0-9]+$", "", plan["name"]),
                        cfg.measure_name if plan["tests"] is not None else None])


# ---- the console -------------------------------------------------------------------------------------------------

def console_lines(cfg, plan, written=True):
    """Counts only, and (not in a dry run) the two folders."""
    visits, root = plan["visits"], plan["root"]
    scans = sum(len(p["files"]) for p in visits)
    files = sum(2 + len(f["companions"]) for p in visits for f in p["files"])
    lines = [f"{'Dry run: would export' if not written else 'Export'} ({cfg.mode}): "
             f"{_n(len({p['visit']['code'] for p in visits}), 'subject')}, {_n(len(visits), 'session')}, "
             f"{_n(scans, 'scan')} ({_n(files, 'file')} with their sidecars and gradient files)"]
    if root["listed_missing"]:
        lines.append(f"--subjects: {_n(root['listed_missing'], 'listed subject')} "
                     f"{'has' if root['listed_missing'] == 1 else 'have'} no visit in the BIDS root's current "
                     "selection")
    if root["not_current"]:
        lines.append(f"Not exported: {_n(len(root['not_current']), 'visit folder')} not in the current selection")
    if root["empty"]:
        lines.append(f"Not exported: {_n(root['empty'], 'visit')} with no data file in the BIDS root")
    if root["burned_in"]:  # 0.32.0
        lines.append(f"Not exported: {_n(len(root['burned_in']), 'scan')} that may hold burned-in text (screenshots, "
                     "secondary captures or scanned documents); select left "
                     f"{'it' if len(root['burned_in']) == 1 else 'them'} out of the BIDS root")
    if plan["look_at"]:  # 0.33.3
        one = len(plan["look_at"]) == 1
        lines.append(f"Look at before sharing: {_n(len(plan['look_at']), 'exported scan')} "
                     f"{'has' if one else 'have'} a sign of a screenshot or another capture in "
                     f"{'its header' if one else 'their headers'}, which a real scan can have too"
                     + ("; burned_in.csv in the private report names "
                        f"{'it' if one else 'them'} (outcome look_at)" if written else ""))
    if root["untagged"]:
        lines.append(f"Burned-in text: {_n(root['untagged'], 'visit')} "
                     f"{'holds' if root['untagged'] == 1 else 'hold'} a session prepared before 0.32.0, whose "
                     "BurnedInAnnotation tag was not read; its secondary captures and screen saves are left out by "
                     "their object class and image type (prepare --force-reextract reads the tag)")
    counts = plan["label_counts"]
    if cfg.renumbered:
        lines.append(f"Labels: {counts['reused']:,} from the key, {counts['made']:,} new"
                     + (f" (the key {'gains' if written and not cfg.defacing else 'would gain'} "
                        f"{_n(counts['made'], 'row')}{' once approved' if written and cfg.defacing else ''})"
                        if counts["made"] else ""))
    else:
        lines.append("Labels: the study codes (no --renumber)")
    if cfg.name is None:  # the default holds no identifier: the mode, the modalities and a number
        lines.append(f"Name: {plan.get('name') or default_name(cfg, plan)} (the default; --name gives another)")
    lines += _defacing_lines(cfg, plan, written)
    if plan["values_dropped"]:
        dropped = plan["values_dropped"]
        lines.append(f"Sidecar values dropped by the public rules: {sum(dropped.values()):,} ("
                     + ", ".join(f"{k} {n}" for k, n in sorted(dropped.items())) + ")")
    if plan["omitted"]:
        reasons = Counter(o["reason"] for o in plan["omitted"])
        lines.append(f"Left out: {_n(len(plan['omitted']), 'scan')} ("
                     + ", ".join(f"{r} {n}" for r, n in sorted(reasons.items())) + ")")
    if plan["people"] is not None:
        sessions = len(visits)
        line = f"Ages: {plan['age_counts']['with_age']:,} of {_n(sessions, 'session')}"
        if plan["age_counts"]["capped"]:
            capped = plan["age_counts"]["capped"]
            line += (f"; {_n(capped, 'subject')} {'is' if capped == 1 else 'are'} 90 or older at a visit or a test, "
                     "so every age of theirs is written as 90")
        lines.append(line)
        subjects = len(plan["names"])
        with_sex = sum((plan["people"].get(code) or {}).get("sex", "n/a") != "n/a" for code in plan["names"])
        lines.append(f"Sex: {with_sex:,} of {_n(subjects, 'subject')}")
    if plan["tests"] is not None:
        lines.append(tables.measure_line(cfg.measure_name, plan["tests"]))
    return lines


def _defacing_lines(cfg, plan, written):
    if not cfg.defacing:
        return ["Defacing: off; the scans are not defaced"]
    if not written:
        groups = sum(len(p["groups"]) for p in plan["visits"])
        scans = sum(len(p["files"]) for p in plan["visits"])
        return [f"Defacing: {_n(scans, 'scan')} to deface, in {_n(groups, 'grid group')}"]
    rows = [r for r in plan["defacing"]["rows"] if r["outcome"] == "defaced"]
    kinds = Counter(r["suffix"] for r in rows)
    no_face = sum(1 for r in rows if r["no_face_in_view"])
    fallbacks = sum(1 for r in rows if "rigid:" in r["first_try"])
    alone = sum(1 for r in rows if r["first_try"].startswith("shared:"))
    lines = [f"Defaced: {_n(len(rows), 'scan')}" + (" (" + ", ".join(
        f"{k} {n}" for k, n in sorted(kinds.items(), key=lambda item: (-item[1], item[0])))
        + (f"; {fallbacks:,} by their own template registration after a rigid one failed" if fallbacks else "")
        + (f"; {alone:,} registered alone, as the head had moved on a shared grid" if alone else "")
        + ")" if rows else "") + (f"; {no_face:,} had no face in view" if no_face else "")]
    if rows:
        seconds = [r["seconds"] for r in rows]
        lines.append(f"Defacing time per scan: median {median(seconds):.0f} s, longest {max(seconds):.0f} s")
    d = plan["defacing"]
    if d["qc_skipped"]:
        lines.append(qc.SKIPPED)
    else:
        lines.append(f"QC sheet: {_n(d['qc'], 'page')}" + (f"; {_n(d['qc_failed'], 'page')} could not be drawn "
                                                            "(see export.log)" if d["qc_failed"] else ""))
    return lines


# ---- the run -----------------------------------------------------------------------------------------------------

def _stopped(stopper):
    return 143 if stopper.signum == signal.SIGTERM else 130


def run(cfg, stopper):
    notes = []
    started = time.monotonic()
    try:
        plan = make_plan(cfg, notes.append)
    except OSError as e:
        # The key, --subjects, --demographics and --measure turn their own OSErrors into messages that name the
        # option; what is left comes from the root, and its text holds a path with a study code and a date.
        raise ValueError(f"the BIDS root can't be read ({e.strerror or type(e).__name__})") from None
    for warning in plan["warnings"]:
        print(warning, flush=True)
        notes.append(warning)
    if cfg.dry_run:
        if stopper.signum is not None:
            print("Stopped; nothing was written.", flush=True)
            return _stopped(stopper)
        print("\n".join(console_lines(cfg, plan, written=False) + ["Nothing was written."]), flush=True)
        return 0
    for parent in (cfg.reports, cfg.output.parent):
        parent.mkdir(parents=True, exist_ok=True)  # ordinary folders: only what export makes in them is private
    with fsutil.private_umask() as umask:
        return _run(cfg, stopper, plan, notes, started, umask)


def _run(cfg, stopper, plan, notes, started, umask):
    """The run after its refusals, with every file and folder it makes private to its owner."""
    cfg.export_reports.mkdir(exist_ok=True)
    fsutil.owner_only(cfg.export_reports)
    record = {"run_id": cfg.run_id, "package_version": __version__, "python": platform.python_version(),
              "platform": sys.platform, "options": _options(cfg), "outcome": "aborted",
              "seconds_by_phase": {"plan": round(time.monotonic() - started, 2)}}
    error, code = None, 2
    with fsutil.new_folder(cfg.export_reports, cfg.run_id[:15]) as (report, name):
        fsutil.owner_only(report)
        final = cfg.export_reports / name
        handler = logging.FileHandler(report / "export.log", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y%m%d %H:%M:%S"))
        LOGGER.addHandler(handler)
        LOGGER.setLevel(logging.INFO)
        LOGGER.propagate = False  # the log holds study codes and dates: never the console
        try:
            LOGGER.info("RUN %s START export mode=%s bids_root=%s output=%s workers=%s defacing=%s", cfg.run_id,
                        cfg.mode, cfg.bids_root, cfg.output, cfg.workers, cfg.defacing)
            for note in notes:
                LOGGER.info(note)
            reports.write_csv(report / "not_current.csv", plan["root"]["not_current"], NOT_CURRENT_FIELDS)
            reports.write_csv(report / "burned_in.csv", plan["root"]["burned_in"], BURNED_IN_FIELDS)
            for row in plan["root"]["burned_in"]:
                LOGGER.warning("NOT IN THE BIDS ROOT %s %s: %s (%s)", row["visit"], row["source"],
                               burned_in.OMITTED, row["reasons"])
            code, record["outcome"] = _export(cfg, plan, stopper, report, final, record, umask)
        except (ValueError, RuntimeError, OSError) as e:
            LOGGER.exception("RUN ABORTED")
            record["outcome"] = "error"
            error = e
        finally:
            fsutil.remove_tree(report / ".work", report)  # the defacing work folders, which hold faces
            if record["outcome"] not in ("ok", "awaiting_qc"):
                release.write_manifest(report, [])  # nothing was released
                (report / release.PENDING_KEY).unlink(missing_ok=True)
            record["seconds"] = round(time.monotonic() - started, 2)
            LOGGER.info("RUN %s END outcome=%s", cfg.run_id, record["outcome"])
            LOGGER.removeHandler(handler)
            handler.close()
            fsutil.atomic_json(report / "options.json", record, indent=1)
    if error is not None:
        reason = error.strerror if isinstance(error, OSError) and error.strerror else (
            str(error) if isinstance(error, ValueError) and not isinstance(error, OSError) else type(error).__name__)
        raise ValueError(f"the export was not written ({reason}); details in the private report {final}") from None
    return code


def _export(cfg, plan, stopper, report, final, record, umask):
    """(exit code, outcome)."""
    phases = record["seconds_by_phase"]
    leak_found = []
    stop = _Stop(stopper.event)
    defacing, defaced_lines = None, None
    if cfg.defacing:
        tools = deface.tools(stop, report / ".work")  # writes the edge-padded face mask there, once
        versions = tools.versions()
        record["defacing"] = {"tool": "pydeface's template and face mask, registered with FSL's flirt",
                              **versions, "checks": deface.CHECKS, "flags": sheets.FLAGS}
        LOGGER.info("Defacing with pydeface %s (template %s, face mask %s), FSL %s, %s", versions["pydeface"],
                    versions["template_sha256"], versions["facemask_sha256"], versions["fsl"], versions["flirt"])
        drawing = qc.available()
        defacing = {"tools": tools, "work": report / ".work", "qc": report / "qc" if drawing else None}
        defaced_lines = tables.defaced_lines(versions)
    key_text = labelling.key_text(plan["key_rows"]) if plan["key_rows"] is not None else None
    waiting, recorded = fsutil.waiting_name(cfg.output) if cfg.defacing else None, False
    try:
        with fsutil.building(cfg.output, waiting) as building:
            fsutil.owner_only(building)
            started = time.monotonic()
            copied = copy_all(cfg, plan, building, stop, defacing)
            phases["copy"] = round(time.monotonic() - started, 2)
            if stopper.event.is_set():
                raise Stopped
            plan["omitted"] = sorted(plan["omitted"] + copied["omitted"], key=lambda o: o["export"])
            exported = {r["export"] for r in copied["rows"]}
            plan["look_at"] = [r for r in plan["look_at"] if r["export"] in exported]
            reports.write_csv(report / "burned_in.csv", plan["root"]["burned_in"] + plan["look_at"], BURNED_IN_FIELDS)
            for row in plan["look_at"]:
                LOGGER.warning("LOOK AT %s: %s", row["export"], row["reasons"])
            plan["defacing"] = {"rows": copied["defacing"], "qc": copied["qc"], "qc_failed": copied["qc_failed"],
                                "qc_skipped": defacing is not None and defacing["qc"] is None}
            plan["name"] = cfg.name or default_name(cfg, plan)  # the modalities of what was copied
            record["name"] = plan["name"]
            LOGGER.info("Name: %s (%s)", plan["name"], "--name" if cfg.name else "the default")
            started = time.monotonic()
            tables_written = set(write_tables(cfg, plan, building, defaced_lines))
            written = planned_files(plan) | tables_written
            phases["tables"] = round(time.monotonic() - started, 2)
            reports.write_csv(report / "files.csv", [{k: fmt(r[k]) for k in FILE_FIELDS} for r in copied["rows"]],
                              FILE_FIELDS)
            reports.write_csv(report / "omitted.csv", plan["omitted"], OMITTED_FIELDS)
            if defacing is not None:
                reports.write_csv(report / "defacing.csv", [{k: fmt(r[k]) for k in DEFACING_FIELDS}
                                                            for r in copied["defacing"]], DEFACING_FIELDS)
            if not copied["rows"]:
                raise NothingReleased
            started = time.monotonic()
            leak_found = leaks.check(building, written, leak_facts(cfg, plan), tables_written)
            manifest = release.inventory(building, {r["export"]: r["kind"] for r in copied["rows"]})
            sums = {r["export"]: r["sha256"] for r in manifest}
            leak_found += [(r["export"], "changed_file", 1) for r in copied["rows"]
                           if sums.get(r["export"], r["sha256"]) != r["sha256"]]
            phases["leak_check"] = round(time.monotonic() - started, 2)
            if leak_found:
                raise LeakFound
            if stopper.event.is_set():
                raise Stopped
            digest = release.write_manifest(report, manifest)
            if cfg.defacing:
                recorded = True
                release.record_waiting(report, cfg, digest, len(manifest), key_text, {
                    "pages": copied["qc"], "failed": copied["qc_failed"], "drawn": defacing["qc"] is not None})
            else:
                if key_text is not None:
                    (report / release.PENDING_KEY).write_bytes(key_text)  # until the key itself is written
                fsutil.ordinary_contents(building, umask)
        if not cfg.defacing:
            if key_text is not None:
                try:
                    shared = release.write_key_last(cfg.key, key_text, cfg.output, fsutil.building_name(cfg.output))
                except BaseException:
                    fsutil.remove_tree(fsutil.building_name(cfg.output), cfg.output.parent)
                    raise
                (report / release.PENDING_KEY).unlink(missing_ok=True)
                LOGGER.info("Wrote the key: %s rows", len(plan["key_rows"]))
                if not shared:
                    LOGGER.warning(release.NOT_SHARED)
                    plan["warnings"].append(release.NOT_SHARED)
            fsutil.ordinary_folder(cfg.output, umask)
    except NothingReleased:
        LOGGER.error("Every scan was left out: nothing was released")
        _log_omitted(plan)
        reasons = Counter(o["reason"] for o in plan["omitted"])
        print("Nothing was released: every scan was left out"
              + (" (" + ", ".join(f"{r} {n}" for r, n in sorted(reasons.items())) + ")" if reasons else "")
              + f"; the key is unchanged. Details: {final}", flush=True)
        return 1, "nothing_released"
    except Stopped:
        LOGGER.warning("Stopped; the unfinished export was removed")
        print("Stopped; the unfinished export was removed, and the key is unchanged.", flush=True)
        return _stopped(stopper), "terminated" if stopper.signum == signal.SIGTERM else "interrupted"
    except LeakFound:
        reports.write_csv(report / "leaks.csv", [{"file": f, "check": c, "count": n} for f, c, n in leak_found],
                          LEAK_FIELDS)
        for f, c, n in leak_found:
            LOGGER.error("LEAK %s: %s (%s)", f, c, n)
        print(f"Leak check: {leaks.summary(leak_found)}; nothing was written, and the key is unchanged. "
              f"Details: {final}", flush=True)
        return 1, "leak_found"
    except BaseException:
        if recorded:  # the checked copy could not take its waiting name: no release waits
            (report / release.RECORD).unlink(missing_ok=True)
            release.forget_waiting(cfg.key)
        raise
    record["counts"] = {"subjects": len(plan["names"]), "sessions": len(plan["visits"]),
                        "files": len(copied["rows"]), "omitted": len(plan["omitted"]),
                        "defaced": sum(r["outcome"] == "defaced" for r in copied["defacing"]),
                        "not_current": len(plan["root"]["not_current"]), "look_at": len(plan["look_at"]),
                        "sidecar_keys_dropped": sum(p["dropped_keys"] for p in plan["visits"]),
                        "sidecar_values_dropped": dict(sorted(plan["values_dropped"].items()))}
    _log_omitted(plan)
    stopped = False
    if cfg.defacing:
        review, stopped = _review(cfg, report, final, stop, record)
    counted = console_lines(cfg, plan)
    for line in counted:
        LOGGER.info(line)  # so a release's counts can be read later (0.29.1)
    lines = counted + [f"Private report (study codes and dates): {final}"]
    lines += [w for w in plan["warnings"] if w == release.NOT_SHARED]
    if cfg.defacing:
        lines += [f"Awaiting QC approval, not released: {waiting}", *review,
                  "Once every sheet and flagged page is approved, release it; or discard it:",
                  "  " + release.command("approve", cfg.run_id, cfg.export_reports),
                  "  " + release.command("discard", cfg.run_id, cfg.export_reports)]
    else:
        lines.append(f"Written: {cfg.output}")
    print("\n".join(lines), flush=True)
    return (_stopped(stopper) if stopped else 0), "awaiting_qc" if cfg.defacing else "ok"


def _review(cfg, report, final, stop, record):
    """The waiting release's flagged sessions and contact sheets (sheets.make), drawn after the build: (the console's
    lines, whether a stop came meanwhile). A failure here leaves the release waiting: export --qc-sheets RUN_ID draws
    them later."""
    def run_command(action, item=""):
        return release.command(action, cfg.run_id, cfg.export_reports, item)
    again = run_command("qc-sheets")
    lacking = sheets.available()
    if lacking:
        LOGGER.warning("Contact sheets not drawn: %s", lacking)
        return [f"Contact sheets: not drawn ({lacking}); then run {again}"], False
    started = time.monotonic()
    try:
        counts = sheets.make(report, fsutil.read_json(report / release.RECORD), cfg.workers, stop, LOGGER.info)
    except Stopped:
        LOGGER.warning("Stopped while drawing the contact sheets; the release waits")
        return [f"Stopped while drawing the contact sheets; the release waits: run {again}"], True
    except Exception:  # noqa: BLE001  (the release is checked and waits: only the sheets are missing)
        LOGGER.exception("Contact sheets not drawn")
        return [f"The contact sheets could not be drawn (see export.log): run {again}"], False
    finally:
        record["seconds_by_phase"]["qc_sheets"] = round(time.monotonic() - started, 2)
    record["qc_review"] = counts
    return release.review_lines(counts, final / "qc", run_command).splitlines(), False


def _log_omitted(plan):
    for o in plan["omitted"]:
        LOGGER.warning("LEFT OUT %s: %s", o["source"], o["reason"])


def _options(cfg):
    """The options as given and as resolved, for options.json (a private file: paths are fine there)."""
    keys = ("mode", "bids_root", "output", "name", "project_root", "reports", "renumber", "key", "deface", "workers",
            "subjects", "subject_column", "demographics", "demographics_date_order", "measure", "measure_name",
            "measure_date_order", "renumbered", "defacing", "withhold", "withhold_run")
    out = {k: (str(getattr(cfg, k)) if isinstance(getattr(cfg, k), os.PathLike) else getattr(cfg, k))
           for k in keys if hasattr(cfg, k)}
    out["demographics_columns"] = getattr(cfg, "demographics_columns", None)
    out["measure_columns"] = getattr(cfg, "measure_columns", None)
    return out
