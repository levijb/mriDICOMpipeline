"""The set-aside folders by subject, with a CSV each (0.20.0, owner request 2026-12-14).

HELD_FOR_REVIEW/, CORRUPTED_FILE/ and DUPLICATES/ each keep their ZIPs in Subjects/<subject>/, and list them in a CSV
beside Subjects/ (held_for_review.csv, corrupted_file.csv, duplicates.csv) with the upload folder each came from. The
notes column is the owner's: prepare keeps each note for as long as its ZIP stays in the folder.
The project fixture's roster: S001 on 2026-07-25 and 2026-08-01, S002 on 2026-07-25.
"""
import codecs
import csv
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
from types import SimpleNamespace
import zipfile

from pydicom.uid import generate_uid
import pytest

from mri_dicom_pipeline import fsutil, naming, prepare, setaside
from mri_dicom_pipeline.state import State
from mri_dicom_pipeline.summarize import health, study
from support import archive_objects, call, mr_series, run_with_crash, state
from test_selection import old_release

HELD, CORRUPTED, DUPLICATES = 'HELD_FOR_REVIEW', 'CORRUPTED_FILE', 'DUPLICATES'
RELEASE_0_19_0 = 'aaa57d1'  # main after PR #27, merged with a merge commit
TIME = re.compile(r'\d{4}-\d\d-\d\d \d\d:\d\d:\d\d')
UNNAMED = health.CATEGORIES[3]  # "unnamed ZIP that could not be named"


def objects(tmp_path, date='20260725'):
    return mr_series(tmp_path, study=generate_uid(), fields={'StudyDate': date, 'StudyTime': '090000'})[1]


def upload(project, relative, data):
    return archive_objects(project, relative, data)


def uploads(project, *parts):
    return project.joinpath('DicomUploads', *parts)


def zip_at(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        for i, item in enumerate(data, 1):
            z.writestr(f'exam/{i:05d}', item)
    return path


def truncate(path):
    data = path.read_bytes()
    path.write_bytes(data[:len(data) // 2])
    return path


def add_roster_row(project, sid, date):
    with (project / 'sessions.csv').open('a', newline='') as f:
        csv.writer(f).writerow([sid, date])


def files(project, folder):
    """Every ZIP below the folder, as its path below it."""
    root = uploads(project, folder)
    return sorted(p.relative_to(root).as_posix() for p in root.rglob('*.zip'))


def csv_path(project, folder):
    return uploads(project, folder, setaside.CSV_NAMES[folder])


def rows(project, folder):
    with csv_path(project, folder).open(newline='', encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def write_notes(project, folder, notes, encoding='utf-8-sig', delimiter=','):
    """Type notes into the CSV and save it as a spreadsheet program would: CRLF, Excel's quoting, the encoding and
    cell separator given."""
    table = rows(project, folder)
    for row in table:
        row['notes'] = notes.get(row['file'], row['notes'])
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=setaside.COLUMNS, delimiter=delimiter, lineterminator='\r\n')
    writer.writeheader()
    writer.writerows(table)
    csv_path(project, folder).write_bytes(buffer.getvalue().encode(encoding))


def record(project):
    return json.loads((project / 'Reports' / setaside.RECORD).read_text(encoding='utf-8'))


def prepare_log(project):
    return (project / 'Reports/latest_prepare.log').read_text(encoding='utf-8')


def naming_cache(project):
    return json.loads((project / 'Reports' / naming.CACHE).read_text())


def listing(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob('*'))


def fail(*args, **kwargs):
    pytest.fail('called, but must not be')


def last_history_row(project):
    with (project / 'Reports/run_history.csv').open(newline='') as f:
        return list(csv.DictReader(f))[-1]


# ---- New holds, damaged ZIPs and duplicates ---------------------------------------------------------------------

def test_each_kind_waits_in_its_subject_folder_and_is_listed(project, tmp_path, monkeypatch):
    """A held named ZIP, a held unnamed ZIP in a subject folder, a damaged ZIP and a duplicate each land in
    Subjects/<ID>/ and in their folder's CSV; the batch folders they leave are deleted; summarize counts them as
    before."""
    monkeypatch.setattr(prepare, 'QUIET_SECONDS', 0)
    upload(project, 'first/S001_20260725.zip', objects(tmp_path))
    assert call(project, 'prepare') == 0
    uploads(project, 'Uploads/b1').mkdir()
    shutil.copy2(uploads(project, 'SubjectsSorted/S001/S001_20260725.zip'),
                 uploads(project, 'Uploads/b1/S001_20260725.zip'))  # a copy of the prepared session
    upload(project, 'b1/S001_20260802.zip', objects(tmp_path, date='20260802'))  # an unlisted date
    upload(project, 'b2/S002/a.zip', objects(tmp_path, date='20260710'))  # unnamed, an unlisted date
    truncate(upload(project, 'b3/S002_20260725.zip', objects(tmp_path)))  # damaged
    assert call(project, 'prepare') == 2
    assert files(project, HELD) == ['Subjects/S001/S001_20260802.zip', 'Subjects/S002/a.zip']
    assert files(project, CORRUPTED) == ['Subjects/S002/S002_20260725.zip']
    assert files(project, DUPLICATES) == ['Subjects/S001/S001_20260725.zip']
    assert not list(uploads(project, 'Uploads').iterdir())
    issues = state(project)['issues']

    def reason(folder, file):
        return issues[f'prepare:{uploads(project, folder, file)}']['reason']
    expected = {
        HELD: [('S001', 'Subjects/S001/S001_20260802.zip', 'Uploads/b1', 'S001_20260802.zip',
                reason(HELD, 'Subjects/S001/S001_20260802.zip')),
               ('S002', 'Subjects/S002/a.zip', 'Uploads/b2/S002', 'a.zip', reason(HELD, 'Subjects/S002/a.zip'))],
        CORRUPTED: [('S002', 'Subjects/S002/S002_20260725.zip', 'Uploads/b3', 'S002_20260725.zip',
                     reason(CORRUPTED, 'Subjects/S002/S002_20260725.zip'))],
        DUPLICATES: [('S001', 'Subjects/S001/S001_20260725.zip', 'Uploads/b1', 'S001_20260725.zip',
                      'a copy of prepared session S001/20260725: the same archive')]}
    for folder, want in expected.items():
        found = rows(project, folder)
        assert [(r['subject_id'], r['file'], r['original_folder'], r['original_name'], r['reason'])
                for r in found] == want
        assert all(TIME.fullmatch(r['set_aside']) and r['notes'] == '' for r in found)
    assert reason(CORRUPTED, 'Subjects/S002/S002_20260725.zip').startswith('Cut short or damaged ZIP (BadZipFile)')
    assert 'is not listed for S002' in reason(HELD, 'Subjects/S002/a.zip')
    # summarize's counts, by name, and each hold's folder, as before the layout.
    s = State(project / 'Reports')
    assert study.pipeline_status(s, uploads(project))['zips'] == [
        ('held for review', 2), ('damaged', 1), (('duplicate to delete', 'duplicates to delete'), 1)]
    cfg = SimpleNamespace(uploads=uploads(project))
    assert sorted(health.folder(issue, cfg) for issue in health.held(s)) == [CORRUPTED, HELD, HELD]


def test_the_csv_columns_encoding_and_line_endings(project, tmp_path):
    upload(project, 'b1/S001_20260802.zip', objects(tmp_path, date='20260802'))
    assert call(project, 'prepare') == 2
    raw = csv_path(project, HELD).read_bytes()
    assert raw.startswith(codecs.BOM_UTF8) and raw.count(b'\r\n') == raw.count(b'\n') == 2
    assert raw[3:].split(b'\r\n')[0].decode() == \
        'subject_id,file,original_folder,original_name,set_aside,reason,notes' == ','.join(setaside.COLUMNS)
    assert not uploads(project, CORRUPTED).exists() and not uploads(project, DUPLICATES).exists()  # made when needed


@pytest.mark.parametrize('relative', ['b1/a.zip', 'b1/S0001/a.zip', 'a.zip'],
                         ids=['straight-in-a-batch-folder', 'mistyped-subject-folder', 'straight-in-Uploads'])
def test_unnamed_zip_without_a_listed_subject_folder_waits_in_unknown_subject(project, tmp_path, relative):
    upload(project, relative, objects(tmp_path))
    waiting = uploads(project, HELD, 'Subjects/UNKNOWN_SUBJECT/a.zip')
    for _ in range(2):  # and stays there, with the same hold
        assert call(project, 'prepare') == 2
        assert files(project, HELD) == ['Subjects/UNKNOWN_SUBJECT/a.zip']
        issue = state(project)['issues'][f'prepare:{waiting}']
        assert issue['reason'] == issue['held_reason'] == setaside.NO_SUBJECT
        assert health.hold_category(issue) == UNNAMED
        [row] = rows(project, HELD)
        assert (row['subject_id'], row['original_folder'], row['original_name'], row['reason']) == (
            'UNKNOWN_SUBJECT', ('Uploads/' + relative).rsplit('/', 1)[0], 'a.zip', setaside.NO_SUBJECT)
    assert 'no subject folder: move it into Subjects/<ID>/ here, or name it ID_YYYYMMDD.zip' in setaside.NO_SUBJECT
    assert not list(uploads(project, 'Uploads').iterdir())


def test_emptied_folders_go_and_a_folder_with_another_file_stays(project, tmp_path):
    """Today's layout's folders go once their ZIPs move into Subjects/, and a subject folder goes once its last ZIP
    leaves; a folder holding another file stays, counted in one line with no path; Subjects/ and the folder stay."""
    zip_at(uploads(project, HELD, 'old/S001/a.zip'), objects(tmp_path, date='20260710'))
    uploads(project, HELD, 'old/notes.txt').write_text('mine')
    zip_at(uploads(project, HELD, 'gone/S002/b.zip'), objects(tmp_path, date='20260710'))
    assert call(project, 'prepare') == 2
    assert files(project, HELD) == ['Subjects/S001/a.zip', 'Subjects/S002/b.zip']
    assert not uploads(project, HELD, 'gone').exists()
    assert [p.name for p in uploads(project, HELD, 'old').iterdir()] == ['notes.txt']
    assert ('1 folder in the set-aside folders holds no ZIP but other files, so it stays: delete it by hand when not '
            'needed\n') in prepare_log(project)
    uploads(project, HELD, 'Subjects/S002/b.zip').unlink()  # deleted by the owner
    assert call(project, 'prepare') == 2
    assert not uploads(project, HELD, 'Subjects/S002').exists() and uploads(project, HELD, 'Subjects/S001').is_dir()
    assert [r['file'] for r in rows(project, HELD)] == ['Subjects/S001/a.zip']
    uploads(project, HELD, 'Subjects/S001/a.zip').unlink()
    assert call(project, 'prepare') == 0
    assert sorted(p.name for p in uploads(project, HELD).iterdir()) == ['Subjects', 'held_for_review.csv', 'old']
    assert not list(uploads(project, HELD, 'Subjects').iterdir()) and rows(project, HELD) == []


# ---- Today's layout ---------------------------------------------------------------------------------------------

def run_release(env, tmp_path, project, code):
    import subprocess
    import sys
    program = 'import sys; from mri_dicom_pipeline import runner; sys.exit(runner.main(sys.argv[1], sys.argv[2:]))'
    result = subprocess.run([sys.executable, '-c', program, 'prepare', '--project-root', str(project)], env=env,
                            cwd=tmp_path, capture_output=True, text=True, timeout=600)
    assert result.returncode == code, (result.stdout[-3000:], result.stderr[-3000:])


def not_reading_duplicates(monkeypatch):
    for module, name in ((fsutil, 'sha256'), (naming, 'zip_facts'), (prepare, 'extract_archive')):
        original = getattr(module, name)

        def guarded(path, *args, _original=original, **kwargs):
            if DUPLICATES in Path(path).parts:
                pytest.fail(f'read {path}')
            return _original(path, *args, **kwargs)
        monkeypatch.setattr(module, name, guarded)


def test_upgrade_from_0_19_0_moves_every_set_aside_zip_into_subjects(project, tmp_path, monkeypatch):
    """0.19.0 left its set-aside ZIPs at their Uploads/ paths below the three folders. The first 0.20.0 run moves each
    into Subjects/<ID>/, opening none in DUPLICATES/ and hashing none; the issues, the cached hold and the header facts
    follow; the old folders go; original_folder is the Uploads/ path the layout mirrored. The next run changes
    nothing."""
    env = old_release(tmp_path, RELEASE_0_19_0, '0.19.0')
    upload(project, 'first/S001_20260725.zip', objects(tmp_path))
    run_release(env, tmp_path, project, 0)
    uploads(project, 'Uploads/b4').mkdir()
    shutil.copy2(uploads(project, 'SubjectsSorted/S001/S001_20260725.zip'),
                 uploads(project, 'Uploads/b4/S001_20260725.zip'))  # a copy: 0.19.0 sets it aside in DUPLICATES/b4/
    upload(project, 'b1/S001_20260802.zip', objects(tmp_path, date='20260802'))  # an unlisted date: planning's hold
    upload(project, 'b2/S002/a.zip', objects(tmp_path, date='20260710'))  # an unlisted date: the naming step's hold
    upload(project, 'b5/S001_20260801.zip', objects(tmp_path))  # 7 days from its StudyDate: a worker's hold, cached
    truncate(zip_at(uploads(project, CORRUPTED, 'b3/S002/x.zip'), objects(tmp_path)))  # damaged, placed by hand
    run_release(env, tmp_path, project, 2)
    old = {HELD: ['b1/S001_20260802.zip', 'b2/S002/a.zip', 'b5/S001_20260801.zip'], CORRUPTED: ['b3/S002/x.zip'],
           DUPLICATES: ['b4/S001_20260725.zip']}
    assert {folder: files(project, folder) for folder in old} == old
    before = state(project)
    worker = uploads(project, HELD, 'b5/S001_20260801.zip')
    assert before['sources'][str(worker)]['outcome'] == 'held'
    assert sorted(k for k in before['issues'] if k.startswith('prepare:')) == sorted(
        f'prepare:{uploads(project, folder, file)}' for folder in (HELD, CORRUPTED) for file in old[folder])
    monkeypatch.setattr(fsutil, 'sha256', fail)
    monkeypatch.setattr(prepare, 'extract_archive', fail)
    not_reading_duplicates(monkeypatch)
    assert call(project, 'prepare') == 2
    new = {HELD: ['Subjects/S001/S001_20260801.zip', 'Subjects/S001/S001_20260802.zip', 'Subjects/S002/a.zip'],
           CORRUPTED: ['Subjects/S002/x.zip'], DUPLICATES: ['Subjects/S001/S001_20260725.zip']}
    assert {folder: files(project, folder) for folder in new} == new
    for folder in new:
        assert sorted(p.name for p in uploads(project, folder).iterdir()) == ['Subjects', setaside.CSV_NAMES[folder]]
    after = state(project)
    assert sorted(k for k in after['issues'] if k.startswith('prepare:')) == sorted(
        f'prepare:{uploads(project, folder, file)}' for folder in (HELD, CORRUPTED) for file in new[folder])
    moved = uploads(project, HELD, 'Subjects/S001/S001_20260801.zip')
    assert str(worker) not in after['sources'] and after['sources'][str(moved)]['outcome'] == 'held'
    assert after['issues'][f'prepare:{moved}']['reason'] == before['issues'][f'prepare:{worker}']['reason']
    assert str(uploads(project, HELD, 'Subjects/S002/a.zip')) in naming_cache(project)
    origins = {folder: [(r['file'], r['original_folder'], r['original_name']) for r in rows(project, folder)]
               for folder in new}
    assert origins == {
        HELD: [('Subjects/S001/S001_20260801.zip', 'Uploads/b5', 'S001_20260801.zip'),
               ('Subjects/S001/S001_20260802.zip', 'Uploads/b1', 'S001_20260802.zip'),
               ('Subjects/S002/a.zip', 'Uploads/b2/S002', 'a.zip')],
        CORRUPTED: [('Subjects/S002/x.zip', 'Uploads/b3/S002', 'x.zip')],
        DUPLICATES: [('Subjects/S001/S001_20260725.zip', 'Uploads/b4', 'S001_20260725.zip')]}
    [duplicate] = rows(project, DUPLICATES)
    assert duplicate['reason'] == ('a copy of prepared session S001/20260725 (set aside before 0.20.0, which did not '
                                   'record how it matched)')
    for folder in (HELD, CORRUPTED):
        assert all(r['reason'] == after['issues'][f"prepare:{uploads(project, folder, r['file'])}"]['reason']
                   for r in rows(project, folder))
    log = prepare_log(project)
    assert 'Moved 3 ZIPs waiting in HELD_FOR_REVIEW outside Subjects/ into Subjects/<ID>/\n' in log
    assert 'Moved 1 ZIP waiting in DUPLICATES outside Subjects/ into Subjects/<ID>/\n' in log
    assert 'Set-aside ZIPs listed in the folders\' CSVs: 3 in HELD_FOR_REVIEW, 1 in CORRUPTED_FILE, 1 in DUPLICATES' \
        in log
    listed = {folder: rows(project, folder) for folder in new}
    assert call(project, 'prepare') == 2
    assert {folder: files(project, folder) for folder in new} == new
    assert {folder: rows(project, folder) for folder in new} == listed  # the set-aside times too
    assert 'outside Subjects/ into' not in prepare_log(project)


@pytest.mark.parametrize('start', ['uploads', 'todays-layout'])
def test_a_run_killed_between_the_record_and_the_move_loses_no_row(project, tmp_path, start):
    if start == 'uploads':
        old = upload(project, 'b1/S001/a.zip', objects(tmp_path, date='20260710'))  # held by the naming step
    else:
        old = zip_at(uploads(project, HELD, 'b1/S001/a.zip'), objects(tmp_path, date='20260710'))
    assert run_with_crash(project, 'prepare', 'set-aside-recorded') == 137
    assert list(record(project)[HELD]) == ['Subjects/S001/a.zip'] and old.exists()  # on record, not moved
    assert call(project, 'prepare') == 2
    assert files(project, HELD) == ['Subjects/S001/a.zip'] and not old.exists()
    [row] = rows(project, HELD)
    assert (row['file'], row['original_folder'], row['original_name']) == ('Subjects/S001/a.zip', 'Uploads/b1/S001',
                                                                           'a.zip')
    assert list(record(project)[HELD]) == ['Subjects/S001/a.zip']


def test_a_run_killed_right_after_the_move_keeps_its_row(project, tmp_path):
    old = upload(project, 'b1/S001_20260801.zip', objects(tmp_path))  # 7 days off: a worker's hold
    assert run_with_crash(project, 'prepare', 'set-aside') == 137
    assert not old.exists() and files(project, HELD) == ['Subjects/S001/S001_20260801.zip']
    assert call(project, 'prepare') == 2
    [row] = rows(project, HELD)
    assert (row['original_folder'], row['original_name']) == ('Uploads/b1', 'S001_20260801.zip')
    assert row['reason'].startswith('DICOM StudyDate 20260725 is 7 days from the ZIP-name date 20260801')


# ---- Clashes ----------------------------------------------------------------------------------------------------

def test_unnamed_zips_with_one_name_for_one_subject_take_2(project, tmp_path):
    upload(project, 'b1/S001/a.zip', objects(tmp_path, date='20260710'))
    upload(project, 'b2/S001/a.zip', objects(tmp_path, date='20260711'))
    for _ in range(2):  # read again by the naming step where they wait: still held, nothing renamed
        assert call(project, 'prepare') == 2
        assert files(project, HELD) == ['Subjects/S001/a (2).zip', 'Subjects/S001/a.zip']
        assert [(r['file'], r['original_folder'], r['original_name']) for r in rows(project, HELD)] == [
            ('Subjects/S001/a (2).zip', 'Uploads/b2/S001', 'a.zip'),
            ('Subjects/S001/a.zip', 'Uploads/b1/S001', 'a.zip')]
    assert not (project / 'Reports' / naming.NAME_LOG).exists()


def test_named_zips_with_one_name_the_second_stays_with_the_clash_reason(project, tmp_path):
    first = upload(project, 'b1/S001_20260802.zip', objects(tmp_path, date='20260802'))
    second = upload(project, 'b2/S001_20260802.zip', objects(tmp_path, date='20260802'))
    assert call(project, 'prepare') == 2
    assert files(project, HELD) == ['Subjects/S001/S001_20260802.zip'] and second.exists() and not first.exists()
    assert state(project)['issues'][f'prepare:{second}']['reason'].endswith(
        '; a ZIP with this name already waits in HELD_FOR_REVIEW/Subjects/S001; compare the two and delete one')
    assert [r['original_folder'] for r in rows(project, HELD)] == ['Uploads/b1']


# ---- The owner's fixes ------------------------------------------------------------------------------------------

def test_zip_moved_by_hand_out_of_unknown_subject_is_named_and_prepared_there(project, tmp_path):
    upload(project, 'b1/a.zip', objects(tmp_path))  # StudyDate 20260725, listed for S001; no subject folder
    assert call(project, 'prepare') == 2
    waiting = uploads(project, HELD, 'Subjects/UNKNOWN_SUBJECT/a.zip')
    fixed = uploads(project, HELD, 'Subjects/S001/a.zip')
    fixed.parent.mkdir()
    waiting.rename(fixed)
    assert call(project, 'prepare') == 0
    assert uploads(project, 'SubjectsSorted/S001/S001_20260725.zip').exists() and not state(project)['issues']
    with (project / 'Reports' / naming.NAME_LOG).open(newline='', encoding='utf-8') as f:
        [row] = list(csv.DictReader(f))
    assert (row['old_path'], row['new_path']) == ('HELD_FOR_REVIEW/Subjects/S001/a.zip',
                                                  'HELD_FOR_REVIEW/Subjects/S001/S001_20260725.zip')
    assert rows(project, HELD) == [] and not list(uploads(project, HELD, 'Subjects').iterdir())


@pytest.mark.parametrize('new', ['Subjects/S001/from the scanner.zip', 'Subjects/UNKNOWN_SUBJECT/a.zip'],
                         ids=['renamed', 'moved'])
def test_note_follows_a_zip_the_owner_renamed_or_moved_within_the_folder(project, tmp_path, new):
    upload(project, 'b1/S001/a.zip', objects(tmp_path, date='20260710'))
    assert call(project, 'prepare') == 2
    write_notes(project, HELD, {'Subjects/S001/a.zip': 'asked the site for the date'})
    target = uploads(project, HELD, new)
    target.parent.mkdir(exist_ok=True)
    uploads(project, HELD, 'Subjects/S001/a.zip').rename(target)
    assert call(project, 'prepare') == 2
    [row] = rows(project, HELD)
    assert (row['file'], row['notes'], row['original_folder'], row['original_name']) == (
        new, 'asked the site for the date', 'Uploads/b1/S001', 'a.zip')
    assert list(record(project)[HELD]) == [new]


def test_zip_already_below_subjects_is_never_moved(project, tmp_path):
    """Put there by hand, in another subject's folder or deeper: it stays, and its row gives the folder it is in."""
    zip_at(uploads(project, HELD, 'Subjects/S002/S001_20260802.zip'), objects(tmp_path, date='20260802'))
    zip_at(uploads(project, HELD, 'Subjects/S001/sub/b.zip'), objects(tmp_path, date='20260710'))
    for _ in range(2):
        assert call(project, 'prepare') == 2
        assert files(project, HELD) == ['Subjects/S001/sub/b.zip', 'Subjects/S002/S001_20260802.zip']
        assert [(r['subject_id'], r['file'], r['original_folder']) for r in rows(project, HELD)] == [
            ('S001', 'Subjects/S002/S001_20260802.zip', 'HELD_FOR_REVIEW/Subjects/S002'),
            ('UNKNOWN_SUBJECT', 'Subjects/S001/sub/b.zip', 'HELD_FOR_REVIEW/Subjects/S001/sub')]


# ---- The notes --------------------------------------------------------------------------------------------------

SAVES = {'excel-utf8-bom': ('utf-8-sig', ','), 'excel-windows-1252': ('cp1252', ','),
         'excel-semicolons': ('cp1252', ';'), 'calc-utf8': ('utf-8', ',')}


@pytest.mark.parametrize('save', SAVES)
def test_notes_survive_runs_and_a_spreadsheet_save(project, tmp_path, save):
    upload(project, 'b1/S001_20260802.zip', objects(tmp_path, date='20260802'))
    upload(project, 'b1/S002/a.zip', objects(tmp_path, date='20260710'))
    assert call(project, 'prepare') == 2
    note = 'demandé au site: date à vérifier, "urgent"'
    write_notes(project, HELD, {'Subjects/S001/S001_20260802.zip': note}, *SAVES[save])
    for _ in range(2):
        assert call(project, 'prepare') == 2
        assert {r['file']: r['notes'] for r in rows(project, HELD)} == {
            'Subjects/S001/S001_20260802.zip': note, 'Subjects/S002/a.zip': ''}
        raw = csv_path(project, HELD).read_bytes()
        assert raw.startswith(codecs.BOM_UTF8) and raw.count(b'\r\n') == raw.count(b'\n')  # written as before


def test_a_note_leaves_with_its_zip(project, tmp_path):
    upload(project, 'b1/S001_20260802.zip', objects(tmp_path, date='20260802'))
    upload(project, 'b1/S001_20260803.zip', objects(tmp_path, date='20260803'))
    assert call(project, 'prepare') == 2
    write_notes(project, HELD, {'Subjects/S001/S001_20260802.zip': 'roster updated',
                                'Subjects/S001/S001_20260803.zip': 'waiting for the site'})
    add_roster_row(project, 'S001', '8/2/2026')  # releases the first
    assert call(project, 'prepare') == 2
    assert uploads(project, 'SubjectsSorted/S001/S001_20260802.zip').exists()
    assert {r['file']: r['notes'] for r in rows(project, HELD)} == {
        'Subjects/S001/S001_20260803.zip': 'waiting for the site'}
    assert list(record(project)[HELD]) == ['Subjects/S001/S001_20260803.zip']


def test_a_csv_that_cannot_be_written_is_a_warning_and_the_next_run_writes_it(project, tmp_path, monkeypatch):
    upload(project, 'b1/S001_20260802.zip', objects(tmp_path, date='20260802'))
    original = os.replace

    def replace(src, dst, *args, **kwargs):
        if Path(dst).name == setaside.CSV_NAMES[HELD]:
            raise PermissionError(13, 'open in another program (simulated)')
        return original(src, dst, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(fsutil, 'LOCKED_RETRY_SECONDS', 0)
        patch.setattr(os, 'replace', replace)
        assert call(project, 'prepare') == 2  # what the hold gives anyway
    path = csv_path(project, HELD)
    assert not path.exists() and not list(path.parent.glob('.tmp_*'))
    assert (f'WARNING Could not write {path} (PermissionError; is it open in another program?); the next run writes '
            'it\n') in prepare_log(project)
    assert last_history_row(project)['outcome'] == 'issues'
    assert files(project, HELD) == ['Subjects/S001/S001_20260802.zip']
    assert call(project, 'prepare') == 2
    assert [(r['file'], r['original_folder']) for r in rows(project, HELD)] == [
        ('Subjects/S001/S001_20260802.zip', 'Uploads/b1')]


def test_a_csv_that_cannot_be_read_is_left_as_it_is(project, tmp_path):
    upload(project, 'b1/S001_20260802.zip', objects(tmp_path, date='20260802'))
    assert call(project, 'prepare') == 2
    path = csv_path(project, HELD)
    path.write_bytes(b'subject,comment\r\nS001,mine\r\n')  # saved over with other columns
    assert call(project, 'prepare') == 2
    assert path.read_bytes() == b'subject,comment\r\nS001,mine\r\n'
    assert (f'WARNING Could not read {path} (it has no file or notes column); it is left as it is, notes included, '
            'and the next run writes it\n') in prepare_log(project)


# ---- The dry run ------------------------------------------------------------------------------------------------

def realdata_tool(name):
    path = Path(__file__).resolve().parents[1] / 'tools' / 'realdata' / f'{name}.py'
    spec = importlib.util.spec_from_file_location(f'realdata_{name}', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_dry_run_names_each_subject_folder_counts_the_move_into_subjects_and_writes_nothing(project, tmp_path,
                                                                                            capsys):
    zip_at(uploads(project, HELD, 'b0/S001/a.zip'), objects(tmp_path, date='20260710'))  # today's layout
    for batch in ('b0', 'b9'):  # two copies with one name: the second would take ' (2)' in DUPLICATES/Subjects/S002/
        zip_at(uploads(project, DUPLICATES, batch, 'S002_20260725.zip'), objects(tmp_path))
    upload(project, 'b1/S002_20260802.zip', objects(tmp_path, date='20260802'))  # a new hold
    before = listing(uploads(project))
    capsys.readouterr()
    assert call(project, 'prepare', '--dry-run') == 2
    out = capsys.readouterr().out
    assert listing(uploads(project)) == before
    assert not (project / 'Reports').exists()
    summary = out.split('DRY RUN SUMMARY', 1)[1]
    assert '\n      1  ZIPs in HELD_FOR_REVIEW outside Subjects/ would move into Subjects/<ID>/\n' in summary
    assert '\n      2  ZIPs in DUPLICATES outside Subjects/ would move into Subjects/<ID>/\n' in summary
    assert 'CORRUPTED_FILE outside' not in summary
    assert f"\n  S002  {uploads(project, 'Uploads/b1/S002_20260802.zip')}\n" in summary
    assert '\n        -> HELD_FOR_REVIEW/Subjects/S002\n' in summary
    assert '\n        stays in HELD_FOR_REVIEW\n' in summary  # it moves into Subjects/S001/ with the line above
    assert '1 -> HELD_FOR_REVIEW, 0 -> CORRUPTED_FILE, 1 stay where they are' in summary
    log = tmp_path / 'dry_run.out'
    log.write_text(out, encoding='utf-8')
    assert realdata_tool('held_zips_summary').main([str(log)]) == 0
    printed = capsys.readouterr().out
    assert ('set aside before 0.20.0, outside Subjects/: 1 in HELD_FOR_REVIEW would move into Subjects/<ID>/; 2 in '
            'DUPLICATES would move into Subjects/<ID>/') in printed
    assert 'destinations: 1 -> HELD_FOR_REVIEW, 0 -> CORRUPTED_FILE, 1 stay where they are' in printed
    assert re.search(r'\n  -> HELD_FOR_REVIEW +named ZIP: subject/date not in sessions\.csv +1\n', printed)
    assert re.search(r'\n  already in HELD_FOR_REVIEW +unnamed ZIP: StudyDate not in sessions\.csv +1\n', printed)
    assert 'S00' not in printed and 'b0' not in printed  # counts only
