"""Synthetic integration tests. Never reads or modifies research archives."""
import csv
import json
from pathlib import Path
import sys
import time
import threading
import zipfile
from datetime import date, timedelta

import pydicom
import pytest

from mri_dicom_pipeline import classify, config, convert, fsutil, locks, nifti, prepare
from mri_dicom_pipeline.state import State
from support import archive, call, dicom_bytes, set_aside_path, state


def test_prepare_incremental_and_suffix(project, tmp_path, monkeypatch):
    data = dicom_bytes(tmp_path)
    archive(project, 'batch/S001/S001_20260725.zip', data)
    archive(project, 'S001_20260725_2.zip', data)
    assert call(project, 'prepare') == 0
    s = state(project)
    assert set(s['sessions']) == {'S001/20260725', 'S001/20260725_2'}
    assert (project/'DicomUploads/SubjectsSorted/S001/S001_20260725.zip').exists()
    assert list((project/'DicomExtracted/Subjects/S001/20260725/dicom').glob('*.dcm'))
    assert not list((project/'DicomExtracted').rglob('*.jpg'))
    def forbidden(*args, **kwargs):
        raise AssertionError('Unchanged run attempted a hash/header read')
    monkeypatch.setattr(fsutil, 'sha256', forbidden)
    monkeypatch.setattr(prepare, 'extract_archive', forbidden)
    assert call(project, 'prepare') == 0


def test_duplicates_are_set_aside_and_conflicts_cached(project, tmp_path, monkeypatch):
    """A copy of a prepared session (the same archive, or the same objects repacked) is set aside in DUPLICATES
    (0.8.0); different contents are held, and the hold is cached."""
    data = dicom_bytes(tmp_path)
    archive(project, 'S001_20260725.zip', data)
    assert call(project, 'prepare') == 0
    duplicate = archive(project, 'new_batch/S001_20260725.zip', data)
    assert call(project, 'prepare') == 0
    assert not duplicate.exists() and set_aside_path(project, duplicate, 'DUPLICATES').exists()
    repack = project/'DicomUploads/Uploads/repack/S001_20260725.zip'
    repack.parent.mkdir()
    with zipfile.ZipFile(repack, 'w') as z:
        z.writestr('different_wrapper/new_filename', data)
    assert call(project, 'prepare') == 0
    # One subject folder in DUPLICATES/ (0.20.0): the second copy with this name takes ' (2)' there.
    assert not repack.exists() and set_aside_path(project, repack, 'DUPLICATES').with_name(
        'S001_20260725 (2).zip').exists()
    changed = archive(project, 'conflict/S001_20260725.zip', dicom_bytes(tmp_path, 7))
    assert call(project, 'prepare') == 2
    assert set_aside_path(project, changed).exists()  # held for review, and cached there
    monkeypatch.setattr(prepare, 'prepare_one', lambda *a: pytest.fail('Cached conflict retried'))
    assert call(project, 'prepare') == 2


def test_dry_run_writes_nothing_and_bad_names_held(project, tmp_path, caplog):
    archive(project, 'S001_072526.zip', dicom_bytes(tmp_path))
    before = {p.relative_to(project) for p in project.rglob('*')}
    assert call(project, 'prepare', '--dry-run') == 2
    assert '1 held for review' in caplog.text
    assert before == {p.relative_to(project) for p in project.rglob('*')}
    assert call(project, 'prepare') == 2
    # Only the root's lock file (Q13) may exist; nothing was extracted.
    assert [p.name for p in (project/'DicomExtracted').glob('*')] == ['.mri_dicom_pipeline.lock']


def test_conversion_companions_and_fast_rerun(project, tmp_path, converter, monkeypatch):
    archive(project, 'S001_20260725_2.zip', dicom_bytes(tmp_path))
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0
    output = project/'Niftis/Subjects/S001/20260725_2'
    assert len(list(output.rglob('*.nii.gz'))) == 1
    assert len(list(output.rglob('*.bval'))) == 1
    assert len(list(output.rglob('*.bvec'))) == 1
    meta = json.loads(next((output/'ADC').glob('*.json')).read_text())
    assert meta['scan_type'] == 'ADC' and meta['session'] == '20260725_2'
    # NIfTI header text passes through by design (Q10); test_conversion.py covers it.
    for p in output.rglob('*'):
        if p.is_file() and not p.name.endswith('.nii.gz'):
            assert b'FAKE_PRIVATE' not in p.read_bytes()
    assert 'FAKE_PRIVATE' not in (project/'Reports/latest_convert.log').read_text()
    monkeypatch.setattr(convert, 'convert_one', lambda *a: pytest.fail('Unchanged conversion ran'))
    monkeypatch.setattr(pydicom, 'dcmread', lambda *a, **k: pytest.fail('Cached conversion read headers'))
    assert call(project, 'convert', '--dcm2niix-bin', 'missing-on-purpose') == 0


def test_partial_outputs_retained_and_retry(project, tmp_path, converter, monkeypatch):
    archive(project, 'S001_20260725.zip', dicom_bytes(tmp_path))
    assert call(project, 'prepare') == 0
    monkeypatch.setenv('FAKE_CONVERTER_EXIT', '1')
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 2
    assert list((project/'Niftis/.pending').rglob('*.nii.gz'))
    assert not (project/'Niftis/Subjects/S001/20260725').exists()
    monkeypatch.delenv('FAKE_CONVERTER_EXIT')
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 2
    assert call(project, 'convert', '--dcm2niix-bin', converter, '--retry-failed') == 0
    assert state(project)['sessions']['S001/20260725']['conversion']['status'] == 'converted'


def test_deleted_dicom_reextracted_and_deleted_nifti_flagged(project, tmp_path, converter):
    archive(project, 'S001_20260725.zip', dicom_bytes(tmp_path))
    assert call(project, 'prepare') == 0
    next((project/'DicomExtracted').rglob('*.dcm')).unlink()
    assert call(project, 'prepare') == 0
    assert list((project/'DicomExtracted').rglob('*.dcm'))
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0
    next((project/'Niftis/Subjects').rglob('*.nii.gz')).unlink()
    # A complete session is flagged, never reconverted automatically (Q7).
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 2
    assert not list((project/'Niftis/Subjects').rglob('*.nii.gz'))
    assert 'output:S001/20260725' in state(project)['issues']


def test_output_root_override_does_not_reuse_other_root(project, tmp_path, converter):
    archive(project, 'S001_20260725.zip', dicom_bytes(tmp_path))
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0
    alternate = project/'AlternativeNiftis'
    assert call(project, 'convert', '--output-root', alternate, '--dcm2niix-bin', converter) == 0
    assert len(list(alternate.rglob('*.nii.gz'))) == 1


def test_lock_and_pending_journal_recovery(project):
    with locks.ProjectLock(project/'.mri_dicom_pipeline.lock'):
        with pytest.raises(RuntimeError):
            with locks.ProjectLock(project/'.mri_dicom_pipeline.lock'):
                pass
    s = State(project/'Reports')
    s.checkpoint({'key':'S001/20260725','session':{'status':'failed'}})
    recovered = State(project/'Reports')
    assert recovered.data['sessions']['S001/20260725']['status'] == 'failed'


def test_path_traversal_member_cannot_escape(project, tmp_path):
    data = dicom_bytes(tmp_path)
    p = archive(project, 'S001_20260725.zip', data)
    with zipfile.ZipFile(p, 'a') as z:
        z.writestr('../../escape.dcm', data)
    assert call(project, 'prepare') == 0
    assert not (project/'escape.dcm').exists()
    # The extra member repeats the first object byte for byte, so it is stored once (Q20).
    assert state(project)['sessions']['S001/20260725']['n_dicom'] == 1
    inventory = json.loads((project/'DicomExtracted/Subjects/S001/20260725/.inventory.json').read_text())
    assert inventory['repeated_identical'] == 1


def test_failed_archive_not_retried_until_requested(project, monkeypatch):
    p = project/'DicomUploads/Uploads/S001_20260725.zip'
    p.parent.mkdir(parents=True)
    p.write_bytes(b'broken ZIP')
    assert call(project, 'prepare') == 2
    original = prepare.prepare_one
    monkeypatch.setattr(prepare, 'prepare_one', lambda *a: pytest.fail('Unchanged failure retried'))
    assert call(project, 'prepare') == 2
    monkeypatch.setattr(prepare, 'prepare_one', original)
    assert call(project, 'prepare', '--retry-failed') == 2


def test_zero_output_is_not_success(project, tmp_path):
    archive(project, 'S001_20260725.zip', dicom_bytes(tmp_path))
    assert call(project, 'prepare') == 0
    converter = tmp_path/'empty_converter.py'
    converter.write_text('raise SystemExit(0)')
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 2
    assert state(project)['sessions']['S001/20260725']['conversion']['status'] == 'partial'


def test_interrupted_preparation_remains_resumable(project, tmp_path):
    p = archive(project, 'S001_20260725.zip', dicom_bytes(tmp_path))
    cfg = config.configure(config.config_parser('prepare').parse_args(['--project-root',str(project)]), 'prepare')
    cfg.work.mkdir()
    stop = threading.Event()
    stop.set()
    result = prepare.prepare_one((p,'S001','20260725','20260725',fsutil.signature(p)), None, cfg, stop)
    assert result['source']['outcome'] == 'interrupted'
    assert result['session']['status'] == 'interrupted'
    assert p.exists()
    assert call(project, 'prepare') == 0


def test_sequence_categories_and_truncated_nifti(tmp_path):
    assert classify.classify('AX Diffusion_ADC') == 'ADC'
    assert classify.classify('SAGITTAL T1 VOLUME POST') == 'T1_POST'
    assert classify.classify('AXIAL SWI',image_type='ORIGINAL\\PRIMARY\\M') == 'SWI'
    assert classify.classify('AXIAL SWI',image_type=['ORIGINAL','PRIMARY','P']) == 'SWI_PHASE'
    invalid = tmp_path/'invalid.nii'
    invalid.write_bytes(b'not an image')
    with pytest.raises(ValueError):
        nifti.validate_and_gzip(invalid,tmp_path/'invalid.nii.gz')


def test_new_batch_only_processes_new_session(project, tmp_path, monkeypatch):
    archive(project, 'S001_20260725.zip', dicom_bytes(tmp_path))
    assert call(project, 'prepare') == 0
    archive(project, 'S001_20260801.zip', dicom_bytes(tmp_path, fields={'StudyDate': '20260801'}))
    original = prepare.prepare_one
    calls = []
    def record(candidate, *args):
        calls.append(candidate[3])
        return original(candidate, *args)
    monkeypatch.setattr(prepare, 'prepare_one', record)
    assert call(project, 'prepare') == 0
    assert calls == ['20260801']


def test_1000_cached_sessions_do_not_read_scan_contents(project, monkeypatch, capsys):
    """Metadata fixtures deliberately contain no readable image payloads.

    This isolates the scale of repeat-run bookkeeping from first-run processing.
    A content read or converter call is a test failure, independent of timing.
    """
    s = State(project/'Reports')
    dates = [(date(2020, 1, 1) + timedelta(days=i)).strftime('%Y%m%d') for i in range(1000)]
    with (project/'sessions.csv').open('w', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['subject_id','scan_date'])
        writer.writerows(['S001', d] for d in dates)
    for d in dates:
        zip_path = project/'DicomUploads/SubjectsSorted/S001'/f'S001_{d}.zip'
        zip_path.parent.mkdir(parents=True, exist_ok=True)
        zip_path.write_bytes(b'cached archive; must not be opened')
        data_root = project/'DicomExtracted/Subjects/S001'/d
        out_root = project/'Niftis/Subjects/S001'/d
        for root in (data_root, out_root):
            root.mkdir(parents=True)
            (root/'.pipeline_complete.json').write_text('{}')
        (out_root/'.pipeline_complete.json').write_text(json.dumps({"receipt_id": d, "scan_descriptions": True}))
        (out_root/'.inventory.json').write_text('{"files":[]}')
        def cached_receipt(root):
            return dict(version=config.SCHEMA_VERSION, root=str(root), receipt=str(root/'.pipeline_complete.json'),
                        receipt_signature=fsutil.signature(root/'.pipeline_complete.json'),
                        directories={str(root):root.stat().st_mtime_ns}, inventory=str(root/'.inventory.json'))
        conv = cached_receipt(out_root)
        conv.update(status='converted', output=str(out_root), n_volumes=20, source_sha256=d,
                    receipt_id=d, scan_descriptions=True)
        s.data['sessions'][f'S001/{d}'] = dict(subject_id='S001', date=d, label=d, status='ready',
            archive=str(zip_path), archive_signature=fsutil.signature(zip_path), archive_sha256=d,
            content_sha256=d, extraction=cached_receipt(data_root), conversion=conv, n_dicom=3000, n_series=20)
        s.data['sources'][str(zip_path)] = dict(path=str(zip_path), signature=fsutil.signature(zip_path),
            key=f'S001/{d}', outcome='prepared', against=d, version=config.SCHEMA_VERSION)
    s.flush()
    def forbidden(*a, **k):
        pytest.fail('Cached run attempted to read/process scan contents')
    monkeypatch.setattr(fsutil, 'sha256', forbidden)
    monkeypatch.setattr(prepare, 'prepare_one', forbidden)
    monkeypatch.setattr(convert, 'convert_one', forbidden)
    monkeypatch.setattr(convert, 'add_scan_descriptions', forbidden)
    monkeypatch.setattr(pydicom, 'dcmread', forbidden)
    start = time.perf_counter()
    assert call(project, 'prepare') == 0
    prepare_time = time.perf_counter()-start
    start = time.perf_counter()
    assert call(project, 'convert', '--dcm2niix-bin', 'not-needed-for-cached-work') == 0
    conversion_time = time.perf_counter()-start
    with capsys.disabled():
        print(f'\n1000 cached sessions: prepare={prepare_time:.3f}s convert={conversion_time:.3f}s; zero archive hashes/header reads/converter calls')


def test_dry_run_names_the_work_it_would_do(project, tmp_path, converter, caplog):
    """Guide: --dry-run plans only; it lists each session it would prepare or convert."""
    archive(project, 'S001_20260725.zip', dicom_bytes(tmp_path))
    assert call(project, 'prepare', '--dry-run') == 0
    assert 'WOULD prepare S001/20260725' in caplog.text
    assert call(project, 'prepare') == 0
    caplog.clear()
    assert call(project, 'convert', '--dry-run', '--dcm2niix-bin', converter) == 0
    assert 'WOULD convert S001/20260725' in caplog.text


def test_failed_preparation_gives_convert_nothing_to_do(project, tmp_path, converter):
    """A session whose preparation failed has no convert work item and no convert: issue."""
    upload = project / 'DicomUploads/Uploads/S001_20260725.zip'
    upload.parent.mkdir(parents=True)
    upload.write_bytes(b'not a zip')
    assert call(project, 'prepare') == 2
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 2  # the prepare: issue is still open
    assert not [key for key in state(project)['issues'] if key.startswith('convert:')]
