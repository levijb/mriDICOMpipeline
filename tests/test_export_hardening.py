"""export before its first shared release (0.25.0): only the current selection, labels and IDs, the key and the
owner-only folders, the final check, the scanner columns, the public value rules and empty releases.

Each test reproduces a finding of the external audits (F4, F23 to F27, F35). None needs numpy, nibabel or matplotlib
(the no-plots CI job runs them). The recorded approval of a defaced release is in test_export_release.py, the defacing
evidence in test_export_evidence.py. Every code, date and value is made up.
"""
import gzip
import json
import os
from pathlib import Path
import shutil
import stat
import struct

from pydicom.uid import generate_uid
import pytest

from mri_dicom_pipeline import export, fsutil, locks, nifti
from mri_dicom_pipeline.export import labels, leaks, source
from mri_dicom_pipeline.review import apply
from mri_dicom_pipeline.summarize import measure
from support import fake_converter_script
from test_export import (DEMOGRAPHICS, MEASURE, assert_no_identifiers, full_visit, nifti2, published, report_rows,
                         reports, root, run_export, table, write_key)
from test_selection import T1, convert_sessions, select, series, tree

__all__ = ['published', 'root']  # fixtures
posix = pytest.mark.skipif(os.name == 'nt', reason='file modes are POSIX')


def ids(tmp_path, *subjects, name='some.csv'):
    path = tmp_path / name
    path.write_text('subject_id\n' + ''.join(f'{s}\n' for s in subjects))
    return path


def options(tmp_path, k=0):
    return json.loads((reports(tmp_path)[k] / 'options.json').read_text())


def nothing_written(tmp_path):
    return not (tmp_path / 'out').exists() and not (tmp_path / 'Reports').exists()


# ---- 1. only the current selection (F4) ----------------------------------------------------------------------------

@pytest.fixture
def shrunk(published, tmp_path):
    """A BIDS root published with both subjects, then again with 7701 only: 7702's two visit folders stay in it."""
    project, out = published.parent, tmp_path / 'shrunk'
    assert select(project, tmp_path, '--bids', '--publish', '--output-root', out) == 0
    assert select(project, tmp_path, '--bids', '--publish', '--output-root', out, '--subjects',
                  ids(tmp_path, '7701')) == 0
    assert (out / 'sub-7702/ses-20160415').is_dir()
    return out


def test_a_superseded_visit_folder_is_not_exported(shrunk, tmp_path, capsys):
    capsys.readouterr()
    assert run_export(tmp_path, shrunk, '--renumber', '--key', tmp_path / 'key.csv') == 0
    console = capsys.readouterr().out
    out = tmp_path / 'out'
    assert 'Export (dua): 1 subject, 3 sessions' in console
    assert 'Not exported: 2 visit folders not in the current selection' in console
    assert [p.name for p in sorted(out.glob('sub-*'))] == ['sub-001']
    assert table(out / 'participants.tsv') == [{'participant_id': 'sub-001'}]
    assert '7702' not in (tmp_path / 'key.csv').read_text()
    # The reason is in the private report only.
    assert report_rows(reports(tmp_path)[0] / 'not_current.csv') == [
        {'source': f'sub-7702/ses-{day}', 'reason': 'subject_not_listed', 'detail': ''}
        for day in ('20160415', '20180101')]
    assert 'subject_not_listed' not in console
    assert_no_identifiers(console.replace(str(tmp_path), ''))


def test_a_broken_folder_that_is_not_current_does_not_stop_the_export(shrunk, tmp_path):
    (shrunk / 'sub-7702/ses-20160415/.pipeline_complete.json').unlink()
    assert run_export(tmp_path, shrunk) == 0
    assert [p.name for p in (tmp_path / 'out').glob('sub-*')] == ['sub-7701']


def rewrite_record(root, change):
    path = root / 'selection_run.json'
    record = json.loads(path.read_text())
    change(record)
    path.write_text(json.dumps(record))


def append_line(path):
    path.write_bytes(path.read_bytes() + b'\n')


@pytest.mark.parametrize('spoil, message', [
    (lambda r: (r / 'selection_run.json').unlink(), 'selection_run.json is missing'),
    (lambda r: (r / 'selection_run.json').write_text('{'), "selection_run.json can't be read"),
    (lambda r: (r / 'selection.csv').unlink(), 'selection.csv is missing'),
    (lambda r: append_line(r / 'selection.csv'), 'selection.csv is not the one'),
    (lambda r: (r / 'not_current.csv').unlink(), 'not_current.csv is missing'),
    (lambda r: append_line(r / 'not_current.csv'), 'not_current.csv is not the one'),
    (lambda r: rewrite_record(r, lambda d: d.update(complete=False)), 'was stopped'),
    (lambda r: rewrite_record(r, lambda d: d.update(publish=False, not_current=None)), 'did not publish'),
    (lambda r: rewrite_record(r, lambda d: d.update(not_current=None)), 'lists no not_current.csv'),
    (lambda r: shutil.rmtree(r / 'sub-7702/ses-20180101'), 'published 5 visits, and the root holds 4'),
])
def test_an_export_refuses_when_the_current_set_is_not_proven(root, tmp_path, capsys, spoil, message):
    spoil(root)
    for extra in ([], ['--dry-run']):
        assert run_export(tmp_path, root, *extra) == 2
        err = capsys.readouterr().err
        assert message in err and 'select --bids --publish again, without --session' in err
        assert_no_identifiers(err.replace(str(tmp_path), ''))
    assert nothing_written(tmp_path)


def test_an_export_refuses_after_a_publish_limited_by_session(published, tmp_path, capsys):
    out = tmp_path / 'limited'
    assert select(published.parent, tmp_path, '--bids', '--publish', '--output-root', out) == 0
    assert select(published.parent, tmp_path, '--bids', '--publish', '--output-root', out, '--session',
                  '7701/20150310') == 0
    capsys.readouterr()
    assert run_export(tmp_path, out) == 2
    err = capsys.readouterr().err
    assert 'limited by --session' in err and 'select --bids --publish again, without --session' in err
    assert nothing_written(tmp_path)


# ---- 4. labels and IDs (F23) ---------------------------------------------------------------------------------------

def test_a_new_label_never_equals_a_source_code():
    """The codes 1, 002 and 3.0 hold the first three numbers: the first new label is 004, and the numbers passed over
    are rows of the key, so it still has no gap."""
    codes = ['002', '1', '3', '7701']
    names, rows, counts = labels.assign(codes, {'rows': [], 'by_subject': {}}, codes)
    assert sorted(names.values()) == ['004', '005', '006', '007'] and counts == {'reused': 0, 'made': 4}
    text = labels.key_text(rows).decode()
    assert [line.split(',')[0] for line in text.splitlines()[1:4]] == [labels.NOT_USED] * 3
    # A code of the root that isn't exported, or only a row of the key, counts too.
    names, _, _ = labels.assign(['7701'], {'rows': [], 'by_subject': {}}, ['7701', '1'])
    assert names == {'7701': '002'}
    names, _, _ = labels.assign(['7701'], {'rows': [('3', 1, '001')], 'by_subject': {}}, ['7701', '2'])
    assert names == {'7701': '004'}


def one_subject_root(tmp_path, monkeypatch, code):
    project = tmp_path / 'study'
    project.mkdir()
    (project / 'sessions.csv').write_text(f'subject_id,scan_date\n{code},20160415\n')
    for name in ('FAKE_CONVERTER_DIMS', 'FAKE_CONVERTER_HEADER_TEXT', 'FAKE_CONVERTER_SCANNER'):
        monkeypatch.setenv(name, '1')
    objects = series(tmp_path, generate_uid(), generate_uid(), 3, 'SAG 3D T1 BRAVO', '100500',
                     dict(T1, StudyDate='20160415'))
    convert_sessions(project, tmp_path, fake_converter_script(tmp_path / 'c.py'), {f'{code}_20160415.zip': objects})
    assert select(project, tmp_path, '--bids', '--publish') == 0
    return project / 'BIDS'


def test_a_numeric_code_never_comes_out_as_a_public_label(tmp_path, monkeypatch):
    source_root, key = one_subject_root(tmp_path, monkeypatch, '001'), tmp_path / 'key.csv'
    assert run_export(tmp_path, source_root, '--renumber', '--key', key) == 0
    assert [p.name for p in (tmp_path / 'out').glob('sub-*')] == ['sub-002']
    assert key.read_text() == f'study_code,export_label\n{labels.NOT_USED},sub-001\n001,sub-002\n'
    assert run_export(tmp_path, source_root, '--renumber', '--key', key, output=tmp_path / 'again') == 0
    assert [p.name for p in (tmp_path / 'again').glob('sub-*')] == ['sub-002']
    assert key.read_text().count('\n') == 3


def test_a_key_that_gives_a_study_code_as_a_label_is_refused(root, tmp_path, capsys):
    key = tmp_path / 'key.csv'
    text = 'study_code,export_label\n2,sub-001\n7701,sub-002\n'
    write_key(key, text)
    assert run_export(tmp_path, root, '--renumber', '--key', key) == 2
    err = capsys.readouterr().err
    assert '1 label of the --key file is also a study code' in err and 'a new --key file' in err
    assert key.read_text() == text and nothing_written(tmp_path)


def test_the_leak_check_has_no_exemption_for_a_label_that_is_a_code(tmp_path):
    (tmp_path / 'participants.tsv').write_text('participant_id\nsub-001\n')
    f = leaks.facts('public', ['001'], ['01'], set(), set(), [])
    assert leaks.check(tmp_path, {'participants.tsv'}, f) == [('participants.tsv', 'study_code', 1)]


def test_long_ids_are_compared_exactly():
    a, b = '12345678901234567', '12345678901234568'
    assert float(a) == float(b)  # what joined them
    assert not apply.same(a, b) and measure.matches(a, measure.index({b})) == set()
    assert measure.matches(a + '.0', measure.index({a, b})) == {a}
    for x, y in (('0123', '123'), ('7701', '7701.0'), ('7701', '7.701E+3'), ('+7', '7'), ('0', '-0.0')):
        assert apply.same(x, y) and measure.matches(x, measure.index({y})) == {y}
    assert not apply.same('7701', 'S7701') and not apply.same('1e999', '10e998')  # still no finite number


def test_every_id_of_the_fixtures_matches_as_it_did_by_float():
    def by_float(text):
        value = float(text) if apply._NUMBER.fullmatch(text) else None
        return value if value is not None and abs(value) != float('inf') else None
    import test_measure
    cells = {line.split(',')[0] for text in (MEASURE, DEMOGRAPHICS) for line in text.splitlines()}
    cells |= {word for value in vars(test_measure).values() if isinstance(value, str)
              for line in value.splitlines() for word in line.split(',')}
    cells |= {'7701', '07701', '7701.0', '7702', 'S001', 'S002', '1', '001', '1.0', '1e0', '', '20160415'}
    assert len(cells) > 20
    for a in cells:
        for b in cells:
            old = a == b or (by_float(a) is not None and by_float(a) == by_float(b))
            assert apply.same(a, b) == old, (a, b)


def test_subjects_matches_ids_as_the_other_inputs_do(root, tmp_path, capsys):
    """--subjects through a spreadsheet: 07702 is 7702. An exact ID goes first; one that only matches as a number, and
    matches two subjects, is refused."""
    assert run_export(tmp_path, root, '--subjects', ids(tmp_path, '07702')) == 0
    assert [p.name for p in (tmp_path / 'out').glob('sub-*')] == ['sub-7702']
    assert source.listed_codes({'7701'}, {'7701', '07701'}) == ({'7701'}, 0)
    assert source.listed_codes({'07701', '8'}, {'7701'}) == ({'7701'}, 1)
    with pytest.raises(ValueError, match='1 subject ID in the --subjects file matches more than one'):
        source.listed_codes({'007701'}, {'7701', '07701'})


# ---- 5. the key and the release in step; owner-only folders (F24, F35) ---------------------------------------------

KEY = 'study_code,export_label\n7702,sub-001\n'


def test_a_rename_that_fails_after_the_leak_check_leaves_the_old_key(root, tmp_path, monkeypatch, capsys):
    key = tmp_path / 'key.csv'
    write_key(key, KEY)
    original = leaks.check

    def check(*args):
        found = original(*args)
        (tmp_path / 'out').mkdir()
        (tmp_path / 'out' / 'theirs.txt').write_text('another program wrote here')
        return found
    monkeypatch.setattr(leaks, 'check', check)
    assert run_export(tmp_path, root, '--renumber', '--key', key) == 2
    assert key.read_text() == KEY
    assert [p.name for p in (tmp_path / 'out').iterdir()] == ['theirs.txt']
    assert not list(tmp_path.glob('.tmp_*')) and not list(tmp_path.glob('.building_*'))


def test_a_key_that_cannot_be_written_takes_the_release_back(root, tmp_path, monkeypatch):
    key = tmp_path / 'key.csv'
    write_key(key, KEY)

    def fails(path, data):
        assert (tmp_path / 'out' / 'participants.tsv').exists()  # the key comes last
        raise OSError(28, 'No space left on device')
    monkeypatch.setattr(labels, 'write_key', fails)
    assert run_export(tmp_path, root, '--renumber', '--key', key) == 2
    assert key.read_text() == KEY and not (tmp_path / 'out').exists()
    assert options(tmp_path)['outcome'] == 'error'


def test_two_exports_cannot_use_one_key_at_once(root, tmp_path, capsys):
    key = tmp_path / 'private' / 'key.csv'
    with export.key_lock(key):
        assert run_export(tmp_path, root, '--renumber', '--key', key) == 2
    assert 'another export is using the --key file' in capsys.readouterr().err
    assert nothing_written(tmp_path) and not key.exists()
    assert run_export(tmp_path, root, '--renumber', '--key', key) == 0


def modes(folder):
    return {stat.S_IMODE(p.lstat().st_mode) for p in [folder, *folder.rglob('*')] if p.is_dir()}, \
        {stat.S_IMODE(p.lstat().st_mode) for p in folder.rglob('*') if p.is_file()}


@posix
def test_the_report_the_key_and_the_unfinished_release_are_owner_only(root, tmp_path, monkeypatch):
    seen = []
    original = leaks.check

    def check(folder, *rest):
        seen.append((modes(Path(folder)), modes(next((tmp_path / 'Reports/export').glob('.building_*')))))
        return original(folder, *rest)
    monkeypatch.setattr(leaks, 'check', check)
    old = os.umask(0o002)
    try:
        key = tmp_path / 'private' / 'key.csv'
        assert run_export(tmp_path, root, '--renumber', '--key', key) == 0
    finally:
        os.umask(old)
    private = ({0o700}, {0o600})
    assert seen == [(private, private)]
    assert modes(tmp_path / 'Reports' / 'export') == private
    assert stat.S_IMODE(key.stat().st_mode) == 0o640  # 0.27.0: its folder's group may read it
    assert modes(tmp_path / 'out') == ({0o775}, {0o664})  # the release itself: the ordinary permissions


@posix
def test_an_existing_key_or_report_folder_others_can_read_is_refused(root, tmp_path, capsys):
    """Since 0.27.0 the key's group may read it (test_export_qc_sheets.py); users outside the group may not."""
    key = tmp_path / 'key.csv'
    write_key(key, KEY)
    key.chmod(0o644)
    assert run_export(tmp_path, root, '--renumber', '--key', key) == 2
    assert f'chmod 640 {key}' in capsys.readouterr().err
    key.chmod(0o640)
    folder = tmp_path / 'Reports' / 'export'
    folder.mkdir(parents=True)
    folder.chmod(0o750)
    assert run_export(tmp_path, root, '--renumber', '--key', key) == 2
    assert f'chmod 700 {folder}' in capsys.readouterr().err
    assert key.read_text() == KEY and not (tmp_path / 'out').exists()
    folder.chmod(0o700)
    assert run_export(tmp_path, root, '--renumber', '--key', key) == 0


def test_owner_only_checks_what_it_set(tmp_path, monkeypatch):
    """A file system that ignores chmod is refused, not trusted."""
    monkeypatch.setattr(fsutil, 'MODES', True)
    monkeypatch.setattr(Path, 'chmod', lambda self, mode: None)
    monkeypatch.setattr(fsutil, 'others_can_read', lambda path: True)
    with pytest.raises(OSError, match="can't be made private"):
        fsutil.owner_only(tmp_path)


# ---- 6. the final check, scanner columns, sidecar values, empty releases (F25, F26, F27) ---------------------------

def spoiled(original, change):
    def write_tables(cfg, plan, building, *rest):
        written = original(cfg, plan, building, *rest)
        change(building)
        return written
    return write_tables


def lose_an_image(building):
    next(building.rglob('*_FLAIR.nii.gz')).unlink()


def add_a_table(building):
    (building / 'sub-7701' / 'notes.tsv').write_text('participant_id\n')


def trailing_bytes(building):
    path = next(building.rglob('*_T1w.nii.gz'))
    with gzip.open(path) as f:
        data = f.read()
    with path.open('wb') as raw, gzip.GzipFile('', 'wb', mtime=0, fileobj=raw) as f:
        f.write(data + b'PATIENT NAME')


@pytest.mark.parametrize('change, check', [
    (lose_an_image, 'missing_file'), (add_a_table, 'unplanned_file'), (trailing_bytes, 'trailing_bytes')])
def test_the_final_check_compares_the_files_exactly(root, tmp_path, monkeypatch, change, check):
    monkeypatch.setattr(export, 'write_tables', spoiled(export.write_tables, change))
    assert run_export(tmp_path, root) == 1
    found = {r['check'] for r in report_rows(reports(tmp_path)[0] / 'leaks.csv')}
    # Trailing bytes also make the file differ from the SHA-256 it was written with.
    assert found == ({check, 'changed_file'} if check == 'trailing_bytes' else {check})
    assert not (tmp_path / 'out').exists() and options(tmp_path)['outcome'] == 'leak_found'


def test_write_clean_writes_exactly_the_declared_voxels(tmp_path):
    source_file = nifti2(tmp_path / 'a.nii.gz')
    with gzip.open(source_file) as f:
        data = f.read()
    with gzip.open(source_file, 'wb') as f:
        f.write(data + b'PATIENT NAME')
    result = nifti.write_clean(source_file, tmp_path / 'b.nii.gz')
    with gzip.open(tmp_path / 'b.nii.gz') as f:
        clean = f.read()
    assert clean[544:] == struct.pack('<4h', 1, 2, 3, 4)
    assert nifti.same_image(result['signature'], nifti.image_signature(tmp_path / 'b.nii.gz'))


def scanner(*parts):
    return {k: v for k, v in zip(('Manufacturer', 'ManufacturersModelName', 'MagneticFieldStrength'), parts)
            if v is not None}


@pytest.mark.parametrize('sidecars, cells', [
    ([], ('n/a', 'n/a', 'n/a')),
    ([('GE', 'SIGNA Premier', 3.0)] * 2, ('GE', 'SIGNA Premier', '3')),
    # Two scanners: the modes would give GE with 1.5 T, which no file had.
    ([('GE', 'SIGNA Premier', 3.0), ('GE', 'SIGNA Artist', 1.5), ('Siemens', 'Aera', 1.5)], ('mixed',) * 3),
    ([('GE', 'SIGNA Premier', 3.0), ('GE', 'SIGNA Artist', 1.5)], ('GE', 'mixed', 'mixed')),
    # A file that only lacks a value agrees with the one that has it; two that complete each other do not.
    ([('GE', 'SIGNA Premier', 3.0), ('GE', None, 3.0), ()], ('GE', 'SIGNA Premier', '3')),
    ([('GE', 'SIGNA Premier', None), ('GE', None, 1.5)], ('GE', 'mixed', 'mixed')),
])
def test_scanner_columns_are_one_observed_scanner_or_mixed(sidecars, cells):
    found = source.scanner_cells([scanner(*s) for s in sidecars])
    assert tuple(found[c] for c in ('scanner_manufacturer', 'scanner_model', 'field_strength')) == cells


GOOD = {'Modality': 'MR', 'Manufacturer': 'GE', 'ManufacturersModelName': 'SIGNA Premier', 'MagneticFieldStrength': 3,
        'SeriesNumber': 7, 'EchoNumber': 1, 'EchoTime': 0.003, 'RepetitionTime': 2.3, 'InversionTime': 0.9,
        'FlipAngle': 8, 'ImageType': ['ORIGINAL', 'PRIMARY', 'M', 'MIN IP', 'T2_STAR'],
        'ImageOrientationPatientDICOM': [1, 0, 0, 0, 1, 0], 'PixelSpacing': [0.5, 0.5], 'SliceThickness': 1,
        'SpacingBetweenSlices': 1.2, 'MRAcquisitionType': '3D', 'ScanningSequence': 'GR_IR',
        'SequenceVariant': 'SK_SP_MP', 'PhaseEncodingDirection': 'j-', 'TotalReadoutTime': 0.05,
        'EffectiveEchoSpacing': 0.0005, 'DiffusionBValue': 1000, 'ConversionSoftware': 'dcm2niix',
        'ConversionSoftwareVersion': 'v1.0.20261029', 'Units': 'arbitrary', 'ContrastBolusIngredient': 'GADOLINIUM'}


def test_every_kept_key_has_a_public_value_rule():
    assert set(source.PUBLIC_VALUES) == nifti.TECH_FIELDS | {'Units', 'ContrastBolusIngredient'}
    out, _, _, broken = source.sidecar(GOOD, None, public=True)
    assert out == GOOD and not broken
    for model in ('Signa HDxt', 'DISCOVERY MR750w', 'Skyra_fit', 'MAGNETOM Vida', 'TrioTim', 'Biograph_mMR', 'Achieva',
                  'Ingenia Elition X', 'Vantage Galan 3T', 'uMR 790', 'SIGNA PET/MR', 'Investigational_Device_7T'):
        assert source.PUBLIC_VALUES['ManufacturersModelName'](model), model


@pytest.mark.parametrize('key, value', [
    ('Manufacturer', 'Dr Smith, Ward 3'), ('ManufacturersModelName', 'bed of John Smith'),
    ('ManufacturersModelName', 'SIGNA Premier, scanned for Dr John Smith at the clinic'),
    ('ManufacturersModelName', 'SIGNA John Smith'), ('ManufacturersModelName', 'Skyra 20160415'),
    ('ImageType', ['ORIGINAL', 'John Smith']), ('ScanningSequence', 'call Ann'), ('SequenceVariant', ['SK', 'x']),
    ('ConversionSoftware', '/home/ann/dcm2niix'), ('ConversionSoftwareVersion', 'v1.0 built by Ann'),
    ('Modality', 'MR of Ann'), ('Units', 'see notes'), ('EchoTime', '0.003 (Ann)'), ('EchoTime', True),
    ('SeriesNumber', 20160415), ('SeriesNumber', 1.5), ('MagneticFieldStrength', 1975), ('FlipAngle', [8, 9]),
    ('PhaseEncodingDirection', 'Ann'), ('PixelSpacing', [1, 2, 3]), ('ContrastBolusIngredient', 'given by Ann')])
def test_a_public_value_outside_its_rule_is_dropped_and_counted(key, value):
    data = dict(GOOD, **{key: value})
    out, dropped, _, broken = source.sidecar(data, None, public=True)
    assert key not in out and broken == [key] and dropped == 1
    out, dropped, _, broken = source.sidecar(data, None)  # collaborator mode: today's rules
    assert out[key] == value and not broken and dropped == 0


def test_a_public_scanner_column_takes_no_free_text():
    rows = [dict(GOOD, ManufacturersModelName='bed of John Smith')]
    assert source.scanner_cells(rows)['scanner_model'] == 'bed of John Smith'
    assert source.scanner_cells(rows, public=True)['scanner_model'] == 'n/a'


def test_an_export_that_releases_no_scan_fails(root, tmp_path, capsys):
    """Every scan withheld at QC, named as an earlier run's files.csv names them: no folder, no key, exit 1."""
    key = tmp_path / 'key.csv'
    assert run_export(tmp_path, root, '--subjects', ids(tmp_path, '7702'), output=tmp_path / 'first') == 0
    run_id = options(tmp_path)['run_id']
    names = [r['export'] for r in report_rows(reports(tmp_path)[0] / 'files.csv') if r['kind'] == 'data']
    withheld = tmp_path / 'withheld.csv'
    withheld.write_text('export_name\n' + ''.join(f'{n}\n' for n in names))
    capsys.readouterr()
    assert run_export(tmp_path, root, '--subjects', ids(tmp_path, '7702'), '--renumber', '--key', key, '--withhold',
                      withheld, '--withhold-run', run_id) == 1
    console = capsys.readouterr().out
    assert 'Nothing was released' in console and f'withheld_at_qc {len(names)}' in console
    assert not (tmp_path / 'out').exists() and not key.exists()
    assert options(tmp_path, 1)['outcome'] == 'nothing_released'
    assert report_rows(reports(tmp_path)[1] / 'manifest.csv') == []
    assert {r['reason'] for r in report_rows(reports(tmp_path)[1] / 'omitted.csv')} == {'withheld_at_qc'}


def test_the_manifest_lists_every_released_file(root, tmp_path):
    assert run_export(tmp_path, root) == 0
    rows = report_rows(reports(tmp_path)[0] / 'manifest.csv')
    out = tmp_path / 'out'
    assert [r['export'] for r in rows] == sorted(tree(out))
    for r in rows:
        assert int(r['size']) == (out / r['export']).stat().st_size and r['sha256'] == fsutil.sha256(out / r['export'])
    listed = {r['export']: r for r in report_rows(reports(tmp_path)[0] / 'files.csv')}
    assert {r['export'] for r in rows if r['kind'] != 'table'} == set(listed)
    assert all(r['sha256'] == listed[r['export']]['sha256'] for r in rows if r['kind'] != 'table')


def test_the_key_lock_is_an_ordinary_lock(tmp_path):
    with export.key_lock(tmp_path / 'key.csv'):
        with pytest.raises(RuntimeError), locks.ProjectLock(export.key_lock_path(tmp_path / 'key.csv')):
            pass
    with export.key_lock(None):
        pass
