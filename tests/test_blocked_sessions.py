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

from mri_dicom_pipeline.selection import bids, command as selection, identity, rules
from support import archive_objects, call, mr_series, state
from test_bids import GRID, dwi, dwi_volume, reverse_b0
import test_selection_rules as cases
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


# ---- two uploads of one exam that share more than one series ----------------------------------------------------------

def uploaded(part, spec, folder, number=None, **fields):
    """A volume of upload part of one sitting. Its file differs in each upload; same() says the images are equal."""
    r, grads, pe = spec if isinstance(spec, tuple) else (spec, None, None)
    r = dict(copy.deepcopy(r), visit_part=part, visit_sitting=0, for_hash=f'F{part}', **fields)
    r['ref_series_keys'] = [f'{key}@{part}' for key in r.get('ref_series_keys') or ()]
    r['series_key'] = f"{r['series_key']}@{part}"
    v = cases.vol(r, folder, grads=grads, pe=pe)
    v.relpath = v.relpath.replace('20260725/', f'20260725_{part + 1}/', 1)
    return v


def analyzed(volumes, same=True, overrides=None):
    series = {v.series['series_key']: v.series for v in volumes}
    session = identity.analyze(series, volumes)
    decisions, fates, _ = rules.decide_session(session, rules.load_profile(), overrides,
                                               same_image=lambda a, b: same)
    return session, decisions, {v.series['series_key']: fates[v]['fate'] for v in volumes}


def adc_of(source, key='adc', number=11):
    return dict(copy.deepcopy(source), series_key=key, series_number=number, ref_series_keys=[source['series_key']],
                image_type=['DERIVED', 'PRIMARY', 'ADC'])


@pytest.mark.parametrize('salt', range(6))
def test_a_map_follows_its_source_whichever_copy_is_selected(salt):
    """The DWI alone, then the whole exam: the pick between the copies is by a hash, the map is in one upload."""
    source = cases.dwi()
    volumes = [uploaded(0, source, 'DWI'), uploaded(1, source, 'DWI'), uploaded(1, adc_of(source[0]), 'ADC')]
    volumes[0].relpath = volumes[0].relpath.replace('.nii.gz', f'{salt}.nii.gz')
    _, decisions, fates = analyzed(volumes)
    assert decisions['DWI']['decided_by'] == 'duplicate_copy'
    assert (decisions['ADC']['outcome'], decisions['ADC']['decided_by']) == ('selected', 'follows_source')
    assert fates['adc@1'] == 'selected_derived'


@pytest.mark.parametrize('salt', range(4))
@pytest.mark.parametrize('dwi_parts', [(1,), (0, 1)])
def test_copies_of_one_map_are_one_map(dwi_parts, salt):
    source = cases.dwi()
    volumes = [uploaded(part, source, 'DWI') for part in dwi_parts]
    volumes += [uploaded(part, adc_of(source[0]), 'ADC') for part in (0, 1)]
    volumes[-2].series['ref_series_keys'] = [volumes[0].series['series_key']]
    volumes[-1].relpath = volumes[-1].relpath.replace('.nii.gz', f'{salt}.nii.gz')
    _, decisions, fates = analyzed(volumes)
    assert decisions['ADC']['outcome'] == 'selected', decisions['ADC']['reasons']
    assert sorted([fates['adc@0'], fates['adc@1']]) == ['alternative', 'selected_derived']
    _, decisions, _ = analyzed(volumes, same=False)  # two different maps, as before
    assert decisions['ADC']['outcome'] == 'review_required'


def test_two_maps_of_one_upload_still_go_to_review():
    source = cases.dwi()
    volumes = [uploaded(0, source, 'DWI'), uploaded(0, adc_of(source[0]), 'ADC'),
               uploaded(0, adc_of(source[0], 'adc2', 12), 'ADC')]
    assert analyzed(volumes)[1]['ADC']['reasons'] == ['multiple_derived_for_source']


def test_a_processed_swi_image_is_copied_once():
    mag, _ = cases.swi_parts()
    processed = dict(copy.deepcopy(mag), series_key='proc', series_number=12, ref_series_keys=['swi'],
                     image_type=['DERIVED', 'PRIMARY', 'SWI'])
    both = [uploaded(part, r, 'SWI') for part in (0, 1) for r in (mag, processed)]
    _, decisions, fates = analyzed(both)
    assert decisions['SWI']['decided_by'] == 'duplicate_copy'
    assert sorted([fates['proc@0'], fates['proc@1']]) == ['alternative', 'selected_derived']
    for alone in (0, 1):  # in one upload only, whichever copy of the SWI is selected
        kept = [v for v in both if v.series['series_key'] != f'proc@{1 - alone}']
        assert analyzed(kept)[2][f'proc@{alone}'] == 'selected_derived'


def test_a_reverse_b0_in_both_uploads_is_one_field_map():
    main = cases.dwi()
    b0 = cases.dwi('b0', 8, dirs=0, b=0, pe='j')
    volumes = [uploaded(0, main, 'DWI'), uploaded(0, b0, 'DWI'), uploaded(1, b0, 'DWI')]
    _, decisions, fates = analyzed(volumes)
    assert decisions['DWI']['outcome'] == 'selected'
    assert (fates['b0@0'], fates['b0@1']) == ('companion', 'excluded')  # the one of the DWI's own upload
    volumes = [uploaded(1, main, 'DWI'), uploaded(0, b0, 'DWI')]
    assert analyzed(volumes)[2]['b0@0'] == 'companion'  # the only one


def test_both_copies_of_a_post_contrast_t1_are_post():
    """The only evidence is a reformat's description, and the reformat is in one upload."""
    post = cases.ge_t1('post', 8, acq_rel_s=900.0)
    reformat = cases.reformat_of(post, 'mpr', 9, desc_phase='post', ref_series_keys=['post'])
    volumes = [uploaded(0, post, 'T1'), uploaded(1, cases.ge_t1('pre', 3), 'T1'), uploaded(1, post, 'T1'),
               uploaded(1, reformat, 'T1')]
    session, decisions, fates = analyzed(volumes)
    assert {a.primary.series['series_key']: a.role for a in session.acquisitions} == {
        'post@0': 'T1_POST', 'post@1': 'T1_POST', 'pre@1': 'T1'}
    assert decisions['T1']['outcome'] == 'selected' and fates['pre@1'] == 'selected'
    assert decisions['T1_POST']['decided_by'] == 'duplicate_copy'


def test_two_uploads_never_share_a_file_name():
    """The converter names a file after its series, so the same series in two uploads has one token."""
    def part(k):
        volumes = [{'relpath': f'Subjects/S001/{k}/LOCALIZER/x_{token}.nii.gz', 'token': token,
                    'sidecar': {'source_series_key': 'loc'}} for token in ('aa', f'b{k}')]
        return {'c': k}, record('loc'), volumes, True
    parts = [part(0), part(1)]
    _, _, records, _ = selection.merge_visit(parts)
    tokens = [r['token'] for r in records]
    assert len(set(tokens)) == 4 and tokens[:2] == ['aa', 'b0'] and tokens[3] == 'b1'
    assert selection.merge_visit(parts)[2] == records and parts[1][2][0]['token'] == 'aa'  # the cache is unchanged
    assert [r['token'] for r in selection.merge_visit(parts[:1])[2]] == ['aa', 'b0']
