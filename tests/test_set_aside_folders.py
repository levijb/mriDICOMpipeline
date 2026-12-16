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

from mri_dicom_pipeline import fsutil, naming, prepare, salvage, setaside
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
    with csv_path(project, folder).open(newline='', encoding='utf-8-sig') as source:
        reader = csv.DictReader(source)
        columns, table = reader.fieldnames, list(reader)
    for row in table:
        row['notes'] = notes.get(row['file'], row['notes'])
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, delimiter=delimiter, lineterminator='\r\n')
    writer.writeheader()
    writer.writerows(table)
    csv_path(project, folder).write_bytes(buffer.getvalue().encode(encoding))


def record(project):
    return json.loads((project / 'Reports' / setaside.RECORD).read_text(encoding='utf-8'))


def assert_backup(project):
    """After each finish, the backup is the record, byte for byte."""
    reports = project / 'Reports'
    assert (reports / setaside.BACKUP).read_bytes() == (reports / setaside.RECORD).read_bytes()


def snapshot(project):
    """Every folder and the bytes of every file below DicomUploads/ (Uploads/, the set-aside folders and their CSVs)
    and Reports/.state/, the record, its backup and the naming cache."""
    found = {}
    for root in (uploads(project), project / 'Reports' / '.state'):
        for path in sorted(root.rglob('*')):
            found[path.relative_to(project).as_posix()] = path.read_bytes() if path.is_file() else 'folder'
    for name in (setaside.RECORD, setaside.BACKUP, naming.CACHE):
        path = project / 'Reports' / name
        found[name] = path.read_bytes() if path.exists() else None
    return found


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


def damaged_zip(project, tmp_path, relative, date='20260725'):
    return truncate(zip_at(uploads(project, CORRUPTED, relative), objects(tmp_path, date)))


def test_damaged_zip_report_uses_content_and_current_state(project, tmp_path, monkeypatch):
    monkeypatch.setattr(prepare, 'quiet', lambda path: True)
    upload(project, 'S001_20260725_2.zip', objects(tmp_path))
    upload(project, 'S001_20260802.zip', objects(tmp_path, '20260802'))
    assert call(project, 'prepare') == 2
    assert 'S001/20260725_2' in state(project)['sessions']
    archived = uploads(project, 'SubjectsSorted/S001/S001_20260725_2.zip')
    shutil.copy2(archived, uploads(project, 'Uploads/S001_20260725_2.zip'))
    assert call(project, 'prepare') == 2
    other_csvs = {folder: csv_path(project, folder).read_bytes() for folder in (HELD, DUPLICATES)}
    assert all(raw.decode('utf-8-sig').splitlines()[0].split(',') == setaside.COLUMNS for raw in other_csvs.values())

    truncate(upload(project, 'batch/S001_20260801.zip', objects(tmp_path)))
    damaged_zip(project, tmp_path, 'old/S001/listed.zip', '20260801')
    damaged_zip(project, tmp_path, 'Subjects/S001/unlisted.zip', '20260802')
    uploads(project, CORRUPTED, 'Subjects/S001/empty.zip').touch()
    plan_prepare = prepare.plan_prepare

    def plan_with_late_arrival(*args, **kwargs):
        result = plan_prepare(*args, **kwargs)
        # The owner can put another ZIP in the folder after the naming and planning scans.
        damaged_zip(project, tmp_path, 'Subjects/UNKNOWN_SUBJECT/unknown.zip')
        return result

    monkeypatch.setattr(prepare, 'plan_prepare', plan_with_late_arrival)
    assert call(project, 'prepare') == 2
    raw = csv_path(project, CORRUPTED).read_bytes()
    assert raw.startswith(codecs.BOM_UTF8) and raw.count(b'\r\n') == raw.count(b'\n') == 6
    assert raw.decode('utf-8-sig').splitlines()[0] == (
        'subject_id,file,original_folder,original_name,set_aside,reason,exam_date,exam_status,notes')
    actual = {row['file']: (row['exam_date'], row['exam_status']) for row in rows(project, CORRUPTED)}
    assert actual == {
        'Subjects/S001/S001_20260801.zip': ('2026-07-25', 'already prepared from another copy; delete this ZIP'),
        'Subjects/S001/listed.zip': ('2026-08-01', 'listed in sessions.csv, not prepared; download this exam again'),
        'Subjects/S001/unlisted.zip': ('2026-08-02',
                                       'not in sessions.csv; add it if it belongs, then download it again'),
        'Subjects/S001/empty.zip': ('', 'no date (empty file)'),
        'Subjects/UNKNOWN_SUBJECT/unknown.zip': ('2026-07-25', 'no subject: see the original_folder'),
    }
    assert {folder: csv_path(project, folder).read_bytes() for folder in other_csvs} == other_csvs
    assert prepare_log(project).count('Damaged ZIPs:') == 1
    assert ('Damaged ZIPs: 4 with an exam date (1 already prepared, 1 to download again, 1 not in sessions.csv, '
            '1 without a subject), 1 without one') in prepare_log(project)
    assert_backup(project)


def test_multiple_dates_use_only_unprepared_dates_for_roster_status(project, tmp_path):
    upload(project, 'S001_20260725.zip', objects(tmp_path))
    assert call(project, 'prepare') == 0
    first = objects(tmp_path)[0]
    second = objects(tmp_path, '20260802')[0]
    truncate(zip_at(uploads(project, CORRUPTED, 'Subjects/S001/two.zip'), [second, first] * 4))
    assert call(project, 'prepare') == 2
    [row] = rows(project, CORRUPTED)
    assert row['exam_date'] == '2026-07-25; 2026-08-02' and row['exam_status'].startswith('not in sessions.csv;')


def test_damaged_zip_notes_survive_excel(project, tmp_path):
    relative = 'Subjects/S001/export.zip'
    damaged_zip(project, tmp_path, relative)
    path = csv_path(project, CORRUPTED)
    with path.open('w', newline='', encoding='utf-8-sig') as output:
        writer = csv.DictWriter(output, fieldnames=setaside.COLUMNS)
        writer.writeheader()
        writer.writerow({'file': relative, 'notes': 'Old note'})
    assert call(project, 'prepare') == 2
    assert rows(project, CORRUPTED)[0]['notes'] == 'Old note'
    write_notes(project, CORRUPTED, {relative: 'Récupérer; « copie »'}, 'cp1252', ';')
    assert call(project, 'prepare') == 2
    [row] = rows(project, CORRUPTED)
    assert (row['notes'], row['exam_date']) == ('Récupérer; « copie »', '2026-07-25')


def test_damaged_zip_cache_skips_unchanged_copies(project, tmp_path, monkeypatch):
    relative = 'Subjects/S001/cached.zip'
    cached = damaged_zip(project, tmp_path, relative)
    deleted = damaged_zip(project, tmp_path, 'Subjects/S001/deleted.zip')
    actual_open, opens = io.open, []

    def count_reads(file, mode='r', *args, **kwargs):
        if isinstance(file, (str, os.PathLike)) and Path(file) in (cached, deleted) and mode == 'rb':
            opens.append(Path(file))
        return actual_open(file, mode, *args, **kwargs)

    assert call(project, 'prepare') == 2
    entry = record(project)[CORRUPTED][relative]
    assert entry['exam_dates'] == ['20260725'] and entry['dicom_files_read'] > 0 and entry['no_date'] == ''
    assert entry['dates_signature'] == fsutil.signature(cached)
    monkeypatch.setattr(io, 'open', count_reads)
    assert call(project, 'prepare') == 2
    assert not opens
    deleted.unlink()
    assert call(project, 'prepare') == 2
    assert not opens
    assert [row['file'] for row in rows(project, CORRUPTED)] == [relative]
    assert record(project)[CORRUPTED] == {relative: entry}
    assert_backup(project)

    damaged_zip(project, tmp_path, relative, '20260802')
    real_read, reads = salvage.exam_dates, []

    def read(path):
        reads.append(path)
        return real_read(path)

    monkeypatch.setattr(salvage, 'exam_dates', read)
    assert call(project, 'prepare') == 2
    assert reads == [cached]
    assert record(project)[CORRUPTED][relative]['exam_dates'] == ['20260802']
    opens.clear()
    add_roster_row(project, 'S001', '8/2/2026')
    assert call(project, 'prepare') == 2
    assert not opens and reads == [cached]
    assert rows(project, CORRUPTED)[0]['exam_status'].startswith('listed in sessions.csv,')


def test_a_record_from_0_21_0_reads_damaged_zip_once(project, tmp_path, monkeypatch):
    zip_path = damaged_zip(project, tmp_path, 'Subjects/S001/legacy.zip')
    env = old_release(tmp_path, '8e532b8', '0.21.0')
    run_release(env, tmp_path, project, 2)
    [entry] = record(project)[CORRUPTED].values()
    assert 'dates_signature' not in entry and 'exam_date' not in rows(project, CORRUPTED)[0]
    original, reads = salvage.exam_dates, []

    def read(path):
        reads.append(path)
        return original(path)

    monkeypatch.setattr(salvage, 'exam_dates', read)
    for _ in range(2):
        assert call(project, 'prepare') == 2
        assert rows(project, CORRUPTED)[0]['exam_date'] == '2026-07-25'
    assert reads == [zip_path]


def test_damaged_zip_retry_and_dry_run(project, tmp_path, monkeypatch):
    path = damaged_zip(project, tmp_path, 'Subjects/S001/try_again.zip')
    original, reads = salvage.exam_dates, []

    def read(candidate):
        reads.append(candidate)
        if len(reads) == 1:
            raise PermissionError('locked')
        return original(candidate)

    monkeypatch.setattr(salvage, 'exam_dates', read)
    before = snapshot(project)
    assert call(project, 'prepare', '--dry-run') == 2
    assert snapshot(project) == before and not reads
    assert call(project, 'prepare') == 2
    [row] = rows(project, CORRUPTED)
    assert (row['exam_date'], row['exam_status']) == ('', 'no date')
    [entry] = record(project)[CORRUPTED].values()
    assert entry['no_date'] == '' and entry['dates_signature'] is None
    assert call(project, 'prepare') == 2
    assert rows(project, CORRUPTED)[0]['exam_date'] == '2026-07-25' and reads == [path, path]


@pytest.mark.parametrize('field, value, explanation', [
    ('exam_dates', '20260725', 'a list of text values'),
    ('exam_dates', [20260725], 'a list of text values'),
    ('dicom_files_read', True, 'an integer'),
    ('no_date', [], 'text'),
    ('dates_signature', {}, 'a list'),
])
def test_bad_damaged_zip_cache_stops_prepare(project, tmp_path, capsys, monkeypatch, field, value, explanation):
    damaged_zip(project, tmp_path, 'Subjects/S001/invalid.zip')
    assert call(project, 'prepare') == 2
    current = record(project)
    [entry] = current[CORRUPTED].values()
    entry[field] = value
    fsutil.atomic_json(project / 'Reports' / setaside.RECORD, current)
    before = snapshot(project)
    capsys.readouterr()
    monkeypatch.setattr(salvage, 'exam_dates', fail)
    assert call(project, 'prepare') == 2
    assert snapshot(project) == before
    assert (f'The set-aside record Reports/{setaside.RECORD} cannot be used (the {field} of an entry in its '
            f'CORRUPTED_FILE part is not {explanation}); prepare changed nothing') in capsys.readouterr().err


@pytest.mark.parametrize('relative, waits', [('b1/a.zip', 'UNKNOWN_SUBJECT/b1/a.zip'),
                                             ('b1/S0001/a.zip', 'UNKNOWN_SUBJECT/S0001/a.zip'),
                                             ('a.zip', 'UNKNOWN_SUBJECT/a.zip')],
                         ids=['straight-in-a-batch-folder', 'mistyped-subject-folder', 'straight-in-Uploads'])
def test_unnamed_zip_without_a_listed_subject_folder_waits_in_unknown_subject(project, tmp_path, relative, waits):
    """In UNKNOWN_SUBJECT/<its folder's name>/ (0.20.0 fix-up: the name is kept, so naming reads it again), or in
    UNKNOWN_SUBJECT/ itself for a ZIP straight in Uploads/; with the hold NO_SUBJECT either way."""
    upload(project, relative, objects(tmp_path))
    waiting = uploads(project, HELD, 'Subjects', waits)
    for _ in range(2):  # and stays there, with the same hold
        assert call(project, 'prepare') == 2
        assert files(project, HELD) == ['Subjects/' + waits]
        issue = state(project)['issues'][f'prepare:{waiting}']
        assert issue['reason'] == issue['held_reason'] == setaside.NO_SUBJECT
        assert health.hold_category(issue) == UNNAMED
        [row] = rows(project, HELD)
        assert (row['subject_id'], row['original_folder'], row['original_name'], row['reason']) == (
            'UNKNOWN_SUBJECT', ('Uploads/' + relative).rsplit('/', 1)[0], 'a.zip', setaside.NO_SUBJECT)
        assert_backup(project)
    assert setaside.NO_SUBJECT.startswith('Unnamed ZIP in a folder that is not a subject ID in the reference CSV; ')
    assert ("no subject folder: if the folder it waits in is named with its subject's ID, add that subject and date to "
            "the reference CSV; otherwise move it into Subjects/<ID>/ here, or name it ID_YYYYMMDD.zip") \
        in setaside.NO_SUBJECT
    assert not list(uploads(project, 'Uploads').iterdir())


# ---- Unlisted subject folders (0.20.0 fix-up) -------------------------------------------------------------------

@pytest.mark.parametrize('start', ['uploads', 'layout-0.19.0'])
def test_unnamed_zip_in_an_unlisted_folder_keeps_its_name_and_a_roster_fix_releases_it(project, tmp_path, start):
    """S003 is not in the reference CSV. Its unnamed ZIP waits in UNKNOWN_SUBJECT/S003/, where the naming step reads
    S003 again, so once S003 and its date are listed the next prepare names and prepares it there, with no hand move,
    and the emptied S003/ and UNKNOWN_SUBJECT/ go. The same from the 0.19.0 layout, through move_into_subjects."""
    if start == 'uploads':
        upload(project, 'b/S003/x.zip', objects(tmp_path))
    else:
        zip_at(uploads(project, HELD, 'b/S003/x.zip'), objects(tmp_path))  # where 0.19.0 kept it
    assert call(project, 'prepare') == 2
    waiting = uploads(project, HELD, 'Subjects/UNKNOWN_SUBJECT/S003/x.zip')
    assert files(project, HELD) == ['Subjects/UNKNOWN_SUBJECT/S003/x.zip']
    issue = state(project)['issues'][f'prepare:{waiting}']
    assert issue['reason'] == setaside.NO_SUBJECT and health.hold_category(issue) == UNNAMED
    [row] = rows(project, HELD)
    assert (row['subject_id'], row['file'], row['original_folder'], row['original_name'], row['reason']) == (
        'UNKNOWN_SUBJECT', 'Subjects/UNKNOWN_SUBJECT/S003/x.zip', 'Uploads/b/S003', 'x.zip', setaside.NO_SUBJECT)
    assert not uploads(project, HELD, 'b').exists() and not any(uploads(project, 'Uploads').glob('*'))
    assert_backup(project)
    add_roster_row(project, 'S003', '7/25/2026')
    assert call(project, 'prepare') == 0
    assert uploads(project, 'SubjectsSorted/S003/S003_20260725.zip').exists() and not state(project)['issues']
    with (project / 'Reports' / naming.NAME_LOG).open(newline='', encoding='utf-8') as f:
        [renamed] = list(csv.DictReader(f))
    assert (renamed['old_path'], renamed['new_path']) == (
        'HELD_FOR_REVIEW/Subjects/UNKNOWN_SUBJECT/S003/x.zip',
        'HELD_FOR_REVIEW/Subjects/UNKNOWN_SUBJECT/S003/S003_20260725.zip')
    assert rows(project, HELD) == [] and not list(uploads(project, HELD, 'Subjects').iterdir())
    assert record(project)[HELD] == {}
    assert_backup(project)


def test_unlisted_folders_with_one_zip_name_each_keep_their_own_folder(project, tmp_path):
    """Two unlisted folders that each hold export.zip give two folders below UNKNOWN_SUBJECT/ and no ' (2)'; within
    one folder a second export.zip takes ' (2)'. Listing S004 releases its ZIP alone."""
    upload(project, 'b1/S003/export.zip', objects(tmp_path))
    upload(project, 'b1/S004/export.zip', objects(tmp_path))
    upload(project, 'b2/S003/export.zip', objects(tmp_path, date='20260801'))
    assert call(project, 'prepare') == 2
    waiting = ['Subjects/UNKNOWN_SUBJECT/S003/export (2).zip', 'Subjects/UNKNOWN_SUBJECT/S003/export.zip',
               'Subjects/UNKNOWN_SUBJECT/S004/export.zip']
    assert files(project, HELD) == waiting
    assert [(r['file'], r['original_folder']) for r in rows(project, HELD)] == list(zip(
        waiting, ['Uploads/b2/S003', 'Uploads/b1/S003', 'Uploads/b1/S004']))
    add_roster_row(project, 'S004', '7/25/2026')
    assert call(project, 'prepare') == 2  # S003's two still wait
    assert uploads(project, 'SubjectsSorted/S004/S004_20260725.zip').exists()
    assert files(project, HELD) == waiting[:2] and not uploads(project, HELD, 'Subjects/UNKNOWN_SUBJECT/S004').exists()


def test_zip_in_an_unlisted_folder_whose_subject_is_listed_waits_there_with_its_own_hold(project, tmp_path):
    """Once S003 is listed, a ZIP in UNKNOWN_SUBJECT/S003/ held for another reason (its StudyDate is not listed)
    stays there, as any ZIP below Subjects/ does; its row gives S003, and its reason is that hold."""
    upload(project, 'b/S003/a.zip', objects(tmp_path, date='20260710'))
    assert call(project, 'prepare') == 2
    add_roster_row(project, 'S003', '7/25/2026')
    waiting = uploads(project, HELD, 'Subjects/UNKNOWN_SUBJECT/S003/a.zip')
    for _ in range(2):
        assert call(project, 'prepare') == 2
        assert files(project, HELD) == ['Subjects/UNKNOWN_SUBJECT/S003/a.zip']
        [row] = rows(project, HELD)
        assert row['subject_id'] == 'S003' and row['original_folder'] == 'Uploads/b/S003'
        assert row['reason'].startswith('StudyDate 20260710 is not listed for S003 in the reference CSV')
        assert state(project)['issues'][f'prepare:{waiting}']['reason'] == row['reason']


def test_damaged_unnamed_zip_in_an_unlisted_folder(project, tmp_path, monkeypatch):
    """The naming step checks the folder before it opens the ZIP, so a damaged unnamed ZIP in an unlisted folder
    waits in HELD_FOR_REVIEW/Subjects/UNKNOWN_SUBJECT/S003/ with NO_SUBJECT; once S003 is listed it is read, found
    damaged, and moves to CORRUPTED_FILE/Subjects/S003/. Set aside as damaged (set_aside, as from move_into_subjects'
    layout), it would wait in CORRUPTED_FILE/Subjects/UNKNOWN_SUBJECT/S003/."""
    monkeypatch.setattr(prepare, 'QUIET_SECONDS', 0)
    truncate(upload(project, 'b/S003/a.zip', objects(tmp_path)))
    assert call(project, 'prepare') == 2
    assert files(project, HELD) == ['Subjects/UNKNOWN_SUBJECT/S003/a.zip'] and not uploads(project, CORRUPTED).exists()
    assert [r['reason'] for r in rows(project, HELD)] == [setaside.NO_SUBJECT]
    add_roster_row(project, 'S003', '7/25/2026')
    assert call(project, 'prepare') == 2
    assert files(project, CORRUPTED) == ['Subjects/S003/a.zip'] and files(project, HELD) == []
    [row] = rows(project, CORRUPTED)
    assert (row['subject_id'], row['original_folder']) == ('S003', 'Uploads/b/S003')
    assert row['reason'].startswith('Cut short or damaged ZIP (')
    other = truncate(upload(project, 'b/S004/a.zip', objects(tmp_path)))
    cfg = SimpleNamespace(uploads=uploads(project), reports=project / 'Reports', project_root=project, dry_run=False)
    # Unchanged for an hour. QUIET_SECONDS = 0 is not enough for a file written a moment ago: on Windows, Python 3.11's
    # coarse time.time() can read a few milliseconds before the file's modification time.
    monkeypatch.setattr(prepare, 'quiet', lambda path: True)
    path, reason, where = prepare.set_aside(other, prepare.ZipDamaged('BadZipFile'), cfg, fsutil.signature(other),
                                            ids=frozenset({'S001', 'S002', 'S003'}))
    assert path == uploads(project, CORRUPTED, 'Subjects/UNKNOWN_SUBJECT/S004/a.zip') and path.exists()
    assert where == '-> CORRUPTED_FILE/Subjects/UNKNOWN_SUBJECT' and reason.startswith('Cut short or damaged ZIP (')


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
    waiting = uploads(project, HELD, 'Subjects/UNKNOWN_SUBJECT/b1/a.zip')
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


def test_a_zip_replaced_where_it_waits_keeps_its_note_and_origin(project, tmp_path):
    """A note belongs to the ZIP's place in the folder: a fresh export put at a waiting ZIP's path keeps its row's
    note, original_folder (for a ZIP in UNKNOWN_SUBJECT/, the record of its subject) and set_aside time."""
    upload(project, 'b/S003/a.zip', objects(tmp_path))
    assert call(project, 'prepare') == 2
    write_notes(project, HELD, {'Subjects/UNKNOWN_SUBJECT/S003/a.zip': 'site re-exporting'})
    [before] = rows(project, HELD)
    waiting = uploads(project, HELD, 'Subjects/UNKNOWN_SUBJECT/S003/a.zip')
    old = fsutil.signature(waiting)
    waiting.unlink()
    zip_at(waiting, objects(tmp_path, date='20260801'))
    assert fsutil.signature(waiting) != old
    assert call(project, 'prepare') == 2
    assert rows(project, HELD) == [before]
    assert before['notes'] == 'site re-exporting' and before['original_folder'] == 'Uploads/b/S003'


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


def saving_while_written(project, patch, notes):
    """Patch read_notes so that, after each of its next len(notes) reads of held_for_review.csv, a spreadsheet saves
    the CSV with the next note: a save that lands between the read and the replace. Returns the bytes of each save."""
    original, pending, saved = setaside.read_notes, list(notes), []

    def read_notes(path):
        found = original(path)
        if Path(path).name == setaside.CSV_NAMES[HELD] and pending:
            write_notes(project, HELD, {'Subjects/S001/S001_20260802.zip': pending.pop(0)})
            saved.append(Path(path).read_bytes())
        return found
    patch.setattr(setaside, 'read_notes', read_notes)
    return saved


def test_a_note_saved_while_the_csv_is_written_is_kept(project, tmp_path, monkeypatch):
    upload(project, 'b1/S001_20260802.zip', objects(tmp_path, date='20260802'))
    assert call(project, 'prepare') == 2
    with monkeypatch.context() as patch:
        saved = saving_while_written(project, patch, ['saved meanwhile'])
        assert call(project, 'prepare') == 2
    assert len(saved) == 1 and [r['notes'] for r in rows(project, HELD)] == ['saved meanwhile']
    log = prepare_log(project)
    assert 'Could not write' not in log and "Set-aside ZIPs listed in the folders' CSVs: 1 in HELD_FOR_REVIEW" in log


def test_a_csv_saved_twice_while_it_is_written_is_left_as_saved(project, tmp_path, monkeypatch):
    upload(project, 'b1/S001_20260802.zip', objects(tmp_path, date='20260802'))
    assert call(project, 'prepare') == 2
    before = record(project)
    with monkeypatch.context() as patch:
        saved = saving_while_written(project, patch, ['first save', 'second save'])
        assert call(project, 'prepare') == 2
    path = csv_path(project, HELD)
    assert len(saved) == 2 and path.read_bytes() == saved[1] and not list(path.parent.glob('.tmp_*'))
    log = prepare_log(project)
    assert (f'WARNING Could not write {path} (it was saved twice while this run wrote it; is it open in another '
            'program?); it is left as saved, notes included, and the next run writes it\n') in log
    assert 'Set-aside ZIPs listed' not in log and record(project) == before  # its record entries as they were
    assert last_history_row(project)['outcome'] == 'issues'
    assert call(project, 'prepare') == 2
    assert [r['notes'] for r in rows(project, HELD)] == ['second save']
    assert "Set-aside ZIPs listed in the folders' CSVs: 1 in HELD_FOR_REVIEW" in prepare_log(project)


def test_a_csv_that_cannot_be_read_is_left_as_it_is(project, tmp_path):
    upload(project, 'b1/S001_20260802.zip', objects(tmp_path, date='20260802'))
    assert call(project, 'prepare') == 2
    path = csv_path(project, HELD)
    path.write_bytes(b'subject,comment\r\nS001,mine\r\n')  # saved over with other columns
    assert call(project, 'prepare') == 2
    assert path.read_bytes() == b'subject,comment\r\nS001,mine\r\n'
    assert (f'WARNING Could not read {path} (it has no file or notes column); it is left as it is, notes included, '
            'and the next run writes it\n') in prepare_log(project)


# ---- The record (0.20.0 fix-up) ---------------------------------------------------------------------------------

BAD_RECORDS = {
    'truncated': (lambda raw: raw[:len(raw) // 2], 'it is not valid JSON; it may be cut short'),
    'not-json': (lambda raw: b'S001 private text\n', 'it is not valid JSON; it may be cut short'),
    'not-utf8': (lambda raw: b'{"S001": "\xff\xfe"}', 'it is not UTF-8 text'),
    'wrong-shape': (lambda raw: json.dumps({HELD: [{'file': 'Subjects/S001/a.zip'}]}).encode(),
                    'its HELD_FOR_REVIEW part is not a JSON object'),
    'entry-not-an-object': (lambda raw: json.dumps({HELD: {'Subjects/S001/a.zip': 'S001'}}).encode(),
                            'an entry in its HELD_FOR_REVIEW part is not a JSON object'),
    'field-not-text': (lambda raw: json.dumps({HELD: {'Subjects/S001/a.zip': {'original_folder': 7}}}).encode(),
                       'the original_folder of an entry in its HELD_FOR_REVIEW part is not text'),
    'path-outside-the-folder': (lambda raw: json.dumps({HELD: {'../Uploads/S001/a.zip': {}}}).encode(),
                                'an entry in its HELD_FOR_REVIEW part names no path below HELD_FOR_REVIEW'),
    'read-error': (None, 'it could not be read: PermissionError'),
}


def with_waiting_zips(project, tmp_path):
    """Two ZIPs set aside by a finished run (one in UNKNOWN_SUBJECT/S003/), and a new upload a run would move."""
    upload(project, 'b1/S001_20260802.zip', objects(tmp_path, date='20260802'))
    upload(project, 'b2/S003/a.zip', objects(tmp_path))
    assert call(project, 'prepare') == 2
    upload(project, 'b3/S001_20260803.zip', objects(tmp_path, date='20260803'))


@pytest.mark.parametrize('dry_run', [False, True], ids=['run', 'dry-run'])
@pytest.mark.parametrize('bad', BAD_RECORDS)
def test_a_record_that_cannot_be_used_stops_prepare_and_changes_nothing(project, tmp_path, monkeypatch, capsys, bad,
                                                                          dry_run):
    with_waiting_zips(project, tmp_path)
    path = project / 'Reports' / setaside.RECORD
    damage, why = BAD_RECORDS[bad]
    if damage:
        path.write_bytes(damage(path.read_bytes()))
    before = snapshot(project)
    capsys.readouterr()
    with monkeypatch.context() as patch:
        if bad == 'read-error':
            original = Path.read_bytes

            def read_bytes(self):
                if self.name == setaside.RECORD:
                    raise PermissionError(13, 'Permission denied (simulated)')
                return original(self)
            patch.setattr(Path, 'read_bytes', read_bytes)
            patch.setattr(fsutil, 'LOCKED_RETRY_SECONDS', 0)
        assert call(project, 'prepare', *(['--dry-run'] if dry_run else [])) == 2
    out, err = capsys.readouterr()
    assert snapshot(project) == before
    [line] = err.splitlines()
    assert line == (f'ERROR: The set-aside record Reports/.set_aside_record.json cannot be used ({why}); prepare '
                    'changed nothing. To go on, copy Reports/.set_aside_record.json.bak over it, or, to start a new '
                    'record, delete it (a new record gives every waiting ZIP the folder it waits in now as its '
                    'original_folder)')
    assert 'S001' not in line and 'private' not in line and 'Traceback' not in out + err
    [logged] = [entry for entry in out.splitlines() if ' ERROR ' in entry]
    assert logged.endswith(' ERROR RUN ABORTED: ' + line[len('ERROR: '):])
    assert 'DRY RUN SUMMARY' not in out and 'Plan:' not in out


def test_the_backup_brings_the_record_back(project, tmp_path):
    with_waiting_zips(project, tmp_path)
    assert call(project, 'prepare') == 2  # the new upload set aside too
    assert_backup(project)
    listed = rows(project, HELD)
    assert [r['original_folder'] for r in listed] == ['Uploads/b1', 'Uploads/b3', 'Uploads/b2/S003']
    reports = project / 'Reports'
    (reports / setaside.RECORD).write_bytes((reports / setaside.RECORD).read_bytes()[:20])  # cut short
    assert call(project, 'prepare') == 2
    assert rows(project, HELD) == listed  # the CSV is not touched either
    shutil.copyfile(reports / setaside.BACKUP, reports / setaside.RECORD)
    assert call(project, 'prepare') == 2
    assert rows(project, HELD) == listed  # original_folder and set_aside too
    assert_backup(project)


def test_a_missing_record_is_a_new_one_and_without_a_backup_the_message_says_so(project, tmp_path, capsys):
    upload(project, 'b0/S001_20260725.zip', objects(tmp_path))  # a fresh project that sets nothing aside
    assert call(project, 'prepare') == 0
    reports = project / 'Reports'
    assert not (reports / setaside.RECORD).exists() and not (reports / setaside.BACKUP).exists()
    upload(project, 'b2/S003/a.zip', objects(tmp_path))
    assert call(project, 'prepare') == 2
    assert_backup(project)
    (reports / setaside.BACKUP).unlink()
    (reports / setaside.RECORD).write_text('[]')
    capsys.readouterr()
    assert call(project, 'prepare') == 2
    assert ('cannot be used (it is not a JSON object); prepare changed nothing. To go on, there is no '
            'Reports/.set_aside_record.json.bak: to start a new record, delete it (a new record gives every waiting '
            'ZIP the folder it waits in now as its original_folder)\n') in capsys.readouterr().err
    (reports / setaside.RECORD).unlink()  # a ZIP already below Subjects/ and no record: as before the fix-up
    assert call(project, 'prepare') == 2
    [row] = rows(project, HELD)
    assert (row['subject_id'], row['file'], row['original_folder'], row['reason']) == (
        'UNKNOWN_SUBJECT', 'Subjects/UNKNOWN_SUBJECT/S003/a.zip', 'HELD_FOR_REVIEW/Subjects/UNKNOWN_SUBJECT/S003',
        setaside.NO_SUBJECT)
    assert_backup(project)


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


def test_dry_run_of_unlisted_folders_keeps_its_destinations_and_reserves_names_in_their_folders(project, tmp_path,
                                                                                                capsys, monkeypatch):
    """The dry run's destination stays '-> HELD_FOR_REVIEW/Subjects/UNKNOWN_SUBJECT' for a ZIP bound for a folder
    below it; it reserves each name in that folder, so export.zip from two unlisted folders takes no ' (2)'; it moves
    nothing, and held_zips_summary.py counts as before."""
    upload(project, 'b/S003/export.zip', objects(tmp_path))
    upload(project, 'b/S004/export.zip', objects(tmp_path))
    upload(project, 'export.zip', objects(tmp_path))  # straight in Uploads/
    zip_at(uploads(project, HELD, 'old/S005/export.zip'), objects(tmp_path))  # the 0.19.0 layout
    original, asked = setaside.free_name, []

    def free_name(folder, name, keep, reserved=None):
        found = original(folder, name, keep, reserved)
        asked.append((Path(folder).relative_to(uploads(project)).as_posix(), found))
        return found
    monkeypatch.setattr(setaside, 'free_name', free_name)
    before = listing(uploads(project))
    capsys.readouterr()
    assert call(project, 'prepare', '--dry-run') == 2
    out = capsys.readouterr().out
    assert listing(uploads(project)) == before and not (project / 'Reports').exists()
    assert sorted(asked) == [(f'HELD_FOR_REVIEW/Subjects/UNKNOWN_SUBJECT{below}', 'export.zip')
                             for below in ('', '/S003', '/S004', '/S005')]
    summary = out.split('DRY RUN SUMMARY', 1)[1]
    assert summary.count('\n        -> HELD_FOR_REVIEW/Subjects/UNKNOWN_SUBJECT\n') == 3
    assert summary.count(f'\n        {setaside.NO_SUBJECT}\n') == 3
    assert '\n      1  ZIPs in HELD_FOR_REVIEW outside Subjects/ would move into Subjects/<ID>/\n' in summary
    assert '3 -> HELD_FOR_REVIEW, 0 -> CORRUPTED_FILE, 1 stay where they are' in summary
    log = tmp_path / 'dry_run.out'
    log.write_text(out, encoding='utf-8')
    assert realdata_tool('held_zips_summary').main([str(log)]) == 0
    printed = capsys.readouterr().out
    assert re.search(r'\n  -> HELD_FOR_REVIEW +unnamed ZIP: folder not a subject ID +3\n', printed)
    assert re.search(r'\n  already in HELD_FOR_REVIEW +unnamed ZIP: folder not a subject ID +1\n', printed)
    assert 'set aside before 0.20.0, outside Subjects/: 1 in HELD_FOR_REVIEW would move into Subjects/<ID>/' in printed
    assert 'S00' not in printed and 'export' not in printed and 'UNKNOWN_SUBJECT' not in printed  # counts only
