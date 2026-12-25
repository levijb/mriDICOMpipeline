"""Running on a shared Linux project, and reports that said the wrong thing (0.29.4)."""
import copy
import errno
import json
import os
from pathlib import Path
import stat
import time

import pytest

from mri_dicom_pipeline import fsutil, prepare
from support import archive_objects, call, state
from test_naming import exam as small_exam, renames, sorted_zip, upload
from test_selection import LOCALIZER, T1, convert_sessions, exam_export, select
from test_selection_rules import decide, swi_parts, vol

posix = pytest.mark.skipif(os.name == 'nt', reason='file modes are POSIX')
unprivileged = pytest.mark.skipif(os.name == 'nt' or getattr(os, 'geteuid', lambda: 1)() == 0,
                                  reason='root can open any folder')


@pytest.fixture(autouse=True)
def realistic_converter(monkeypatch):
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')


# ---- permissions -----------------------------------------------------------------------------------------------------

def test_the_published_extraction_is_a_folder_made_with_the_umask(project, tmp_path, monkeypatch):
    """tempfile.mkdtemp makes a folder only its owner can open (0700), and a rename keeps that: the folder prepare
    publishes is one it made inside, as convert's is."""
    made, published = [], []
    mkdtemp, publish = prepare.tempfile.mkdtemp, fsutil.publish_tree
    monkeypatch.setattr(prepare.tempfile, 'mkdtemp', lambda **kw: made.append(mkdtemp(**kw)) or made[-1])
    monkeypatch.setattr(fsutil, 'publish_tree', lambda stage, *a, **kw: published.append(str(stage)) or
                        publish(stage, *a, **kw))
    archive_objects(project, 'S001_20260725.zip', small_exam(tmp_path))
    assert call(project, 'prepare') == 0
    assert len(published) == 1 and published[0] not in made and Path(published[0]).parent in map(Path, made)
    assert not any(Path(m).exists() for m in made)


@posix
def test_another_member_of_the_group_can_read_a_prepared_session(project, tmp_path):
    before = os.umask(0o007)
    try:
        archive_objects(project, 'S001_20260725.zip', small_exam(tmp_path))
        assert call(project, 'prepare') == 0
    finally:
        os.umask(before)
    folder = project / 'DicomExtracted/Subjects/S001/20260725'
    assert stat.S_IMODE(folder.stat().st_mode) & 0o777 == 0o770
    assert stat.S_IMODE((folder / 'dicom').stat().st_mode) & 0o777 == 0o770


def test_a_refused_operation_is_not_retried_where_no_scanner_locks_files(monkeypatch):
    calls = []

    def refused():
        calls.append(1)
        raise PermissionError(errno.EACCES, 'Permission denied')

    monkeypatch.setattr(fsutil, 'MODES', True)  # Linux and macOS
    started = time.monotonic()
    with pytest.raises(PermissionError):
        fsutil.retry_locked(refused)
    assert len(calls) == 1 and time.monotonic() - started < 1


@unprivileged
def test_a_tree_with_an_unreadable_folder_is_deleted(tmp_path):
    inner = tmp_path / 'root/tree/a/b'
    inner.mkdir(parents=True)
    (inner / 'scan.nii.gz').write_text('x')
    (tmp_path / 'root/tree/a/other.txt').write_text('x')
    (inner.parent / 'b').chmod(0)
    fsutil.remove_tree(tmp_path / 'root/tree', tmp_path / 'root')
    assert not (tmp_path / 'root/tree').exists()


def test_a_folder_that_can_not_be_opened_raises_an_oserror(tmp_path, monkeypatch):
    """shutil.rmtree reports a folder it can't open with os.open as the function, which needs flags: calling it with
    the path alone was a TypeError, which no caller catches."""
    tree = tmp_path / 'root/tree'
    (tree / 'a').mkdir(parents=True)
    error = PermissionError(errno.EACCES, 'Permission denied')

    def rmtree(path, onexc=None, onerror=None, **kwargs):
        if onexc is None and onerror is None:
            raise error  # the second try, on the folder itself: still refused
        if onexc is not None:
            onexc(os.open, str(tree / 'a'), error)
        else:
            onerror(os.open, str(tree / 'a'), (type(error), error, None))

    monkeypatch.setattr(fsutil.shutil, 'rmtree', rmtree)
    monkeypatch.setattr(fsutil, 'LOCKED_RETRY_SECONDS', 0)
    with pytest.raises(PermissionError):
        fsutil.remove_tree(tree, tmp_path / 'root')


# ---- prepare --session -----------------------------------------------------------------------------------------------

def test_prepare_session_leaves_every_other_upload_alone(project, tmp_path):
    upload(project, 'S001/urgent.zip', small_exam(tmp_path))
    other = upload(project, 'S002/waits.zip', small_exam(tmp_path))
    unlisted = upload(project, 'nobody/what.zip', small_exam(tmp_path))
    later = upload(project, 'S001/later.zip', small_exam(tmp_path, date='20260801'))
    assert call(project, 'prepare', '--session', 'S001/20260725') == 0
    assert other.exists() and unlisted.exists() and later.exists()
    assert set(state(project)['sessions']) == {'S001/20260725'} and not state(project)['issues']
    assert [r['new_path'].rsplit('/', 1)[1] for r in renames(project)] == ['S001_20260725.zip']
    assert sorted_zip(project, 'S001_20260725.zip').exists()
    assert not (project / 'DicomUploads/HELD_FOR_REVIEW').exists()
    assert call(project, 'prepare') == 2  # without the option every upload is handled
    assert not other.exists() and not unlisted.exists() and not later.exists()


def test_prepare_session_leaves_a_badly_named_zip_and_a_link_alone(project, tmp_path):
    upload(project, 'S001_20260725.zip', small_exam(tmp_path))
    loose = upload(project, 'what.zip', small_exam(tmp_path))  # directly in Uploads: never named from its headers
    link = loose.with_name('S002_20260725.zip')
    try:
        link.symlink_to(loose)
    except OSError:
        link = None  # Windows without the right to make links
    assert call(project, 'prepare', '--session', 'S001/20260725') == 0
    assert loose.exists() and not state(project)['issues'] and (link is None or link.is_symlink())
    assert set(state(project)['sessions']) == {'S001/20260725'}
    assert call(project, 'prepare') == 2 and not loose.exists()


# ---- a QSM map whose source waits for review ---------------------------------------------------------------------------

def test_a_qsm_map_waits_for_its_source_in_review():
    mag, first = swi_parts('a', 10)
    _, second = swi_parts('b', 20, acq_rel_s=2500.0, for_hash='F2')
    qsm = vol(dict(copy.deepcopy(mag), series_key='q', series_number=12, image_type=['DERIVED', 'PRIMARY', 'QSM']),
              'QSM')
    _, decisions, fates, _ = decide(first + second + [qsm])
    assert decisions['SWI']['outcome'] == 'review_required'
    assert (decisions['QSM']['outcome'], decisions['QSM']['reasons']) == ('review_required', ['parent_review'])
    assert fates[qsm]['fate'] == 'pending_review'


# ---- reports ---------------------------------------------------------------------------------------------------------

def test_a_damaged_zip_dated_within_the_tolerance_is_already_prepared(project, tmp_path):
    from test_set_aside_folders import CORRUPTED, damaged_zip, rows
    archive_objects(project, 'S001_20260725.zip', small_exam(tmp_path, date='20260726'))  # a day after sessions.csv's
    assert call(project, 'prepare') == 0 or state(project)['sessions']['S001/20260725']['status'] == 'ready'
    damaged_zip(project, tmp_path, 'Subjects/S001/copy.zip', '20260726')
    damaged_zip(project, tmp_path, 'Subjects/S001/near.zip', '20260802')  # listed: 2026-08-01
    damaged_zip(project, tmp_path, 'Subjects/S001/far.zip', '20260810')
    call(project, 'prepare')
    found = {r['file'].rsplit('/', 1)[1]: r['exam_status'].split(',')[0].split(';')[0].split(' from')[0]
             for r in rows(project, CORRUPTED)}
    assert found == {'copy.zip': 'already prepared', 'near.zip': 'listed in sessions.csv',
                     'far.zip': 'not in sessions.csv'}
    call(project, 'prepare', '--date-tolerance', '0')
    found = {r['file'].rsplit('/', 1)[1]: r['exam_status'] for r in rows(project, CORRUPTED)}
    assert found['copy.zip'].startswith('not in sessions.csv')


@pytest.mark.parametrize('dates, status', [
    (['20260726'], 'not in sessions.csv'),  # a repeat exam a day after the one that is prepared
    (['20260725', '20260726'], 'not in sessions.csv'),  # one ZIP with both
    (['20260725'], 'already prepared'),
    (['20260731'], 'listed in sessions.csv'),  # near 2026-08-01, listed and not prepared
])
def test_another_exam_near_a_prepared_one_is_never_to_be_deleted(project, tmp_path, dates, status):
    """The tolerance says that dates may differ, not that two exams are one: the prepared session's own StudyDate
    decides."""
    from test_set_aside_folders import CORRUPTED, rows, uploads, zip_at
    archive_objects(project, 'S001_20260725.zip', small_exam(tmp_path))
    assert call(project, 'prepare') == 0
    path = zip_at(uploads(project, CORRUPTED, 'Subjects/S001/copy.zip'),
                  [small_exam(tmp_path, date=day)[0] for day in dates])
    path.write_bytes(path.read_bytes()[:-60])  # its directory is damaged, its members are whole
    call(project, 'prepare')
    [row] = rows(project, CORRUPTED)
    assert row['exam_date'] == '; '.join(f'{d[:4]}-{d[4:6]}-{d[6:]}' for d in dates)
    assert row['exam_status'].startswith(status)


def test_an_adc_map_in_a_bids_root_has_its_name(project, tmp_path, converter):
    from mri_dicom_pipeline.summarize import names
    from test_selection import DWI
    adc = dict(DWI, ImageType=['DERIVED', 'PRIMARY', 'ADC'])
    adc.pop('ImageComments')
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam_export(tmp_path, [
        (2, '3-pl Localizer', '100000', LOCALIZER), (3, 'SAG 3D T1 BRAVO', '100500', T1),
        (9, 'AX DWI', '102000', DWI), (90, 'AX DWI ADC MAP', '102000', adc)])})
    assert select(project, tmp_path, '--bids', '--publish') == 0
    folder, scans = names._manifest_scans(project / 'BIDS', 'S001', '20260725')
    assert folder is not None and [p for p, _, role in scans if role == 'ADC'] == [
        'dwi/sub-S001_ses-20260725_ADC.nii.gz']
    assert select(project, tmp_path, '--publish') == 0
    _, scans = names._manifest_scans(project / 'Selected', 'S001', '20260725')
    assert len([p for p, _, role in scans if role == 'ADC']) == 1


# ---- from the second review of the package (0.29.5) --------------------------------------------------------------------

def test_prepare_session_keeps_the_header_facts_of_the_other_uploads(project, tmp_path):
    """The next full prepare would open every waiting ZIP again."""
    from mri_dicom_pipeline import naming
    upload(project, 'S002/waits.zip', small_exam(tmp_path, date='20260910'))
    call(project, 'prepare')
    cache = project / 'Reports' / naming.CACHE
    before = json.loads(cache.read_text())
    assert before
    upload(project, 'S001_20260725.zip', small_exam(tmp_path))
    assert call(project, 'prepare', '--session', 'S001/20260725') in (0, 2)
    assert before.items() <= json.loads(cache.read_text()).items()


def test_a_damaged_zip_of_another_exam_on_the_sessions_date_is_not_to_be_deleted(project, tmp_path):
    """The session's date is sessions.csv's; its exam was a day later, so a ZIP of the date itself is another exam."""
    from test_set_aside_folders import CORRUPTED, damaged_zip, rows
    archive_objects(project, 'S001_20260725.zip', small_exam(tmp_path, date='20260726'))
    call(project, 'prepare')
    assert state(project)['sessions']['S001/20260725']['status'] == 'ready'
    damaged_zip(project, tmp_path, 'Subjects/S001/other.zip', '20260725')
    call(project, 'prepare')
    [row] = rows(project, CORRUPTED)
    assert row['exam_status'].startswith('listed in sessions.csv')
