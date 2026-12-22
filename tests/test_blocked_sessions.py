"""Sessions that waited for good, and scans that were left out, for a reason that had gone (0.29.3).

A failed upload that was deleted no longer blocks its date; a DICOM object with a private transfer syntax is
extracted; the same series in two uploads of one exam is a duplicate copy; and a reverse b0 downloaded apart from its
DWI is exported as its field map.
"""
import copy
import json

import pydicom
from pydicom.uid import generate_uid
import pytest

from mri_dicom_pipeline.selection import bids, command as selection
from support import archive_objects, call, mr_series, state
from test_bids import GRID, dwi, dwi_volume, reverse_b0
from test_naming import exam as small_exam, sorted_zip, upload
from test_selection import (COMMON, FLAIR, LOCALIZER, STUDY, T1, convert_sessions, exam_export, roles, select)


@pytest.fixture(autouse=True)
def realistic_converter(monkeypatch):
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')


def no_dicom(project, name):
    path = archive_objects(project, name, [b'no DICOM object in here'])
    return path


def call_review(project):
    from test_review_sheet import review
    return review(project, '--roles', 'T1')


# ---- a failed upload -------------------------------------------------------------------------------------------------

def test_a_deleted_failed_upload_no_longer_blocks_its_date(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam_export(
        tmp_path, [(2, '3-pl Localizer', '100000', LOCALIZER), (3, 'SAG 3D T1 BRAVO', '100500', T1)])})
    bad = no_dicom(project, 'S001_20260725_2.zip')
    assert call(project, 'prepare') == 2
    assert state(project)['sessions']['S001/20260725_2']['status'] == 'failed'
    select(project, tmp_path)
    assert roles(project)[('S001', '20260725', 'T1')]['outcome'] == 'source_not_ready'  # it waits for the ZIP
    bad.unlink()
    assert call(project, 'prepare', '--dry-run') == 0
    assert 'S001/20260725_2' in state(project)['sessions']  # a dry run changes nothing
    assert call(project, 'prepare') == 0
    assert 'S001/20260725_2' not in state(project)['sessions']
    assert select(project, tmp_path) == 0
    assert roles(project)[('S001', '20260725', 'T1')]['outcome'] == 'selected'


def test_an_unnamed_replacement_of_a_failed_upload_gets_its_name(project, tmp_path):
    bad = no_dicom(project, 'S001/S001_20260725.zip')
    assert call(project, 'prepare') == 2
    bad.unlink()
    upload(project, 'S001/again.zip', small_exam(tmp_path))
    assert call(project, 'prepare') == 0
    assert set(state(project)['sessions']) == {'S001/20260725'}
    assert sorted_zip(project, 'S001_20260725.zip').exists()


def test_a_prepared_session_is_never_forgotten(project, tmp_path):
    """Its canonical ZIP deleted, or a later attempt failed: the session stays."""
    upload(project, 'S001_20260725.zip', small_exam(tmp_path))
    assert call(project, 'prepare') == 0
    sorted_zip(project, 'S001_20260725.zip').unlink()
    assert call(project, 'prepare') == 0
    assert state(project)['sessions']['S001/20260725']['status'] == 'ready'


# ---- a private transfer syntax ---------------------------------------------------------------------------------------

def test_an_object_with_a_private_transfer_syntax_is_extracted(project, tmp_path):
    objects = []
    for data in mr_series(tmp_path, fields={'StudyDate': '20260725'})[1]:
        path = tmp_path / (generate_uid() + '.dcm')
        path.write_bytes(data)
        ds = pydicom.dcmread(path)
        ds.file_meta.TransferSyntaxUID = '1.2.840.113619.5.2'  # GE's
        ds.save_as(path, implicit_vr=False, little_endian=True)
        objects.append(path.read_bytes())
    archive_objects(project, 'S001_20260725.zip', objects)
    assert call(project, 'prepare') == 0, state(project)['issues']
    assert state(project)['sessions']['S001/20260725']['status'] == 'ready'


# ---- one series in two uploads ---------------------------------------------------------------------------------------

def test_a_series_in_both_uploads_of_an_exam_is_a_duplicate_copy(project, tmp_path, converter):
    """The archive kept the UIDs: a first ZIP with the T1 only, then one with the whole exam."""
    study, frame, series_uid = generate_uid(), generate_uid(), generate_uid()
    t1 = []
    for data in exam_export(tmp_path, [(3, 'SAG 3D T1 BRAVO', '100500', T1)]):
        path = tmp_path / (generate_uid() + '.dcm')
        path.write_bytes(data)
        ds = pydicom.dcmread(path)
        ds.StudyInstanceUID, ds.FrameOfReferenceUID, ds.SeriesInstanceUID = study, frame, series_uid
        ds.save_as(path, enforce_file_format=True)
        t1.append(path.read_bytes())
    flair = mr_series(tmp_path, slices=10, study=study, description='SAG 3D FLAIR', series_number=5, rows=10,
                      columns=10, fields=dict(COMMON, FrameOfReferenceUID=frame, AcquisitionTime='101000',
                                              SeriesTime='101000', **FLAIR, **STUDY))[1]
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': t1, 'S001_20260725_2.zip': t1 + flair})
    assert select(project, tmp_path) == 0
    found = roles(project)[('S001', '20260725', 'T1')]
    assert (found['outcome'], found['decided_by'], found['n_candidates']) == ('selected', 'duplicate_copy', '2')
    assert roles(project)[('S001', '20260725', 'FLAIR')]['outcome'] == 'selected'
    assert call_review(project) == 0  # the review sheet reads the same records


def record(key, **fields):
    return {key: dict({'series_key': key, 'series_number': 3, 'acq_rel_s': 0.0, 'series_rel_s': 0.0,
                       'bolus_rel_s': None, 'sitting_key': 'K', 't0_after_study_s': 0.0, 'ref_series_keys': []}, **fields)}


def test_visit_series_keeps_one_record_per_session_for_a_repeated_key():
    first = {**record('t1'), **record('mpr', ref_series_keys=['t1'])}
    second = {**record('t1'), **record('mpr2', ref_series_keys=['t1'])}
    merged = selection.visit_series([first, second])
    assert len(merged) == 4 and {r['series_key'] for r in merged.values()} == set(merged)
    parts = {k: r['visit_part'] for k, r in merged.items()}
    copies = [k for k in merged if k.split('@')[0] == 't1']
    assert sorted(parts[k] for k in copies) == [0, 1] and 't1' in copies
    # A reformat points to the series of its own session.
    second_t1 = next(k for k in copies if parts[k] == 1)
    assert merged['mpr']['ref_series_keys'] == ['t1'] and merged['mpr2']['ref_series_keys'] == [second_t1]
    assert second['mpr2']['ref_series_keys'] == ['t1']  # the cached records are not changed


# ---- a field map from another ZIP ------------------------------------------------------------------------------------

def field_map(**fields):
    main = dwi()
    target = dwi_volume(main)
    b0 = reverse_b0(main)
    target.series = dict(target.series, visit_part=0, visit_sitting=0)
    b0.series = dict(copy.deepcopy(b0.series), **fields)
    return bids._fieldmap_problem(b0, {'status': 'standard', 'volume': target}, lambda v: GRID)


def test_a_reverse_b0_from_another_zip_of_the_exam_is_a_field_map():
    """Each export of an exam renames its frame of reference (rules revision 7), as for duplicates and links."""
    assert field_map(for_hash='F2', visit_part=1, visit_sitting=0) == ''
    assert field_map(for_hash='F1', visit_part=0, visit_sitting=0) == ''
    assert field_map(for_hash='F2', visit_part=0, visit_sitting=0) == 'grid_mismatch'  # one session, two frames
    assert field_map(for_hash='F2', visit_part=1, visit_sitting=1) == 'grid_mismatch'  # two exams
    assert json.dumps(GRID)
