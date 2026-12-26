"""The export command (0.18.0) on a synthetic BIDS root made by select --bids --publish with the fake converter.

Collaborator mode without defacing, the key, every table, the NIfTI and gzip rewriting, the leak check and the
refusals; public mode and --deface refuse without FSL and pydeface. The defacing itself is in test_export_deface.py.
These tests need no numpy, nibabel or matplotlib (the no-plots CI job runs them). Every code, date and value here is
made up.
"""
import csv
from datetime import date
import gzip
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import signal
import struct
import subprocess
from types import SimpleNamespace

from pydicom.uid import generate_uid
import pytest

from mri_dicom_pipeline import export, fsutil, nifti, runner
from mri_dicom_pipeline.export import labels, leaks, tables
from support import fake_converter_script
from test_bids_export import DWI_READOUT, REVERSE_B0, TOF
from test_selection import FLAIR, SWI, T1, convert_sessions, select, series, tree

VISITS = {'7701': ['20150310', '20160415', '20170520'], '7702': ['20160415', '20180101']}
DEMOGRAPHICS = ('subject_id,sex,birth_date\n7701,F,1926-06-01\n7702,male,1980-01-15\n'
                '7799,somewhere else,1970-01-01\n')
MEASURE = ('subject_id,date,score\n7701,2015-03-01,45\n7701,2016-04-20,47\n7701,2016-04-20,48\n'
           '7701,2017-05-20,abc\n7701,,50\n7702,2016-04-15,52\n7702,2018-01-01,\n7799,2016-01-01,40\n'
           ',2016-01-01,41\n07702,2018-02-01,53\n')
BIRTHS = ('1926-06-01', '1980-01-15')


def full_visit(tmp, day):
    """3D T1, a post-contrast 3D T1, 3D FLAIR, DWI with its gradients and a reverse b0 (a field map)."""
    study, frame = generate_uid(), generate_uid()
    objects = []
    for number, description, time, fields in (
            (3, 'SAG 3D T1 BRAVO', '100500', T1), (5, 'SAG 3D FLAIR', '101000', FLAIR),
            (9, 'AX DWI', '102000', DWI_READOUT), (10, 'AX DWI', '102500', REVERSE_B0),
            (13, 'SAG 3D T1 BRAVO', '104000', dict(T1, ContrastBolusAgent='GADAVIST'))):
        objects += series(tmp, study, frame, number, description, time, dict(fields, StudyDate=day))
    return objects


def susceptibility_visit(tmp, day):
    """3D T1, SWI magnitude and phase, the scanner's SWI, minIP and QSM, and TOF with its MIP."""
    study, frame = generate_uid(), generate_uid()
    objects = []
    for number, description, time, fields, image_type in (
            (3, 'SAG 3D T1 BRAVO', '100500', T1, None),
            (20, 'AX SWI', '101000', SWI, ['ORIGINAL', 'PRIMARY', 'M']),
            (21, 'AX SWI', '101000', SWI, ['ORIGINAL', 'PRIMARY', 'P']),
            (22, 'AX SWI', '101100', SWI, ['DERIVED', 'PRIMARY', 'SWI']),
            (23, 'AX SWI MinIP', '101100', SWI, ['DERIVED', 'PRIMARY', 'MIN IP']),
            (24, 'QSM', '101100', SWI, ['DERIVED', 'PRIMARY', 'QSM']),
            (30, 'TOF MRA', '102000', TOF, ['ORIGINAL', 'PRIMARY', 'M']),
            (31, 'TOF MRA MIP', '102000', TOF, ['DERIVED', 'PRIMARY', 'MIP'])):
        fields = dict(fields, StudyDate=day, **({'ImageType': image_type} if image_type else {}))
        objects += series(tmp, study, frame, number, description, time, fields)
    return objects


@pytest.fixture(scope='module')
def published(tmp_path_factory):
    """A project whose BIDS root holds two subjects: 7701 with three visits, 7702 with two. Built once per module."""
    tmp = tmp_path_factory.mktemp('export_source')
    project = tmp / 'project'
    project.mkdir()
    (project / 'sessions.csv').write_text('subject_id,scan_date\n' + ''.join(
        f'{code},{day}\n' for code, days in VISITS.items() for day in days))
    builders = {('7701', '20150310'): full_visit, ('7701', '20160415'): susceptibility_visit,
                ('7701', '20170520'): full_visit, ('7702', '20160415'): full_visit,
                ('7702', '20180101'): susceptibility_visit}
    with pytest.MonkeyPatch.context() as mp:
        for name in ('FAKE_CONVERTER_DIMS', 'FAKE_CONVERTER_HEADER_TEXT', 'FAKE_CONVERTER_SCANNER'):
            mp.setenv(name, '1')
        converter = fake_converter_script(tmp / 'fake_converter.py')
        convert_sessions(project, tmp, converter, {f'{code}_{day}.zip': build(tmp, day)
                                                   for (code, day), build in builders.items()})
        assert select(project, tmp, '--bids', '--publish', '--bids-contrast-agent', 'gadolinium') == 0
    return project / 'BIDS'


@pytest.fixture
def root(published, tmp_path):
    """A copy of the published root, for a test that may change it."""
    copy = tmp_path / 'BIDS'
    shutil.copytree(published, copy)
    return copy


def run_export(tmp_path, root, *extra, mode='dua', output=None, name='Test export'):
    return runner.main('export', ['--project-root', str(tmp_path), '--mode', mode, '--bids-root', str(root),
                                  '--output', str(output or tmp_path / 'out'), '--name', name, *map(str, extra)])


def inputs(tmp_path):
    demographics, measure = tmp_path / 'demographics.csv', tmp_path / 'measure.csv'
    demographics.write_text(DEMOGRAPHICS)
    measure.write_text(MEASURE)
    return ['--demographics', demographics, '--sex-column', 'sex', '--birth-date-column', 'birth_date',
            '--measure', measure, '--measure-column', 'score', '--measure-name', 'SDMT']


def write_key(path, text):
    """A key as its owner keeps it: export refuses one that others can read (0.25.0, POSIX)."""
    path.write_text(text)
    path.chmod(0o600)


def table(path):
    lines = Path(path).read_text(encoding='utf-8').splitlines()
    return [dict(zip(lines[0].split('\t'), line.split('\t'))) for line in lines[1:]]


def reports(tmp_path):
    return sorted((tmp_path / 'Reports' / 'export').iterdir())


def report_rows(path):
    with Path(path).open(newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def nifti_head(path):
    """(gzip flags, gzip mtime, the decompressed header and extension flag)."""
    raw = Path(path).read_bytes()
    with gzip.open(path, 'rb') as f:
        head = f.read(352)
    return raw[3], struct.unpack('<I', raw[4:8])[0], head


def assert_no_identifiers(text):
    for code in VISITS:
        assert code not in text
    for days in VISITS.values():
        for day in days:
            assert day not in text and date(int(day[:4]), int(day[4:6]), int(day[6:])).isoformat() not in text
    for birth in BIRTHS:
        assert birth not in text


# ---- collaborator mode ---------------------------------------------------------------------------------------------

def test_collaborator_export_writes_new_tables_and_clean_images(root, tmp_path, capsys):
    capsys.readouterr()
    assert run_export(tmp_path, root, *inputs(tmp_path)) == 0
    console = capsys.readouterr().out
    out = tmp_path / 'out'
    files = tree(out)
    # No hidden file but .bidsignore, none of the root's own files, and the sessions numbered in date order.
    assert [f for f in files if any(part.startswith('.') for part in f.split('/'))] == ['.bidsignore']
    assert not {'selection.csv', 'selection_volumes.csv', 'selection_run.json', 'README.md'} & set(files)
    assert sorted({f.split('/')[1] for f in files if f.startswith('sub-7701/ses-')}) == ['ses-01', 'ses-02', 'ses-03']
    assert sorted({f.split('/')[1] for f in files if f.startswith('sub-7702/ses-')}) == ['ses-01', 'ses-02']
    p = 'sub-7701/ses-01/anat/sub-7701_ses-01'
    assert {f'{p}_T1w.nii.gz', f'{p}_ce-gadolinium_T1w.nii.gz', f'{p}_FLAIR.json',
            'sub-7701/ses-01/dwi/sub-7701_ses-01_dwi.bval',
            'sub-7701/ses-01/fmap/sub-7701_ses-01_acq-dwi_dir-j_epi.json',
            'sub-7701/ses-02/anat/sub-7701_ses-02_acq-swi_part-phase_T2starw.nii.gz',
            'sub-7701/ses-02/anat/sub-7701_ses-02_rec-mip_angio.nii.gz', 'code/bids_filter_precontrast.json',
            'measures/SDMT.tsv', 'phenotype/SDMT.json', 'README', 'dataset_description.json'} <= set(files)
    description = json.loads((out / 'dataset_description.json').read_text())
    assert (description['Name'], description['DatasetType'], description['GeneratedBy'][0]['Description']) == \
        ('Test export', 'raw', 'export --mode dua')
    assert table(out / 'participants.tsv') == [{'participant_id': 'sub-7701', 'sex': 'F'},
                                               {'participant_id': 'sub-7702', 'sex': 'M'}]
    sessions = table(out / 'sub-7701/sub-7701_sessions.tsv')
    assert [(s['session_id'], s['days_since_first_visit'], s['visit_date'], s['age']) for s in sessions] == [
        ('ses-01', '0', '2015-03-10', '88.7'), ('ses-02', '402', '2016-04-15', '89.8'),
        ('ses-03', '802', '2017-05-20', '90.9')]
    assert {(s['scanner_manufacturer'], s['scanner_model'], s['field_strength']) for s in sessions} == \
        {('GE MEDICAL SYSTEMS', 'SIGNA Premier', '3')}
    assert set(json.loads((out / 'sub-7701/sub-7701_sessions.json').read_text())) == set(sessions[0])
    assert [s['age'] for s in table(out / 'sub-7702/sub-7702_sessions.tsv')] == ['36.2', '37.9']
    # scans.tsv: the new path only, standard files only.
    scans = table(out / 'sub-7701/ses-02/sub-7701_ses-02_scans.tsv')
    assert set(scans[0]) == {'filename'}
    assert not any(s['filename'].endswith(('_swi.nii.gz', '_minIP.nii.gz', '_QSM.nii.gz')) for s in scans)
    # Sidecars: technical fields and select's additions only; IntendedFor follows the new names.
    fmap = json.loads((out / 'sub-7701/ses-01/fmap/sub-7701_ses-01_acq-dwi_dir-j_epi.json').read_text())
    assert fmap['IntendedFor'] == ['bids::sub-7701/ses-01/dwi/sub-7701_ses-01_dwi.nii.gz']
    post = json.loads((out / f'{p}_ce-gadolinium_T1w.json').read_text())
    assert post['ContrastBolusIngredient'] == 'GADOLINIUM'
    assert set(post) <= nifti.TECH_FIELDS | {'ContrastBolusIngredient'}
    # The images: same voxels and geometry, no header text, no extension, a gzip header with no name and no time.
    for f in files:
        if f.endswith('.nii.gz'):
            flags, mtime, head = nifti_head(out / f)
            assert (flags, mtime) == (0, 0)
            assert not any(head[a:b].strip(b'\0') for a, b in nifti.TEXT_FIELDS[348])
            assert head[348:352] == bytes(4) and struct.unpack('<f', head[108:112])[0] == 352
    rows = {r['export']: r for r in report_rows(reports(tmp_path)[0] / 'files.csv')}
    t1 = rows[f'{p}_T1w.nii.gz']
    assert t1['source'] == 'sub-7701/ses-20150310/anat/sub-7701_ses-20150310_T1w.nii.gz'
    with gzip.open(root / t1['source']) as f:
        assert f.read(352)[148:150] == b'TE'  # the source had header text and an extension
    assert nifti.same_image(nifti.image_signature(root / t1['source']), nifti.image_signature(out / t1['export']))
    assert t1['sha256'] == hashlib.sha256((out / t1['export']).read_bytes()).hexdigest()
    assert len(rows) == len(files) - len([f for f in files if not f.startswith('sub-') or f.endswith(
        ('_scans.tsv', '_sessions.tsv', '_sessions.json'))])
    assert report_rows(reports(tmp_path)[0] / 'omitted.csv') == []
    options = json.loads((reports(tmp_path)[0] / 'options.json').read_text())
    assert (options['outcome'], options['counts']['sessions']) == ('ok', 5)
    # The measure: both tables hold the same tests; days count from the first exported visit.
    long = table(out / 'measures/SDMT.tsv')
    assert [(r['participant_id'], r['value'], r['days_since_first_visit'], r['test_date']) for r in long] == [
        ('sub-7701', '45', '-9', '2015-03-01'), ('sub-7701', '47', '407', '2016-04-20'),
        ('sub-7702', '52', '0', '2016-04-15'), ('sub-7702', '53', '657', '2018-02-01')]
    wide = table(out / 'phenotype/SDMT.tsv')
    assert [list(r.values()) for r in wide] == [
        ['sub-7701', '45', '-9', '2015-03-01', '47', '407', '2016-04-20'],
        ['sub-7702', '52', '0', '2016-04-15', '53', '657', '2018-02-01']]
    assert set(json.loads((out / 'phenotype/SDMT.json').read_text())) == {'MeasurementToolMetadata', *wide[0]}
    assert (out / '.bidsignore').read_text().splitlines()[-1] == 'measures'
    # Counts only on the console, and the README names no code, date or path.
    assert 'Export (dua): 2 subjects, 5 sessions' in console
    assert ('SDMT: 4 tests of exported subjects; left out: 1 row without a subject ID, 1 row of other subjects, '
            '1 blank value, 1 unreadable date, 1 not a number, 1 duplicate') in console
    assert 'Ages: 5 of 5 sessions' in console and 'Sex: 2 of 2 subjects' in console
    assert_no_identifiers(console.replace(str(tmp_path), ''))
    readme = (out / 'README').read_text()
    assert_no_identifiers(readme)
    assert 'real dates' in readme and 'not defaced' in readme


def test_two_runs_write_the_same_bytes_with_any_number_of_workers(root, tmp_path):
    assert run_export(tmp_path, root, '--workers', '1', output=tmp_path / 'one') == 0
    assert run_export(tmp_path, root, '--workers', '3', output=tmp_path / 'three') == 0
    one, three = tmp_path / 'one', tmp_path / 'three'
    assert tree(one) == tree(three)
    assert all((one / f).read_bytes() == (three / f).read_bytes() for f in tree(one))
    assert not (one / 'participants.json').read_text().count('sex')  # no --demographics: no sex column


def test_subjects_limit_the_export(root, tmp_path, capsys):
    listing = tmp_path / 'ids.csv'
    listing.write_text('subject_id\n7702\n7703\n')
    capsys.readouterr()
    assert run_export(tmp_path, root, '--subjects', listing) == 0
    assert [p.name for p in (tmp_path / 'out').glob('sub-*')] == ['sub-7702']
    assert '--subjects: 1 listed subject has no visit in the BIDS root' in capsys.readouterr().out
    listing.write_text('subject_id\n7703\n')
    assert run_export(tmp_path, root, '--subjects', listing, output=tmp_path / 'none') == 2
    assert not (tmp_path / 'none').exists()


def test_a_visit_with_no_data_file_is_not_exported(root, tmp_path, capsys):
    """A visit select published with nothing exportable holds its hidden manifest and receipt only (R4-F-003)."""
    folder = root / 'sub-7701/ses-20150310'
    manifest = json.loads((folder / '.selection.json').read_text())
    manifest['files'] = []
    raw = (json.dumps(manifest, sort_keys=True, indent=1) + '\n').encode()
    for p in list(folder.iterdir()):
        if p.is_dir():
            shutil.rmtree(p)
        elif not p.name.startswith('.'):
            p.unlink()
    (folder / '.selection.json').write_bytes(raw)
    receipt = json.loads((folder / '.pipeline_complete.json').read_text())
    receipt['selection_sha256'] = hashlib.sha256(raw).hexdigest()
    (folder / '.pipeline_complete.json').write_text(json.dumps(receipt))
    (folder / '.inventory.json').write_text(json.dumps({'files': []}))
    capsys.readouterr()
    assert run_export(tmp_path, root) == 0
    assert 'Not exported: 1 visit with no data file in the BIDS root' in capsys.readouterr().out
    sessions = table(tmp_path / 'out/sub-7701/sub-7701_sessions.tsv')
    assert [(s['session_id'], s['days_since_first_visit'], s['visit_date']) for s in sessions] == [
        ('ses-01', '0', '2016-04-15'), ('ses-02', '400', '2017-05-20')]


# ---- the key -------------------------------------------------------------------------------------------------------

def test_renumbered_labels_are_stable_and_the_key_grows(root, tmp_path):
    key = tmp_path / 'private' / 'key.csv'
    listing = tmp_path / 'ids.csv'
    listing.write_text('subject_id\n7702\n')
    assert run_export(tmp_path, root, '--renumber', '--key', key, '--subjects', listing, output=tmp_path / 'a') == 0
    assert key.read_text() == 'study_code,export_label\n7702,sub-001\n'
    assert [p.name for p in (tmp_path / 'a').glob('sub-*')] == ['sub-001']
    assert run_export(tmp_path, root, '--renumber', '--key', key, output=tmp_path / 'b') == 0
    assert key.read_text() == 'study_code,export_label\n7702,sub-001\n7701,sub-002\n'
    b = tmp_path / 'b'
    assert table(b / 'participants.tsv') == [{'participant_id': 'sub-001'}, {'participant_id': 'sub-002'}]
    assert (b / 'sub-001/ses-02/anat/sub-001_ses-02_angio.nii.gz').exists()
    for f in tree(b):
        assert '7701' not in f and '7702' not in f
        if not f.endswith('.nii.gz'):
            assert '7701' not in (b / f).read_text() and '7702' not in (b / f).read_text()
    # A subset keeps the key's labels, so one export can skip a number; the key is unchanged.
    listing.write_text('subject_id\n7701\n')
    assert run_export(tmp_path, root, '--renumber', '--key', key, '--subjects', listing, output=tmp_path / 'c') == 0
    assert [p.name for p in (tmp_path / 'c').glob('sub-*')] == ['sub-002']
    assert key.read_text() == 'study_code,export_label\n7702,sub-001\n7701,sub-002\n'


def test_new_labels_come_in_a_random_order(monkeypatch):
    codes = [str(7700 + k) for k in range(1, 13)]
    orders = []
    for seed in (1, 2):
        monkeypatch.setattr(labels, 'SystemRandom', lambda seed=seed: random.Random(seed))
        names, rows, counts = labels.assign(codes, {'rows': [], 'by_subject': {}})
        assert sorted(names.values()) == [f'{k:03d}' for k in range(1, 13)]  # 1 to N, no gap
        assert counts == {'reused': 0, 'made': 12}
        orders.append([names[c] for c in codes])
    assert orders[0] != orders[1] and orders[0] != sorted(orders[0])
    names, rows, counts = labels.assign(['7701', '7750'], {'rows': [('7701', 1, '001')], 'by_subject': {'7701': '001'}})
    assert (names, counts) == ({'7701': '001', '7750': '002'}, {'reused': 1, 'made': 1})
    assert labels.key_text(rows) == b'study_code,export_label\n7701,sub-001\n7750,sub-002\n'


@pytest.mark.parametrize('text, message', [
    ('code,label\n7701,sub-001\n', 'has no column "study_code"'),
    ('study_code,export_label,note\n7701,sub-001,x\n', 'header must be exactly'),
    ('study_code,export_label\n7701,sub-001\n7702,sub-003\n', 'without gaps'),
    ('study_code,export_label\n7701,sub-001\n7701,sub-002\n', 'appears twice'),
    ('study_code,export_label\n7701,001\n', 'not sub- and digits'),
    ('study_code,export_label\n7701,sub-001\n07701,sub-002\n', 'two rows of the --key file'),
    ('study_code,export_label\n7701,\n', 'lacks a study code or a label'),
])
def test_a_malformed_key_is_refused(root, tmp_path, capsys, text, message):
    key = tmp_path / 'key.csv'
    write_key(key, text)
    assert run_export(tmp_path, root, '--renumber', '--key', key) == 2
    assert message in capsys.readouterr().err
    assert not (tmp_path / 'out').exists() and key.read_text() == text


# ---- refusals ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('extra, message', [
    (['--key', 'k.csv'], '--key needs --renumber or --mode public'),
    (['--renumber'], '--renumber needs --key FILE'),
    (['--deface'], '--deface: defacing needs '),
    (['--subject-column', 'id'], '--subject-column needs --subjects'),
    (['--sex-column', 'sex'], '--sex-column needs --demographics'),
    (['--measure-name', 'SDMT'], '--measure-name needs --measure'),
    (['--measure', 'm.csv', '--measure-column', 'score'], '--measure needs --measure-name'),
    (['--measure', 'm.csv', '--measure-column', 'score', '--measure-name', 'SD MT'], 'letters, digits, - and _'),
    (['--demographics', 'd.csv', '--sex-column', 'sex'], 'either --birth-date-column'),
    (['--demographics', 'd.csv', '--sex-column', 'sex', '--age-column', 'age'], 'go together'),
    (['--demographics', 'd.csv', '--sex-column', 'sex', '--birth-date-column', 'sex'], 'different columns'),
    (['--workers', '0'], '--workers must be 1 or more'),
])
def test_option_refusals(root, tmp_path, capsys, extra, message):
    assert run_export(tmp_path, root, *extra) == 2
    assert message in capsys.readouterr().err
    assert not (tmp_path / 'out').exists() and not (tmp_path / 'Reports').exists()


def test_public_mode_refuses_without_the_defacing_tools(root, tmp_path, capsys):
    """No FSL or pydeface here: on Windows the refusal says defacing needs Linux or macOS, elsewhere what is missing."""
    assert run_export(tmp_path, root, '--key', tmp_path / 'key.csv', mode='public') == 2
    assert '--mode public: defacing needs ' in capsys.readouterr().err
    assert run_export(tmp_path, root, mode='public') == 2  # the key comes first
    assert not (tmp_path / 'out').exists() and not (tmp_path / 'key.csv').exists()


def test_path_refusals(root, tmp_path, capsys):
    busy = tmp_path / 'busy'
    busy.mkdir()
    (busy / 'notes.txt').write_text('mine')
    assert run_export(tmp_path, root, output=busy) == 2
    assert 'exists and is not an empty folder' in capsys.readouterr().err
    assert run_export(tmp_path, root, output=root / 'derivatives' / 'copy') == 2
    assert 'overlaps' in capsys.readouterr().err
    assert run_export(tmp_path, root, '--renumber', '--key', root / 'key.csv') == 2
    assert '--key is inside the BIDS root' in capsys.readouterr().err
    assert run_export(tmp_path, root, '--renumber', '--key', tmp_path / 'out' / 'key.csv') == 2
    assert '--key is inside --output' in capsys.readouterr().err
    assert run_export(tmp_path, root, '--name', 'Line\nbreak') == 2
    fsutil.building_name(tmp_path / 'out').mkdir()
    assert run_export(tmp_path, root) == 2
    assert 'unfinished export of a stopped run' in capsys.readouterr().err
    empty = tmp_path / 'empty'
    empty.mkdir()
    assert run_export(tmp_path, root, output=empty) == 0  # an empty folder is fine
    assert (empty / 'participants.tsv').exists()


def test_a_root_select_did_not_make_is_refused(root, tmp_path, capsys):
    other = tmp_path / 'other'
    other.mkdir()
    (other / 'participants.tsv').write_text('participant_id\n')
    assert run_export(tmp_path, other) == 2
    assert 'is not a BIDS root made by select --bids --publish' in capsys.readouterr().err
    assert sorted(p.name for p in other.iterdir()) == ['participants.tsv']  # no lock file was made
    (root / 'sub-7702/ses-20180101/.pipeline_complete.json').unlink()
    assert run_export(tmp_path, root) == 2
    assert '1 ses- folder of the BIDS root lacks a complete select receipt' in capsys.readouterr().err


def test_a_changed_source_file_is_refused_and_nothing_is_written(root, tmp_path, capsys):
    t1 = root / 'sub-7702/ses-20160415/anat/sub-7702_ses-20160415_T1w.nii.gz'
    t1.write_bytes(t1.read_bytes()[:-10])
    assert run_export(tmp_path, root) == 2
    assert '1 file of the BIDS root is missing or differs from the inventory' in capsys.readouterr().err
    assert not (tmp_path / 'out').exists() and not (tmp_path / 'Reports').exists()


def test_a_file_changed_in_place_stops_the_copy(root, tmp_path, capsys):
    bval = root / 'sub-7701/ses-20170520/dwi/sub-7701_ses-20170520_dwi.bval'
    bval.write_bytes(bval.read_bytes().replace(b'1000', b'2000', 1))  # the same size
    assert run_export(tmp_path, root) == 2
    err = capsys.readouterr().err
    assert 'the export was not written (the file differs from its inventory)' in err
    assert_no_identifiers(err.replace(str(tmp_path), ''))
    assert not (tmp_path / 'out').exists() and not fsutil.building_name(tmp_path / 'out').exists()
    report = reports(tmp_path)[0]
    assert json.loads((report / 'options.json').read_text())['outcome'] == 'error'
    assert 'RUN ABORTED' in (report / 'export.log').read_text()


@pytest.mark.parametrize('dry_run', [False, True])
def test_an_unreadable_file_of_the_root_is_refused_without_its_path(root, tmp_path, capsys, monkeypatch, dry_run):
    """A read error while planning (a sidecar here) names no path: its path holds a study code and a date."""
    original = export.source.fsutil.retry_locked

    def denied(action):
        path = getattr(action, '__self__', None)
        if isinstance(path, Path) and path.name == 'sub-7701_ses-20160415_T1w.json':
            raise PermissionError(13, 'Permission denied', str(path))
        return original(action)
    monkeypatch.setattr(export.source.fsutil, 'retry_locked', denied)
    capsys.readouterr()
    assert run_export(tmp_path, root, *(['--dry-run'] if dry_run else [])) == 2
    err = capsys.readouterr().err
    assert "ERROR: the BIDS root can't be read (Permission denied)" in err
    assert_no_identifiers(err.replace(str(tmp_path), ''))
    assert not (tmp_path / 'out').exists() and not (tmp_path / 'Reports').exists()


def test_demographics_and_measure_refusals(root, tmp_path, capsys):
    demographics = tmp_path / 'demographics.csv'
    options = ['--demographics', demographics, '--sex-column', 'sex', '--birth-date-column', 'birth_date']
    for text, message in (
            ('subject_id,sex,birth_date\n7701,X,1926-06-01\n', "1 row of the --demographics file holds a sex value"),
            ('subject_id,sex,birth_date\n7701,F,1926-06-01\n7701,M,1926-06-01\n', 'rows in the --demographics '
                                                                                  'file that disagree'),
            ('subject_id,sex,birth_date\n7701,F,6/1/1926\n', 'give --demographics-date-order'),
            ('subject_id,sex,birth_date\n7701,F,2016-01-01\n', 'before the subject\'s birth'),
            ('subject_id,sex,birth_date\n7701,F,someday\n', "can't be read"),
            ('subject_id,sex\n7701,F\n', 'has no column "birth_date" (--birth-date-column)')):
        demographics.write_text(text)
        assert run_export(tmp_path, root, *options) == 2
        assert message in capsys.readouterr().err
    demographics.write_text('subject_id,sex,birth_date\n7701,F,1926-06-01\n7701,female,1926-06-01\n')
    assert run_export(tmp_path, root, *options, output=tmp_path / 'same') == 0  # two rows that agree are one
    measure = tmp_path / 'measure.csv'
    measure.write_text('subject_id,date,score\n7701,4/3/2016,45\n')
    assert run_export(tmp_path, root, '--measure', measure, '--measure-column', 'score', '--measure-name', 'SDMT') == 2
    assert 'give --measure-date-order' in capsys.readouterr().err
    assert not (tmp_path / 'out').exists()


def test_ambiguous_subject_cells_are_refused():
    cfg = SimpleNamespace(demographics_columns={'subject': 'subject_id', 'sex': 'sex', 'birth': None, 'age': None,
                                                'age_date': None},
                          demographics_date_order=None, demographics=None, measure=None)
    subjects = {'7701', '07701', '7'}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(tables.measure, 'read_bytes', lambda path, option: b'subject_id,sex\n7701.0,F\n7,M\n')
        with pytest.raises(ValueError, match='1 subject ID in the --demographics file matches more than one'):
            tables.read_demographics(cfg, subjects, ['7701'])
        assert tables.read_demographics(cfg, subjects, ['7']) == {'7': {'sex': 'M', 'birth': None, 'age': None}}
        cfg.measure_columns = {'column': 'score', 'subject_column': 'subject_id', 'date_column': 'date',
                               'date_order': None}
        mp.setattr(tables.measure, 'read_bytes', lambda path, option: b'subject_id,date,score\n7701,2016-01-01,4\n')
        with pytest.raises(ValueError, match='more than one subject of the BIDS root'):
            tables.read_measure(cfg, subjects, ['07701'])


def test_recorded_ages_with_named_columns(root, tmp_path, capsys):
    people = tmp_path / 'people.csv'
    people.write_text('code,gender,years,seen\n7701,F,40,2016-01-15\n7702,M,50,2016-01-15\n')
    assert run_export(tmp_path, root, '--demographics', people, '--demographics-subject-column', 'code',
                      '--sex-column', 'gender', '--age-column', 'years', '--age-date-column', 'seen') == 0, \
        capsys.readouterr().err
    ages = {row['age'] for path in (tmp_path / 'out').glob('sub-*/*_sessions.tsv') for row in table(path)}
    assert ages and 'n/a' not in ages and all(38 < float(age) < 53 for age in ages)


# ---- ages ----------------------------------------------------------------------------------------------------------

def test_ages_from_a_birth_date_or_an_age_and_the_public_rule():
    day = lambda text: date.fromisoformat(text).toordinal()  # noqa: E731
    born = {'sex': 'F', 'birth': day('1926-06-01'), 'age': None}
    assert [tables.age_tenths(born, day(d)) for d in ('2015-03-10', '2016-04-15', '2017-05-20')] == [887, 898, 909]
    recorded = {'sex': 'M', 'birth': None, 'age': (tables.Fraction('36'), day('2016-01-15'))}
    assert [tables.age_tenths(recorded, day(d)) for d in ('2016-04-15', '2018-01-01', '2015-01-15')] == \
        [362, 379, 350]
    assert tables.age_tenths(None, 0) is None
    visits = [{'code': 'a', 'session': s, 'day': day(d)} for s, d in (('1', '2015-03-10'), ('2', '2017-05-20'))]
    visits.append({'code': 'b', 'session': '1', 'day': day('2016-04-15')})
    people = {'a': born, 'b': recorded}
    assert tables.ages(people, visits, public=False) == (
        {('a', '1'): '88.7', ('a', '2'): '90.9', ('b', '1'): '36.2'}, {'with_age': 3, 'capped': 0})
    # Public mode: 90 or older at any session means every age of the subject is 90.
    assert tables.ages(people, visits, public=True) == (
        {('a', '1'): '90', ('a', '2'): '90', ('b', '1'): '36.2'}, {'with_age': 3, 'capped': 1})
    with pytest.raises(ValueError, match="before the subject's birth"):
        tables.ages({'a': dict(born, birth=day('2016-01-01'))}, visits[:1], public=False)


# ---- the NIfTI and gzip rewriting ------------------------------------------------------------------------------------

def nifti2(path, descrip=b'TE=30;Time=101500.000'):
    """A gzipped NIfTI-2 image (2 x 2 x 1, int16) with header text and a 16-byte extension."""
    h = bytearray(540)
    struct.pack_into('<i', h, 0, 540)
    h[4:12] = b'n+2\0\r\n\x1a\n'
    struct.pack_into('<hh', h, 12, 4, 16)
    struct.pack_into('<8q', h, 16, 3, 2, 2, 1, 1, 1, 1, 1)
    struct.pack_into('<8d', h, 104, 1, 1, 1, 1, 0, 0, 0, 0)
    struct.pack_into('<q', h, 168, 560)
    struct.pack_into('<d', h, 176, 1.0)
    h[240:240 + len(descrip)] = descrip
    h[508:519] = b'FAKE_INTENT'
    data = bytes(h) + struct.pack('<i', 1) + struct.pack('<ii', 16, 6) + b'FAKE_EXT' + struct.pack('<4h', 1, 2, 3, 4)
    with Path(path).open('wb') as raw, gzip.GzipFile(Path(path).name, 'wb', mtime=12345, fileobj=raw) as f:
        f.write(data)
    return Path(path)


def test_write_clean_clears_text_and_extensions_and_keeps_the_image(tmp_path):
    source = nifti2(tmp_path / 'sub-7701_ses-20160415_T1w.nii.gz')
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    out = tmp_path / 'out'
    out.mkdir()
    result = nifti.write_clean(source, out / 'clean.nii.gz', digest)
    flags, mtime, _ = nifti_head(out / 'clean.nii.gz')
    assert (flags, mtime) == (0, 0)
    with gzip.open(out / 'clean.nii.gz') as f:
        clean = f.read()
    assert not any(clean[a:b].strip(b'\0') for a, b in nifti.TEXT_FIELDS[540])
    assert struct.unpack_from('<q', clean, 168)[0] == 544 and clean[540:544] == bytes(4)
    assert clean[544:] == struct.pack('<4h', 1, 2, 3, 4)
    assert nifti.same_image(result['signature'], nifti.image_signature(out / 'clean.nii.gz'))
    assert nifti.same_image(nifti.image_signature(source), nifti.image_signature(out / 'clean.nii.gz'))
    assert result['sha256'] == hashlib.sha256((out / 'clean.nii.gz').read_bytes()).hexdigest()
    with pytest.raises(nifti.SourceChanged):
        nifti.write_clean(source, out / 'other.nii.gz', '0' * 64)
    assert not (out / 'other.nii.gz').exists()
    assert leaks.check(out, {'clean.nii.gz'}, leaks.facts('dua', (), (), (), (), ())) == []
    found = leaks.check(tmp_path, {source.name}, leaks.facts('dua', (), (), (), (), ()))
    assert {(f, c) for f, c, _ in found} == {(source.name, 'gzip_header'), ('out/clean.nii.gz', 'unplanned_file')}


# ---- the leak check ------------------------------------------------------------------------------------------------

def keep_descrip(original):
    def clean_header(header):
        data = bytearray(original(header))
        data[148:152] = b'TE=3'
        return bytes(data)
    return clean_header


def with_extension_flag(original):
    def clean_header(header):
        data = bytearray(original(header))
        data[348] = 1
        return bytes(data)
    return clean_header


def with_file_name(original):
    def write_clean(source, destination, sha256=None):
        result = original(source, destination, sha256)
        with gzip.open(destination, 'rb') as f:
            data = f.read()
        with Path(destination).open('wb') as raw, \
                gzip.GzipFile('sub-7701_ses-20160415_T1w.nii', 'wb', mtime=0, fileobj=raw) as f:
            f.write(data)
        return result
    return write_clean


def with_stray_file(original):
    def write_tables(cfg, plan, building, *rest):
        written = original(cfg, plan, building, *rest)
        (building / '.DS_Store').write_bytes(b'x')
        return written
    return write_tables


def with_path(original):
    def readme(*args, **kwargs):
        return original(*args, **kwargs) + f'Made in {Path.cwd()}\n'.encode()
    return readme


@pytest.mark.parametrize('target, patch, check, extra', [
    ('dataset name', None, 'absolute_path', ['--name', 'Copy of /mnt/lab/study']),
    ('dataset_description.json', None, 'study_code', ['--name', 'Study 7701']),
    ('participants.tsv', None, 'birth_date', ['--name', 'Born 1926-06-01']),
    ('header text', (nifti, 'clean_header', keep_descrip), 'nifti_header_text', []),
    ('extension', (nifti, 'clean_header', with_extension_flag), 'nifti_extension', []),
    ('gzip name', (nifti, 'write_clean', with_file_name), 'gzip_header', []),
    ('hidden file', (export, 'write_tables', with_stray_file), 'hidden_file', []),
    ('README path', (tables, 'readme', with_path), 'absolute_path', []),
])
def test_the_leak_check_finds_each_planted_leak(root, tmp_path, capsys, monkeypatch, target, patch, check, extra):
    if patch:
        module, name, make = patch
        monkeypatch.setattr(module, name, make(getattr(module, name)))
    key = tmp_path / 'key.csv'
    demographics = tmp_path / 'demographics.csv'
    demographics.write_text(DEMOGRAPHICS)
    capsys.readouterr()
    assert run_export(tmp_path, root, '--renumber', '--key', key, '--demographics', demographics, '--sex-column',
                      'sex', '--birth-date-column', 'birth_date', *extra) == 1
    console = capsys.readouterr().out
    assert 'Leak check: ' in console and 'nothing was written, and the key is unchanged' in console
    assert_no_identifiers(console.replace(str(tmp_path), ''))
    assert not (tmp_path / 'out').exists() and not fsutil.building_name(tmp_path / 'out').exists()
    assert not key.exists()
    report = reports(tmp_path)[0]
    assert check in {r['check'] for r in report_rows(report / 'leaks.csv')}
    assert json.loads((report / 'options.json').read_text())['outcome'] == 'leak_found'


def test_the_leak_check_in_public_mode_finds_dates_but_not_its_own_labels(tmp_path):
    day = date(2016, 4, 15).toordinal()
    # No label equals a code (labels.assign), so 01 here is a session number only (0.25.0: labels had an exemption).
    f = leaks.facts('public', ['7701', '01'], ['01', '02'], {day}, set(), [tmp_path])
    files = {
        'sub-001/sub-001_sessions.tsv': 'session_id\tdays_since_first_visit\tage\nses-01\t0\t90\nses-02\t402\t36.2\n',
        'sub-002/ses-01/anat/sub-002_ses-01_T1w.json': json.dumps(
            {'ConversionSoftwareVersion': 'v1.0.20160415', 'SeriesNumber': 7701, 'ImageType': ['M']}),
        'README': 'No date here, version 0.18.0.\n',
        'a.tsv': 'participant_id\tvalue\nsub-001\t20160415\n',
        'b.tsv': 'participant_id\tnote\nsub-001\t2016/04/15\n',
        'c.json': json.dumps({'Name': 'sub-7701 on 1999-12-31'}),
        'sub-001_20160415.tsv': 'x\n',
        'd.tsv': 'participant_id\tvalue\nsub-002\t001\n',
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    found = {(rel, check) for rel, check, _ in leaks.check(tmp_path, set(files), f)}
    assert found == {('sub-002/ses-01/anat/sub-002_ses-01_T1w.json', 'date'), ('a.tsv', 'date'), ('b.tsv', 'date'),
                     ('c.json', 'study_code'), ('c.json', 'date'), ('sub-001_20160415.tsv', 'date')}
    (tmp_path / 'notes.txt').write_text('x')
    assert ('notes.txt', 'unplanned_file', 1) in leaks.check(tmp_path, set(files), f)
    assert leaks.summary([('a', 'date', 1), ('b', 'date', 2), ('c', 'study_code', 1)]) == \
        '1 file holds a study code, 2 files hold a date'


# ---- dry run and stops ---------------------------------------------------------------------------------------------

def test_dry_run_writes_nothing(root, tmp_path, capsys):
    before = {p: hashlib.sha256((root / p).read_bytes()).hexdigest() for p in tree(root)}
    key = tmp_path / 'key.csv'
    capsys.readouterr()
    assert run_export(tmp_path, root, '--renumber', '--key', key, *inputs(tmp_path), '--dry-run') == 0
    console = capsys.readouterr().out
    assert 'Dry run: would export (dua): 2 subjects, 5 sessions' in console
    assert 'Labels: 0 from the key, 2 new (the key would gain 2 rows)' in console
    assert console.rstrip().endswith('Nothing was written.')
    assert not (tmp_path / 'out').exists() and not key.exists() and not (tmp_path / 'Reports').exists()
    assert {p: hashlib.sha256((root / p).read_bytes()).hexdigest() for p in tree(root)} == before


def test_a_stop_removes_the_unfinished_export_and_keeps_the_key(root, tmp_path, capsys, monkeypatch):
    class Stopping(runner.StopSignal):
        def __init__(self):
            super().__init__()
            self(signal.SIGTERM, None)
    monkeypatch.setattr(runner, 'StopSignal', Stopping)
    key = tmp_path / 'key.csv'
    write_key(key, 'study_code,export_label\n7702,sub-001\n')
    assert run_export(tmp_path, root, '--renumber', '--key', key) == 143
    assert 'Stopped; the unfinished export was removed' in capsys.readouterr().out
    assert not (tmp_path / 'out').exists() and not fsutil.building_name(tmp_path / 'out').exists()
    assert key.read_text() == 'study_code,export_label\n7702,sub-001\n'
    assert json.loads((reports(tmp_path)[0] / 'options.json').read_text())['outcome'] == 'terminated'


def test_source_sidecar_leaves_out_a_field_map_whose_target_is_not_exported():
    data = {'EchoTime': 0.05, 'PatientName': 'x', 'IntendedFor': ['bids::sub-7701/ses-20160415/dwi/a_dwi.nii.gz'],
            'Units': 'arbitrary', 'TotalReadoutTime': float('nan')}
    out, dropped, missing, broken = export.source.sidecar(data, lambda uri: None)
    assert (out, dropped, missing, broken) == ({'EchoTime': 0.05, 'IntendedFor': [], 'Units': 'arbitrary'}, 2, 1, [])


# ---- the BIDS validator (CI job bids) ------------------------------------------------------------------------------

def validator():
    found = os.environ.get('MRI_PIPELINE_BIDS_VALIDATOR') or shutil.which('bids-validator-deno')
    if not found:
        pytest.skip('bids-validator-deno is not installed (set MRI_PIPELINE_BIDS_VALIDATOR)')
    return found


@pytest.mark.bids_tools
@pytest.mark.parametrize('extra', [[], ['--renumber', '--key', 'KEY']])
def test_an_export_passes_the_bids_validator(root, tmp_path, extra):
    exe = validator()
    extra = [str(tmp_path / 'key.csv') if x == 'KEY' else x for x in extra]
    assert run_export(tmp_path, root, *inputs(tmp_path), *extra) == 0
    result = subprocess.run([exe, str(tmp_path / 'out'), '--format', 'json'], capture_output=True, text=True,
                            timeout=600)
    issues = json.loads(result.stdout)['issues']['issues']
    errors = [i for i in issues if i.get('severity') == 'error']
    assert not errors, json.dumps(errors, indent=1)[:5000]
