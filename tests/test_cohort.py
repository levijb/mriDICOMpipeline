"""The cohort command (0.9.0): subjects and visits across time, from select's selection.csv and its run record.

Most tests write a selection.csv and a run record directly, from small tables; the record is built by select's own
_run_record from a configured select command line. The end-to-end test runs prepare, convert, select, cohort and
select --publish --subjects on a synthetic project. The visit dates lie in 2015-2025, so none can collide with the
run time the summary prints.
"""
import csv
from datetime import date, datetime, timedelta
import hashlib
from itertools import combinations
import json
import math
from pathlib import Path
import random
import re
import sys
import time

import pytest

from mri_dicom_pipeline import __version__, config, plots, reports, runner
from mri_dicom_pipeline.cohort import chain
from mri_dicom_pipeline.selection import command as selection, rules
from pydicom.uid import generate_uid

from test_selection import T1, convert_sessions, select, series


@pytest.fixture(autouse=True)
def realistic_converter(monkeypatch):
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')


# ---- building a study ------------------------------------------------------------------------------------------

def row(subject, session, outcome, role='T1', native='1.00x1.00x1.00', field='3', maker='SIEMENS', reasons=''):
    chosen = outcome in ('selected', 'selected_fallback')
    return {'subject_id': subject, 'session': session, 'sessions': session, 'role': role, 'outcome': outcome,
            'reasons': reasons, 'mr_acq': '3D' if chosen else '', 'native_mm': native if chosen else '',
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


def cohort(project, *args):
    return runner.main('cohort', ['--project-root', str(project), *map(str, args)])


def folders(project, output='Selected'):
    root = project / output / 'cohort'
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


SIX_SUMMARY = """\
mri-dicom-pipeline cohort {version}
selection.csv: written <time> by select {version}; 6 subjects, 16 visits
since select: not checked (no Reports folder in the project root: run cohort from the project folder, or give --project-root)
select: T1 only; 3D only, native voxels <= 1.2 mm; profile multimodal v1; all subjects; reports only
criteria: T1 required (select's modalities); at least 2 qualifying visits; each gap 9m to 15m (273 to 457 days)

Availability, 15 evaluated visits
  T1              12 selected, 1 selected_fallback, 1 review_required, 1 no_eligible_candidate

Chosen T1 scans, 13
  2D or 3D        3D 13, 2D 0
  native, largest <=1.0 mm 11, <=1.3 mm 2, <=2.0 mm 0, >2.0 mm 0
  field strength  3 T 11, 1.5 T 2
  manufacturer    SIEMENS 8, GE 5

Subjects, 6
  visits each     1: 0, 2: 3, 3: 3, 4: 0, 5+: 0
  first to last   <1 y: 1, 1-2 y: 3, 2-5 y: 1, 5+ y: 1

Result
  visits          13 qualifying, 1 pending review, 1 not qualifying, 1 not ready, 0 excluded
  subjects        6 with a qualifying visit; 2 qualify now; up to 3 could qualify after review (1 more)
  not now         4: too few visits 2, intervals 2, span 0, no qualifying visit 0
  chain span      <1 y: 1, 1-2 y: 0, 2-5 y: 1, 5+ y: 0

{plots}
Wrote cohort/<name>/ in the output root.
To publish: mri-dicom-pipeline select --publish --output-root NEW_ROOT --modalities T1 --3d-only --max-voxel-mm 1.2 \
--complete-only --subjects OUTPUT_ROOT/cohort/<name>/cohort_subjects.csv
"""


def masked(text):
    text = re.sub(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}', '<time>', text)
    return re.sub(r'cohort/\d{8}_\d{6}(_\d+)?/', 'cohort/<name>/', text)


SIX_ARGS = ('--min-visits', 2, '--min-interval', '9m', '--max-interval', '15m')
# The one line 0.10.0 adds to the summary; without matplotlib (the no-plots CI job), the skip line instead.
SIX_PLOTS = 'Plots: 11 written in plots/ (timelines.pdf: 1 page), with their tables in tables/' \
    if plots.available() else plots.SKIPPED


# ---- the chain search -------------------------------------------------------------------------------------------

def brute_force(days, n_min, lo, hi, span_min):
    """Every subsequence, as the definition says (chain.py), sorted by (-visits, -span, dates)."""
    if not days:
        return None, 'no_qualifying_visit'
    if len(days) < n_min:
        return None, 'too_few_visits'
    valid = [c for k in range(1, len(days) + 1) for c in combinations(days, k)
             if all(lo <= c[i + 1] - c[i] <= hi for i in range(k - 1))]
    if not any(len(c) >= n_min for c in valid):
        return None, 'intervals'
    qualifying = [c for c in valid if len(c) >= n_min and c[-1] - c[0] >= span_min]
    if not qualifying:
        return None, 'span'
    return min(qualifying, key=lambda c: (-len(c), -(c[-1] - c[0]), c)), ''


def test_chain_matches_a_brute_force_search():
    """3,000 seeded random visit sets: the qualifying visits now, and with the pending ones (after review)."""
    rng = random.Random(20261208)
    for case in range(3000):
        visits = sorted(rng.sample(range(0, 3000), rng.randint(0, 9)))
        status = {d: rng.choice(('qualifying', 'qualifying', 'pending', 'not_qualifying')) for d in visits}
        n_min = rng.randint(1, 4)
        lo = rng.choice([0, 0, 42, 273, 365])
        hi = rng.choice([None, None, 200, 457, 800])
        span_min = rng.choice([0, 0, 365, 730, 1826])
        for counted in (('qualifying',), ('qualifying', 'pending')):
            days = [d for d in visits if status[d] in counted]
            expected = brute_force(days, n_min, lo, math.inf if hi is None else hi, span_min)
            assert chain.best_chain(days, n_min, lo, hi, span_min) == expected, (case, days, n_min, lo, hi, span_min)


def test_interval_and_span_bounds_are_inclusive():
    assert chain.best_chain([0, 273], 2, lo=273) == ((0, 273), '')
    assert chain.best_chain([0, 272], 2, lo=273) == (None, 'intervals')
    assert chain.best_chain([0, 457], 2, hi=457) == ((0, 457), '')
    assert chain.best_chain([0, 458], 2, hi=457) == (None, 'intervals')
    assert chain.best_chain([0, 365], 2, span_min=365) == ((0, 365), '')
    assert chain.best_chain([0, 364], 2, span_min=365) == (None, 'span')
    assert chain.best_chain([0], 1, span_min=1) == (None, 'span')  # a lone visit spans 0 days
    assert chain.best_chain([0, 100, 200], 2, lo=150) == ((0, 200), '')  # the visit between is skipped
    assert chain.best_chain([], 1) == (None, 'no_qualifying_visit')
    assert chain.best_chain([0], 2) == (None, 'too_few_visits')


def test_week_bounds_through_the_command(project, capsys):
    start = date(2016, 5, 2)
    rows = [row('S1', label(start), 'selected'), row('S1', label(start + timedelta(days=42)), 'selected'),
            row('S2', label(start), 'selected'), row('S2', label(start + timedelta(days=41)), 'selected')]
    write_selection(project, rows)
    write_record(project, '--modalities', 'T1')
    assert cohort(project, '--min-visits', 2, '--min-interval', '6w') == 0
    found = {r['subject_id']: r for r in table(only_folder(project) / 'subjects.csv')}
    assert found['S1']['qualifies'] == 'true' and found['S1']['chain_span_days'] == '42'
    assert found['S2']['qualifies'] == 'false' and found['S2']['reason'] == 'intervals'


@pytest.mark.parametrize('text,days,lower,upper', [
    ('400d', 400, 400, 400), ('6w', 42, 42, 42), ('9m', 273.9375, 273, 274), ('15m', 456.5625, 456, 457),
    ('1y', 365.25, 365, 366), ('1.5y', 547.875, 547, 548), ('2y', 730.5, 730, 731), ('5y', 1826.25, 1826, 1827),
    ('12M', 365.25, 365, 366), ('0d', 0, 0, 0)])
def test_durations_round_to_whole_days(text, days, lower, upper):
    assert chain.parse_duration(text) == pytest.approx(days)
    assert chain.bound_days(chain.parse_duration(text), True) == lower
    assert chain.bound_days(chain.parse_duration(text), False) == upper


@pytest.mark.parametrize('text', ['9', 'm', '-1y', '1.2.3y', '1yr', '', 'y1', '1 y d'])
def test_bad_durations_are_refused(text):
    with pytest.raises(ValueError, match='400d, 6w, 9m, 1y or 1.5y'):
        chain.parse_duration(text)


def test_years_across_leap_years(project):
    """The same date one or five years later is exactly 1y or 5y apart, with or without a 29 February between."""
    pairs = {'L1': ('20230301', '20240301'), 'N1': ('20210301', '20220301'), 'F1': ('20200229', '20210228'),
             'Y5': ('20200301', '20250301'), 'Z5': ('20190301', '20240301')}
    rows = [row(s, d, 'selected') for s, visit in pairs.items() for d in visit]
    write_selection(project, rows)
    write_record(project, '--modalities', 'T1')
    assert (day('20240301') - day('20230301')).days == 366 and (day('20250301') - day('20200301')).days == 1826
    assert cohort(project, '--min-visits', 2, '--min-interval', '1y', '--max-interval', '1y') == 0
    first = only_folder(project)
    found = {r['subject_id']: r['qualifies'] for r in table(first / 'subjects.csv')}
    assert found == {'L1': 'true', 'N1': 'true', 'F1': 'true', 'Y5': 'false', 'Z5': 'false'}
    assert cohort(project, '--min-visits', 2, '--min-span', '5y') == 0
    second = next(p for p in folders(project) if p != first)
    found = {r['subject_id']: r['qualifies'] for r in table(second / 'subjects.csv')}
    assert found == {'L1': 'false', 'N1': 'false', 'F1': 'false', 'Y5': 'true', 'Z5': 'true'}


def test_month_bounds(project):
    """9m to 15m is 273 to 457 days."""
    start = date(2017, 1, 10)
    gaps = {'A': 273, 'B': 272, 'C': 457, 'D': 458}
    rows = [row(s, label(start + timedelta(days=d)), 'selected') for s, g in gaps.items() for d in (0, g)]
    write_selection(project, rows)
    write_record(project, '--modalities', 'T1')
    assert cohort(project, '--min-visits', 2, '--min-interval', '9m', '--max-interval', '15m') == 0
    found = {r['subject_id']: r['qualifies'] for r in table(only_folder(project) / 'subjects.csv')}
    assert found == {'A': 'true', 'B': 'false', 'C': 'true', 'D': 'false'}


# ---- visits and subjects ----------------------------------------------------------------------------------------

def test_the_six_subject_study(project, capsys):
    six_study(project)
    assert cohort(project, *SIX_ARGS) == 0
    out = capsys.readouterr().out
    assert masked(out) == SIX_SUMMARY.replace('\\\n', '').format(version=__version__, plots=SIX_PLOTS)
    folder = only_folder(project)
    assert masked((folder / 'summary.txt').read_text(encoding='utf-8')) == masked(out)
    subjects = {r['subject_id']: r for r in table(folder / 'subjects.csv')}
    assert list(table(folder / 'subjects.csv')[0]) == [
        'subject_id', 'visits_evaluated', 'visits_qualifying', 'visits_pending', 'visits_not_ready', 'visits_excluded',
        'qualifies', 'qualifies_after_review', 'chain', 'chain_visits', 'chain_span_days', 'chain_span_years',
        'chain_after_review', 'reason']
    assert {s: (r['qualifies'], r['qualifies_after_review'], r['reason']) for s, r in subjects.items()} == {
        'S100': ('true', 'true', ''), 'S101': ('false', 'false', 'intervals'),
        'S102': ('false', 'true', 'too_few_visits'), 'S103': ('false', 'false', 'too_few_visits'),
        'S104': ('true', 'true', ''), 'S105': ('false', 'false', 'intervals')}
    e = subjects['S104']
    start = date(2015, 3, 1) + timedelta(days=37 * 4)
    assert e['chain'] == f"{label(start + timedelta(days=200))};{label(start + timedelta(days=520))}"
    assert (e['chain_visits'], e['chain_span_days'], e['chain_span_years']) == ('2', '320', '0.88')
    assert (e['visits_evaluated'], e['visits_qualifying'], e['visits_not_ready']) == ('3', '3', '1')
    assert subjects['S102']['chain'] == '' and subjects['S102']['chain_after_review'].count(';') == 1
    visits = table(folder / 'visits.csv')
    assert list(visits[0]) == ['subject_id', 'session', 'sessions', 'status', 'outcomes', 'missing', 'review',
                               'in_chain', 'in_chain_after_review']
    pending = [v for v in visits if v['status'] == 'pending']
    assert len(pending) == 1 and pending[0]['review'] == 'T1' and pending[0]['outcomes'] == 'T1=review_required'
    assert pending[0]['in_chain'] == 'false' and pending[0]['in_chain_after_review'] == 'true'
    failing = [v for v in visits if v['status'] == 'not_qualifying']
    assert len(failing) == 1 and failing[0]['missing'] == 'T1'
    assert [v['subject_id'] for v in visits if v['status'] == 'not_ready'] == ['S104']
    assert [r['subject_id'] for r in table(folder / 'cohort_subjects.csv')] == ['S100', 'S104']
    assert selection.load_subjects(folder / 'cohort_subjects.csv', 'subject_id') == {'S100', 'S104'}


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
    assert cohort(project, '--min-visits', 2, '--visits-from', '2015-01-01') == 0
    out = capsys.readouterr().out
    folder = only_folder(project)
    status = {(v['subject_id'], v['session']): v for v in table(folder / 'visits.csv')}
    assert {k: v['status'] for k, v in status.items()} == {
        ('A', '20160105'): 'qualifying', ('A', '20170110'): 'pending', ('A', '20180112'): 'not_qualifying',
        ('B', '20160301'): 'qualifying', ('B', '20170302'): 'not_ready', ('B', '20180303'): 'excluded',
        ('C', '20160501'): 'pending', ('D', '20120101'): 'outside_dates'}
    assert status[('A', '20180112')]['missing'] == 'T1' and status[('A', '20180112')]['review'] == 'FLAIR'
    subjects = {r['subject_id']: r for r in table(folder / 'subjects.csv')}
    assert set(subjects) == {'A', 'B', 'C'}  # D has no visit inside the dates
    assert (subjects['A']['qualifies'], subjects['A']['qualifies_after_review']) == ('false', 'true')
    assert subjects['A']['chain_after_review'] == '20160105;20170110'
    assert (subjects['B']['visits_evaluated'], subjects['B']['visits_not_ready'],
            subjects['B']['visits_excluded']) == ('2', '1', '1')
    assert subjects['B']['reason'] == 'too_few_visits' and subjects['C']['reason'] == 'no_qualifying_visit'
    assert '2 qualifying, 2 pending review, 1 not qualifying, 1 not ready, 1 excluded' in out
    assert '1 visit; 1 subject with no visit inside the dates' in out
    assert 'visits dated 2015-01-01 or later only' in out
    # With nothing required (select listed every modality), the scanner review is still pending.
    write_record(project)
    assert cohort(project) == 0
    latest = max(folders(project))
    status = {(v['subject_id'], v['session']): v['status'] for v in table(latest / 'visits.csv')}
    assert status[('C', '20160501')] == 'pending' and status[('A', '20180112')] == 'qualifying'


def test_a_modality_select_did_not_list_is_refused(project, capsys):
    write_selection(project, [row('S1', '20160101', 'selected')])
    write_record(project, '--modalities', 'T1')
    assert cohort(project, '--require', 'flair') == 2
    err = capsys.readouterr().err
    assert 'select did not list FLAIR' in err and '--modalities T1,FLAIR' in err
    assert not folders(project)
    (project / 'Selected' / selection.RUN_RECORD).unlink()
    assert cohort(project, '--require', 'FLAIR,T1') == 2
    assert 'select did not list FLAIR' in capsys.readouterr().err and not folders(project)
    assert cohort(project, '--require', 't1') == 0


def test_selection_csv_without_a_run_record(project, capsys):
    """A selection.csv from 0.8.0: warned, nothing required by default, the file's time."""
    write_selection(project, [row('S1', '20160101', 'no_eligible_candidate'), row('S1', '20170101', 'missing')])
    assert cohort(project, '--min-visits', 2) == 0
    out = capsys.readouterr().out
    assert out.startswith('WARNING: no run record (selection_run.json)')
    assert 'selection.csv: file time ' in out and 'select: options unknown (no run record)' in out
    assert 'no modality required (no run record)' in out and '2 qualify now' not in out and '1 qualify now' in out
    assert 'To publish: mri-dicom-pipeline select --publish with select\'s options and --subjects' in out
    criteria = json.loads((only_folder(project) / 'criteria.json').read_text())
    assert criteria['run_record'] == {'present': False, 'matches': False}
    assert criteria['resolved']['require_from'] == 'none' and criteria['selection_csv']['time_from'] == 'file'


def test_a_record_that_does_not_match_is_ignored(project, capsys):
    six_study(project)
    with (project / 'Selected/selection.csv').open('ab') as f:
        f.write(b'\r\n')  # one more byte, the same rows
    assert cohort(project, *SIX_ARGS) == 0
    out = capsys.readouterr().out
    assert out.startswith('WARNING: the run record does not match selection.csv (its SHA-256 differs)')
    assert 'select: options unknown (no run record)' in out and 'no modality required' in out
    assert 'selection.csv: file time ' in out
    criteria = json.loads((only_folder(project) / 'criteria.json').read_text())
    assert criteria['run_record'] == {'present': True, 'matches': False}


def test_an_unreadable_record_is_ignored(project, capsys):
    six_study(project)
    (project / 'Selected' / selection.RUN_RECORD).write_text('{not json')
    assert cohort(project, *SIX_ARGS) == 0
    assert capsys.readouterr().out.startswith('WARNING: the run record (selection_run.json) cannot be read')


def test_dry_run_writes_nothing(project, capsys):
    six_study(project)
    before = tree_digest(project)
    assert cohort(project, *SIX_ARGS, '--dry-run') == 0
    out = capsys.readouterr().out
    assert tree_digest(project) == before and not (project / 'Selected/cohort').exists()
    assert out.rstrip().endswith('Dry run: nothing was written; run without --dry-run to write the subject list.')
    assert 'To publish' not in out and 'Wrote ' not in out


BAD_FILES = {
    'missing': (None, 'selection.csv not found in the output root'),
    'column': ('subject_id,session,role,outcome\r\nS1,20160101,T1,selected\r\n', 'lacks the columns sessions'),
    'session': ('date', 'row 2: session is not a YYYYMMDD date'),
    'outcome': ('outcome', 'row 2: unknown outcome'),
    'role': ('role', 'row 2: unknown role'),
    'subject': ('subject', 'row 2: invalid subject_id'),
    'twice': ('twice', 'row 3: a second row for this visit and modality'),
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
    assert cohort(project) == 2
    err = capsys.readouterr().err
    assert message in err and '20161340' not in err and 'S 1' not in err
    assert not (project / 'Selected/cohort').exists()


@pytest.mark.parametrize('args,message', [
    (('--min-visits', 0), '--min-visits must be 1 or more'),
    (('--min-interval', '9'), '--min-interval must be a number and a unit'),
    (('--max-interval=-1y',), '--max-interval must be a number and a unit'),
    (('--min-span', '1yr'), '--min-span must be a number and a unit'),
    (('--min-interval', '2y', '--max-interval', '1y'), '--min-interval is longer than --max-interval'),
    (('--visits-from', '2020-02-30'), '--visits-from must be a date'),
    (('--visits-from', '20210101', '--visits-to', '20200101'), '--visits-from is after --visits-to'),
    (('--require', ' , '), '--require needs at least one modality'),
    (('--require', 'T1,T3'), '--require: unknown modality T3')])
def test_bad_options_are_refused(project, capsys, args, message):
    six_study(project)
    assert cohort(project, *args) == 2
    assert message in capsys.readouterr().err
    assert not (project / 'Selected/cohort').exists()


# ---- staleness ---------------------------------------------------------------------------------------------------

def test_session_scope_and_a_stopped_select_are_warned(project, capsys):
    six_study(project, '--session', 'S100/20150301', '--session', 'S101/20150407')
    assert cohort(project, *SIX_ARGS) == 0
    assert 'WARNING: select was limited to 2 sessions (--session)' in capsys.readouterr().out
    rows = six_rows()
    write_selection(project, rows)
    write_record(project, '--modalities', 'T1', complete=False)
    assert cohort(project, *SIX_ARGS) == 0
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
    assert cohort(project, *SIX_ARGS) == 0
    out = capsys.readouterr().out
    assert 'since select: prepare and convert not checked (no run history); overrides file unchanged' in out
    history(project, (later + '_aaaaaaaa', 'convert', 0), (earlier + '_bbbbbbbb', 'prepare', 5),
            (later + '_cccccccc', 'select', 9))
    assert cohort(project, *SIX_ARGS) == 0
    out = capsys.readouterr().out
    assert 'WARNING' not in out and 'since select: no prepare or convert work; overrides file unchanged' in out
    history(project, (later + '_aaaaaaaa', 'convert', 3), (later + '_dddddddd', 'prepare', 1))
    assert cohort(project, *SIX_ARGS) == 0
    out = capsys.readouterr().out
    assert out.startswith('WARNING: prepare or convert did work after this select (2 runs in the run history)')
    assert 'since select: 2 prepare or convert runs did work' in out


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
        assert cohort(project, *SIX_ARGS) == 0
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
    assert cohort(project, *SIX_ARGS) == 0
    assert 'overrides file not checked (outside the project)' in capsys.readouterr().out


# ---- the files and the publish command -----------------------------------------------------------------------------

def test_cohort_subjects_csv_takes_selects_subject_column(project, capsys):
    six_study(project, '--subject-column', 'ID')
    assert cohort(project, *SIX_ARGS) == 0
    path = only_folder(project) / 'cohort_subjects.csv'
    assert path.read_text(encoding='utf-8').splitlines()[0] == 'ID'
    assert selection.load_subjects(path, 'ID') == {'S100', 'S104'}
    assert '--subject-column ID' in capsys.readouterr().out


def test_an_empty_cohort_has_nothing_to_publish(project, capsys):
    six_study(project)
    assert cohort(project, '--min-visits', 4) == 0
    out = capsys.readouterr().out
    assert out.rstrip().endswith('Nothing to publish: no subject qualifies now.') and 'To publish' not in out
    assert (only_folder(project) / 'cohort_subjects.csv').read_text(encoding='utf-8').splitlines() == ['subject_id']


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
    assert cohort(project, *SIX_ARGS) == 0
    out = capsys.readouterr().out
    command = out.rstrip().splitlines()[-1]
    assert command.startswith('To publish: mri-dicom-pipeline select --publish --output-root NEW_ROOT --bids '
                              '--profile profiles/t1.json --overrides review/decisions_t1.csv --subject-column ID '
                              '--modalities T1 --3d-only --isotropic --max-voxel-mm 1.2 --min-directions 30 '
                              '--no-fallback --field-strength 1.5,3 --manufacturer ge --complete-only --subjects '
                              'OUTPUT_ROOT/cohort/'), command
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
    assert cohort(project, *SIX_ARGS) == 0
    command = capsys.readouterr().out.rstrip().splitlines()[-1]
    assert '--profile PROFILE_FILE --overrides OVERRIDES_FILE --modalities T1 ' in command
    assert str(tmp_path) not in command and '--bids' not in command and '--subject-column' not in command
    six_study(project, '--overrides', project / 'selection_overrides.csv')
    assert cohort(project, *SIX_ARGS) == 0
    assert '--overrides' not in capsys.readouterr().out


def test_criteria_json_holds_no_path(project, tmp_path, capsys):
    six_study(project)
    assert runner.main('cohort', ['--project-root', str(project), '--output-root', str(project / 'Selected'),
                                  '--report-root', str(project / 'Reports'), *map(str, SIX_ARGS)]) == 0
    folder = only_folder(project)
    criteria = json.loads((folder / 'criteria.json').read_text())
    assert criteria['given'] == {'require': None, 'min_visits': 2, 'min_interval': '9m', 'max_interval': '15m',
                                 'min_span': None, 'visits_from': None, 'visits_to': None,
                                 'roots_given': ['output_root', 'project_root', 'report_root']}
    assert criteria['resolved'] == {'require': ['T1'], 'require_from': 'select', 'min_visits': 2,
                                    'min_interval_days': 273, 'max_interval_days': 457, 'min_span_days': None,
                                    'visits_from': None, 'visits_to': None}
    assert criteria['selection_csv']['sha256'] == hashlib.sha256(
        (project / 'Selected/selection.csv').read_bytes()).hexdigest()
    assert criteria['run_record']['matches'] and criteria['run_record']['scope']['modalities'] == ['T1']
    for path in (p for p in folder.rglob('*') if p.is_file()):  # the plots and their tables too (0.10.0)
        data = path.read_bytes()
        for root in (tmp_path, project):
            for spelling in (str(root), root.as_posix()):
                assert spelling.encode('utf-8') not in data, path.name


def three_thousand_visits(project):
    """1,000 subjects with 3 visits, every modality listed (45,000 rows)."""
    rows = []
    for s in range(1000):
        for k in range(3):
            session = label(date(2015, 1, 1) + timedelta(days=(s % 300) + 400 * k))
            rows += visit_rows(f'S{s:04d}', session, {role: 'selected' if role == 'T1' else 'missing'
                                                      for role in rules.REPORT_ROLES})
    write_selection(project, rows)
    write_record(project)


def test_three_thousand_visits_take_seconds(project, capsys):
    """The 3,000 visits with no plots; and one subject with 1,000 visits."""
    three_thousand_visits(project)
    started = time.monotonic()
    assert cohort(project, '--require', 'T1', '--min-visits', 2, '--min-interval', '9m', '--max-interval', '15m',
                  '--no-plots') == 0
    assert time.monotonic() - started < 10
    assert '1000 qualify now' in capsys.readouterr().out
    days = sorted(random.Random(1).sample(range(40000), 1000))
    started = time.monotonic()
    found, _ = chain.best_chain(days, 2, 273, None, 0)
    assert found and time.monotonic() - started < 10


def test_the_plots_of_three_thousand_visits_take_less_than_two_minutes(project, capsys):
    """Measured at 7 s alone and 26 s inside the full suite (34 timeline pages); the bound leaves room for slower
    machines and CI's coverage run."""
    pytest.importorskip('matplotlib')
    three_thousand_visits(project)
    started = time.monotonic()
    assert cohort(project, '--require', 'T1', '--min-visits', 2, '--min-interval', '9m', '--max-interval', '15m') == 0
    assert time.monotonic() - started < 120
    assert 'Plots: 11 written in plots/ (timelines.pdf: 34 pages)' in capsys.readouterr().out


# ---- the plots (0.10.0) -------------------------------------------------------------------------------------------

COHORT_PLOTS = ('overview', 'funnel', 'sensitivity', 'gaps', 'scans_modalities_by_year', 'scans_combinations',
                'scans_quality', 'scans_protocols', 'scans_scanners_by_year')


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


def lane_labels(found, name):
    return [t for figure, texts in found if figure == name for t, _ in texts if t.startswith('row ')]


def test_the_six_subject_study_plots(project, monkeypatch, capsys):
    """11 files: the timelines (S100 and S104 qualify, rows 1 and 5, then S102 after review, row 3), the overview,
    funnel, sensitivity and gaps, and the 5 plots of the chosen scans. cohort's own files are those of 0.9.0."""
    pytest.importorskip('matplotlib')
    from test_summarize import text_artists
    found = text_artists(monkeypatch)
    six_study(project)
    assert cohort(project, *SIX_ARGS) == 0
    folder = only_folder(project)
    assert sorted(p.name for p in folder.iterdir()) == ['cohort_subjects.csv', 'criteria.json', 'plots',
                                                         'subjects.csv', 'summary.txt', 'tables', 'visits.csv']
    assert sorted(p.name for p in (folder / 'plots').iterdir()) == sorted(
        [f'{name}.png' for name in COHORT_PLOTS] + ['timelines.pdf', 'timelines_p1.png'])
    assert sorted(p.stem for p in (folder / 'tables').iterdir()) == sorted(COHORT_PLOTS)
    assert pdf_pages(folder / 'plots/timelines.pdf') == 1
    assert lane_labels(found, 'timelines.pdf page 1') == ['row 1', 'row 5', 'row 3']
    # 0.10.1: one page of 3 lanes is shorter than a full page (11 inches, 1,650 px), in the PDF and the PNG alike.
    (width, height), = pdf_page_sizes(folder / 'plots/timelines.pdf')
    png_width, png_height = png_size(folder / 'plots/timelines_p1.png')
    assert width == 720 and png_width == 1500 and png_height < 1650 / 2 and abs(png_height - height / 72 * 150) < 1
    # 0.10.1: S100's chain spans 730 days and S104's 320, and S105 follows up 2,200 days with no chain: the steps
    # end at 2.5 years, one past 2.25 (821 days), where both lines are 0, no longer at 6.25.
    sensitivity = table(folder / 'tables/sensitivity.csv')
    assert [(r['kind'], r['min_span_years'], r['visits_2'], r['visits_3']) for r in sensitivity[-4:]] == [
        ('line', '2.0', '1', '1'), ('line', '2.25', '0', '0'), ('line', '2.5', '0', '0'), ('marker', '0.0', '2', '')]
    assert len(sensitivity) == 12
    assert set(json.loads((folder / 'criteria.json').read_text())) == {
        'package_version', 'run_id', 'given', 'resolved', 'selection_csv', 'run_record', 'warnings'}
    overview = table(folder / 'tables/overview.csv')
    # By group, then by span: S100's chain spans 2.0 years and S104's 0.9; S105 follows up 6.0 years, S101 0.5.
    assert [(r['row'], r['group']) for r in overview] == [
        ('1', 'qualifies'), ('5', 'qualifies'), ('3', 'after review'), ('6', 'intervals'), ('2', 'intervals'),
        ('4', 'too few visits')]
    assert [(r['step'], r['subjects']) for r in table(folder / 'tables/funnel.csv')] == [
        ('subjects in scope', '6'), ('with a qualifying visit', '6'), ('with 2+ qualifying visits', '4'),
        ('with each gap 9m to 15m', '2'), ('qualify now', '2'), ('up to, after review', '3')]
    texts = [t for _, figure in found for t, _ in figure]
    assert 'select: T1 only; 3D only, native voxels <= 1.2 mm; profile multimodal v1; all subjects; reports only' in \
        '\n'.join(texts)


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
    assert cohort(project, *SIX_ARGS) == 0
    assert '30 qualify now; up to 35 could qualify after review (5 more)' in capsys.readouterr().out
    folder = only_folder(project)
    assert pdf_pages(folder / 'plots/timelines.pdf') == 2
    # 0.10.1: page 1 is a full page, 10 by 11 inches; page 2, of 5 lanes, is as wide and shorter.
    (width, height), (width_2, height_2) = pdf_page_sizes(folder / 'plots/timelines.pdf')
    assert (width, height) == (720, 792) and width_2 == 720 and height_2 < 792 / 2
    assert png_size(folder / 'plots/timelines_p1.png') == (1500, 1650)
    after = [s for s in range(35) if s % 7 == 3]
    order = [f'row {s + 1}' for s in range(35) if s not in after] + [f'row {s + 1}' for s in after]
    assert lane_labels(found, 'timelines.pdf page 1') == order[:30] == lane_labels(found, 'timelines_p1.png')
    assert lane_labels(found, 'timelines.pdf page 2') == order[30:]
    page_two = [t for name, texts in found if name == 'timelines.pdf page 2' for t, _ in texts]
    assert 'Subject timelines: page 2 of 2' in page_two
    assert any(t.startswith('lanes 31-35 of 35: 30 subjects who qualify now, then 5 who could after review')
               for t in '\n'.join(page_two).split('\n'))


def test_nobody_qualifying_skips_the_timelines_and_the_cohorts_scans(project, capsys):
    pytest.importorskip('matplotlib')
    six_study(project)
    assert cohort(project, '--min-visits', 2, '--min-interval', '7y') == 0  # S105's longest gap is 6.0 years
    out = capsys.readouterr().out
    assert "Plots: 4 written in plots/, with their tables in tables/; skipped: timelines (no subject qualifies, now " \
           "or after review); the cohort's scans (no subject qualifies now)\n" in out
    folder = only_folder(project)
    assert sorted(p.stem for p in (folder / 'plots').iterdir()) == ['funnel', 'gaps', 'overview', 'sensitivity']
    assert (folder / 'tables/scans_quality.csv').read_text(encoding='utf-8').count('\n') == 1


def test_plot_modalities(project, capsys):
    """The default is the required modalities, else T1 and FLAIR; a modality select did not list is left out with a
    line; at most 4, and only known names."""
    rows = []
    for s, d in (('S1', '20160104'), ('S1', '20170104')):
        rows += visit_rows(s, d, {'T1': 'selected', 'DWI': 'selected', 'SWI': 'selected', 'T2': 'missing'})
    write_selection(project, rows)
    write_record(project, '--modalities', 'T1,T2,DWI,SWI', n_rows=len(rows))
    assert cohort(project, '--min-visits', 2, '--require', 'T1,DWI,SWI', '--no-plots') == 0
    assert 'Plots: not drawn (--no-plots); their tables are in tables/\n' in capsys.readouterr().out
    quality = table(folders(project)[-1] / 'tables/scans_quality.csv')
    assert list(dict.fromkeys(r['modality'] for r in quality)) == ['T1', 'DWI', 'SWI']  # the required ones
    assert cohort(project, '--min-visits', 2, '--require', 't1', '--plot-modalities', 'dwi,Flair', '--no-plots') == 0
    assert "Plots: not drawn (--no-plots); their tables are in tables/; FLAIR not plotted (select didn't list it)\n" \
        in capsys.readouterr().out
    assert sorted({r['modality'] for r in table(folders(project)[-1] / 'tables/scans_quality.csv')}) == ['DWI']
    assert cohort(project, '--plot-modalities', 'T1,T2,FLAIR,DWI,SWI') == 2
    assert '--plot-modalities takes at most 4 modalities' in capsys.readouterr().err
    assert cohort(project, '--plot-modalities', 'T1,T9') == 2
    assert '--plot-modalities: unknown modality T9' in capsys.readouterr().err
    (project / 'Selected' / selection.RUN_RECORD).unlink()
    assert cohort(project, '--min-visits', 2, '--no-plots') == 0
    assert "FLAIR not plotted (select didn't list it)" in capsys.readouterr().out  # the default, T1 and FLAIR


def test_a_scanner_without_its_field_strength_is_one_item(project, capsys):
    """0.10.1: chosen scans with a manufacturer and no field strength are 'GE (field unknown)' in the plots of the
    chosen scans, with no comma to split it in a list."""
    rows = [row('S1', '20160104', 'selected', field='', maker='GE'),
            row('S1', '20170104', 'selected', field='', maker='GE')]
    write_selection(project, rows)
    write_record(project, '--modalities', 'T1', n_rows=len(rows))
    assert cohort(project, '--min-visits', 2, '--no-plots') == 0
    scanners = table(only_folder(project) / 'tables/scans_scanners_by_year.csv')
    assert [(r['year'], r['scanner'], r['visits']) for r in scanners] == [('2016', 'GE (field unknown)', '1'),
                                                                          ('2017', 'GE (field unknown)', '1')]


def test_without_matplotlib_cohort_writes_its_tables(project, monkeypatch, capsys):
    six_study(project)
    monkeypatch.setitem(sys.modules, 'matplotlib', None)
    assert cohort(project, *SIX_ARGS) == 0
    out = capsys.readouterr().out
    assert 'plots skipped: install mri-dicom-pipeline[plots]\nWrote cohort/' in out
    folder = only_folder(project)
    assert not (folder / 'plots').exists() and sorted(p.stem for p in (folder / 'tables').iterdir()) == \
        sorted(COHORT_PLOTS)
    assert cohort(project, *SIX_ARGS, '--no-plots') == 0
    assert 'Plots: not drawn (--no-plots); their tables are in tables/\nWrote cohort/' in capsys.readouterr().out
    assert cohort(project, *SIX_ARGS, '--dry-run') == 0
    assert 'Plots: not drawn (dry run)\nDry run: nothing was written' in capsys.readouterr().out


def test_a_selection_csv_from_before_the_family_column(project, monkeypatch, capsys):
    """cohort's columns and no run record: the plots are drawn, the subtitles say select's options are unknown, and
    the protocols of the chosen scans are skipped for want of a family column."""
    pytest.importorskip('matplotlib')
    from test_summarize import text_artists
    found = text_artists(monkeypatch)
    rows = six_rows()
    out = project / 'Selected'
    out.mkdir(parents=True)
    reports.write_csv(out / 'selection.csv', rows, list(rows[0]))
    assert 'family' not in (out / 'selection.csv').read_text(encoding='utf-8').splitlines()[0]
    assert cohort(project, '--require', 'T1', *SIX_ARGS) == 0
    text = capsys.readouterr().out
    assert "skipped: the cohort's protocols (selection.csv has no family column)" in text
    folder = only_folder(project)
    assert not (folder / 'plots/scans_protocols.png').exists() and (folder / 'plots/scans_quality.png').exists()
    texts = '\n'.join(t for _, figure in found for t, _ in figure)
    assert 'select: options unknown (no run record)' in texts


# ---- end to end ----------------------------------------------------------------------------------------------------

def t1_exam(tmp_path, study_date):
    """One 3D T1 series on the given date."""
    return series(tmp_path, generate_uid(), generate_uid(), 3, 'SAG 3D T1 BRAVO', '100500',
                  dict(T1, StudyDate=study_date))


def test_select_then_cohort_then_publish_the_cohort(project, tmp_path, converter, capsys):
    """prepare, convert, select (reports only), cohort, then select --publish --subjects cohort_subjects.csv: into a
    new root, and into the explored root itself, in both layouts; cohort/ stays as it was."""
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
    assert cohort(project, '--output-root', explore, '--min-visits', 2) == 0
    assert tree_digest(project, skip=('cohort',)) == before  # read-only apart from its own folder
    folder = only_folder(project, 'Explore')
    assert [r['subject_id'] for r in table(folder / 'cohort_subjects.csv')] == ['S001']
    assert {r['subject_id']: r['reason'] for r in table(folder / 'subjects.csv')} == {'S001': '', 'S002':
                                                                                     'too_few_visits'}
    out = capsys.readouterr().out
    assert '--profile PROFILE_FILE --modalities T1 --complete-only' in out
    subjects = folder / 'cohort_subjects.csv'
    final = tmp_path / 'final'
    assert select(project, tmp_path, '--publish', '--output-root', final, '--modalities', 'T1',
                  '--subjects', subjects) == 0
    assert sorted(p.relative_to(final).as_posix() for p in (final / 'Subjects').glob('*/*')) == [
        'Subjects/S001/20260725', 'Subjects/S001/20260801']
    # Into the explored root itself: cohort/ is left as it was.
    cohort_files = tree_digest(explore / 'cohort')
    assert select(project, tmp_path, '--publish', '--output-root', explore, '--modalities', 'T1',
                  '--subjects', subjects) == 0
    assert sorted(p.name for p in (explore / 'Subjects').iterdir()) == ['S001']
    assert tree_digest(explore / 'cohort') == cohort_files
    # An empty cohort.
    assert cohort(project, '--output-root', explore, '--min-visits', 2, '--min-interval', '1y') == 0
    assert 'Nothing to publish: no subject qualifies now.' in capsys.readouterr().out
    # A BIDS root made by a reports-only select --bids, then published into with the cohort's list.
    bids_root = tmp_path / 'BIDS'
    assert select(project, tmp_path, '--bids', '--output-root', bids_root, '--modalities', 'T1') == 0
    assert cohort(project, '--output-root', bids_root, '--min-visits', 2) == 0
    folder = only_folder(project, bids_root)
    assert '--bids' in capsys.readouterr().out
    cohort_files = tree_digest(bids_root / 'cohort')
    assert select(project, tmp_path, '--bids', '--publish', '--output-root', bids_root, '--modalities', 'T1',
                  '--subjects', folder / 'cohort_subjects.csv') == 0
    assert sorted(p.name for p in bids_root.glob('sub-*') if p.is_dir()) == ['sub-S001']
    assert tree_digest(bids_root / 'cohort') == cohort_files
    ignored = (bids_root / '.bidsignore').read_text(encoding='utf-8').splitlines()
    assert 'selection_run.json' in ignored and 'cohort/' in ignored
