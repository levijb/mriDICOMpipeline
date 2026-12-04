"""The select command end to end with the fake converter (design: scan selection, 10.2-10.4)."""
import csv
import gzip
import hashlib
import inspect
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

from pydicom.uid import generate_uid
import pytest

from mri_dicom_pipeline import convert, fsutil, locks, runner
from mri_dicom_pipeline.selection import command as selection, metadata as selection_metadata
from support import archive_objects, call, mr_series, run_with_crash

KEY = 'S001/20260725'
SELECTED = 'Selected/Subjects/S001/20260725'
COMMON = {'Manufacturer': 'GE MEDICAL SYSTEMS', 'ManufacturerModelName': 'SIGNA Premier', 'MagneticFieldStrength': 3.0,
          'AcquisitionMatrix': [0, 10, 10, 0], 'InPlanePhaseEncodingDirection': 'ROW',
          'ImageType': ['ORIGINAL', 'PRIMARY', 'OTHER']}
T1 = {'MRAcquisitionType': '3D', 'ScanningSequence': ['GR'], 'SequenceVariant': ['SS'], 'ScanOptions': ['IR_GEMS'],
      'RepetitionTime': 6.0, 'EchoTime': 2.4, 'InversionTime': 450.0, 'FlipAngle': 13.0}
FLAIR = {'MRAcquisitionType': '3D', 'ScanningSequence': ['SE', 'IR'], 'RepetitionTime': 6000.0, 'EchoTime': 120.0,
         'InversionTime': 1700.0, 'FlipAngle': 90.0}
T2 = {'MRAcquisitionType': '2D', 'ScanningSequence': ['SE'], 'RepetitionTime': 7000.0, 'EchoTime': 100.0,
      'FlipAngle': 90.0, 'SliceThickness': 4.0}
DIRECTIONS = [(1, 0, 0), (0, 1, 0), (0, 0, 1), (0.707, 0.707, 0), (0.707, 0, 0.707), (0, 0.707, 0.707)]
DWI = {'MRAcquisitionType': '2D', 'ScanningSequence': ['EP', 'SE'], 'RepetitionTime': 8000.0, 'EchoTime': 85.0,
       'FlipAngle': 90.0, 'ImageComments': json.dumps({
           'bval': [0] + [1000] * 6, 'bvec': [[0] + [d[i] for d in DIRECTIONS] for i in range(3)],
           'sidecar': {'PhaseEncodingDirection': 'j-'}})}
# Synthetic series are 10 x 10 x 10 mm, so the coverage screen is switched off.
TEST_PROFILE = {'roles': {role: {'min_extent_mm': None} for role in ('T1', 'T1_POST', 'T2', 'FLAIR')}}


@pytest.fixture(autouse=True)
def realistic_converter(monkeypatch):
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')


def series(tmp_path, study, frame, number, description, time, fields, slices=10, positions=None, protocol=None):
    f = dict(COMMON, FrameOfReferenceUID=frame, AcquisitionTime=time, SeriesTime=time, **fields)
    if protocol:
        f['ProtocolName'] = protocol
    return mr_series(tmp_path, slices=slices, study=study, positions=positions, fields=f, description=description,
                     series_number=number, rows=10, columns=10)[1]


def exam(tmp_path, extra=(), protocol=None, t2=True):
    """A GE-like exam: localizer, 3D T1 with a reformat, 3D FLAIR, 2D T2, DWI with 6 directions."""
    study, frame = generate_uid(), generate_uid()
    objects = series(tmp_path, study, frame, 2, '3-pl Localizer', '100000',
                     {'ImageType': ['ORIGINAL', 'PRIMARY', 'LOCALIZER']}, slices=3)
    objects += series(tmp_path, study, frame, 3, 'SAG 3D T1 BRAVO', '100500', T1, protocol=protocol)
    objects += series(tmp_path, study, frame, 300, 'AX T1 PRE REFORMAT', '100500',
                      dict(T1, ImageType=['DERIVED', 'SECONDARY', 'REFORMATTED', 'AVERAGE']))
    objects += series(tmp_path, study, frame, 5, 'SAG 3D FLAIR', '101000', FLAIR)
    if t2:
        objects += series(tmp_path, study, frame, 7, 'AX T2 FSE', '101500', T2, positions=[i * 4.0 for i in range(10)])
    objects += series(tmp_path, study, frame, 9, 'AX DWI', '102000', DWI)
    for number, description, time, fields in extra:
        objects += series(tmp_path, study, frame, number, description, time, fields)
    return objects


def convert_sessions(project, tmp_path, converter, sessions):
    for name, objects in sessions.items():
        archive_objects(project, name, objects)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0


def write_profile(tmp_path, data=TEST_PROFILE):
    path = tmp_path / 'profile.json'
    path.write_text(json.dumps(data))
    return path


def select(project, tmp_path, *extra):
    return runner.main('select', ['--project-root', str(project), '--profile', str(write_profile(tmp_path)),
                                  *map(str, extra)])


def rows(path):
    with Path(path).open(newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def roles(project, output='Selected'):
    return {(r['subject_id'], r['session'], r['role']): r for r in rows(project / output / 'selection.csv')}


def tree(root):
    return sorted(p.relative_to(root).as_posix() for p in Path(root).rglob('*') if p.is_file())


def digest(root):
    return {p: hashlib.sha256((root / p).read_bytes()).hexdigest() for p in tree(root)}


def test_select_reports_and_publishes_one_acquisition_per_folder(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path)})
    before = {name: digest(project / name) for name in ('DicomExtracted', 'Niftis')}
    state_before = digest(project / 'Reports/.state')
    assert select(project, tmp_path, '--publish') == 0
    decided = roles(project)
    assert decided[('S001', '20260725', 'T1')]['outcome'] == 'selected'
    assert decided[('S001', '20260725', 'T1')]['decided_by'] == 'only_eligible'
    assert decided[('S001', '20260725', 'FLAIR')]['outcome'] == 'selected'
    assert decided[('S001', '20260725', 'T2')]['outcome'] == 'selected_fallback'
    assert decided[('S001', '20260725', 'T2')]['tier'] == '2d_clinical'
    assert decided[('S001', '20260725', 'DWI')]['outcome'] == 'selected'
    assert decided[('S001', '20260725', 'DWI')]['n_dirs'] == '6'
    assert decided[('S001', '20260725', 'LOCALIZER')]['outcome'] == 'kept_all'
    assert decided[('S001', '20260725', 'SWI')]['outcome'] == 'missing'
    assert decided[('S001', '20260725', 'T1')]['contrast_evidence'] == 'reformat_description'  # from 'PRE'
    assert 'contrast_presumed_pre' in decided[('S001', '20260725', 'FLAIR')]['warnings']
    volumes = rows(project / 'Selected/selection_volumes.csv')
    assert {v['fate'] for v in volumes if v['role'] == 'T1'} == {'selected', 'reformat'}
    out = project / SELECTED
    files = tree(out)
    folders = {f.rsplit('/', 1)[0] for f in files if '/' in f}
    assert folders == {'T1', 'FLAIR', 'T2', 'DWI', 'LOCALIZER'}  # no extras unless asked for
    assert sum(f.startswith('T1/') and f.endswith('.nii.gz') for f in files) == 1
    assert {Path(f).suffix for f in files if f.startswith('DWI/')} == {'.gz', '.json', '.bval', '.bvec'}
    assert {'selection.json', '.pipeline_complete.json', '.inventory.json'} <= set(files)
    assert {v['selected_path'] == '' for v in volumes if v['fate'] == 'reformat'} == {True}
    assert select(project, tmp_path, '--publish', '--extras') == 0
    volumes = rows(project / 'Selected/selection_volumes.csv')
    assert {f.rsplit('/', 1)[0] for f in tree(out) if '/' in f} == {'T1', 'OTHER/T1', 'FLAIR', 'T2', 'DWI', 'LOCALIZER'}
    # Every NIfTI is a byte copy of its source; each sidecar adds the selection fields.
    for v in volumes:
        copy = out / v['selected_path']
        assert copy.read_bytes() == (project / 'Niftis' / v['source']).read_bytes()
        sidecar = json.loads(copy.with_name(copy.name[:-7] + '.json').read_text())
        assert sidecar['selection_fate'] == v['fate'] and sidecar['source_nifti'] == v['source']
    # Nothing upstream changed.
    assert {name: digest(project / name) for name in ('DicomExtracted', 'Niftis')} == before
    assert digest(project / 'Reports/.state') == state_before


def test_rerun_uses_the_cache_and_changes_nothing(project, tmp_path, converter, monkeypatch, capsys):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path)})
    assert select(project, tmp_path, '--publish') == 0
    first = {name: (project / 'Selected' / name).read_bytes() for name in ('selection.csv', 'selection_volumes.csv')}
    published = digest(project / SELECTED)
    import pydicom
    monkeypatch.setattr(pydicom, 'dcmread', lambda *a, **k: pytest.fail('cached rerun read a DICOM header'))
    monkeypatch.setattr(gzip, 'open', lambda *a, **k: pytest.fail('cached rerun opened a NIfTI'))
    capsys.readouterr()
    assert select(project, tmp_path, '--publish') == 0
    log = capsys.readouterr().out
    assert 'cached=1' in log and 'unchanged=1' in log
    assert {name: (project / 'Selected' / name).read_bytes() for name in first} == first
    assert digest(project / SELECTED) == published


def test_dry_run_writes_nothing(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path)})
    reports_before = tree(project / 'Reports')
    assert select(project, tmp_path, '--publish', '--dry-run') == 0
    assert not (project / 'Selected').exists()
    assert tree(project / 'Reports') == reports_before


def test_subject_list_and_output_root_outside_the_project(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path),
                                                    'S002_20260725.zip': exam(tmp_path)})
    listing = tmp_path / 'ids.csv'
    listing.write_text('subject_id\nS002\n\nS999\n')
    output = tmp_path / 'ProjectX'
    assert select(project, tmp_path, '--subjects', listing, '--output-root', output, '--publish') == 0
    assert {r['subject_id'] for r in rows(output / 'selection.csv')} == {'S002'}
    assert (output / 'Subjects/S002/20260725/T1').is_dir() and not (output / 'Subjects/S001').exists()
    assert not (project / 'Selected').exists()
    listing.write_text('subject_id\nS 1\n')
    assert select(project, tmp_path, '--subjects', listing, '--output-root', output) == 2
    assert select(project, tmp_path, '--output-root', project / 'Niftis' / 'inside') == 2


def test_3d_only_leaves_the_2d_folder_empty_and_says_why(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path)})
    assert select(project, tmp_path, '--publish', '--3d-only') == 0
    t2 = roles(project)[('S001', '20260725', 'T2')]
    assert t2['outcome'] == 'no_eligible_candidate' and t2['reasons'] == 'not_3d(1)'
    assert roles(project)[('S001', '20260725', 'DWI')]['outcome'] == 'selected'
    out = project / SELECTED
    assert not (out / 'T2').exists() and not (out / 'OTHER').exists()
    assert select(project, tmp_path, '--publish', '--3d-only', '--extras') == 0
    assert not (out / 'T2').exists() and list((out / 'OTHER/T2').glob('*.nii.gz'))


def test_review_then_override_republishes(project, tmp_path, converter):
    repeat = [(11, 'SAG 3D T1 BRAVO', '103000', T1)]
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path, extra=repeat)})
    assert select(project, tmp_path, '--publish', '--extras') == 2
    t1 = roles(project)[('S001', '20260725', 'T1')]
    assert t1['outcome'] == 'review_required' and t1['reasons'] == 'repeat_needs_review'
    out = project / SELECTED
    assert not (out / 'T1').exists() and len(list((out / 'OTHER/T1').glob('*.nii.gz'))) == 3
    receipt = json.loads((out / '.pipeline_complete.json').read_text())
    (project / 'selection_overrides.csv').write_text(
        'subject_id,session,role,action,candidate_id,note\n'
        f'S001,20260725,T1,choose,{t1["rule_recommendation"]},reviewer picked the later scan\n')
    assert select(project, tmp_path, '--publish') == 0
    t1 = roles(project)[('S001', '20260725', 'T1')]
    assert (t1['outcome'], t1['decided_by']) == ('selected', 'override')
    assert len(list((out / 'T1').glob('*.nii.gz'))) == 1
    assert json.loads((out / '.pipeline_complete.json').read_text())['receipt_id'] != receipt['receipt_id']
    assert 'reviewer picked' not in (project / 'Selected/selection.csv').read_text()


def copy_exam(tmp_path):
    """The exam plus series 1003, a copy of the T1 (series 3): same frame of reference, time and geometry."""
    return exam(tmp_path, extra=[(1003, 'SAG 3D T1 BRAVO', '100500', T1)])


def t1_volumes(project):
    return {v['series_number']: v for v in rows(project / 'Selected/selection_volumes.csv')
            if v['role'] == 'T1' and v['kind'] == 'native'}


@pytest.mark.parametrize('mark', ['header', 'voxels'])
def test_duplicate_copies_are_compared_by_their_files(project, tmp_path, converter, monkeypatch, capsys, mark):
    """Copies whose files differ only in header text are selected automatically, the lower series; copies whose
    voxels differ go to review. Either way select reads both files, on every run (rules revision 4)."""
    monkeypatch.setenv('FAKE_CONVERTER_COPY_MARK', mark)
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': copy_exam(tmp_path)})
    capsys.readouterr()
    assert select(project, tmp_path, '--publish', '--extras') == (0 if mark == 'header' else 2)
    assert 'Duplicate copies: 1 pair(s) of files compared, 2 file(s) read' in capsys.readouterr().out
    t1, volumes = roles(project)[('S001', '20260725', 'T1')], t1_volumes(project)
    assert volumes['3']['duplicate_of'] == volumes['1003']['acquisition_id']
    assert (project / 'Niftis' / volumes['3']['source']).read_bytes() != \
        (project / 'Niftis' / volumes['1003']['source']).read_bytes()
    assert t1['rule_recommendation'] == volumes['3']['acquisition_id']
    out = project / SELECTED
    if mark == 'header':
        assert (t1['outcome'], t1['decided_by'], t1['series_numbers'], t1['reasons']) == \
            ('selected', 'duplicate_copy', '3', '')
        assert 'duplicate_copy_tiebreak' in t1['warnings'].split(';') and volumes['1003']['fate'] == 'alternative'
        [published] = (out / 'T1').glob('*.nii.gz')
        assert published.read_bytes() == (project / 'Niftis' / volumes['3']['source']).read_bytes()
    else:
        assert (t1['outcome'], t1['reasons'], t1['decided_by']) == ('review_required', 'duplicate_copies_differ', '')
        assert not (out / 'T1').exists() and {volumes[n]['fate'] for n in ('3', '1003')} == {'pending_review'}
    assert select(project, tmp_path, '--publish', '--extras') == (0 if mark == 'header' else 2)
    log = capsys.readouterr().out
    assert 'Duplicate copies: 1 pair(s) of files compared, 2 file(s) read' in log and 'unchanged=1' in log


def test_choose_rows_written_for_duplicate_reviews_still_apply(project, tmp_path, converter, monkeypatch):
    """duplicate_policy review gives today's duplicate_series review; a choose row naming its rule_recommendation
    still names a candidate once the default policy selects the copies itself (candidate IDs do not depend on
    the rules)."""
    monkeypatch.setenv('FAKE_CONVERTER_COPY_MARK', 'header')
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': copy_exam(tmp_path)})
    profile = tmp_path / 'review.json'
    profile.write_text(json.dumps(dict(TEST_PROFILE, duplicate_policy='review')))
    assert runner.main('select', ['--project-root', str(project), '--profile', str(profile)]) == 2
    t1 = roles(project)[('S001', '20260725', 'T1')]
    assert (t1['outcome'], t1['reasons'], t1['rule_recommendation']) == \
        ('review_required', 'duplicate_series', t1_volumes(project)['3']['acquisition_id'])
    (project / 'selection_overrides.csv').write_text(
        f'subject_id,session,role,action,candidate_id\nS001,20260725,T1,choose,{t1["rule_recommendation"]}\n')
    assert select(project, tmp_path, '--publish') == 0
    after = roles(project)[('S001', '20260725', 'T1')]
    assert (after['outcome'], after['decided_by'], after['candidate_id'], after['reasons']) == \
        ('selected', 'override', t1['rule_recommendation'], '')


def test_select_always_passes_a_file_comparer_to_the_rules(project, tmp_path, converter, monkeypatch):
    """Without a comparer only identical files could match (rules.decide_session); select always gives one."""
    real, seen = selection.rules.decide_session, []

    def spy(*args, **kwargs):
        seen.append(inspect.signature(real).bind(*args, **kwargs).arguments.get('same_image'))
        return real(*args, **kwargs)

    monkeypatch.setattr(selection.rules, 'decide_session', spy)
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': first_study(tmp_path),
                                                    'S001_20260725_2.zip': second_study(tmp_path),
                                                    'S002_20260725.zip': exam(tmp_path)})
    assert select(project, tmp_path) == 0
    assert len(seen) == 2 and all(callable(same_image) for same_image in seen)


def test_invalid_override_row_aborts(project, tmp_path, converter, capsys):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path)})
    (project / 'selection_overrides.csv').write_text('subject_id,session,role,action,candidate_id\n'
                                                     'S001,20260725,T1,pick,abcdefabcdef\n')
    assert select(project, tmp_path) == 2
    assert 'row 2' in capsys.readouterr().err
    assert not (project / 'Selected/selection.csv').exists()


def test_added_files_block_an_update(project, tmp_path, converter):
    repeat = [(11, 'SAG 3D T1 BRAVO', '103000', T1)]
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path, extra=repeat)})
    assert select(project, tmp_path, '--publish') == 2
    out = project / SELECTED
    (out / 'analysis_notes.txt').write_text('mine')
    t1 = roles(project)[('S001', '20260725', 'T1')]
    (project / 'selection_overrides.csv').write_text(
        f'subject_id,session,role,action,candidate_id\nS001,20260725,T1,choose,{t1["rule_recommendation"]}\n')
    published = digest(out)
    assert select(project, tmp_path, '--publish') == 2
    assert digest(out) == published
    (out / 'analysis_notes.txt').unlink()
    assert select(project, tmp_path, '--publish') == 0


def test_folder_without_a_receipt_is_never_replaced(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path)})
    out = project / SELECTED
    out.mkdir(parents=True)
    (out / 'someone_elses.nii.gz').write_bytes(b'x')
    assert select(project, tmp_path, '--publish') == 2
    assert tree(out) == ['someone_elses.nii.gz']


def test_sessions_not_ready(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path)})
    archive_objects(project, 'S002_20260725.zip', exam(tmp_path))
    assert call(project, 'prepare') == 0
    assert select(project, tmp_path) == 0  # an unconverted session alone does not need attention
    later = roles(project)[('S002', '20260725', 'T1')]
    assert (later['outcome'], later['reasons']) == ('source_not_ready', 'not_converted')
    extra = project / 'Niftis/Subjects/S001/20260725/T1/added.txt'
    extra.write_text('x')
    assert select(project, tmp_path) == 2
    assert roles(project)[('S001', '20260725', 'T1')]['reasons'] == 'output_modified'


# ---- sessions on one date are one visit (owner request, 2026-11-19) ---------------------------------------------

def first_study(tmp_path):
    """A morning exam: localizer and 3D T1."""
    study, frame = generate_uid(), generate_uid()
    return (series(tmp_path, study, frame, 2, '3-pl Localizer', '090000',
                   {'ImageType': ['ORIGINAL', 'PRIMARY', 'LOCALIZER']}, slices=3)
            + series(tmp_path, study, frame, 3, 'SAG 3D T1 BRAVO', '090500', T1))


def second_study(tmp_path, extra=()):
    """An afternoon exam, a different study: 3D FLAIR and 2D T2 (series numbers restart)."""
    study, frame = generate_uid(), generate_uid()
    objects = series(tmp_path, study, frame, 3, 'SAG 3D FLAIR', '140500', FLAIR)
    objects += series(tmp_path, study, frame, 5, 'AX T2 FSE', '141000', T2, positions=[i * 4.0 for i in range(10)])
    for number, description, time, fields in extra:
        objects += series(tmp_path, study, frame, number, description, time, fields)
    return objects


def test_two_sessions_on_one_date_are_one_visit(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': first_study(tmp_path),
                                                    'S001_20260725_2.zip': second_study(tmp_path)})
    assert select(project, tmp_path, '--publish') == 0
    decided = roles(project)
    assert {(s, label) for s, label, _ in decided} == {('S001', '20260725')}
    t1, flair = decided[('S001', '20260725', 'T1')], decided[('S001', '20260725', 'FLAIR')]
    assert t1['sessions'] == flair['sessions'] == '20260725;20260725_2'
    assert t1['outcome'] == flair['outcome'] == 'selected'
    assert '/20260725/' in t1['source'] and '/20260725_2/' in flair['source']
    assert decided[('S001', '20260725', 'T2')]['outcome'] == 'selected_fallback'
    assert not (project / 'Selected/Subjects/S001/20260725_2').exists()
    out = project / SELECTED
    assert {f.split('/', 1)[0] for f in tree(out) if '/' in f} == {'LOCALIZER', 'T1', 'FLAIR', 'T2'}
    assert [s['session'] for s in json.loads((out / 'selection.json').read_text())['sessions']] == \
        ['20260725', '20260725_2']
    receipt = json.loads((out / '.pipeline_complete.json').read_text())
    assert receipt['sessions'] == ['20260725', '20260725_2'] and len(set(receipt['source_receipt_ids'])) == 2
    assert {v['session'] for v in rows(project / 'Selected/selection_volumes.csv')} == {'20260725'}


def test_same_modality_in_both_sessions_is_a_repeat_and_overrides_name_the_date(project, tmp_path, converter):
    # The first scan of its study: a lower series number and an earlier time than the morning T1 within its study.
    later_t1 = [(2, 'SAG 3D T1 BRAVO', '140000', T1)]
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': first_study(tmp_path),
                                                    'S001_20260725_2.zip': second_study(tmp_path, later_t1)})
    assert select(project, tmp_path) == 2
    t1 = roles(project)[('S001', '20260725', 'T1')]
    assert (t1['outcome'], t1['reasons']) == ('review_required', 'repeat_needs_review')
    volumes = {v['candidate_id']: v for v in rows(project / 'Selected/selection_volumes.csv') if v['role'] == 'T1'}
    assert '/20260725_2/' in volumes[t1['rule_recommendation']]['source']  # the later session's scan
    earlier = next(c for c, v in volumes.items() if '/20260725/' in v['source'])
    (project / 'selection_overrides.csv').write_text(
        f'subject_id,session,role,action,candidate_id\nS001,20260725,T1,choose,{earlier}\n')
    assert select(project, tmp_path, '--publish') == 0
    t1 = roles(project)[('S001', '20260725', 'T1')]
    assert (t1['outcome'], t1['decided_by']) == ('selected', 'override') and '/20260725/' in t1['source']


def test_contrast_in_the_second_session_makes_its_t1_the_t1_post(project, tmp_path, converter):
    # Within its study the post T1 comes first, so only the visit order shows the morning T1 is before it.
    post = [(2, 'SAG 3D T1 BRAVO', '140000', dict(T1, ContrastBolusAgent='GADAVIST'))]
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': first_study(tmp_path),
                                                    'S001_20260725_2.zip': second_study(tmp_path, post)})
    assert select(project, tmp_path) == 0
    decided = roles(project)
    t1, t1_post = decided[('S001', '20260725', 'T1')], decided[('S001', '20260725', 'T1_POST')]
    assert (t1['outcome'], t1_post['outcome']) == ('selected', 'selected')
    assert '/20260725/' in t1['source'] and '/20260725_2/' in t1_post['source']
    assert (t1['contrast_evidence'], t1_post['contrast_evidence']) == ('timing', 'agent_tag')


def test_visit_waits_until_every_session_is_converted(project, tmp_path, converter):
    archive_objects(project, 'S001_20260725.zip', first_study(tmp_path))
    archive_objects(project, 'S001_20260725_2.zip', second_study(tmp_path))
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', converter, '--session', KEY) == 0
    assert select(project, tmp_path) == 0  # waiting for conversion is not a problem
    t1 = roles(project)[('S001', '20260725', 'T1')]
    assert (t1['outcome'], t1['reasons'], t1['sessions']) == \
        ('source_not_ready', '20260725_2: not_converted', '20260725;20260725_2')


def test_visit_series_orders_the_later_session_after_the_earlier():
    first = {'a': {'series_key': 'a', 'series_number': 3, 'acq_rel_s': 300.0, 'bolus_rel_s': None}}
    second = {'b': {'series_key': 'b', 'series_number': 3, 'acq_rel_s': 60.0, 'bolus_rel_s': 30.0}}
    assert selection.visit_series([first]) is first  # one session: records unchanged
    merged = selection.visit_series([first, second])
    assert merged['a'] == dict(first['a'], visit_part=0)
    assert (merged['b']['acq_rel_s'], merged['b']['bolus_rel_s'], merged['b']['series_number'],
            merged['b']['visit_part']) == (86460.0, 86430.0, 1_000_003, 1)
    assert second['b']['acq_rel_s'] == 60.0  # the cached records are not changed
    assert sorted(['20260725_10', '20260725_2', '20260725'], key=selection.session_order) == \
        ['20260725', '20260725_2', '20260725_10']


def test_select_waits_for_a_running_convert(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path)})
    with locks.RootLocks([project / 'Niftis'], 'convert', 'TEST-RUN'):
        assert select(project, tmp_path) == 2
    assert not (project / 'Selected/selection.csv').exists()


def test_descriptions_never_reach_outputs(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter,
                     {'S001_20260725.zip': exam(tmp_path, protocol='FAKE_PRIVATE_NAME protocol')})
    assert select(project, tmp_path, '--publish') == 0
    for root in (project / 'Selected', project / 'Reports/.selection_cache'):
        for path in Path(root).rglob('*'):
            if path.is_file() and not path.name.endswith('.nii.gz'):
                assert b'FAKE_PRIVATE_NAME' not in path.read_bytes(), path
    assert 'FAKE_PRIVATE_NAME' not in (project / 'Reports/latest_select.log').read_text()


@pytest.mark.parametrize('point', ['staged', 'moved-aside', 'swapped'])
def test_interrupted_publication_is_finished_by_the_next_run(project, tmp_path, converter, point):
    repeat = [(11, 'SAG 3D T1 BRAVO', '103000', T1)]
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path, extra=repeat)})
    profile = write_profile(tmp_path)
    assert select(project, tmp_path, '--publish') == 2
    t1 = roles(project)[('S001', '20260725', 'T1')]
    (project / 'selection_overrides.csv').write_text(
        f'subject_id,session,role,action,candidate_id\nS001,20260725,T1,choose,{t1["rule_recommendation"]}\n')
    assert run_with_crash(project, 'select', point, '--profile', profile, '--publish') == 137
    assert select(project, tmp_path, '--publish') == 0
    parent = project / 'Selected/Subjects/S001'
    assert [p.name for p in parent.iterdir()] == ['20260725']
    assert len(list((parent / '20260725/T1').glob('*.nii.gz'))) == 1


def test_changed_source_is_not_published(project, tmp_path, converter, monkeypatch):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path)})
    assert select(project, tmp_path) == 0  # fills the cache
    original = selection_metadata.session_metadata

    def stale(*args, **kwargs):
        series, volumes, hit = original(*args, **kwargs)
        volumes[0] = dict(volumes[0], sha256='0' * 64)
        return series, volumes, hit
    monkeypatch.setattr(selection_metadata, 'session_metadata', stale)
    assert select(project, tmp_path, '--publish') == 2
    assert not (project / SELECTED).exists()


def test_header_records(tmp_path):
    study, frame = generate_uid(), generate_uid()
    root = tmp_path / 'extraction'
    (root / 'dicom').mkdir(parents=True)
    objects = series(tmp_path, study, frame, 3, 'SAG 3D T1 POST GAD FAKE_PRIVATE_NAME', '100500',
                     dict(T1, ContrastBolusAgent='GADAVIST'))
    objects += series(tmp_path, study, frame, 4, 'AX T1 reformat', '100500',
                      dict(T1, ImageType=['DERIVED', 'SECONDARY', 'REFORMATTED']))
    echo1 = mr_series(tmp_path, slices=4, study=study, description='QSM', series_number=6, rows=10, columns=10,
                      fields=dict(COMMON, FrameOfReferenceUID=frame, MRAcquisitionType='3D', EchoTime=5.0,
                                  AcquisitionTime='101000', ImageType=['ORIGINAL', 'PRIMARY', 'M']))[1]
    files = []
    for i, data in enumerate(objects + echo1, 1):
        path = root / 'dicom' / f'{i:05d}'
        path.write_bytes(data)
        files.append({'name': f'dicom/{i:05d}'})
    records = selection_metadata.read_series(root, {'files': files})
    by_number = {r['series_number']: r for r in records.values()}
    t1 = by_number[3]
    assert (t1['tr_ms'], t1['te_ms'], t1['ti_ms'], t1['mr_acq']) == (6.0, 2.4, 450.0, '3D')
    assert t1['orientation'] == 'AX' and t1['n_positions'] == 10 and t1['acq_rel_s'] == 0.0
    assert t1['contrast_agent'] and t1['desc_phase'] == 'post'
    assert 'FAKE_PRIVATE_NAME' not in json.dumps(records)
    assert set(t1['desc_tokens']) <= {'SAG', '3D', 'T1', 'POST', 'GAD'}
    assert by_number[4]['image_type'][:3] == ['DERIVED', 'SECONDARY', 'REFORMATTED']
    assert by_number[6]['parts'] == {'mag': 4}
    assert len(t1['for_hash']) == 20 and frame not in json.dumps(records)


def test_header_records_echoes_and_mixed_series(tmp_path):
    study, frame, series_uid = generate_uid(), generate_uid(), generate_uid()
    from support import dicom_bytes
    objects = []
    for echo, te in enumerate((5.0, 10.0), 1):
        for i in range(4):
            objects.append(dicom_bytes(tmp_path, study=study, series=series_uid, slice_index=i, series_number=8,
                                       fields=dict(COMMON, EchoTime=te, EchoNumbers=echo,
                                                   ImagePositionPatient=[0.0, 0.0, float(i)])))
    mixed_uid = generate_uid()
    for i in range(4):
        objects.append(dicom_bytes(tmp_path, study=study, series=mixed_uid, slice_index=i, series_number=1,
                                   fields={'ImageOrientationPatient': [1, 0, 0, 0, 0, -1] if i % 2 else
                                           [1, 0, 0, 0, 1, 0]}))
    root = tmp_path / 'extraction'
    (root / 'dicom').mkdir(parents=True)
    files = []
    for i, data in enumerate(objects, 1):
        (root / 'dicom' / f'{i:05d}').write_bytes(data)
        files.append({'name': f'dicom/{i:05d}'})
    records = {r['series_number']: r for r in selection_metadata.read_series(root, {'files': files}).values()}
    echoes = records[8]
    assert echoes['te_ms'] is None and [e['te_ms'] for e in echoes['echoes']] == [5.0, 10.0]
    assert echoes['n_positions'] == 4 and not echoes.get('mixed')
    mixed = records[1]
    assert mixed['mixed'] and mixed['n_stacks'] == 2 and set(mixed) == {
        'series_key', 'series_number', 'manufacturer', 'model', 'field_t', 'n_instances', 'n_stacks', 'mixed'}


def test_modalities_limit_reports_and_copies(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path)})
    assert select(project, tmp_path, '--publish', '--modalities', 't1,FLAIR') == 0
    assert {r['role'] for r in rows(project / 'Selected/selection.csv')} == {'T1', 'FLAIR'}
    assert {r['role'] for r in rows(project / 'Selected/selection_volumes.csv')} == {'T1', 'FLAIR'}
    out = project / SELECTED
    assert {f.split('/', 1)[0] for f in tree(out) if '/' in f} == {'T1', 'FLAIR'}
    assert select(project, tmp_path, '--modalities', 'T1,NOPE') == 2


def test_complete_only_skips_sessions_missing_a_listed_modality(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path),
                                                    'S002_20260725.zip': exam(tmp_path, t2=False)})
    assert select(project, tmp_path, '--publish', '--modalities', 'T1,T2', '--complete-only') == 0
    assert (project / 'Selected/Subjects/S001/20260725/T2').is_dir()
    assert not (project / 'Selected/Subjects/S002').exists()
    s2 = roles(project)[('S002', '20260725', 'T1')]
    assert s2['outcome'] == 'selected' and 'session_incomplete' in s2['warnings']
    assert select(project, tmp_path, '--complete-only') == 2  # needs --modalities


def test_resolution_requirements(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path)})
    assert select(project, tmp_path, '--isotropic', '--max-voxel-mm', '1.2') == 0
    decided = roles(project)
    assert decided[('S001', '20260725', 'T1')]['outcome'] == 'selected'  # 1.0 x 1.0 x 1.0 mm
    assert decided[('S001', '20260725', 'T2')]['reasons'] == 'not_isotropic(1)'  # 1.0 x 1.0 x 4.0 mm
    assert select(project, tmp_path, '--max-voxel-mm', '0.5') == 0
    assert roles(project)[('S001', '20260725', 'FLAIR')]['reasons'] == 'voxel_too_large(1)'
    assert select(project, tmp_path, '--min-directions', '30') == 0
    assert roles(project)[('S001', '20260725', 'DWI')]['reasons'] == 'too_few_directions(1)'
    assert select(project, tmp_path, '--no-fallback') == 0
    assert roles(project)[('S001', '20260725', 'T2')]['reasons'] == 'fallback_only(1)'


def test_unknown_resolution_goes_to_review(project, tmp_path, converter):
    no_matrix = dict(T1, AcquisitionMatrix=None)
    study, frame = generate_uid(), generate_uid()
    objects = series(tmp_path, study, frame, 3, 'SAG 3D T1 BRAVO', '100500', no_matrix)
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': objects})
    assert select(project, tmp_path, '--isotropic') == 2
    t1 = roles(project)[('S001', '20260725', 'T1')]
    assert (t1['outcome'], t1['reasons']) == ('review_required', 'native_unknown(1)')


def test_scanner_requirements(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path)})
    assert select(project, tmp_path, '--publish', '--field-strength', '1.5') == 0
    t1 = roles(project)[('S001', '20260725', 'T1')]
    assert (t1['outcome'], t1['reasons']) == ('session_excluded', 'field_strength')
    assert not (project / SELECTED).exists()
    assert select(project, tmp_path, '--field-strength', '1.5,3', '--manufacturer', 'ge') == 0
    assert roles(project)[('S001', '20260725', 'T1')]['outcome'] == 'selected'
    assert select(project, tmp_path, '--manufacturer', 'SIEMENS') == 0
    assert roles(project)[('S001', '20260725', 'T1')]['reasons'] == 'manufacturer'
    assert select(project, tmp_path, '--field-strength', 'three') == 2


# ---- Upgrading from 0.3.0 (held-ZIP round) ------------------------------------------------------------

# main at the 0.3.0 release, before the held-ZIP round. CI checks out the full history (fetch-depth 0), as the
# R4-DST tests need, so there this test fails instead of skipping when the commit is missing.
RELEASE_0_3_0 = '827f23c'


def test_selector_version_does_not_follow_the_package_version():
    """0.4.0 changed prepare only, so every selection manifest keeps 0.3.0+rules4 and nothing is republished."""
    assert selection.SELECTION_RELEASE == '0.3.0'
    assert selection.SELECTOR_VERSION == '0.3.0+rules4'


def release_0_3_0(tmp_path):
    """The 0.3.0 package (its src/ folder) from git, and an environment that imports it first."""
    repo = Path(__file__).resolve().parents[1]
    try:
        data = subprocess.run(['git', 'archive', '--format=tar', RELEASE_0_3_0, 'src'], cwd=repo,
                              capture_output=True, check=True, timeout=120).stdout
    except (OSError, subprocess.SubprocessError) as e:
        if os.environ.get('CI'):
            pytest.fail(f'the 0.3.0 release {RELEASE_0_3_0} cannot be read from git ({type(e).__name__}); '
                        'CI needs the full history')
        pytest.skip(f'git or the 0.3.0 release {RELEASE_0_3_0} is not available here')
    root = tmp_path / 'release-0.3.0'
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(root, filter='data')
    env = dict(os.environ, PYTHONPATH=str(root / 'src'))
    found = subprocess.run([sys.executable, '-c', 'import mri_dicom_pipeline as m; print(m.__version__, m.__file__)'],
                           env=env, cwd=tmp_path, capture_output=True, text=True, timeout=120)
    version, _, location = found.stdout.strip().partition(' ')
    assert version == '0.3.0' and Path(location).is_relative_to(root), found.stdout + found.stderr
    return env


def run_0_3_0(env, tmp_path, phase, project, *extra):
    code = 'import sys; from mri_dicom_pipeline import runner; sys.exit(runner.main(sys.argv[1], sys.argv[2:]))'
    result = subprocess.run([sys.executable, '-c', code, phase, '--project-root', str(project), *map(str, extra)],
                            env=env, cwd=tmp_path, capture_output=True, text=True, timeout=600)
    assert result.returncode == 0, (phase, result.stdout[-3000:], result.stderr[-3000:])


def test_upgrade_from_0_3_0_rehashes_reconverts_and_republishes_nothing(project, tmp_path, converter, monkeypatch,
                                                                       capsys):
    """After the 0.3.0 release prepared, converted and published (both layouts), 0.4.0 hashes no
    ZIP, converts no session and reports every visit unchanged; the published folders keep their bytes."""
    env = release_0_3_0(tmp_path)
    for name in ('S001_20260725.zip', 'S002_20260725.zip'):
        archive_objects(project, name, exam(tmp_path))
    profile = write_profile(tmp_path)
    run_0_3_0(env, tmp_path, 'prepare', project)
    run_0_3_0(env, tmp_path, 'convert', project, '--dcm2niix-bin', converter)
    run_0_3_0(env, tmp_path, 'select', project, '--profile', profile, '--publish')
    run_0_3_0(env, tmp_path, 'select', project, '--profile', profile, '--bids', '--publish')
    published = {root: digest(project / root) for root in ('Selected', 'BIDS')}
    hashed, original = [], fsutil.sha256
    monkeypatch.setattr(fsutil, 'sha256', lambda *args, **kwargs: hashed.append(args[0]) or original(*args, **kwargs))
    assert call(project, 'prepare') == 0
    assert hashed == []
    monkeypatch.setattr(convert, 'convert_one', lambda *args, **kwargs: pytest.fail('0.4.0 converted a session again'))
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0
    capsys.readouterr()
    for layout in ((), ('--bids',)):
        assert select(project, tmp_path, *layout, '--publish') == 0
        assert 'evaluated=2 cached=2' in capsys.readouterr().out.split(' END ', 1)[1]
    log = (project / 'Reports/pipeline.log').read_text(encoding='utf-8')
    assert log.count('published=0 unchanged=2 ') == 2  # one END line per layout, from the 0.4.0 runs
    assert {root: digest(project / root) for root in ('Selected', 'BIDS')} == published
