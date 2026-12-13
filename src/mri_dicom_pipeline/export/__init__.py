"""The export command (0.18.0): a copy of a BIDS root made by select --bids --publish, to give away.

Two modes (the owner's decisions, 2026-12-13):
- dua: for a collaborator under a data use agreement, a HIPAA limited data set. The study codes stay, or with
  --renumber become new labels; the sessions files give each visit's real date.
- public: HIPAA Safe Harbor de-identification. New labels always, no date anywhere (days since the first visit only),
  ages of 90 or more written as 90, and every scan defaced. Defacing comes with the second half of the round (Step
  2b); until then public mode and --deface refuse to start (refuse_defacing).

The steps (run): every refusal first, while nothing is written (make_plan: the BIDS root, --subjects, the key,
--demographics and --measure); then a private report folder, REPORT_ROOT/export/<date_time>/ (fsutil.new_folder),
which is kept whatever the outcome; then the export itself, built as <parent>/.building_<name> (fsutil.building):
each visit's files copied by --workers threads, the tables written new, the leak check (leaks.check), the key, and
the rename. A stop, an error or a leak removes the unfinished folder and leaves the key unchanged.

What reaches the export: NIfTI files whose header text is cleared and extensions dropped, in a gzip stream with no
name and an mtime of 0 (nifti.write_clean; an undefaced copy is checked to hold its source's image); sidecars with
technical fields only (source.sidecar); .bval and .bvec unchanged; and tables written new (tables). No hidden file,
no table, README, code/ or report of the root. The console prints counts and the two folders only. The private
report holds study codes and dates, as Reports/ does: export.log, options.json, files.csv (each file's source and
export path), omitted.csv (each scan left out, with its reason) and, after a failed leak check, leaks.csv.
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
import sys
import threading
import time

from .. import __version__, fsutil, nifti, reports
from ..selection.command import fmt
from . import labels as labelling, leaks, source, tables

LOGGER = logging.getLogger("mri_dicom_pipeline.export")
FILE_FIELDS = ["source", "export", "kind", "defaced", "sha256"]
OMITTED_FIELDS = ["source", "export", "reason"]
LEAK_FIELDS = ["file", "check", "count"]


class Stopped(Exception):
    """A stop signal arrived, or another worker failed: the unfinished export is removed."""


class LeakFound(Exception):
    """The leak check found something: the unfinished export is removed and the run exits 1."""


def refuse_defacing(cfg):
    """Refusal 3: public mode and --deface need defacing, which Step 2b builds."""
    if cfg.defacing:
        raise ValueError(f"{'--mode public' if cfg.mode == 'public' else '--deface'}: defacing is not built yet")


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
        plan["visits"].append(_plan_visit(v, label, number, plan["omitted"]))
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


# ---- writing -----------------------------------------------------------------------------------------------------

def copy_visit(planned, building, stop):
    """Write one visit's files into the building folder: (files.csv rows, the export paths written). Stops between
    files at a stop or another worker's failure."""
    v, folder = planned["visit"], building / planned["folder"]
    origin = f"sub-{v['code']}/ses-{v['session']}/"
    rows, written = [], []
    for f in planned["files"]:
        d = f["data"]
        if stop.is_set():
            raise Stopped
        destination = folder / f["export"]
        destination.parent.mkdir(parents=True, exist_ok=True)
        result = nifti.write_clean(v["folder"] / d["path"], destination, d["hashes"][d["path"]])
        if not nifti.same_image(result["signature"], nifti.image_signature(destination)):
            raise ValueError("an exported image differs from its source")
        rows.append({"source": origin + d["path"], "export": planned["folder"] + f["export"], "kind": "data",
                     "defaced": False, "sha256": result["sha256"]})
        sidecar = (json.dumps(f["sidecar"], sort_keys=True, indent=1, ensure_ascii=True, allow_nan=False) + "\n")
        rows.append(_write(folder, f["export"][:-7] + ".json", sidecar.encode("utf-8"), origin + d["path"][:-7]
                           + ".json", planned["folder"], "sidecar"))
        for old, new in f["companions"]:
            raw = fsutil.retry_locked((v["folder"] / old).read_bytes)
            if _sha256(raw) != d["hashes"][old]:
                raise nifti.SourceChanged("the file differs from its inventory")
            rows.append(_write(folder, new, raw, origin + old, planned["folder"], old.rsplit(".", 1)[1]))
            nifti.check_companion(folder / new)
        written += [f["export"], f["export"][:-7] + ".json", *(new for _, new in f["companions"])]
    return rows, [planned["folder"] + w for w in written]


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _write(folder, rel, data, origin, prefix, kind):
    path = folder / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return {"source": origin, "export": prefix + rel, "kind": kind, "defaced": False, "sha256": _sha256(data)}


def copy_all(cfg, plan, building, stopper):
    """Every visit's files, --workers visits at once; the first failure stops the others."""
    halt = threading.Event()
    stop = _Either(stopper.event, halt)
    rows, written = [], []
    with futures.ThreadPoolExecutor(max_workers=cfg.workers) as pool:
        jobs = [pool.submit(copy_visit, planned, building, stop) for planned in plan["visits"]]
        try:
            for job in futures.as_completed(jobs):
                r, w = job.result()
                rows += r
                written += w
        except BaseException:
            halt.set()
            for job in jobs:
                job.cancel()
            raise
    return sorted(rows, key=lambda r: r["export"]), written


class _Either:
    """is_set() when either event is."""
    def __init__(self, *events):
        self.events = events

    def is_set(self):
        return any(e.is_set() for e in self.events)


def write_tables(cfg, plan, building):
    """Every table and text file, written new: the paths written, relative to the building folder."""
    written = {}
    mode = cfg.mode
    people, tests = plan["people"], plan["tests"]
    names = plan["names"]
    by_code = {}
    for planned in plan["visits"]:
        by_code.setdefault(planned["visit"]["code"], []).append(planned)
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
    if any("_ce-" in f["export"] and f["export"].endswith("_T1w.nii.gz")
           for planned in plan["visits"] for f in planned["files"]):
        written["code/bids_filter_precontrast.json"] = tables.filter_file()
    if tests is not None:
        name = cfg.measure_name
        written[f"measures/{name}.tsv"] = tables.measure_long(name, tests["tests"], names, plan["firsts"], mode)
        written[f"measures/{name}.json"] = tables.measure_long_json(name, mode)
        wide, most = tables.phenotype(tests["tests"], names, plan["firsts"], mode)
        written[f"phenotype/{name}.tsv"] = wide
        written[f"phenotype/{name}.json"] = tables.phenotype_json(name, mode, most)
    written["README"] = tables.readme(mode, cfg.renumbered, people, cfg.measure_name if tests is not None else None)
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
    lines.append("Defacing: off; the scans are not defaced")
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


# ---- the run -----------------------------------------------------------------------------------------------------

def _stopped(stopper):
    return 143 if stopper.signum == signal.SIGTERM else 130


def run(cfg, stopper):
    notes = []
    plan = make_plan(cfg, notes.append)
    if cfg.dry_run:
        if stopper.signum is not None:
            print("Stopped; nothing was written.", flush=True)
            return _stopped(stopper)
        print("\n".join(console_lines(cfg, plan, written=False) + ["Nothing was written."]), flush=True)
        return 0
    started = time.monotonic()
    record = {"run_id": cfg.run_id, "package_version": __version__, "python": platform.python_version(),
              "platform": sys.platform, "options": _options(cfg), "outcome": "aborted"}
    error, code = None, 2
    with fsutil.new_folder(cfg.export_reports, cfg.run_id[:15]) as (report, name):
        final = cfg.export_reports / name
        handler = logging.FileHandler(report / "export.log", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y%m%d %H:%M:%S"))
        LOGGER.addHandler(handler)
        LOGGER.setLevel(logging.INFO)
        LOGGER.propagate = False  # the log holds study codes and dates: never the console
        try:
            LOGGER.info("RUN %s START export mode=%s bids_root=%s output=%s workers=%s", cfg.run_id, cfg.mode,
                        cfg.bids_root, cfg.output, cfg.workers)
            for note in notes:
                LOGGER.info(note)
            code, record["outcome"] = _export(cfg, plan, stopper, report, final, record)
        except (ValueError, RuntimeError, OSError) as e:
            LOGGER.exception("RUN ABORTED")
            record["outcome"] = "error"
            error = e
        finally:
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
    rows, leak_found = [], []
    try:
        with fsutil.building(cfg.output) as building:
            rows, written = copy_all(cfg, plan, building, stopper)
            if stopper.event.is_set():
                raise Stopped
            written += write_tables(cfg, plan, building)
            reports.write_csv(report / "files.csv", [{k: fmt(r[k]) for k in FILE_FIELDS} for r in rows], FILE_FIELDS)
            reports.write_csv(report / "omitted.csv", plan["omitted"], OMITTED_FIELDS)
            leak_found = leaks.check(building, set(written), leak_facts(cfg, plan))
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
    record["counts"] = {"subjects": len(plan["names"]), "sessions": len(plan["visits"]), "files": len(rows),
                        "omitted": len(plan["omitted"]), "sidecar_keys_dropped": sum(p["dropped_keys"]
                                                                                     for p in plan["visits"])}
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
