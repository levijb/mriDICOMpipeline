"""Naming unnamed upload ZIPs from their subject folder and StudyDate (owner request, 2026-11-18)."""
import csv
import json
from pathlib import Path

from pydicom.uid import generate_uid
import pytest

from mri_dicom_pipeline import fsutil, naming
from support import archive_objects, call, mr_series, set_aside_path, state

# The project fixture's roster: S001 on 2026-07-25 and 2026-08-01, S002 on 2026-07-25.


def exam(tmp_path, date='20260725', time='090000', study=None):
    return mr_series(tmp_path, study=study or generate_uid(), fields={'StudyDate': date, 'StudyTime': time})[1]


def upload(project, relative, objects):
    return archive_objects(project, relative, objects)


def renames(project):
    path = project / 'Reports' / naming.NAME_LOG
    with path.open(newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def issues(project):
    return state(project)['issues']


def sorted_zip(project, name):
    return project / 'DicomUploads/SubjectsSorted' / name.split('_')[0] / name


def test_unnamed_zip_gets_its_name_from_folder_and_study_date(project, tmp_path):
    source = upload(project, '11_133_upload/S001/x7f3k.zip', exam(tmp_path))
    assert call(project, 'prepare') == 0
    assert not source.exists() and sorted_zip(project, 'S001_20260725.zip').exists()
    assert state(project)['sessions']['S001/20260725']['status'] == 'ready'
    [row] = renames(project)
    assert (row['old_path'], row['new_path']) == ('Uploads/11_133_upload/S001/x7f3k.zip',
                                                  'Uploads/11_133_upload/S001/S001_20260725.zip')
    assert (row['study_date'], row['listed_date'], row['note']) == ('20260725', '20260725', '')
    inventory = json.loads((project / 'DicomExtracted/Subjects/S001/20260725/.inventory.json').read_text())
    assert len(inventory['study_keys']) == 1


def test_study_date_near_a_listed_date_takes_the_listed_date(project, tmp_path):
    upload(project, 'batch/S001/a.zip', exam(tmp_path, date='20260727'))
    assert call(project, 'prepare') == 0
    assert sorted_zip(project, 'S001_20260725.zip').exists()
    assert '2 days from the listed date' in renames(project)[0]['note']
    assert 'date:S001/20260725' in issues(project)  # the usual nonblocking warning


def test_unlisted_study_date_is_held_until_allowed(project, tmp_path):
    source = upload(project, 'batch/S001/a.zip', exam(tmp_path, date='20260710'))
    assert call(project, 'prepare') == 2
    held = set_aside_path(project, source)
    assert held.exists() and not source.exists()
    reason = issues(project)['prepare:' + str(held)]['reason']
    assert 'not listed' in reason and '15 days' in reason
    assert call(project, 'prepare', '--allow-unlisted-dates') == 0  # named in HELD_FOR_REVIEW, then sorted
    assert sorted_zip(project, 'S001_20260710.zip').exists() and not held.exists()
    assert 'prepare:' + str(held) not in issues(project)


def test_study_date_close_to_two_listed_dates_is_held(project, tmp_path):
    source = upload(project, 'batch/S001/a.zip', exam(tmp_path, date='20260728'))
    assert call(project, 'prepare', '--date-tolerance', 4) == 2  # 3 days from 07-25 and 4 from 08-01
    held = set_aside_path(project, source)
    assert held.exists() and 'within 4 days of 2 listed dates' in issues(project)['prepare:' + str(held)]['reason']
    assert call(project, 'prepare') == 2  # neither is within the default 2 days
    assert 'not listed' in issues(project)['prepare:' + str(held)]['reason']


def test_folder_that_is_not_a_subject_is_held(project, tmp_path):
    source = upload(project, 'batch/S999/a.zip', exam(tmp_path))
    loose = upload(project, 'b.zip', exam(tmp_path))
    assert call(project, 'prepare') == 2
    source, loose = set_aside_path(project, source), set_aside_path(project, loose)
    assert source.exists() and 'not a subject ID' in issues(project)['prepare:' + str(source)]['reason']
    assert loose.exists() and 'ID_YYYYMMDD' in issues(project)['prepare:' + str(loose)]['reason']


def test_second_session_on_the_same_day_gets_the_next_suffix(project, tmp_path, capsys):
    upload(project, 'batch/S001/late.zip', exam(tmp_path, time='140000'))
    upload(project, 'batch/S001/early.zip', exam(tmp_path, time='090000'))
    assert call(project, 'prepare') == 0
    sessions = state(project)['sessions']
    assert sessions['S001/20260725']['status'] == sessions['S001/20260725_2']['status'] == 'ready'
    by_old = {r['old_path'].rsplit('/', 1)[1]: r for r in renames(project)}
    assert by_old['early.zip']['session'] == '20260725' and by_old['late.zip']['session'] == '20260725_2'
    assert 'second session' in by_old['late.zip']['note']
    assert 'second session' in capsys.readouterr().out


def test_separate_exports_of_one_exam_take_the_next_suffix_in_path_order(project, tmp_path, capsys):
    """Scans downloaded one at a time: each export is a different study with the exam's StudyTime, so the order is
    the path's. select joins them again as one sitting (0.19.0)."""
    upload(project, 'batch/S001/b_flair.zip', exam(tmp_path, time='083000'))
    upload(project, 'batch/S001/a_rest.zip', exam(tmp_path, time='083000'))
    assert call(project, 'prepare') == 0
    by_old = {r['old_path'].rsplit('/', 1)[1]: r for r in renames(project)}
    assert by_old['a_rest.zip']['session'] == '20260725' and by_old['b_flair.zip']['session'] == '20260725_2'
    assert 'second session' in by_old['b_flair.zip']['note'] and 'second session' in capsys.readouterr().out


def test_later_upload_of_a_new_study_on_a_prepared_date_gets_the_next_suffix(project, tmp_path):
    upload(project, 'batch1/S001/a.zip', exam(tmp_path))
    assert call(project, 'prepare') == 0
    upload(project, 'batch2/S001/b.zip', exam(tmp_path, time='150000'))
    assert call(project, 'prepare') == 0
    assert sorted_zip(project, 'S001_20260725_2.zip').exists()


def test_re_export_of_a_prepared_study_is_named_alike_and_found_duplicate(project, tmp_path):
    objects = exam(tmp_path)
    upload(project, 'batch1/S001/a.zip', objects)
    assert call(project, 'prepare') == 0
    again = upload(project, 'batch2/S001/b.zip', objects)
    assert call(project, 'prepare') == 0
    named = again.with_name('S001_20260725.zip')  # then set aside as a duplicate (0.8.0)
    assert set_aside_path(project, named, 'DUPLICATES').exists() and 'S001/20260725_2' not in state(project)['sessions']
    assert 'same study as session 20260725' in renames(project)[-1]['note']


# ---- one ZIP per series, all of one study (0.33.0) --------------------------------------------------------------------

def scans(tmp_path, count, study=None, slices=3, **fields):
    """count one-series exports of one exam: the archive keeps the exam's StudyInstanceUID in each."""
    study = study or generate_uid()
    return [mr_series(tmp_path, slices=slices, study=study, series_number=number, fields={
        'StudyDate': '20260725', 'StudyTime': '090000', **fields})[1] for number in range(1, count + 1)]


def sessions(project):
    """{session: SeriesNumber of its one series} of S001's prepared sessions."""
    found = {}
    for key, entry in state(project)['sessions'].items():
        assert entry['status'] == 'ready', key
        [series] = json.loads(Path(entry['extraction']['inventory']).read_text())['series']
        found[key.split('/')[1]] = series['series_number']
    return found


def notes(project):
    return {r['old_path'].rsplit('/', 1)[1]: (r['session'], r['note']) for r in renames(project)}


def test_one_series_zips_of_one_study_are_all_prepared_in_one_run(project, tmp_path, capsys):
    for name, objects in zip(('a_t1', 'b_flair', 'c_adc'), scans(tmp_path, 3)):
        upload(project, f'batch/S001/{name}.zip', objects)
    assert call(project, 'prepare') == 0
    assert sessions(project) == {'20260725': '1', '20260725_2': '2', '20260725_3': '3'} and not issues(project)
    assert notes(project) == {
        'a_t1.zip': ('20260725', ''),
        'b_flair.zip': ('20260725_2', 'another part of the exam in session 20260725: named 20260725_2 (the same study, '
                                      'no series in common)'),
        'c_adc.zip': ('20260725_3', 'another part of the exam in session 20260725: named 20260725_3 (the same study, '
                                    'no series in common)')}
    out = capsys.readouterr().out
    assert '2 as another part of an exam' in out and 'second session' not in out
    assert not [line for line in out.splitlines() if 'WARNING' in line and 'RENAMED' in line]


def test_a_series_that_arrives_later_takes_the_next_suffix(project, tmp_path):
    first = scans(tmp_path, 4)
    late = first.pop()
    for n, objects in enumerate(first):
        upload(project, f'batch1/S001/{n}.zip', objects)
    assert call(project, 'prepare') == 0
    upload(project, 'batch2/S001/0.zip', late)
    assert call(project, 'prepare') == 0
    assert sessions(project) == {'20260725': '1', '20260725_2': '2', '20260725_3': '3', '20260725_4': '4'}
    assert notes(project)['0.zip'][1].startswith('another part of the exam in session 20260725:')


def test_the_same_series_again_is_a_duplicate_of_its_own_session(project, tmp_path):
    """Named after the session that holds the series, not the exam's first: the same ZIP, and the same images packed
    again."""
    parts = scans(tmp_path, 3)
    paths = [upload(project, f'batch1/S001/{n}.zip', objects) for n, objects in enumerate(parts)]
    data = paths[1].read_bytes()
    assert call(project, 'prepare') == 0
    again = project / 'DicomUploads/Uploads/batch2/S001/again.zip'
    again.parent.mkdir(parents=True)
    again.write_bytes(data)
    assert call(project, 'prepare') == 0
    upload(project, 'batch3/S001/packed.zip', parts[2][::-1])
    assert call(project, 'prepare') == 0
    assert sorted(sessions(project)) == ['20260725', '20260725_2', '20260725_3'] and not issues(project)
    assert notes(project)['again.zip'] == ('20260725_2', 'same study as session 20260725_2')
    assert notes(project)['packed.zip'] == ('20260725_3', 'same study as session 20260725_3')
    waiting = project / 'DicomUploads/DUPLICATES/Subjects/S001'
    assert sorted(path.name for path in waiting.iterdir()) == ['S001_20260725_2.zip', 'S001_20260725_3.zip']


def test_the_same_series_twice_in_one_run_is_no_new_part(project, tmp_path):
    first, second = scans(tmp_path, 2)
    upload(project, 'batch1/S001/a.zip', first)
    upload(project, 'batch1/S001/b.zip', second)
    upload(project, 'batch2/S001/c.zip', second[::-1])
    assert call(project, 'prepare') == 0
    assert sessions(project) == {'20260725': '1', '20260725_2': '2'}
    assert (project / 'DicomUploads/DUPLICATES/Subjects/S001/S001_20260725_2.zip').exists()


@pytest.mark.parametrize('case', ['same exam', 'one series of it', 'one series more'])
def test_a_study_prepared_whole_behaves_as_before(project, tmp_path, case):
    """An export that shares a series with the prepared exam gets its name: a copy goes to DUPLICATES/, and another
    choice of its series is held as a conflict."""
    one, two, three = scans(tmp_path, 3)
    upload(project, 'batch1/S001/exam.zip', one + two)
    assert call(project, 'prepare') == 0
    objects = {'same exam': two + one, 'one series of it': two, 'one series more': one + two + three}[case]
    again = upload(project, 'batch2/S001/again.zip', objects).with_name('S001_20260725.zip')
    assert call(project, 'prepare') == (0 if case == 'same exam' else 2)
    assert list(state(project)['sessions']) == ['S001/20260725']
    assert notes(project)['again.zip'] == ('20260725', 'same study as session 20260725')
    aside = set_aside_path(project, again, 'DUPLICATES' if case == 'same exam' else 'HELD_FOR_REVIEW')
    assert aside.exists()
    if case != 'same exam':
        assert 'Different DICOM contents' in issues(project)['prepare:' + str(aside)]['reason']


def test_the_whole_exam_beside_its_series_holds_no_other_series_up(project, tmp_path):
    """The whole exam shares a series with the first ZIP and is held; the series after it are still parts."""
    parts = scans(tmp_path, 3)
    upload(project, 'batch/S001/a.zip', parts[0])
    whole = upload(project, 'batch/S001/b_exam.zip', parts[0] + parts[1] + parts[2])
    upload(project, 'batch/S001/c.zip', parts[1])
    upload(project, 'batch/S001/d.zip', parts[2])
    assert call(project, 'prepare') == 2
    assert sessions(project) == {'20260725': '1', '20260725_2': '2', '20260725_3': '3'}
    held = set_aside_path(project, whole)
    assert list(issues(project)) == ['prepare:' + str(held)]
    assert 'already exists in this folder' in issues(project)['prepare:' + str(held)]['reason']


def test_dry_run_lists_the_parts_to_check(project, tmp_path, capsys):
    paths = [upload(project, f'batch/S001/{n}.zip', objects) for n, objects in enumerate(scans(tmp_path, 3))]
    assert call(project, 'prepare', '--dry-run') == 0
    summary = capsys.readouterr().out.split('DRY RUN SUMMARY')[1]
    assert '3  unnamed ZIPs would be named and prepared' in summary and '0  HELD' in summary
    assert 'CHECK THESE NAMES (2: near dates, extra sessions, parts of an exam, re-exports)' in summary
    for n in (2, 3):
        assert f'-> S001_20260725_{n}.zip: another part of the exam in session 20260725' in summary
    assert all(path.exists() for path in paths) and not (project / 'Reports' / naming.NAME_LOG).exists()


def test_two_exams_on_one_date_each_keep_their_parts(project, tmp_path):
    """The parts of the afternoon's exam are numbered after the morning's, and each names its own exam."""
    morning, afternoon = scans(tmp_path, 2), scans(tmp_path, 2, StudyTime='150000')
    for name, objects in zip(('b', 'd', 'a', 'c'), morning + afternoon):
        upload(project, f'batch/S001/{name}.zip', objects)
    assert call(project, 'prepare') == 0
    found = notes(project)
    assert {name: session for name, (session, _) in found.items()} == {
        'b.zip': '20260725', 'd.zip': '20260725_2', 'a.zip': '20260725_3', 'c.zip': '20260725_4'}
    assert found['a.zip'][1].startswith('a second session on this date: named _3 ')
    assert found['d.zip'][1].startswith('another part of the exam in session 20260725:')
    assert found['c.zip'][1].startswith('another part of the exam in session 20260725_3:')


def test_more_than_nine_parts_are_numbered_in_order(project, tmp_path):
    parts = scans(tmp_path, 12, slices=1)
    for n, objects in enumerate(parts):
        upload(project, f'batch/S001/{n:02d}.zip', objects)
    assert call(project, 'prepare') == 0
    assert sessions(project) == {'20260725' + (f'_{n}' if n > 1 else ''): str(n) for n in range(1, 13)}
    # A ZIP that holds the series of _2 and _10 is named after _2.
    upload(project, 'later/S001/two.zip', parts[9] + parts[1])
    assert call(project, 'prepare') == 2
    assert notes(project)['two.zip'][0] == '20260725_2'


def test_with_session_only_the_part_that_gets_the_name_is_prepared(project, tmp_path):
    paths = [upload(project, f'batch/S001/{n}.zip', objects) for n, objects in enumerate(scans(tmp_path, 3))]
    assert call(project, 'prepare', '--session', 'S001/20260725_2') == 0
    assert sessions(project) == {'20260725_2': '2'}
    assert [path.exists() for path in paths] == [True, False, True]
    assert call(project, 'prepare') == 0
    assert sessions(project) == {'20260725': '1', '20260725_2': '2', '20260725_3': '3'}


def test_parts_held_by_an_earlier_release_are_prepared(project, tmp_path):
    """0.32.0 prepared an exam's first ZIP and held the others unnamed, with header facts in the cache that name no
    series; its next run gave one of them the session's name. The unnamed ones are named now, and that one once it is
    renamed (runbook, "Upgrading to 0.33.0")."""
    first, second, third, fourth = scans(tmp_path, 4)
    upload(project, 'batch/S001/a.zip', first)
    assert call(project, 'prepare') == 0
    waiting = project / 'DicomUploads/HELD_FOR_REVIEW/Subjects/S001'
    for name, objects in (('b.zip', second), ('c.zip', third), ('S001_20260725.zip', fourth)):
        upload(project, waiting / name, objects)
    stuck = waiting / 'S001_20260725.zip'
    cache = {}
    for name in ('b.zip', 'c.zip'):
        facts = naming.zip_facts(waiting / name)
        cache[str(waiting / name)] = {'dates': facts['dates'], 'studies': facts['studies'],
                                      'signature': fsutil.signature(waiting / name)}
    (project / 'Reports' / naming.CACHE).write_text(json.dumps(cache))
    assert call(project, 'prepare') == 2
    assert sessions(project) == {'20260725': '1', '20260725_2': '2', '20260725_3': '3'}
    assert list(issues(project)) == ['prepare:' + str(stuck)]
    stuck.rename(waiting / 'd.zip')
    assert call(project, 'prepare') == 0
    assert sessions(project)['20260725_4'] == '4' and not issues(project)


@pytest.mark.parametrize('unknown', ['session', 'ZIP'])
def test_unknown_series_keep_the_rule_of_the_study_alone(project, tmp_path, monkeypatch, unknown):
    first, second = scans(tmp_path, 2)
    upload(project, 'batch1/S001/a.zip', first)
    assert call(project, 'prepare') == 0
    if unknown == 'session':  # an inventory that lists none
        read = fsutil.read_json
        monkeypatch.setattr(naming.fsutil, 'read_json', lambda path: {
            k: v for k, v in read(path).items() if k != 'series' or not str(path).endswith('.inventory.json')})
    else:
        facts = naming.zip_facts
        monkeypatch.setattr(naming, 'zip_facts', lambda path, every=False: dict(facts(path, every), series=[]))
    held = upload(project, 'batch2/S001/b.zip', second).with_name('S001_20260725.zip')
    assert call(project, 'prepare') == 2
    assert set_aside_path(project, held).exists() and notes(project)['b.zip'][1] == 'same study as session 20260725'


def test_a_series_that_the_sample_of_a_long_zip_missed_is_found(project, tmp_path, monkeypatch):
    """The whole exam's ZIP is sampled (here 2 of its 10 headers); its second series is not among them. The ZIP is
    read whole before that series, exported alone, is taken for another part, and only once."""
    monkeypatch.setattr(naming, 'SAMPLE', 2)
    study = generate_uid()
    long, short, other = (mr_series(tmp_path, slices=n, study=study, series_number=k, fields={
        'StudyDate': '20260725', 'StudyTime': '090000'})[1] for k, n in enumerate((4, 1, 5), 1))
    new = scans(tmp_path, 1, study)[0]
    exam = upload(project, 'batch/S001/a_exam.zip', long + short + other)
    assert len(naming.zip_facts(exam)['series']) == 2 and len(naming.zip_facts(exam, every=True)['series']) == 3
    alone = upload(project, 'batch/S001/b_short.zip', short)
    upload(project, 'batch/S001/c_new.zip', new)
    read, whole = naming.zip_facts, []

    def counted(path, every=False):
        whole.extend([path.name] * every)
        return read(path, every)

    monkeypatch.setattr(naming, 'zip_facts', counted)
    assert call(project, 'prepare') == 2
    assert sorted(state(project)['sessions']) == ['S001/20260725', 'S001/20260725_2']
    assert set_aside_path(project, alone).exists() and notes(project)['c_new.zip'][0] == '20260725_2'
    assert whole == ['S001_20260725.zip']


def test_folders_left_empty_by_moving_zips_out_of_uploads_are_deleted(project, tmp_path):
    """Owner request 2026-11-24: once its ZIPs move to SubjectsSorted, an emptied upload folder is deleted.

    Only empty folders go, and only in top-level folders a ZIP moved out of: a folder still holding any file
    stays, as do untouched folders, hidden folders and Uploads itself. A held ZIP is set aside in
    HELD_FOR_REVIEW (owner request 2026-12-03), so its folder empties too.
    """
    uploads = project / 'DicomUploads/Uploads'
    upload(project, '11_133_upload/S001/x7f3k.zip', exam(tmp_path))
    (uploads / '11_133_upload/S001/empty/deeper').mkdir(parents=True)
    upload(project, 'batch/S001/a.zip', exam(tmp_path, date='20260801'))
    held = upload(project, 'batch/S002/c.zip', exam(tmp_path, date='20260710'))  # unlisted date
    upload(project, 'notes/S001/b.zip', exam(tmp_path, time='140000'))  # a second session on 20260725
    (uploads / 'notes/readme.txt').write_text('kept')
    (uploads / 'notes/.sync').mkdir()
    upload(project, 'S002_20260725.zip', exam(tmp_path))
    (uploads / 'untouched/empty').mkdir(parents=True)
    assert call(project, 'prepare') == 2  # the held ZIP
    for name in ('S001_20260725.zip', 'S001_20260725_2.zip', 'S001_20260801.zip', 'S002_20260725.zip'):
        assert sorted_zip(project, name).exists(), name
    assert not (uploads / '11_133_upload').exists()
    assert set_aside_path(project, held).exists() and not (uploads / 'batch').exists()
    assert (uploads / 'notes/readme.txt').exists() and (uploads / 'notes/.sync').is_dir()
    assert not (uploads / 'notes/S001').exists()
    assert (uploads / 'untouched/empty').is_dir() and uploads.is_dir()


def test_dry_run_renames_nothing(project, tmp_path, capsys):
    source = upload(project, 'batch/S001/a.zip', exam(tmp_path))
    assert call(project, 'prepare', '--dry-run') == 0
    assert source.exists() and 'WOULD RENAME' in capsys.readouterr().out
    assert not (project / 'Reports' / naming.NAME_LOG).exists()


def test_dry_run_ends_with_a_summary_of_held_zips_and_names_to_check(project, tmp_path, capsys):
    upload(project, 'S002_20260725.zip', exam(tmp_path))                     # already named
    upload(project, 'batch/S001/a.zip', exam(tmp_path))                      # exact date
    upload(project, 'batch/S001/b.zip', exam(tmp_path, date='20260731'))     # 1 day from 08-01
    held = upload(project, 'batch/S002/c.zip', exam(tmp_path, date='20260710'))
    assert call(project, 'prepare', '--dry-run') == 2
    out = capsys.readouterr().out
    assert '(plus 2 unnamed ZIPs once named)' in out
    summary = out[out.index('DRY RUN SUMMARY'):]
    assert '2  unnamed ZIPs would be named and prepared' in summary
    assert '1  named ZIPs would be prepared' in summary and '1  HELD' in summary
    assert f'S002  {held}' in summary
    assert ('StudyDate 20260710 is not listed for S002 in the reference CSV; the nearest listed date is 20260725 '
            '(15 days away)') in summary
    assert 'CHECK THESE NAMES (1:' in summary
    assert '-> S001_20260801.zip: StudyDate 20260731 is 1 day from the listed date 20260801' in summary


def test_held_zip_headers_are_read_once(project, tmp_path, monkeypatch):
    upload(project, 'batch/S001/a.zip', exam(tmp_path, date='20260710'))
    assert call(project, 'prepare') == 2
    monkeypatch.setattr(naming, 'zip_facts', lambda path: pytest.fail('headers read again for an unchanged ZIP'))
    assert call(project, 'prepare') == 2


def test_resolve_date_table():
    listed = {'20260725', '20260801'}
    assert naming.resolve_date(['20260725'], listed, False) == ('20260725', '')
    assert naming.resolve_date(['20260723'], listed, False)[0] == '20260725'  # 2 days: the default tolerance
    assert naming.resolve_date(['20260722'], listed, False)[0] is None
    assert naming.resolve_date(['20260721'], listed, False, tolerance=4)[0] == '20260725'
    assert naming.resolve_date(['20260729'], listed, False, tolerance=4)[0] is None  # 4 from 07-25 and 3 from 08-01
    assert naming.resolve_date(['20260726'], listed, False, tolerance=0)[0] is None
    assert naming.resolve_date(['20260720'], listed, True) == ('20260720', 'StudyDate not in the reference CSV '
                                                                           '(--allow-unlisted-dates)')
    assert naming.resolve_date([], listed, False)[0] is None
    assert naming.resolve_date(['20260725', '20260726'], listed, False)[0] is None
    assert naming.resolve_date(['20261340'], listed, False)[0] is None
