"""Conversion: run dcm2niix, organize its output and publish sessions."""

from __future__ import annotations

import copy
import errno
import gzip
import hashlib
import os
from pathlib import Path
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zlib

from . import __version__, classify, config, fsutil, nifti, receipts, recovery, reports
# The brain coverage of each volume (0.29.0). Not `coverage`: convert_one's `coverage` is the receipt's
# required-series coverage (receipts.coverage).
from . import coverage as brain_coverage

# A converter that died from one of these signals was stopped, not broken:
# Slurm sends SIGTERM to every process of the job at its time limit (Q12).
STOP_RETURN_CODES = set() if os.name == "nt" else {-signal.SIGTERM, -signal.SIGKILL}
# Options passed to dcm2niix before "-o OUTPUT INPUT"; recorded in provenance (Q8).
# "-l o" is dcm2niix's default, passed so that defaults saved on the account cannot rescale 16-bit data.
# "%o" names each output after its first image's instance UID, which series_by_image maps to a series.
# The series UID (%j) cannot be used: for Siemens XA images exported as classic DICOM, dcm2niix writes
# the SeriesTime there (its issue 394), and series can share a time.
CONVERTER_OPTIONS = ["-z", "n", "-b", "y", "-ba", "y", "-l", "o", "-c", "", "-d", "9", "-f", "series_%o_%s_%e"]
CONTROL_FILES = {receipts.RECEIPT, receipts.INVENTORY}
IDENTIFYING = re.compile(r"patient.?name|patient.?id|accession|birth.?date|physician|institution|station.?name|serial.?number", re.I)
# dcm2niix writes some volumes with no sidecar of their own, each named after
# the volume it derives from: <volume>_ROI<n>.nii for a DICOM overlay plane,
# <volume>_Eq_<n>.nii for a copy resampled to even slice spacing,
# <volume>_Tilt_<n>.nii for a gantry-tilt-corrected copy, and <volume>_ADC.nii
# for the combined images of a GE diffusion series. Each is published next to
# its volume, like .bval/.bvec.
OVERLAY = re.compile(r"(.+)_(ROI\d+|Eq_\d+|Tilt_\d+|ADC)")
# A published _Eq_ copy means the series' slices were unevenly spaced (a slice may be missing).
EQUALIZED = re.compile(r"_Eq_\d+\.nii\.gz$")
# A Siemens physiological log (CMRR) becomes these two files and no image; they are not published.
PHYSIO = re.compile(r"_physio\.(tsv\.gz|json)$")
# Why plan_convert holds a session (its convert: issue's reason). select and summarize read these issues (0.21.0:
# selection.command.open_holds), so a session convert holds is not ready for them either.
UNLISTED = "Subject/date absent from current reference"
OTHER_ROOT = "Prepared cache belongs to a different DICOM root; run preparation with the intended --output-root"
PREPARE_PROBLEM = "Unresolved preparation problem; see issues.csv"
RECOVERY_PROBLEM = "Unresolved crash-recovery problem; see issues.csv"
EXTRACTION_CHANGED = "Extracted input changed or missing; run preparation"
HOLD_REASONS = frozenset({UNLISTED, OTHER_ROOT, PREPARE_PROBLEM, RECOVERY_PROBLEM, EXTRACTION_CHANGED})


def _nifti_stem(path):
    return path.name[:-7] if path.name.endswith(".nii.gz") else path.stem


def _sidecar(path):
    """A converter sidecar as a dict, or None when it is missing, unreadable or not a JSON object."""
    try:
        metadata = fsutil.read_json(path)
    except (OSError, ValueError):
        return None
    return metadata if isinstance(metadata, dict) else None


def coverage_blocks(raw, volumes, sidecars, scans):
    """{stem: coverage block} of one conversion's volumes (0.29.0, brain_coverage.assess); the caller leaves derived
    copies out. A volume whose header can't be read gets no block: the loop reports its error as before."""
    found = {}
    for nii in volumes:
        stem = _nifti_stem(nii)
        try:
            with (gzip.open if nii.name.endswith(".gz") else open)(nii, "rb") as src:
                header = nifti.read_header(src)
        except (OSError, ValueError, EOFError, struct.error, zlib.error):
            continue
        found[stem] = {"header": header, "scan_type": scans[stem], "sidecar": sidecars[stem] or {}}
    return brain_coverage.assess(found)


def series_by_image(root, inventory, stop=None):
    """The series key of each extracted image, by its instance UID (the %o in an output name)."""
    import pydicom
    found = {}
    for item in inventory["files"]:
        if stop is not None and stop.is_set():
            raise InterruptedError("Conversion interrupted")
        ds = pydicom.dcmread(Path(root) / item["name"], force=True, stop_before_pixels=True,
                             specific_tags=["SOPInstanceUID", "SeriesInstanceUID"])
        key = hashlib.sha256(str(ds.get("SeriesInstanceUID", "")).encode()).hexdigest()[:20]
        for uid in (ds.get("SOPInstanceUID"), ds.file_meta.get("MediaStorageSOPInstanceUID")):
            if uid:
                found[str(uid)] = key
    return found


def organize_conversion(raw, output, sid, label, archive_digest, dicom_study_date=None, stop=None, series_of=None,
                        description_sidecars=None):
    """Validate, gzip and file the converter output by scan type.

    dicom_study_date is the StudyDate found in the session's DICOM headers,
    kept apart from session_date, which comes from the ZIP name.
    series_of maps an image's instance UID to its series key: an output named
    series_<uid>_... belongs to that image's series.
    A stop raises InterruptedError before the next volume (Q12).
    Since 0.29.0 a first pass reads each volume's header and sidecar and assesses its brain coverage
    (brain_coverage.assess, one reference per conversion); a partial volume is filed in partial_coverage/<scan type>/
    under its usual name, with its derived copies and .bval/.bvec beside it, and every volume's sidecar gets
    the coverage block.
    Returns (volumes, files, errors, converted series keys, converter versions).
    """
    series_of = series_of or {}
    output.mkdir()
    files, errors, volumes, converted_keys, versions = [], [], 0, set(), set()
    handled = {p.name for p in raw.iterdir() if PHYSIO.search(p.name)}
    niftis = sorted(p for p in raw.iterdir() if p.name.endswith((".nii", ".nii.gz")))
    stems = {_nifti_stem(p) for p in niftis}
    overlays = {p: m for p in niftis if (m := OVERLAY.fullmatch(_nifti_stem(p))) and m[1] in stems
                and not (raw / (_nifti_stem(p) + ".json")).exists()}
    own = [p for p in niftis if p not in overlays]
    sidecars = {_nifti_stem(p): _sidecar(raw / (_nifti_stem(p) + ".json")) for p in own}
    scans = {stem: classify.classify(m.get("SeriesDescription"), m.get("ProtocolName"), m.get("ImageType"))
             for stem, m in ((s, sidecars[s] or {}) for s in sidecars)}
    blocks = coverage_blocks(raw, own, sidecars, scans)
    for nii in niftis:
        if stop is not None and stop.is_set():
            raise InterruptedError("Conversion interrupted")
        if nii in overlays:
            continue
        stem = _nifti_stem(nii)
        meta_path = raw / (stem + ".json")
        metadata = sidecars[stem]
        if metadata is None:
            metadata = {}
            errors.append("Missing/invalid JSON sidecar for volume " + hashlib.sha256(stem.encode()).hexdigest()[:12])
        scan = scans[stem]
        block = blocks.get(stem)
        directory = output / brain_coverage.FOLDER / scan if brain_coverage.is_partial(block) else output / scan
        directory.mkdir(parents=True, exist_ok=True)
        token = hashlib.sha256(stem.encode()).hexdigest()[:16]
        base = f"{sid}_{label}_{scan}_{token}"
        dest = directory / (base + ".nii.gz")
        image_valid = False
        try:
            if dest.exists():
                raise ValueError("Colliding converter output name; original retained")
            nifti.validate_and_gzip(nii, dest)
            image_valid = True
            series_key = series_of.get(stem.split("_", 2)[1], token) if stem.startswith("series_") and "_" in stem[7:] else token
            enriched = nifti.clean_metadata(metadata)
            enriched.update(subject_id=sid, session=label, session_date=label[:8],
                            dicom_study_date=dicom_study_date, scan_type=scan,
                            source_archive_sha256=archive_digest, source_series_key=series_key)
            if block is not None:
                enriched["coverage"] = block
            sidecar = directory / (base + ".json")
            fsutil.atomic_json(sidecar, enriched)
            if description_sidecars is not None and (fields := nifti.descriptions(metadata)):
                description_sidecars[sidecar.relative_to(output).as_posix()] = dict(enriched, **fields)
            handled.update([nii.name, meta_path.name])
            volumes += 1
            converted_keys.add(series_key)
            if metadata.get("ConversionSoftwareVersion"):
                versions.add(str(metadata["ConversionSoftwareVersion"]))
            for suffix in (".bval", ".bvec"):
                companion = raw / (stem + suffix)
                if companion.exists():
                    nifti.check_companion(companion)
                    shutil.copyfile(companion, directory / (base + suffix))
                    handled.add(companion.name)
            for overlay, match in overlays.items():
                if match[1] == stem:
                    nifti.validate_and_gzip(overlay, directory / f"{base}_{match[2]}.nii.gz")
                    handled.add(overlay.name)
        except Exception as e:
            if not image_valid and dest.exists() and nii.name not in handled:
                # Never publish a failed/truncated gzip as a usable volume.
                # A collision belongs to the prior valid volume, so preserve it.
                if "Colliding converter output" not in str(e):
                    dest.unlink()
            errors.append(f"Volume {token}: {type(e).__name__}: {e}")
    unhandled = [p.relative_to(raw).as_posix() for p in raw.rglob("*") if p.is_file() and p.relative_to(raw).as_posix() not in handled]
    if unhandled:
        errors.append(f"{len(unhandled)} unresolved converter artifacts, not published")
    for p in sorted(output.rglob("*")):
        if p.is_file():
            files.append({"name": p.relative_to(output).as_posix(), "size": p.stat().st_size, "sha256": fsutil.sha256(p)})
    return volumes, files, errors, converted_keys, versions


def redact_line(text):
    """One converter output line, with identifying diagnostics omitted and long lines cut."""
    return ("[identifying metadata diagnostic omitted]" if IDENTIFYING.search(text) else text)[:2000]


def _signal_converter(process, kill):
    """Stop the converter: its whole process group on POSIX, the process itself on Windows (Q2)."""
    if os.name == "nt":
        process.kill() if kill else process.terminate()
        return
    try:
        os.killpg(process.pid, signal.SIGKILL if kill else signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass


def run_converter(command, log_path, env, stop, timeout):
    """Run the converter, redacting its output line by line on the way to log_path (P8).

    On POSIX the converter gets its own process group, so stopping it also
    stops the processes it started. Returns (return code, reason): reason is
    "stopped" after a stop or a SIGTERM/SIGKILL death, "timeout" after the
    time limit, and "" when the converter ended by itself.
    """
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                               start_new_session=os.name != "nt")

    def copy_redacted():
        with open(log_path, "w", encoding="utf-8") as log:
            for line in process.stdout:
                log.write(redact_line(line.decode("utf-8", errors="replace").rstrip("\r\n")) + "\n")
                log.flush()

    reader = threading.Thread(target=copy_redacted, daemon=True)
    reader.start()
    started, reason = time.monotonic(), ""
    try:
        while process.poll() is None:
            if stop.wait(0.25) or time.monotonic() - started > timeout:
                reason = "stopped" if stop.is_set() else "timeout"
                _signal_converter(process, kill=False)
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    _signal_converter(process, kill=True)
                    process.wait()
                break
    finally:
        if process.poll() is None:
            _signal_converter(process, kill=True)
            process.wait()
        if os.name != "nt":
            # Remove any helper the converter left running in its group.
            _signal_converter(process, kill=True)
    # A helper that outlives the converter on Windows may hold the pipe open.
    reader.join(timeout=10)
    if not reason and process.returncode in STOP_RETURN_CODES:
        reason = "stopped"
    return process.returncode, reason


def complete_record(entry, canonical):
    """The session's complete conversion at the configured NIfTI root, or None (Q7)."""
    conversion = entry.get("conversion") or {}
    return conversion if conversion.get("status") == "converted" and conversion.get("root") == str(canonical) else None


def files_outside_inventory(folder):
    """Files in a published folder that its inventory does not list (sorted, relative)."""
    listed = {item["name"] for item in fsutil.read_json(Path(folder) / receipts.INVENTORY)["files"]} | CONTROL_FILES
    found = (p.relative_to(folder).as_posix() for p in Path(folder).rglob("*") if p.is_file())
    return sorted(name for name in found if name not in listed)


def revalidate(record, folder):
    """A fresh record for a complete folder restored with new mtimes, or None (Q7).

    The receipt must be the recorded one, every inventory file must hash to its
    recorded value, and no other files may exist.
    """
    try:
        if receipts.receipt_id(folder) != record.get("receipt_id") or files_outside_inventory(folder):
            return None
        for item in fsutil.read_json(folder / receipts.INVENTORY)["files"]:
            path = folder / item["name"]
            if path.stat().st_size != item["size"] or fsutil.sha256(path) != item["sha256"]:
                return None
        return dict(record, **receipts.receipt_info(folder, folder / receipts.RECEIPT, folder / receipts.INVENTORY))
    except (OSError, ValueError, KeyError):
        return None


def _record_failure(event, updated, last_good, status, output, note, path, record, cfg):
    """Record a failed, partial or interrupted attempt, keeping a complete conversion (Q7, P4)."""
    sid, label = updated["subject_id"], updated["label"]
    event.update(outcome="interrupted" if status == "interrupted" else "failed", note=note)
    event["issues"] = [reports.problem(event["clear_issues"][0], "convert", sid, label, note, path)]
    if last_good:
        updated["last_attempt"] = {"status": status, "output": output, "run_id": cfg.run_id, "reason": note}
    else:
        updated["conversion"] = record


def convert_one(entry, cfg, stop):
    sid, label = entry["subject_id"], entry["label"]
    key, issue_key = f"{sid}/{label}", "convert:" + f"{sid}/{label}"
    updated = copy.deepcopy(entry)
    event = {"key": key, "session": updated, "clear_issues": [issue_key], "issues": [], "outcome": "converted"}
    canonical = cfg.niftis / "Subjects" / sid / label
    last_good = complete_record(entry, canonical)
    stage = Path(tempfile.mkdtemp(prefix="convert_", dir=cfg.work))
    raw = stage / "raw"
    raw.mkdir()
    preserve = False
    try:
        if not receipts.fast_valid(entry["extraction"], "extract", cfg.audit):
            raise ValueError("Extracted input changed or is missing; run preparation first")
        if (canonical / receipts.RECEIPT).exists():
            # An explicit reconversion never deletes files people added (Q7), even when state does not
            # record the folder; a folder that is gone is simply rebuilt.
            extra = files_outside_inventory(canonical)
            if extra:
                raise ValueError("Explicit reconversion refused; files not in inventory: " + ", ".join(extra[:20]))
        inventory = fsutil.read_json(entry["extraction"]["inventory"])
        required, excused = receipts.required_series(inventory)
        needed = max(entry.get("pixel_bytes", 0) * 2, entry.get("dicom_bytes", 0) * 2)
        if shutil.disk_usage(stage).free < needed:
            raise ValueError("Insufficient free staging space for this session")
        binary = cfg.dcm2niix_bin
        command = ([sys.executable, binary] if binary.endswith(".py") else [binary]) + CONVERTER_OPTIONS + [
            "-o", str(raw), str(Path(entry["extraction"]["root"]) / "dicom")]
        env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")
        # A report or raw data exported alone (0.33.1): the converter would call it an error to find no image.
        no_images = receipts.no_images(inventory)
        if no_images:
            returncode, reason = 0, ""
        else:
            returncode, reason = run_converter(command, stage / "converter.log", env, stop, cfg.timeout)
            event["detail"] = (stage / "converter.log").read_text(encoding="utf-8", errors="replace")
        if reason == "stopped":
            # After a stop nothing is organized or published; the stage is kept (Q12).
            preserve = True
            note = f"Stopped during conversion; working files retained: {stage}"
            _record_failure(event, updated, last_good, "interrupted", str(stage), note, stage,
                            {"status": "interrupted", "source_sha256": entry["content_sha256"], "output": str(stage)}, cfg)
            return event
        errors = []
        if returncode != 0:
            errors.append("Converter timed out" if reason == "timeout" else f"dcm2niix exited with code {returncode}")
        organized = stage / "organized"
        # Normally one date; several are comma-separated; None when the headers carry no StudyDate.
        dicom_study_date = ",".join(inventory.get("header_dates", [])) or None
        series_of = series_by_image(entry["extraction"]["root"], inventory, stop)
        description_sidecars = {}
        n_volumes, file_list, organize_errors, converted_keys, versions = organize_conversion(
            raw, organized, sid, label, entry["archive_sha256"], dicom_study_date, stop, series_of,
            description_sidecars)
        errors += organize_errors
        if not n_volumes and not no_images:
            errors.append("No valid NIfTI volumes produced")
        coverage = receipts.coverage(required, excused, converted_keys)
        errors += [f"Missing required series: {series_key}" for series_key in coverage["missing"]]
        # --accept-partial: after review, a session in which at least one required (MR image) series
        # converted is published with its errors recorded; excused series alone do not count (SB-27).
        # A timeout is never accepted: its outcome can differ from run to run.
        some_required = set(coverage["converted"]) & set(coverage["required"])
        accepted = errors if errors and some_required and reason != "timeout" and key in cfg.accept_partial else []
        complete = not errors or bool(accepted)
        if complete:
            for item in file_list:
                if stop.is_set():
                    raise InterruptedError
                if item["name"] in description_sidecars:
                    sidecar = organized / item["name"]
                    fsutil.atomic_json(sidecar, description_sidecars[item["name"]])
                    item.update(size=sidecar.stat().st_size, sha256=fsutil.sha256(sidecar))
        provenance = {"package_version": __version__, "run_id": cfg.run_id,
                      "converter": str(Path(shutil.which(binary) or binary).resolve()),
                      "arguments": list(CONVERTER_OPTIONS), "converter_versions": sorted(versions)}
        receipt_id = uuid.uuid4().hex
        fsutil.atomic_json(organized / receipts.INVENTORY, {"files": file_list})
        fsutil.atomic_json(organized / receipts.RECEIPT, {"version": config.SCHEMA_VERSION, "complete": complete,
            "source_sha256": entry["content_sha256"], "receipt_id": receipt_id, "run_id": cfg.run_id,
            "n_volumes": n_volumes, "provenance": provenance, "coverage": coverage, "accepted_errors": accepted,
            **({receipts.SCAN_DESCRIPTIONS: True} if complete else {})})
        destination = canonical if complete else cfg.niftis / ".pending" / sid / label / stage.name
        if complete and destination.exists() and not (destination / receipts.RECEIPT).exists():
            raise ValueError("NIfTI destination is not owned by this pipeline; refusing replacement")
        if stop.is_set():
            raise InterruptedError("Conversion interrupted")
        incoming, aside = fsutil.swap_names(destination)
        intent = recovery.write_intent(cfg.reports, stage="convert", key=key, run_id=cfg.run_id,
            stage_dir=str(stage), destination=str(destination), incoming=str(incoming), previous=str(aside),
            ownership_root=str(cfg.niftis), receipt_id=receipt_id, expected_digest=entry["content_sha256"],
            attempt=not complete)
        cleaned = fsutil.publish_tree(organized, destination, cfg.niftis, incoming, aside)
        if not cleaned:
            # Later runs only retry deleting the previous folder; they never roll it back (SB-16).
            recovery.mark_cleanup_only(cfg.reports, intent)
        record = receipts.conversion_record(destination, "converted" if complete else "partial", n_volumes,
                                            entry["content_sha256"], provenance, coverage, accepted)
        if complete:
            updated["conversion"] = record
            updated.pop("last_attempt", None)
            event["clear_issues"].append("output:" + key)
            # Counts only (0.29.0): one sidecar per volume filed in partial_coverage/.
            partial = sum(item["name"].startswith(brain_coverage.FOLDER + "/") and item["name"].endswith(".json")
                          for item in file_list)
            published = ("no images to convert (a report, raw data or spectroscopy)" if no_images else
                         f"{n_volumes} volumes; accepted with errors: " + "; ".join(accepted) if accepted else
                         f"{n_volumes} volumes; all required series and companions published")
            event["note"] = (published
                             + (f"; {partial} volume(s) in {brain_coverage.FOLDER}/" if partial else "")
                             + ("" if cleaned else f"; previous folder {aside} not deleted yet, later runs retry"))
        else:
            preserve = True
            note = "; ".join(errors) + f"; working files retained: {stage}"
            _record_failure(event, updated, last_good, "partial", str(destination), note, destination, record, cfg)
        uneven = [item["name"] for item in file_list if EQUALIZED.search(item["name"])]
        if uneven:
            event["issues"].append(reports.problem(
                "spacing:" + key, "convert", sid, label,
                f"Uneven slice spacing in {len(uneven)} volume(s); dcm2niix also wrote an evenly resampled _Eq_ "
                "copy. A slice may be missing: check the series", destination))
        else:
            event["clear_issues"].append("spacing:" + key)
        # An open intent makes later runs retry deleting the previous folder.
        event["intents"] = [intent] if cleaned else []
    except Exception as e:
        preserve = True
        status = "interrupted" if stop.is_set() else "failed"
        note = f"{type(e).__name__}: {e}; working files retained: {stage}"
        _record_failure(event, updated, last_good, status, str(stage), note, stage,
                        {"status": status, "source_sha256": entry["content_sha256"], "output": str(stage)}, cfg)
    finally:
        if not preserve:
            fsutil.remove_tree(stage, cfg.work)
    return event


def extraction_matches(entry, conversion, cfg):
    """Whether the current extraction is a valid source for this published conversion."""
    extraction = entry.get("extraction") or {}
    return (conversion.get("source_sha256") == entry["content_sha256"]
            and extraction.get("root") == str(cfg.dicoms / "Subjects" / entry["subject_id"] / entry["label"])
            and receipts.fast_valid(extraction, "extract", cfg.audit))


def plan_description_updates(cfg, state, logger, stop):
    """Queue old publications within the session filter, without requiring the converter binary."""
    updates, unavailable = {}, 0
    blocked = recovery.blocked_keys(state)
    for key, entry in sorted(state.data["sessions"].items()):
        if stop.is_set():
            break
        if cfg.sessions is not None and key not in cfg.sessions:
            continue
        sid, label = entry["subject_id"], entry["label"]
        result = complete_record(entry, cfg.niftis / "Subjects" / sid / label)
        if not result or result.get(receipts.SCAN_DESCRIPTIONS) or key in blocked:
            continue
        if not receipts.fast_valid(result, "convert", False):
            continue
        if extraction_matches(entry, result, cfg):
            updates.setdefault(sid, []).append(dict(entry, add_scan_descriptions=True))
        else:
            unavailable += 1
    if unavailable:
        logger.info("%s conversions left without descriptions: their extraction changed or is missing; "
                    "reconvert them to add them", unavailable)
    return updates


def search_order(count, sampled, keys):
    """Try unsampled objects between different series first, then the other gaps."""
    first, rest = [], []
    for n, start in enumerate(sampled):
        end = sampled[n + 1] if n + 1 < len(sampled) else count
        boundary = end == count or keys.get(start) is None or keys.get(start) != keys.get(end)
        (first if boundary else rest).extend(range(start + 1, end))
    return first + rest


def read_scan_descriptions(root, inventory, wanted, stop):
    """Read one usable header per wanted series, striding through the ZIP member order first."""
    import pydicom

    known = {row["series_key"] for row in inventory["series"]}
    wanted = set(wanted) & known
    files = inventory["files"]
    if not wanted or not files:
        return {}
    dicom_fields = (*nifti.DESCRIPTION_FIELDS[:3], "PerformedProcedureStepDescription")
    tags = ["SeriesInstanceUID", *dicom_fields]
    found, keys = {}, {}

    def sample(i):
        if stop.is_set():
            raise InterruptedError
        try:
            ds = pydicom.dcmread(root / files[i]["name"], force=True, stop_before_pixels=True, specific_tags=tags)
            key = hashlib.sha256(str(ds.get("SeriesInstanceUID") or "").encode()).hexdigest()[:20]
            if key in wanted and key not in found:
                fields = {out: ds.get(tag) for out, tag in zip(nifti.DESCRIPTION_FIELDS, dicom_fields)}
                found[key] = nifti.descriptions(fields)
        except Exception:  # A damaged object may have a readable sibling in its series.
            key = None
        keys[i] = key
        return len(found) == len(wanted)

    step = max(1, len(files) // (4 * len(known)))
    sampled = list(range(0, len(files), step))
    if not any(sample(i) for i in sampled):
        any(sample(i) for i in search_order(len(files), sampled, keys))
    return found


def link_or_copy(source, target):
    """Stage an unchanged file without reading its contents when links are supported."""
    try:
        os.link(source, target)
    except OSError as e:
        unsupported = {errno.EXDEV, errno.EPERM, errno.EMLINK, errno.ENOSYS, errno.ENOTSUP}
        if e.errno not in unsupported and getattr(e, "winerror", None) not in (1, 5, 17, 50, 1142):
            raise
        shutil.copy2(source, target)


def add_scan_descriptions(entry, cfg, stop):
    """Publish new sidecars and control files using the ordinary conversion swap and recovery."""
    sid, label = entry["subject_id"], entry["label"]
    key = f"{sid}/{label}"
    destination = cfg.niftis / "Subjects" / sid / label
    record = complete_record(entry, destination)
    if (not record or record.get(receipts.SCAN_DESCRIPTIONS) or not extraction_matches(entry, record, cfg)
            or not receipts.fast_valid(record, "convert", False)):
        return None
    event = {"key": key}
    stage = destination.with_name(recovery.DESCRIPTION_STAGE + uuid.uuid4().hex[:12])
    intent, publishing = None, False
    try:
        # Leave unowned additions in place, and never migrate a session with missing inventory members.
        inventory = fsutil.read_json(destination / receipts.INVENTORY)
        if files_outside_inventory(destination) or not receipts.adoptable(
                destination, "convert", record["source_sha256"], cfg.audit):
            raise ValueError("Published conversion failed its inventory check")
        sidecars = {}
        for item in inventory["files"]:
            if stop.is_set():
                raise InterruptedError
            name = item["name"]
            if name.endswith(".json"):
                sidecars[name] = fsutil.read_json(fsutil.owned(destination / name, destination))
        extraction = entry["extraction"]
        source_inventory = fsutil.read_json(extraction["inventory"])
        found = read_scan_descriptions(Path(extraction["root"]), source_inventory,
                                       {data.get("source_series_key") for data in sidecars.values()}, stop)
        receipt_id = uuid.uuid4().hex
        receipt = fsutil.read_json(destination / receipts.RECEIPT)
        receipt.update(receipt_id=receipt_id, run_id=cfg.run_id, **{receipts.SCAN_DESCRIPTIONS: True})
        incoming, aside = fsutil.swap_names(destination)
        intent = recovery.write_intent(cfg.reports, stage="convert", key=key, run_id=cfg.run_id,
            stage_dir=str(stage), destination=str(destination), incoming=str(incoming), previous=str(aside),
            ownership_root=str(cfg.niftis), receipt_id=receipt_id, expected_digest=record["source_sha256"],
            attempt=False, description_update=True)
        stage.mkdir()
        files = []
        for item in inventory["files"]:
            if stop.is_set():
                raise InterruptedError
            name = item["name"]
            target = fsutil.owned(stage / name, stage)
            target.parent.mkdir(parents=True, exist_ok=True)
            data = sidecars.get(name)
            fields = found.get(data.get("source_series_key"), {}) if data is not None else {}
            if data is None or (not fields and not (data.keys() & set(nifti.DESCRIPTION_FIELDS))):
                link_or_copy(fsutil.owned(destination / name, destination), target)
            else:
                updated = {k: v for k, v in data.items() if k not in nifti.DESCRIPTION_FIELDS}
                fsutil.atomic_json(target, dict(updated, **fields))
                item = dict(item, size=target.stat().st_size, sha256=fsutil.sha256(target))
            files.append(item)
        fsutil.atomic_json(stage / receipts.INVENTORY, dict(inventory, files=files))
        fsutil.atomic_json(stage / receipts.RECEIPT, receipt)
        if stop.is_set():
            raise InterruptedError
        publishing = True
        cleaned = fsutil.publish_tree(stage, destination, cfg.niftis, incoming, aside, copy_function=link_or_copy)
        # If cleanup failed, let reconciliation adopt or confirm this receipt before retrying cleanup.
        event.update(outcome="descriptions", note="Added scan descriptions",
                     session=dict(entry, conversion=receipts.adopted_conversion(destination, record["source_sha256"])),
                     intents=[intent] if cleaned else [])
    except InterruptedError:
        event.update(outcome="interrupted", note="Stopped while adding scan descriptions")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        event.update(outcome="failed", note=f"Could not add scan descriptions ({type(e).__name__}); will retry")
    finally:
        if intent and not publishing:
            try:
                fsutil.remove_tree(stage, cfg.niftis)
                recovery.clear_intents(cfg.reports, [intent])
            except OSError:
                pass  # Recovery retries cleanup of the staged tree.
    return event


def prepare_blocked(issues):
    """{(subject, session label)} with an open blocking prepare issue: convert holds these sessions (plan_convert),
    and select and summarize count them as held by prepare (0.21.0)."""
    return {(i.get("subject"), i.get("session")) for k, i in issues.items()
            if i.get("stage") == "prepare" and not k.startswith(reports.NONBLOCKING_PREFIXES)}


def plan_convert(cfg, state, ids, pairs, logger):
    tasks, counts = {}, {"cached": 0, "held": 0}
    issues = state.data["issues"]
    blocked = prepare_blocked(issues)
    recovering = recovery.blocked_keys(state)

    def save(event):
        if not cfg.dry_run:
            state.checkpoint(event)

    for key, entry in sorted(state.data["sessions"].items()):
        if cfg.sessions is not None and key not in cfg.sessions:
            continue
        if entry.get("status") != "ready":
            continue
        sid, label, date = entry["subject_id"], entry["label"], entry["date"]
        reason = ""
        if sid not in ids or ((sid, date) not in pairs and not cfg.allow_unlisted_dates):
            reason = UNLISTED
        elif entry.get("extraction", {}).get("root") != str(cfg.dicoms / "Subjects" / sid / label):
            reason = OTHER_ROOT
        elif (sid, label) in blocked:
            reason = PREPARE_PROBLEM
        elif key in recovering:
            reason = RECOVERY_PROBLEM
        elif not receipts.fast_valid(entry["extraction"], "extract", cfg.audit):
            reason = EXTRACTION_CHANGED
        if reason:
            counts["held"] += 1
            logger.warning("Held %s: %s", key, reason)
            save({"issues": [reports.problem("convert:" + key, "convert", sid, label, reason)]})
            continue
        canonical = cfg.niftis / "Subjects" / sid / label
        output_issue, conversion = "output:" + key, entry.get("conversion") or {}
        complete = complete_record(entry, canonical)
        if complete and not cfg.force_reconvert:
            # A complete session is never reconverted automatically (Q7, P10).
            if receipts.fast_valid(complete, "convert", cfg.audit):
                counts["cached"] += 1
                stale = [k for k in ("convert:" + key, output_issue) if k in issues]
                if stale:
                    save({"clear_issues": stale})
                continue
            refreshed = revalidate(complete, canonical) if cfg.audit and cfg.sessions and key in cfg.sessions else None
            if refreshed:
                counts["cached"] += 1
                logger.info("Revalidated %s: every listed file matches; new folder times recorded", key)
                save({"key": key, "session": dict(entry, conversion=refreshed), "clear_issues": [output_issue, "convert:" + key]})
                continue
            counts["held"] += 1
            note = ("Output folder modified or missing; it was not reconverted. Revalidate a restored folder with "
                    "convert --audit --session KEY, or reconvert with --force-reconvert --session KEY")
            logger.warning("Held %s: %s", key, note)
            save({"issues": [reports.problem(output_issue, "convert", sid, label, note, canonical)]})
            continue
        if not complete and not cfg.force_reconvert and (canonical / receipts.RECEIPT).exists():
            # A published folder that state does not record: adopt it or flag it, never replace it (Q7, D6). With
            # --audit every listed file is hashed first, so a damaged file of the recorded size is not adopted (0.21.0).
            if receipts.adoptable(canonical, "convert", entry["content_sha256"], cfg.audit):
                counts["cached"] += 1
                logger.info("Adopted %s: the published folder matches and every listed file is present%s", key,
                            " and hashes to its recorded value" if cfg.audit else "")
                adopted = dict(entry, conversion=receipts.adopted_conversion(canonical, entry["content_sha256"]))
                adopted.pop("last_attempt", None)
                save({"key": key, "session": adopted, "clear_issues": [output_issue, "convert:" + key]})
                continue
            counts["held"] += 1
            note = "Unreferenced output folder that does not match the prepared session; it was not replaced"
            logger.warning("Held %s: %s", key, note)
            save({"issues": [reports.problem(output_issue, "convert", sid, label, note, canonical)]})
            continue
        same = conversion.get("source_sha256") == entry["content_sha256"]
        if (not cfg.force_reconvert and same and conversion.get("status") in ("failed", "partial")
                and not cfg.retry_failed and key not in cfg.accept_partial):
            counts["cached"] += 1
            continue
        tasks.setdefault(sid, []).append(copy.deepcopy(entry))
    return tasks, counts
