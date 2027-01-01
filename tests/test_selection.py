"""The select command end to end with the fake converter (design: scan selection, 10.2-10.4)."""
import csv
import gzip
import hashlib
import inspect
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import time
import zipfile

from pydicom.uid import generate_uid
import pytest

from mri_dicom_pipeline import __version__, convert, fsutil, locks, nifti, plots, prepare, reports, runner
from mri_dicom_pipeline.selection import command as selection, metadata as selection_metadata
from support import CSA_NON_IMAGE_STORAGE, archive_objects, call, mr_series, non_image_bytes, run_with_crash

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
SWI = {'MRAcquisitionType': '3D', 'ScanningSequence': ['GR'], 'RepetitionTime': 40.0, 'EchoTime': 20.0,
       'FlipAngle': 15.0}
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


def digest(root, skip=()):
    """{path: SHA-256} of every file in root; skip names files to leave out by base name, such as the run record
    (selection_run.json), which changes at every select run by design."""
    return {p: hashlib.sha256((root / p).read_bytes()).hexdigest() for p in tree(root)
            if p.rsplit('/', 1)[-1] not in skip}


# Files every --publish run writes by design: the run record (0.9.0) and not_current.csv (0.21.0), which an older
# release did not write.
RECORD = (selection.RUN_RECORD, selection.NOT_CURRENT)
# The files a republish rewrites when no decision changes: the reports, the manifests and the receipts (and the run
# record and not_current.csv, RECORD). 0.14.0 (rules revision 6) republishes once every visit that 0.6.0 to 0.13.1
# published, 0.19.0 (rules revision 7) every visit again, and 0.21.0 (rules revision 8) every visit again; every
# image, sidecar, gradient file and BIDS dataset file keeps its bytes. 0.32.0 republishes every visit once more and
# writes the BIDS root's marker with exporter revision 3 (marked scans are left out, test_burned_in_text.py), and 0.33.2
# does so again with revision 4.
REPUBLISHED = ('selection.csv', 'selection_volumes.csv', 'selection.json', '.selection.json',
               '.pipeline_complete.json', '.inventory.json', '.bids_export.json')


def kept(found):
    """A digest without the files a republish rewrites."""
    return {p: h for p, h in found.items() if p.rsplit('/', 1)[-1] not in REPUBLISHED}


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


def test_a_project_profile_takes_the_later_repeat(project, tmp_path, converter):
    """A project profile that sets repeat_policy later (as one real project does, 0.6.0) decides a repeat the default leaves to
    a person; its name is in the reports."""
    later_t1 = [(2, 'SAG 3D T1 BRAVO', '140000', T1)]
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': first_study(tmp_path),
                                                    'S001_20260725_2.zip': second_study(tmp_path, later_t1)})
    profile = write_profile(tmp_path, dict(TEST_PROFILE, name='project_a', version=1, repeat_policy='later'))
    assert runner.main('select', ['--project-root', str(project), '--profile', str(profile)]) == 0
    t1 = roles(project)[('S001', '20260725', 'T1')]
    assert (t1['outcome'], t1['decided_by'], t1['profile']) == ('selected', 'repeat_order', 'project_a')
    assert '/20260725_2/' in t1['source'] and 'repeat_order_tiebreak' in t1['warnings'].split(';')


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


def test_a_zip_without_images_does_not_hold_its_visit_back(project, tmp_path, converter):
    """A report exported alone beside the exam's scans (0.33.1): the visit is evaluated, and chosen as without it."""
    archive_objects(project, 'S001_20260725.zip', first_study(tmp_path))
    archive_objects(project, 'S001_20260725_2.zip', second_study(tmp_path))
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0
    assert select(project, tmp_path, '--publish') == 0
    chosen = ('outcome', 'source', 'candidate_id', 'decided_by', 'reasons', 'warnings')
    before = {role: [r[c] for c in chosen] for role, r in roles(project).items()}
    archive_objects(project, 'S001_20260725_3.zip', [non_image_bytes(tmp_path, CSA_NON_IMAGE_STORAGE)])
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0
    assert select(project, tmp_path, '--publish') == 0
    assert {role: [r[c] for c in chosen] for role, r in roles(project).items()} == before
    assert {r['sessions'] for r in roles(project).values()} == {'20260725;20260725_2;20260725_3'}
    assert select(project, tmp_path, '--bids', '--publish', '--output-root', tmp_path / 'BIDS') == 0


def test_visit_series_orders_the_later_session_after_the_earlier():
    first = {'a': {'series_key': 'a', 'series_number': 3, 'acq_rel_s': 300.0, 'bolus_rel_s': None}}
    second = {'b': {'series_key': 'b', 'series_number': 3, 'acq_rel_s': 60.0, 'bolus_rel_s': 30.0}}
    assert selection.visit_series([first]) is first  # one session: records unchanged
    merged = selection.visit_series([first, second])
    # Records without a sitting (cached before 0.19.0, or no StudyTime): each session is its own sitting.
    assert merged['a'] == dict(first['a'], visit_part=0, visit_sitting=0)
    assert (merged['b']['acq_rel_s'], merged['b']['bolus_rel_s'], merged['b']['series_number'],
            merged['b']['visit_part'], merged['b']['visit_sitting']) == (86460.0, 86430.0, 1_000_003, 1, 1)
    assert second['b']['acq_rel_s'] == 60.0  # the cached records are not changed
    assert sorted(['20260725_10', '20260725_2', '20260725'], key=selection.session_order) == \
        ['20260725', '20260725_2', '20260725_10']


# ---- one sitting in several ZIPs (0.19.0, rules revision 7) -------------------------------------------------------

STUDY = {'StudyDate': '20260725', 'StudyTime': '083000'}  # 08:30:00 is 30,600 s after midnight
LOCALIZER = {'ImageType': ['ORIGINAL', 'PRIMARY', 'LOCALIZER']}


def exam_export(tmp_path, scans, when=STUDY):
    """One export of an exam, as the archive makes it when scans are downloaded one at a time: its own study, series
    and frame UIDs, the exam's StudyDate and StudyTime, and the scanner's times and series numbers. scans: (series
    number, description, acquisition time, fields)."""
    study, frame = generate_uid(), generate_uid()
    objects = []
    for number, description, time, fields in scans:
        objects += series(tmp_path, study, frame, number, description, time, dict(fields, **when))
    return objects


def sitting(key, number, acq, offset, sitting_key='K', **fields):
    """One session's records, with the sitting fields metadata.read_series writes."""
    return {key: dict({'series_key': key, 'series_number': number, 'acq_rel_s': acq, 'series_rel_s': acq,
                       'bolus_rel_s': None, 'sitting_key': sitting_key, 't0_after_study_s': offset}, **fields)}


def merged_facts(merged, key):
    r = merged[key]
    return r['acq_rel_s'], r['series_number'], r['visit_part'], r['visit_sitting']


def test_visit_series_gives_the_sessions_of_one_sitting_one_clock():
    """Two exports of one exam (one sitting_key): the first-named one's first series was acquired 900 s after the
    other's, by their offsets from the StudyTime. Both keep the scanner's series numbers."""
    later = sitting('flair', 5, 0.0, 1500.0)
    earlier = sitting('t1', 3, 60.0, 600.0, bolus_rel_s=30.0)
    before = json.dumps([later, earlier])
    merged = selection.visit_series([later, earlier])
    assert merged_facts(merged, 'flair') == (900.0, 5, 0, 0) and merged['flair']['series_rel_s'] == 900.0
    assert merged_facts(merged, 't1') == (60.0, 3, 1, 0) and merged['t1']['bolus_rel_s'] == 30.0
    assert json.dumps([later, earlier]) == before  # the cached records are not changed
    one = sitting('t1', 3, 60.0, 600.0)
    assert selection.visit_series([one]) is one and 'visit_sitting' not in one['t1']  # one session: unchanged


def test_visit_series_keeps_0_18_0s_numbers_for_different_sittings():
    """Sessions of different sittings (two studies on one day) move by k x 86,400 s and k x 1,000,000 as in 0.18.0,
    whatever their offsets."""
    first = sitting('a', 3, 300.0, 1800.0, 'K')
    second = sitting('b', 3, 60.0, 120.0, 'L', bolus_rel_s=30.0)
    merged = selection.visit_series([first, second])
    assert merged['a'] == dict(first['a'], visit_part=0, visit_sitting=0)
    assert merged_facts(merged, 'b') == (86460.0, 1_000_003, 1, 1) and merged['b']['bolus_rel_s'] == 86430.0


def test_visit_series_numbers_sittings_by_first_appearance():
    """A session without a sitting is its own; sittings are numbered in session order by first appearance."""
    def facts(parts):
        merged = selection.visit_series(parts)
        return [merged[key]['visit_sitting'] for key in ('x', 'y', 'z')]

    assert facts([sitting('x', 2, 0.0, 0.0, 'K'), sitting('y', 3, 0.0, 0.0, 'L'),
                  sitting('z', 4, 0.0, 600.0, 'K')]) == [0, 1, 0]
    assert facts([sitting('x', 2, 0.0, 0.0, 'K'), sitting('y', 3, 0.0, 600.0, 'K'),
                  sitting('z', 4, 0.0, 0.0, 'L')]) == [0, 0, 1]
    no_time = sitting('y', 3, 0.0, None, None)  # no StudyTime in its headers
    no_offset = sitting('z', 4, 0.0, None, 'K')  # no acquisition or series time
    merged = selection.visit_series([sitting('x', 2, 0.0, 0.0, 'K'), no_time, no_offset])
    assert [merged_facts(merged, key) for key in ('x', 'y', 'z')] == \
        [(0.0, 2, 0, 0), (86400.0, 1_000_003, 1, 1), (172800.0, 2_000_004, 2, 2)]
    mixed = {**sitting('x', 2, 0.0, 0.0, 'K'), **sitting('w', 9, 5.0, 300.0, 'K')}  # records disagree: none
    merged = selection.visit_series([sitting('v', 1, 0.0, 0.0, 'K'), mixed])
    assert [merged[key]['visit_sitting'] for key in ('v', 'x', 'w')] == [0, 1, 1]


def read_records(tmp_path, objects, name='extraction'):
    root = tmp_path / name
    (root / 'dicom').mkdir(parents=True)
    files = []
    for i, data in enumerate(objects, 1):
        (root / 'dicom' / f'{i:05d}').write_bytes(data)
        files.append({'name': f'dicom/{i:05d}'})
    return selection_metadata.read_series(root, {'files': files})


HASHED = {'series_key', 'for_hash', 'sitting_key', 'ref_series_keys', 'source_series_key', 'sha256', 'json_sha256',
          'extraction_content_sha256', 'conversion_receipt_id', 'extraction_receipt_id'}


def plain_values(data):
    """Every value of a cache file or record as text, without the hashes (whose hex digits could hold any number)."""
    if isinstance(data, dict):
        return [x for k, v in data.items() if k not in HASHED for x in plain_values(v)]
    if isinstance(data, list):
        return [x for v in data for x in plain_values(v)]
    return [re.sub(r'_[0-9a-f]{16}(?=\.)', '', json.dumps(data))]  # nor the hash that ends a converted file's name


def test_header_records_keep_the_sitting_as_a_hash_and_an_offset(tmp_path):
    from support import dicom_bytes
    study, frame = generate_uid(), generate_uid()
    objects = series(tmp_path, study, frame, 2, '3-pl Localizer', '090000', dict(LOCALIZER, **STUDY), slices=3)
    objects += series(tmp_path, study, frame, 3, 'SAG 3D T1 BRAVO', '090500', dict(T1, **STUDY))
    mixed = generate_uid()  # two orientations in one series: a mixed record
    objects += [dicom_bytes(tmp_path, study=study, series=mixed, slice_index=i, series_number=1,
                            fields=dict(STUDY, ImageOrientationPatient=[1, 0, 0, 0, 0, -1] if i % 2 else
                                        [1, 0, 0, 0, 1, 0])) for i in range(4)]
    records = read_records(tmp_path, objects)
    assert sum(bool(r.get('mixed')) for r in records.values()) == 1
    key = selection_metadata._hash('20260725 30600.000')
    assert {(r['sitting_key'], r['t0_after_study_s']) for r in records.values()} == {(key, 1800.0)}
    assert len(key) == 20 and not any('20260725' in x or '0830' in x or '30600' in x
                                      for x in plain_values(records))


@pytest.mark.parametrize('case', ['no StudyTime', 'two StudyTimes', 'no StudyDate'])
def test_header_records_without_one_sitting_have_none(tmp_path, case):
    study, frame = generate_uid(), generate_uid()
    first = {'no StudyTime': {}, 'two StudyTimes': STUDY, 'no StudyDate': dict(STUDY, StudyDate=None)}[case]
    second = dict(STUDY, StudyTime='140000') if case == 'two StudyTimes' else first
    objects = series(tmp_path, study, frame, 3, 'SAG 3D T1 BRAVO', '090500', dict(T1, **first))
    objects += series(tmp_path, study, frame, 5, 'SAG 3D FLAIR', '091000', dict(FLAIR, **second))
    records = read_records(tmp_path, objects)
    assert [(r['sitting_key'], r['t0_after_study_s']) for r in records.values()] == [(None, None)] * 2


@pytest.mark.parametrize('study_time, first, offset', [('235500', '000500', 600.0), ('090000', '085950', -10.0)])
def test_header_record_offset_across_midnight(tmp_path, study_time, first, offset):
    """An exam that starts before midnight and scans after it is a day later; a scan just before its StudyTime is
    not."""
    study, frame = generate_uid(), generate_uid()
    objects = series(tmp_path, study, frame, 3, 'SAG 3D T1 BRAVO', first, dict(T1, **dict(STUDY, StudyTime=study_time)))
    [record] = read_records(tmp_path, objects).values()
    assert record['t0_after_study_s'] == offset


def test_a_copy_in_another_export_of_the_exam_is_a_duplicate(project, tmp_path, converter):
    """The FLAIR exported alone, and again in the export of the rest of the exam (other study, series and frame
    UIDs; the same times, numbers and pixels): copies of one acquisition, so the duplicate path selects one."""
    flair = (5, 'SAG 3D FLAIR', '101000', FLAIR)
    alone = exam_export(tmp_path, [flair])
    rest = exam_export(tmp_path, [(2, '3-pl Localizer', '100000', LOCALIZER), (3, 'SAG 3D T1 BRAVO', '100500', T1),
                                  flair])
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': alone, 'S001_20260725_2.zip': rest})
    assert select(project, tmp_path, '--publish') == 0
    row = roles(project)[('S001', '20260725', 'FLAIR')]
    assert (row['outcome'], row['decided_by'], row['reasons'], row['sessions']) == \
        ('selected', 'duplicate_copy', '', '20260725;20260725_2')
    assert 'duplicate_copy_tiebreak' in row['warnings'].split(';')
    copies = [v for v in rows(project / 'Selected/selection_volumes.csv') if v['role'] == 'FLAIR']
    assert sorted(v['fate'] for v in copies) == ['alternative', 'selected']
    assert {v['series_number'] for v in copies} == {'5'}
    first, second = copies
    assert (first['duplicate_of'], second['duplicate_of']) == (second['acquisition_id'], first['acquisition_id'])
    assert len(list((project / SELECTED / 'FLAIR').glob('*.nii.gz'))) == 1


def test_a_repeat_split_across_exports_is_ordered_by_its_scan_times(project, tmp_path, converter):
    """The later T1 sits in the first-named ZIP: the rule recommends it, by the scan times, not by the ZIP order."""
    later = exam_export(tmp_path, [(11, 'SAG 3D T1 BRAVO', '102000', T1)])
    rest = exam_export(tmp_path, [(2, '3-pl Localizer', '100000', LOCALIZER), (3, 'SAG 3D T1 BRAVO', '100500', T1),
                                  (5, 'SAG 3D FLAIR', '101000', FLAIR)])
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': later, 'S001_20260725_2.zip': rest})
    assert select(project, tmp_path) == 2
    t1 = roles(project)[('S001', '20260725', 'T1')]
    assert (t1['outcome'], t1['reasons']) == ('review_required', 'repeat_needs_review')
    volumes = {v['candidate_id']: v for v in rows(project / 'Selected/selection_volumes.csv') if v['role'] == 'T1'}
    assert len(volumes) == 2
    recommended = volumes[t1['rule_recommendation']]
    assert recommended['series_number'] == '11' and '/20260725/' in recommended['source']


def test_contrast_rules_see_the_whole_exam_across_exports(project, tmp_path, converter):
    """The post T1 (agent tag) alone in the first-named ZIP; the pre T1, acquired earlier, with the FLAIR in _2. The
    tag is on one series of the exam, not on every series of its ZIP, and timing finds the T1 before it."""
    post = exam_export(tmp_path, [(8, 'SAG 3D T1 BRAVO', '103000', dict(T1, ContrastBolusAgent='GADAVIST'))])
    pre = exam_export(tmp_path, [(3, 'SAG 3D T1 BRAVO', '100500', T1), (5, 'SAG 3D FLAIR', '101000', FLAIR)])
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': post, 'S001_20260725_2.zip': pre})
    assert select(project, tmp_path) == 0
    decided = roles(project)
    t1, t1_post = decided[('S001', '20260725', 'T1')], decided[('S001', '20260725', 'T1_POST')]
    assert (t1['outcome'], t1_post['outcome']) == ('selected', 'selected')
    assert '/20260725_2/' in t1['source'] and '/20260725/' in t1_post['source']
    assert (t1['contrast_phase'], t1['contrast_evidence']) == ('pre', 'timing')
    assert (t1_post['contrast_phase'], t1_post['contrast_evidence']) == ('post', 'agent_tag')


def sitting_visit(project, tmp_path, converter):
    """A visit of two exports of one exam."""
    convert_sessions(project, tmp_path, converter, {
        'S001_20260725.zip': exam_export(tmp_path, [(5, 'SAG 3D FLAIR', '101000', FLAIR)]),
        'S001_20260725_2.zip': exam_export(tmp_path, [(2, '3-pl Localizer', '100000', LOCALIZER),
                                                      (3, 'SAG 3D T1 BRAVO', '100500', T1)])})


def cache_files(project):
    return {p.relative_to(project).as_posix(): p.read_bytes()
            for p in sorted((project / 'Reports/.selection_cache').rglob('*.json'))}


def strip_sitting(project):
    """Each cache entry as 0.18.0 wrote it: the same keys, records without the sitting fields."""
    for path in (project / 'Reports/.selection_cache').rglob('*.json'):
        data = json.loads(path.read_text())
        for record in data['series'].values():
            for field in selection_metadata.SITTING_FIELDS:
                del record[field]
        fsutil.atomic_json(path, data)


def test_the_header_cache_keeps_no_study_date_or_time(project, tmp_path, converter):
    sitting_visit(project, tmp_path, converter)
    assert select(project, tmp_path) == 0
    found = cache_files(project)
    assert len(found) == 2
    for data in found.values():
        cache = json.loads(data)
        records = list(cache['series'].values())
        assert {(r['sitting_key'], r['t0_after_study_s']) for r in records} <= {
            (selection_metadata._hash('20260725 30600.000'), offset) for offset in (5400.0, 6000.0)}
        assert not any('0830' in x or '08:30' in x or '30600' in x for x in plain_values(cache))
        assert not any('20260725' in x for x in plain_values(cache['series']))  # volume paths name the session


def test_a_cache_without_the_sitting_is_read_again_once_for_a_visit_of_several_sessions(project, tmp_path, converter,
                                                                                        monkeypatch, capsys):
    import pydicom
    sitting_visit(project, tmp_path, converter)
    assert select(project, tmp_path) == 0
    fresh = cache_files(project)
    strip_sitting(project)
    reads, original = [], pydicom.dcmread
    monkeypatch.setattr(pydicom, 'dcmread', lambda *a, **k: reads.append(1) or original(*a, **k))
    capsys.readouterr()
    assert select(project, tmp_path) == 0
    assert reads and 'evaluated=1 cached=0 ' in capsys.readouterr().out
    assert cache_files(project) == fresh  # written again with the fields, as a first read writes them
    monkeypatch.setattr(pydicom, 'dcmread', lambda *a, **k: pytest.fail('read a DICOM header again'))
    assert select(project, tmp_path) == 0
    assert 'evaluated=1 cached=1 ' in capsys.readouterr().out


def test_a_one_session_visit_keeps_its_cache_without_the_sitting(project, tmp_path, converter, monkeypatch, capsys):
    import pydicom
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam_export(
        tmp_path, [(3, 'SAG 3D T1 BRAVO', '100500', T1)])})
    assert select(project, tmp_path) == 0
    strip_sitting(project)
    old = cache_files(project)
    monkeypatch.setattr(pydicom, 'dcmread', lambda *a, **k: pytest.fail('read a DICOM header again'))
    capsys.readouterr()
    assert select(project, tmp_path) == 0
    assert 'evaluated=1 cached=1 ' in capsys.readouterr().out
    assert cache_files(project) == old


def test_summarize_writes_the_cache_select_writes_for_a_sitting(project, tmp_path, converter):
    """summarize fills the header cache through select's function: the same bytes, read new or read again because
    the entries lack the sitting fields."""
    sitting_visit(project, tmp_path, converter)
    assert select(project, tmp_path) == 0
    fresh = cache_files(project)
    for path in (project / 'Reports/.selection_cache').rglob('*.json'):
        path.unlink()
    assert runner.main('summarize', ['--project-root', str(project), '--no-plots']) == 0
    assert cache_files(project) == fresh
    strip_sitting(project)
    assert runner.main('summarize', ['--project-root', str(project), '--no-plots']) == 0
    assert cache_files(project) == fresh


def test_select_waits_for_a_running_convert(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path)})
    with locks.RootLocks([project / 'Niftis'], 'convert', 'TEST-RUN'):
        assert select(project, tmp_path) == 2
    assert not (project / 'Selected/selection.csv').exists()


def test_descriptions_reach_selected_sidecars_only(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter,
                     {'S001_20260725.zip': exam(tmp_path, protocol='FAKE_PRIVATE_NAME protocol')})
    assert select(project, tmp_path, '--publish') == 0
    selected = project / 'Selected'
    [sidecar] = (selected / 'Subjects/S001/20260725/T1').glob('*.json')
    assert json.loads(sidecar.read_text())['ProtocolName'] == 'FAKE_PRIVATE_NAME protocol'
    for root in (project / 'Selected', project / 'Reports/.selection_cache'):
        for path in Path(root).rglob('*'):
            if path.is_file() and path != sidecar and not path.name.endswith('.nii.gz'):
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
        'series_key', 'series_number', 'manufacturer', 'model', 'field_t', 'n_instances', 'n_stacks', 'mixed',
        'sitting_key', 't0_after_study_s'}  # the session's sitting, on every record (0.19.0): none here
    assert (mixed['sitting_key'], mixed['t0_after_study_s']) == (None, None)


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


# ---- One image per structural folder (0.5.0) ------------------------------------------------------------

# Scanner derivatives of the selected scans, as in the first real publish: a Siemens XA reslice of the T1 (no MPR
# token, so a map) and a secondary image of it, and a projection of the FLAIR. The roles that keep their
# derivatives get some too: a trace image of the DWI, and an SWI with its phase and processed image.
DERIVED_SERIES = [
    (301, 'AX T1 RESLICE', '100500', dict(T1, ImageType=['DERIVED', 'PRIMARY', 'M', 'NONE', 'PARALLEL'])),
    (302, 'T1 SECONDARY', '100500', dict(T1, ImageType=['DERIVED', 'SECONDARY', 'OTHER'])),
    (501, 'FLAIR PROJECTION', '101000', dict(FLAIR, ImageType=['DERIVED', 'PRIMARY', 'PROJECTION IMAGE'])),
    (901, 'DWI TRACE', '102000', dict({k: v for k, v in DWI.items() if k != 'ImageComments'},
                                      ImageType=['DERIVED', 'PRIMARY', 'DIFFUSION', 'TRACEW'])),
    (20, 'AX SWI', '103000', dict(SWI, ImageType=['ORIGINAL', 'PRIMARY', 'M'])),
    (21, 'AX SWI', '103000', dict(SWI, ImageType=['ORIGINAL', 'PRIMARY', 'P'])),
    (22, 'AX SWI', '103100', dict(SWI, ImageType=['DERIVED', 'PRIMARY', 'SWI']))]
STRUCTURAL_IMAGES = {'T1': '3', 'FLAIR': '5', 'T2': '7'}  # role: series number of the acquired scan
STRUCTURAL_EXTRAS = ('301', '302', '501')


def files_in(root, folder):
    """The file names directly in one folder of a published visit."""
    return sorted(p.name for p in (root / folder).iterdir() if p.is_file()) if (root / folder).is_dir() else []


def volumes_by_series(project, output='Selected'):
    return {v['series_number']: v for v in rows(project / output / 'selection_volumes.csv')}


def test_structural_folders_hold_one_image_and_other_roles_keep_their_derivatives(project, tmp_path, converter,
                                                                                 monkeypatch):
    """T1/, FLAIR/ and T2/ hold the acquired scan and its sidecar only: the reslice, the secondary image and the
    projection stay in Niftis/, and so do the scan's _ROI and _Tilt companions. Their fates are unchanged; the
    reports name why each was left out. DWI/, SWI/ and the kept localizer keep their derivatives and companions.
    With --extras the withheld volumes go to OTHER/<role>/."""
    monkeypatch.setenv('FAKE_CONVERTER_OVERLAY', '1')
    monkeypatch.setenv('FAKE_CONVERTER_COMPANIONS', '2:_Tilt_1,3:_Tilt_1')
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path, extra=DERIVED_SERIES)})
    assert select(project, tmp_path, '--publish') == 0
    out, volumes, files = project / SELECTED, volumes_by_series(project), set(tree(project / SELECTED))
    for role, number in STRUCTURAL_IMAGES.items():
        image = volumes[number]
        assert (image['fate'], image['export_status'], image['export_reason']) == ('selected', '', '')
        stem = Path(image['selected_path']).name[:-7]
        assert files_in(out, role) == [stem + '.json', stem + '.nii.gz']
        assert (out / image['selected_path']).read_bytes() == (project / 'Niftis' / image['source']).read_bytes()
    assert [volumes[n]['kind'] for n in STRUCTURAL_EXTRAS] == ['map', 'map', 'projection']
    for number in STRUCTURAL_EXTRAS:
        v = volumes[number]
        assert (v['fate'], v['selected_path'], v['export_status'], v['export_reason']) == \
            ('selected_derived', '', 'omitted', 'derived_not_exported')
    for number, folder, fate in (('9', 'DWI', 'selected'), ('901', 'DWI', 'selected_derived'),
                                 ('20', 'SWI', 'selected'), ('21', 'SWI_PHASE', 'selected'),
                                 ('22', 'SWI', 'selected_derived'), ('2', 'LOCALIZER', 'kept')):
        v = volumes[number]
        assert (v['fate'], v['export_status'], v['export_reason']) == (fate, '', '')
        stem = v['selected_path'][:-7]
        assert stem.startswith(folder + '/') and {stem + s for s in ('.nii.gz', '.json', '_ROI1.nii.gz')} <= files
    assert {volumes['9']['selected_path'][:-7] + s for s in ('.bval', '.bvec')} <= files
    assert volumes['2']['selected_path'][:-7] + '_Tilt_1.nii.gz' in files
    decided = roles(project)
    assert [decided[('S001', '20260725', r)]['n_files'] for r in ('T1', 'FLAIR', 'T2', 'DWI', 'SWI')] == \
        ['1', '1', '1', '2', '2']
    manifest = json.loads((out / 'selection.json').read_text())
    left_out = {(Path(volumes[n]['source']).name, 'derived_not_exported') for n in STRUCTURAL_EXTRAS}
    left_out |= {(Path(volumes[n]['source']).name[:-7] + suffix, 'companion_not_exported')
                 for n, suffix in (('3', '_ROI1.nii.gz'), ('3', '_Tilt_1.nii.gz'), ('5', '_ROI1.nii.gz'),
                                   ('7', '_ROI1.nii.gz'))}
    assert {(Path(o['source']).name, o['reason']) for o in manifest['omitted']} == left_out
    assert not {f['source'] for f in manifest['files']} & {o['source'] for o in manifest['omitted']}
    assert select(project, tmp_path, '--publish', '--extras') == 0
    volumes = volumes_by_series(project)
    for number, role in zip(STRUCTURAL_EXTRAS, ('T1', 'T1', 'FLAIR')):
        v = volumes[number]
        assert v['selected_path'].startswith(f'OTHER/{role}/') and (v['fate'], v['export_status'], v['export_reason']) \
            == ('selected_derived', '', 'derived_not_exported')
        assert (out / (v['selected_path'][:-7] + '_ROI1.nii.gz')).is_file()
    for role in STRUCTURAL_IMAGES:
        assert sum(name.endswith('.nii.gz') for name in files_in(out, role)) == 1


def test_an_override_of_a_structural_scan_copies_one_image(project, tmp_path, converter, monkeypatch):
    """A choose row fills a structural folder as an automatic pick does. This T1 has dcm2niix's _Eq_1 copy, so only
    an override can select it (uneven_spacing): its folder then holds the original and its sidecar, while the _Eq_1
    copy and the reslice stay in Niftis/. The kept localizer still gets its _Eq_1 copy."""
    monkeypatch.setenv('FAKE_CONVERTER_COMPANIONS', '2:_Eq_1,3:_Eq_1')
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path, extra=DERIVED_SERIES[:1])})
    assert select(project, tmp_path, '--publish') == 0
    t1 = roles(project)[('S001', '20260725', 'T1')]
    assert (t1['outcome'], t1['reasons']) == ('no_eligible_candidate', 'uneven_spacing(1)')
    volumes = volumes_by_series(project)
    (project / 'selection_overrides.csv').write_text(
        'subject_id,session,role,action,candidate_id\n' f"S001,20260725,T1,choose,{volumes['3']['candidate_id']}\n")
    assert select(project, tmp_path, '--publish') == 0
    t1, volumes, out = roles(project)[('S001', '20260725', 'T1')], volumes_by_series(project), project / SELECTED
    assert (t1['outcome'], t1['decided_by'], t1['n_files']) == ('selected', 'override', '1')
    stem = Path(volumes['3']['selected_path']).name[:-7]
    assert files_in(out, 'T1') == [stem + '.json', stem + '.nii.gz']
    assert (volumes['301']['fate'], volumes['301']['export_status'], volumes['301']['export_reason']) == \
        ('selected_derived', 'omitted', 'derived_not_exported')
    manifest = json.loads((out / 'selection.json').read_text())
    omitted = {(Path(o['source']).name, o['reason']) for o in manifest['omitted']}
    assert (Path(volumes['3']['source']).name[:-7] + '_Eq_1.nii.gz', 'companion_not_exported') in omitted
    assert volumes['2']['selected_path'][:-7] + '_Eq_1.nii.gz' in tree(out)


# ---- The run record (0.9.0) ----------------------------------------------------------------------------------

def test_select_writes_a_run_record_that_nothing_reads(project, tmp_path, converter, capsys):
    """selection_run.json follows each selection.csv a run writes: its options, scope, counts and the CSV's SHA-256,
    with no absolute path. It is no input: with a garbage record or none, every visit stays unchanged, and a dry run
    writes none."""
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path)})
    ids = project / 'lists/ids.csv'
    ids.parent.mkdir()
    ids.write_text('subject_id\nS001\n')
    args = ('--publish', '--modalities', 'T1,FLAIR', '--subjects', ids)
    assert select(project, tmp_path, *args) == 0
    out = project / 'Selected'
    path = out / selection.RUN_RECORD
    record = json.loads(path.read_text())
    assert record['selection_csv'] == {'file': 'selection.csv', 'rows': 2,
                                       'sha256': hashlib.sha256((out / 'selection.csv').read_bytes()).hexdigest()}
    assert (record['format'], record['kind'], record['package_version'], record['selector_version']) == \
        (1, 'select_run', __version__, '0.33.5+rules16')
    assert record['not_current'] == {'file': 'not_current.csv', 'rows': 0,
                                     'sha256': hashlib.sha256((out / 'not_current.csv').read_bytes()).hexdigest()}
    assert (record['complete'], record['publish'], record['layout']) == (True, True, 'selected')
    assert record['scope'] == {'modalities': ['FLAIR', 'T1'], 'sessions': None,
                               'subjects': {'file': 'lists/ids.csv', 'in_project': True, 'ids': 1}}
    assert record['options']['modalities'] == ['T1', 'FLAIR'] and record['subject_column'] == 'subject_id'
    assert record['profile_file'] == {'file': 'profile.json', 'in_project': False}
    assert record['profile_sha256'] == rows(out / 'selection.csv')[0]['profile_sha256']
    assert record['overrides'] == {'file': 'selection_overrides.csv', 'in_project': True, 'default': True,
                                   'sha256': None, 'visits': 0}
    assert (record['counts']['evaluated'], record['counts']['published']) == (1, 1)
    assert record['run_id'] in (project / 'Reports/run_history.csv').read_text()
    text = path.read_text()
    for root in (tmp_path, project):
        assert str(root) not in text and root.as_posix() not in text
    first, published = (out / 'selection.csv').read_bytes(), digest(out, RECORD)
    for damage in ('garbage', 'deleted'):
        if damage == 'garbage':
            path.write_text('{not json')
        else:
            path.unlink()
        capsys.readouterr()
        assert select(project, tmp_path, *args) == 0
        assert 'published=0 unchanged=1 ' in capsys.readouterr().out
        assert (out / 'selection.csv').read_bytes() == first and digest(out, RECORD) == published
    path.unlink()
    assert select(project, tmp_path, *args, '--dry-run') == 0
    assert not path.exists()


def test_run_record_names_files_outside_the_project_by_base_name(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path)})
    ids = tmp_path / 'elsewhere/ids.csv'
    ids.parent.mkdir()
    ids.write_text('subject_id\nS001\nS002\n')
    overrides = tmp_path / 'elsewhere/decisions.csv'
    overrides.write_text('subject_id,session,role,action,candidate_id\n')
    assert select(project, tmp_path, '--bids', '--modalities', 'T1', '--subjects', ids, '--session', KEY,
                  '--overrides', overrides) == 0
    record = json.loads((project / 'BIDS' / selection.RUN_RECORD).read_text())
    assert record['scope']['subjects'] == {'file': 'ids.csv', 'in_project': False, 'ids': 2}
    assert record['scope']['sessions'] == {'count': 1}
    assert record['overrides'] == {'file': 'decisions.csv', 'in_project': False, 'default': False,
                                   'sha256': hashlib.sha256(overrides.read_bytes()).hexdigest(), 'visits': 0}
    assert (record['layout'], record['publish']) == ('bids', False)
    assert str(tmp_path) not in (project / 'BIDS' / selection.RUN_RECORD).read_text()


def test_a_report_that_cannot_be_written_keeps_the_old_record(project, tmp_path, converter, monkeypatch, capsys):
    """A selection.csv that cannot be replaced leaves the old pair as it was; a record that cannot be written is
    counted as refused (exit 2), and summarize --output-root then finds that the old record does not match."""
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path)})
    assert select(project, tmp_path) == 0
    out = project / 'Selected'
    pair = {name: (out / name).read_bytes() for name in ('selection.csv', selection.RUN_RECORD)}
    write_csv = reports.write_csv

    def held_open(path, data, fields):
        if path.name == 'selection.csv':
            raise PermissionError('held open by another program')
        return write_csv(path, data, fields)

    monkeypatch.setattr(reports, 'write_csv', held_open)
    assert select(project, tmp_path) == 2
    assert {name: (out / name).read_bytes() for name in pair} == pair
    monkeypatch.setattr(reports, 'write_csv', write_csv)
    (out / 'selection.csv').write_bytes(pair['selection.csv'] + b'\r\n')  # a selection.csv another run wrote
    atomic_json = fsutil.atomic_json

    def refused(path, data, indent=None):
        if Path(path).name == selection.RUN_RECORD:
            raise PermissionError('read-only')
        return atomic_json(path, data, indent)

    monkeypatch.setattr(fsutil, 'atomic_json', refused)
    capsys.readouterr()
    assert select(project, tmp_path) == 2
    assert 'Could not write' in capsys.readouterr().out
    assert (out / selection.RUN_RECORD).read_bytes() == pair[selection.RUN_RECORD]
    (out / 'selection.csv').write_bytes(pair['selection.csv'] + b'\r\n')
    assert runner.main('summarize', ['--project-root', str(project), '--output-root', str(out), '--no-plots']) == 0
    assert 'WARNING: the run record does not match selection.csv' in capsys.readouterr().out


# ---- Upgrading from 0.3.0 (held-ZIP round; 0.4.0 select writes what 0.3.0 wrote) ----------------------

# main at the 0.3.0 release, before the held-ZIP round. CI checks out the full history (fetch-depth 0), as the
# R4-DST tests need, so there these tests fail instead of skipping when the commit is missing.
RELEASE_0_3_0 = '827f23c'
RELEASE_0_7_0 = '508d7de'  # main after PR #7, merged with a merge commit
RELEASE_0_8_0 = '4cf57d7'  # main after PR #8; the next merge (PR #9) changed only the README
RELEASE_0_9_0 = 'd7a1667'  # main after PR #10, merged with a merge commit


def test_selector_version_does_not_follow_the_package_version():
    """SELECTOR_VERSION comes from SELECTION_RELEASE, not the package version: 0.4.0 changed prepare only and kept
    0.3.0+rules4; 0.5.0 changed what select copies (one image per structural folder), 0.5.0+rules4; 0.6.0 brings
    rules revision 5 (fewer review choices), so it is 0.6.0+rules5. 0.7.0 adds the review command, which only reads
    what select wrote, and keeps 0.6.0+rules5, so nothing republishes. 0.8.0 changes the review pages and sets
    prepare's duplicates aside, and keeps it too. 0.9.0 adds the run record beside the reports and the cohort command,
    which only reads them, and keeps it too. 0.10.0 adds summarize, which fills select's header cache through select's
    own function, and the plots, and keeps it too, and so does 0.10.1, which changes only how they are shown, and
    0.11.0, which adds summarize --measure and changes nothing select reads or writes, and 0.12.0, which folds cohort
    into summarize and lists summary/ in .bidsignore, a dataset file, no decision, report or receipt. 0.12.1 draws a
    copy of summarize's timelines into its data/ folder, labelled with the subject IDs, and keeps it too, and so does
    0.13.0, which changes only how summarize's plots look and adds a timeline per scan set, and 0.13.1, which
    marks only the main window in the measure plots. 0.14.0 brings rules revision 6 (3D T1 slices up to 1.5 mm), so
    it is 0.14.0+rules6, and every visit is republished once. 0.15.0 changes only summarize (a scan set with T1_POST,
    T1_POST among its default modalities, a timeline of seven modalities) and keeps 0.14.0+rules6, and so does 0.16.0,
    which changes only summarize (the plots of what holds data back and of select's outcomes); prepare's texts are
    unchanged. 0.16.1 changes only how summarize's timelines are drawn (a colour per modality) and keeps it too, and
    so does 0.17.0, which changes only summarize's folder layout and plots (plots/ with the subject IDs and
    plots/deidentified/ to share), and 0.18.0, which adds the export command, which only reads a BIDS root, and
    writes .bidsignore's folder lines without a trailing slash, a dataset file. 0.19.0 brings rules revision 7
    (one sitting in several ZIPs: the sessions of one sitting share one clock and the scanner's series numbers,
    and are one exam for duplicates, contrast and linking), so it is 0.19.0+rules7, and every visit is
    republished once. 0.20.0 changes only where prepare sets ZIPs aside (Subjects/<ID>/ in each set-aside folder,
    with a CSV each), which select never reads, and keeps it. 0.21.0 brings rules revision 8 (a session's clock across
    midnight, one sitting needs one scanner, a none that goes stale when a new eligible candidate appears), so it is
    0.21.0+rules8, and every visit is republished once. 0.22.0 adds exam dates to prepare's damaged ZIP report
    and keeps the selector version. 0.23.0 changes the receipts that trigger republishing. 0.24.0 changes only
    summarize's words, files, columns and options (a session for a visit) and keeps it; 0.24.1 only summarize's
    plots; 0.25.0 hardens export and keeps it; 0.26.0 only summarize's plots, options and data/ files; 0.27.0 only
    export's QC sheets, release names and key; 0.28.0 only summarize's plots, tables and data/ files (the protocol
    names), reading the published sidecars. 0.29.0 files scans that don't cover the whole brain in
    partial_coverage/<TYPE>/ at conversion; select reads the type from the folder after it, so no label, role or
    decision changes, and it keeps the selector version. 0.29.1 fixes export only.
    0.29.2 brings rules revision 9 (a reviewer's exclude holds for derived maps): every visit is republished once.
    0.29.3 brings revision 10 (a series in two sessions of a visit; a field map from another session): the same.
    0.29.4 brings revision 11 (a QSM map waits for the review of its source): the same.
    0.29.5 brings revision 12 (more on exams in several uploads): the same.
    0.29.6 brings revision 13 (contrast words in series names): the same.
    0.30.0 adds TR, TE, TI and the flip angle to protocol_change, a column worked out after the visits are published
    and in no manifest, and summarize's protocol check, which only reads: it keeps the selector version.
    0.31.0 adds summarize's image check, which reads the converted images and keeps its numbers in a cache of its
    own; select reads neither, and keeps the selector version.
    0.32.0 keeps revision 13 and marks screenshots, secondary captures and scanned documents (burned_in_text),
    which a BIDS root no longer holds: every visit is republished once.
    0.33.0 changes how prepare names the ZIPs of one exam, which select never reads, and keeps the selector
    version. 0.33.1 converts a ZIP without images to 0 volumes, which select reads as it is: the same.
    0.33.2 brings revision 14 (W_O, W O and W/0 say without contrast) and marks a workstation's captures that are stored
    as MR images: every visit is republished once. 0.33.3 adds the signs of an image to look at to a BIDS root's
    manifests (exporter revision 5), so only a BIDS root is republished, and keeps the selector version. 0.33.4 brings
    revision 15 (a marked picture takes no part where a real scan can be chosen): every visit is republished once, and
    so it is by 0.33.5's revision 16 (contrast words again, and names where every series has the agent tag)."""
    assert __version__ == '0.33.5'
    assert selection.SELECTION_RELEASE == '0.33.5'
    assert selection.SELECTOR_VERSION == '0.33.5+rules16'


def old_release(tmp_path, commit, release):
    """An older release's package (its src/ folder) from git, and an environment that imports it first."""
    repo = Path(__file__).resolve().parents[1]
    try:
        data = subprocess.run(['git', 'archive', '--format=tar', commit, 'src'], cwd=repo,
                              capture_output=True, check=True, timeout=120).stdout
    except (OSError, subprocess.SubprocessError) as e:
        if os.environ.get('CI'):
            pytest.fail(f'the {release} release {commit} cannot be read from git ({type(e).__name__}); '
                        'CI needs the full history')
        pytest.skip(f'git or the {release} release {commit} is not available here')
    root = tmp_path / f'release-{release}'
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(root, filter='data')
    env = dict(os.environ, PYTHONPATH=str(root / 'src'))
    found = subprocess.run([sys.executable, '-c', 'import mri_dicom_pipeline as m; print(m.__version__, m.__file__)'],
                           env=env, cwd=tmp_path, capture_output=True, text=True, timeout=120)
    version, _, location = found.stdout.strip().partition(' ')
    assert version == release and Path(location).is_relative_to(root), found.stdout + found.stderr
    return env


def release_0_3_0(tmp_path):
    return old_release(tmp_path, RELEASE_0_3_0, '0.3.0')


def run_release(env, tmp_path, phase, project, *extra):
    code = 'import sys; from mri_dicom_pipeline import runner; sys.exit(runner.main(sys.argv[1], sys.argv[2:]))'
    result = subprocess.run([sys.executable, '-c', code, phase, '--project-root', str(project), *map(str, extra)],
                            env=env, cwd=tmp_path, capture_output=True, text=True, timeout=600)
    assert result.returncode == 0, (phase, result.stdout[-3000:], result.stderr[-3000:])


def digest_without_descriptions(root, skip=()):
    """Compare older publications after disregarding the four newly allowed sidecar fields."""
    found = digest(root, skip)
    for rel in found:
        path = root / rel
        if path.suffix == '.json' and path.with_suffix('.nii.gz').is_file():
            sidecar = fsutil.read_json(path)
            metadata = {k: v for k, v in sidecar.items() if k not in nifti.DESCRIPTION_FIELDS}
            found[rel] = hashlib.sha256(json.dumps(metadata, sort_keys=True).encode()).hexdigest()
    return found


def allow_sidecar_hashes_only(monkeypatch):
    sha256 = fsutil.sha256

    def hash_sidecar(path, *args, **kwargs):
        assert Path(path).suffix == '.json', 'the upgrade hashed a ZIP or image'
        return sha256(path, *args, **kwargs)

    monkeypatch.setattr(fsutil, 'sha256', hash_sidecar)


def test_upgrade_from_0_3_0_republishes_each_visit_once_with_the_same_images(project, tmp_path, converter,
                                                                          monkeypatch, capsys):
    """After the 0.3.0 release prepared, converted and published (both layouts), 0.21.0 hashes no ZIP and converts
    no session. The current release also backfills scan descriptions. The selector version and source receipts
    republish each visit once. Non-description sidecar fields, images, gradients and BIDS dataset files are retained
    apart from the .bidsignore update and the T1 reslice that 0.3.0 copied into T1/."""
    env = release_0_3_0(tmp_path)
    for name in ('S001_20260725.zip', 'S002_20260725.zip'):
        archive_objects(project, name, exam(tmp_path, extra=DERIVED_SERIES[:1]))
    profile = write_profile(tmp_path)
    run_release(env, tmp_path, 'prepare', project)
    run_release(env, tmp_path, 'convert', project, '--dcm2niix-bin', converter)
    run_release(env, tmp_path, 'select', project, '--profile', profile, '--publish')
    run_release(env, tmp_path, 'select', project, '--profile', profile, '--bids', '--publish')
    published = {root: digest_without_descriptions(project / root) for root in ('Selected', 'BIDS')}
    reslices = set()
    for v in rows(project / 'Selected/selection_volumes.csv'):
        if v['series_number'] == '301':
            stem = f"Subjects/{v['subject_id']}/{v['session']}/{v['selected_path'][:-7]}"
            reslices |= {stem + '.nii.gz', stem + '.json'}
    assert len(reslices) == 4 and all('/T1/' in p for p in reslices)  # 0.3.0 copied each visit's reslice
    hashed, original = [], fsutil.sha256
    monkeypatch.setattr(fsutil, 'sha256', lambda *args, **kwargs: hashed.append(args[0]) or original(*args, **kwargs))
    assert call(project, 'prepare') == 0
    assert hashed == []
    monkeypatch.setattr(convert, 'convert_one', lambda *args, **kwargs: pytest.fail('0.19.0 converted a session'))
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0
    assert hashed and all(Path(p).suffix == '.json' for p in hashed)
    log_path = project / 'Reports/pipeline.log'
    seen = len(log_path.read_text(encoding='utf-8'))
    capsys.readouterr()
    for layout, cached in (((), 0), (('--bids',), 2)):  # 0.29.6 reads the headers once more
        assert select(project, tmp_path, *layout, '--publish') == 0
        assert f'evaluated=2 cached={cached}' in capsys.readouterr().out.split(' END ', 1)[1]
    assert log_path.read_text(encoding='utf-8')[seen:].count('published=2 unchanged=0 ') == 2  # one per layout
    republished = {root: digest(project / root) for root in ('Selected', 'BIDS')}
    # Ignore the four new sidecar fields for comparison with the old publication.
    rewritten = ('selection.csv', 'selection_volumes.csv', 'selection.json', '.selection.json',
                 '.pipeline_complete.json', '.inventory.json', '.bidsignore', '.bids_export.json', *RECORD)
    for root in ('Selected', 'BIDS'):
        kept = {p: h for p, h in published[root].items() if p.rsplit('/', 1)[-1] not in rewritten and p not in reslices}
        now = {p: h for p, h in digest_without_descriptions(project / root).items()
               if p.rsplit('/', 1)[-1] not in rewritten}
        assert now == kept
    manifest = json.loads((project / 'Selected/Subjects/S001/20260725/selection.json').read_text())
    assert manifest['selector_version'] == '0.33.5+rules16'
    seen = len(log_path.read_text(encoding='utf-8'))
    for layout in ((), ('--bids',)):
        assert select(project, tmp_path, *layout, '--publish') == 0
    assert log_path.read_text(encoding='utf-8')[seen:].count('published=0 unchanged=2 ') == 2
    assert {root: digest(project / root, RECORD) for root in ('Selected', 'BIDS')} == \
        {root: {p: h for p, h in found.items() if p not in RECORD} for root, found in republished.items()}


def test_upgrade_from_0_7_0_redoes_nothing_and_sets_aside_waiting_duplicates(project, tmp_path, converter,
                                                                            monkeypatch, capsys):
    """0.7.0 left two copies of prepared sessions in Uploads/, cached as duplicates: the same archive, and the same
    objects in another archive. 0.8.0 sets both aside in DUPLICATES/ from its cache, reading no ZIP, and converts
    nothing (from 0.20.0 into DUPLICATES/Subjects/<ID>/). 0.8.0 to 0.13.1 republished nothing (SELECTOR_VERSION
    0.6.0+rules5); 0.14.0 (0.14.0+rules6) republished each visit once, and so do 0.19.0 (0.19.0+rules7) and 0.21.0
    (0.33.5+rules16), with the same images, and then nothing."""
    env = old_release(tmp_path, RELEASE_0_7_0, '0.7.0')
    for name in ('S001_20260725.zip', 'S002_20260725.zip'):
        archive_objects(project, name, exam(tmp_path))
    profile = write_profile(tmp_path)
    run_release(env, tmp_path, 'prepare', project)
    uploads = project / 'DicomUploads'
    same = uploads / 'Uploads/again/S001_20260725.zip'
    same.parent.mkdir(parents=True)
    shutil.copy2(uploads / 'SubjectsSorted/S001/S001_20260725.zip', same)
    repack = uploads / 'Uploads/repack/S002_20260725.zip'
    repack.parent.mkdir(parents=True)
    with zipfile.ZipFile(uploads / 'SubjectsSorted/S002/S002_20260725.zip') as z:
        members = [z.read(info) for info in z.infolist()]
    with zipfile.ZipFile(repack, 'w', zipfile.ZIP_DEFLATED) as z:
        for i, data in enumerate(reversed(members)):
            z.writestr(f'other/{i}.dcm', data)
    run_release(env, tmp_path, 'prepare', project)
    assert same.exists() and repack.exists()  # 0.7.0 leaves the copies where they are
    run_release(env, tmp_path, 'convert', project, '--dcm2niix-bin', converter)
    run_release(env, tmp_path, 'select', project, '--profile', profile, '--publish')
    published = digest_without_descriptions(project / 'Selected')
    allow_sidecar_hashes_only(monkeypatch)
    monkeypatch.setattr(prepare, 'extract_archive', lambda *args, **kwargs: pytest.fail('0.8.0 read a ZIP'))
    log_path = project / 'Reports/pipeline.log'
    seen = len(log_path.read_text(encoding='utf-8'))
    assert call(project, 'prepare') == 0
    assert (uploads / 'DUPLICATES/Subjects/S001/S001_20260725.zip').exists()
    assert (uploads / 'DUPLICATES/Subjects/S002/S002_20260725.zip').exists()
    assert not same.exists() and not repack.exists() and not any((uploads / 'Uploads').iterdir())
    assert json.loads((project / 'Reports/.state/index.json').read_text())['issues'] == {}
    assert 'Set aside 2 duplicates in ' in log_path.read_text(encoding='utf-8')[seen:]
    monkeypatch.setattr(convert, 'convert_one', lambda *args, **kwargs: pytest.fail('0.8.0 converted a session'))
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0
    seen = len(log_path.read_text(encoding='utf-8'))
    assert select(project, tmp_path, '--publish') == 0
    assert 'published=2 unchanged=0 ' in log_path.read_text(encoding='utf-8')[seen:]
    republished = digest(project / 'Selected', RECORD)
    comparable = digest_without_descriptions(project / 'Selected', RECORD)
    assert set(comparable) == set(published) and kept(comparable) == kept(published) and comparable != published
    seen = len(log_path.read_text(encoding='utf-8'))
    assert select(project, tmp_path, '--publish') == 0
    assert 'published=0 unchanged=2 ' in log_path.read_text(encoding='utf-8')[seen:]
    assert digest(project / 'Selected', RECORD) == republished


def test_upgrade_from_0_8_0_redoes_nothing_and_summarize_reads_its_report(project, tmp_path, converter,
                                                                        monkeypatch, capsys):
    """After 0.8.0 prepared, converted and published (both layouts), summarize --output-root (cohort in 0.9.0 to
    0.11.0) reads the selection.csv that 0.8.0 wrote, warning that it has no run record and requiring nothing. The
    new release then hashes and extracts no ZIP and converts nothing, and republishes each visit once (0.33.5+rules16):
    each root keeps every image, technical sidecar field and dataset file, apart from the new run record,
    not_current.csv and the three lines .bidsignore gains. The next run republishes nothing."""
    env = old_release(tmp_path, RELEASE_0_8_0, '0.8.0')
    for name in ('S001_20260725.zip', 'S002_20260725.zip'):
        archive_objects(project, name, exam(tmp_path))
    profile = write_profile(tmp_path)
    run_release(env, tmp_path, 'prepare', project)
    run_release(env, tmp_path, 'convert', project, '--dcm2niix-bin', converter)
    run_release(env, tmp_path, 'select', project, '--profile', profile, '--publish')
    run_release(env, tmp_path, 'select', project, '--profile', profile, '--bids', '--publish')
    published = {root: digest_without_descriptions(project / root) for root in ('Selected', 'BIDS')}
    assert not (project / 'Selected' / selection.RUN_RECORD).exists()
    capsys.readouterr()
    selected = ['--project-root', str(project), '--output-root', str(project / 'Selected')]
    assert runner.main('summarize', [*selected, '--min-visits', '1']) == 0
    out = capsys.readouterr().out
    assert out.startswith('WARNING: no run record (selection_run.json)')
    assert 'no modality required (no run record)' in out and '2 qualify now' in out
    assert 'no prepare or convert work (by the file time)' in out
    allow_sidecar_hashes_only(monkeypatch)
    monkeypatch.setattr(prepare, 'extract_archive', lambda *args, **kwargs: pytest.fail('0.9.0 read a ZIP'))
    assert call(project, 'prepare') == 0
    monkeypatch.setattr(convert, 'convert_one', lambda *args, **kwargs: pytest.fail('0.9.0 converted a session'))
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0
    log_path = project / 'Reports/pipeline.log'
    seen = len(log_path.read_text(encoding='utf-8'))
    for layout in ((), ('--bids',)):
        assert select(project, tmp_path, *layout, '--publish') == 0
    assert log_path.read_text(encoding='utf-8')[seen:].count('published=2 unchanged=0 ') == 2
    now = {root: {p: h for p, h in digest_without_descriptions(project / root, RECORD + ('.bidsignore',)).items()
                  if not p.startswith('summary/')} for root in ('Selected', 'BIDS')}
    before = {root: {p: h for p, h in found.items() if p != '.bidsignore'} for root, found in published.items()}
    assert {root: set(found) for root, found in now.items()} == {root: set(found) for root, found in before.items()}
    assert {root: kept(found) for root, found in now.items()} == {root: kept(found) for root, found in before.items()}
    seen = len(log_path.read_text(encoding='utf-8'))
    for layout in ((), ('--bids',)):
        assert select(project, tmp_path, *layout, '--publish') == 0
    assert log_path.read_text(encoding='utf-8')[seen:].count('published=0 unchanged=2 ') == 2
    assert all((project / root / selection.RUN_RECORD).is_file() for root in ('Selected', 'BIDS'))
    lines = set((project / 'BIDS/.bidsignore').read_text(encoding='utf-8').splitlines())
    assert {'selection_run.json', 'cohort', 'summary'} <= lines
    capsys.readouterr()
    assert runner.main('summarize', [*selected, '--min-visits', '1', '--no-plots']) == 0
    assert 'WARNING' not in capsys.readouterr().out
    # The criteria plots, from the selection.csv 0.8.0 wrote (the first run above).
    first = sorted((project / 'Selected/summary').iterdir())[0]
    assert (first / 'tables/funnel.csv').is_file()
    assert (first / 'plots/funnel.png').is_file() == plots.available()


def test_upgrade_from_0_9_0_redoes_nothing(project, tmp_path, converter, monkeypatch, capsys):
    """After 0.9.0 prepared, converted and published (both layouts), 0.10.0 hashes and extracts no ZIP and converts
    nothing; summarize reads every visit's headers once more, because 0.29.6 reads the names' contrast words anew, and
    then from the cache, opening no DICOM file; summarize --output-root
    reads 0.9.0's selection.csv and run record, warns only that convert did work after that select (the
    description update), and writes its plots. 0.10.0 to 0.13.1 republished
    nothing; 0.14.0 (0.14.0+rules6) republished each visit once, and so do 0.19.0 (0.19.0+rules7) and 0.21.0
    (0.33.5+rules16). The series records read again hold the same facts.
    Published sidecars gain descriptions while image files are unchanged. The next run republishes nothing."""
    env = old_release(tmp_path, RELEASE_0_9_0, '0.9.0')
    for name in ('S001_20260725.zip', 'S002_20260725.zip'):
        archive_objects(project, name, exam(tmp_path))
    profile = write_profile(tmp_path)
    run_release(env, tmp_path, 'prepare', project)
    run_release(env, tmp_path, 'convert', project, '--dcm2niix-bin', converter)
    run_release(env, tmp_path, 'select', project, '--profile', profile, '--bids', '--publish')
    run_release(env, tmp_path, 'select', project, '--profile', profile, '--publish')
    # Run IDs are compared to the second: a convert that starts in the select's second is not seen as later.
    time.sleep(1.1)
    published = {root: digest_without_descriptions(project / root, RECORD) for root in ('Selected', 'BIDS')}
    cache = {p: json.loads(data) for p, data in cache_files(project).items()}
    allow_sidecar_hashes_only(monkeypatch)
    monkeypatch.setattr(prepare, 'extract_archive', lambda *args, **kwargs: pytest.fail('0.10.0 read a ZIP'))
    assert call(project, 'prepare') == 0
    monkeypatch.setattr(convert, 'convert_one', lambda *args, **kwargs: pytest.fail('0.10.0 converted a session'))
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0
    capsys.readouterr()
    assert runner.main('summarize', ['--project-root', str(project), '--no-plots']) == 0
    assert 'header facts from the cache for 0 sessions, read for 2' in capsys.readouterr().out
    import pydicom
    monkeypatch.setattr(pydicom, 'dcmread', lambda *args, **kwargs: pytest.fail('0.10.0 read a DICOM header'))
    assert runner.main('summarize', ['--project-root', str(project), '--no-plots']) == 0
    assert 'header facts from the cache for 2 sessions, read for 0' in capsys.readouterr().out
    updated = {p: json.loads(data) for p, data in cache_files(project).items()}
    for p, old in cache.items():  # the same facts again; a field that is new since 0.9.0 is empty here
        assert set(updated[p]['series']) == set(old['series'])
        for key, record in old['series'].items():
            now = updated[p]['series'][key]
            assert {f: now.get(f) for f in {*now, *record}} == {f: record.get(f) for f in {*now, *record}}
    assert all(updated[p]['conversion_receipt_id'] != old['conversion_receipt_id'] for p, old in cache.items())
    capsys.readouterr()
    assert runner.main('summarize', ['--project-root', str(project), '--output-root', str(project / 'Selected'),
                                     '--min-visits', '1']) == 0  # 0.9.0's selection.csv and run record
    out = capsys.readouterr().out
    # The description update is convert work after 0.9.0's select: the one warning says so.
    assert [line for line in out.splitlines() if line.startswith('WARNING')] == [
        'WARNING: prepare or convert did work after this select (1 run in the run history): selection.csv may be '
        'out of date; rerun select']
    assert '2 qualify now' in out and 'by select 0.9.0' in out
    folder = next((project / 'Selected/summary').iterdir())
    assert (folder / 'tables/chain_quality.csv').is_file()
    assert (folder / 'plots/timelines.pdf').is_file() == plots.available()
    log_path = project / 'Reports/pipeline.log'
    seen = len(log_path.read_text(encoding='utf-8'))
    for layout in (('--bids',), ()):
        assert select(project, tmp_path, *layout, '--publish') == 0
    log = log_path.read_text(encoding='utf-8')[seen:]
    assert log.count('evaluated=2 cached=2 ') == 2 and log.count('published=2 unchanged=0 ') == 2
    now = {root: {p: h for p, h in digest_without_descriptions(project / root, RECORD).items()
                  if not p.startswith('summary/')}
           for root in ('Selected', 'BIDS')}
    assert {root: set(found) for root, found in now.items()} == {root: set(found) for root, found in published.items()}
    assert {p: h for p, h in kept(now['BIDS']).items() if p != '.bidsignore'} == {
        p: h for p, h in kept(published['BIDS']).items() if p != '.bidsignore'}
    assert kept(now['Selected']) == kept(published['Selected'])
    seen = len(log_path.read_text(encoding='utf-8'))
    for layout in (('--bids',), ()):
        assert select(project, tmp_path, *layout, '--publish') == 0
    log = log_path.read_text(encoding='utf-8')[seen:]
    assert log.count('evaluated=2 cached=2 ') == 2 and log.count('published=0 unchanged=2 ') == 2
    lines = (project / 'BIDS/.bidsignore').read_text(encoding='utf-8').splitlines()
    assert 'summary' in lines and lines.index('summary') == lines.index('cohort') + 1
