"""The output root agrees with the current selection (0.21.0, rules revision 8).

Visit folders that are not in the current selection are listed in not_current.csv and stay where they are; select
honours the holds prepare and convert left; the overrides file refuses a candidate that is chosen and excluded, and a
decision remembers the candidates the reviewer saw; --audit hashes before it reuses or adopts a folder; a session's
times are on one clock across midnight, one sitting needs one scanner, and summarize counts the sitting keys found
under more than one subject. The project fixture's roster: S001 on 2026-07-25 and 2026-08-01, S002 on 2026-07-25.
"""
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil

import pytest

from mri_dicom_pipeline import receipts, reports, runner
from mri_dicom_pipeline.selection import command as selection, metadata as selection_metadata
from mri_dicom_pipeline.state import State
from support import archive_objects, call, set_aside_path, state
from test_selection import (FLAIR, LOCALIZER, STUDY, T1, convert_sessions, digest, exam_export, old_release,
                            read_records, roles, rows, run_release, select, write_profile)

KEY = ('S001', '20260725')
NIGHT = {'StudyDate': '20260725', 'StudyTime': '235500'}  # 86,100 s after midnight
LATER = {'StudyDate': '20260801', 'StudyTime': '083000'}
RELEASE_0_20_0 = 'd9f2518'  # main after PR #28, merged with a merge commit
HEADER = 'subject_id,session,reason,detail'


@pytest.fixture(autouse=True)
def realistic_converter(monkeypatch):
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')


def small(tmp_path, when=STUDY, **fields):
    """An export of a small exam: a localizer and a 3D T1, with these fields on both."""
    return exam_export(tmp_path, [(2, '3-pl Localizer', '100000', dict(LOCALIZER, **fields)),
                                  (3, 'SAG 3D T1 BRAVO', '100500', dict(T1, **fields))], when)


def add_roster_row(project, sid, date):
    with (project / 'sessions.csv').open('a', newline='') as f:
        csv.writer(f).writerow([sid, date])


def subject_list(tmp_path, name, *subjects):
    path = tmp_path / name
    path.write_text('subject_id\n' + ''.join(f'{s}\n' for s in subjects))
    return path


def forget(project, key):
    """Take a session out of the pipeline state, as a state rebuild that no longer finds its ZIP does."""
    found = State(project / 'Reports')
    del found.data['sessions'][key]
    found.flush()


def end_line(log):
    return next(line for line in log.splitlines() if ' END outcome=' in line)


def flip_a_byte(path):
    """Change one byte in the middle of a file, keeping its size and modification time."""
    info, data = path.stat(), bytearray(path.read_bytes())
    data[len(data) // 2] ^= 0xFF
    path.write_bytes(bytes(data))
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
    return path


def summarize_output(project, root, capsys):
    capsys.readouterr()
    assert runner.main('summarize', ['--project-root', str(project), '--output-root', str(root), '--no-plots']) == 0
    return capsys.readouterr().out


def words(text):
    return ' '.join(text.split())


# ---- visit folders not in the current selection ----------------------------------------------------------------

def test_folders_not_in_the_current_selection_are_listed_and_stay(project, tmp_path, converter, capsys):
    """A subject left out of --subjects, a visit held by a replacement upload, a session gone from the state and a
    scanner-excluded visit are each listed with their reason, and every one of their folders stays byte for byte. A
    current visit, files and hidden folders people added, and a folder that is no visit are not listed. A second run
    lists the same rows; a --session run and a dry run write none; summarize --output-root gives the count."""
    for subject in ('S003', 'S004'):
        add_roster_row(project, subject, '7/25/2026')
    convert_sessions(project, tmp_path, converter, {
        'S001_20260725.zip': small(tmp_path), 'S001_20260801.zip': small(tmp_path, LATER),
        'S002_20260725.zip': small(tmp_path), 'S003_20260725.zip': small(tmp_path, MagneticFieldStrength=1.5),
        'S004_20260725.zip': small(tmp_path)})
    everyone = subject_list(tmp_path, 'everyone.csv', 'S001', 'S002', 'S003', 'S004')
    assert select(project, tmp_path, '--publish', '--subjects', everyone) == 0
    out = project / 'Selected'
    assert (out / selection.NOT_CURRENT).read_text(encoding='utf-8').splitlines() == [HEADER]
    archive_objects(project, 'again/S001_20260801.zip', small(tmp_path, LATER))  # other contents: held
    assert call(project, 'prepare') == 2
    forget(project, 'S004/20260725')
    (out / 'notes.txt').write_text('mine')
    (out / 'Subjects/notes.txt').write_text('mine')
    (out / 'Subjects/S001/.mine').mkdir()
    (out / 'Subjects/S001/drafts').mkdir()
    (out / 'Subjects/.hidden/20260725').mkdir(parents=True)
    stale = ('S001/20260801', 'S002/20260725', 'S003/20260725', 'S004/20260725')
    before = {visit: digest(out / 'Subjects' / visit) for visit in stale}
    args = ('--publish', '--subjects', subject_list(tmp_path, 'some.csv', 'S001', 'S003', 'S004'),
            '--field-strength', '3')
    capsys.readouterr()
    assert select(project, tmp_path, *args) == 2  # the held session is an open issue; the list is none
    log = capsys.readouterr().out
    expected = [{'subject_id': 'S001', 'session': '20260801', 'reason': 'not_ready', 'detail': 'held by prepare'},
                {'subject_id': 'S002', 'session': '20260725', 'reason': 'subject_not_listed', 'detail': ''},
                {'subject_id': 'S003', 'session': '20260725', 'reason': 'excluded', 'detail': 'field_strength'},
                {'subject_id': 'S004', 'session': '20260725', 'reason': 'not_in_state', 'detail': ''}]
    assert rows(out / selection.NOT_CURRENT) == expected
    assert end_line(log).endswith(' refused=0 not_current=4')
    assert '4 visit folders in the output root are not in the current selection, listed in' in log
    assert {visit: digest(out / 'Subjects' / visit) for visit in stale} == before
    assert roles(project)[(*KEY, 'T1')]['outcome'] == 'selected' and (out / 'Subjects/S001/20260725/T1').is_dir()
    first = (out / selection.NOT_CURRENT).read_bytes()
    record = json.loads((out / selection.RUN_RECORD).read_text())
    assert record['not_current'] == {'file': selection.NOT_CURRENT, 'rows': 4,
                                     'sha256': hashlib.sha256(first).hexdigest()}
    assert select(project, tmp_path, *args) == 2
    assert (out / selection.NOT_CURRENT).read_bytes() == first
    assert {visit: digest(out / 'Subjects' / visit) for visit in stale} == before
    text = summarize_output(project, out, capsys)
    assert 'not current 4 session folders in not_current.csv: these folders are not in the current selection, and ' \
           'analyses should use selection.csv' in words(text)
    assert 'WARNING: not_current.csv' not in text
    capsys.readouterr()
    assert select(project, tmp_path, '--publish', '--session', '/'.join(KEY)) == 0
    log = capsys.readouterr().out
    assert 'not_current.csv not written: a --session run sees only part of the output root' in log
    assert end_line(log).endswith(' not_current=not_checked')
    assert (out / selection.NOT_CURRENT).read_bytes() == first
    assert 'WARNING: not_current.csv was not written by the select run that wrote selection.csv' in \
        summarize_output(project, out, capsys)
    whole = digest(out)
    capsys.readouterr()
    assert select(project, tmp_path, *args, '--dry-run') == 2
    log = capsys.readouterr().out
    assert '4 visit folders in the output root are not in the current selection, would be listed in' in log
    assert end_line(log).endswith(' not_current=4') and digest(out) == whole


def test_a_subject_left_out_of_a_bids_root_is_listed_with_no_issue(project, tmp_path, converter, capsys):
    """sub-<ID>/ses-<visit>/ in a BIDS root; the exit code stays 0, and the BIDS index files are left as they are."""
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': small(tmp_path),
                                                    'S002_20260725.zip': small(tmp_path)})
    assert select(project, tmp_path, '--bids', '--publish') == 0
    root = project / 'BIDS'
    left = digest(root / 'sub-S002')
    capsys.readouterr()
    one = subject_list(tmp_path, 'one.csv', 'S001')
    assert select(project, tmp_path, '--bids', '--publish', '--subjects', one) == 0
    assert end_line(capsys.readouterr().out).endswith(' not_current=1')
    assert rows(root / selection.NOT_CURRENT) == [
        {'subject_id': 'S002', 'session': '20260725', 'reason': 'subject_not_listed', 'detail': ''}]
    assert digest(root / 'sub-S002') == left and 'sub-S002' in (root / 'participants.tsv').read_text()


# ---- select honours open holds ---------------------------------------------------------------------------------

def test_held_sessions_are_not_ready_until_the_hold_is_resolved(project, tmp_path, converter):
    """A converted session whose replacement upload is held, and one whose subject left the reference CSV, are
    source_not_ready with their reasons, in a full and a --session run; their folders stay, listed as not_ready. Once
    the holds are resolved and convert has run, both are current again."""
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': small(tmp_path),
                                                    'S002_20260725.zip': small(tmp_path)})
    assert select(project, tmp_path, '--publish') == 0
    out = project / 'Selected'
    published = digest(out / 'Subjects')
    held = archive_objects(project, 'again/S001_20260725.zip', small(tmp_path))
    assert call(project, 'prepare') == 2
    roster = project / 'sessions.csv'
    original = roster.read_bytes()
    roster.write_bytes(b''.join(line for line in original.splitlines(True) if not line.startswith(b'S002')))
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 2
    assert state(project)['issues']['convert:S002/20260725']['reason'] == 'Subject/date absent from current reference'
    reasons = {'S001': 'held by prepare', 'S002': 'held by convert: Subject/date absent from current reference'}
    for extra in ((), ('--session', 'S001/20260725', '--session', 'S002/20260725')):
        assert select(project, tmp_path, '--publish', *extra) == 2
        decided = roles(project)
        assert {s: (decided[(s, '20260725', 'T1')]['outcome'], decided[(s, '20260725', 'T1')]['reasons'])
                for s in reasons} == {s: ('source_not_ready', reason) for s, reason in reasons.items()}
    assert digest(out / 'Subjects') == published
    assert rows(out / selection.NOT_CURRENT) == [{'subject_id': s, 'session': '20260725', 'reason': 'not_ready',
                                                  'detail': reason} for s, reason in reasons.items()]
    set_aside_path(project, held).unlink()
    roster.write_bytes(original)
    assert call(project, 'prepare') == 2  # its issue clears; convert's own holds stay until convert runs
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0 and not state(project)['issues']
    assert select(project, tmp_path, '--publish') == 0
    assert {roles(project)[(s, '20260725', 'T1')]['outcome'] for s in reasons} == {'selected'}
    assert rows(out / selection.NOT_CURRENT) == [] and digest(out / 'Subjects') == published


def test_a_nonblocking_prepare_issue_keeps_the_session_ready(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': small(tmp_path)})
    found = State(project / 'Reports')
    found.checkpoint({'issues': [reports.problem('date:S001/20260725', 'prepare', *KEY, 'a date note')]})
    found.flush()
    assert select(project, tmp_path, '--publish') == 0
    assert roles(project)[(*KEY, 'T1')]['outcome'] == 'selected'


# ---- the overrides file ----------------------------------------------------------------------------------------

@pytest.mark.parametrize('first, then, words_', [
    ('choose', 'exclude', 'it excludes the candidate that row 2 chooses'),
    ('exclude', 'choose', 'it chooses the candidate that row 2 excludes')])
def test_a_candidate_chosen_and_excluded_is_refused(project, tmp_path, capsys, first, then, words_):
    (project / 'selection_overrides.csv').write_text(
        'subject_id,session,role,action,candidate_id\n'
        f'S001,20260725,T1,{first},abcdefabcdef\nS001,20260725,T1,{then},abcdefabcdef\n')
    assert select(project, tmp_path, '--publish') == 2
    assert f'row 3: {words_}' in capsys.readouterr().err
    assert not (project / 'Selected/selection.csv').exists() and not (project / 'Selected/Subjects').exists()


@pytest.mark.parametrize('action, seen', [('none', True), ('choose', True), ('none', False)])
def test_a_download_after_the_review_reopens_a_none(project, tmp_path, converter, action, seen):
    """A reviewer decided the visit's T1 with one candidate on the sheet. A single-scan download then adds a second
    T1 to the visit (its own session, _2): a none with seen_candidates goes to review as override_stale, a choose keeps
    its candidate with new_candidates_since_review, and a row with an empty seen_candidates acts as in 0.20.0."""
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': small(tmp_path)})
    assert select(project, tmp_path) == 0
    shown = roles(project)[(*KEY, 'T1')]['candidate_id']
    chosen = shown if action == 'choose' else ''
    (project / 'selection_overrides.csv').write_text(
        'subject_id,session,role,action,candidate_id,note,seen_candidates\n'
        f'S001,20260725,T1,{action},{chosen},,{shown if seen else ""}\n')
    assert select(project, tmp_path) == 0
    assert roles(project)[(*KEY, 'T1')]['decided_by'] == 'override'
    convert_sessions(project, tmp_path, converter, {'S001_20260725_2.zip': exam_export(
        tmp_path, [(3, 'SAG 3D T1 BRAVO', '140500', T1)], dict(STUDY, StudyTime='140000'))})
    stale = action == 'none' and seen
    assert select(project, tmp_path) == (2 if stale else 0)
    t1 = roles(project)[(*KEY, 'T1')]
    if stale:
        assert (t1['outcome'], t1['reasons'], t1['decided_by']) == ('review_required', 'override_stale', '')
    elif action == 'choose':
        assert (t1['outcome'], t1['decided_by'], t1['candidate_id']) == ('selected', 'override', shown)
        assert 'new_candidates_since_review' in t1['warnings'].split(';')
    else:
        assert (t1['outcome'], t1['decided_by']) == ('no_eligible_candidate', 'override')


# ---- --audit ---------------------------------------------------------------------------------------------------

def test_select_audit_republishes_a_visit_whose_published_file_changed_in_place(project, tmp_path, converter, capsys):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': small(tmp_path),
                                                    'S002_20260725.zip': small(tmp_path)})
    assert select(project, tmp_path, '--publish') == 0
    out = project / 'Selected/Subjects'
    receipt = {s: receipts.receipt_id(out / s / '20260725') for s in ('S001', 'S002')}
    [published] = (out / 'S001/20260725/T1').glob('*.nii.gz')
    flip_a_byte(published)
    capsys.readouterr()
    assert select(project, tmp_path, '--publish') == 0
    assert 'published=0 unchanged=2 ' in capsys.readouterr().out  # sizes only: the change is not seen
    assert receipts.receipt_id(out / 'S001/20260725') == receipt['S001']
    assert select(project, tmp_path, '--publish', '--audit') == 0
    assert 'published=1 unchanged=1 ' in capsys.readouterr().out
    [volume] = [v for v in rows(project / 'Selected/selection_volumes.csv')
                if v['subject_id'] == 'S001' and v['fate'] == 'selected' and v['role'] == 'T1']
    assert published.read_bytes() == (project / 'Niftis' / volume['source']).read_bytes()
    assert receipts.receipt_id(out / 'S001/20260725') != receipt['S001']
    assert receipts.receipt_id(out / 'S002/20260725') == receipt['S002']


def test_convert_audit_adopts_no_damaged_conversion_after_a_state_rebuild(project, tmp_path, converter):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': small(tmp_path)})
    folder = project / 'Niftis/Subjects/S001/20260725'
    before = receipts.receipt_id(folder)
    volume = next(folder.rglob('*.nii.gz'))
    intact = volume.read_bytes()
    flip_a_byte(volume)
    digest_of = state(project)['sessions']['S001/20260725']['content_sha256']
    assert receipts.adoptable(folder, 'convert', digest_of) and not receipts.adoptable(folder, 'convert', digest_of,
                                                                                         audit=True)
    shutil.rmtree(project / 'Reports/.state')
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', converter, '--audit') == 2
    issue = state(project)['issues']['output:S001/20260725']
    assert issue['reason'] == 'Unreferenced output folder that does not match the prepared session; it was not replaced'
    assert not state(project)['sessions']['S001/20260725'].get('conversion')
    info = volume.stat()
    volume.write_bytes(intact)
    os.utime(volume, ns=(info.st_atime_ns, info.st_mtime_ns))
    assert call(project, 'convert', '--dcm2niix-bin', converter, '--audit') == 0
    assert state(project)['sessions']['S001/20260725']['conversion']['status'] == 'converted'
    assert receipts.receipt_id(folder) == before and not state(project)['issues']


# ---- the session clock -----------------------------------------------------------------------------------------

def midnight_export(tmp_path, *scans):
    """One export of an exam that started at 23:55 and crossed midnight."""
    return exam_export(tmp_path, scans, NIGHT)


def test_a_session_across_midnight_is_on_one_clock(tmp_path):
    """Series at 23:57 and 00:03 are 0 s and 360 s from the first; the offset from the StudyTime is 120 s."""
    records = read_records(tmp_path, midnight_export(tmp_path, (3, 'SAG 3D T1 BRAVO', '235700', T1),
                                                     (5, 'SAG 3D FLAIR', '000300', FLAIR)))
    by_number = {r['series_number']: r for r in records.values()}
    assert (by_number[3]['acq_rel_s'], by_number[5]['acq_rel_s']) == (0.0, 360.0)
    assert (by_number[3]['series_rel_s'], by_number[5]['series_rel_s']) == (0.0, 360.0)
    assert {r['t0_after_study_s'] for r in records.values()} == {120.0}


def test_two_exports_of_one_sitting_across_midnight_share_one_clock(tmp_path):
    before = read_records(tmp_path, midnight_export(tmp_path, (3, 'SAG 3D T1 BRAVO', '235700', T1)), 'a')
    after = read_records(tmp_path, midnight_export(tmp_path, (5, 'SAG 3D FLAIR', '000300', FLAIR)), 'b')
    merged = selection.visit_series([after, before])
    assert sorted((r['series_number'], r['acq_rel_s'], r['visit_sitting']) for r in merged.values()) == \
        [(3, 0.0, 0), (5, 360.0, 0)]


def test_a_repeat_across_midnight_is_ordered_by_its_scan_times(project, tmp_path, converter):
    """The T1 repeated after midnight is the later one: its time and number agree, so the rule recommends it."""
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': midnight_export(
        tmp_path, (3, 'SAG 3D T1 BRAVO', '235700', T1), (11, 'SAG 3D T1 BRAVO', '000300', T1))})
    assert select(project, tmp_path) == 2
    t1 = roles(project)[(*KEY, 'T1')]
    assert (t1['outcome'], t1['reasons']) == ('review_required', 'repeat_needs_review')
    volumes = {v['candidate_id']: v for v in rows(project / 'Selected/selection_volumes.csv') if v['role'] == 'T1'}
    assert volumes[t1['rule_recommendation']]['series_number'] == '11'


def cache_entry(project, subject):
    return project / 'Reports/.selection_cache' / subject / '20260725.json'


def test_0_20_0_cache_entries_are_read_again_once_and_without_a_clock_only_midnight(project, tmp_path, converter,
                                                                                    monkeypatch):
    """After 0.20.0 filled the header cache, 0.29.6 reads every session once more (CACHE_VERSION 3) and then not
    again: a daytime session has the same facts, and one that crossed midnight has its times on one clock. An entry
    of this version without the clock field is kept byte for byte, unless its times are more than 12 h apart."""
    import pydicom
    env = old_release(tmp_path, RELEASE_0_20_0, '0.20.0')
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': small(tmp_path),
                                                    'S002_20260725.zip': midnight_export(
                                                        tmp_path, (3, 'SAG 3D T1 BRAVO', '235700', T1),
                                                        (5, 'SAG 3D FLAIR', '000300', FLAIR))})
    run_release(env, tmp_path, 'select', project, '--profile', write_profile(tmp_path))
    daytime, night = (cache_entry(project, s).read_bytes() for s in ('S001', 'S002'))
    old = json.loads(night)
    assert 'clock' not in old and sorted(r.get('acq_rel_s') for r in old['series'].values()) == [0.0, 86040.0]
    reads, original = [], pydicom.dcmread
    monkeypatch.setattr(pydicom, 'dcmread', lambda *a, **k: reads.append(1) or original(*a, **k))
    assert select(project, tmp_path) == 0
    assert reads
    day = json.loads(cache_entry(project, 'S001').read_text())
    before = json.loads(daytime)['series']
    assert set(day['series']) == set(before) and all(  # a field that is new since 0.20.0 has no old value
        day['series'][key][field] == value for key, record in before.items() for field, value in record.items())
    new = json.loads(cache_entry(project, 'S002').read_text())
    assert new['clock'] == selection_metadata.CLOCK
    assert sorted(r.get('acq_rel_s') for r in new['series'].values()) == [0.0, 360.0]
    monkeypatch.setattr(pydicom, 'dcmread', lambda *a, **k: pytest.fail('read a DICOM header again'))
    assert select(project, tmp_path) == 0
    # Without the clock field: the daytime entry is kept, and the midnight one, with its old times, is read again.
    for subject, doc in (('S001', day), ('S002', new)):
        del doc['clock']
        for key, record in doc['series'].items():
            record['acq_rel_s'] = (before if subject == 'S001' else old['series'])[key]['acq_rel_s']
        cache_entry(project, subject).write_text(json.dumps(doc))
    kept, reads[:] = cache_entry(project, 'S001').read_bytes(), []
    monkeypatch.setattr(pydicom, 'dcmread', lambda *a, **k: reads.append(1) or original(*a, **k))
    assert select(project, tmp_path) == 0
    assert reads and cache_entry(project, 'S001').read_bytes() == kept
    again = json.loads(cache_entry(project, 'S002').read_text())
    assert again['clock'] == selection_metadata.CLOCK
    assert sorted(r.get('acq_rel_s') for r in again['series'].values()) == [0.0, 360.0]


# ---- one sitting needs one scanner -----------------------------------------------------------------------------

def test_one_clock_on_two_scanners_is_two_sittings(tmp_path):
    """The audit's case: two exports with one StudyDate and StudyTime from scanners that share no (manufacturer,
    model, field strength): different exams, so different sittings, a day apart as 0.18.0 kept them."""
    first = read_records(tmp_path, exam_export(tmp_path, [(3, 'SAG 3D T1 BRAVO', '100500', T1)]), 'a')
    other = read_records(tmp_path, exam_export(tmp_path, [(5, 'SAG 3D FLAIR', '101000', dict(
        FLAIR, ManufacturerModelName='Other Model'))]), 'b')
    assert selection.visit_sittings([first, other]) == [0, 1]
    merged = selection.visit_series([first, other])
    assert sorted(r['acq_rel_s'] for r in merged.values()) == [0.0, 86400.0] and not selection.one_sitting(merged)


def records(key, sitting_key='K', **fields):
    """One session's records with a sitting, as metadata.read_series writes them."""
    return {key: dict({'series_key': key, 'series_number': 3, 'acq_rel_s': 0.0, 'series_rel_s': 0.0,
                       'bolus_rel_s': None, 'sitting_key': sitting_key, 't0_after_study_s': 0.0}, **fields)}


def test_a_session_with_no_original_record_with_a_model_joins_on_the_key():
    original = records('a', manufacturer='GE', model='SIGNA Premier', field_t=3.0, image_type=['ORIGINAL', 'PRIMARY'])
    derived = records('b', manufacturer='GE', model='Other', field_t=1.5, image_type=['DERIVED', 'SECONDARY'])
    no_model = records('c', manufacturer='GE', model='', field_t=1.5, image_type=['ORIGINAL', 'PRIMARY'])
    assert selection.visit_sittings([original, derived]) == [0, 0]
    assert selection.visit_sittings([original, no_model]) == [0, 0]
    assert selection.visit_sittings([records('d'), records('e')]) == [0, 0]  # no scanner fields at all
    other = records('f', manufacturer='GE', model='Other', field_t=1.5, image_type=['ORIGINAL', 'PRIMARY'])
    assert selection.visit_sittings([original, derived, other]) == [0, 0, 1]


@pytest.mark.parametrize('derived', [{'MagneticFieldStrength': 1.5}, {'ManufacturerModelName': 'Other Model'}],
                         ids=['field strength', 'model'])
def test_a_split_export_with_another_scanner_on_a_derived_series_still_joins(project, tmp_path, converter, derived):
    """In a genuine split export a derived series can carry another field strength or model: only ORIGINAL records
    count, so the exports join, the FLAIR in both is found a duplicate, and every role row says
    sessions_one_sitting."""
    flair = (5, 'SAG 3D FLAIR', '101000', FLAIR)
    reformat = (500, 'AX FLAIR REFORMAT', '101000', dict(FLAIR, ImageType=['DERIVED', 'SECONDARY', 'REFORMATTED'],
                                                         **derived))
    convert_sessions(project, tmp_path, converter, {
        'S001_20260725.zip': exam_export(tmp_path, [flair]),
        'S001_20260725_2.zip': exam_export(tmp_path, [(2, '3-pl Localizer', '100000', LOCALIZER),
                                                      (3, 'SAG 3D T1 BRAVO', '100500', T1), flair, reformat])})
    assert select(project, tmp_path) == 0
    decided = roles(project)
    assert (decided[(*KEY, 'FLAIR')]['outcome'], decided[(*KEY, 'FLAIR')]['decided_by']) == \
        ('selected', 'duplicate_copy')
    assert {'sessions_one_sitting' in r['warnings'].split(';') for k, r in decided.items() if k[:2] == KEY} == {True}


# ---- one exam under two subjects -------------------------------------------------------------------------------

@pytest.mark.parametrize('second, shared', [(STUDY, 1), (dict(STUDY, StudyTime='140000'), 0)],
                         ids=['one exam', 'two exams'])
def test_summarize_counts_sitting_keys_found_under_two_subjects(project, tmp_path, converter, capsys, second, shared):
    """One synthetic exam exported for two subjects (every UID renamed in each copy) is one sitting key under two
    subjects: a count in summary.txt and one pair in data/shared_sittings.csv. Two exams on one day at different
    times are none."""
    convert_sessions(project, tmp_path, converter, {
        'S001_20260725.zip': exam_export(tmp_path, [(3, 'SAG 3D T1 BRAVO', '100500', T1)]),
        'S002_20260725.zip': exam_export(tmp_path, [(3, 'SAG 3D T1 BRAVO', '100500', T1)], second)})
    assert runner.main('summarize', ['--project-root', str(project), '--no-plots']) == 0
    [folder] = (project / 'Reports/summary').iterdir()
    text = (folder / 'summary.txt').read_text(encoding='utf-8')
    tail = '; check the pairs in data/shared_sittings.csv' if shared else ''
    assert f'shared sittings {shared} (one StudyDate and StudyTime under two or more subjects){tail}' in words(text)
    assert 'S001' not in text and 'S002' not in text
    pairs = rows(folder / 'data/shared_sittings.csv')
    assert pairs == ([{'sitting': '1', 'subject_id': 'S001', 'upload': '20260725', 'other_subject_id': 'S002',
                       'other_upload': '20260725'}] if shared else [])
    assert Path(folder / 'data/shared_sittings.csv').read_text(encoding='utf-8').splitlines()[0] == \
        'sitting,subject_id,upload,other_subject_id,other_upload'
