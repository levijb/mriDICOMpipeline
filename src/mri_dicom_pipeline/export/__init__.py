"""The export command (0.18.0): a copy of a BIDS root made by select --bids --publish, to give away.

Two modes (the owner's decisions, 2026-12-13):
- dua: for a collaborator under a data use agreement, a HIPAA limited data set. The study codes stay, or with
  --renumber become new labels; the sessions files give each visit's real date; --deface defaces every scan.
- public: HIPAA Safe Harbor de-identification. New labels always, no date anywhere (days since the first visit only),
  ages of 90 or more written as 90, and every scan defaced.

The steps (run): every refusal first, while nothing is written (make_plan: the BIDS root, --subjects, the key,
--demographics, --measure and, when defacing, each visit's grid groups and the scans left out before defacing,
deface.plan); then a private report folder, REPORT_ROOT/export/<date_time>/ (fsutil.new_folder), which is kept
whatever the outcome; then the export itself, built as <parent>/.building_<name> (fsutil.building): each visit
defaced (deface.run_visit, with fsl.FslTools) and copied by --workers threads, its QC page drawn (qc.page), the tables
written new, the leak check (leaks.check), the key, and the rename. A stop, an error or a leak removes the unfinished
folder and leaves the key unchanged. The defacing work folders, which hold faces, are removed after each visit and at
the end of the run whatever happens.

What reaches the export: NIfTI files whose header text is cleared and extensions dropped, in a gzip stream with no
name and an mtime of 0 (nifti.write_clean); an undefaced copy is checked to hold its source's image (same_image), a
defaced one to differ from it only by a stored 0 under the face mask (deface.check_copy). Sidecars with technical
fields only (source.sidecar); .bval and .bvec unchanged; and tables written new (tables). No hidden file, no table,
README, code/ or report of the root. The console prints counts and the two folders only. The private report holds
study codes and dates, as Reports/ does: export.log, options.json (with the defacing tools' versions and checks, and
the seconds of each phase), files.csv (each file's source and export path), omitted.csv (each scan left out, with its
reason), defacing.csv (each scan defacing tried, named as files.csv names it: its group, method, head voxels, %
removed, displacement, seconds, outcome and first failed try), qc/ (a page per visit) and, after a failed leak check,
leaks.csv.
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
import signal
from statistics import median
import sys
import threading
import time
import uuid

from .. import __version__, fsutil, nifti, reports
from ..selection.command import fmt
from . import deface, labels as labelling, leaks, qc, source, tables
from .deface import Stopped

LOGGER = logging.getLogger("mri_dicom_pipeline.export")
FILE_FIELDS = ["source", "export", "kind", "defaced", "sha256"]
OMITTED_FIELDS = ["source", "export", "reason"]
LEAK_FIELDS = ["file", "check", "count"]
DEFACING_FIELDS = ["export", "suffix", "group", "method", "image", "head_voxels", "removed_percent",
                   "displacement_mm", "no_face_in_view", "seconds", "outcome", "first_try"]


class LeakFound(Exception):
    """The leak check found something: the unfinished export is removed and the run exits 1."""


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
    root = source.read_root(cfg, log)
    visits, exported = root["visits"], root["exported"]
    key = labelling.read_key(cfg.key, root["subjects"]) if cfg.renumbered else None
    names, key_rows, label_counts = labelling.assign(exported, key)
    numbers = labelling.sessions(visits)
    people = tables.read_demographics(cfg, root["subjects"], exported) if cfg.demographics is not None else None
    tests = tables.read_measure(cfg, root["subjects"], exported) if cfg.measure is not None else None
    ages, age_counts = tables.ages(people, visits, cfg.mode == "public") if people is not None else ({}, {})
    firsts = {}
    for v in visits:
        firsts[v["code"]] = min(firsts.get(v["code"], v["day"]), v["day"])
    plan = {"root": root, "visits": [], "names": names, "key_rows": key_rows, "label_counts": label_counts,
            "people": people, "tests": tests, "age_counts": age_counts, "firsts": firsts, "omitted": [],
            "sessions": {}}
    for v in visits:
        label, number = names[v["code"]], numbers[(v["code"], v["session"])]
        planned = _plan_visit(v, label, number, plan["omitted"])
        if cfg.defacing:
            planned["groups"], left = deface.plan(planned)
            planned["left_before"] = _omit(planned, left, plan["omitted"])
        plan["visits"].append(planned)
        plan["sessions"].setdefault(v["code"], []).append({
            "session_id": f"ses-{number}", "days_since_first_visit": v["day"] - firsts[v["code"]],
            "visit_date": tables.iso(v["day"]), "age": ages.get((v["code"], v["session"]), "n/a"), **v["scanner"]})
    return plan


def _plan_visit(v, label, number, omitted):
    """One visit's files under their new names, and its sidecars as the export writes them."""
    old_prefix, new_prefix = f"sub-{v['code']}/ses-{v['session']}/", f"sub-{label}/ses-{number}/"
    new_name = f"sub-{label}_ses-{number}"
    renamed = {d["path"]: f"{d['datatype']}/{new_name}{d['rest']}" for d in v["data"]}

    def target(uri):
        old = f"bids::{old_prefix}"
        return f"bids::{new_prefix}{renamed[uri[len(old):]]}" if uri.startswith(old) and uri[len(old):] in renamed \
            else None

    files, dropped = [], 0
    for d in v["data"]:
        new = renamed[d["path"]]
        sidecar, lost, missing = source.sidecar(d["sidecar"], target)
        if missing:
            omitted.append({"source": f"sub-{v['code']}/ses-{v['session']}/{d['path']}", "export": new_prefix + new,
                            "reason": "target_not_exported"})
            continue
        dropped += lost
        files.append({"data": d, "export": new, "sidecar": sidecar,
                      "companions": [(c, new[:-7] + c[len(d["path"]) - 7:]) for c in d["companions"]]})
    return {"visit": v, "folder": new_prefix, "prefix": new_name, "files": files, "dropped_keys": dropped}


def _omit(planned, left, omitted):
    """Moves the files left (export name: reason) from a planned visit's files to omitted; returns the rows added."""
    v = planned["visit"]
    added = [{"source": f"sub-{v['code']}/ses-{v['session']}/{f['data']['path']}",
              "export": planned["folder"] + f["export"], "reason": left[f["export"]]}
             for f in planned["files"] if f["export"] in left]
    omitted += added
    planned["files"] = [f for f in planned["files"] if f["export"] not in left]
    return added


# ---- writing -----------------------------------------------------------------------------------------------------

def copy_visit(planned, building, stop, defacing=None):
    """Write one visit's files into the building folder, defaced when defacing is given ({"tools", "work": the
    folder for work folders, "qc": the QC sheet's folder or None}). Returns {"rows": files.csv's rows, "written":
    the export paths written, "omitted": the scans left out while defacing, "defacing": defacing.csv's rows, "qc":
    pages drawn, "qc_failed": pages that could not be drawn}. Stops between files at a stop or another worker's
    failure."""
    v, folder = planned["visit"], building / planned["folder"]
    origin = f"sub-{v['code']}/ses-{v['session']}/"
    out = {"rows": [], "written": [], "omitted": [], "defacing": [], "qc": 0, "qc_failed": 0}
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
                                "kind": "data", "defaced": done is not None, "sha256": result["sha256"]})
            sidecar = (json.dumps(f["sidecar"], sort_keys=True, indent=1, ensure_ascii=True, allow_nan=False) + "\n")
            out["rows"].append(_write(folder, f["export"][:-7] + ".json", sidecar.encode("utf-8"),
                                      origin + d["path"][:-7] + ".json", planned["folder"], "sidecar"))
            for old, new in f["companions"]:
                raw = fsutil.retry_locked((v["folder"] / old).read_bytes)
                if _sha256(raw) != d["hashes"][old]:
                    raise nifti.SourceChanged("the file differs from its inventory")
                out["rows"].append(_write(folder, new, raw, origin + old, planned["folder"], old.rsplit(".", 1)[1]))
                nifti.check_companion(folder / new)
            out["written"] += [planned["folder"] + w for w in
                               (f["export"], f["export"][:-7] + ".json", *(new for _, new in f["companions"]))]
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
    return {"source": origin, "export": prefix + rel, "kind": kind, "defaced": False, "sha256": _sha256(data)}


def copy_all(cfg, plan, building, stop, defacing=None):
    """Every visit's files, --workers visits at once; the first failure stops the others. Returns copy_visit's
    results merged, the rows sorted by export path."""
    merged = {"rows": [], "written": [], "omitted": [], "defacing": [], "qc": 0, "qc_failed": 0}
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
    written["dataset_description.json"] = tables.description(cfg.name, mode)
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


def leak_facts(cfg, plan):
    exported = set(plan["root"]["exported"])
    days = {v["visit"]["day"] for v in plan["visits"]}
    births = {p["birth"] for p in (plan["people"] or {}).values() if p["birth"] is not None}
    if plan["tests"] is not None:
        days |= {day for own in plan["tests"]["tests"].values() for day, _ in own}
    return leaks.facts(cfg.mode, exported if cfg.renumbered else (), plan["names"].values(),
                       {s["session_id"][4:] for rows in plan["sessions"].values() for s in rows}, days | births,
                       births, [cfg.bids_root, cfg.project_root, cfg.reports, cfg.output,
                                fsutil.building_name(cfg.output), *([cfg.key] if cfg.key else []), Path.home()])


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
                     f"{'has' if root['listed_missing'] == 1 else 'have'} no visit in the BIDS root")
    if root["empty"]:
        lines.append(f"Not exported: {_n(root['empty'], 'visit')} with no data file in the BIDS root")
    counts = plan["label_counts"]
    if cfg.renumbered:
        lines.append(f"Labels: {counts['reused']:,} from the key, {counts['made']:,} new"
                     + (f" (the key {'gains' if written else 'would gain'} {_n(counts['made'], 'row')})"
                        if counts["made"] else ""))
    else:
        lines.append("Labels: the study codes (no --renumber)")
    lines += _defacing_lines(cfg, plan, written)
    if plan["omitted"]:
        reasons = Counter(o["reason"] for o in plan["omitted"])
        lines.append(f"Left out: {_n(len(plan['omitted']), 'scan')} ("
                     + ", ".join(f"{r} {n}" for r, n in sorted(reasons.items())) + ")")
    if plan["people"] is not None:
        sessions = len(visits)
        line = f"Ages: {plan['age_counts']['with_age']:,} of {_n(sessions, 'session')}"
        if plan["age_counts"]["capped"]:
            capped = plan["age_counts"]["capped"]
            line += (f"; {_n(capped, 'subject')} {'is' if capped == 1 else 'are'} 90 or older at a visit, so every "
                     "age of theirs is written as 90")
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
    fallbacks = sum(1 for r in rows if r["first_try"].startswith("rigid:"))
    lines = [f"Defaced: {_n(len(rows), 'scan')}" + (" (" + ", ".join(
        f"{k} {n}" for k, n in sorted(kinds.items(), key=lambda item: (-item[1], item[0])))
        + (f"; {fallbacks:,} by their own template registration after a rigid one failed" if fallbacks else "")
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
    if cfg.dry_run:
        if stopper.signum is not None:
            print("Stopped; nothing was written.", flush=True)
            return _stopped(stopper)
        print("\n".join(console_lines(cfg, plan, written=False) + ["Nothing was written."]), flush=True)
        return 0
    record = {"run_id": cfg.run_id, "package_version": __version__, "python": platform.python_version(),
              "platform": sys.platform, "options": _options(cfg), "outcome": "aborted",
              "seconds_by_phase": {"plan": round(time.monotonic() - started, 2)}}
    error, code = None, 2
    with fsutil.new_folder(cfg.export_reports, cfg.run_id[:15]) as (report, name):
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
            code, record["outcome"] = _export(cfg, plan, stopper, report, final, record)
        except (ValueError, RuntimeError, OSError) as e:
            LOGGER.exception("RUN ABORTED")
            record["outcome"] = "error"
            error = e
        finally:
            fsutil.remove_tree(report / ".work", report)  # the defacing work folders, which hold faces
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


def _export(cfg, plan, stopper, report, final, record):
    """(exit code, outcome)."""
    phases = record["seconds_by_phase"]
    leak_found = []
    stop = _Stop(stopper.event)
    defacing, defaced_lines = None, None
    if cfg.defacing:
        tools = deface.tools(stop, report / ".work")  # writes the edge-padded face mask there, once
        versions = tools.versions()
        record["defacing"] = {"tool": "pydeface's template and face mask, registered with FSL's flirt",
                              **versions, "checks": deface.CHECKS}
        LOGGER.info("Defacing with pydeface %s (template %s, face mask %s), FSL %s, %s", versions["pydeface"],
                    versions["template_sha256"], versions["facemask_sha256"], versions["fsl"], versions["flirt"])
        drawing = qc.available()
        defacing = {"tools": tools, "work": report / ".work", "qc": report / "qc" if drawing else None}
        defaced_lines = tables.defaced_lines(versions)
    try:
        with fsutil.building(cfg.output) as building:
            started = time.monotonic()
            copied = copy_all(cfg, plan, building, stop, defacing)
            phases["copy"] = round(time.monotonic() - started, 2)
            if stopper.event.is_set():
                raise Stopped
            plan["omitted"] = sorted(plan["omitted"] + copied["omitted"], key=lambda o: o["export"])
            plan["defacing"] = {"rows": copied["defacing"], "qc": copied["qc"], "qc_failed": copied["qc_failed"],
                                "qc_skipped": defacing is not None and defacing["qc"] is None}
            started = time.monotonic()
            written = copied["written"] + write_tables(cfg, plan, building, defaced_lines)
            phases["tables"] = round(time.monotonic() - started, 2)
            reports.write_csv(report / "files.csv", [{k: fmt(r[k]) for k in FILE_FIELDS} for r in copied["rows"]],
                              FILE_FIELDS)
            reports.write_csv(report / "omitted.csv", plan["omitted"], OMITTED_FIELDS)
            if defacing is not None:
                reports.write_csv(report / "defacing.csv", [{k: fmt(r[k]) for k in DEFACING_FIELDS}
                                                            for r in copied["defacing"]], DEFACING_FIELDS)
            started = time.monotonic()
            leak_found = leaks.check(building, set(written), leak_facts(cfg, plan))
            phases["leak_check"] = round(time.monotonic() - started, 2)
            if leak_found:
                raise LeakFound
            if stopper.event.is_set():
                raise Stopped
            if plan["key_rows"] is not None:
                labelling.write_key(cfg.key, plan["key_rows"])
                LOGGER.info("Wrote the key: %s rows", len(plan["key_rows"]))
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
    record["counts"] = {"subjects": len(plan["names"]), "sessions": len(plan["visits"]),
                        "files": len(copied["rows"]), "omitted": len(plan["omitted"]),
                        "defaced": sum(r["outcome"] == "defaced" for r in copied["defacing"]),
                        "sidecar_keys_dropped": sum(p["dropped_keys"] for p in plan["visits"])}
    for o in plan["omitted"]:
        LOGGER.warning("LEFT OUT %s: %s", o["source"], o["reason"])
    print("\n".join(console_lines(cfg, plan) + [f"Private report (study codes and dates): {final}",
                                                f"Written: {cfg.output}"]), flush=True)
    return 0, "ok"


def _options(cfg):
    """The options as given and as resolved, for options.json (a private file: paths are fine there)."""
    keys = ("mode", "bids_root", "output", "name", "project_root", "reports", "renumber", "key", "deface", "workers",
            "subjects", "subject_column", "demographics", "demographics_date_order", "measure", "measure_name",
            "measure_date_order", "renumbered", "defacing")
    out = {k: (str(getattr(cfg, k)) if isinstance(getattr(cfg, k), os.PathLike) else getattr(cfg, k))
           for k in keys if hasattr(cfg, k)}
    out["demographics_columns"] = getattr(cfg, "demographics_columns", None)
    out["measure_columns"] = getattr(cfg, "measure_columns", None)
    return out
