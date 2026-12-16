"""Held ZIPs wait in HELD_FOR_REVIEW/ or CORRUPTED_FILE/, and a stop works during the naming scan (0.4.0).

Owner request 2026-12-03: Uploads/ empties completely, and every ZIP that needs a person waits in one place.
The project fixture's roster: S001 on 2026-07-25 and 2026-08-01, S002 on 2026-07-25.
"""
import csv
import json
import os
from pathlib import Path
import shutil
import signal
import struct
import time
import zipfile

from pydicom.uid import generate_uid
import pytest

from mri_dicom_pipeline import fsutil, naming, prepare, reports, runner, setaside
from mri_dicom_pipeline.state import State
from support import (archive, archive_objects, archive_with_damaged_member, call, dicom_bytes, mr_series,
                     run_with_crash, set_aside_path, state)

KEY = 'S001/20260725'
FRESH_COPY = 'get a fresh copy into Uploads, and delete this one once the fresh copy is prepared'
STILL_COPYING = ('Damaged or still-copying ZIP (BadZipFile); checked again at the next run, and moved to '
                 'CORRUPTED_FILE once unchanged for an hour')
WAITS = ' (its session is not converted while this copy waits)'


def objects(tmp_path, date='20260725', time='090000', study=None):
    return mr_series(tmp_path, study=study or generate_uid(), fields={'StudyDate': date, 'StudyTime': time})[1]


def upload(project, relative, data):
    return archive_objects(project, relative, data)


def zip_at(path, data):
    """A ZIP of these objects written anywhere below the project (for example in HELD_FOR_REVIEW/)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        for i, item in enumerate(data, 1):
            z.writestr(f'exam/{i:05d}', item)
    return path


def truncate(path):
    """Cut the ZIP to half its bytes, as an interrupted copy does: no end-of-archive record."""
    data = path.read_bytes()
    path.write_bytes(data[:len(data) // 2])
    return path


def encrypt(path, members=None):
    """Set the encryption flag (bit 0) of the named members, or of all, in the local and central headers."""
    data = bytearray(path.read_bytes())
    with zipfile.ZipFile(path) as z:
        infos = [i for i in z.infolist() if members is None or i.filename in members]
    for info in infos:
        data[info.header_offset + 6] |= 1
    at = data.find(b'PK\x01\x02')
    while at >= 0:
        length = struct.unpack_from('<H', data, at + 28)[0]
        if members is None or bytes(data[at + 46:at + 46 + length]).decode() in members:
            data[at + 8] |= 1
        at = data.find(b'PK\x01\x02', at + 4)
    path.write_bytes(bytes(data))
    return path


def add_roster_row(project, sid, date):
    with (project / 'sessions.csv').open('a', newline='') as f:
        csv.writer(f).writerow([sid, date])


def naming_cache(project):
    path = project / 'Reports' / naming.CACHE
    return json.loads(path.read_text()) if path.exists() else {}


def prepare_issues(project):
    return sorted(key for key in state(project)['issues'] if key.startswith('prepare:'))


def folder(project, name):
    return project / 'DicomUploads' / name


def emptied(project, name):
    """A set-aside folder that no ZIP waits in any more (0.20.0): its Subjects/, empty, and its CSV, header only."""
    root = folder(project, name)
    with (root / setaside.CSV_NAMES[name]).open(newline='', encoding='utf-8-sig') as f:
        rows = list(csv.reader(f))
    columns = setaside.CORRUPTED_COLUMNS if name == setaside.CORRUPTED else setaside.COLUMNS
    return (sorted(p.name for p in root.iterdir()) == sorted(['Subjects', setaside.CSV_NAMES[name]])
            and not list((root / 'Subjects').iterdir()) and rows == [columns])


def assert_moved(project, old, new):
    """The ZIP, its issue and its cached entries are at the new path only; returns its issue."""
    s = state(project)
    assert new.exists() and not old.exists()
    assert s['issues'][f'prepare:{new}']['path'] == str(new)
    assert f'prepare:{old}' not in s['issues'] and str(old) not in s['sources']
    assert str(old) not in naming_cache(project)
    return s['issues'][f'prepare:{new}']


def fail(*args, **kwargs):
    pytest.fail('called, but must not be')


def stays(source, error, cfg, fingerprint, label='', dry_run=False):
    """prepare.set_aside as it behaved before 0.4.0: every held ZIP stays where it is."""
    return Path(source), str(error), 'stays'


# ---- Where each hold waits ---------------------------------------------------------------

HOLDS = {
    # name: (ZIP factory, the step that holds it)
    'unlisted date, named': (lambda p, t: upload(p, 'batch/S001_20260802.zip', objects(t, date='20260802')), 'plan'),
    'unlisted date, unnamed': (lambda p, t: upload(p, 'batch/S001/a.zip', objects(t, date='20260710')), 'naming'),
    'folder not a subject ID': (lambda p, t: upload(p, 'batch/S999/a.zip', objects(t)), 'naming'),
    'no StudyInstanceUID': (lambda p, t: upload(p, 'batch/S001/a.zip',
                                                [dicom_bytes(t, fields={'StudyInstanceUID': None})]), 'naming'),
    'two StudyDates': (lambda p, t: upload(p, 'batch/S001/a.zip', objects(t, study='1.2.3')
                                           + objects(t, date='20260801', study='1.2.3')), 'naming'),
    'name that does not parse': (lambda p, t: upload(p, 'b.zip', objects(t)), 'plan'),
    'date mismatch': (lambda p, t: upload(p, 'batch/S001_20260801.zip', objects(t)), 'worker'),  # 7 days
    'multi-study': (lambda p, t: upload(p, 'batch/S001_20260725.zip', objects(t) + objects(t)), 'worker'),
    'SOP conflict': (lambda p, t: upload(p, 'batch/S001_20260725.zip',
                                         [dicom_bytes(t, value=v, sop_uid='1.2.3.4', study='1.2.5') for v in (1, 2)]),
                     'worker'),
    'encrypted, named': (lambda p, t: encrypt(upload(p, 'batch/S001_20260725.zip', objects(t))), 'worker'),
    'encrypted, unnamed': (lambda p, t: encrypt(upload(p, 'batch/S001/a.zip', objects(t))), 'naming'),
}


@pytest.mark.parametrize('hold', HOLDS)
def test_each_hold_waits_in_held_for_review_with_its_relative_path(project, tmp_path, hold):
    make, step = HOLDS[hold]
    old = make(project, tmp_path)
    assert call(project, 'prepare') == 2
    new = set_aside_path(project, old)
    issue = assert_moved(project, old, new)
    assert prepare_issues(project) == [f'prepare:{new}']
    if step == 'worker':
        assert state(project)['sources'][str(new)]['outcome'] == 'held'
    if hold in ('unlisted date, unnamed', 'no StudyInstanceUID', 'two StudyDates'):
        assert str(new) in naming_cache(project)  # its header facts followed it
    if hold.startswith('encrypted'):
        assert issue['reason'] == 'Encrypted ZIP; upload an unencrypted export'
    assert not (folder(project, 'Uploads') / 'batch').exists()


def test_different_contents_for_a_prepared_session_wait_in_held_for_review(project, tmp_path):
    upload(project, 'S001_20260725.zip', objects(tmp_path))
    assert call(project, 'prepare') == 0
    other = upload(project, 'again/S001_20260725.zip', objects(tmp_path))
    assert call(project, 'prepare') == 2
    issue = assert_moved(project, other, set_aside_path(project, other))
    assert issue['reason'] == ('Different DICOM contents for an existing session; use an explicit _2 session or '
                               'resolve the conflict')


# ---- Damaged and encrypted ZIPs ------------------------------------------------------------

@pytest.mark.parametrize('named', [True, False], ids=['named', 'unnamed'])
def test_quiet_truncated_zip_waits_in_corrupted_file(project, tmp_path, monkeypatch, named):
    monkeypatch.setattr(prepare, 'QUIET_SECONDS', 0)  # unchanged for an hour
    old = truncate(upload(project, 'batch/S001_20260725.zip' if named else 'batch/S001/a.zip', objects(tmp_path)))
    assert call(project, 'prepare') == 2
    issue = assert_moved(project, old, set_aside_path(project, old, 'CORRUPTED_FILE'))
    assert issue['reason'] == f'Cut short or damaged ZIP (BadZipFile); {FRESH_COPY}' + (WAITS if named else '')
    assert KEY not in state(project)['sessions']  # a hold, not a failed session
    assert not (folder(project, 'Uploads') / 'batch').exists()


@pytest.mark.parametrize('named', [True, False], ids=['named', 'unnamed'])
def test_young_damaged_zip_stays_until_quiet_then_moves(project, tmp_path, monkeypatch, named):
    old = truncate(upload(project, 'batch/S001_20260725.zip' if named else 'batch/S001/a.zip', objects(tmp_path)))
    assert call(project, 'prepare') == 2
    assert old.exists() and state(project)['issues'][f'prepare:{old}']['reason'] == STILL_COPYING
    assert not folder(project, 'CORRUPTED_FILE').exists()
    monkeypatch.setattr(prepare, 'QUIET_SECONDS', 0)  # an hour later, unchanged
    if named:  # a worker's hold is set aside from its cached entry, without reading the ZIP again
        monkeypatch.setattr(fsutil, 'sha256', fail)
        monkeypatch.setattr(prepare, 'extract_archive', fail)
    assert call(project, 'prepare') == 2
    issue = assert_moved(project, old, set_aside_path(project, old, 'CORRUPTED_FILE'))
    assert issue['reason'] == f'Cut short or damaged ZIP (BadZipFile); {FRESH_COPY}' + (WAITS if named else '')


def test_quiet_counts_the_change_time_on_posix(tmp_path):
    path = tmp_path / 'a.zip'
    path.write_bytes(b'PK')
    assert not prepare.quiet(path)
    hours_ago = time.time() - 7200
    os.utime(path, (hours_ago, hours_ago))
    # A copy tool can set the modification time back; on POSIX the change time, which it cannot set, keeps the
    # file young. Windows has only the modification time.
    assert prepare.quiet(path) == (os.name == 'nt')


@pytest.mark.parametrize('damage', ['crc', 'compressed-data'])
def test_damage_found_while_extracting_is_a_hold_not_a_failure(project, tmp_path, monkeypatch, damage):
    monkeypatch.setattr(prepare, 'QUIET_SECONDS', 0)
    data = dicom_bytes(tmp_path, rows=64, columns=64)
    if damage == 'crc':
        old = archive_with_damaged_member(project, 'S001_20260725.zip', 'FAKE_PRIVATE_NAME/IM0001', data)
    else:
        old = upload(project, 'S001_20260725.zip', [data])
        raw = bytearray(old.read_bytes())
        start = 30 + struct.unpack_from('<H', raw, 26)[0] + struct.unpack_from('<H', raw, 28)[0]
        raw[start] |= 0x06  # deflate block type 11, which does not exist
        old.write_bytes(bytes(raw))
    assert call(project, 'prepare') == 2
    issue = assert_moved(project, old, set_aside_path(project, old, 'CORRUPTED_FILE'))
    kind = 'BadZipFile' if damage == 'crc' else 'zlib.error'
    assert issue['reason'] == f'Cut short or damaged ZIP ({kind}); {FRESH_COPY}{WAITS}'
    assert KEY not in state(project)['sessions']
    for path in (project / 'Reports').rglob('*'):
        if path.is_file():
            assert b'FAKE_PRIVATE' not in path.read_bytes(), path


@pytest.mark.parametrize('error', [None, EOFError, RuntimeError],
                         ids=['object-cut-before-zipping', 'EOFError-from-the-reader', 'RuntimeError-from-the-reader'])
def test_unreadable_dicom_in_a_sound_zip_stays_failed_in_uploads(project, tmp_path, monkeypatch, error):
    """Only errors that the ZIP layer alone raises make a damaged ZIP; a DICOM reader error stays a failure."""
    monkeypatch.setattr(prepare, 'QUIET_SECONDS', 0)  # quiet, and still not moved: the ZIP itself is sound
    data = objects(tmp_path)
    if error is None:
        data[1] = data[1][:150]  # cut inside its file meta before it was zipped, so its CRC is right
    else:
        import pydicom

        def reader(*args, **kwargs):
            raise error('raised by the DICOM reader')
        monkeypatch.setattr(pydicom, 'dcmread', reader)
    old = upload(project, 'S001_20260725.zip', data)
    assert call(project, 'prepare') == 2
    s = state(project)
    assert old.exists() and s['sessions'][KEY]['status'] == 'failed'
    assert 'Unreadable DICOM header' in s['issues'][f'prepare:{old}']['reason']
    assert not folder(project, 'CORRUPTED_FILE').exists() and not folder(project, 'HELD_FOR_REVIEW').exists()


def test_encrypted_viewer_files_alone_do_not_hold_the_zip(project, tmp_path):
    zip_path = archive(project, 'S001_20260725.zip', dicom_bytes(tmp_path))  # with ddv/viewer.dll, preview.jpg
    encrypt(zip_path, {'ddv/viewer.dll', 'exam/preview.jpg'})
    assert call(project, 'prepare') == 0
    assert state(project)['sessions'][KEY]['status'] == 'ready'


def test_damaged_zip_in_corrupted_file_never_moves_back(project, tmp_path):
    placed = zip_at(folder(project, 'CORRUPTED_FILE') / 'batch/S001/a.zip', objects(tmp_path))
    truncate(placed)  # just written, so young: the quiet check is for ZIPs leaving Uploads only
    waiting = folder(project, 'CORRUPTED_FILE') / 'Subjects/S001/a.zip'  # moved into Subjects/ (0.20.0)
    for _ in range(2):
        assert call(project, 'prepare') == 2
        assert waiting.exists() and not placed.exists() and not (folder(project, 'Uploads') / 'batch').exists()
        assert state(project)['issues'][f'prepare:{waiting}']['reason'] == f'Cut short or damaged ZIP (BadZipFile); {FRESH_COPY}'


# ---- Releases --------------------------------------------------------------------------------

RELEASES = {
    'roster fix': ('batch/S001_20260802.zip', '20260802', lambda p: add_roster_row(p, 'S001', '8/2/2026'), ()),
    '--allow-unlisted-dates': ('batch/S001_20260802.zip', '20260802', None, ('--allow-unlisted-dates',)),
    '--accept-date-mismatch': ('batch/S001_20260801.zip', '20260725', None, ('--accept-date-mismatch', 'S001/20260801')),
    '--accept-multi-study': ('batch/S001_20260725.zip', None, None, ('--accept-multi-study', KEY)),
}


@pytest.mark.parametrize('release', RELEASES)
def test_held_zip_is_released_by_a_rerun_without_moving_it_by_hand(project, tmp_path, release):
    relative, date, fix, options = RELEASES[release]
    data = objects(tmp_path, date=date) if date else objects(tmp_path) + objects(tmp_path)
    old = upload(project, relative, data)
    assert call(project, 'prepare') == 2
    held = set_aside_path(project, old)
    assert held.exists()
    if fix:
        fix(project)
    assert call(project, 'prepare', *options) == 0
    name = Path(relative).name
    assert (folder(project, 'SubjectsSorted') / name.split('_')[0] / name).exists() and not held.exists()
    assert not prepare_issues(project)
    assert emptied(project, 'HELD_FOR_REVIEW')


def test_unnamed_zip_held_in_its_subject_folder_is_named_and_prepared_after_a_roster_fix(project, tmp_path):
    old = upload(project, 'batch/S001/a.zip', objects(tmp_path, date='20260710'))
    assert call(project, 'prepare') == 2
    assert set_aside_path(project, old).exists()
    add_roster_row(project, 'S001', '7/10/2026')
    assert call(project, 'prepare') == 0
    assert (folder(project, 'SubjectsSorted') / 'S001/S001_20260710.zip').exists()
    with (project / 'Reports' / naming.NAME_LOG).open(newline='', encoding='utf-8') as f:
        [row] = list(csv.DictReader(f))
    assert (row['old_path'], row['new_path']) == ('HELD_FOR_REVIEW/Subjects/S001/a.zip',
                                                  'HELD_FOR_REVIEW/Subjects/S001/S001_20260710.zip')
    assert not prepare_issues(project) and emptied(project, 'HELD_FOR_REVIEW')


@pytest.mark.parametrize('named', [True, False], ids=['named', 'unnamed'])
def test_zip_completed_where_it_waits_in_corrupted_file_is_prepared(project, tmp_path, monkeypatch, named):
    monkeypatch.setattr(prepare, 'QUIET_SECONDS', 0)
    old = upload(project, 'batch/S001_20260725.zip' if named else 'batch/S001/a.zip', objects(tmp_path))
    whole = old.read_bytes()
    truncate(old)
    assert call(project, 'prepare') == 2
    waiting = set_aside_path(project, old, 'CORRUPTED_FILE')
    waiting.write_bytes(whole)  # the copy finished in place: its signature changed
    assert call(project, 'prepare') == 0
    assert (folder(project, 'SubjectsSorted') / 'S001/S001_20260725.zip').exists() and not waiting.exists()
    assert state(project)['sessions'][KEY]['status'] == 'ready' and not prepare_issues(project)
    assert emptied(project, 'CORRUPTED_FILE')


def test_zip_moves_between_the_folders_when_its_reason_changes(project, tmp_path, monkeypatch):
    monkeypatch.setattr(prepare, 'QUIET_SECONDS', 0)
    old = upload(project, 'batch/S001/a.zip', objects(tmp_path, date='20260710'))  # an unlisted date
    whole = old.read_bytes()
    truncate(old)
    assert call(project, 'prepare') == 2
    waiting = set_aside_path(project, old, 'CORRUPTED_FILE')
    waiting.write_bytes(whole)  # complete now, and readable: its date is not listed
    assert call(project, 'prepare') == 2
    issue = assert_moved(project, waiting, set_aside_path(project, old))
    assert 'is not listed for S001' in issue['reason']
    assert emptied(project, 'CORRUPTED_FILE')


# ---- Clashes and fresh copies ----------------------------------------------------------------

UNLISTED_0802 = ('Subject/date absent from reference CSV: ZIP-name date 20260802; DICOM StudyDate 20260802 (not listed '
                 'for S001); nearest listed date for S001: 20260801 (1 day away); update the reference CSV, rename '
                 'the ZIP, or use --allow-unlisted-dates for known IDs')


def test_name_clash_overwrites_nothing_and_holds_in_place(project, tmp_path):
    # Another export with this name already waits in its subject folder; from 0.5.0 its headers are read too, so it
    # is a real ZIP (a file that is not one would now be held as damaged, in CORRUPTED_FILE).
    waiting = zip_at(folder(project, 'HELD_FOR_REVIEW') / 'Subjects/S001/S001_20260802.zip',
                     objects(tmp_path, date='20260802'))
    waiting_bytes = waiting.read_bytes()
    old = upload(project, 'batch/S001_20260802.zip', objects(tmp_path, date='20260802'))  # an unlisted date
    before = old.read_bytes()
    assert call(project, 'prepare') == 2
    assert old.read_bytes() == before and waiting.read_bytes() == waiting_bytes
    assert state(project)['issues'][f'prepare:{old}']['reason'] == (
        f'{UNLISTED_0802}; a ZIP with this name already waits in HELD_FOR_REVIEW/Subjects/S001; compare the two and '
        'delete one')
    waiting.unlink()  # compared, and one deleted
    assert call(project, 'prepare') == 2
    assert assert_moved(project, old, waiting)['reason'] == UNLISTED_0802


def test_fresh_copy_is_prepared_while_the_broken_copy_waits(project, tmp_path, monkeypatch):
    monkeypatch.setattr(prepare, 'QUIET_SECONDS', 0)
    data = objects(tmp_path)
    broken = truncate(upload(project, 'batch/S001/a.zip', data))
    assert call(project, 'prepare') == 2
    waiting = set_aside_path(project, broken, 'CORRUPTED_FILE')
    fresh = upload(project, 'batch/S001/a.zip', data)  # the same name, complete
    assert call(project, 'prepare') == 2  # the broken copy still waits
    assert state(project)['sessions'][KEY]['status'] == 'ready' and not fresh.exists()
    assert waiting.exists() and prepare_issues(project) == [f'prepare:{waiting}']
    waiting.unlink()
    assert call(project, 'prepare') == 0 and not state(project)['issues']


def test_named_broken_copy_holds_back_its_sessions_conversion_until_deleted(project, tmp_path, monkeypatch, converter):
    """The issue says so, and the runbook gives the order: delete the broken copy, run prepare, then convert."""
    monkeypatch.setattr(prepare, 'QUIET_SECONDS', 0)
    data = objects(tmp_path)
    broken = truncate(upload(project, 'batch/S001_20260725.zip', data))
    assert call(project, 'prepare') == 2
    waiting = set_aside_path(project, broken, 'CORRUPTED_FILE')
    assert state(project)['issues'][f'prepare:{waiting}']['reason'].endswith(WAITS)
    upload(project, 'S001_20260725.zip', data)
    assert call(project, 'prepare') == 2
    assert state(project)['sessions'][KEY]['status'] == 'ready' and waiting.exists()
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 2
    assert 'Unresolved preparation problem' in state(project)['issues'][f'convert:{KEY}']['reason']
    waiting.unlink()
    assert call(project, 'prepare') == 2  # its issue clears; convert's own issue stays until convert runs
    assert not prepare_issues(project) and line_after_end(project, 'prepare') == 'Unresolved issues by stage: convert 1'
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0 and not state(project)['issues']


# ---- No reading again; dry run -------------------------------------------------------------------

def test_set_aside_zip_is_not_read_again(project, tmp_path, monkeypatch):
    worker = upload(project, 'batch/S001_20260801.zip', objects(tmp_path))  # date mismatch: a worker's hold
    unnamed = upload(project, 'batch/S001/a.zip', objects(tmp_path, date='20260710'))  # a naming hold
    assert call(project, 'prepare') == 2
    assert set_aside_path(project, worker).exists() and set_aside_path(project, unnamed).exists()
    monkeypatch.setattr(fsutil, 'sha256', fail)
    monkeypatch.setattr(prepare, 'extract_archive', fail)
    monkeypatch.setattr(naming, 'zip_facts', fail)
    assert call(project, 'prepare') == 2
    assert len(prepare_issues(project)) == 2


def listing(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob('*'))


def test_dry_run_moves_nothing_and_shows_each_destination(project, tmp_path, monkeypatch, capsys):
    upload(project, 'batch/S001_20260802.zip', objects(tmp_path, date='20260802'))  # an unlisted date
    truncate(upload(project, 'batch/S001/old.zip', objects(tmp_path)))
    truncate(upload(project, 'batch/S002/new.zip', objects(tmp_path)))
    monkeypatch.setattr(prepare, 'quiet', lambda path: Path(path).name == 'old.zip')
    before = listing(project / 'DicomUploads')
    assert call(project, 'prepare', '--dry-run') == 2
    summary = capsys.readouterr().out.split('DRY RUN SUMMARY', 1)[1]
    assert listing(project / 'DicomUploads') == before
    assert not (project / 'Reports/.state').exists() and not (project / 'Reports' / naming.CACHE).exists()
    assert '1 -> HELD_FOR_REVIEW, 1 -> CORRUPTED_FILE, 1 stay where they are' in summary
    for where in ('-> HELD_FOR_REVIEW/Subjects/S001', '-> CORRUPTED_FILE/Subjects/S001', 'stays (still copying?)'):
        assert f'\n        {where}\n' in summary


# ---- Crashes -----------------------------------------------------------------------------------

def assert_converged(project, old, new):
    """One copy of the ZIP, and its only issue is at its new path."""
    assert new.exists() and not old.exists()
    assert prepare_issues(project) == [f'prepare:{new}']
    assert state(project)['issues'][f'prepare:{new}']['path'] == str(new)


@pytest.mark.parametrize('hold', ['naming', 'worker'])
def test_kill_right_after_setting_a_zip_aside_converges(project, tmp_path, hold):
    old = (upload(project, 'batch/S001/a.zip', objects(tmp_path, date='20260710')) if hold == 'naming'
           else upload(project, 'batch/S001_20260801.zip', objects(tmp_path)))  # an unlisted date / 7 days off
    assert run_with_crash(project, 'prepare', 'set-aside') == 137
    new = set_aside_path(project, old)
    assert new.exists() and not old.exists()  # in exactly one place
    assert call(project, 'prepare') == 2
    assert_converged(project, old, new)


def test_kill_after_moving_a_zip_held_at_an_earlier_run_converges(project, tmp_path, monkeypatch):
    """A ZIP held in Uploads before 0.4.0 has its issue and cached entry at its Uploads path; a run killed right
    after setting it aside leaves them there, and the next run settles it."""
    old = upload(project, 'batch/S001_20260801.zip', objects(tmp_path))  # 7 days from its StudyDate
    with monkeypatch.context() as patch:
        patch.setattr(prepare, 'set_aside', stays)
        assert call(project, 'prepare') == 2
    assert prepare_issues(project) == [f'prepare:{old}'] and str(old) in state(project)['sources']
    assert run_with_crash(project, 'prepare', 'set-aside') == 137
    new = set_aside_path(project, old)
    assert new.exists() and not old.exists() and prepare_issues(project) == [f'prepare:{old}']
    assert call(project, 'prepare') == 2
    assert_converged(project, old, new)


def test_cached_hold_without_its_open_issue_is_checked_again(project, tmp_path, monkeypatch):
    """A cached hold is trusted only while its issue is open. Before 0.4.0, a held ZIP that left
    its path and came back with the same size and time was held forever with nothing in issues.csv."""
    old = upload(project, 'batch/S001_20260801.zip', objects(tmp_path))  # 7 days from its StudyDate
    away = tmp_path / 'away.zip'
    with monkeypatch.context() as patch:
        patch.setattr(prepare, 'set_aside', stays)  # held in Uploads, as before 0.4.0
        assert call(project, 'prepare') == 2
        old.rename(away)
        assert call(project, 'prepare') == 0  # the issue of a ZIP that is gone clears; its cached entry stays
        away.rename(old)  # back with the same size and time: it matches the cached hold
    checked, original = [], prepare.prepare_one
    monkeypatch.setattr(prepare, 'prepare_one', lambda *args: checked.append(args[0][0]) or original(*args))
    assert call(project, 'prepare') == 2
    assert checked == [old]
    assert_moved(project, old, set_aside_path(project, old))


# ---- Emptied folders; holds that never move ---------------------------------------------------------

def test_folders_emptied_in_every_upload_folder_go_and_the_folders_themselves_stay(project, tmp_path):
    held = upload(project, 'a/S001/x.zip', objects(tmp_path, date='20260710'))  # set aside: leaves Uploads/a
    zip_at(folder(project, 'HELD_FOR_REVIEW') / 'b/S002/S002_20260725.zip', objects(tmp_path))  # now prepared
    (folder(project, 'HELD_FOR_REVIEW') / 'b/empty').mkdir()
    zip_at(folder(project, 'CORRUPTED_FILE') / 'c/S001/S001_20260801.zip', objects(tmp_path, date='20260801'))
    assert call(project, 'prepare') == 2  # the ZIP with the unlisted date
    assert set_aside_path(project, held).exists()
    assert not (folder(project, 'Uploads') / 'a').exists() and folder(project, 'Uploads').is_dir()
    assert not (folder(project, 'HELD_FOR_REVIEW') / 'b').exists()
    assert not (folder(project, 'CORRUPTED_FILE') / 'c').exists() and folder(project, 'CORRUPTED_FILE').is_dir()
    assert emptied(project, 'CORRUPTED_FILE')


def test_changed_canonical_zip_is_held_in_subjects_sorted(project, tmp_path):
    upload(project, 'S001_20260725.zip', objects(tmp_path))
    assert call(project, 'prepare') == 0
    canonical = folder(project, 'SubjectsSorted') / 'S001/S001_20260725.zip'
    zip_at(canonical, [dicom_bytes(tmp_path, value=9)])
    assert call(project, 'prepare') == 2
    assert canonical.exists() and state(project)['issues'][f'prepare:{canonical}'].get('zip_changed')
    assert not folder(project, 'HELD_FOR_REVIEW').exists() and not folder(project, 'CORRUPTED_FILE').exists()


def test_zip_waiting_for_crash_recovery_stays_in_uploads(project, tmp_path):
    old = upload(project, 'S001_20260725.zip', objects(tmp_path))
    intent = project / 'Reports/.state/intents/0123abcd.json'  # another command's open publish intent
    intent.parent.mkdir(parents=True)
    intent.write_text(json.dumps({'stage': 'convert', 'ownership_root': str(tmp_path / 'elsewhere'), 'key': KEY}))
    s = State(project / 'Reports')
    s.checkpoint({'issues': [reports.problem('recover:0123abcd', 'convert', 'S001', '20260725',
                                             'Crash recovery left this folder untouched', tmp_path)]})
    s.flush()
    assert call(project, 'prepare') == 2
    assert old.exists() and not folder(project, 'HELD_FOR_REVIEW').exists()


def test_failed_preparation_stays_in_uploads(project, tmp_path, monkeypatch):
    monkeypatch.setattr(prepare, 'QUIET_SECONDS', 0)
    old = upload(project, 'S001_20260725.zip', objects(tmp_path))
    usage = shutil.disk_usage(tmp_path)
    monkeypatch.setattr(shutil, 'disk_usage', lambda root: usage._replace(free=0))
    assert call(project, 'prepare') == 2
    s = state(project)
    assert old.exists() and s['sessions'][KEY]['status'] == 'failed'
    assert 'Not enough free space' in s['issues'][f'prepare:{old}']['reason']
    assert not folder(project, 'HELD_FOR_REVIEW').exists() and not folder(project, 'CORRUPTED_FILE').exists()


def test_symbolic_link_to_an_unnamed_zip_stays_where_it_is(project, tmp_path):
    target = zip_at(tmp_path / 'elsewhere' / 'a.zip', objects(tmp_path))
    link = folder(project, 'Uploads') / 'batch/S001/a.zip'
    link.parent.mkdir(parents=True)
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip('symbolic links cannot be created here')
    assert call(project, 'prepare') == 2
    assert link.is_symlink() and not folder(project, 'HELD_FOR_REVIEW').exists()


# ---- Stopping, progress, and the stage line ---------------------------------------------------

def fire(signum):
    """Deliver a stop as the signal handler would: the run installs one StopSignal for both signals."""
    signal.getsignal(signal.SIGINT)(signum, None)


STOPS = [(signal.SIGINT, 130, 'interrupted'), (signal.SIGTERM, 143, 'terminated')]


def last_history_row(project):
    with (project / 'Reports/run_history.csv').open(newline='') as f:
        return list(csv.DictReader(f))[-1]


@pytest.mark.parametrize('signum, code, outcome', STOPS, ids=['ctrl-c', 'sigterm'])
def test_stop_during_the_naming_scan(project, tmp_path, monkeypatch, signum, code, outcome):
    for name in ('a', 'b', 'c'):
        upload(project, f'batch/S001/{name}.zip', objects(tmp_path, date='20260710'))
    read, original = [], naming.zip_facts

    def read_then_stop(path):
        read.append(path)
        facts = original(path)
        fire(signum)  # arrives while the first ZIP's headers are read
        return facts
    monkeypatch.setattr(naming, 'zip_facts', read_then_stop)
    monkeypatch.setattr(prepare, 'prepare_one', fail)
    assert call(project, 'prepare') == code
    assert len(read) == 1 and list(naming_cache(project)) == [str(read[0])]
    assert last_history_row(project)['outcome'] == outcome
    assert f'END outcome={outcome}' in (project / 'Reports/latest_prepare.log').read_text(encoding='utf-8')
    assert not (project / 'Reports' / naming.NAME_LOG).exists() and not folder(project, 'HELD_FOR_REVIEW').exists()


@pytest.mark.parametrize('signum, code, outcome', STOPS, ids=['ctrl-c', 'sigterm'])
def test_stop_during_planning(project, tmp_path, monkeypatch, signum, code, outcome):
    upload(project, 'S001_20260725.zip', objects(tmp_path))
    upload(project, 'S001_20260801.zip', objects(tmp_path, date='20260801'))
    unplanned = upload(project, 'S002_20260801.zip', objects(tmp_path, date='20260801'))  # unlisted, if planned

    class StopAtTheSecondZip(reports.Progress):
        def __call__(self, done):
            if self.what == 'Planning' and done == 1:
                fire(signum)
            super().__call__(done)
    monkeypatch.setattr(reports, 'Progress', StopAtTheSecondZip)
    monkeypatch.setattr(prepare, 'prepare_one', fail)
    assert call(project, 'prepare') == code
    assert unplanned.exists() and not state(project)['issues'] and not state(project)['sessions']
    assert last_history_row(project)['outcome'] == outcome


def test_stop_during_audit_hashing_records_no_hold(project, tmp_path, monkeypatch):
    upload(project, 'S001_20260725.zip', objects(tmp_path))
    assert call(project, 'prepare') == 0
    original = fsutil.sha256

    def hash_after_a_stop(path, stop=None):
        fire(signal.SIGINT)
        return original(path, stop)  # raises InterruptedError, an OSError
    monkeypatch.setattr(fsutil, 'sha256', hash_after_a_stop)
    assert call(project, 'prepare', '--audit') == 130
    assert not state(project)['issues']


def test_stopped_dry_run_exits_without_its_summary(project, tmp_path, monkeypatch, capsys):
    for name in ('a', 'b'):
        upload(project, f'batch/S001/{name}.zip', objects(tmp_path))
    original = naming.zip_facts

    def read_then_stop(path):
        facts = original(path)
        fire(signal.SIGINT)
        return facts
    monkeypatch.setattr(naming, 'zip_facts', read_then_stop)
    assert call(project, 'prepare', '--dry-run') == 130
    out = capsys.readouterr().out
    assert 'DRY RUN SUMMARY' not in out and 'the dry run ends before its summary' in out


def test_naming_scan_and_planning_log_their_progress(project, tmp_path, monkeypatch):
    monkeypatch.setattr(reports, 'PROGRESS_SECONDS', 0)
    upload(project, 'batch/S001/a.zip', objects(tmp_path))
    upload(project, 'S002_20260725.zip', objects(tmp_path))
    assert call(project, 'prepare') == 0
    log = (project / 'Reports/latest_prepare.log').read_text(encoding='utf-8')
    assert 'INFO Naming scan: 0 of 1 unnamed ZIPs read; 0s elapsed' in log
    assert 'INFO Planning: 1 of 2 ZIPs checked; 0s elapsed' in log


def line_after_end(project, phase):
    lines = (project / 'Reports' / f'latest_{phase}.log').read_text(encoding='utf-8').splitlines()
    end = next(i for i, line in enumerate(lines) if ' END outcome=' in line)
    return lines[end + 1].split(' ', 3)[3]


def test_each_locked_run_says_which_stage_its_unresolved_issues_belong_to(project, tmp_path, converter):
    upload(project, 'S001_20260725.zip', objects(tmp_path))
    held = upload(project, 'S002_20260801.zip', objects(tmp_path, date='20260801'))  # an unlisted date
    assert call(project, 'prepare') == 2
    assert line_after_end(project, 'prepare') == 'Unresolved issues by stage: prepare 1'
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 2  # converted; the prepare hold remains
    assert state(project)['sessions'][KEY]['conversion']['status'] == 'converted'
    assert line_after_end(project, 'convert') == 'Unresolved issues by stage: prepare 1'
    runner.main('select', ['--project-root', str(project)])
    assert line_after_end(project, 'select') == 'Unresolved issues by stage: prepare 1'
    set_aside_path(project, held).unlink()
    assert call(project, 'prepare') == 0
    assert line_after_end(project, 'prepare') == 'Unresolved issues by stage: none'


# ---- Both dates in the holds of named ZIPs (0.5.0) -----------------------------------------------------

TAIL = 'update the reference CSV, rename the ZIP, or use --allow-unlisted-dates for known IDs'


def unlisted_issue(project, path):
    """The issue of a named ZIP the reference CSV does not list, now waiting in HELD_FOR_REVIEW."""
    return assert_moved(project, path, set_aside_path(project, path))


@pytest.mark.parametrize('study_date, dicom', [
    ('20260801', 'DICOM StudyDate 20260801 (listed for S001)'),  # the name was the mistake: rename the ZIP
    ('20260802', 'DICOM StudyDate 20260802 (not listed for S001)'),  # the dates agree: update the roster
    ('', 'no StudyDate in the headers'),
], ids=['dicom-date-listed', 'same-date', 'no-studydate'])
def test_unlisted_named_zip_shows_its_dicom_date(project, tmp_path, study_date, dicom):
    old = upload(project, 'batch/S001_20260802.zip', objects(tmp_path, date=study_date))
    assert call(project, 'prepare') == 2
    assert unlisted_issue(project, old)['reason'] == (
        f'Subject/date absent from reference CSV: ZIP-name date 20260802; {dicom}; nearest listed date for S001: '
        f'20260801 (1 day away); {TAIL}')


def test_unlisted_named_zip_lists_several_dicom_dates(project, tmp_path):
    old = upload(project, 'S001_20260810.zip', objects(tmp_path, date='20260801') + objects(tmp_path, date='20260803'))
    assert call(project, 'prepare') == 2
    assert unlisted_issue(project, old)['reason'] == (
        'Subject/date absent from reference CSV: ZIP-name date 20260810; DICOM StudyDates 20260801 (listed for '
        f'S001), 20260803 (not listed for S001); nearest listed date for S001: 20260801 (9 days away); {TAIL}')


def test_subject_missing_from_the_roster_says_so(project, tmp_path):
    old = upload(project, 'S999_20260725.zip', objects(tmp_path))
    assert call(project, 'prepare') == 2
    assert unlisted_issue(project, old)['reason'] == (
        'Subject/date absent from reference CSV: ZIP-name date 20260725; DICOM StudyDate 20260725; S999 is not in '
        f'the reference CSV; {TAIL}')


def test_subject_listed_without_dates(project, tmp_path):
    add_roster_row(project, 'S003', '')  # registers the ID only
    old = upload(project, 'S003_20260725.zip', objects(tmp_path))
    assert call(project, 'prepare') == 2
    assert unlisted_issue(project, old)['reason'] == (
        'Subject/date absent from reference CSV: ZIP-name date 20260725; DICOM StudyDate 20260725 (not listed for '
        f'S003); no dates listed for S003; {TAIL}')


@pytest.mark.parametrize('quiet', [False, True], ids=['still-copying', 'quiet'])
def test_damage_found_reading_an_unlisted_zip_is_a_damaged_hold(project, tmp_path, monkeypatch, quiet):
    """The header read for the reason finds the damage: the ZIP needs a fresh copy whatever its name says."""
    if quiet:
        monkeypatch.setattr(prepare, 'QUIET_SECONDS', 0)
    old = truncate(upload(project, 'batch/S001_20260802.zip', objects(tmp_path, date='20260802')))
    assert call(project, 'prepare') == 2
    if not quiet:
        assert old.exists() and state(project)['issues'][f'prepare:{old}']['reason'] == STILL_COPYING
        return
    issue = assert_moved(project, old, set_aside_path(project, old, 'CORRUPTED_FILE'))
    assert issue['zip_damaged'] == 'BadZipFile'
    assert issue['reason'] == f'Cut short or damaged ZIP (BadZipFile); {FRESH_COPY}{WAITS}'


def test_unlisted_zip_headers_are_read_once_and_its_reason_follows_the_roster(project, tmp_path, monkeypatch):
    """A held ZIP is checked against the roster at every run, but its header sample is read only once: the
    cached entry follows it to HELD_FOR_REVIEW, keeps its file signature, and outlives the cache pruning."""
    read, original = [], naming.zip_facts
    monkeypatch.setattr(naming, 'zip_facts', lambda path: read.append(Path(path).name) or original(path))
    old = upload(project, 'batch/S001_20260810.zip', objects(tmp_path, date='20260810'))
    assert call(project, 'prepare') == 2
    waiting = set_aside_path(project, old)
    assert 'nearest listed date for S001: 20260801 (9 days away)' in unlisted_issue(project, old)['reason']
    assert naming_cache(project)[str(waiting)]['dates'] == ['20260810']
    add_roster_row(project, 'S001', '8/8/2026')  # a nearer date, still not the ZIP's
    assert call(project, 'prepare') == 2
    issue = state(project)['issues'][f'prepare:{waiting}']
    assert 'nearest listed date for S001: 20260808 (2 days away)' in issue['reason']
    assert read == ['S001_20260810.zip']  # once, across both runs
    assert str(waiting) in naming_cache(project)


@pytest.mark.parametrize('study_date, note', [('20260801', '20260801 is listed for S001'),
                                              ('20260710', '20260710 is not listed for S001')])
def test_date_mismatch_reason_says_whether_the_dicom_date_is_listed(project, tmp_path, study_date, note):
    old = upload(project, 'S001_20260725.zip', objects(tmp_path, date=study_date))
    assert call(project, 'prepare') == 2
    gap = 7 if study_date == '20260801' else 15
    assert unlisted_issue(project, old)['reason'] == (
        f'DICOM StudyDate {study_date} is {gap} days from the ZIP-name date 20260725 for S001 (more than the 2-day '
        f'tolerance); correct the ZIP name, or accept it with --accept-date-mismatch SUBJECT/SESSION; {note}')


# ---- Duplicates (0.8.0) -----------------------------------------------------------------------------------

def duplicates_path(project, upload_path):
    """Where prepare sets a copy of a prepared session from Uploads/ aside."""
    return set_aside_path(project, upload_path, 'DUPLICATES')


def prepared(project, tmp_path):
    """Prepare one session, S001/20260725; returns its objects and its canonical ZIP."""
    data = objects(tmp_path)
    upload(project, 'first/S001_20260725.zip', data)
    assert call(project, 'prepare') == 0
    return data, project / 'DicomUploads/SubjectsSorted/S001/S001_20260725.zip'


def copy_of(canonical, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(canonical, path)
    return path


def prepare_log(project):
    return (project / 'Reports/latest_prepare.log').read_text(encoding='utf-8')


def current_state(project):
    """The state as the next run loads it: the index plus the journals a killed run left."""
    return State(project / 'Reports').data


def duplicate_moves_fail(patch):
    """Every rename into DUPLICATES/ fails, with an OSError that is no PermissionError (not retried): a copy stays
    where it is, cached. Until 0.20.0 a name clash in DUPLICATES/ did that; from 0.20.0 a copy takes ' (2)' there."""
    original = Path.rename

    def rename(self, target):
        if 'DUPLICATES' in Path(target).parts:
            raise OSError(5, 'simulated failure')
        return original(self, target)
    patch.setattr(Path, 'rename', rename)


def reading(path_parts, monkeypatch):
    """Make every read of a ZIP below a folder named in path_parts fail."""
    for module, name in ((fsutil, 'sha256'), (naming, 'zip_facts'), (prepare, 'extract_archive')):
        original = getattr(module, name)

        def guarded(path, *args, _original=original, **kwargs):
            if set(path_parts) & set(Path(path).parts):
                pytest.fail(f'read {path}')
            return _original(path, *args, **kwargs)
        monkeypatch.setattr(module, name, guarded)


@pytest.mark.parametrize('kind', ['archive', 'content'])
def test_copy_of_a_prepared_session_is_set_aside_in_duplicates(project, tmp_path, kind):
    """Byte for byte, or repacked around identical objects: moved to DUPLICATES/, no issue, exit 0."""
    data, canonical = prepared(project, tmp_path)
    session = state(project)['sessions'][KEY]
    copy = project / 'DicomUploads/Uploads/again/sub/S001_20260725.zip'
    if kind == 'archive':
        copy_of(canonical, copy)
    else:
        zip_at(copy, list(reversed(data)))  # other member order and names: another archive, the same objects
    assert call(project, 'prepare') == 0
    moved = duplicates_path(project, copy)
    assert moved.exists() and not copy.exists()
    assert not (project / 'DicomUploads/Uploads/again').exists() and (project / 'DicomUploads/Uploads').is_dir()
    s = state(project)
    assert s['sessions'][KEY] == session and s['issues'] == {}
    assert str(copy) not in s['sources'] and str(moved) not in s['sources']
    log = prepare_log(project)
    words = 'same archive' if kind == 'archive' else 'same DICOM objects, in another archive,'
    assert (f'DUPLICATE {KEY}: {words} as the prepared session; moved to DUPLICATES/Subjects/S001/S001_20260725.zip '
            '(delete it)') in log
    assert (f"Set aside 1 duplicate in {project / 'DicomUploads/DUPLICATES'} (copies of prepared sessions; delete "
            "them)\n") in log
    assert 'Unresolved issues by stage: none' in log


def test_two_copies_in_one_run_prepare_one_and_set_the_other_aside(project, tmp_path):
    data = objects(tmp_path)
    first, second = (upload(project, f'{name}/S001_20260725.zip', data) for name in ('a', 'b'))
    assert call(project, 'prepare') == 0
    assert (project / 'DicomUploads/SubjectsSorted/S001/S001_20260725.zip').exists() and not first.exists()
    assert duplicates_path(project, second).exists() and not second.exists()
    assert 'Set aside 1 duplicate in ' in prepare_log(project) and prepare_issues(project) == []


def test_cached_duplicate_is_set_aside_without_reading_it(project, tmp_path, monkeypatch):
    """A copy that could not be moved stays where it is, cached and with no issue; the next run sets it aside from
    the cache without reading it."""
    _, canonical = prepared(project, tmp_path)
    copy = copy_of(canonical, project / 'DicomUploads/Uploads/again/S001_20260725.zip')
    with monkeypatch.context() as patch:
        duplicate_moves_fail(patch)
        assert call(project, 'prepare') == 0
    assert copy.exists() and not folder(project, 'DUPLICATES/Subjects/S001').exists()
    assert prepare_issues(project) == [] and state(project)['sources'][str(copy)]['outcome'] == 'duplicate'
    log = prepare_log(project)
    assert 'stays (could not move it to DUPLICATES: OSError; the next run tries again)' in log
    assert 'Set aside 0 duplicates in ' in log and '; 1 stays where it is (see the lines above)' in log
    monkeypatch.setattr(fsutil, 'sha256', fail)
    monkeypatch.setattr(prepare, 'extract_archive', fail)
    monkeypatch.setattr(zipfile, 'ZipFile', fail)
    assert call(project, 'prepare') == 0
    moved = duplicates_path(project, copy)
    assert moved.exists() and not copy.exists() and not copy.parent.exists()
    log = prepare_log(project)
    assert (f'MOVED Uploads/again/S001_20260725.zip -> DUPLICATES/Subjects/S001/S001_20260725.zip (a copy of '
            f'prepared session {KEY}; delete it)') in log
    assert 'Set aside 1 duplicate in ' in log
    s = state(project)
    assert str(copy) not in s['sources'] and str(moved) not in s['sources'] and s['issues'] == {}


def test_copies_of_one_session_from_two_batches_both_leave_uploads(project, tmp_path):
    """0.20.0: copies of one session share one subject folder in DUPLICATES/, so a second copy with the same name takes
    ' (2)' there, as an unnamed ZIP does (nothing reads DUPLICATES/); until 0.20.0 each kept its batch folder."""
    _, canonical = prepared(project, tmp_path)
    copies = [copy_of(canonical, project / f'DicomUploads/Uploads/{name}/S001_20260725.zip') for name in 'ab']
    assert call(project, 'prepare') == 0
    subject = folder(project, 'DUPLICATES/Subjects/S001')
    assert sorted(p.name for p in subject.iterdir()) == ['S001_20260725 (2).zip', 'S001_20260725.zip']
    assert not any(copy.exists() for copy in copies) and not list(folder(project, 'Uploads').iterdir())
    assert 'Set aside 2 duplicates in ' in prepare_log(project) and prepare_issues(project) == []


def test_copy_released_from_held_for_review_is_set_aside(project, tmp_path):
    """A copy held for an unlisted date turns out to be a duplicate once the date is listed: it moves on from
    HELD_FOR_REVIEW to DUPLICATES and its issue clears."""
    data = objects(tmp_path, date='20260810')
    held = upload(project, 'x/S001_20260810.zip', data)
    assert call(project, 'prepare') == 2
    waiting = set_aside_path(project, held)
    assert waiting.exists() and prepare_issues(project) == [f'prepare:{waiting}']
    add_roster_row(project, 'S001', '8/10/2026')
    upload(project, 'y/S001_20260810.zip', data)  # prepared first: Uploads is planned before HELD_FOR_REVIEW
    assert call(project, 'prepare') == 0
    assert duplicates_path(project, held).exists() and not waiting.exists()
    assert prepare_issues(project) == [] and str(waiting) not in state(project)['sources']


def test_dry_run_moves_no_duplicate_and_says_where_it_would_go(project, tmp_path, monkeypatch, capsys):
    _, canonical = prepared(project, tmp_path)
    copies = [copy_of(canonical, project / f'DicomUploads/Uploads/{name}/S001_20260725.zip') for name in 'ab']
    with monkeypatch.context() as patch:
        duplicate_moves_fail(patch)  # both stay where they are, cached
        assert call(project, 'prepare') == 0
    assert all(copy.exists() for copy in copies)
    before = listing(project / 'DicomUploads')
    capsys.readouterr()
    assert call(project, 'prepare', '--dry-run') == 0
    summary = capsys.readouterr().out.split('DRY RUN SUMMARY', 1)[1]
    assert listing(project / 'DicomUploads') == before
    assert '2 of them are copies of prepared sessions: 2 -> DUPLICATES, 0 stay where they are' in summary
    assert 'DUPLICATES (2: copies of prepared sessions; delete them once set aside)' in summary
    for copy in copies:  # one subject folder: the second would take ' (2)' there
        assert f'\n  S001  {copy}\n        -> DUPLICATES/Subjects/S001\n' in summary


def test_zip_in_duplicates_is_never_read_and_deleting_it_changes_nothing(project, tmp_path, monkeypatch):
    """Nothing reads DUPLICATES/, nothing in the state names it, and a copy dropped back into Uploads/ is read
    like any new upload."""
    _, canonical = prepared(project, tmp_path)
    copy = copy_of(canonical, project / 'DicomUploads/Uploads/again/S001_20260725.zip')
    assert call(project, 'prepare') == 0
    moved = duplicates_path(project, copy)
    assert moved.exists()
    zip_at(folder(project, 'DUPLICATES') / 'y/S002_20260725.zip', objects(tmp_path))  # placed by hand: named
    zip_at(folder(project, 'DUPLICATES') / 'z/S001/unnamed.zip', objects(tmp_path))  # and unnamed
    before = state(project)
    assert not any('DUPLICATES' in key for part in ('sources', 'issues') for key in before[part])
    with monkeypatch.context() as patch:
        reading({'DUPLICATES'}, patch)
        assert call(project, 'prepare') == 0
        assert {k: state(project)[k] for k in ('sessions', 'issues', 'sources')} == \
            {k: before[k] for k in ('sessions', 'issues', 'sources')}
        moved.unlink()
        assert call(project, 'prepare') == 0
        assert {k: state(project)[k] for k in ('sessions', 'issues', 'sources')} == \
            {k: before[k] for k in ('sessions', 'issues', 'sources')}
    hashed, original = [], fsutil.sha256
    monkeypatch.setattr(fsutil, 'sha256', lambda path, *a, **k: hashed.append(Path(path)) or original(path, *a, **k))
    copy_of(canonical, copy)  # dropped back
    assert call(project, 'prepare') == 0
    assert hashed == [copy] and moved.exists() and not copy.exists()


@pytest.mark.parametrize('found', ['worker', 'cache'])
def test_kill_right_after_setting_a_duplicate_aside_converges(project, tmp_path, monkeypatch, found):
    """The state forgets a duplicate before it moves, so a run killed right after the move leaves nothing that
    names either path, and the next run reads nothing."""
    _, canonical = prepared(project, tmp_path)
    copy = copy_of(canonical, project / 'DicomUploads/Uploads/again/S001_20260725.zip')
    if found == 'cache':
        with monkeypatch.context() as patch:
            duplicate_moves_fail(patch)
            assert call(project, 'prepare') == 0  # the failed move keeps it in Uploads, cached
        assert str(copy) in state(project)['sources']
    assert run_with_crash(project, 'prepare', 'duplicate-aside') == 137
    moved = duplicates_path(project, copy)
    assert moved.exists() and not copy.exists()
    s = current_state(project)
    assert str(copy) not in s['sources'] and str(moved) not in s['sources'] and not s['issues']
    monkeypatch.setattr(fsutil, 'sha256', fail)
    monkeypatch.setattr(prepare, 'extract_archive', fail)
    assert call(project, 'prepare') == 0
    assert moved.exists() and not copy.exists() and prepare_issues(project) == []


def test_kill_after_forgetting_a_duplicate_reads_it_once_more(project, tmp_path, monkeypatch):
    _, canonical = prepared(project, tmp_path)
    copy = copy_of(canonical, project / 'DicomUploads/Uploads/again/S001_20260725.zip')
    assert run_with_crash(project, 'prepare', 'duplicate-forgotten') == 137
    assert copy.exists() and str(copy) not in current_state(project)['sources']
    hashed, original = [], fsutil.sha256
    monkeypatch.setattr(fsutil, 'sha256', lambda path, *a, **k: hashed.append(Path(path)) or original(path, *a, **k))
    assert call(project, 'prepare') == 0
    assert hashed == [copy] and duplicates_path(project, copy).exists() and not copy.exists()
    assert prepare_issues(project) == []
