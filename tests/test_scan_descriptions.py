"""Private scan sidecars, conversion upgrades and inventories, on synthetic projects."""

import csv
import json
import os
from pathlib import Path
import shutil
import signal
import zipfile

import pydicom
from pydicom.uid import generate_uid
import pytest

from mri_dicom_pipeline import convert, fsutil, nifti, prepare, receipts, runner, scan_info
from mri_dicom_pipeline.selection import metadata
from support import archive_objects, call, run_with_crash, state
from test_export import run_export
from test_selection import FLAIR, KEY, T1, old_release, roles, rows, run_release, select, series

DESCRIPTION = {
    "SeriesDescription": "AX T1 MPRAGE", "ProtocolName": "MPRAGE synthetic protocol",
    "StudyDescription": "Synthetic Study A", "ProcedureStepDescription": "Synthetic Step A",
}
FOLDER = Path("Niftis") / "Subjects" / KEY
SUBJECT_CSV = FOLDER.parent / scan_info.NAME
COMBINED = Path("Niftis") / scan_info.NAME
CACHE = Path("Reports/.selection_cache") / (KEY + ".json")


@pytest.fixture(autouse=True)
def converter_options(monkeypatch):
    monkeypatch.setenv("FAKE_CONVERTER_DIMS", "1")
    monkeypatch.setenv("FAKE_CONVERTER_SCANNER", "1")
    # 12 mm voxels: the 10-voxel series measure 120 mm, so none is partial (0.29.0) and each stays in its type folder.
    monkeypatch.setenv("FAKE_CONVERTER_GEOMETRY", "12")
    monkeypatch.setenv("FAKE_CONVERTER_PRINT_DESCRIPTIONS", "1")


def objects(tmp, date="20260725", second_study=False, empty=False):
    study, frame = generate_uid(), generate_uid()
    tags = dict(StudyDate=date, StudyDescription=" Synthetic Study A ",
                PerformedProcedureStepDescription=" Synthetic Step A ")
    if empty:
        return series(tmp, study, frame, 3, "  ", "100500", dict(T1, StudyDate=date), protocol="  ")
    first = series(tmp, study, frame, 3, " AX T1 MPRAGE ", "100500", dict(T1, **tags),
                   protocol=" MPRAGE synthetic protocol ")
    if second_study:
        study = generate_uid()
        tags.update(StudyDescription="Synthetic Study B", PerformedProcedureStepDescription="Synthetic Step B")
    return first + series(tmp, study, frame, 10, "SAG FLAIR", "101000", dict(FLAIR, **tags),
                          protocol="FLAIR synthetic protocol")


def convert_project(project, converter, *extra):
    return call(project, "convert", "--dcm2niix-bin", converter, *extra)


def start(project, tmp, converter, *, empty=False, skipped_member=False):
    data = objects(tmp, empty=empty)
    source = archive_objects(project, "S001_20260725.zip", data[:-1] if skipped_member else data)
    if skipped_member:
        with zipfile.ZipFile(source, "a") as archive:
            archive.writestr("exam/final.bin", data[-1])
    assert call(project, "prepare") == 0
    assert convert_project(project, converter) == 0


def legacy(project, tmp, converter, monkeypatch, **options):
    """Write the 0.22.0 sidecar and receipt shapes through the normal publish path."""
    write = fsutil.atomic_json

    def old_receipt(path, data, *args, **kwargs):
        if Path(path).name == receipts.RECEIPT and receipts.SCAN_DESCRIPTIONS in data:
            data = dict(data)
            del data[receipts.SCAN_DESCRIPTIONS]
        return write(path, data, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(convert, "__version__", "0.22.0")
        m.setattr(nifti, "descriptions", lambda raw: {})
        m.setattr(fsutil, "atomic_json", old_receipt)
        start(project, tmp, converter, **options)
    assert receipts.SCAN_DESCRIPTIONS not in receipt(project)


def receipt(project):
    return fsutil.read_json(project / FOLDER / receipts.RECEIPT)


def sidecars(project):
    return {raw["SeriesNumber"]: raw for path in (project / FOLDER).glob("*/*.json")
            if (raw := fsutil.read_json(path))}


def images(project):
    return {p.relative_to(project).as_posix(): (p.read_bytes(), p.stat().st_ino)
            for p in (project / FOLDER).rglob("*.nii.gz")}


def scan_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        assert tuple(reader.fieldnames) == scan_info.COLUMNS
        return list(reader)


def fail_read(*_args, **_kw):
    pytest.fail("Unexpected read")


@pytest.mark.parametrize("empty", [False, True])
def test_new_conversion_takes_raw_descriptions_and_writes_scan_csv(project, tmp_path, converter, empty):
    start(project, tmp_path, converter, empty=empty)
    assert receipt(project)[receipts.SCAN_DESCRIPTIONS] is True
    kept = sidecars(project)
    assert nifti.descriptions(kept[3]) == ({} if empty else DESCRIPTION)
    if not empty:
        assert kept[10]["SeriesDescription"] == "SAG FLAIR"
        assert kept[10]["ProcedureStepDescription"] == DESCRIPTION["ProcedureStepDescription"]
    subject = project / SUBJECT_CSV
    body = subject.read_bytes()
    assert body.startswith(b"\xef\xbb\xbf") and body.endswith(b"\r\n")
    assert b"\n" not in body.replace(b"\r\n", b"")
    scans = scan_rows(subject)
    assert scan_rows(project / COMBINED) == scans
    assert {scan["file"] for scan in scans} == {Path(f).relative_to("Niftis").as_posix() for f in images(project)}
    assert [scan["series_number"] for scan in scans] == (["3"] if empty else ["3", "10"])
    assert scans[0]["subject_id"] == "S001" and scans[0]["session"] == "20260725"
    assert scans[0]["image_type"] == r"ORIGINAL\PRIMARY\OTHER"
    assert [scans[0][k] for k in ("tr_ms", "te_ms", "ti_ms", "flip_deg")] == ["6", "2.4", "450", "13.0"]
    assert [scans[0][k] for k in ("voxel_mm", "matrix", "n_volumes")] == ["12 × 12 × 12", "10 × 10 × 10", "1"]
    assert [scans[0][k] for k in ("coverage_mm", "partial_coverage")] == ["120 × 120 × 120", ""]
    assert [scans[0][k] for k in ("model", "field_strength_t")] == ["SIGNA Premier", "3.0"]
    if not empty:
        log = project / "Reports/latest_convert.log"
        assert any(" INFO dcm2niix: " in line and all(value in line for value in DESCRIPTION.values())
                   for line in log.read_text(encoding="utf-8").splitlines())
        for data in (project / "Reports").rglob("*"):
            if data.is_file():
                content = data.read_bytes()
                if data == log:
                    content = b"\n".join(line for line in content.splitlines() if b" INFO dcm2niix: " not in line)
                assert all(value.encode() not in content for value in DESCRIPTION.values())


def test_upgrade_matches_series_and_keeps_images_and_cache(project, tmp_path, converter, monkeypatch):
    env = old_release(tmp_path, "efab561", "0.22.0")
    archive_objects(project, "S001_20260725.zip", objects(tmp_path, second_study=True))
    run_release(env, tmp_path, "prepare", project, "--accept-multi-study", KEY)
    run_release(env, tmp_path, "convert", project, "--dcm2niix-bin", converter)
    assert receipts.SCAN_DESCRIPTIONS not in receipt(project)
    assert select(project, tmp_path, "--publish") in (0, 2)
    original_cache = (project / CACHE).read_bytes()
    old_cache = json.loads(original_cache)
    old_images, old_receipt = images(project), receipt(project)
    manifest = project / "Selected/Subjects/S001/20260725/selection.json"
    old_selection = manifest.read_bytes()
    reads, dcmread = [], pydicom.dcmread

    def count(*a, **kw):
        reads.append(kw["specific_tags"])
        return dcmread(*a, **kw)

    link = tmp_path / "link-test"
    try:
        os.link(project / next(iter(old_images)), link)
    except OSError:
        hard_links = False
    else:
        hard_links = True
        link.unlink()
    with monkeypatch.context() as m:
        m.setattr(pydicom, "dcmread", count)
        if hard_links:
            m.setattr(shutil, "copy2", fail_read)
        assert convert_project(project, "missing-converter", "--session", KEY) == 0
    assert len(reads) == 6  # 20 objects, two in-order series, stride 2 until the second series
    assert {k: v[0] for k, v in images(project).items()} == {k: v[0] for k, v in old_images.items()}
    if hard_links:
        assert images(project) == old_images
    changed = receipt(project)
    assert changed["receipt_id"] != old_receipt["receipt_id"] and changed[receipts.SCAN_DESCRIPTIONS]
    assert changed["provenance"] == old_receipt["provenance"]
    assert receipts.fast_valid(state(project)["sessions"][KEY]["conversion"], "convert", True)
    assert "output:" + KEY not in state(project)["issues"]
    assert nifti.descriptions(sidecars(project)[3]) == DESCRIPTION
    assert sidecars(project)[10]["StudyDescription"] == "Synthetic Study B"
    assert sidecars(project)[10]["ProcedureStepDescription"] == "Synthetic Step B"
    assert {row["study_description"] for row in scan_rows(project / COMBINED)} == {
        "Synthetic Study A", "Synthetic Study B"}

    monkeypatch.setattr(metadata, "read_series", fail_read)
    assert select(project, tmp_path, "--publish") in (0, 2)
    new_cache = fsutil.read_json(project / CACHE)
    assert json.dumps(new_cache["series"]) == json.dumps(old_cache["series"])
    assert new_cache["conversion_receipt_id"] == changed["receipt_id"]
    assert manifest.read_bytes() != old_selection
    assert any(nifti.descriptions(fsutil.read_json(p)) == DESCRIPTION
               for p in (project / "Selected/Subjects/S001").glob("*/*/*.json"))
    (project / CACHE).write_bytes(original_cache)
    assert summarize(project, tmp_path) == 0
    assert fsutil.read_json(project / CACHE) == new_cache
    monkeypatch.setattr(pydicom, "dcmread", fail_read)
    before = (project / SUBJECT_CSV).stat().st_mtime_ns
    monkeypatch.setattr(scan_info, "rows_for_session", fail_read)
    assert convert_project(project, "missing-converter") == 0
    assert (project / SUBJECT_CSV).stat().st_mtime_ns == before
    assert receipt(project) == changed


def summarize(project, tmp):
    return runner.main("summarize", ["--project-root", str(project), "--summary-root", str(tmp / "summaries"),
                                     "--no-plots"])


@pytest.mark.parametrize("point", [
    "description-intent", "staged", "copying", "moved-aside", "swapped", "journaled", "index-rotated",
])
def test_upgrade_recovers_after_publish_crash(project, tmp_path, converter, monkeypatch, point):
    legacy(project, tmp_path, converter, monkeypatch)
    old = images(project)
    options = ("--dcm2niix-bin", str(converter))
    assert run_with_crash(project, "convert", point, *options) == 137
    if point in ("moved-aside", "swapped"):
        assert select(project, tmp_path) == 2
        assert {line["reasons"] for line in roles(project).values()} == {"recovery_open"}
        assert summarize(project, tmp_path) == 0
        [sessions] = (tmp_path / "summaries").glob("*/data/pipeline_uploads.csv")
        assert {line["reason"] for line in rows(sessions)} == {"recovery_open"}
    assert convert_project(project, "missing-converter") == 0
    assert receipts.fast_valid(state(project)["sessions"][KEY]["conversion"], "convert", True)
    assert receipt(project)[receipts.SCAN_DESCRIPTIONS]
    assert "output:" + KEY not in state(project)["issues"]
    assert {k: v[0] for k, v in images(project).items()} == {k: v[0] for k, v in old.items()}
    assert scan_rows(project / SUBJECT_CSV)[0]["series_description"] == DESCRIPTION["SeriesDescription"]
    assert not any(p.name.startswith((".descriptions_", ".incoming_", ".previous_"))
                   for p in (project / FOLDER.parent).iterdir())


def test_first_conversion_crash_is_recovery_open(project, tmp_path, converter):
    archive_objects(project, "S001_20260725.zip", objects(tmp_path))
    assert call(project, "prepare") == 0
    assert run_with_crash(project, "convert", "staged", "--dcm2niix-bin", str(converter)) == 137
    assert select(project, tmp_path) == 2
    assert {line["reasons"] for line in roles(project).values()} == {"recovery_open"}


def test_upgrade_respects_session_filter(project, tmp_path, converter, monkeypatch):
    archive_objects(project, "S001_20260801.zip", objects(tmp_path, date="20260801"))
    legacy(project, tmp_path, converter, monkeypatch)
    second = project / FOLDER.with_name("20260801") / receipts.RECEIPT
    original = second.read_bytes()
    assert convert_project(project, "missing-converter", "--session", KEY) == 0
    assert receipt(project)[receipts.SCAN_DESCRIPTIONS]
    assert second.read_bytes() == original
    scans = scan_rows(project / COMBINED)
    assert any(row["series_description"] for row in scans if row["session"] == "20260725")
    assert all(not row["series_description"] for row in scans if row["session"] == "20260801")
    assert convert_project(project, "missing-converter") == 0
    assert fsutil.read_json(second)[receipts.SCAN_DESCRIPTIONS]


def test_upgrade_stops_and_resumes(project, tmp_path, converter, monkeypatch):
    archive_objects(project, "S001_20260801.zip", objects(tmp_path, date="20260801"))
    legacy(project, tmp_path, converter, monkeypatch)
    real = convert.add_scan_descriptions

    def stop_after_first(entry, cfg, stop):
        result = real(entry, cfg, stop)
        signal.raise_signal(signal.SIGINT)
        stop.set()
        return result

    with monkeypatch.context() as m:
        m.setattr(convert, "add_scan_descriptions", stop_after_first)
        assert convert_project(project, "missing-converter") == 130
    assert receipt(project)[receipts.SCAN_DESCRIPTIONS]
    second = project / FOLDER.with_name("20260801") / receipts.RECEIPT
    assert not fsutil.read_json(second).get(receipts.SCAN_DESCRIPTIONS)
    assert convert_project(project, "missing-converter") == 0
    assert fsutil.read_json(second)[receipts.SCAN_DESCRIPTIONS]


def test_old_conversion_with_missing_extraction_stays_untouched(project, tmp_path, converter, monkeypatch, capsys):
    legacy(project, tmp_path, converter, monkeypatch)
    old = receipt(project)
    shutil.rmtree(project / "DicomExtracted/Subjects" / KEY)
    monkeypatch.setattr(pydicom, "dcmread", fail_read)
    assert convert_project(project, "missing-converter") == 2
    assert receipt(project) == old and not old.get(receipts.SCAN_DESCRIPTIONS)
    assert "1 conversions left without descriptions: their extraction changed or is missing" in capsys.readouterr().out
    assert all(not row[key] for row in scan_rows(project / COMBINED) for key in scan_info.DESCRIPTION_COLUMNS)


def test_old_conversion_with_changed_extraction_stays_untouched(project, tmp_path, converter, monkeypatch, capsys):
    legacy(project, tmp_path, converter, monkeypatch, skipped_member=True)
    old = receipt(project)
    monkeypatch.setattr(prepare, "SKIP_EXT", prepare.SKIP_EXT - {".bin"})
    assert call(project, "prepare", "--force-reextract") == 0
    assert old["source_sha256"] != state(project)["sessions"][KEY]["content_sha256"]
    with monkeypatch.context() as m:
        m.setattr(pydicom, "dcmread", fail_read)
        assert convert_project(project, "missing-converter") == 0
    assert receipt(project) == old
    assert "1 conversions left without descriptions" in capsys.readouterr().out
    assert all(not row[key] for row in scan_rows(project / COMBINED) for key in scan_info.DESCRIPTION_COLUMNS)
    assert convert_project(project, converter, "--force-reconvert", "--session", KEY) == 0
    assert scan_rows(project / COMBINED)[0]["series_description"] == DESCRIPTION["SeriesDescription"]


def test_migration_completes_when_one_series_cannot_be_read(project, tmp_path, converter, monkeypatch):
    legacy(project, tmp_path, converter, monkeypatch)
    original = pydicom.dcmread

    def unreadable(path, **kwargs):
        if int(path.stem) > 10:
            raise OSError("unreadable header")
        return original(path, **kwargs)

    monkeypatch.setattr(pydicom, "dcmread", unreadable)
    assert convert_project(project, "missing-converter") == 0
    assert receipt(project)[receipts.SCAN_DESCRIPTIONS]
    assert nifti.descriptions(sidecars(project)[3]) == DESCRIPTION and not nifti.descriptions(sidecars(project)[10])


def test_export_omits_all_four_descriptions_from_an_updated_visit(project, tmp_path, converter, monkeypatch):
    legacy(project, tmp_path, converter, monkeypatch)
    assert select(project, tmp_path, "--bids", "--publish") == 0
    assert convert_project(project, "missing-converter") == 0
    assert select(project, tmp_path, "--bids", "--publish") == 0
    root = project / "BIDS"
    published = list(root.glob("sub-*/ses-*/anat/*T1w.json"))
    assert len(published) == 1 and nifti.descriptions(fsutil.read_json(published[0])) == DESCRIPTION
    assert run_export(tmp_path, root) == 0
    copies = list((tmp_path / "out").glob("sub-*/ses-*/anat/*T1w.json"))
    assert len(copies) == 1 and not (set(nifti.DESCRIPTION_FIELDS) & fsutil.read_json(copies[0]).keys())


def test_scan_csv_refreshes_changes_repairs_and_removals(project, tmp_path, converter, monkeypatch):
    monkeypatch.setenv("FAKE_CONVERTER_OVERLAY", "1")
    start(project, tmp_path, converter)
    subject = project / SUBJECT_CSV
    assert len(scan_rows(subject)) == 4  # the derived masks get their own rows
    assert scan_rows(subject)[0]["series_description"] == scan_rows(subject)[1]["series_description"]
    archive_objects(project, "S001_20260801.zip", objects(tmp_path, date="20260801"))
    with (project / "sessions.csv").open("a", newline="") as f:
        csv.writer(f).writerow(["7702", "7/25/2026"])
    archive_objects(project, "7702_20260725.zip", objects(tmp_path, empty=True))
    assert call(project, "prepare") == 0
    monkeypatch.delenv("FAKE_CONVERTER_OVERLAY")
    assert convert_project(project, converter) == 0
    other = project / SUBJECT_CSV.parent.with_name("7702") / scan_info.NAME
    assert len(scan_rows(subject)) == 6
    assert scan_rows(project / COMBINED) == sorted(scan_rows(subject) + scan_rows(other), key=scan_info.row_order)
    original = subject.stat().st_mtime_ns
    assert convert_project(project, converter, "--force-reconvert", "--session", KEY) == 0
    assert len(scan_rows(subject)) == 4 and subject.stat().st_mtime_ns != original
    subject.write_bytes(b"corrupt")
    assert convert_project(project, "missing-converter") == 0 and len(scan_rows(subject)) == 4
    archive_objects(project, "S001_20260725_2.zip", objects(tmp_path))
    assert call(project, "prepare") == 0
    monkeypatch.setenv("FAKE_CONVERTER_EXIT", "1")
    assert convert_project(project, converter, "--session", KEY + "_2") == 2
    pending = list((project / "Niftis/.pending" / (KEY + "_2")).glob("*/*/*.json"))
    assert pending and all(not nifti.descriptions(fsutil.read_json(p)) for p in pending)
    assert {row["session"] for row in scan_rows(project / COMBINED)} == {"20260725", "20260801"}
    before = (project / COMBINED).stat().st_mtime_ns
    shutil.rmtree(project / FOLDER)
    assert convert_project(project, "missing-converter", "--dry-run") == 2
    assert len(scan_rows(subject)) == 4 and (project / COMBINED).stat().st_mtime_ns == before
    assert convert_project(project, "missing-converter") == 2
    assert {row["session"] for row in scan_rows(subject)} == {"20260801"}
    shutil.rmtree(project / FOLDER.with_name("20260801"))
    assert convert_project(project, "missing-converter") == 2
    assert not subject.exists() and scan_rows(project / COMBINED) == scan_rows(other)


def test_description_search_reads_gaps_between_series_first():
    assert convert.search_order(12, [0, 4, 8], {0: "a", 4: "a", 8: "c"}) == [5, 6, 7, 9, 10, 11, 1, 2, 3]
    assert convert.search_order(12, [0, 4, 8], {0: "a", 4: None, 8: "a"}) == [1, 2, 3, 5, 6, 7, 9, 10, 11]
