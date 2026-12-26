"""summarize --measure (0.11.0): an outside test, matched to the described MRI visits.

The rules and the file reading run on hand-made visit records and files. The runs build studies through prepare and
convert with the fake converter, with test_summarize's helpers; most of them share one study (the measured fixture).
Every subject ID, date and value here is made up.
"""
import argparse
import contextlib
import csv
import hashlib
import io
import json
import random
from datetime import date

import pytest

from mri_dicom_pipeline import __version__, describe, plots
from mri_dicom_pipeline.selection import metadata as selection_metadata
from mri_dicom_pipeline.plots import tables
from mri_dicom_pipeline.summarize import measure
from support import archive_objects, call, fake_converter_script

from test_selection import FLAIR, SWI, T1
from test_summarize import (COPIED, DATA_LINE, DRAWN, NO_SIZE, PLOT_FILES, SET_SKIPS, SHARE, SKIPS, SUMMARY,
                            SWI_PHASE_ONLY, T1_SE, THICK, build_study, digest, exam, folders, history, masked,
                            plot_folders, plots_line, searchable_bytes, study_project, summarize, table)


@pytest.fixture(autouse=True)
def realistic_converter(monkeypatch):
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')


START = date(2010, 1, 1).toordinal()
SET_KEYS = ['t1', 't1_flair', 't1_flair_t2', 't1_flair_swi', 't1_flair_dwi', 't1_flair_qsm', 't1_flair_t1post']
UNITS = {'T1': ('T1', '3D'), 'T1_2D': ('T1', '2D'), 'FLAIR': ('FLAIR', '2D'), 'SWI': ('SWI', '3D'),
         'T2': ('T2', '2D'), 'DWI': ('DWI', '2D'), 'QSM': ('QSM', '3D'), 'T1_POST': ('T1_POST', '2D')}


def rec(subject, day, *scans):
    """A described visit record on day START + day: scans are UNITS keys."""
    modalities = {}
    for scan in scans:
        role, acq = UNITS[scan]
        modalities.setdefault(role, []).append({'quality': '2D' if acq == '2D' else 'unknown', 'family': 'x',
                                                'acq': acq})
    return {'subject': subject, 'day': START + day, 'year': date.fromordinal(START + day).year, 'scanner': 'x',
            'modalities': modalities}


def iso(day):
    return date.fromordinal(START + day).isoformat()


def options(**given):
    found = {f'measure_{key}': None for key in measure.OPTIONS}
    found.update({f'measure_{k}': v for k, v in given.items()})
    return argparse.Namespace(measure='tests.csv', **found)


def settings(**given):
    return measure.settings(options(**dict({'column': 'score'}, **given)))


def csv_bytes(rows, header=('subject_id', 'date', 'score')):
    return ('\n'.join(','.join(map(str, r)) for r in [header, *rows]) + '\n').encode()


def matched(visits, rows, **given):
    s = settings(**given)
    return measure.match(s, measure.parse(csv_bytes(rows), s), visits)


def record(result, subject):
    return next(r for r in result['subjects'] if r['subject'] == subject)


def pick(result, subject, key='t1', window=90):
    return record(result, subject)['sets'][key]['picks'][window]


ALL = ('T1', 'FLAIR', 'SWI')


# ---- the rule -----------------------------------------------------------------------------------------------------

def test_an_earlier_visit_with_no_test_qualifies():
    """A: visits on days 0 and 400, a test only near the later one: qualifies, its pair spans 400 days. B: the only
    near test is at the first visit: no later visit after the earlier one. C: one visit with a test: never."""
    visits = [rec('A', 0, *ALL), rec('A', 400, *ALL), rec('B', 0, *ALL), rec('B', 400, *ALL), rec('C', 0, *ALL)]
    result = matched(visits, [('A', iso(410), 'v1'), ('B', iso(5), 'v2'), ('C', iso(0), 'v3')])
    p = pick(result, 'A')
    assert (p['later'], p['span'], p['test'][1], p['gap'], p['near_earlier']) == (START + 400, 400, 'v1', 10, False)
    assert pick(result, 'B') is None and pick(result, 'C') is None
    assert [r['subject'] for r in result['subjects'] if r['group']] == ['A']


def test_a_test_on_the_window_edge_counts_and_a_day_past_it_does_not():
    """Visits on days 0 and 1000; one test at 1000 + gap. Gaps of exactly 90 and 180, before and after, count at
    their window; one day more does not."""
    for window in (90, 180):
        for sign in (1, -1):
            visits = [rec('A', 0, 'T1'), rec('A', 1000, 'T1'), rec('B', 0, 'T1'), rec('B', 1000, 'T1')]
            result = matched(visits, [('A', iso(1000 + sign * window), 'edge'),
                                      ('B', iso(1000 + sign * (window + 1)), 'past')])
            assert pick(result, 'A', window=window)['gap'] == sign * window, (window, sign)
            assert pick(result, 'B', window=window) is None, (window, sign)


def test_each_side_counts_only_its_own_tests():
    """A test 30 days before the later visit counts for either and before, one 30 days after for either and after,
    and a test on the day of the visit for all three sides."""
    visits = [rec(s, d, 'T1') for s in ('B', 'A', 'S') for d in (0, 1000)]
    rows = [('B', iso(970), 'b'), ('A', iso(1030), 'a'), ('S', iso(1000), 's')]
    found = {side: {r['subject'] for r in matched(visits, rows, side=side)['subjects']
                    if r['sets']['t1']['picks'][90]} for side in measure.SIDES}
    assert found == {'either': {'A', 'B', 'S'}, 'before': {'B', 'S'}, 'after': {'A', 'S'}}
    assert pick(matched(visits, rows, side='before'), 'B')['gap'] == -30


def test_of_two_equally_near_tests_the_earlier_is_paired():
    visits = [rec('A', 0, 'T1'), rec('A', 1000, 'T1')]
    rows = [('A', iso(1030), 'late'), ('A', iso(970), 'early')]
    p = pick(matched(visits, rows), 'A')
    assert (p['test'][0], p['test'][1], p['gap']) == (START + 970, 'early', -30)
    assert pick(matched(visits, rows, side='after'), 'A')['test'][1] == 'late'


def test_the_later_visit_is_the_latest_with_a_near_test():
    """Visits with a 3D T1 on days 0, 500, 1000 and 1500, and a 2D T1 alone on day -300; tests near 500 and 1000
    only. The later visit is 1000: 1500 has no test. The earlier is day 0, which has no test; the 2D visit is not one
    of the set's."""
    visits = [rec('A', -300, 'T1_2D'), rec('A', 0, 'T1'), rec('A', 500, 'T1'), rec('A', 1000, 'T1'),
              rec('A', 1500, 'T1')]
    result = matched(visits, [('A', iso(510), 'x'), ('A', iso(990), 'y')])
    p = pick(result, 'A')
    assert (p['later'], p['span'], p['test'][1]) == (START + 1000, 1000, 'y')
    assert record(result, 'A')['sets']['t1']['days'][0] == START


def test_minimum_spans_are_whole_days():
    """3 y is 1095 days and 5 y is 1826, as the span bins count them (floor(years x 365.25)); 2.5 y is 913. A pair
    exactly that far apart counts; one day less does not. The pair step needs no test."""
    assert [measure.min_days(y) for y in (1, 2, 2.5, 3, 5)] == [365, 730, 913, 1095, 1826]
    s = settings(min_years='5,3,2.5')
    assert s['min_years'] == [2.5, 3.0, 5.0] and s['min_days'] == [913, 1095, 1826]
    visits, rows = [], []
    for subject, span in (('A', 1095), ('B', 1094), ('C', 1826), ('D', 1825)):
        visits += [rec(subject, 0, 'T1'), rec(subject, span, 'T1')]
        rows.append((subject, iso(span), 'v'))
    visits += [rec('E', 0, 'T1'), rec('E', 1095, 'T1')]  # no test
    result = matched(visits, rows, min_years='3,5')
    flags = {r['subject']: r['flags'] for r in result['subjects']}
    assert {s for s, f in flags.items() if f['t1_ge3y_w90']} == {'A', 'C', 'D'}
    assert {s for s, f in flags.items() if f['t1_ge5y_w90']} == {'C'}
    assert {s for s, f in flags.items() if f['t1_ge3y']} == {'A', 'C', 'D', 'E'}
    assert {s for s, f in flags.items() if f['t1_ge5y']} == {'C'}


def random_study(seed, subjects=200):
    """Visits with random scans over 15 years, and tests at random gaps from them, edges and ties included; at most
    one test per subject and day. 0.15.0: a T1_POST at half the visits, drawn from its own generator, so every other
    scan, visit and test is as it was."""
    rng, post = random.Random(seed), random.Random(seed + 1000)
    visits, rows = [], []
    for k in range(subjects):
        subject = f'R{k:03d}'
        day, days = rng.randint(0, 800), []
        for _ in range(rng.randint(1, 6)):
            scans = [s for s in ('T1', 'T1_2D', 'FLAIR', 'SWI') if rng.random() < 0.7] or ['T1_2D']
            scans += [s for s in ('T2', 'DWI', 'QSM') if rng.random() < 0.5]  # the sets of 0.12.0
            scans += ['T1_POST'] if post.random() < 0.5 else []  # 0.15.0
            visits.append(rec(subject, day, *scans))
            days.append(day)
            day += rng.choice([1, 30, 200, 365, 400, 700, 1095, 1200, 1826])
        tested = set()
        for _ in range(rng.randint(0, 6)):
            gap = rng.choice([0, 1, -1, 30, -30, 31, 60, 89, 90, 91, -90, -91, 179, 180, 181, -180, -181, 300, -400])
            tested.add(rng.choice(days) + gap)
        rows += [(subject, iso(t), f'v{t}') for t in sorted(tested)]
    return visits, rows


BRUTE_SETS = {'t1': (), 't1_flair': ('FLAIR',), 't1_flair_t2': ('FLAIR', 'T2'), 't1_flair_swi': ('FLAIR', 'SWI'),
              't1_flair_dwi': ('FLAIR', 'DWI'), 't1_flair_qsm': ('FLAIR', 'QSM'),
              't1_flair_t1post': ('FLAIR', 'T1_POST')}


def brute_has(v, key):
    """The scan sets by their definitions, written out again (six since 0.12.0, seven since 0.15.0)."""
    t1 = any(u['acq'] == '3D' for u in v['modalities'].get('T1', []))
    return t1 and all(v['modalities'].get(m) for m in BRUTE_SETS[key])


def brute_near(gap, window, side):
    return {'either': -window <= gap <= window, 'before': -window <= gap <= 0, 'after': 0 <= gap <= window}[side]


def test_brute_force_agrees_on_every_combination():
    """Every pair of visits with the set against every test: the same subjects qualify, for every set, window, side
    and minimum span, and the same pairs are picked. Since 0.12.0 the sets don't nest: each set that adds a modality
    is inside 3D T1 + FLAIR, which is inside 3D T1, and none of those four is inside another."""
    visits, rows = random_study(11)
    tests = {}
    for subject, day, value in rows:
        tests.setdefault(subject, []).append((date.fromisoformat(day).toordinal(), value))
    by_subject = {}
    for v in visits:
        by_subject.setdefault(v['subject'], []).append(v)
    compared = 0
    for side in measure.SIDES:
        result = matched(visits, rows, side=side, windows='0,1,90,180', min_years='0,1,3,5')
        s = result['settings']
        assert s['sensitivity'] == [0, 1, 30, 60, 90, 180, 365]
        records = {r['subject']: r for r in result['subjects']}
        for key in s['sets']:
            for window in s['sensitivity']:
                for years, bound in zip([None, *s['min_years']], [0, *s['min_days']]):
                    expected, code = set(), set()
                    for subject, own in by_subject.items():
                        days = sorted(v['day'] for v in own if brute_has(v, key))
                        own_tests = tests.get(subject, [])
                        near = [b for b in days if any(brute_near(t - b, window, side) for t, _ in own_tests)]
                        if any(b > a and b - a >= bound for a in days for b in near):
                            expected.add(subject)
                        p = records[subject]['sets'][key]['picks'][window]
                        if p and p['span'] >= max(bound, 1):
                            code.add(subject)
                        if years is None:  # the pick itself: the latest near visit, the first visit, the nearest test
                            if near and near[-1] > days[0]:
                                found = [t for t in own_tests if brute_near(t[0] - near[-1], window, side)]
                                test = min(found, key=lambda t: (abs(t[0] - near[-1]), t[0]))
                                assert (p['later'], p['span'], p['test'][:2], p['gap']) == (
                                    near[-1], near[-1] - days[0], test, test[0] - near[-1]), subject
                                assert p['near_earlier'] == any(brute_near(t - days[0], window, side)
                                                                for t, _ in tests.get(subject, []))
                            else:
                                assert p is None, subject
                        if years is not None and window in s['windows']:
                            assert records[subject]['flags'][f'{key}_ge{measure.number(years)}y_w{window}'] == (
                                subject in expected)
                    assert code == expected, (side, key, window, years)
                    compared += 1
            for years, bound in zip(s['min_years'], s['min_days']):
                pairs = {subject for subject, own in by_subject.items()
                         if any(b > a and b - a >= bound for a in [v['day'] for v in own if brute_has(v, key)]
                                for b in [v['day'] for v in own if brute_has(v, key)])}
                flag = f'{key}_ge{measure.number(years)}y'
                assert pairs == {r['subject'] for r in result['subjects'] if r['flags'][flag]}
        m = measure.counts(result)
        for c in m['sets']:
            w = c['windows']
            assert w[0] <= w[1] <= w[30] <= w[60] <= w[90] <= w[180] <= w[365] <= c['visits_2plus'] <= c['visits_1plus']
            # 0.13.0: 3+, 4+ and 5+ visits with the set, each a subject's visits with it counted against the step.
            steps = [c[f'visits_{n}plus'] for n in range(1, 6)]
            assert steps == sorted(steps, reverse=True) and steps == [
                sum(len([v for v in by_subject[r['subject']] if brute_has(v, c['key'])]) >= n
                    for r in result['subjects']) for n in range(1, 6)]
            for ms in c['min_spans']:
                assert ms['windows'][90] <= ms['windows'][180] <= ms['pair']
            assert [ms['pair'] for ms in c['min_spans']] == sorted((ms['pair'] for ms in c['min_spans']), reverse=True)
        by_key = {c['key']: c for c in m['sets']}
        for c in m['sets']:
            if c['key'] == 't1':
                continue
            inside = by_key['t1' if c['key'] == 't1_flair' else 't1_flair']
            assert all(c['windows'][w] <= inside['windows'][w] for w in s['sensitivity'])
            assert c['visits_1plus'] <= inside['visits_1plus'] and c['visits_2plus'] <= inside['visits_2plus']
        flags = {r['subject']: r['flags'] for r in result['subjects']}
        added = ('t1_flair_t2', 't1_flair_swi', 't1_flair_dwi', 't1_flair_qsm', 't1_flair_t1post')
        for a in added:
            for b in added:
                if a != b:  # no two of them nest: a subject has the one and not the other, both ways
                    assert any(f[f'{a}_sessions_1plus'] and not f[f'{b}_sessions_1plus'] for f in flags.values()), \
                        (a, b)
    assert compared == 3 * 7 * 7 * 5


def test_the_5_year_count_at_the_main_window_is_the_5_plus_bar():
    """The span steps start at 1, 2 and 5 years, so the counts at those minimum spans, at the main window, are the
    span panel's 1+ y, 2+ y and 5+ y bars (0.17.0: "at least"; until 0.16.1 the sums of the bins' tails), and its any
    bar is the windows panel's main bar."""
    visits, rows = random_study(12)
    m = measure.counts(matched(visits, rows, min_years='1,2,5'))
    for c in m['sets']:
        one, two, five = (ms['windows'][90] for ms in c['min_spans'])
        spans = c['spans']
        assert list(spans) == ['any', '1+ y', '2+ y', '5+ y']
        assert (one, two, five) == (spans['1+ y'], spans['2+ y'], spans['5+ y'])
        assert spans['any'] == c['windows'][90]


def test_the_span_panel_counts_at_least():
    """0.17.0: the span steps count "at least", as the funnel beside them. A: its first 3D T1 visit (day 0) has no
    FLAIR, its first with FLAIR is day 400, and a test is near its visit of day 2200: 2200 days (5+ y) with 3D T1 and
    1800 days (2-5 y until 0.16.1) with 3D T1 + FLAIR. It is in any, 1+ y and 2+ y of both sets, and in 5+ y of 3D T1
    only; 0.16.1's bins put it in 5+ y with 3D T1 and in 2-5 y with 3D T1 + FLAIR, a higher bar there. B: a pair 200
    days apart, in any alone. measure_subjects.csv's flags are the steps'."""
    visits = [rec('A', 0, 'T1'), rec('A', 400, 'T1', 'FLAIR'), rec('A', 2200, 'T1', 'FLAIR'),
              rec('B', 0, *ALL), rec('B', 200, *ALL)]
    result = matched(visits, [('A', iso(2210), 'a'), ('B', iso(190), 'b')])
    assert (pick(result, 'A')['span'], pick(result, 'A', 't1_flair')['span']) == (2200, 1800)
    steps = {key: {step: c['spans'][step] for step in describe.SPAN_STEPS}
             for key, c in ((c['key'], c) for c in measure.counts(result)['sets']) if key in ('t1', 't1_flair')}
    assert steps == {'t1': {'any': 2, '1+ y': 1, '2+ y': 1, '5+ y': 1},
                     't1_flair': {'any': 2, '1+ y': 1, '2+ y': 1, '5+ y': 0}}
    flags = record(result, 'A')['flags']
    assert {k: v for k, v in flags.items() if k.startswith(('t1_span_', 't1_flair_span_'))} == {
        't1_span_any': True, 't1_span_1y_plus': True, 't1_span_2y_plus': True, 't1_span_5y_plus': True,
        't1_flair_span_any': True, 't1_flair_span_1y_plus': True, 't1_flair_span_2y_plus': True,
        't1_flair_span_5y_plus': False}
    assert measure.SPAN_STEP_FLAGS == {'any': 'any', '1+ y': '1y_plus', '2+ y': '2y_plus', '5+ y': '5y_plus'}
    assert not hasattr(measure, 'SPAN_FLAGS')


INSIDE = {'t1_flair': 't1', **{key: 't1_flair' for key in SET_KEYS[2:]}}  # each set and the set it lies inside


def test_a_set_inside_another_never_has_a_higher_span_bar():
    """0.17.0, on generated studies at every side and two main windows: every span bar of a set is at most the same
    bar of each set it lies inside (3D T1 + FLAIR inside 3D T1, each added set inside 3D T1 + FLAIR, so inside 3D T1
    too), each set's bars never grow from any to 5+ y, and any is the windows panel's main bar. With 0.16.1's bins the
    first fails: a subject whose first visit with the outer set lacks the inner set's scans moves down a bin."""
    for seed in (12, 31, 47):
        visits, rows = random_study(seed)
        for side in measure.SIDES:
            for windows in ('90,180', '180,30'):
                m = measure.counts(matched(visits, rows, side=side, windows=windows))
                by_key = {c['key']: c for c in m['sets']}
                for key, c in by_key.items():
                    bars = [c['spans'][step] for step in describe.SPAN_STEPS]
                    assert bars == sorted(bars, reverse=True), (seed, side, key)
                    assert c['spans']['any'] == c['windows'][m['settings']['main']], (seed, side, key)
                    outer = INSIDE.get(key)
                    while outer:
                        for step in describe.SPAN_STEPS:
                            assert c['spans'][step] <= by_key[outer]['spans'][step], (seed, side, key, outer, step)
                        outer = INSIDE.get(outer)


def test_the_options_resolve_to_their_defaults():
    s = settings()
    assert {k: s[k] for k in ('column', 'subject_column', 'date_column', 'name', 'windows', 'main', 'widest', 'side',
                              'min_years', 'min_days', 'sets', 'sensitivity', 'date_order')} == {
        'column': 'score', 'subject_column': 'subject_id', 'date_column': 'date', 'name': 'score',
        'windows': [90, 180], 'main': 90, 'widest': [180, 90], 'side': 'either', 'min_years': [3.0, 5.0],
        'min_days': [1095, 1826], 'sets': ['t1', 't1_flair', 't1_flair_t2', 't1_flair_swi', 't1_flair_dwi',
                                           't1_flair_qsm', 't1_flair_t1post'], 'sensitivity': [30, 60, 90, 180, 365],
        'date_order': None}
    s = settings(windows='45,400', sets='T1_FLAIR_SWI, t1', name=' Score ')
    assert (s['main'], s['widest'], s['sensitivity'], s['sets'], s['name']) == (
        45, [400, 45], [30, 45, 60, 90, 180, 365, 400], ['t1', 't1_flair_swi'], 'Score')
    with pytest.raises(ValueError, match='needs --measure-column'):
        measure.settings(options())
    assert measure.settings(argparse.Namespace(measure=None, **{f'measure_{k}': None for k in measure.OPTIONS})) \
        is None


# ---- reading the file ---------------------------------------------------------------------------------------------

def test_a_file_saved_by_excel_or_calc_is_read():
    """UTF-8 with a byte order mark and CRLF; Windows-1252 with semicolons, an accented header and a quoted cell.
    '123' and '1.23E+2' both match the subject 0123, and 's7' does not match S7."""
    s = settings()
    file = measure.parse(b'\xef\xbb\xbfsubject_id,date,score\r\n123,2015-03-04,7\r\n', s)
    assert (file['encoding'], file['delimiter'], file['rows'][0]['subject'], file['rows'][0]['file_row']) == (
        'utf-8-sig', ',', '123', 2)
    s = settings(column='Résultat', name='R')
    raw = 'subject_id;date;Résultat\r\n1.23E+2;20150410;"5;5"\r\ns7;2015-04-10;3\r\nS7;2015-04-10;4\r\n'
    file = measure.parse(raw.encode('cp1252'), s)
    assert (file['encoding'], file['delimiter'], file['rows'][0]['value']) == ('cp1252', ';', '5;5')
    visits = [rec('0123', 0, 'T1'), rec('S7', 0, 'T1')]
    result = measure.match(s, file, visits)
    assert [r['matched'] for r in result['rows']] == ['0123', None, 'S7']
    result = matched(visits, [('123', iso(1), 'a'), ('1.23E+2', iso(2), 'b')])
    assert [t[1] for t in record(result, '0123')['tests']] == ['a', 'b']


def test_one_cell_matching_two_subjects_is_refused():
    file = measure.parse(csv_bytes([('123', '2015-01-01', 'x'), ('S1', '2015-01-01', 'y')]), settings())
    with pytest.raises(ValueError) as refused:
        measure.check_subjects(file, {'0123', '123', 'S1'})
    message = str(refused.value)
    assert message.startswith('1 subject ID in the --measure file matches more than one subject of the pipeline')
    assert '123' not in message and 'S1' not in message
    measure.check_subjects(file, {'0123', 'S1'})  # one match each: no refusal


def test_blank_values_unreadable_dates_and_duplicates_are_counted():
    """Outcomes are checked in a fixed order: a blank value, then a missing subject ID, an unreadable date, and a
    repeat of an earlier row's subject and date, which yields to that earlier row; otherwise the row is a test. '007'
    and '7' name one subject, so on one date they make a single test. In measure_tests.csv a row that matched nobody
    shows nothing but its number and outcome."""
    rows = [('S1', '2015-01-10', '5'), ('S1', '2015-01-10', '5'), ('S1', '2015-01-10', '6'), ('S1', '', '7'),
            ('', '2015-01-10', '8'), ('S1', '2015-01-11', ''), ('S1', '2015-02-30', '9'), ('007', '2015-03-01', '1'),
            ('7', '2015-03-01', '2'), ('X9', '2015-01-10', '3'), ('X9', '2015-01-10', '3'), ('', '', '')]
    result = matched([rec('S1', 1800, 'T1'), rec('007', 1800, 'T1')], rows)
    assert [r['outcome'] for r in result['rows']] == [
        None, 'duplicate', 'duplicate', 'unreadable_date', 'no_subject_id', 'blank_value', 'unreadable_date', None,
        'duplicate', None, 'duplicate', 'blank_value']
    c = measure.read_counts(result)
    assert {k: c[k] for k in ('rows', 'tests', 'blank_value', 'no_subject_id', 'unreadable_date', 'duplicate',
                              'differing', 'subjects', 'matched', 'unmatched', 'without_test')} == {
        'rows': 12, 'tests': 3, 'blank_value': 2, 'no_subject_id': 1, 'unreadable_date': 2, 'duplicate': 4,
        'differing': 2, 'subjects': 3, 'matched': 2, 'unmatched': 1, 'without_test': 0}
    assert c['tests'] + sum(c[k] for k in measure.OUTCOMES) == c['rows']
    assert [t[1] for t in record(result, 'S1')['tests']] == ['5'] and [t[1] for t in record(result, '007')['tests']] \
        == ['1']
    written = measure.test_rows(result)
    assert [r['file_row'] for r in written] == [str(k) for k in range(2, 14)]
    unmatched = [r for r in written if r['matched'] == 'false']
    assert len(unmatched) == 4  # X9 twice, and the two rows with no subject ID
    for r in unmatched:
        assert {k for k, v in r.items() if v} <= {'file_row', 'counted', 'reason', 'matched'}, r
    assert written[0]['value'] == '5' and written[0]['matched_subject'] == 'S1' and written[0]['counted'] == 'true'


def test_dates_are_year_first_or_follow_the_date_order():
    read = measure.read_date
    day = date(2015, 3, 4).toordinal()
    for text in ('2015-03-04', '20150304', '2015/3/4', '2015.03.04', '2015-3-04'):
        assert read(text) == (day, False, False), text
    for text in ('2015-02-30', '15-03-04', '3/4/15', '2015-03-04 00:00', '', '04.03.15', '2015-03'):
        assert read(text) == (None, False, False), text
    assert read('3/4/2015') == (None, True, False)
    assert read('3/4/2015', 'mdy') == (day, True, False)
    assert read('4.3.2015', 'dmy') == (day, True, False)
    assert read('25/3/2015', 'mdy') == (None, True, True)
    assert read('25/3/2015', 'dmy')[0] == date(2015, 3, 25).toordinal()
    assert read('31/2/2015', 'dmy') == (None, True, False)  # no real date either way: unreadable, no contradiction
    good = ('S1', '2015-01-01', 'x')
    with pytest.raises(ValueError, match='2 dates in "date" are written as day and month'):
        measure.parse(csv_bytes([good, ('S1', '3/4/2015', 'y'), ('S1', '5/6/2015', 'z')]), settings())
    with pytest.raises(ValueError, match='--measure-date-order mdy, but 1 date in "date" can only be day first'):
        measure.parse(csv_bytes([good, ('S1', '25/3/2015', 'y')]), settings(date_order='mdy'))
    file = measure.parse(csv_bytes([good, ('S1', '3/4/15', 'y'), ('S1', '3/4/2015', '')]), settings())
    # a row with a blank value is not checked for its date
    assert [r['outcome'] for r in file['rows']] == [None, 'unreadable_date', 'blank_value']
    with pytest.raises(ValueError, match='no row of the --measure file has a subject ID, a readable date and a value'):
        measure.parse(csv_bytes([('S1', '3/4/15', 'y')]), settings())


# ---- through the pipeline -----------------------------------------------------------------------------------------

MEASURE_FILE = """\
Subject ID,Visit Date,Score
S001,2016-05-01,11
S001,2015-01-01,9
S002,2017-03-01,10
S003,2017-06-01,8
X01,2016-01-01,7
S001,2018-05-20,
S001,2016-05-01,12
S002,2017-13-01,5
"""
COLUMNS = ('--measure-subject-column', 'Subject ID', '--measure-date-column', 'Visit Date', '--measure-column', 'Score')

MEASURE_BLOCK = """\
Score, an outside measure matched to the MRI sessions
  rows            8 read: 5 tests, 1 blank value, 0 without a subject ID, 1 unreadable date,
                  1 duplicate (1 with a different value)
  subjects        4 in the file: 2 matched to a described subject, 2 unmatched
  tests           3 tests of 2 described subjects, 0 of 2 described subjects with no test
  rule            a test within the window of the later session, before or after it; both sessions have the scans; the
                  earlier session is the subject's first with them and needs no test
  windows         90 d (main), 180 d; minimum spans 3 y (1095 d), 5 y (1826 d)

Score and 3D T1, 1 of 2 subjects qualifies at 90 d
  funnel          2 subjects, 2 with 1+ sessions with the scans, 1 with 2+, 1 with a test within 180 d, 1 within 90 d
  span at 90 d    any: 1, 1+ y: 1, 2+ y: 0, 5+ y: 0
  windows         30 d: 1, 60 d: 1, 90 d: 1, 180 d: 1, 365 d: 1
  3 y apart       0 subjects; with a test within 180 d 0, within 90 d 0
  5 y apart       0 subjects; with a test within 180 d 0, within 90 d 0

Score and 3D T1 + FLAIR, 1 of 2 subjects qualifies at 90 d
  funnel          2 subjects, 1 with 1+ sessions with the scans, 1 with 2+, 1 with a test within 180 d, 1 within 90 d
  span at 90 d    any: 1, 1+ y: 1, 2+ y: 0, 5+ y: 0
  windows         30 d: 1, 60 d: 1, 90 d: 1, 180 d: 1, 365 d: 1
  3 y apart       0 subjects; with a test within 180 d 0, within 90 d 0
  5 y apart       0 subjects; with a test within 180 d 0, within 90 d 0

Score and 3D T1 + FLAIR + T2, 0 of 2 subjects qualify at 90 d
  funnel          2 subjects, 0 with 1+ sessions with the scans, 0 with 2+, 0 with a test within 180 d, 0 within 90 d
  span at 90 d    any: 0, 1+ y: 0, 2+ y: 0, 5+ y: 0
  windows         30 d: 0, 60 d: 0, 90 d: 0, 180 d: 0, 365 d: 0
  3 y apart       0 subjects; with a test within 180 d 0, within 90 d 0
  5 y apart       0 subjects; with a test within 180 d 0, within 90 d 0

Score and 3D T1 + FLAIR + SWI, 0 of 2 subjects qualify at 90 d
  funnel          2 subjects, 0 with 1+ sessions with the scans, 0 with 2+, 0 with a test within 180 d, 0 within 90 d
  span at 90 d    any: 0, 1+ y: 0, 2+ y: 0, 5+ y: 0
  windows         30 d: 0, 60 d: 0, 90 d: 0, 180 d: 0, 365 d: 0
  3 y apart       0 subjects; with a test within 180 d 0, within 90 d 0
  5 y apart       0 subjects; with a test within 180 d 0, within 90 d 0

Score and 3D T1 + FLAIR + DWI, 0 of 2 subjects qualify at 90 d
  funnel          2 subjects, 0 with 1+ sessions with the scans, 0 with 2+, 0 with a test within 180 d, 0 within 90 d
  span at 90 d    any: 0, 1+ y: 0, 2+ y: 0, 5+ y: 0
  windows         30 d: 0, 60 d: 0, 90 d: 0, 180 d: 0, 365 d: 0
  3 y apart       0 subjects; with a test within 180 d 0, within 90 d 0
  5 y apart       0 subjects; with a test within 180 d 0, within 90 d 0

Score and 3D T1 + FLAIR + QSM, 0 of 2 subjects qualify at 90 d
  funnel          2 subjects, 0 with 1+ sessions with the scans, 0 with 2+, 0 with a test within 180 d, 0 within 90 d
  span at 90 d    any: 0, 1+ y: 0, 2+ y: 0, 5+ y: 0
  windows         30 d: 0, 60 d: 0, 90 d: 0, 180 d: 0, 365 d: 0
  3 y apart       0 subjects; with a test within 180 d 0, within 90 d 0
  5 y apart       0 subjects; with a test within 180 d 0, within 90 d 0

Score and 3D T1 + FLAIR + T1_POST, 0 of 2 subjects qualify at 90 d
  funnel          2 subjects, 1 with 1+ sessions with the scans, 0 with 2+, 0 with a test within 180 d, 0 within 90 d
  span at 90 d    any: 0, 1+ y: 0, 2+ y: 0, 5+ y: 0
  windows         30 d: 0, 60 d: 0, 90 d: 0, 180 d: 0, 365 d: 0
  3 y apart       0 subjects; with a test within 180 d 0, within 90 d 0
  5 y apart       0 subjects; with a test within 180 d 0, within 90 d 0

Scanners
"""


def quiet(project, *args):
    """summarize's exit code and its console output, captured without capsys (the measured fixture is shared)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = summarize(project, *args)
    return code, out.getvalue(), err.getvalue()


@pytest.fixture(scope='module')
def measured(tmp_path_factory):
    """build_study's project, summarized without --measure (the plain folder, on a cold cache) and then with
    MEASURE_FILE (the measured folder). By hand, the visits: S001 on 2015-03-10 (3D T1, 3D FLAIR), 2016-04-15 (3D T1,
    2D FLAIR) and 2018-05-20 (2D T1 only); S002 on 2017-01-01 (3D T1, no FLAIR); S003 is not converted. The tests:
    S001's of 2016-05-01 is 16 days after its 2016 visit, so S001 qualifies for 3D T1 and for 3D T1 + FLAIR at every
    window from 30 days, with a span of 402 days (1-2 y); its test of 2015-01-01 is 68 days before its first visit,
    near it at 90 and 180 days, not at 30. S002 has one visit with 3D T1. S003 and X01 match no described subject. No
    SWI: the third set is empty. No pair is 3 years apart. 0.15.0: S001's 2016 visit (a post-contrast 3D T1 in the
    afternoon) is its one visit with 3D T1 + FLAIR + T1_POST."""
    base = tmp_path_factory.mktemp('measured')
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv('FAKE_CONVERTER_DIMS', '1')
        project = base / 'project'
        project.mkdir()
        build_study(project, base, fake_converter_script(base / 'fake_converter.py'))
        files = base / 'score files'
        files.mkdir()
        path = files / 'outside_scores.csv'
        path.write_bytes(MEASURE_FILE.encode())
        code, plain_out, _ = quiet(project)
        assert code == 0
        plain = folders(project)[-1]
        code, out, err = quiet(project, '--measure', path, *COLUMNS)
        assert code == 0, err
        folder = folders(project)[-1]
    return {'project': project, 'base': base, 'path': path, 'plain': plain, 'plain_out': plain_out, 'folder': folder,
            'out': out}


def test_without_measure_every_file_is_unchanged(measured):
    """Without --measure, the summary is the golden text and criteria.json has 0.10.1's keys, with 0.12.0's data_set
    and criteria. With it, the 7 study tables, their 7 plots, the timelines and the 5 data files keep their bytes.
    0.15.0: the timelines are timelines.pdf, the seven-modality timeline and three sets' (3D T1, 3D T1 + FLAIR and 3D
    T1 + FLAIR + T1_POST), each a PDF and its first page. 0.17.0: the plots in plots/ and again in plots/deidentified/,
    the timelines labelled by subject ID on calendar years in plots/ (in data/ from 0.12.1 to 0.16.1)."""
    plain, folder = measured['plain'], measured['folder']
    assert masked(measured['plain_out']) == SUMMARY.format(version=__version__, plots=plots_line(DRAWN),
                                                           data=DATA_LINE)
    criteria = json.loads((plain / 'criteria.json').read_text())
    assert list(criteria) == ['package_version', 'run_id', 'data_set', 'given', 'resolved', 'identity', 'plots',
                              'data', 'protocol_names', 'protocol_check', 'image_check',
                              'criteria']  # 0.28.0: protocol_names; 0.30.0: protocol_check; 0.31.0: image_check
    assert list(criteria['given']) == ['modalities', 'visits_from', 'visits_to', 'no_plots', 'no_data', 'roots_given',
                                       'data_name']
    before, after = digest(plain), digest(folder)
    kept = [name for name in before if name not in ('summary.txt', 'criteria.json')]
    # 0.13.0: with the timelines of 3D T1 and 3D T1 + FLAIR, in plots/ and data/; 0.15.0: and the seven-modality
    # timeline and 3D T1 + FLAIR + T1_POST's; 0.16.0: and the tables of pipeline_status and date_gaps,
    # pipeline_status.png and the problem timeline (S003's visit, not converted). 0.17.0: 8 plots and 12 timeline
    # files in plots/ and again in plots/deidentified/, none in data/. 0.21.0: 5 data files (shared_sittings.csv).
    # 0.26.0: sessions_at_least's table and plot, the not-processed timeline and listed_sessions.csv. 0.28.0: the four
    # protocol_names tables and figures (each figure in plots/ and, drawn alone, in plots/deidentified/),
    # protocol_names.csv and protocol_names.txt. 0.30.0: protocol_settings.csv and protocol_odd_scans.csv. 0.31.0: the
    # image check's flagged_scans.csv and image_measures.csv.
    assert len(kept) == 10 + 2 + 4 + 10 + (2 * (9 + 4 + 14) if plots.available() else 0)
    assert {name: after[name] for name in kept} == {name: before[name] for name in kept}


def test_summarize_with_a_measure(measured):
    """The measure blocks, after the scan sets; the Plots and Data lines; the two tables; criteria.json's measure
    key, with the file's SHA-256 and counts and neither its name nor its path. 0.17.0: the measure timeline is in
    plots/ (in data/ until 0.16.1), never in plots/deidentified/, and the Plots line gives its pages; the Data line
    counts data/'s files only (CSV files, and since 0.28.0 protocol_names.txt), with or without matplotlib, and
    criteria.json lists them alone."""
    out, folder = measured['out'], measured['folder']
    assert '\n\n' + MEASURE_BLOCK in out
    assert plots_line('Plots: 38 written in plots/ (subject IDs and session dates; timelines: 7 PDFs, 7 pages; measure '
                      'timeline: 1 page), 36 in plots/deidentified/ to share, with their tables in tables/'
                      f'{SKIPS}\n') in out  # 0.28.0: + 4 protocol_names
    assert f'\nData: 14 files in data/ (subject IDs, dates and measure values; {SHARE})\n' in out
    assert (folder / 'summary.txt').read_text(encoding='utf-8') == out
    pairs = {key: table(folder, f'measure_pairs_{key}') for key in SET_KEYS}
    # 0.13.0: the funnel is all subjects and 1+ to 5+ visits with the set, no test window: 6 + 4 + 5 rows.
    assert all(list(rows[0]) == ['set', 'panel', 'bin', 'subjects'] and len(rows) == 15 for rows in pairs.values())
    assert [r['bin'] for r in pairs['t1'] if r['panel'] == 'funnel'] == ['all subjects'] + [
        f'{n}+ sessions w/ scan set' for n in range(1, 6)]
    assert [(r['set'], r['panel'], r['bin'], r['subjects']) for key in SET_KEYS for r in pairs[key]
            if r['subjects'] != '0'] == [  # 0.17.0: the span steps, "at least" (1-2 y: 1 until 0.16.1)
        ('3D T1', 'funnel', 'all subjects', '2'), ('3D T1', 'funnel', '1+ sessions w/ scan set', '2'),
        ('3D T1', 'funnel', '2+ sessions w/ scan set', '1'), ('3D T1', 'span', 'any', '1'),
        ('3D T1', 'span', '1+ y', '1'),
        *[('3D T1', 'windows', f'{w} d', '1') for w in (30, 60, 90, 180, 365)],
        ('3D T1 + FLAIR', 'funnel', 'all subjects', '2'), ('3D T1 + FLAIR', 'funnel', '1+ sessions w/ scan set', '1'),
        ('3D T1 + FLAIR', 'funnel', '2+ sessions w/ scan set', '1'), ('3D T1 + FLAIR', 'span', 'any', '1'),
        ('3D T1 + FLAIR', 'span', '1+ y', '1'),
        *[('3D T1 + FLAIR', 'windows', f'{w} d', '1') for w in (30, 60, 90, 180, 365)],
        *[(name, 'funnel', 'all subjects', '2') for name in ('3D T1 + FLAIR + T2', '3D T1 + FLAIR + SWI',
                                                              '3D T1 + FLAIR + DWI', '3D T1 + FLAIR + QSM')],
        ('3D T1 + FLAIR + T1_POST', 'funnel', 'all subjects', '2'),
        ('3D T1 + FLAIR + T1_POST', 'funnel', '1+ sessions w/ scan set', '1')]
    for years, days in (('3', '1095'), ('5', '1826')):
        spans = table(folder, f'measure_spans_{years}y')
        assert list(spans[0]) == ['set', 'min_years', 'min_days', 'step', 'subjects']
        assert [(r['min_years'], r['min_days'], r['step']) for r in spans[:3]] == [
            (years, days, f'2 sessions {years}+ y apart'), (years, days, 'and a test within 180 d'),
            (years, days, 'and a test within 90 d')]
        assert len(spans) == 7 * 3 and {r['subjects'] for r in spans} == {'0'}  # 0.15.0: seven sets a step
    text = (folder / 'criteria.json').read_text()
    criteria = json.loads(text)['measure']
    assert criteria['given'] == {'measure': True, 'column': 'Score', 'subject_column': 'Subject ID',
                                 'date_column': 'Visit Date', 'date_order': None, 'name': None, 'windows': None,
                                 'side': None, 'min_years': None, 'sets': None}
    assert criteria['resolved'] == {'column': 'Score', 'subject_column': 'Subject ID', 'date_column': 'Visit Date',
                                    'date_order': None, 'name': 'Score', 'windows': [90, 180], 'main_window': 90,
                                    'side': 'either', 'min_years': [3.0, 5.0], 'min_days': [1095, 1826],
                                    'sets': SET_KEYS,
                                    'sensitivity_windows': [30, 60, 90, 180, 365]}
    assert criteria['file'] == {'sha256': hashlib.sha256(MEASURE_FILE.encode()).hexdigest(), 'encoding': 'utf-8',
                                'delimiter': ',', 'rows': 8, 'tests': 5, 'blank_values': 1, 'no_subject_id': 0,
                                'unreadable_dates': 1, 'duplicates': 1, 'duplicates_differing': 1, 'subjects': 4,
                                'matched_subjects': 2, 'unmatched_subjects': 2, 'described_without_test': 0}
    files = json.loads(text)['data']['files']
    assert files[6:] == ['data/flagged_scans.csv', 'data/image_measures.csv', 'data/protocol_names.csv',
                         'data/protocol_names.txt', 'data/protocol_settings.csv', 'data/protocol_odd_scans.csv',
                         'data/measure_tests.csv',
                         'data/measure_subjects.csv']  # 0.28.0; 0.30.0: the protocol check's two; 0.31.0: the image
    # check's two
    assert sorted(p.name for p in (folder / 'data').iterdir()) == sorted(f.split('/')[1] for f in files)
    for name in ('outside_scores', 'score files', str(measured['base']), measured['base'].as_posix()):
        assert name not in text, name
    if plots.available():
        names, copies = plot_folders(folder)
        measure_plots = [f'measure_pairs_{key}.png' for key in SET_KEYS] + ['measure_spans_3y.png',
                                                                             'measure_spans_5y.png']
        # 7 study plots, pipeline_status (0.16.0), 7 measure_pairs, 2 measure_spans, and 6 timelines with their first
        # pages (0.15.0: the seven-modality timeline; 0.16.0: the problem timeline), in both folders; the measure
        # timeline, a PDF and its one page, in plots/ only (0.17.0).
        assert copies == sorted([*PLOT_FILES, *measure_plots])
        assert names == sorted([*copies, 'measure_timeline.pdf', 'measure_timeline_p1.png'])


def data_csv(folder, name):
    with (folder / 'data' / name).open(newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def test_every_bar_is_rebuilt_from_measure_subjects_csv(measured):
    """Every bar of both tables is a column sum of measure_subjects.csv's flags, the funnel's first its rows."""
    folder = measured['folder']
    subjects = data_csv(folder, 'measure_subjects.csv')
    assert [(r['row'], r['subject_id'], r['group'], r['sessions'], r['tests']) for r in subjects] == [
        ('1', 'S001', 't1_flair', '3', '2'), ('2', 'S002', 'none', '1', '1')]
    s001 = subjects[0]
    assert {k: s001[k] for k in ('t1_sessions', 't1_first_session', 't1_last_session', 't1_first_to_last_days',
                                 't1_w90_later_session', 't1_w90_span_days', 't1_w90_test_date', 't1_w90_gap_days',
                                 't1_w90_value', 't1_w90_test_near_earlier', 't1_flair_swi_sessions',
                                 't1_flair_swi_first_session')} == {
        't1_sessions': '2', 't1_first_session': '2015-03-10', 't1_last_session': '2016-04-15',
        't1_first_to_last_days': '402',
        't1_w90_later_session': '2016-04-15', 't1_w90_span_days': '402', 't1_w90_test_date': '2016-05-01',
        't1_w90_gap_days': '16', 't1_w90_value': '11', 't1_w90_test_near_earlier': 'true',
        't1_flair_swi_sessions': '0',
        't1_flair_swi_first_session': ''}

    def total(column):
        return str(sum(r[column] == 'true' for r in subjects))

    names = {name: key for key, name, *_ in tables.SCAN_SETS}
    flags = {'span': {'any': 'span_any', '1+ y': 'span_1y_plus', '2+ y': 'span_2y_plus', '5+ y': 'span_5y_plus'}}
    pairs = [r for key in SET_KEYS for r in table(folder, f'measure_pairs_{key}')]
    for r in pairs:
        key = names[r['set']]
        if r['bin'] == 'all subjects':
            assert r['subjects'] == str(len(subjects))
        elif r['panel'] == 'funnel' and r['bin'].endswith('w/ scan set'):
            assert r['subjects'] == total(f"{key}_sessions_{r['bin'][0]}plus"), r
        elif r['panel'] == 'span':
            assert r['subjects'] == total(f"{key}_{flags['span'][r['bin']]}"), r
        else:
            assert r['subjects'] == total(f"{key}_w{r['bin'].split()[-2]}"), r
    for r in table(folder, 'measure_spans_3y') + table(folder, 'measure_spans_5y'):
        key, years = names[r['set']], r['min_years']
        column = f'{key}_ge{years}y' if r['step'].startswith('2 sessions') else \
            f"{key}_ge{years}y_w{r['step'].split()[-2]}"
        assert r['subjects'] == total(column), r
    # 5 columns, then per set 4, per set and window 6, and per set 20 flags (0.13.0: 3+, 4+ and 5+ visits joined the
    # 17): 5 + 7 x (4 + 2 x 6 + 20), seven sets since 0.15.0.
    assert list(subjects[0])[-1] == 't1_flair_t1post_ge5y_w90' and len(subjects[0]) == 257
    assert {k: s001[k] for k in ('t1_flair_t1post_sessions', 't1_flair_t1post_first_session',
                                 't1_flair_t1post_sessions_1plus', 't1_flair_t1post_sessions_2plus')} == {
        't1_flair_t1post_sessions': '1', 't1_flair_t1post_first_session': '2016-04-15',
        't1_flair_t1post_sessions_1plus': 'true', 't1_flair_t1post_sessions_2plus': 'false'}
    assert [c for c in subjects[0] if c.startswith('t1_sessions_')] == [f't1_sessions_{n}plus'
                                                                        for n in range(1, 6)]
    assert {k: s001[k] for k in ('t1_sessions_2plus', 't1_sessions_3plus', 't1_flair_sessions_2plus')} == {
        't1_sessions_2plus': 'true', 't1_sessions_3plus': 'false', 't1_flair_sessions_2plus': 'true'}


def test_measure_tests_csv_says_why_each_row_counts(measured):
    rows = data_csv(measured['folder'], 'measure_tests.csv')
    assert list(rows[0])[:9] == ['file_row', 'counted', 'reason', 'matched', 'subject_id', 'matched_subject', 'date',
                                 'test_date', 'value']
    assert len(rows[0]) == 9 + 7 * 2 * 2
    assert [(r['file_row'], r['counted'], r['reason'], r['matched'], r['subject_id'], r['test_date'], r['value'])
            for r in rows] == [
        ('2', 'true', '', 'true', 'S001', '2016-05-01', '11'), ('3', 'true', '', 'true', 'S001', '2015-01-01', '9'),
        ('4', 'true', '', 'true', 'S002', '2017-03-01', '10'), ('5', 'true', '', 'false', '', '', ''),
        ('6', 'true', '', 'false', '', '', ''), ('7', 'false', 'blank_value', 'true', 'S001', '2018-05-20', ''),
        ('8', 'false', 'duplicate', 'true', 'S001', '2016-05-01', '12'),
        ('9', 'false', 'unreadable_date', 'true', 'S002', '', '5')]
    assert (rows[0]['t1_w180_session'], rows[0]['t1_w90_gap_days'], rows[0]['t1_flair_w90_session']) == (
        '2016-04-15', '16', '2016-04-15')
    assert (rows[1]['t1_w90_session'], rows[1]['t1_w90_gap_days']) == ('2015-03-10', '-68')
    assert (rows[2]['t1_w90_gap_days'], rows[2]['t1_flair_w90_session']) == ('59', '')
    assert all(rows[3][k] == '' for k in rows[3] if k not in ('file_row', 'counted', 'reason', 'matched'))


def test_the_date_window_limits_the_visits_not_the_tests(measured):
    """--visits-to 2016-04-30 keeps S001's first two visits, and its test of 2016-05-01, past the window, still pairs
    with the second. --visits-from 2016-01-01 leaves S001 one visit with 3D T1: the 2015 visit is never used."""
    project = measured['project']
    code, out, _ = quiet(project, '--dry-run', '--sessions-to', '2016-04-30', '--measure', measured['path'], *COLUMNS)
    assert code == 0 and 'Score and 3D T1, 1 of 1 subject qualifies at 90 d' in out
    assert '  span at 90 d    any: 1, 1+ y: 1, 2+ y: 0, 5+ y: 0\n' in out
    code, out, _ = quiet(project, '--dry-run', '--sessions-from', '2016-01-01', '--measure', measured['path'], *COLUMNS)
    assert code == 0 and 'Score and 3D T1, 0 of 2 subjects qualify at 90 d' in out


def test_no_data_dry_run_and_no_plots_with_a_measure(measured, monkeypatch):
    """--no-data writes no measure file; a dry run prints the blocks and writes nothing; --no-plots, or no
    matplotlib, writes the two tables and draws nothing, and the Data line counts data/'s files (0.17.0: it no longer
    says why the timelines are not drawn; the Plots line does). 0.17.0: with --no-data and the plots drawn, plots/
    holds neither the timelines nor the measure timeline, and plots/deidentified/ is complete."""
    project, path = measured['project'], measured['path']
    before = digest(project)
    code, out, _ = quiet(project, '--dry-run', '--measure', path, *COLUMNS)
    assert code == 0 and '\n\n' + MEASURE_BLOCK in out and out.endswith(
        'Plots: not drawn (dry run)\nData: not written (dry run)\nDry run: nothing was written; run without --dry-run '
        'to write the folder.\n')
    assert digest(project) == before
    code, out, _ = quiet(project, '--no-data', '--no-plots', '--measure', path, *COLUMNS)
    assert code == 0 and 'Data: not written (--no-data)\n' in out
    folder = folders(project)[-1]
    assert not (folder / 'data').exists()
    assert json.loads((folder / 'criteria.json').read_text())['data'] == {'written': False, 'files': []}
    if plots.available():
        code, out, _ = quiet(project, '--no-data', '--measure', path, *COLUMNS)
        assert code == 0
        assert 'Plots: 18 written in plots/ (no subject IDs or dates: --no-data), 36 in plots/deidentified/ to share ' \
               f'(timelines: 7 PDFs, 7 pages), with their tables in tables/{SKIPS}\nData: not written (--no-data)\n' \
            in out
        folder = folders(project)[-1]
        names, copies = plot_folders(folder)
        assert names == sorted(COPIED + [f'measure_pairs_{key}.png' for key in SET_KEYS] +
                               ['measure_spans_3y.png', 'measure_spans_5y.png'])
        assert copies == sorted(names + [name for name in PLOT_FILES if name not in COPIED])
        assert not (folder / 'data').exists()
    monkeypatch.setitem(__import__('sys').modules, 'matplotlib', None)
    for args, reason in ((('--no-plots',), '--no-plots'), ((), 'install mri-dicom-pipeline[plots]')):
        code, out, _ = quiet(project, *args, '--measure', path, *COLUMNS)
        assert code == 0
        assert f'\nData: 14 files in data/ (subject IDs, dates and measure values; {SHARE})\n' in out
        assert reason in next(line for line in out.split('\n') if line.startswith(('Plots:', 'plots skipped')))
        folder = folders(project)[-1]
        assert not (folder / 'plots').exists()
        assert {f'measure_pairs_{key}.csv' for key in SET_KEYS} | {'measure_spans_3y.csv', 'measure_spans_5y.csv'} <= \
            {p.name for p in (folder / 'tables').iterdir()}
        assert sorted(p.name for p in (folder / 'data').iterdir()) == [
            'flagged_scans.csv', 'image_measures.csv', 'listed_sessions.csv', 'measure_subjects.csv',
            'measure_tests.csv', 'pipeline_uploads.csv', 'protocol_names.csv', 'protocol_names.txt',
            'protocol_odd_scans.csv', 'protocol_settings.csv', 'scans.csv', 'sessions.csv', 'shared_sittings.csv',
            'subjects.csv']


def test_measure_plots_are_skipped_when_no_subject_has_a_test(measured, tmp_path):
    path = tmp_path / 'other.csv'
    path.write_text('Subject ID,Visit Date,Score\nX01,2016-01-01,7\nX02,2016-02-01,8\n')
    code, out, _ = quiet(measured['project'], '--measure', path, *COLUMNS)
    assert code == 0
    # 0.17.0: the measure timeline's skip is named in the Plots line (the Data line said it until 0.16.1).
    assert plots_line('Plots: 27 written in plots/ (subject IDs and session dates; timelines: 7 PDFs, 7 pages), 27 in '
                      'plots/deidentified/ to share, with their tables in tables/; skipped: date gaps (no dates '
                      'differ); Score pairs (no subject has a test); Score spans (no subject has a test); measure '
                      f'timeline (no subject has a test); {SET_SKIPS[len("; skipped: "):]}\n') in out
    assert f'\nData: 14 files in data/ (subject IDs, dates and measure values; {SHARE})\n' in out
    folder = folders(measured['project'])[-1]
    for name in [f'measure_pairs_{key}' for key in SET_KEYS] + ['measure_spans_3y', 'measure_spans_5y']:
        assert (folder / 'tables' / f'{name}.csv').read_text(encoding='utf-8').count('\n') == 1
    assert 'Score and 3D T1, 0 of 2 subjects qualify at 90 d' in out
    assert '  tests           0 tests of 0 described subjects, 2 of 2 described subjects with no test\n' in out


def test_measure_values_and_dates_stay_in_data(measured, monkeypatch):
    """A file of distinctive values on the multi-visit study, so both plots draw: no value, file name or path reaches
    the console, any figure or a file outside data/, where the values are. 0.17.0: the measure timeline is in plots/
    (data/'s until 0.16.1), beside the timelines labelled by subject ID, and shows no value; no subject ID, visit or
    test date reaches plots/deidentified/, tables/, summary.txt, criteria.json, the console or any figure but those."""
    pytest.importorskip('matplotlib')
    from matplotlib.text import Text
    from mri_dicom_pipeline.plots import style
    base = measured['base']
    secret = base / 'SECRET_FOLDER'
    secret.mkdir()
    path = secret / 'SECRET_FILE.csv'
    values = ['SECRETVALUE_A', 'SECRETVALUE_B', 'SECRETVALUE_C']
    path.write_text('Subject ID,Visit Date,Score\n' + ''.join(
        f'{s},{d},{v}\n' for (s, d), v in zip((('S001', '2016-05-01'), ('S001', '2015-01-01'), ('S002', '2017-03-01')),
                                              values)))
    saved = []
    png, pdf = style.save_png, style.save_pdf

    def collect(fig, target):
        fig.canvas.draw()
        saved.append((target.parent.name, target.name, [t.get_text() for t in fig.findobj(Text)]))

    monkeypatch.setattr(style, 'save_png', lambda fig, target: (collect(fig, target), png(fig, target)))
    monkeypatch.setattr(style, 'save_pdf', lambda figures, target: ([collect(f, target) for f in figures],
                                                                    pdf(figures, target)))
    code, out, err = quiet(measured['project'], '--measure', path, *COLUMNS)
    assert code == 0, err
    folder = folders(measured['project'])[-1]
    assert {parent for parent, *_ in saved} == {'plots', 'deidentified'}
    assert any('Score and 3D T1: two MRI sessions and a test near the later' in t for parent, _, texts in saved
               if parent == 'plots' for t in texts)
    private = {name for parent, name, _ in saved if parent == 'plots' and name.startswith(('timelines', 'measure'))}
    assert {'measure_timeline.pdf', 'measure_timeline_p1.png', 'timelines.pdf'} <= private
    assert not [name for parent, name, _ in saved if parent == 'deidentified' and name.startswith('measure_timeline')]
    every = [t for _, _, texts in saved for t in texts]
    corpus = [out, err] + [t for parent, name, texts in saved if name not in private for t in texts]
    corpus += [p.read_text(encoding='utf-8') for p in folder.rglob('*') if p.suffix in ('.csv', '.txt', '.json')
               and p.parent.name != 'data']
    corpus += [searchable_bytes(p).decode('utf-8', 'replace') for p in (folder / 'plots/deidentified').iterdir()]
    hidden = values + ['SECRET_FILE', 'SECRET_FOLDER', str(base), base.as_posix()]
    needles = hidden + ['S001', 'S002', 'X01']
    needles += ['2015-03-10', '2016-04-15', '2018-05-20', '2017-01-01', '2016-05-01', '2015-01-01', '2017-03-01',
                '20150310', '20160415', '20170101', '20160501']
    assert not [n for n in needles if any(n in text for text in corpus)]
    assert not [n for n in hidden if any(n in text for text in every)]
    held = b''.join(p.read_bytes() for p in (folder / 'data').iterdir())
    assert all(v.encode() in held for v in values) and b'SECRET_FILE' not in held and b'SECRET_FOLDER' not in held


SENTINEL_VALUE = 'VALSENTINEL'
WHOLE_DAYS = '--measure-windows: a comma-separated list of whole days'


def test_every_measure_problem_is_refused_before_any_header_is_read(measured, tmp_path, monkeypatch):
    """Each refusal exits 2 with its message, reads no header (session_metadata is never called), writes no folder
    and no history row, and what it prints shows no value, ID, date, file or folder. The ambiguous match is refused
    after the lock, before any header: it leaves an aborted history row."""
    project = measured['project']
    files = tmp_path / 'measure files'
    files.mkdir()

    def file(name, text, encoding='utf-8'):
        path = files / name
        path.write_bytes(text.encode(encoding))
        return path

    good = file('good_file.csv', f'Subject ID,Visit Date,Score\nS001,2016-05-01,{SENTINEL_VALUE}1\n')
    read = []
    original = selection_metadata.session_metadata
    monkeypatch.setattr(selection_metadata, 'session_metadata',
                        lambda entry, *a, **k: read.append(entry['label']) or original(entry, *a, **k))
    cases = [
        (('--measure-column', 'Score'), '--measure-column needs --measure'),
        (('--measure-windows', '90', '--measure-side', 'after'), '--measure-windows and --measure-side need --measure'),
        (('--measure', good), '--measure needs --measure-column, the column that holds the test\'s value'),
        (('--measure', good, *COLUMNS, '--measure-windows', '90,x'), WHOLE_DAYS),
        (('--measure', good, *COLUMNS, '--measure-windows=-5'), WHOLE_DAYS),
        (('--measure', good, *COLUMNS, '--measure-windows', '90,90'), '--measure-windows: 90 is given twice'),
        (('--measure', good, *COLUMNS, '--measure-windows', '1,2,3,4,5'), '--measure-windows takes at most 4 windows'),
        (('--measure', good, *COLUMNS, '--measure-min-years', '3,y'),
         '--measure-min-years: a comma-separated list of years'),
        (('--measure', good, *COLUMNS, '--measure-min-years', '3,3.0'), '--measure-min-years: 3 is given twice'),
        (('--measure', good, *COLUMNS, '--measure-sets', 't1,t2'),
         '--measure-sets: unknown set t2; sets are t1, t1_flair, t1_flair_t2, t1_flair_swi, t1_flair_dwi, '
         't1_flair_qsm and t1_flair_t1post'),
        (('--measure', good, *COLUMNS, '--measure-name', 'Größe'), '--measure-name: plain ASCII'),
        (('--measure', good, '--measure-column', 'Score', '--measure-subject-column', 'Score'),
         'must name three different columns'),
        (('--measure', files / 'absent.csv', *COLUMNS), '--measure: no such file'),
        (('--measure', files, *COLUMNS), '--measure is a folder, not a file'),
        (('--measure', file('wide_file.csv', 'Subject ID,Visit Date,Score\nS001,2016-05-01,1\n', 'utf-16'), *COLUMNS),
         'the --measure file is not text saved as UTF-8 or Windows-1252'),
        (('--measure', good, *COLUMNS[:4], '--measure-column', 'Nope'),
         'the --measure file has no column "Nope" (--measure-column); names must match exactly'),
        (('--measure', good, '--measure-column', 'Score', '--measure-date-column', 'Visit Date'),
         'the --measure file has no column "subject_id" (--measure-subject-column)'),
        (('--measure', file('header_file.csv', 'Subject ID,Visit Date,Score\n'), *COLUMNS),
         'the --measure file has no rows'),
        (('--measure', file('twice_file.csv', 'Subject ID,Visit Date,Score,Score\nS001,2016-05-01,1,2\n'), *COLUMNS),
         'the --measure file has the column "Score" twice'),
        (('--measure', file('dmy_file.csv', f'Subject ID,Visit Date,Score\nS001,1/5/2016,{SENTINEL_VALUE}2\n'),
          *COLUMNS),
         '1 date in "Visit Date" is written as day and month (M/D/YYYY or D/M/YYYY): give --measure-date-order'),
        (('--measure', file('order_file.csv', f'Subject ID,Visit Date,Score\nS001,25/4/2016,{SENTINEL_VALUE}3\n'),
          *COLUMNS, '--measure-date-order', 'mdy'),
         '--measure-date-order mdy, but 1 date in "Visit Date" can only be day first'),
        (('--measure', file('blank_file.csv', 'Subject ID,Visit Date,Score\nS001,2016-05-01,\n'), *COLUMNS),
         'no row of the --measure file has a subject ID, a readable date and a value in "Score"'),
    ]
    rows_before = len(history(project))
    names_before = folders(project)
    for args, message in cases:
        code, out, err = quiet(project, *args)
        assert code == 2, args
        assert message in err, (args, err)
        assert not read, args
        for secret in (SENTINEL_VALUE, 'S001', '2016', 'good_file', 'measure files', str(tmp_path),
                       tmp_path.as_posix()):
            assert secret not in err + out, (args, secret)
    assert folders(project) == names_before and len(history(project)) == rows_before
    # Two pipeline subjects equal as numbers, 0123 and 123, prepared only: the cell 123 matches both.
    other = study_project(tmp_path, 'twins', [('0123', '20150310', None), ('123', '20150311', None)])
    for subject, day in (('0123', '20150310'), ('123', '20150311')):
        archive_objects(other, f'{subject}_{day}.zip', exam(tmp_path, day, [(3, 'SAG 3D T1', '100500', T1, None)]))
    assert call(other, 'prepare') == 0
    path = file('twins_file.csv', f'Subject ID,Visit Date,Score\n123,2015-03-10,{SENTINEL_VALUE}4\n')
    code, out, err = quiet(other, '--measure', path, *COLUMNS)
    assert code == 2
    assert 'ERROR: 1 subject ID in the --measure file matches more than one subject of the pipeline' in err
    assert not read and not (other / 'Reports/summary').exists()
    assert '0123' not in err and SENTINEL_VALUE not in err
    assert history(other)[-1]['stage'] == 'summarize' and history(other)[-1]['outcome'] == 'aborted'


def test_measure_sets_follow_summarizes_scan_rules(tmp_path, converter):
    """Two visits a year apart per subject, the same scans at both, a test 10 days after each. A01: 3D T1, FLAIR and
    SWI: every set. A02: a 2D T1 SE instead: none, T1 must be 3D. A03: a post-contrast 3D T1 (a T1_POST): none. A04:
    a phase-only SWI: 3D T1 and 3D T1 + FLAIR, not + SWI. A05: a 3D T1 with no size: every set."""
    flair, swi = (5, 'AX FLAIR', '101000', FLAIR, None), (7, 'AX SWI', '102000', SWI, None)
    scans = {'A01': [(3, 'SAG 3D T1', '100500', T1, None), flair, swi],
             'A02': [(4, 'AX T1 SE', '100000', T1_SE, THICK), flair, swi],
             'A03': [(3, 'SAG 3D T1 POST', '100500', dict(T1, ContrastBolusAgent='GADAVIST'), None), flair, swi],
             'A04': [(3, 'SAG 3D T1', '100500', T1, None), flair, (7, 'AX SWI', '102000', SWI_PHASE_ONLY, None)],
             'A05': [(3, 'SAG 3D T1', '100500', NO_SIZE, None), flair, swi]}
    visits = [(s, d, scans[s]) for s in scans for d in ('20150105', '20160110')]
    project = study_project(tmp_path, 'sets', visits)
    for subject, day, own in visits:
        archive_objects(project, f'{subject}_{day}.zip', exam(tmp_path, day, own))
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0
    path = tmp_path / 'tests.csv'
    path.write_text('subject_id,date,score\n' + ''.join(f'{s},{d[:4]}-{d[4:6]}-{int(d[6:]) + 10:02d},{k}\n'
                                                         for k, (s, d, _) in enumerate(visits)))
    code, out, err = quiet(project, '--no-plots', '--measure', path, '--measure-column', 'score')
    assert code == 0, err
    folder = folders(project)[-1]
    groups = {r['subject_id']: r['group'] for r in data_csv(folder, 'measure_subjects.csv')}
    # 0.12.0: the group is the first set qualified with in 3D T1 + FLAIR, 3D T1, then the others: every subject with
    # 3D T1 + FLAIR + SWI is in 3D T1 + FLAIR's group, and its row names + SWI.
    assert groups == {'A01': 't1_flair', 'A05': 't1_flair', 'A04': 't1_flair', 'A02': 'none', 'A03': 'none'}
    flags = {r['subject_id']: r['t1_flair_swi_w90'] for r in data_csv(folder, 'measure_subjects.csv')}
    assert flags == {'A01': 'true', 'A05': 'true', 'A04': 'false', 'A02': 'false', 'A03': 'false'}
    assert 'score and 3D T1, 3 of 5 subjects qualify at 90 d' in out
    assert 'score and 3D T1 + FLAIR + SWI, 2 of 5 subjects qualify at 90 d' in out
