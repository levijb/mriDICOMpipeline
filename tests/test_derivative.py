"""summarize --output-root (0.12.0; the cohort command, 0.9.0 to 0.11.0): a select output folder, from select's
selection.csv and its run record, with criteria across visits.

Most tests write a selection.csv and a run record directly, from small tables; the record is built by select's own
_run_record from a configured select command line. The end-to-end tests run prepare, convert, select,
summarize --output-root and select --publish --subjects on a synthetic project. The visit dates lie in 2015-2026, so
none can collide with the run time the summary prints. The chain search's own tests are in test_chain.py.
"""
import csv
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import random
import re
import subprocess
import sys
import time

import pytest

from mri_dicom_pipeline import __version__, cli, config, plots, reports, runner
from mri_dicom_pipeline.summarize import chain, derivative, summary
from mri_dicom_pipeline.selection import command as selection, rules
from pydicom.uid import generate_uid
from support import child_env

from test_selection import DWI, FLAIR, T1, convert_sessions, select, series


@pytest.fixture(autouse=True)
def realistic_converter(monkeypatch):
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')


# ---- building a study ------------------------------------------------------------------------------------------

def row(subject, session, outcome, role='T1', native='1.00x1.00x1.00', field='3', maker='SIEMENS', reasons='',
        acq='3D'):
    chosen = outcome in ('selected', 'selected_fallback')
    return {'subject_id': subject, 'session': session, 'sessions': session, 'role': role, 'outcome': outcome,
            'reasons': reasons, 'mr_acq': acq if chosen else '', 'native_mm': native if chosen else '',
            'field_t': field if chosen else '', 'manufacturer': maker if chosen else ''}


def visit_rows(subject, session, outcomes, **facts):
    """One visit's rows, one per modality: {role: outcome}."""
    return [row(subject, session, outcome, role=role, **facts) for role, outcome in outcomes.items()]


def write_selection(project, rows):
    out = project / 'Selected'
    out.mkdir(parents=True, exist_ok=True)
    reports.write_csv(out / 'selection.csv', rows, selection.SELECTION_FIELDS)
    return out


def select_cfg(project, *argv):
    args = config.config_parser('select').parse_args(['--project-root', str(project), *map(str, argv)])
    return config.configure(args, 'select')


def write_record(project, *select_args, complete=True, subjects=None, n_rows=0):
    """selection_run.json as select writes it after the given command line, for the selection.csv in place."""
    cfg = select_cfg(project, *select_args)
    profile = rules.load_profile(None, selection.options_from(cfg))
    stopper = runner.StopSignal()
    if not complete:
        stopper.signum = 15
    counts = dict.fromkeys(('evaluated', 'cached', 'not_ready', 'excluded', 'incomplete', 'published', 'unchanged',
                            'skipped', 'refused'), 0)
    digest = hashlib.sha256((project / 'Selected/selection.csv').read_bytes()).hexdigest()
    record = selection._run_record(cfg, profile, rules.profile_sha256(profile), subjects,
                                   selection.load_overrides(cfg.overrides), counts, 0, stopper, digest, n_rows)
    (project / 'Selected' / selection.RUN_RECORD).write_text(json.dumps(record, indent=1))
    return record


def summarize(project, *args, output='Selected'):
    """summarize --output-root on a select folder: output inside the project, or an absolute path."""
    root = Path(output) if Path(output).is_absolute() else project / output
    return runner.main('summarize', ['--project-root', str(project), '--output-root', str(root), *map(str, args)])


def folders(project, output='Selected'):
    root = (Path(output) if Path(output).is_absolute() else project / output) / 'summary'
    return sorted(p for p in root.iterdir()) if root.is_dir() else []


def only_folder(project, output='Selected'):
    found = folders(project, output)
    assert len(found) == 1, found
    return found[0]


def table(path):
    with Path(path).open(newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def tree_digest(root, skip=()):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path(root).rglob('*')) if p.is_file() and not any(s in p.parts for s in skip)}


def day(text):
    return datetime.strptime(text, '%Y%m%d').date()


def label(d):
    return d.strftime('%Y%m%d')


# The plan's six-subject study: (day, T1 outcome, native_mm, field_t, manufacturer); days from each first visit.
SIX = {'S100': [(0, 'selected', '1.00x1.00x1.00', '3', 'SIEMENS'), (365, 'selected', '1.00x1.00x1.00', '3', 'SIEMENS'),
                (730, 'selected', '1.00x1.00x1.00', '3', 'SIEMENS')],
       'S101': [(0, 'selected', '0.94x0.94x1.20', '3', 'GE'), (180, 'selected', '0.94x0.94x1.20', '3', 'GE')],
       'S102': [(0, 'selected_fallback', '1.00x1.00x1.00', '1.5', 'SIEMENS'), (400, 'review_required', '', '', '')],
       'S103': [(0, 'selected', '1.00x1.00x1.00', '15000', 'SIEMENS'), (365, 'no_eligible_candidate', '', '', '')],
       'S104': [(0, 'selected', '1.00x1.00x1.00', '2.89', 'SIEMENS'),
                (200, 'selected', '1.00x1.00x1.00', '2.89', 'SIEMENS'),
                (520, 'selected', '1.00x1.00x1.00', '2.89', 'SIEMENS'), (2000, 'source_not_ready', '', '', '')],
       'S105': [(0, 'selected', '1.00x1.00x1.00', '3', 'GE'), (1000, 'selected', '0.80x0.80x0.80', '3', 'GE'),
                (2200, 'selected', '1.00x1.00x1.00', '3', 'GE')]}


def six_rows():
    rows = []
    for i, (subject, visits) in enumerate(SIX.items()):
        start = date(2015, 3, 1) + timedelta(days=37 * i)
        for offset, outcome, native, field, maker in visits:
            rows.append(row(subject, label(start + timedelta(days=offset)), outcome, native=native, field=field,
                            maker=maker))
    return rows


def six_study(project, *select_args):
    rows = six_rows()
    write_selection(project, rows)
    write_record(project, '--modalities', 'T1', '--3d-only', '--max-voxel-mm', '1.2', *select_args, n_rows=len(rows))
    return rows


# The cohort command's summary of 0.9.0-0.11.0, now summarize's: its counts are the same, its Chosen T1 scans block is
# the T1 block (3D 13 is the quality bins' 3D; <=1.0 mm 11 and <=1.3 mm 2; 0.14.0 adds <=1.5 mm, 0), and its Subjects
# block the Visits block.
SIX_SUMMARY = """\
mri-dicom-pipeline summarize {version}
Included: Selected cohort; 6 subjects with 15 sessions
counted: the scans select chose or kept, one per modality and session; pending reviews apart
scope: every session in selection.csv
selection.csv: written <time> by select {version}; 6 subjects, 16 sessions
since select: not checked (no Reports folder in the project root: run summarize from the project folder, or give \
--project-root)
select: T1 only; 3D only, native voxels <= 1.2 mm; profile multimodal v1; all subjects; reports only
modalities: T1 (default; --modalities all for every modality; T1_POST, T2, FLAIR, DWI, SWI and QSM left out: select \
did not list them)
criteria: T1 required (select's modalities); at least 2 qualifying sessions; each gap 9m to 15m (273 to 457 days)

Availability, 15 evaluated sessions
  T1              12 selected, 1 selected_fallback, 1 review_required, 1 no_eligible_candidate
  not ready       1 session (source_not_ready)

Sessions, 15 of 6 subjects
  sessions each   1: 0, 2: 3, 3: 3, 4: 0, 5: 0, 6: 0, 7: 0, 8: 0, 9: 0, 10+: 0
  first to last   1 session: 0, <1 y: 1, 1-2 y: 3, 2-3 y: 1, 3-4 y: 0, 4-5 y: 0, 5-6 y: 0, 6-7 y: 1, 7-8 y: 0,
                  8-9 y: 0, 9-10 y: 0, 10+ y: 0
  by year         2015 7, 2016 5, 2017 1, 2018 1, 2021 1
  modalities      T1 13

T1, 13 sessions (87%)
  quality         3D <=1.0 mm: 11, 3D <=1.3 mm: 2, 3D <=1.5 mm: 0, 3D coarser: 0, 2D: 0, unknown: 0
  field strength  3 T 11, 1.5 T 2
  manufacturer    SIEMENS 8, GE 5
  protocols       13 chosen scans: unknown 100%

3D T1 at one session, 6 of 6 subjects (100%), 13 sessions
  scans           T1 3D
  sessions each   1: 2, 2: 1, 3: 3, 4: 0, 5: 0, 6: 0, 7: 0, 8: 0, 9: 0, 10+: 0
  first to last   1 session: 2, <1 y: 1, 1-2 y: 1, 2-3 y: 1, 3-4 y: 0, 4-5 y: 0, 5-6 y: 0, 6-7 y: 1, 7-8 y: 0,
                  8-9 y: 0, 9-10 y: 0, 10+ y: 0

3D T1 + FLAIR at one session: skipped (select did not list FLAIR)

3D T1 + FLAIR + T2 at one session: skipped (select did not list FLAIR and T2)

3D T1 + FLAIR + SWI at one session: skipped (select did not list FLAIR and SWI)

3D T1 + FLAIR + DWI at one session: skipped (select did not list FLAIR and DWI)

3D T1 + FLAIR + QSM at one session: skipped (select did not list FLAIR and QSM)

3D T1 + FLAIR + T1_POST at one session: skipped (select did not list FLAIR and T1_POST)

Scanners
  sessions        SIEMENS 3 T 6, GE 3 T 5, SIEMENS 1.5 T 2, unknown 2

Protocol names: not read (no session folder in the output root: select ran without --publish)

Protocol check: not done (no selection_volumes.csv that matches selection.csv: it holds the settings)

Result
  sessions        13 qualifying, 1 pending review, 1 not qualifying, 1 not ready, 0 excluded
  subjects        6 with a qualifying session; 2 qualify now; up to 3 could qualify after review (1 more)
  not now         4: too few sessions 2, intervals 2, span 0, no qualifying session 0
  chain span      1 session: 0, <1 y: 1, 1-2 y: 0, 2-3 y: 1, 3-4 y: 0, 4-5 y: 0, 5-6 y: 0, 6-7 y: 0, 7-8 y: 0,
                  8-9 y: 0, 9-10 y: 0, 10+ y: 0

{plots}
Data: 8 files in data/ (subject IDs and session dates; share summary.txt, tables/ and plots/deidentified/ only); \
pipeline_uploads.csv is written for the master data only; scans.csv lacks the volume facts (no \
selection_volumes.csv)
Wrote summary/<name>/ in the output root.
To publish: mri-dicom-pipeline select --publish --output-root NEW_ROOT --modalities T1 --3d-only --max-voxel-mm 1.2 \
--complete-only --subjects OUTPUT_ROOT/summary/<name>/data/qualifying_subjects.csv
"""


def masked(text):
    text = re.sub(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}', '<time>', text)
    return re.sub(r'summary/\d{8}_\d{6}(_\d+)?/', 'summary/<name>/', text)


SIX_ARGS = ('--min-sessions', 2, '--min-interval', '9m', '--max-interval', '15m')
# The study plots' tables (8 since 0.26.0, with sessions_at_least), and since 0.16.0 select_outcomes', the select
# folder's plot after them.
STUDY_TABLES = ('modality_combinations', 'scan_quality', 'protocols', 'scanners_by_year', 'sessions_follow_up',
                'sessions_at_least', 'scan_sets', 'gaps', 'select_outcomes')
CRITERIA_TABLES = ('overview', 'funnel', 'sensitivity', 'qualifying_gaps', 'chain_modality_combinations',
                   'chain_quality', 'chain_protocols', 'chain_scanners_by_year')
# 0.28.0: the protocol_names table of T1, the one modality select listed. A selection.csv written here has no session
# folder beside it, so the figure is skipped (summarize.names.NOT_PUBLISHED) and the table holds its header only.
NAME_TABLES = ('protocol_names_t1',)
NAMES_SKIP = 'protocol names (no session folder in the output root: select ran without --publish)'
# The six-subject study's plots: the 8 study plots (0.26.0; 7 until 0.24.1; select listed T1 only: 3D T1 is the one
# scan set counted), select_outcomes (0.16.0), the timelines, 3D T1's timeline (0.13.0; the six other sets' are
# skipped, named together), and the 8 plots of the criteria; without matplotlib (the no-plots CI job), the skip line
# instead. The seven-modality timeline (0.15.0) is skipped too: select did not list all seven.
SIX_SET_SKIPS = f'; skipped: {NAMES_SKIP}; seven-modality timeline (select did not list all seven modalities); ' \
    '3D T1 + FLAIR, 3D T1 + FLAIR + T2, 3D T1 + FLAIR + SWI, 3D T1 + FLAIR + DWI, 3D T1 + FLAIR + QSM and 3D T1 + ' \
    'FLAIR + T1_POST timelines (select did not list every modality of the set)'
# 0.17.0: the files in plots/, with the timelines labelled by subject ID, and in plots/deidentified/, the copy to share.
SIX_PLOTS = 'Plots: 21 written in plots/ (subject IDs and session dates; timelines: 2 PDFs, 2 pages), 21 in ' \
    f'plots/deidentified/ to share, with their tables in tables/{SIX_SET_SKIPS}' if plots.available() else plots.SKIPPED
# 0.17.0: the Data line counts data/'s files only, drawn or not (CSV files only until 0.26.0; 0.28.0 adds
# protocol_names.txt, 0.30.0 the protocol check's two CSV files); from 0.12.1 to 0.16.1 it named the copy of the
# timelines in data/, or said why it was not drawn.
TIMELINE_FILES = ['timelines.pdf', 'timelines_p1.png', 'timelines_t1.pdf', 'timelines_t1_p1.png']
# 0.30.0: the protocol check's files, in criteria.json's order
CHECK_FILES = ('protocol_settings.csv', 'protocol_odd_scans.csv')


# ---- cohort is summarize now --------------------------------------------------------------------------------------

def test_cohort_exits_2_naming_its_replacement(project, capsys):
    six_study(project)
    for args in ((), ('--min-sessions', '2')):
        assert runner.main('cohort', ['--project-root', str(project), *args]) == 2
        err = capsys.readouterr().err
        assert err.splitlines() == [runner.COHORT_GONE] and 'summarize --output-root DIR' in err
        assert cli.main(['cohort', *args]) == 2
        assert capsys.readouterr().err.splitlines() == [runner.COHORT_GONE]
    assert not (project / 'Selected/cohort').exists() and not folders(project)
    assert 'cohort' not in cli.COMMANDS
    result = subprocess.run([sys.executable, '-m', 'mri_dicom_pipeline', 'cohort', '--min-sessions', '2'],
                            capture_output=True, text=True, env=child_env(), cwd=project)
    assert result.returncode == 2 and result.stderr.splitlines() == [runner.COHORT_GONE] and not result.stdout
    result = subprocess.run([sys.executable, '-m', 'mri_dicom_pipeline', '--help'], capture_output=True, text=True,
                            env=child_env())
    assert result.returncode == 0 and 'summarize' in result.stdout and 'cohort' not in result.stdout


# ---- the chain search through the command -------------------------------------------------------------------------

def test_week_bounds_through_the_command(project, capsys):
    start = date(2016, 5, 2)
    rows = [row('S1', label(start), 'selected'), row('S1', label(start + timedelta(days=42)), 'selected'),
            row('S2', label(start), 'selected'), row('S2', label(start + timedelta(days=41)), 'selected')]
    write_selection(project, rows)
    write_record(project, '--modalities', 'T1')
    assert summarize(project, '--min-sessions', 2, '--min-interval', '6w', '--no-plots') == 0
    found = {r['subject_id']: r for r in table(only_folder(project) / 'data/subjects.csv')}
    assert found['S1']['qualifies'] == 'true' and found['S1']['chain_span_days'] == '42'
    assert found['S2']['qualifies'] == 'false' and found['S2']['reason'] == 'intervals'


def test_years_across_leap_years(project):
    """The same date one or five years later is exactly 1y or 5y apart, with or without a 29 February between."""
    pairs = {'L1': ('20230301', '20240301'), 'N1': ('20210301', '20220301'), 'F1': ('20200229', '20210228'),
             'Y5': ('20200301', '20250301'), 'Z5': ('20190301', '20240301')}
    rows = [row(s, d, 'selected') for s, visit in pairs.items() for d in visit]
    write_selection(project, rows)
    write_record(project, '--modalities', 'T1')
    assert (day('20240301') - day('20230301')).days == 366 and (day('20250301') - day('20200301')).days == 1826
    assert summarize(project, '--min-sessions', 2, '--min-interval', '1y', '--max-interval', '1y', '--no-plots') == 0
    first = only_folder(project)
    found = {r['subject_id']: r['qualifies'] for r in table(first / 'data/subjects.csv')}
    assert found == {'L1': 'true', 'N1': 'true', 'F1': 'true', 'Y5': 'false', 'Z5': 'false'}
    assert summarize(project, '--min-sessions', 2, '--min-span', '5y', '--no-plots') == 0
    second = next(p for p in folders(project) if p != first)
    found = {r['subject_id']: r['qualifies'] for r in table(second / 'data/subjects.csv')}
    assert found == {'L1': 'false', 'N1': 'false', 'F1': 'false', 'Y5': 'true', 'Z5': 'true'}


def test_month_bounds(project):
    """9m to 15m is 273 to 457 days."""
    start = date(2017, 1, 10)
    gaps = {'A': 273, 'B': 272, 'C': 457, 'D': 458}
    rows = [row(s, label(start + timedelta(days=d)), 'selected') for s, g in gaps.items() for d in (0, g)]
    write_selection(project, rows)
    write_record(project, '--modalities', 'T1')
    assert summarize(project, '--min-sessions', 2, '--min-interval', '9m', '--max-interval', '15m', '--no-plots') == 0
    found = {r['subject_id']: r['qualifies'] for r in table(only_folder(project) / 'data/subjects.csv')}
    assert found == {'A': 'true', 'B': 'false', 'C': 'true', 'D': 'false'}


# ---- visits and subjects ----------------------------------------------------------------------------------------

SET_COLUMNS = ['set_3d_t1', 'set_3d_t1_flair', 'set_3d_t1_flair_t2', 'set_3d_t1_flair_swi', 'set_3d_t1_flair_dwi',
               'set_3d_t1_flair_qsm', 'set_3d_t1_flair_t1_post']
SUBJECT_COLUMNS = ['row', 'subject_id', 'sessions', 'first_session', 'last_session', 'span_days', 'span_years',
                   *[f'{c}_{part}' for c in SET_COLUMNS for part in ('sessions', 'span_days')],
                   'sessions_not_ready', 'sessions_excluded']
CRITERIA_SUBJECT_COLUMNS = ['sessions_qualifying', 'sessions_pending', 'qualifies', 'qualifies_after_review',
                            'chain', 'chain_sessions', 'chain_span_days', 'chain_span_years', 'chain_after_review',
                            'reason']


def test_the_six_subject_study(project, capsys):
    six_study(project)
    assert summarize(project, *SIX_ARGS) == 0
    out = capsys.readouterr().out
    assert masked(out) == SIX_SUMMARY.replace('\\\n', '').format(version=__version__, plots=SIX_PLOTS)
    folder = only_folder(project)
    assert masked((folder / 'summary.txt').read_text(encoding='utf-8')) == masked(out)
    assert sorted(p.name for p in (folder / 'data').iterdir()) == sorted(
        ['qualifying_subjects.csv', 'scans.csv', 'subjects.csv', 'sessions.csv', 'protocol_names.csv',
         'protocol_names.txt', *CHECK_FILES])
    assert json.loads((folder / 'criteria.json').read_text())['data']['files'] == [
        'data/sessions.csv', 'data/scans.csv', 'data/subjects.csv', 'data/protocol_names.csv',
        'data/protocol_names.txt', *(f'data/{name}' for name in CHECK_FILES), 'data/qualifying_subjects.csv']
    assert (folder / 'data/protocol_names.csv').read_text(encoding='utf-8') == \
        'modality,raw_name,cleaned_name,final_name,acquisitions,sessions,subjects\n'  # 0.28.0: no session folder
    assert (folder / 'data/protocol_names.txt').read_text(encoding='utf-8').endswith(
        '\n\nNo name read: no session folder in the output root: select ran without --publish.\n')
    subjects = {r['subject_id']: r for r in table(folder / 'data/subjects.csv')}
    assert list(table(folder / 'data/subjects.csv')[0]) == SUBJECT_COLUMNS + CRITERIA_SUBJECT_COLUMNS
    assert [r['row'] for r in subjects.values()] == ['1', '2', '3', '4', '5', '6']
    assert {s: (r['qualifies'], r['qualifies_after_review'], r['reason']) for s, r in subjects.items()} == {
        'S100': ('true', 'true', ''), 'S101': ('false', 'false', 'intervals'),
        'S102': ('false', 'true', 'too_few_sessions'), 'S103': ('false', 'false', 'too_few_sessions'),
        'S104': ('true', 'true', ''), 'S105': ('false', 'false', 'intervals')}
    e = subjects['S104']
    start = date(2015, 3, 1) + timedelta(days=37 * 4)
    assert e['chain'] == f"{label(start + timedelta(days=200))};{label(start + timedelta(days=520))}"
    assert (e['chain_sessions'], e['chain_span_days'], e['chain_span_years']) == ('2', '320', '0.88')
    assert (e['sessions'], e['sessions_qualifying'], e['sessions_not_ready']) == ('3', '3', '1')
    assert subjects['S102']['chain'] == '' and subjects['S102']['chain_after_review'].count(';') == 1
    visits = table(folder / 'data/sessions.csv')
    assert list(visits[0])[:5] == ['subject_id', 'session', 'date', 'uploads', 'counted']
    assert list(visits[0])[-5:] == ['status', 'missing', 'review', 'in_chain', 'in_chain_after_review']
    pending = [v for v in visits if v['status'] == 'pending']
    assert len(pending) == 1 and pending[0]['review'] == 'T1' and pending[0]['outcome_T1'] == 'review_required'
    assert pending[0]['in_chain'] == 'false' and pending[0]['in_chain_after_review'] == 'true'
    assert pending[0]['counted'] == 'true' and pending[0]['n_T1'] == '0'
    failing = [v for v in visits if v['status'] == 'not_qualifying']
    assert len(failing) == 1 and failing[0]['missing'] == 'T1'
    not_ready = [v for v in visits if v['status'] == 'not_ready']
    assert [v['subject_id'] for v in not_ready] == ['S104'] and not_ready[0]['counted'] == 'false'
    assert not_ready[0]['session_number'] == '4' and not_ready[0]['n_T1'] == '' and not_ready[0]['scanner'] == ''
    qualifying = folder / 'data/qualifying_subjects.csv'
    assert [r['subject_id'] for r in table(qualifying)] == ['S100', 'S104']
    assert selection.load_subjects(qualifying, 'subject_id') == {'S100', 'S104'}
    scans = table(folder / 'data/scans.csv')
    assert len(scans) == 13 and {r['outcome'] for r in scans} == {'selected', 'selected_fallback'}
    assert all(r['volume_id'] == '' and r['counted'] == 'true' for r in scans)


def test_without_criteria_the_result_and_the_subject_list_are_left_out(project, capsys):
    six_study(project)
    assert summarize(project, '--no-plots') == 0
    out = capsys.readouterr().out
    assert '\ncriteria: none (--require, --min-sessions, --min-interval, --max-interval or --min-span add the ' \
           'chains, the result and the subject list)\n' in out
    assert '\nResult\n' not in out and 'To publish' not in out and 'Nothing to publish' not in out
    assert 'modalities: T1 (default; --modalities all for every modality; T1_POST, T2, FLAIR, DWI, SWI and QSM left ' \
        'out: select did not list them)' in out
    assert 'Data: 7 files in data/' in out
    folder = only_folder(project)
    assert sorted(p.name for p in (folder / 'data').iterdir()) == [
        'protocol_names.csv', 'protocol_names.txt', 'protocol_odd_scans.csv', 'protocol_settings.csv', 'scans.csv',
        'sessions.csv', 'subjects.csv']
    assert list(table(folder / 'data/subjects.csv')[0]) == SUBJECT_COLUMNS
    assert 'status' not in table(folder / 'data/sessions.csv')[0]
    assert sorted(p.stem for p in (folder / 'tables').iterdir()) == sorted(STUDY_TABLES + NAME_TABLES)
    assert json.loads((folder / 'criteria.json').read_text())['criteria'] is None
    # --min-visits alone turns the criteria on.
    assert summarize(project, '--min-sessions', 1, '--no-plots') == 0
    out = capsys.readouterr().out
    assert 'criteria: T1 required (select\'s modalities); at least 1 qualifying session\n' in out
    assert '\nResult\n' in out


def test_pending_not_ready_excluded_and_outside_dates(project, capsys):
    """Every status; a scanner review is pending even with nothing required; dates leave visits out of the count."""
    rows = []
    rows += visit_rows('A', '20160105', {'T1': 'selected', 'FLAIR': 'selected'})
    rows += visit_rows('A', '20170110', {'T1': 'selected', 'FLAIR': 'review_required'})      # pending
    rows += visit_rows('A', '20180112', {'T1': 'missing', 'FLAIR': 'review_required'})       # not qualifying
    rows += visit_rows('B', '20160301', {'T1': 'kept_all', 'FLAIR': 'selected_fallback'})
    rows += visit_rows('B', '20170302', {'T1': 'source_not_ready', 'FLAIR': 'source_not_ready'},
                       reasons='not_converted')
    rows += visit_rows('B', '20180303', {'T1': 'session_excluded', 'FLAIR': 'session_excluded'},
                       reasons='field_strength')
    rows += visit_rows('C', '20160501', {'T1': 'review_required', 'FLAIR': 'review_required'},
                       reasons='field_strength_unknown')                                       # scanner review
    rows += visit_rows('D', '20120101', {'T1': 'selected', 'FLAIR': 'selected'})             # outside the dates
    write_selection(project, rows)
    write_record(project, '--modalities', 'T1,FLAIR')
    assert summarize(project, '--min-sessions', 2, '--sessions-from', '2015-01-01', '--no-plots') == 0
    out = capsys.readouterr().out
    folder = only_folder(project)
    status = {(v['subject_id'], v['session']): v for v in table(folder / 'data/sessions.csv')}
    assert {k: v['status'] for k, v in status.items()} == {
        ('A', '20160105'): 'qualifying', ('A', '20170110'): 'pending', ('A', '20180112'): 'not_qualifying',
        ('B', '20160301'): 'qualifying', ('B', '20170302'): 'not_ready', ('B', '20180303'): 'excluded',
        ('C', '20160501'): 'pending', ('D', '20120101'): 'outside_dates'}
    assert {k: v['counted'] for k, v in status.items() if v['counted'] == 'false'} == {
        ('B', '20170302'): 'false', ('D', '20120101'): 'false'}
    assert status[('A', '20180112')]['missing'] == 'T1' and status[('A', '20180112')]['review'] == 'FLAIR'
    assert status[('D', '20120101')]['session_number'] == '' and status[('B', '20180303')]['n_T1'] == '0'
    subjects = {r['subject_id']: r for r in table(folder / 'data/subjects.csv')}
    assert set(subjects) == {'A', 'B', 'C'}  # D has no visit inside the dates
    assert (subjects['A']['qualifies'], subjects['A']['qualifies_after_review']) == ('false', 'true')
    assert subjects['A']['chain_after_review'] == '20160105;20170110'
    assert (subjects['B']['sessions'], subjects['B']['sessions_not_ready'], subjects['B']['sessions_excluded']) == \
        ('2', '1', '1')
    assert subjects['B']['reason'] == 'too_few_sessions' and subjects['C']['reason'] == 'no_qualifying_session'
    assert '2 qualifying, 2 pending review, 1 not qualifying, 1 not ready, 1 excluded' in out
    assert '  outside dates   1 session; 1 subject with no session inside the dates\n' in out
    assert '  not ready       1 session (source_not_ready)\n' in out
    assert 'scope: every session in selection.csv; sessions dated 2015-01-01 or later only\n' in out
    # The kept T1 is a unit of unknown quality: selection.csv names no scan for it.
    assert status[('B', '20160301')]['quality_T1'] == 'unknown' and status[('B', '20160301')]['n_T1'] == '1'
    # With nothing required (select listed every modality), the scanner review is still pending.
    write_record(project)
    assert summarize(project, '--min-sessions', 1, '--no-plots') == 0
    latest = max(folders(project))
    status = {(v['subject_id'], v['session']): v['status'] for v in table(latest / 'data/sessions.csv')}
    assert status[('C', '20160501')] == 'pending' and status[('A', '20180112')] == 'qualifying'


def test_a_modality_select_did_not_list_is_refused(project, capsys):
    write_selection(project, [row('S1', '20160101', 'selected')])
    write_record(project, '--modalities', 'T1')
    assert summarize(project, '--require', 'flair') == 2
    err = capsys.readouterr().err
    assert 'select did not list FLAIR' in err and '--modalities T1,FLAIR' in err and 'then summarize' in err
    assert not folders(project)
    (project / 'Selected' / selection.RUN_RECORD).unlink()
    assert summarize(project, '--require', 'FLAIR,T1') == 2
    assert 'select did not list FLAIR' in capsys.readouterr().err and not folders(project)
    assert summarize(project, '--require', 't1', '--no-plots') == 0


def test_selection_csv_without_a_run_record(project, capsys):
    """A selection.csv from 0.8.0: warned, nothing required by default, the file's time."""
    write_selection(project, [row('S1', '20160101', 'no_eligible_candidate'), row('S1', '20170101', 'missing')])
    assert summarize(project, '--min-sessions', 2, '--no-plots') == 0
    out = capsys.readouterr().out
    assert out.startswith('WARNING: no run record (selection_run.json)')
    assert 'selection.csv: file time ' in out and 'select: options unknown (no run record)' in out
    assert 'no modality required (no run record)' in out and '2 qualify now' not in out and '1 qualify now' in out
    assert 'To publish: mri-dicom-pipeline select --publish with select\'s options and --subjects' in out
    criteria = json.loads((only_folder(project) / 'criteria.json').read_text())
    assert criteria['run_record'] == {'present': False, 'matches': False}
    assert criteria['criteria']['resolved']['require_from'] == 'none'
    assert criteria['selection_csv']['time_from'] == 'file'


def test_a_record_that_does_not_match_is_ignored(project, capsys):
    six_study(project)
    with (project / 'Selected/selection.csv').open('ab') as f:
        f.write(b'\r\n')  # one more byte, the same rows
    assert summarize(project, *SIX_ARGS, '--no-plots') == 0
    out = capsys.readouterr().out
    assert out.startswith('WARNING: the run record does not match selection.csv (its SHA-256 differs)')
    assert 'select: options unknown (no run record)' in out and 'no modality required' in out
    assert 'selection.csv: file time ' in out
    criteria = json.loads((only_folder(project) / 'criteria.json').read_text())
    assert criteria['run_record'] == {'present': True, 'matches': False}


def test_an_unreadable_record_is_ignored(project, capsys):
    six_study(project)
    (project / 'Selected' / selection.RUN_RECORD).write_text('{not json')
    assert summarize(project, *SIX_ARGS, '--no-plots') == 0
    assert capsys.readouterr().out.startswith('WARNING: the run record (selection_run.json) cannot be read')


def test_dry_run_writes_nothing(project, capsys):
    six_study(project)
    before = tree_digest(project)
    assert summarize(project, *SIX_ARGS, '--dry-run') == 0
    out = capsys.readouterr().out
    assert tree_digest(project) == before and not (project / 'Selected/summary').exists()
    assert out.rstrip().endswith('Dry run: nothing was written; run without --dry-run to write the folder.')
    assert 'To publish' not in out and 'Wrote ' not in out and '\nResult\n' in out


BAD_FILES = {
    'missing': (None, 'selection.csv not found in the output root'),
    'column': ('subject_id,session,role,outcome\r\nS1,20160101,T1,selected\r\n', 'lacks the columns sessions'),
    'session': ('date', 'row 2: session is not a YYYYMMDD date'),
    'outcome': ('outcome', 'row 2: unknown outcome'),
    'role': ('role', 'row 2: unknown role'),
    'subject': ('subject', 'row 2: invalid subject_id'),
    'twice': ('twice', 'row 3: a second row for this session and modality'),
}


@pytest.mark.parametrize('case', sorted(BAD_FILES))
def test_bad_selection_csv_is_refused(project, capsys, case):
    content, message = BAD_FILES[case]
    good = row('S1', '20160101', 'selected')
    bad = {'date': dict(good, session='20161340'), 'outcome': dict(good, outcome='chosen'),
           'role': dict(good, role='T3'), 'subject': dict(good, subject_id='S 1'), 'twice': good}
    if content in bad:
        write_selection(project, [good, bad[content]] if content == 'twice' else [bad[content]])
    elif content:
        (project / 'Selected').mkdir(parents=True)
        (project / 'Selected/selection.csv').write_text(content, newline='')
    assert summarize(project) == 2
    err = capsys.readouterr().err
    assert message in err and '20161340' not in err and 'S 1' not in err
    assert not (project / 'Selected/summary').exists()


@pytest.mark.parametrize('args,message', [
    (('--min-sessions', 0), '--min-sessions must be 1 or more'),
    (('--min-interval', '9'), '--min-interval must be a number and a unit'),
    (('--max-interval=-1y',), '--max-interval must be a number and a unit'),
    (('--min-span', '1yr'), '--min-span must be a number and a unit'),
    (('--min-interval', '2y', '--max-interval', '1y'), '--min-interval is longer than --max-interval'),
    (('--sessions-from', '2020-02-30'), '--sessions-from must be a date'),
    (('--sessions-from', '20210101', '--sessions-to', '20200101'), '--sessions-from is after --sessions-to'),
    (('--require', ' , '), '--require needs at least one modality'),
    (('--require', 'T1,T3'), '--require: unknown modality T3'),
    (('--modalities', 'T1,T9'), '--modalities: unknown modality T9'),
    (('--dicom-root', 'elsewhere'), '--dicom-root is for the master data'),
    (('--dicom-root', 'a', '--nifti-root', 'b'), '--dicom-root and --nifti-root are for the master data'),
    (('--summary-root', 'Selected/elsewhere'), 'overlaps the output root'),
    (('--summary-root', 'Selected'), 'overlaps the output root')])
def test_bad_options_are_refused(project, capsys, args, message):
    six_study(project)
    args = [str(project / a) if a in ('Selected/elsewhere', 'Selected') else a for a in map(str, args)]
    assert summarize(project, *args) == 2
    assert message in capsys.readouterr().err
    assert not (project / 'Selected/summary').exists()


def test_a_summary_root_outside_the_select_folder(project, tmp_path, capsys):
    six_study(project)
    shared = tmp_path / 'shared summaries'
    assert summarize(project, *SIX_ARGS, '--summary-root', shared, '--no-plots') == 0
    out = capsys.readouterr().out
    assert re.search(r'\nWrote \d{8}_\d{6}/ in the --summary-root folder\.\n', out)
    assert '--subjects SUMMARY_ROOT/' in out and str(tmp_path) not in out
    assert len(list(shared.iterdir())) == 1 and not (project / 'Selected/summary').exists()
    assert summarize(project, '--summary-root', project / 'Selected/summary', '--no-plots') == 0
    assert len(folders(project)) == 1


# ---- staleness ---------------------------------------------------------------------------------------------------

def test_session_scope_and_a_stopped_select_are_warned(project, capsys):
    six_study(project, '--session', 'S100/20150301', '--session', 'S101/20150407')
    assert summarize(project, *SIX_ARGS, '--no-plots') == 0
    assert 'WARNING: select was limited to 2 uploads (--session): selection.csv holds only their sessions' in \
        capsys.readouterr().out
    rows = six_rows()
    write_selection(project, rows)
    write_record(project, '--modalities', 'T1', complete=False)
    assert summarize(project, *SIX_ARGS, '--no-plots') == 0
    assert 'WARNING: select was stopped before it finished' in capsys.readouterr().out


def history(project, *runs):
    (project / 'Reports').mkdir(exist_ok=True)
    with (project / 'Reports/run_history.csv').open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=reports.HISTORY_FIELDS, extrasaction='ignore')
        writer.writeheader()
        for run_id, stage, completed in runs:
            writer.writerow({'run_id': run_id, 'stage': stage, 'outcome': 'ok', 'completed': completed})


def test_later_prepare_or_convert_work_is_warned(project, capsys):
    six_study(project)
    record = json.loads((project / 'Selected' / selection.RUN_RECORD).read_text())
    stamp = datetime.strptime(record['run_id'][:15], '%Y%m%d_%H%M%S')
    later, earlier = (stamp + timedelta(hours=1)).strftime('%Y%m%d_%H%M%S'), \
        (stamp - timedelta(days=1)).strftime('%Y%m%d_%H%M%S')
    (project / 'Reports').mkdir()
    assert summarize(project, *SIX_ARGS, '--no-plots') == 0
    out = capsys.readouterr().out
    assert 'since select: prepare and convert not checked (no run history); overrides file unchanged' in out
    history(project, (later + '_aaaaaaaa', 'convert', 0), (earlier + '_bbbbbbbb', 'prepare', 5),
            (later + '_cccccccc', 'select', 9))
    assert summarize(project, *SIX_ARGS, '--no-plots') == 0
    out = capsys.readouterr().out
    assert 'WARNING' not in out and 'since select: no prepare or convert work; overrides file unchanged' in out
    history(project, (later + '_aaaaaaaa', 'convert', 3), (later + '_dddddddd', 'prepare', 1))
    assert summarize(project, *SIX_ARGS, '--no-plots') == 0
    out = capsys.readouterr().out
    assert out.startswith('WARNING: prepare or convert did work after this select (2 runs in the run history)')
    assert 'since select: 2 prepare or convert runs did work' in out
    # A select folder's run writes no history row: the run history holds the two rows written above.
    assert len(table(project / 'Reports/run_history.csv')) == 2


def test_a_changed_overrides_file_is_warned(project, tmp_path, capsys):
    """After a review --apply the counts are out of date: the record keeps the overrides file's SHA-256."""
    (project / 'Reports').mkdir()
    overrides = project / 'selection_overrides.csv'
    header = 'subject_id,session,role,action,candidate_id\n'
    for before, after in ((None, None), (None, header), (header, None), (header, header + 'S100,20150301,T1,none,\n'),
                          (header, header)):
        overrides.unlink(missing_ok=True)
        if before is not None:
            overrides.write_text(before)
        six_study(project)
        overrides.unlink(missing_ok=True)
        if after is not None:
            overrides.write_text(after)
        assert summarize(project, *SIX_ARGS, '--no-plots') == 0
        out = capsys.readouterr().out
        if before == after:
            assert 'overrides file unchanged' in out and 'WARNING' not in out, (before, after)
        else:
            assert out.startswith('WARNING: the overrides file changed after this select (a review --apply?)'), \
                (before, after)
            assert 'overrides file changed' in out
    outside = tmp_path / 'decisions_elsewhere.csv'
    outside.write_text(header)
    six_study(project, '--overrides', outside)
    assert summarize(project, *SIX_ARGS, '--no-plots') == 0
    assert 'overrides file not checked (outside the project)' in capsys.readouterr().out


# ---- the lock ------------------------------------------------------------------------------------------------------

HOLD = '''
import sys
from mri_dicom_pipeline import config, locks
phase = sys.argv[1]
cfg = config.configure(config.config_parser(phase).parse_args(sys.argv[2:]), phase)
with locks.RootLocks(cfg.lock_roots, phase, 'HOLDER-RUN'):
    print('locked', flush=True)
    sys.stdin.read()
'''


def test_a_select_folder_takes_no_lock_and_never_blocks_select(project, capsys):
    """While select holds its lock on the select folder (and the project's roots), summarize --output-root runs; it
    leaves no lock or owner file in a folder no select ran in."""
    from mri_dicom_pipeline import locks
    six_study(project)
    assert not (project / 'Selected' / locks.LOCK_NAME).exists()
    assert summarize(project, '--no-plots') == 0
    assert sorted(p.name for p in (project / 'Selected').iterdir()) == ['selection.csv', 'selection_run.json',
                                                                       'summary']
    child = subprocess.Popen([sys.executable, '-c', HOLD, 'select', '--project-root', str(project)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=child_env())
    try:
        assert child.stdout.readline().strip() == 'locked'
        owner = (project / 'Selected' / locks.OWNER_NAME).read_bytes()
        capsys.readouterr()
        assert summarize(project, *SIX_ARGS, '--no-plots') == 0
        assert 'HOLDER-RUN' not in capsys.readouterr().err
        assert (project / 'Selected' / locks.OWNER_NAME).read_bytes() == owner  # still the holder's
        with pytest.raises(locks.LockBusy):
            with locks.RootLocks([project / 'Selected'], 'select', 'SECOND'):
                pass
    finally:
        child.stdin.close()
        child.wait(timeout=30)
    assert len(folders(project)) == 2


def test_a_selection_csv_replaced_while_it_is_read_stops_the_run(project, monkeypatch, capsys):
    six_study(project)
    read_record = derivative.read_record

    def replaced(output):
        found = read_record(output)
        write_selection(project, six_rows()[:-1])  # another select run replaces selection.csv now
        return found

    monkeypatch.setattr(derivative, 'read_record', replaced)
    assert summarize(project, *SIX_ARGS) == 2
    assert derivative.CHANGED in capsys.readouterr().err
    assert not (project / 'Selected/summary').exists()


# ---- the files and the publish command -----------------------------------------------------------------------------

def test_the_subject_list_takes_selects_subject_column(project, capsys):
    six_study(project, '--subject-column', 'ID')
    assert summarize(project, *SIX_ARGS, '--no-plots') == 0
    path = only_folder(project) / 'data/qualifying_subjects.csv'
    assert path.read_text(encoding='utf-8').splitlines()[0] == 'ID'
    assert selection.load_subjects(path, 'ID') == {'S100', 'S104'}
    assert '--subject-column ID' in capsys.readouterr().out


def test_nobody_qualifying_has_nothing_to_publish(project, capsys):
    six_study(project)
    assert summarize(project, '--min-sessions', 4, '--no-plots') == 0
    out = capsys.readouterr().out
    assert out.rstrip().endswith('Nothing to publish: no subject qualifies now.') and 'To publish' not in out
    path = only_folder(project) / 'data/qualifying_subjects.csv'
    assert path.read_text(encoding='utf-8').splitlines() == ['subject_id']
    assert summarize(project, *SIX_ARGS, '--no-data', '--no-plots') == 0
    out = capsys.readouterr().out
    assert out.rstrip().endswith('Nothing to publish from this run: --no-data left out '
                                 'data/qualifying_subjects.csv.')
    assert not (folders(project)[-1] / 'data').exists()


def test_the_publish_command_repeats_every_option_that_affects_a_decision(project, tmp_path, capsys):
    profile = project / 'profiles/t1.json'
    profile.parent.mkdir(parents=True)
    profile.write_text('{"roles": {"T1": {"min_extent_mm": null}}}')
    decisions = project / 'review/decisions_t1.csv'
    decisions.parent.mkdir()
    decisions.write_text('subject_id,session,role,action,candidate_id\n')
    six_study(project, '--profile', profile, '--overrides', decisions, '--subject-column', 'ID', '--bids',
              '--field-strength', '1.5,3', '--manufacturer', 'ge', '--isotropic', '--no-fallback',
              '--min-directions', 30)
    assert summarize(project, *SIX_ARGS, '--no-plots') == 0
    out = capsys.readouterr().out
    command = out.rstrip().splitlines()[-1]
    assert command.startswith('To publish: mri-dicom-pipeline select --publish --output-root NEW_ROOT --bids '
                              '--profile profiles/t1.json --overrides review/decisions_t1.csv --subject-column ID '
                              '--modalities T1 --3d-only --isotropic --max-voxel-mm 1.2 --min-directions 30 '
                              '--no-fallback --field-strength 1.5,3 --manufacturer ge --complete-only --subjects '
                              'OUTPUT_ROOT/summary/'), command
    assert command.endswith('/data/qualifying_subjects.csv')
    select_line = next(l for l in out.splitlines() if l.startswith('select: '))
    assert select_line == ('select: T1 only; 3D only, isotropic voxels, native voxels <= 1.2 mm, preferred tiers '
                           'only, 1.5 or 3 T scanners, GE scanners; profile multimodal v1 from a file; all subjects; '
                           'reports only, BIDS layout')
    # Files outside the project become placeholders; default files and columns are left out.
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    (elsewhere / 't1.json').write_text(profile.read_text())
    (elsewhere / 'decisions.csv').write_text(decisions.read_text())
    six_study(project, '--profile', elsewhere / 't1.json', '--overrides', elsewhere / 'decisions.csv')
    assert summarize(project, *SIX_ARGS, '--no-plots') == 0
    command = capsys.readouterr().out.rstrip().splitlines()[-1]
    assert '--profile PROFILE_FILE --overrides OVERRIDES_FILE --modalities T1 ' in command
    assert str(tmp_path) not in command and '--bids' not in command and '--subject-column' not in command
    (project / 'selection_overrides.csv').write_text(decisions.read_text())  # select refuses a missing one
    six_study(project, '--overrides', project / 'selection_overrides.csv')
    assert summarize(project, *SIX_ARGS, '--no-plots') == 0
    assert '--overrides' not in capsys.readouterr().out


def test_criteria_json_holds_no_path(project, tmp_path, capsys):
    six_study(project)
    assert runner.main('summarize', ['--project-root', str(project), '--output-root', str(project / 'Selected'),
                                     '--report-root', str(project / 'Reports'), *map(str, SIX_ARGS)]) == 0
    folder = only_folder(project)
    criteria = json.loads((folder / 'criteria.json').read_text())
    assert list(criteria) == ['package_version', 'run_id', 'data_set', 'given', 'resolved', 'plots', 'data',
                              'protocol_names', 'protocol_check', 'selection_csv', 'selection_volumes_csv',
                              'run_record', 'warnings', 'criteria']  # 0.30.0: protocol_check
    assert criteria['protocol_names'] == {'name_fields': ['SeriesDescription', 'ProtocolName'], 'top_names': 20,
                                          'shared_copy_folds_names_used_by_fewer_than': 5}  # 0.28.0
    assert criteria['data_set'] == 'derivative'
    assert criteria['given'] == {'modalities': None, 'visits_from': None, 'visits_to': None, 'no_plots': False,
                                 'no_data': False, 'roots_given': ['output_root', 'project_root', 'report_root'],
                                 'data_name': None}
    assert criteria['criteria'] == {
        'given': {'require': None, 'min_visits': 2, 'min_interval': '9m', 'max_interval': '15m', 'min_span': None},
        'resolved': {'require': ['T1'], 'require_from': 'select', 'min_visits': 2, 'min_interval_days': 273,
                     'max_interval_days': 457, 'min_span_days': None}}
    assert criteria['selection_csv']['sha256'] == hashlib.sha256(
        (project / 'Selected/selection.csv').read_bytes()).hexdigest()
    assert criteria['selection_volumes_csv'] == {'read': False, 'rows': 0, 'matches': None}
    assert criteria['run_record']['matches'] and criteria['run_record']['scope']['modalities'] == ['T1']
    assert criteria['data'] == {'written': True, 'files': ['data/sessions.csv', 'data/scans.csv', 'data/subjects.csv',
                                                          'data/protocol_names.csv', 'data/protocol_names.txt',
                                                          *(f'data/{name}' for name in CHECK_FILES),
                                                          'data/qualifying_subjects.csv']}
    for path in (p for p in folder.rglob('*') if p.is_file()):  # the plots, their tables and data/ too
        data = path.read_bytes()
        for root in (tmp_path, project):
            for spelling in (str(root), root.as_posix()):
                assert spelling.encode('utf-8') not in data, path.name


def three_thousand_visits(project, left_out=()):
    """1,000 subjects with 3 visits, every modality listed (45,000 rows); a T1 selected at every visit, 3D for every
    tenth subject and 2D for the others (0.13.0), so 3D T1's timeline has 100 lanes, and no other set has any.
    left_out (0.16.0): modalities select did not list (--modalities the others), with no rows."""
    roles = [role for role in rules.REPORT_ROLES if role not in left_out]
    rows = []
    for s in range(1000):
        for k in range(3):
            session = label(date(2015, 1, 1) + timedelta(days=(s % 300) + 400 * k))
            rows += visit_rows(f'S{s:04d}', session, {role: 'selected' if role == 'T1' else 'missing'
                                                      for role in roles},
                               acq='3D' if s % 10 == 0 else '2D')
    write_selection(project, rows)
    write_record(project, *(['--modalities', ','.join(roles)] if left_out else []))


def test_three_thousand_visits_take_seconds(project, capsys):
    """The 3,000 visits with no plots, their data/ files included; and one subject with 1,000 visits. The summary
    takes about 1 s alone and up to 10 s in CI's parallel coverage run, beside three other workers; its bound leaves
    room for that, and still fails a run that takes minutes."""
    three_thousand_visits(project)
    started = time.monotonic()
    assert summarize(project, '--require', 'T1', '--min-sessions', 2, '--min-interval', '9m', '--max-interval', '15m',
                     '--no-plots') == 0
    assert time.monotonic() - started < 30
    assert '1000 qualify now' in capsys.readouterr().out
    days = sorted(random.Random(1).sample(range(40000), 1000))
    started = time.monotonic()
    found, _ = chain.best_chain(days, 2, 273, None, 0)
    assert found and time.monotonic() - started < 10


def test_the_plots_of_three_thousand_visits_take_less_than_two_minutes(project, capsys):
    """Measured at 7 s alone and 26 s inside the full suite for cohort's plots (34 timeline pages); the bound leaves
    room for slower machines and CI's coverage run. Every subject qualifies, so the timelines hold the same lanes.
    0.12.1 draws the 34 pages twice, in plots/ and with the subject IDs in data/, writing each PDF taking most of the
    time: the test went from 15 s to 32 s alone on a laptop; CI's parallel coverage run took 12 s to 49 s. 0.13.0
    adds a timeline per scan set, and writing a page costs its lanes' labels, not its cells: with every subject's
    3D T1, 3D T1's timeline was 34 more pages twice, and the test took 85 s beside three other workers on a laptop.
    So every tenth subject has a 3D T1 (three_thousand_visits): the timelines keep their 34 pages, and 3D T1's has 4,
    in plots/ and in data/; the other sets have no subject. It took 28 s alone on the same laptop. 0.15.0: select
    listed every modality, so the seven-modality timeline was drawn too, its 1,000 lanes on 56 pages of 18, in plots/
    and in data/: 37 s alone on a laptop, and in CI 44 s to 72 s on nine jobs and 97 s on one. 0.16.0: select leaves
    QSM out, so the seven-modality timeline is skipped (its drawing and its skip are tested elsewhere), and
    select_outcomes is drawn, a bar for each of the 14 modalities select listed. 0.17.0: the timelines are still drawn
    twice, into plots/ with the IDs on calendar years and into plots/deidentified/, and every other plot is drawn once
    and copied: 43.5 s alone on a laptop before the change."""
    pytest.importorskip('matplotlib')
    three_thousand_visits(project, left_out=('QSM',))
    started = time.monotonic()
    assert summarize(project, '--require', 'T1', '--min-sessions', 2, '--min-interval', '9m', '--max-interval',
                     '15m') == 0
    assert time.monotonic() - started < 120
    out = capsys.readouterr().out
    assert 'Plots: 21 written in plots/ (subject IDs and session dates; timelines: 2 PDFs, 38 pages), 21 in ' \
           'plots/deidentified/ to share' in out
    assert 'seven-modality timeline (select did not list all seven modalities)' in out
    folder = only_folder(project)
    assert (folder / 'plots/select_outcomes.png').read_bytes() == (
        folder / 'plots/deidentified/select_outcomes.png').read_bytes()
    assert sorted(p.name for p in (folder / 'data').iterdir()) == sorted(
        ['qualifying_subjects.csv', 'scans.csv', 'subjects.csv', 'sessions.csv', 'protocol_names.csv',
         'protocol_names.txt', *CHECK_FILES])
    assert len(table(folder / 'tables/select_outcomes.csv')) == 14 * len(summary.OUTCOME_ORDER)


# ---- the plots ---------------------------------------------------------------------------------------------------

def pdf_pages(path):
    return len(re.findall(rb'/Type\s*/Page\b(?!s)', path.read_bytes()))


def pdf_page_sizes(path):
    """Each PDF page's (width, height) in points."""
    return [(float(w), float(h)) for w, h in
            re.findall(rb'/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)\s*\]', path.read_bytes())]


def png_size(path):
    from test_summarize import png_chunks
    ihdr = png_chunks(path)[0][1]
    return int.from_bytes(ihdr[:4], 'big'), int.from_bytes(ihdr[4:8], 'big')


def lane_labels(found, name, ids=()):
    """A timelines page's lane labels: "row N", or the subject IDs given (the copy with IDs: plots/'s since 0.17.0,
    data/'s from 0.12.1 to 0.16.1)."""
    return [t for figure, texts in found if figure == name for t, _ in texts if t.startswith('row ') or t in ids]


def test_the_six_subject_study_plots(project, monkeypatch, capsys):
    """20 files: the 7 study plots, select_outcomes (0.16.0), the timelines of every subject (grouped by result: S100
    and S104 qualify, rows 1 and 5, then S102 after review, row 3, then S101 and S105 by their intervals, then S103
    with too few visits), 3D T1's timeline (0.13.0), the overview, funnel, sensitivity and qualifying gaps, and the 4
    plots of the chain visits. 0.17.0: in plots/, the timelines labelled by subject ID, and in plots/deidentified/,
    labelled "row N", every other plot a copy of plots/'s; data/ holds no figure. With --no-data,
    plots/deidentified/ is the same and plots/ holds no timeline."""
    pytest.importorskip('matplotlib')
    from test_summarize import plot_folders, text_artists
    found = text_artists(monkeypatch)
    six_study(project)
    assert summarize(project, *SIX_ARGS) == 0
    folder = only_folder(project)
    assert sorted(p.name for p in folder.iterdir()) == ['criteria.json', 'data', 'plots', 'summary.txt', 'tables']
    drawn = list(STUDY_TABLES + CRITERIA_TABLES)
    files = sorted([f'{name}.png' for name in drawn] + TIMELINE_FILES)
    assert plot_folders(folder) == (files, files)
    assert sorted(p.stem for p in (folder / 'tables').iterdir()) == sorted(STUDY_TABLES + CRITERIA_TABLES + NAME_TABLES)
    assert [p.name for p in (folder / 'data').iterdir() if p.suffix != '.csv'] == ['protocol_names.txt']  # 0.28.0
    assert pdf_pages(folder / 'plots/deidentified/timelines.pdf') == 1
    assert lane_labels(found, 'deidentified/timelines.pdf page 1') == [
        'row 1', 'row 5', 'row 3', 'row 2', 'row 6', 'row 4']
    # 0.12.1: the copy with IDs (plots/'s since 0.17.0), the same page labelled with the subject IDs of those rows.
    ids = [f'S10{k}' for k in range(6)]
    assert lane_labels(found, 'timelines.pdf page 1', ids) == ['S100', 'S104', 'S102', 'S101', 'S105', 'S103']
    assert lane_labels(found, 'timelines_p1.png', ids) == lane_labels(found, 'timelines.pdf page 1', ids)
    assert pdf_pages(folder / 'plots/timelines.pdf') == 1
    assert pdf_page_sizes(folder / 'plots/timelines.pdf') == pdf_page_sizes(folder / 'plots/deidentified/timelines.pdf')
    assert png_size(folder / 'plots/timelines_p1.png') == png_size(folder / 'plots/deidentified/timelines_p1.png')
    page = '\n'.join(t for name, texts in found if name == 'deidentified/timelines.pdf page 1' for t, _ in texts)
    assert 'lanes 1-6 of 6: 2 subjects who qualify now, then 1 who could after review, then 3 who do not' in page
    assert 'intervals' in page.split('\n') and 'too few sessions' in page.split('\n')
    # 0.10.1: one page of 6 lanes is shorter than a full page (11 inches, 1,650 px), in the PDF and the PNG alike.
    (width, height), = pdf_page_sizes(folder / 'plots/deidentified/timelines.pdf')
    png_width, png_height = png_size(folder / 'plots/deidentified/timelines_p1.png')
    assert width == 720 and png_width == 1500 and png_height < 1650 * 0.6 and abs(png_height - height / 72 * 150) < 1
    # 0.10.1: S100's chain spans 730 days and S104's 320, and S105 follows up 2,200 days with no chain: the steps
    # end at 2.5 years, one past 2.25 (821 days), where both lines are 0, no longer at 6.25.
    sensitivity = table(folder / 'tables/sensitivity.csv')
    assert [(r['kind'], r['min_span_years'], r['sessions_2'], r['sessions_3']) for r in sensitivity[-4:]] == [
        ('line', '2.0', '1', '1'), ('line', '2.25', '0', '0'), ('line', '2.5', '0', '0'), ('marker', '0.0', '2', '')]
    assert len(sensitivity) == 12
    overview = table(folder / 'tables/overview.csv')
    # By group, then by span: S100's chain spans 2.0 years and S104's 0.9; S105 follows up 6.0 years, S101 0.5.
    assert [(r['row'], r['group']) for r in overview] == [
        ('1', 'qualifies'), ('5', 'qualifies'), ('3', 'after review'), ('6', 'intervals'), ('2', 'intervals'),
        ('4', 'too few sessions')]
    assert [(r['step'], r['subjects']) for r in table(folder / 'tables/funnel.csv')] == [
        ('subjects in scope', '6'), ('with a qualifying session', '6'), ('with 2+ qualifying sessions', '4'),
        ('with each gap 9m to 15m', '2'), ('qualify now', '2'), ('up to, after review', '3')]
    assert [tuple(r.values()) for r in table(folder / 'tables/chain_quality.csv') if r['sessions'] != '0'] == [
        ('T1', '3D <=1.0 mm', '5', '100.0')]  # S100's chain is its three visits, S104's its last two
    texts = [t for name, figure in found if not name.startswith('timelines') for t, _ in figure]
    joined = '\n'.join(texts)
    assert 'Select: T1 only; 3D only, native voxels <= 1.2 mm; profile multimodal v1; all subjects; reports only' in \
        joined
    assert 'Included: Selected cohort; 6 subjects with 15 sessions' in joined
    assert 'counted: the scans select chose or kept' not in joined  # summary.txt's line only (0.24.0)
    assert '"row N" is the subject\'s row in subjects.csv' in texts
    copy = [t for name, figure in found if name == 'timelines.pdf page 1' for t, _ in figure]
    assert 'Lanes are labelled by subject ID; plots/deidentified/timelines.pdf is the copy to share' in copy
    assert '"row N" is the subject\'s row in subjects.csv' not in copy
    found.clear()
    assert summarize(project, *SIX_ARGS, '--no-data') == 0
    assert 'Plots: 17 written in plots/ (no subject IDs or dates: --no-data), 21 in plots/deidentified/ to share ' \
           f'(timelines: 2 PDFs, 2 pages), with their tables in tables/{SIX_SET_SKIPS}\n' in capsys.readouterr().out
    folder = folders(project)[-1]
    assert plot_folders(folder) == (sorted(f'{name}.png' for name in drawn), files)
    assert not (folder / 'data').exists() and not [name for name, _ in found if name.startswith('timelines')]


def test_thirty_five_subjects_take_two_timeline_pages(project, monkeypatch, capsys):
    """30 lanes a page: the subjects who qualify now, then those who could after review, each in subjects.csv
    order."""
    pytest.importorskip('matplotlib')
    from test_summarize import text_artists
    found = text_artists(monkeypatch)
    rows = []
    for s in range(35):
        first = date(2016, 1, 4) + timedelta(days=s)
        rows += [row(f'S{s:03d}', label(first), 'selected'),
                 row(f'S{s:03d}', label(first + timedelta(days=365)), 'review_required' if s % 7 == 3 else 'selected')]
    write_selection(project, rows)
    write_record(project, '--modalities', 'T1', n_rows=len(rows))
    assert summarize(project, *SIX_ARGS) == 0
    assert '30 qualify now; up to 35 could qualify after review (5 more)' in capsys.readouterr().out
    folder = only_folder(project)
    shared = folder / 'plots/deidentified'
    assert pdf_pages(shared / 'timelines.pdf') == 2
    # 0.10.1: page 1 is a full page, 10 by 11 inches; page 2, of 5 lanes, is as wide and shorter.
    (width, height), (width_2, height_2) = pdf_page_sizes(shared / 'timelines.pdf')
    assert (width, height) == (720, 792) and width_2 == 720 and height_2 < 792 / 2
    assert png_size(shared / 'timelines_p1.png') == (1500, 1650)
    after = [s for s in range(35) if s % 7 == 3]
    order = [f'row {s + 1}' for s in range(35) if s not in after] + [f'row {s + 1}' for s in after]
    assert lane_labels(found, 'deidentified/timelines.pdf page 1') == order[:30] == lane_labels(
        found, 'deidentified/timelines_p1.png')
    assert lane_labels(found, 'deidentified/timelines.pdf page 2') == order[30:]
    # 0.12.1: the copy with IDs (plots/'s since 0.17.0), the same two pages labelled with the subject IDs; nothing
    # says "row N".
    ids = [f'S{s:03d}' for s in range(35)]
    by_id = [f'S{s:03d}' for s in range(35) if s not in after] + [f'S{s:03d}' for s in after]
    assert lane_labels(found, 'timelines.pdf page 1', ids) == by_id[:30] == lane_labels(found, 'timelines_p1.png', ids)
    assert lane_labels(found, 'timelines.pdf page 2', ids) == by_id[30:]
    assert pdf_page_sizes(folder / 'plots/timelines.pdf') == pdf_page_sizes(shared / 'timelines.pdf')
    assert not [t for name, texts in found if name.startswith('timelines') for t, _ in texts if t.startswith('row ')]
    page_two = [t for name, texts in found if name == 'deidentified/timelines.pdf page 2' for t, _ in texts]
    assert 'Subject timelines: page 2 of 2' in page_two
    assert any(t.startswith('lanes 31-35 of 35: 30 subjects who qualify now, then 5 who could after review;')
               for t in '\n'.join(page_two).split('\n'))


def test_a_select_folders_timeline_per_scan_set(project, monkeypatch, capsys):
    """0.13.0: on the six-subject study (select listed T1 only), 3D T1's timeline: every subject has a visit with a
    selected 3D T1, so its 6 lanes are rows 1 to 6 in subjects.csv order, not grouped, with no chain line; each lane's
    label its visits with the set and their span. Its boxes, from the drawn patches: the 13 visits with a selected 3D T1
    filled. 0.17.0: only the visits with the set are drawn, so S102's scan waiting for review (a gray box until
    0.16.1), S103's visit with no eligible candidate and S104's visit not converted yet (a circle until 0.16.1) are not.
    Its legend is unchanged: selected, selected, 2D, waiting for review and not converted yet. The five other sets'
    timelines are skipped, select having listed T1 only. In plots/ the same, labelled by subject ID (0.17.0; in data/
    until 0.16.1), on calendar years."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import style, timelines
    from test_plots import timeline_boxes
    from test_summarize import text_artists
    found = text_artists(monkeypatch)
    saved, pdf = {}, style.save_pdf

    def keep(figures, path):
        saved[f'{Path(path).parent.name}/{Path(path).name}'] = figures
        pdf(figures, path)

    monkeypatch.setattr(style, 'save_pdf', keep)
    six_study(project)
    assert summarize(project, *SIX_ARGS) == 0
    out = capsys.readouterr().out
    assert SIX_PLOTS + '\n' in out
    folder = only_folder(project)
    for sub in ('plots', 'plots/deidentified'):
        assert sorted(p.name for p in (folder / sub).iterdir() if p.name.startswith('timelines')) == sorted(
            TIMELINE_FILES), sub
    page = [t for name, texts in found if name == 'deidentified/timelines_t1.pdf page 1' for t, _ in texts]
    assert 'Subject timelines, 3D T1: page 1 of 1' in page
    assert [t for t in page if t.startswith('row ')] == [f'row {k}' for k in range(1, 7)]
    assert [t for t in page if 'with the set ·' in t] == [
        '3 sessions with the set · 2.0 y', '2 sessions with the set · 0.5 y', '1 session with the set · 0.0 y',
        '1 session with the set · 0.0 y', '3 sessions with the set · 1.4 y', '3 sessions with the set · 6.0 y']
    legend = ['T1', 'selected', 'selected, 2D', 'waiting for review', 'not converted yet']
    assert [t for t in page if t in legend] == legend
    assert not {'Lines:', 'qualifying chain', 'chain once reviews are done (up to)'} & set(page)
    assert "Select: T1 only; 3D only, native voxels <= 1.2 mm; profile multimodal v1; all subjects; reports only" in \
        '\n'.join(page)
    for sub in ('deidentified', 'plots'):
        (fig,) = saved[f'{sub}/timelines_t1.pdf']
        boxes = timeline_boxes(fig)
        assert {state: len(found_) for state, found_ in boxes.items()} == {'filled': 13}, sub
        assert not [line for line in fig.axes[0].get_lines() if line.get_marker() == 'o'], sub
    assert timelines.REVIEW not in {face for found_ in boxes.values() for *_, face, _ in found_}
    copy = [t for name, texts in found if name == 'timelines_t1.pdf page 1' for t, _ in texts]
    assert [t for t in copy if t.startswith('S10')] == [f'S10{k}' for k in range(6)]
    assert 'Lanes are labelled by subject ID; plots/deidentified/timelines_t1.pdf is the copy to share' in copy
    assert [t for t in copy if 'with the set ·' in t] == [t for t in page if 'with the set ·' in t]
    assert json.loads((folder / 'criteria.json').read_text())['data']['files'] == [
        'data/sessions.csv', 'data/scans.csv', 'data/subjects.csv', 'data/protocol_names.csv',
        'data/protocol_names.txt', *(f'data/{name}' for name in CHECK_FILES), 'data/qualifying_subjects.csv']


SEVEN = ('T1', 'T1_POST', 'T2', 'FLAIR', 'DWI', 'SWI', 'QSM')


def test_a_select_folder_that_listed_all_seven_draws_the_seven_modality_timeline(project, monkeypatch, capsys):
    """0.15.0: select listed all seven modalities, so the seven-modality timeline is drawn, right after timelines.pdf,
    with a select folder's cells: filled for a chosen scan, hollow for a chosen 2D scan, gray for one waiting for
    review, no box when missing, and a circle for a visit not converted yet. S1's first visit: T1 3D, FLAIR and T2 2D,
    DWI, SWI waiting for review, no QSM, T1_POST 3D; its second: T1 and FLAIR 3D, T1_POST waiting for review; its
    third not converted yet. S2: its T1 waiting for review and its FLAIR chosen. In plots/ the same, by subject ID on
    calendar years (0.17.0; in data/ until 0.16.1), and in plots/deidentified/ by "row N". Its
    legend names the seven, then the review box and the circle. The other sets select can't count are skipped as
    before; 3D T1 + FLAIR + T1_POST is drawn, S1's first visit having it. 0.16.1: every cell in its modality's colour,
    in the seven-modality timeline and in timelines.pdf (T1 and FLAIR), and each review box outlined in INK2."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import style, timelines
    from test_plots import drawn_cells, timeline_boxes
    from test_summarize import text_artists
    found = text_artists(monkeypatch)
    saved, pdf = {}, style.save_pdf

    def keep(figures, path):
        saved[f'{Path(path).parent.name}/{Path(path).name}'] = figures
        pdf(figures, path)

    monkeypatch.setattr(style, 'save_pdf', keep)
    outcomes = {('S1', '20160104'): {'T1': ('selected', '3D'), 'FLAIR': ('selected', '2D'), 'T2': ('selected', '2D'),
                                     'DWI': ('selected', '3D'), 'SWI': ('review_required', ''),
                                     'T1_POST': ('selected', '3D')},
                ('S1', '20170104'): {'T1': ('selected', '3D'), 'FLAIR': ('selected', '3D'),
                                     'T1_POST': ('review_required', '')},
                ('S1', '20180104'): {m: ('source_not_ready', '') for m in SEVEN},
                ('S2', '20160204'): {'T1': ('review_required', ''), 'FLAIR': ('selected', '3D')}}
    rows = []
    for (subject, session), own in outcomes.items():
        for m in SEVEN:
            outcome, acq = own.get(m, ('missing', ''))
            rows.append(row(subject, session, outcome, role=m, acq=acq or '3D'))
    write_selection(project, rows)
    write_record(project, '--modalities', ','.join(SEVEN), n_rows=len(rows))
    assert summarize(project) == 0
    out = capsys.readouterr().out
    # timelines.pdf, the seven-modality timeline, and five sets' (S1's first visit has all but SWI's and QSM's)
    assert 'seven-modality timeline (' not in out
    assert '(subject IDs and session dates; timelines: 7 PDFs, 7 pages)' in out
    folder = only_folder(project)
    for sub in ('plots', 'plots/deidentified'):
        assert {'timelines_modalities.pdf', 'timelines_modalities_p1.png'} <= {p.name for p in (folder / sub).iterdir()}
    page = [t for name, texts in found if name == 'deidentified/timelines_modalities.pdf page 1' for t, _ in texts]
    assert 'Subject timelines, seven modalities: page 1 of 1' in page
    assert [t for t in page if t.startswith('row ')] == ['row 1', 'row 2']
    assert [t for t in page if ' · ' in t] == ['2 sessions · 2.0 y', '1 session · 0.0 y']
    legend = ['T1', 'FLAIR', 'T2', 'DWI', 'SWI', 'QSM', 'T1_POST', 'waiting for review', 'not converted yet']
    assert [t for t in page if t in legend] == legend
    (fig,) = saved['deidentified/timelines_modalities.pdf']
    # the rows top to bottom, each in its modality's colour (0.16.1)
    c = [style.MODALITY_COLORS[m] for m in ('T1', 'FLAIR', 'T2', 'DWI', 'SWI', 'QSM', 'T1_POST')]
    gray = timelines.REVIEW
    assert drawn_cells(fig) == {
        (2, 0.0): [('filled', c[0]), ('hollow', c[1]), ('hollow', c[2]), ('filled', c[3]), ('review', gray),
                   ('filled', c[6])],
        (2, 1.0): [('filled', c[0]), ('filled', c[1]), ('review', gray)],
        (1, 0.0): [('review', gray), ('filled', c[1])]}
    circles = [line for line in fig.axes[0].get_lines() if line.get_marker() == 'o']
    assert [list(line.get_xdata()) for line in circles] == [[2.0]]
    # 0.16.1: timelines.pdf's default cells, T1 and FLAIR, in their modalities' colours, as in the seven-modality
    # timeline; each review box with its INK2 outline, in both copies (0.17.0: plots/ on calendar years, so its
    # boxes are compared lane by lane, in date order).
    blue, green = style.MODALITY_COLORS['T1'], style.MODALITY_COLORS['FLAIR']
    cells = {(2, 0.0): [('filled', blue), ('hollow', green)], (2, 1.0): [('filled', blue), ('filled', green)],
             (1, 0.0): [('review', gray), ('filled', green)]}
    for sub in ('deidentified', 'plots'):
        (main,) = saved[f'{sub}/timelines.pdf']
        found_cells = drawn_cells(main)
        assert [found_cells[key] for key in sorted(found_cells)] == [cells[key] for key in sorted(cells)], sub
        assert {(face, edge) for *_, face, edge in timeline_boxes(main)['review']} == {(gray, style.INK2)}, sub
    assert drawn_cells(saved['deidentified/timelines.pdf'][0]) == cells
    copy = [t for name, texts in found if name == 'timelines_modalities.pdf page 1' for t, _ in texts]
    assert [t for t in copy if t in ('S1', 'S2')] == ['S1', 'S2']
    assert '\n3D T1 + FLAIR + T1_POST at one session, 1 of 2 subjects (50%), 1 session\n' in out
    assert 'timelines_t1_flair_t1post.pdf' in {p.name for p in (folder / 'plots').iterdir()}


def test_select_outcomes_draws_the_availability_block_and_the_master_plots_are_not_built(project, monkeypatch,
                                                                                       capsys):
    """0.16.0, the six-subject study: select_outcomes, after the study plots, has a row for every outcome of T1 (the
    one modality select listed), zeros included, its visits those of the Availability block, its percents of the
    evaluated visits; the review in the review gray. pipeline_status, date_gaps and the problem timeline are the
    master data's: no table, no figure, no word of the Plots line, and no held, why line."""
    six_study(project)
    found = []
    if plots.available():
        from test_summarize import text_artists
        found = text_artists(monkeypatch)
    assert summarize(project, *SIX_ARGS) == 0
    out = capsys.readouterr().out
    assert '\n  T1              12 selected, 1 selected_fallback, 1 review_required, 1 no_eligible_candidate\n' in out
    folder = only_folder(project)
    rows = table(folder / 'tables/select_outcomes.csv')
    assert [(r['modality'], r['outcome'], r['sessions'], r['percent']) for r in rows] == [
        ('T1', 'selected', '12', '80.0'), ('T1', 'selected_fallback', '1', '6.7'), ('T1', 'kept_all', '0', '0.0'),
        ('T1', 'review_required', '1', '6.7'), ('T1', 'no_eligible_candidate', '1', '6.7'),
        ('T1', 'missing', '0', '0.0'), ('T1', 'session_excluded', '0', '0.0')]
    names = {p.stem for p in (folder / 'tables').iterdir()} | {p.stem for p in (folder / 'plots').glob('*')
                                                               if (folder / 'plots').exists()}
    assert not names & {'pipeline_status', 'date_gaps', 'timelines_problems', 'timelines_problems_p1'}
    assert 'held, why' not in out and 'once fixed' not in out
    plots_words = next(line for line in out.split('\n') if line.startswith(('Plots:', 'plots skipped')))
    assert not [w for w in ('pipeline status', 'date gaps', 'problem timeline') if w in plots_words]
    if found:
        texts = dict(found)['select_outcomes.png']
        assert 'What select did for each modality' in [t for t, _ in texts]
        # 0.24.1: the 15 evaluated sessions are the Included line's ("15 evaluated sessions; " until 0.24.0)
        joined = ' '.join(' '.join(t for t, _ in texts).split())
        assert 'with 15 sessions Select: ' in joined and 'evaluated sessions;' not in joined
        assert '1 session not ready (source_not_ready) not in the bars' in joined


def test_nobody_qualifying_skips_the_chain_plots(project, capsys):
    """The timelines still show every subject; the plots of the chain visits are skipped."""
    pytest.importorskip('matplotlib')
    six_study(project)
    assert summarize(project, '--min-sessions', 2, '--min-interval', '7y') == 0  # S105's longest gap is 6.0 years
    out = capsys.readouterr().out
    assert "Plots: 17 written in plots/ (subject IDs and session dates; timelines: 2 PDFs, 2 pages), 17 in " \
           f"plots/deidentified/ to share, with their tables in tables/{SIX_SET_SKIPS}; the chains' scans (no " \
           "subject qualifies now)\n" in out
    folder = only_folder(project)
    assert not [p for p in (folder / 'plots').iterdir() if p.stem.startswith('chain_')]
    assert (folder / 'tables/chain_quality.csv').read_text(encoding='utf-8').count('\n') == 1


def test_modalities(project, capsys):
    """The default is the required modalities, else T1 and FLAIR; a modality select did not list is left out with a
    line; known names only; the timeline cells take the first 4, with a note."""
    rows = []
    for s, d in (('S1', '20160104'), ('S1', '20170104')):
        rows += visit_rows(s, d, {'T1': 'selected', 'DWI': 'selected', 'ADC': 'selected', 'SWI': 'selected',
                                  'T2': 'missing'})
    write_selection(project, rows)
    write_record(project, '--modalities', 'T1,T2,DWI,SWI', n_rows=len(rows))
    assert summarize(project, '--min-sessions', 2, '--require', 'T1,DWI,SWI', '--no-plots') == 0
    out = capsys.readouterr().out
    # 0.12.0: the default modalities with the required ones; select listed neither FLAIR nor QSM, nor (0.15.0) T1_POST.
    assert 'modalities: T1, T2, DWI and SWI (default; --modalities all for every modality; T1_POST, FLAIR and QSM ' \
           'left out: select did not list them)\n' in out
    assert 'Plots: not drawn (--no-plots); their tables are in tables/\n' in out
    quality = table(folders(project)[-1] / 'tables/chain_quality.csv')
    assert list(dict.fromkeys(r['modality'] for r in quality)) == ['T1', 'DWI', 'SWI']  # the required ones
    assert summarize(project, '--min-sessions', 2, '--require', 't1', '--modalities', 'dwi,Flair', '--no-plots') == 0
    assert 'modalities: DWI (--modalities; FLAIR left out: select did not list it)\n' in capsys.readouterr().out
    assert sorted({r['modality'] for r in table(folders(project)[-1] / 'tables/chain_quality.csv')}) == ['DWI']
    assert summarize(project, '--modalities', 'T1,T2,DWI,ADC,SWI', '--no-plots') == 0
    assert 'Plots: not drawn (--no-plots); their tables are in tables/; timeline cells: the first 4 modalities ' \
           '(T1, T2, DWI and ADC)\n' in capsys.readouterr().out
    assert summarize(project, '--modalities', 'all', '--no-plots') == 0
    assert 'modalities: every modality present: T1, T2, DWI, ADC and SWI (--modalities all; LOCALIZER left out ' \
           'unless named)\n' in capsys.readouterr().out
    (project / 'Selected' / selection.RUN_RECORD).unlink()
    assert summarize(project, '--min-sessions', 2, '--no-plots') == 0
    assert 'modalities: T1, T2, DWI and SWI (default; --modalities all for every modality; T1_POST, FLAIR and QSM ' \
           'left out: select did not list them)\n' in capsys.readouterr().out


def test_a_scanner_without_its_field_strength_is_one_item(project, capsys):
    """0.10.1: chosen scans with a manufacturer and no field strength are 'GE (field unknown)' in the plots of the
    chosen scans, with no comma to split it in a list."""
    rows = [row('S1', '20160104', 'selected', field='', maker='GE'),
            row('S1', '20170104', 'selected', field='', maker='GE')]
    write_selection(project, rows)
    write_record(project, '--modalities', 'T1', n_rows=len(rows))
    assert summarize(project, '--min-sessions', 2, '--no-plots') == 0
    for name in ('scanners_by_year', 'chain_scanners_by_year'):
        scanners = table(only_folder(project) / f'tables/{name}.csv')
        assert [(r['year'], r['scanner'], r['sessions']) for r in scanners] == [
            ('2016', 'GE (field unknown)', '1'), ('2017', 'GE (field unknown)', '1')]


def test_without_matplotlib_the_tables_are_written(project, monkeypatch, capsys):
    six_study(project)
    monkeypatch.setitem(sys.modules, 'matplotlib', None)
    assert summarize(project, *SIX_ARGS) == 0
    out = capsys.readouterr().out
    assert 'plots skipped: install mri-dicom-pipeline[plots]\nData: 8 files in data/' in out
    assert 'plots/deidentified/ only); pipeline_uploads.csv' in out  # 0.17.0: no word of the timelines
    folder = only_folder(project)
    assert not (folder / 'plots').exists() and sorted(p.stem for p in (folder / 'tables').iterdir()) == \
        sorted(STUDY_TABLES + CRITERIA_TABLES + NAME_TABLES)
    assert [p.name for p in (folder / 'data').iterdir() if not p.name.endswith('.csv')] == ['protocol_names.txt']
    assert summarize(project, *SIX_ARGS, '--no-plots') == 0
    out = capsys.readouterr().out
    assert 'Plots: not drawn (--no-plots); their tables are in tables/\nData: 8 files in data/' in out
    assert 'plots/deidentified/ only); pipeline_uploads.csv' in out
    assert [p.name for p in (folders(project)[-1] / 'data').iterdir() if not p.name.endswith('.csv')] == [
        'protocol_names.txt']
    assert summarize(project, *SIX_ARGS, '--dry-run') == 0
    assert 'Plots: not drawn (dry run)\nData: not written (dry run)\nDry run: nothing was written' in \
        capsys.readouterr().out


def test_a_selection_csv_from_before_the_family_column(project, monkeypatch, capsys):
    """The cohort command's columns and no run record: the plots are drawn, the subtitles say select's options are
    unknown, and the protocols are skipped for want of a family column."""
    pytest.importorskip('matplotlib')
    from test_summarize import text_artists
    found = text_artists(monkeypatch)
    rows = six_rows()
    out = project / 'Selected'
    out.mkdir(parents=True)
    reports.write_csv(out / 'selection.csv', rows, list(rows[0]))
    assert 'family' not in (out / 'selection.csv').read_text(encoding='utf-8').splitlines()[0]
    assert summarize(project, '--require', 'T1', *SIX_ARGS) == 0
    text = capsys.readouterr().out
    # 0.13.0: the scan sets' timelines come between, in the order of the plots; select listed T1 alone, by its rows.
    assert f"skipped: protocols (selection.csv has no family column);{SIX_SET_SKIPS[len('; skipped:'):]}; the " \
           "chains' protocols (selection.csv has no family column)" in text
    assert '  protocols       no family column in selection.csv\n' in text
    folder = only_folder(project)
    assert not (folder / 'plots/chain_protocols.png').exists() and (folder / 'plots/chain_quality.png').exists()
    texts = '\n'.join(t for _, figure in found for t, _ in figure)
    assert 'Select: options unknown (no run record)' in texts


# ---- the scan sets and the data files of a select folder ---------------------------------------------------------

def test_the_scan_sets_of_a_select_folder_with_and_without_swi(project, capsys):
    """The chosen scans: a chosen 3D T1 and FLAIR make set A, and SWI set B; a chosen 2D T1 makes neither. Set B is
    skipped, with its reason, when select did not list SWI, and the whole plot when it did not list FLAIR."""
    rows = []
    for subject, t1_acq in (('A', '3D'), ('B', '2D')):
        for session in ('20160104', '20180104'):
            rows += [row(subject, session, 'selected', acq=t1_acq), row(subject, session, 'selected', role='FLAIR',
                                                                        acq='2D'),
                     row(subject, session, 'selected', role='SWI')]
    write_selection(project, rows)
    write_record(project, '--modalities', 'T1,FLAIR,SWI', n_rows=len(rows))
    assert summarize(project, '--no-plots') == 0
    out = capsys.readouterr().out
    assert '\n3D T1 + FLAIR at one session, 1 of 2 subjects (50%), 2 sessions\n' in out
    assert '\n3D T1 + FLAIR + SWI at one session, 1 of 2 subjects (50%), 2 sessions\n' in out
    folder = folders(project)[-1]
    assert {r['set'] for r in table(folder / 'tables/scan_sets.csv')} == {'3D T1', '3D T1 + FLAIR',
                                                                           '3D T1 + FLAIR + SWI'}
    visits = table(folder / 'data/sessions.csv')
    assert [(v['subject_id'], v['set_3d_t1_flair'], v['set_3d_t1_flair_swi']) for v in visits] == [
        ('A', 'true', 'true'), ('A', 'true', 'true'), ('B', 'false', 'false'), ('B', 'false', 'false')]
    # select did not list SWI.
    without = [r for r in rows if r['role'] != 'SWI']
    write_selection(project, without)
    write_record(project, '--modalities', 'T1,FLAIR', n_rows=len(without))
    assert summarize(project, '--no-plots') == 0
    out = capsys.readouterr().out
    assert '\n3D T1 + FLAIR at one session, 1 of 2 subjects (50%), 2 sessions\n' in out
    assert '\n3D T1 + FLAIR + SWI at one session: skipped (select did not list SWI)\n' in out
    folder = folders(project)[-1]
    assert {r['set'] for r in table(folder / 'tables/scan_sets.csv')} == {'3D T1', '3D T1 + FLAIR'}
    assert {(v['set_3d_t1_flair'], v['set_3d_t1_flair_swi']) for v in table(folder / 'data/sessions.csv')} == {
        ('true', ''), ('false', '')}
    subjects = table(folder / 'data/subjects.csv')
    assert [(r['set_3d_t1_flair_sessions'], r['set_3d_t1_flair_swi_sessions']) for r in subjects] == [('2', ''),
                                                                                                      ('0', '')]
    # select listed T1 only: 3D T1 is the one set counted (0.12.0); the plot draws it alone.
    alone = [r for r in rows if r['role'] == 'T1']
    write_selection(project, alone)
    write_record(project, '--modalities', 'T1', n_rows=len(alone))
    assert summarize(project, '--no-plots') == 0
    out = capsys.readouterr().out
    assert '\n3D T1 at one session, 1 of 2 subjects (50%), 2 sessions\n' in out
    assert '\n3D T1 + FLAIR at one session: skipped (select did not list FLAIR)\n' in out
    assert '\n3D T1 + FLAIR + SWI at one session: skipped (select did not list FLAIR and SWI)\n' in out
    assert {r['set'] for r in table(folders(project)[-1] / 'tables/scan_sets.csv')} == {'3D T1'}
    # select listed no T1: no set, and the plot is skipped with its reason.
    flair = [r for r in rows if r['role'] == 'FLAIR']
    write_selection(project, flair)
    write_record(project, '--modalities', 'FLAIR', n_rows=len(flair))
    assert summarize(project) == 0
    out = capsys.readouterr().out
    assert '\n3D T1 at one session: skipped (select did not list T1)\n' in out
    if plots.available():
        assert 'scan sets (select did not list T1)' in out and 'modality combinations (select did not list T1)' in out
    assert (folders(project)[-1] / 'tables/scan_sets.csv').read_text(encoding='utf-8').count('\n') == 1


def test_the_scan_sets_plot_draws_one_set_when_select_did_not_list_swi(project, monkeypatch, capsys):
    pytest.importorskip('matplotlib')
    from test_summarize import text_artists
    found = text_artists(monkeypatch)
    rows = [r for s in ('20160104', '20180104')
            for r in (row('A', s, 'selected'), row('A', s, 'selected', role='FLAIR'))]
    write_selection(project, rows)
    write_record(project, '--modalities', 'T1,FLAIR', n_rows=len(rows))
    assert summarize(project) == 0
    texts = [t for name, figure in found if name == 'scan_sets.png' for t, _ in figure]
    assert '3D T1 + FLAIR' in texts and '3D T1 + FLAIR: sessions with the set, per subject' in texts
    assert not [t for t in texts if t.startswith('3D T1 + FLAIR + SWI:')] and '3D T1 + FLAIR + SWI' not in texts
    assert '3D T1 + FLAIR + SWI not counted: select did not list SWI' in ' '.join(' '.join(texts).split())


def dated_exam(tmp_path, study_date):
    """A localizer, a 3D T1, a 3D FLAIR and a DWI on one date (test_selection's series)."""
    study, frame, when = generate_uid(), generate_uid(), {'StudyDate': study_date}
    objects = series(tmp_path, study, frame, 2, '3-pl Localizer', '100000',
                     {'ImageType': ['ORIGINAL', 'PRIMARY', 'LOCALIZER'], **when}, slices=3)
    scans = ((3, 'SAG 3D T1 BRAVO', '100500', T1), (5, 'SAG 3D FLAIR', '101000', FLAIR), (9, 'AX DWI', '102000', DWI))
    for number, description, time, fields in scans:
        objects += series(tmp_path, study, frame, number, description, time, dict(fields, **when))
    return objects


def published_study(project, tmp_path, converter):
    """S001 on two dates and S002 on one, each with a T1, a FLAIR, a DWI and a localizer, selected with
    test_selection's test profile."""
    convert_sessions(project, tmp_path, converter, {f'{s}_{d}.zip': dated_exam(tmp_path, d) for s, d in
                                                     (('S001', '20260725'), ('S001', '20260801'),
                                                      ('S002', '20260725'))})
    assert select(project, tmp_path) == 0


def test_the_data_files_of_a_select_folder_join_selects_reports(project, tmp_path, converter, capsys):
    """scans.csv has one row per modality select chose or kept, with selection.csv's facts and, from
    selection_volumes.csv, the chosen scan's volume columns: every column it shares with either file holds the same
    value. Without selection_volumes.csv, or with one from another select run, the volume columns are empty and the
    Data line says why; the counts don't change."""
    from mri_dicom_pipeline.summarize import data
    from test_selection import rows as read_rows
    published_study(project, tmp_path, converter)
    out = project / 'Selected'
    assert summarize(project, '--no-plots') == 0
    folder = only_folder(project)
    scans, visits = table(folder / 'data/scans.csv'), table(folder / 'data/sessions.csv')
    assert list(scans[0]) == data.DERIVATIVE_SCAN_FIELDS
    selection_rows = read_rows(out / 'selection.csv')
    chosen = [r for r in selection_rows if r['outcome'] in derivative.PRESENT]
    assert sorted((r['subject_id'], r['session'], r['role']) for r in scans) == sorted(
        (r['subject_id'], r['session'], r['role']) for r in chosen)
    assert {r['role'] for r in scans} >= {'T1', 'FLAIR', 'DWI'} and len(visits) == 3
    by_role = {(r['subject_id'], r['session'], r['role']): r for r in selection_rows}
    shared = [k for k in data.DERIVATIVE_SCAN_FIELDS if k in selection.SELECTION_FIELDS]
    assert set(shared) >= {'source', 'family', 'mr_acq', 'native_mm', 'outcome', 'decided_by', 'candidate_id'}
    for r in scans:
        assert {k: r[k] for k in shared} == {k: by_role[(r['subject_id'], r['session'], r['role'])][k]
                                             for k in shared}, r['role']
    volumes = {r['source']: r for r in read_rows(out / 'selection_volumes.csv')}
    shared = [k for k in data.SCAN_FIELDS if k in selection.VOLUME_FIELDS and k not in ('subject_id', 'session')]
    joined = [r for r in scans if r['source']]
    assert joined and all(r['volume_id'] for r in joined)
    for r in joined:
        assert {k: r[k] for k in shared} == {k: volumes[r['source']][k] for k in shared}, r['role']
    criteria = json.loads((folder / 'criteria.json').read_text())
    assert criteria['selection_volumes_csv'] == {'read': True, 'rows': len(volumes), 'matches': True}
    counts = digest_tables(folder)
    # From another select run: the volume columns stay empty, and the counts are the same.
    kept = (out / 'selection_volumes.csv').read_bytes()
    edited = [dict(r, candidate_id='other') if r['source'] == joined[0]['source'] else r
              for r in read_rows(out / 'selection_volumes.csv')]
    reports.write_csv(out / 'selection_volumes.csv', edited, selection.VOLUME_FIELDS)
    capsys.readouterr()
    assert summarize(project, '--no-plots') == 0
    assert '; scans.csv lacks the volume facts (selection_volumes.csv does not match selection.csv)\n' in \
        capsys.readouterr().out
    latest = folders(project)[-1]
    assert all(r['volume_id'] == '' for r in table(latest / 'data/scans.csv')) and digest_tables(latest) == counts
    assert json.loads((latest / 'criteria.json').read_text())['selection_volumes_csv']['matches'] is False
    (out / 'selection_volumes.csv').unlink()
    assert summarize(project, '--no-plots') == 0
    assert '; scans.csv lacks the volume facts (no selection_volumes.csv)\n' in capsys.readouterr().out
    assert digest_tables(folders(project)[-1]) == counts
    (out / 'selection_volumes.csv').write_bytes(kept)


def digest_tables(folder):
    return {p.name: p.read_bytes() for p in sorted((folder / 'tables').iterdir())}


def test_every_count_follows_from_the_data_files_of_a_select_folder(project, capsys):
    """The summary's numbers, rebuilt from data/ alone: the Availability block from outcome_<modality> of the counted
    visits, the Visits block and the T1 block from visits.csv and subjects.csv, the scanners, and with criteria the
    Result block, the funnel, the chain spans, the qualifying gaps, the sensitivity lines, the timelines' lanes and
    the subject list."""
    from collections import Counter
    from mri_dicom_pipeline.describe import FOLLOW_LABELS, QUALITY_BINS, VISIT_BINS, follow_bin, visits_bin
    from test_summarize import block_line
    from mri_dicom_pipeline.plots.tables import gap_rows
    six_study(project)
    assert summarize(project, *SIX_ARGS, '--no-plots') == 0
    out = capsys.readouterr().out
    folder = only_folder(project)
    visits, subjects = table(folder / 'data/sessions.csv'), table(folder / 'data/subjects.csv')
    counted = [v for v in visits if v['counted'] == 'true']
    outcomes = Counter(v['outcome_T1'] for v in counted)
    assert f"  T1              {', '.join(f'{n} {o}' for o, n in outcomes.most_common())}\n" in out
    assert f"Availability, {len(counted)} evaluated sessions\n" in out
    assert f"  not ready       {sum(v['status'] == 'not_ready' for v in visits)} session (source_not_ready)\n" in out
    each = Counter(visits_bin(int(r['sessions'])) for r in subjects)
    assert f"Sessions, {len(counted)} of {len(subjects)} subjects\n" in out
    lines = out.splitlines()
    assert block_line(lines, 'sessions each') == ', '.join(f'{b}: {each[b]}' for b in VISIT_BINS)
    spans = Counter(follow_bin(int(r['sessions']), int(r['span_days'])) for r in subjects if r['sessions'] != '0')
    assert block_line(lines, 'first to last') == ', '.join(f'{b}: {spans[b]}' for b in FOLLOW_LABELS)
    assert block_line(lines, 'modalities') == f"T1 {sum(v['n_T1'] == '1' for v in counted)}"
    quality = Counter(v['quality_T1'] for v in counted if v['n_T1'] == '1')
    assert f"  quality         {', '.join(f'{b}: {quality[b]}' for b in QUALITY_BINS)}\n" in out
    assert {(r['bin'], r['sessions']) for r in table(folder / 'tables/scan_quality.csv')} == {
        (b, str(quality[b])) for b in QUALITY_BINS}
    scanners = Counter(v['scanner'] for v in counted)
    assert {(r['scanner'], int(r['sessions'])) for r in table(folder / 'tables/scanners_by_year.csv')
            if r['sessions'] != '0'} <= {(s, n) for s, n in scanners.items()} | {
        (s, n) for s in scanners for n in range(1, scanners[s] + 1)}
    status = Counter(v['status'] for v in visits if v['status'] != 'outside_dates')
    assert f"  sessions        {status['qualifying']} qualifying, {status['pending']} pending review, " \
           f"{status['not_qualifying']} not qualifying, {status['not_ready']} not ready, {status['excluded']} " \
           f"excluded\n" in out
    now = [r for r in subjects if r['qualifies'] == 'true']
    after = [r for r in subjects if r['qualifies_after_review'] == 'true']
    assert f"{len(now)} qualify now; up to {len(after)} could qualify after review" in out
    fail = Counter(r['reason'] for r in subjects if r['qualifies'] == 'false')
    funnel = [(r['step'], int(r['subjects'])) for r in table(folder / 'tables/funnel.csv')]
    assert funnel[0] == ('subjects in scope', len(subjects)) and funnel[-2:] == [('qualify now', len(now)),
                                                                                 ('up to, after review', len(after))]
    assert funnel[1][1] == len(subjects) - fail['no_qualifying_session']
    chain_span = Counter(follow_bin(int(r['chain_sessions']), int(r['chain_span_days'])) for r in now)
    assert block_line(lines, 'chain span') == ', '.join(f'{b}: {chain_span[b]}' for b in FOLLOW_LABELS)
    days = {}
    for v in visits:
        if v['status'] == 'qualifying':
            days.setdefault(v['subject_id'], []).append(date.fromisoformat(v['date']).toordinal())
    day_lists = [sorted(days.get(r['subject_id'], [])) for r in subjects]
    gaps = [b - a for d in day_lists for a, b in zip(d, d[1:])]
    gap_table = [r for r in table(folder / 'tables/qualifying_gaps.csv') if r['kind'] == 'bin']
    assert [(r['from_months'], r['gaps']) for r in gap_table] == [(str(r['from_months']), str(r['gaps']))
                                                                  for r in gap_rows(gaps)]
    for r in table(folder / 'tables/sensitivity.csv'):
        if r['kind'] == 'line':
            assert int(r['sessions_2']) == sum(chain.best_chain(d, 2, 273, 457, int(r['min_span_days']))[0] is not None
                                             for d in day_lists), r
    overview = table(folder / 'tables/overview.csv')
    assert sorted(r['row'] for r in overview) == sorted(r['row'] for r in subjects)
    assert [r['subject_id'] for r in table(folder / 'data/qualifying_subjects.csv')] == [r['subject_id'] for r in now]


def test_ids_and_dates_of_a_select_folder_stay_in_data(project, monkeypatch, capsys):
    """With and without criteria: the subject IDs and visit dates of selection.csv are in data/, and nowhere else in
    the folder (a PNG in every chunk but its compressed pixels), in no text of a figure and not on the console; 0.17.0:
    but in plots/'s timelines, labelled by subject ID on calendar years, so none in plots/deidentified/, tables/,
    summary.txt or criteria.json."""
    pytest.importorskip('matplotlib')
    from test_summarize import searchable_bytes, text_artists
    rows = six_study(project)
    needles = {r['subject_id'] for r in rows} | {r['session'] for r in rows} | {
        f"{r['session'][:4]}-{r['session'][4:6]}-{r['session'][6:]}" for r in rows}
    for args in ((), SIX_ARGS):
        found = text_artists(monkeypatch)
        before = set(folders(project))
        capsys.readouterr()
        assert summarize(project, *args) == 0
        captured = capsys.readouterr()
        (folder,) = set(folders(project)) - before
        # 0.17.0: plots/ has the timelines labelled with the IDs (data/ had them from 0.12.1 to 0.16.1); every other
        # figure, and every figure of plots/deidentified/, has none.
        assert sorted({name.split('/')[0] for name, _ in found if '/' in name}) == ['deidentified']
        outside = {'console': captured.out + captured.err,
                   'figures': '\n'.join(text for name, texts in found if not name.startswith('timelines')
                                        for text, _ in texts)}
        for path in folder.rglob('*'):
            parts = path.relative_to(folder).parts
            if path.is_file() and parts[0] != 'data' and not (parts[0] == 'plots' and parts[1].startswith('timelines')):
                outside[path.relative_to(folder).as_posix()] = searchable_bytes(path).decode('utf-8', 'replace')
        assert len(found) > 5 and len([name for name in outside if name.startswith('plots/deidentified/')]) > 5
        assert {name: sorted(n for n in needles if n in text) for name, text in outside.items()
                if any(n in text for n in needles)} == {}
        assert {r['subject_id'] for r in rows} <= {text for name, texts in found if name.startswith('timelines')
                                                   for text, _ in texts}
        inside = '\n'.join(path.read_text(encoding='utf-8') for path in (folder / 'data').glob('*.csv'))
        assert sorted(n for n in needles if n not in inside and '-' in n) == []
        assert {r['subject_id'] for r in rows} <= {n for n in needles if n in inside}
        monkeypatch.undo()
        monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')


# ---- end to end ----------------------------------------------------------------------------------------------------

def t1_exam(tmp_path, study_date):
    """One 3D T1 series on the given date."""
    return series(tmp_path, generate_uid(), generate_uid(), 3, 'SAG 3D T1 BRAVO', '100500',
                  dict(T1, StudyDate=study_date))


def test_select_then_summarize_then_publish_the_qualifying_subjects(project, tmp_path, converter, capsys):
    """prepare, convert, select (reports only), summarize --output-root with criteria, then select --publish --subjects
    data/qualifying_subjects.csv: into a new root, and into the explored root itself, in both layouts; summary/ stays
    as it was, and the BIDS root's .bidsignore lists it."""
    convert_sessions(project, tmp_path, converter, {f'{s}_{d}.zip': t1_exam(tmp_path, d) for s, d in
                                                     (('S001', '20260725'), ('S001', '20260801'),
                                                      ('S002', '20260725'))})
    explore = project / 'Explore'
    assert select(project, tmp_path, '--output-root', explore, '--modalities', 'T1') == 0
    record = json.loads((explore / selection.RUN_RECORD).read_text())
    assert record['selection_csv']['sha256'] == hashlib.sha256((explore / 'selection.csv').read_bytes()).hexdigest()
    assert record['scope'] == {'modalities': ['T1'], 'subjects': None, 'sessions': None}
    assert record['profile_file'] == {'file': 'profile.json', 'in_project': False}
    text = (explore / selection.RUN_RECORD).read_text()
    assert str(tmp_path) not in text and tmp_path.as_posix() not in text
    before = tree_digest(project)
    history_before = (project / 'Reports/run_history.csv').read_bytes()
    assert summarize(project, '--min-sessions', 2, output=explore) == 0
    assert tree_digest(project, skip=('summary',)) == before  # read-only apart from its own folder
    assert (project / 'Reports/run_history.csv').read_bytes() == history_before
    folder = only_folder(project, 'Explore')
    subjects = folder / 'data/qualifying_subjects.csv'
    assert [r['subject_id'] for r in table(subjects)] == ['S001']
    assert {r['subject_id']: r['reason'] for r in table(folder / 'data/subjects.csv')} == {
        'S001': '', 'S002': 'too_few_sessions'}
    out = capsys.readouterr().out
    assert '--profile PROFILE_FILE --modalities T1 --complete-only' in out
    final = tmp_path / 'final'
    assert select(project, tmp_path, '--publish', '--output-root', final, '--modalities', 'T1',
                  '--subjects', subjects) == 0
    assert sorted(p.relative_to(final).as_posix() for p in (final / 'Subjects').glob('*/*')) == [
        'Subjects/S001/20260725', 'Subjects/S001/20260801']
    # Into the explored root itself: summary/ is left as it was.
    summary_files = tree_digest(explore / 'summary')
    assert select(project, tmp_path, '--publish', '--output-root', explore, '--modalities', 'T1',
                  '--subjects', subjects) == 0
    assert sorted(p.name for p in (explore / 'Subjects').iterdir()) == ['S001']
    assert tree_digest(explore / 'summary') == summary_files
    # Nobody qualifying.
    assert summarize(project, '--min-sessions', 2, '--min-interval', '1y', '--no-plots', output=explore) == 0
    assert 'Nothing to publish: no subject qualifies now.' in capsys.readouterr().out
    # A BIDS root made by a reports-only select --bids, then published into with the subject list.
    bids_root = tmp_path / 'BIDS'
    assert select(project, tmp_path, '--bids', '--output-root', bids_root, '--modalities', 'T1') == 0
    assert summarize(project, '--min-sessions', 2, output=bids_root) == 0
    folder = only_folder(project, bids_root)
    assert '--bids' in capsys.readouterr().out
    summary_files = tree_digest(bids_root / 'summary')
    assert select(project, tmp_path, '--bids', '--publish', '--output-root', bids_root, '--modalities', 'T1',
                  '--subjects', folder / 'data/qualifying_subjects.csv') == 0
    assert sorted(p.name for p in bids_root.glob('sub-*') if p.is_dir()) == ['sub-S001']
    assert tree_digest(bids_root / 'summary') == summary_files
    ignored = (bids_root / '.bidsignore').read_text(encoding='utf-8').splitlines()
    assert {'selection_run.json', 'cohort', 'summary'} <= set(ignored)


def test_a_scan_has_the_same_size_bin_in_the_master_data_and_a_select_folder(tmp_path, converter, capsys):
    """0.10.1: the master data bins each acquisition from the native_mm text select writes, so a select folder, which
    bins that text, agrees. S001: a nominal 1.0 mm 3D T1, PixelSpacing 0.4688 (0.46875 to 4 places), 512 rows, matrix
    240: 1.0001 mm computed, 1.00 written, so <=1.0 mm in both. S002: a 3D T1 that lacks InPlanePhaseEncodingDirection,
    its pixels 1.2 by 1.0 mm: the options are 1.25 x 1.20 and 1.00 x 1.50 mm, select writes the first, so <=1.3 mm in
    both (select keeps it in any: its other reading's 1.50 mm is past the 3D tiers' 1.3 mm in-plane limit). 0.14.0:
    S003, a 3D T1 of 0.94x0.94x1.40 mm, is <=1.5 mm in both, and select takes it in 3d_ir_gre (selected, no fallback
    since rules revision 6); S004's, 0.94x0.94x1.60 mm, is coarser in both, and in any."""
    from support import archive_objects, call, mr_series
    from test_selection import COMMON
    from test_summarize import exam as study_exam, study_project
    project = study_project(tmp_path, 'sizes', [(s, '20150105', None) for s in ('S001', 'S002', 'S003', 'S004')])
    frame = generate_uid()
    truncated = dict(COMMON, FrameOfReferenceUID=frame, AcquisitionTime='100500', SeriesTime='100500',
                     StudyDate='20150105', **T1, PixelSpacing=[0.4688, 0.4688], AcquisitionMatrix=[240, 0, 0, 240])
    archive_objects(project, 'S001_20150105.zip', mr_series(
        tmp_path, slices=10, fields=truncated, description='SAG 3D T1 BRAVO', series_number=3, rows=512,
        columns=512)[1])
    archive_objects(project, 'S002_20150105.zip', study_exam(tmp_path, '20150105', [
        (3, 'SAG 3D T1', '100500', dict(T1, PixelSpacing=[1.2, 1.0], AcquisitionMatrix=[0, 10, 8, 0],
                                        InPlanePhaseEncodingDirection=None), None)]))
    for subject, thick in (('S003', 1.4), ('S004', 1.6)):  # 10 rows of 0.9375 mm pixels from a matrix of 10
        archive_objects(project, f'{subject}_20150105.zip', study_exam(tmp_path, '20150105', [
            (3, 'SAG 3D T1', '100500', dict(T1, PixelSpacing=[0.9375, 0.9375], SliceThickness=thick),
             [k * thick for k in range(10)])]))
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0
    assert runner.main('summarize', ['--project-root', str(project), '--no-plots']) == 0
    master = next((project / 'Reports/summary').iterdir())
    summarized = {r['bin']: r['sessions'] for r in table(master / 'tables/scan_quality.csv') if r['modality'] == 'T1'}
    assert select(project, tmp_path) == 0
    chosen = sorted((r['native_mm'], r['tier'], r['outcome']) for r in table(project / 'Selected/selection.csv')
                    if r['role'] == 'T1')
    assert chosen == [('0.94x0.94x1.40', '3d_ir_gre', 'selected'), ('0.94x0.94x1.60', 'any', 'selected_fallback'),
                      ('1.00x1.00x1.00', '3d_ir_gre', 'selected'), ('1.25x1.20x1.00', 'any', 'selected_fallback')]
    capsys.readouterr()
    assert summarize(project, '--modalities', 'T1', '--no-plots') == 0
    assert '  quality         3D <=1.0 mm: 1, 3D <=1.3 mm: 1, 3D <=1.5 mm: 1, 3D coarser: 1, 2D: 0, unknown: 0\n' in \
        capsys.readouterr().out
    derived = {r['bin']: r['sessions'] for r in table(only_folder(project) / 'tables/scan_quality.csv')
               if r['modality'] == 'T1'}
    assert summarized == derived
    assert {b: n for b, n in summarized.items() if n != '0'} == {'3D <=1.0 mm': '1', '3D <=1.3 mm': '1',
                                                                 '3D <=1.5 mm': '1', '3D coarser': '1'}
    visits = {r['subject_id']: r['quality_T1'] for r in table(only_folder(project) / 'data/sessions.csv')}
    assert visits == {'S001': '3D <=1.0 mm', 'S002': '3D <=1.3 mm', 'S003': '3D <=1.5 mm', 'S004': '3D coarser'}


def test_measure_on_a_select_folder(project, tmp_path, capsys):
    """--measure matches an outside test to a select folder's chosen scans. With --measure-sets left at its default,
    a set with a modality select did not list is left out, with a line; named, it is refused before anything is
    written."""
    rows = []
    for session in ('20160104', '20190104'):
        rows += [row('A', session, 'selected'), row('A', session, 'selected', role='FLAIR')]
    write_selection(project, rows)
    write_record(project, '--modalities', 'T1,FLAIR', n_rows=len(rows))
    path = tmp_path / 'tests.csv'
    # A value no summary can hold by chance: the Wrote line's folder name holds the run's date and time.
    path.write_text('subject_id,date,score\nA,2019-01-20,98765.25\n')
    columns = ('--measure', path, '--measure-column', 'score', '--measure-name', 'Score')
    assert summarize(project, *columns, '--no-plots') == 0
    out = capsys.readouterr().out
    assert '3D T1 + FLAIR + SWI left out (select did not list SWI)' in out
    assert '3D T1 + FLAIR + QSM left out (select did not list QSM)' in out
    assert '3D T1 + FLAIR + T1_POST left out (select did not list T1_POST)' in out  # 0.15.0
    assert 'Score and 3D T1 + FLAIR, 1 of 1 subject qualifies at 90 d' in out
    assert 'Score and 3D T1 + FLAIR + SWI' not in out
    folder = only_folder(project)
    assert json.loads((folder / 'criteria.json').read_text())['measure']['resolved']['sets'] == ['t1', 't1_flair']
    assert '98765.25' not in (folder / 'summary.txt').read_text(encoding='utf-8')
    assert summarize(project, *columns, '--measure-sets', 't1,t1_flair_swi') == 2
    assert '--measure-sets: select did not list SWI, so t1_flair_swi can\'t be counted' in capsys.readouterr().err
    assert len(folders(project)) == 1
    if not plots.available():
        return
    # 0.17.0: the measure timeline in plots/ beside the timelines labelled by subject ID, never in plots/deidentified/;
    # data/ no figure; with --no-data none of them in plots/.
    from test_summarize import plot_folders
    assert summarize(project, *columns) == 0
    out = capsys.readouterr().out
    # 8 study plots (0.26.0; 7 until 0.24.1), select_outcomes, 2 measure_pairs and 2 measure_spans; timelines.pdf and
    # 3D T1's and 3D T1 + FLAIR's timelines, a PDF and a page each; the measure timeline's PDF and page in plots/ only.
    assert 'Plots: 21 written in plots/ (subject IDs and session dates; timelines: 3 PDFs, 3 pages; measure ' \
           'timeline: 1 page), 19 in plots/deidentified/ to share, with their tables in tables/' in out
    folder = folders(project)[-1]
    names, copies = plot_folders(folder)
    assert sorted(set(names) - set(copies)) == ['measure_timeline.pdf', 'measure_timeline_p1.png']
    assert sorted(p.name for p in (folder / 'data').iterdir()) == [
        'measure_subjects.csv', 'measure_tests.csv', 'protocol_names.csv', 'protocol_names.txt',
        'protocol_odd_scans.csv', 'protocol_settings.csv', 'scans.csv', 'sessions.csv', 'subjects.csv']
    assert summarize(project, *columns, '--no-data') == 0
    assert 'Plots: 13 written in plots/ (no subject IDs or dates: --no-data), 19 in plots/deidentified/ to share ' \
           '(timelines: 3 PDFs, 3 pages), with their tables in tables/' in capsys.readouterr().out
    names, again = plot_folders(folders(project)[-1])
    assert again == copies and names == [name for name in copies if not name.startswith('timelines')]
