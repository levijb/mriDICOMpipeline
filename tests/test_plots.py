"""The plots (0.10.0): the pure tables of plots/tables.py, and the drawing, which must show exactly its table.

The study plots take synthetic visit records built here; the plots across visits (summarize.longitudinal, the cohort
command's until 0.11.0) take lanes and day lists. The drawing tests need matplotlib (the plots extra) and skip without
it.
"""
from collections import Counter
from datetime import date, timedelta
import random

import pytest

from mri_dicom_pipeline import describe, plots
from mri_dicom_pipeline.plots import tables
from mri_dicom_pipeline.summarize import chain

from test_chain import brute_force

START = date(2015, 1, 1).toordinal()


def visit(subject, day, modalities, scanner='GE 3 T', quality='3D <=1.0 mm', acq=None):
    """A visit record: modalities {name: [family, ...]}; acq, the acquisition type, follows the quality bin unless
    given."""
    acq = acq if acq is not None else '2D' if quality == '2D' else '' if quality == 'unknown' else '3D'
    return {'subject': subject, 'day': START + day, 'year': date.fromordinal(START + day).year, 'scanner': scanner,
            'modalities': {m: [{'quality': quality, 'family': f, 'acq': acq} for f in families]
                           for m, families in modalities.items()}}


def test_quality_bins_and_their_limits():
    """The largest native side bins a 3D scan; each limit is inclusive, within the tolerance. 0.14.0 adds 3D <=1.5 mm
    between <=1.3 and coarser, so 1.31 mm, coarser before, is <=1.5 mm."""
    q = describe.quality_bin
    assert describe.QUALITY_BINS == ('3D <=1.0 mm', '3D <=1.3 mm', '3D <=1.5 mm', '3D coarser', '2D', 'unknown')
    assert describe.QUALITY_LIMITS_MM == (1.0, 1.3, 1.5)
    assert q('3D', 1.0) == q('3D', 1.0000005) == q('3D', 0.5) == '3D <=1.0 mm'
    assert q('3D', 1.00001) == q('3D', 1.3) == q('3D', 1.3000005) == '3D <=1.3 mm'
    assert q('3D', 1.30001) == q('3D', 1.31) == q('3D', 1.4) == q('3D', 1.5) == q('3D', 1.5000005) == '3D <=1.5 mm'
    assert q('3D', 1.50001) == q('3D', 1.51) == q('3D', 6.0) == '3D coarser'
    assert q('3D', describe.largest_side('0.94x0.94x1.40')) == '3D <=1.5 mm'
    assert q('3D', describe.largest_side('1.12x1.12x1.50')) == '3D <=1.5 mm'
    assert q('3D', describe.largest_side('0.94x0.94x1.60')) == '3D coarser'
    assert q('2D', 0.5) == q('2D', 1.4) == q('2D', 9.0) == q('2D', None) == '2D'
    assert q(None, 1.0) == q('', 1.0) == q('3D', None) == 'unknown'
    assert describe.best_quality(['2D', 'unknown', '3D coarser']) == '3D coarser'
    assert describe.best_quality(['3D coarser', '3D <=1.5 mm', '2D']) == '3D <=1.5 mm'
    assert describe.best_quality(['3D <=1.5 mm', '3D <=1.3 mm']) == '3D <=1.3 mm'
    assert describe.best_quality([]) == 'unknown'
    assert describe.largest_side('0.94x0.94x1.20') == 1.2 and describe.largest_side('') is None
    assert describe.largest_side('1x1') is None


def test_scanner_and_field_labels():
    assert describe.scanner_label(3.0, 'SIEMENS') == 'SIEMENS 3 T'
    assert describe.scanner_label(15000, 'GE') == 'GE 1.5 T'  # gauss
    assert describe.scanner_label(2.89, 'GE') == 'GE 3 T'
    assert describe.scanner_label(4.7, 'GE') == 'GE 4.7 T'
    assert describe.scanner_label(None, 'GE') == 'GE (field unknown)'  # 0.10.1: no comma, one item in a list
    assert describe.scanner_label(3.0, None) == 'unknown 3 T'
    assert describe.scanner_label(None, None) == describe.scanner_label('', '') == 'unknown'
    assert describe.field_label('2.89') == describe.field_label(3) == '3 T'
    visits = [visit('a', 0, {}, scanner=describe.scanner_label(None, 'PHILIPS')),
              visit('b', 0, {}, scanner=describe.scanner_label(1.5, 'CANON'))]
    plot = tables.scanners_by_year(visits, [], 'scope')
    assert [(r['scanner'], r['sessions']) for r in plot.rows] == [('CANON 1.5 T', 1), ('PHILIPS (field unknown)', 1)]
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import style
    with style.context():
        texts = style.figure_text(drawn(plot))
    assert 'PHILIPS (field unknown)' in texts and not any('field unknown' in t and ',' in t for t in texts)


def test_visit_and_span_bins_at_their_edges():
    """0.17.0: the measure's span steps count "at least" (any, 1+ y, 2+ y, 5+ y), each from its SPAN_LIMITS bound,
    where 0.11.0's bins put a span in one (<1 y, 1-2 y, 2-5 y, 5+ y)."""
    assert describe.SPAN_LIMITS == tuple(chain.bound_days(y * chain.UNIT_DAYS['y'], True) for y in (1, 2, 5)) == \
        (365, 730, 1826)
    assert describe.SPAN_STEPS == ('any', '1+ y', '2+ y', '5+ y')
    assert [describe.span_steps(d) for d in (0, 364, 365, 729, 730, 1825, 1826)] == [
        ['any'], ['any'], ['any', '1+ y'], ['any', '1+ y'], ['any', '1+ y', '2+ y'], ['any', '1+ y', '2+ y'],
        ['any', '1+ y', '2+ y', '5+ y']]
    assert not hasattr(describe, 'SPAN_LABELS') and not hasattr(describe, 'span_bin')
    # 0.12.0: visits 1 to 9, then 10+; follow-up one visit, then one-year bins of whole days to 10+ y.
    assert describe.VISIT_BINS == ('1', '2', '3', '4', '5', '6', '7', '8', '9', '10+')
    assert [describe.visits_bin(n) for n in (1, 4, 5, 9, 10, 37)] == ['1', '4', '5', '9', '10+', '10+']
    assert describe.FOLLOW_LIMITS == tuple(chain.bound_days(y * chain.UNIT_DAYS['y'], True) for y in range(1, 11))
    assert describe.FOLLOW_LIMITS[:3] == (365, 730, 1095) and describe.FOLLOW_LIMITS[-1] == 3652
    assert [describe.follow_bin(n, d) for n, d in ((1, 0), (2, 0), (2, 364), (2, 365), (3, 1095), (2, 3651),
                                                   (2, 3652), (9, 9000))] == [
        '1 session', '<1 y', '<1 y', '1-2 y', '3-4 y', '9-10 y', '10+ y', '10+ y']
    assert describe.FOLLOW_LABELS == ('1 session', '<1 y', '1-2 y', '2-3 y', '3-4 y', '4-5 y', '5-6 y', '6-7 y',
                                      '7-8 y', '8-9 y', '9-10 y', '10+ y')
    assert describe.MODALITY_ORDER[0] == 'T1' and describe.MODALITY_ORDER[-1] == 'LOCALIZER'


def units(**acqs):
    """A visit's modalities, each with acquisitions of the given types: units(T1=['3D'], FLAIR=['2D', '3D'])."""
    return {m: [{'quality': '3D <=1.0 mm' if a == '3D' else '2D' if a == '2D' else 'unknown', 'family': 'x', 'acq': a}
                for a in found] for m, found in acqs.items()}


def record(subject, day, **acqs):
    return {'subject': subject, 'day': START + day, 'year': date.fromordinal(START + day).year, 'scanner': 'GE 3 T',
            'modalities': units(**acqs)}


def test_modality_combinations_has_seven_fixed_bars_in_three_parts():
    """0.12.0: a visit counts in every bar whose modalities it has, in one part: all 3D (each modality of the bar that
    can be 3D has a 3D acquisition; DWI never is), 3D T1 with another modality only 2D, or no 3D T1 (2D, or an
    unknown type). The first two parts of each bar are the visits with its scan set. 0.15.0 adds T1 + FLAIR + T1_POST,
    last: f's 2D T1_POST counts there as another only 2D, and e's T1_POST with no T1 counts in no bar."""
    visits = [record('a', 0, T1=['3D'], FLAIR=['3D'], T2=['2D']),         # T1, +FLAIR all 3D; +T2 another only 2D
              record('a', 400, T1=['3D'], FLAIR=['2D', '2D'], DWI=['2D']),  # +FLAIR, +DWI: another only 2D
              record('b', 0, T1=['2D', '3D'], FLAIR=['3D'], DWI=['2D']),    # +DWI all 3D: DWI never 3D
              record('c', 0, T1=['2D'], FLAIR=['3D']),                      # no 3D T1
              record('d', 0, T1=[''], FLAIR=['3D'], SWI=['3D']),            # an unknown type: no 3D T1
              record('e', 0, T1_POST=['3D'], FLAIR=['3D']),                 # no T1 at all
              record('f', 0, T1=['3D'], FLAIR=['3D'], QSM=['2D'], SWI=['2D'], T1_POST=['2D'])]
    plot = tables.modality_combinations(visits, [], 'scope')
    found = {(r['combination'], r['part']): r['sessions'] for r in plot.rows}
    assert found == {
        ('T1', 'all 3D'): 4, ('T1', 'no 3D T1'): 2,
        ('T1 + FLAIR', 'all 3D'): 3, ('T1 + FLAIR', '3D T1, another only 2D'): 1, ('T1 + FLAIR', 'no 3D T1'): 2,
        ('T1 + FLAIR + T2', 'all 3D'): 0, ('T1 + FLAIR + T2', '3D T1, another only 2D'): 1,
        ('T1 + FLAIR + T2', 'no 3D T1'): 0,
        ('T1 + FLAIR + SWI', 'all 3D'): 0, ('T1 + FLAIR + SWI', '3D T1, another only 2D'): 1,
        ('T1 + FLAIR + SWI', 'no 3D T1'): 1,
        ('T1 + FLAIR + DWI', 'all 3D'): 1, ('T1 + FLAIR + DWI', '3D T1, another only 2D'): 1,
        ('T1 + FLAIR + DWI', 'no 3D T1'): 0,
        ('T1 + FLAIR + QSM', 'all 3D'): 0, ('T1 + FLAIR + QSM', '3D T1, another only 2D'): 1,
        ('T1 + FLAIR + QSM', 'no 3D T1'): 0,
        ('T1 + FLAIR + T1_POST', 'all 3D'): 0, ('T1 + FLAIR + T1_POST', '3D T1, another only 2D'): 1,
        ('T1 + FLAIR + T1_POST', 'no 3D T1'): 0}
    assert list(dict.fromkeys(r['combination'] for r in plot.rows)) == [
        'T1', 'T1 + FLAIR', 'T1 + FLAIR + T2', 'T1 + FLAIR + SWI', 'T1 + FLAIR + DWI', 'T1 + FLAIR + QSM',
        'T1 + FLAIR + T1_POST']
    assert plot.rows[0]['percent'] == round(100 * 4 / 7, 1)
    with_set = {key: sum(key in tables.visit_sets(v) for v in visits) for key, *_ in tables.SCAN_SETS}
    for key, *_ in tables.SCAN_SETS:
        assert sum(r['sessions'] for r in plot.rows if r['set'] == key and r['part'] != 'no 3D T1') == with_set[key]
    # 0.26.0: the owner's shorter lead (test_plot_requests has it word for word)
    assert 'an unknown acquisition type counts as 2D' in plot.subtitle
    assert '(DWI never does, so its bar needs only T1 and FLAIR in 3D)' in plot.subtitle
    # On a select folder, the bar of a set select can't count is not drawn, and the subtitle says why.
    skipped = {'t1_flair_qsm': 'select did not list QSM'}
    derived = tables.modality_combinations(visits, [], 'scope', chosen=True, skipped=skipped)
    assert 'T1 + FLAIR + QSM' not in {r['combination'] for r in derived.rows}
    assert 'T1 + FLAIR + QSM not counted: select did not list QSM' in derived.subtitle
    assert 'at least one chosen scan of each' in derived.subtitle
    assert tables.modality_combinations([], [], 'scope').skip == 'no session'
    assert tables.modality_combinations(visits[5:6], [], 'scope').skip == 'no session has a T1'


def test_protocols_and_scanners_fold_into_other_with_ties_by_name():
    families = {'T1': ['A', 'A', 'A', 'B', 'B', 'C', 'D', 'E', 'F', 'G']}
    plot = tables.protocols([visit('a', 0, families)], ['T1'], [], 'scope')
    assert [(r['family'], r['units'], r['percent']) for r in plot.rows] == [
        ('A', 3, 30.0), ('B', 2, 20.0), ('C', 1, 10.0), ('D', 1, 10.0), ('E', 1, 10.0), ('other', 2, 20.0)]
    scanners = ['GE 3 T'] * 3 + ['SIEMENS 3 T'] * 2 + ['A 1.5 T', 'B 1.5 T', 'C 1.5 T', 'D 1.5 T']
    plot = tables.scanners_by_year([visit(str(i), 0, {}, scanner=s) for i, s in enumerate(scanners)], [], 'scope')
    assert [(r['scanner'], r['sessions']) for r in plot.rows] == [
        ('GE 3 T', 3), ('SIEMENS 3 T', 2), ('A 1.5 T', 1), ('B 1.5 T', 1), ('other', 2)]
    assert 'past 4 scanners, the rest are other' in plot.subtitle


def test_scan_sets_count_the_visits_that_have_every_scan():
    """0.10.1, six sets since 0.12.0, seven since 0.15.0. a: 3D T1 and FLAIR once, SWI alone at another visit, a 3D T1
    alone 2,000 days after the first: 3D T1 twice (5-6 y), 3D T1 + FLAIR once. b: everything 2D: none. c: a T1_POST with
    FLAIR and SWI: none. d: a 3D T1 with no size (unknown), FLAIR and SWI, twice 800 days apart: 3D T1, + FLAIR and +
    SWI, 2 visits, 2-3 y. The sets that add a modality don't nest: d has + SWI and not + T2."""
    full = {'T1': ['x'], 'FLAIR': ['y'], 'SWI': ['s']}
    visits = [visit('a', 0, {'T1': ['x'], 'FLAIR': ['y']}), visit('a', 900, {'SWI': ['s']}),
              visit('a', 2000, {'T1': ['x']}), visit('b', 0, full, quality='2D'),
              visit('c', 0, {'T1_POST': ['x'], 'FLAIR': ['y'], 'SWI': ['s']}),
              visit('d', 0, full, quality='unknown', acq='3D'), visit('d', 800, full, quality='unknown', acq='3D')]
    assert tables.scan_set_days(visits) == {
        't1': {'a': [START, START + 2000], 'd': [START, START + 800]}, 't1_flair': {'a': [START],
                                                                                    'd': [START, START + 800]},
        't1_flair_t2': {}, 't1_flair_swi': {'d': [START, START + 800]}, 't1_flair_dwi': {}, 't1_flair_qsm': {},
        't1_flair_t1post': {}}
    plot = tables.scan_sets(visits, [], 'scope')
    assert [(r['set'], r['panel'], r['bin'], r['subjects']) for r in plot.rows if r['subjects']] == [
        ('3D T1', 'subjects', '', 2), ('3D T1', 'sessions each', '2', 2), ('3D T1', 'first to last', '2-3 y', 1),
        ('3D T1', 'first to last', '5-6 y', 1),
        ('3D T1 + FLAIR', 'subjects', '', 2), ('3D T1 + FLAIR', 'sessions each', '1', 1),
        ('3D T1 + FLAIR', 'sessions each', '2', 1), ('3D T1 + FLAIR', 'first to last', '1 session', 1),
        ('3D T1 + FLAIR', 'first to last', '2-3 y', 1),
        ('3D T1 + FLAIR + SWI', 'subjects', '', 1), ('3D T1 + FLAIR + SWI', 'sessions each', '2', 1),
        ('3D T1 + FLAIR + SWI', 'first to last', '2-3 y', 1)]
    assert len(plot.rows) == 7 * (1 + 10 + 12)
    # 0.24.1: no count of the subjects first ('4 subjects; a session has a set ...'), and a line per lettered part
    assert plot.subtitle.split('\n') == [
        'A session has a set when it has a 3D T1 and an acquisition, 2D or 3D, of each other modality of the set (a '
        'phase-only SWI is no SWI)', 'A: subjects with at least one such session',
        'B to O: one row per set: on the left (B, D, ..., N) its subjects by their sessions with the set, on the right '
        '(C, E, ..., O) from their first such session to the last · scope']
    assert plot.skip == '' and tables.scan_sets(visits[1:2], [], 'scope').skip == 'no session has a 3D T1'
    skipped = {'t1_flair_swi': 'select did not list SWI'}
    derived = tables.scan_sets(visits, [], 'scope', skipped=skipped)
    assert '3D T1 + FLAIR + SWI' not in {r['set'] for r in derived.rows}
    assert derived.subtitle.split('\n')[-1] == '3D T1 + FLAIR + SWI not counted: select did not list SWI · scope'
    one = tables.scan_sets(visits, [], '', skipped={key: 'select did not list FLAIR' for key, *_ in tables.SCAN_SETS
                                                    if key != 't1'})
    assert one.subtitle.split('\n')[1:4] == ['A: subjects with at least one such session',
                                             'B: its subjects by their sessions with it',
                                             'C: from their first such session to the last']
    every = {key: 'select did not list T1' for key, *_ in tables.SCAN_SETS}
    assert tables.scan_sets(visits, [], 'scope', skipped=every).skip == 'select did not list T1'


def test_gap_bins_and_the_fold_past_ten_years():
    rows = tables.gap_rows([30, 400, 401])  # 0.99, 13.14 and 13.17 months: bins to 18
    assert len(rows) == 18 and [(r['from_months'], r['gaps']) for r in rows if r['gaps']] == [(0, 1), (13, 2)]
    edge = tables.gap_rows([365, 366])  # 11.99 and 12.02 months: the second needs bins to 18
    assert len(edge) == 18 and (edge[11]['gaps'], edge[12]['gaps']) == (1, 1)
    assert len(tables.gap_rows([365])) == 12
    folded = tables.gap_rows([100, 4000, 5000])  # 131 and 164 months
    assert len(folded) == 121 and folded[-1] == {'kind': 'bin', 'from_months': 120, 'to_months': '', 'gaps': 2}
    assert tables.gap_rows([]) == []


def test_the_funnel_has_a_step_per_criterion_set_and_ends_with_qualify_now():
    fail = Counter({'no_qualifying_visit': 10, 'too_few_visits': 20, 'intervals': 30, 'span': 5})
    plot = tables.funnel(100, fail, 35, 40, 2, '9m to 15m', '2y', [])
    assert [(r['step'], r['subjects']) for r in plot.rows] == [
        ('subjects in scope', 100), ('with a qualifying session', 90), ('with 2+ qualifying sessions', 70),
        ('with each gap 9m to 15m', 40), ('spanning at least 2y', 35), ('qualify now', 35),
        ('up to, after review', 40)]
    plot = tables.funnel(100, Counter({'no_qualifying_visit': 10}), 90, 92, 1, '', '', [])
    assert [r['step'] for r in plot.rows] == ['subjects in scope', 'with a qualifying session', 'qualify now',
                                              'up to, after review']
    assert plot.rows[1]['subjects'] == plot.rows[2]['subjects'] == 90
    assert tables.funnel(0, Counter(), 0, 0, 1, '', '', []).skip == 'no subject in scope'
    # The master data (0.12.0) has nothing pending: no after-review row, and no words for it.
    plot = tables.funnel(100, fail, 35, None, 2, '9m to 15m', '2y', [])
    assert [r['step'] for r in plot.rows][-2:] == ['spanning at least 2y', 'qualify now']
    assert 'after review' not in plot.subtitle


def test_sensitivity_counts_match_a_brute_force_search():
    rng = random.Random(20261208)
    day_lists = [sorted(rng.sample(range(0, 2500), rng.randint(0, 6))) for _ in range(60)]
    lo, hi, n_min = 150, 600, 2
    now = sum(brute_force(d, n_min, lo, hi, 0)[0] is not None for d in day_lists)
    plot = tables.sensitivity(day_lists, n_min, lo, hi, None, None, now, [], '5m to 20m')
    lines = [r for r in plot.rows if r['kind'] == 'line']
    assert lines[0]['min_span_years'] == 0 and lines[1]['min_span_years'] == 0.25
    keys = [k for k in ('sessions_2', 'sessions_3', 'sessions_4') if k in lines[0]]
    zero = next(k for k, r in enumerate(lines) if not any(r[key] for key in keys))
    assert len(lines) == zero + 2  # one step past the first where every line is 0 (0.10.1)
    assert lines[-1]['min_span_years'] * 365.25 < max(d[-1] - d[0] for d in day_lists if d)
    for r in lines:
        assert r['min_span_days'] == chain.bound_days(r['min_span_years'] * 365.25, True)
        for n in (2, 3, 4):
            if f'sessions_{n}' in r:
                assert r[f'sessions_{n}'] == sum(brute_force(d, n, lo, hi, r['min_span_days'])[0] is not None
                                               for d in day_lists), (r, n)
    marker = plot.rows[-1]
    assert marker == {'kind': 'marker', 'min_span_years': 0.0, 'min_span_days': 0, 'sessions_2': now}
    assert lines[0]['sessions_2'] == now
    assert 'marker: no --min-span' in plot.subtitle
    assert tables.sensitivity([[1], []], 1, 0, None, None, None, 1, [], '').skip == \
        'no subject has two qualifying sessions'


def test_the_sensitivity_axis_ends_a_step_after_every_line_is_0():
    """0.10.1: one subject qualifies up to a 1-year span; another follows up 3,000 days with a gap no chain allows, so
    the steps used to run to 8.25 years. They now end at 1.5 years, one step past 1.25, where every line is 0; at the
    --min-span marker when it is later; and never past where they ended before."""
    days = [[0, 365], [0, 3000]]

    def ends(given, n_min=2, day_lists=days):
        plot = tables.sensitivity(day_lists, n_min, 0, 400, given, None, 0, [], 'at most 400 days')
        lines = [r for r in plot.rows if r['kind'] == 'line']
        assert all(r.get(f'sessions_{n_min + 1}', '') == '' for r in lines)  # one line: nobody has 3 sessions
        return [r[f'sessions_{n_min}'] for r in lines], lines[-1]['min_span_years'], plot.rows[-1]['min_span_years']

    assert ends(None) == ([1, 1, 1, 1, 1, 0, 0], 1.5, 0.0)
    three_years = chain.bound_days(3 * 365.25, True)
    assert ends(three_years)[1:] == (3.0, 3.0)  # the marker's step
    assert ends(chain.bound_days(18 * chain.UNIT_DAYS['m'], True))[1:] == (1.5, 1.5)
    assert ends(chain.bound_days(10 * 365.25, True))[1] == 8.25  # past the longest span: where it ended before
    assert ends(None, day_lists=[[0, 365]])[:2] == ([1, 1, 1, 1, 1], 1.0)  # never 0: to the longest span
    assert ends(None, n_min=3)[:2] == ([0, 0], 0.25)  # nobody at span 0: one step


def test_the_sensitivity_marker_and_its_label_stay_inside_the_figure():
    pytest.importorskip('matplotlib')
    from matplotlib.text import Annotation
    for given in (None, chain.bound_days(3 * 365.25, True)):
        plot = tables.sensitivity([[0, 365], [0, 3000]], 2, 0, 400, given, '3y', 0 if given else 1, [], '')
        fig = drawn(plot)
        ax = fig.axes[0]
        lines = [r for r in plot.rows if r['kind'] == 'line']
        assert ax.get_xlim() == (0, lines[-1]['min_span_years'])
        assert 0 <= plot.rows[-1]['min_span_years'] <= ax.get_xlim()[1]
        label = next(t for t in ax.texts if isinstance(t, Annotation))
        box = label.get_window_extent(fig.canvas.get_renderer())
        assert fig.bbox.x0 <= box.x0 and box.x1 <= fig.bbox.x1, (given, box)
        assert box.y0 >= ax.get_window_extent().y0, (given, box)  # clear of the x axis and its ticks


def test_small_and_near_total_shares_read_under_1_and_over_99_percent():
    """0.10.1: in figure labels a nonzero share that rounds to 0 is '<1%', and one short of all that rounds to 100
    is '>99%'; the tables keep their numbers."""
    assert [describe.share_text(*args) for args in ((0, 10), (1, 1232), (6, 1232), (7, 1232), (1231, 1232),
                                                    (5, 5), (1, 4), (1, 8), (3, 8), (1, 0))] == [
        '0%', '<1%', '<1%', '1%', '>99%', '100%', '25%', '12%', '38%', '0%']
    assert describe.share_text(1, 3000, 0.0) == '<1%' and describe.share_text(2999, 3000, 100.0) == '>99%'
    assert describe.share_text(1, 8, 12.5) == f'{12.5:.0f}%'  # a table's percent rounds as the labels did
    visits = [visit(f's{k}', 0, {'T1': ['MAIN']}) for k in range(1231)] + [
        visit('odd', 0, {'T1': ['RARE']}, quality='2D')]
    protocols = tables.protocols(visits, ['T1'], [], 'scope')
    assert [(r['family'], r['units'], r['percent']) for r in protocols.rows] == [('MAIN', 1231, 99.9),
                                                                                ('RARE', 1, 0.1)]
    quality = tables.quality(visits, ['T1'], [], 'scope')
    assert [(r['bin'], r['sessions'], r['percent']) for r in quality.rows if r['sessions']] == [
        ('3D <=1.0 mm', 1231, 99.9), ('2D', 1, 0.1)]
    days = [[0, 300]] + [[0, 30]] * 250  # 251 gaps, 1 inside 9m to 15m
    gaps = tables.qualifying_gaps(days, 273, 457, '9m to 15m', [])
    assert 'holding <1% of the gaps' in gaps.subtitle
    pytest.importorskip('matplotlib')
    for plot, labels in ((protocols, ['>99%', '<1%']), (quality, ['>99%']), (gaps, ['  window: <1% of the gaps'])):
        fig = drawn(plot)
        assert [t.get_text() for ax in fig.axes for t in ax.texts if '%' in t.get_text()] == labels, plot.name


# ---- the drawing --------------------------------------------------------------------------------------------------

def study():
    """A small study for the drawing tests: 40 subjects over 2015-2020."""
    rng = random.Random(5)
    visits = []
    for s in range(40):
        day = rng.randint(0, 900)
        for _ in range(rng.randint(1, 4)):
            mods = {m: [rng.choice(['A', 'B', 'C'])] for m in ('T1', 'FLAIR', 'DWI') if rng.random() < 0.8}
            visits.append(visit(f's{s}', day, mods, scanner=rng.choice(['GE 3 T', 'SIEMENS 1.5 T', 'X 3 T', 'Y 3 T',
                                                                       'Z 3 T']),
                                quality=rng.choice(describe.QUALITY_BINS)))
            day += rng.randint(150, 500)
    return visits


def with_days(lane, start):
    """A lane with the day numbers plots/'s calendar copy reads (0.17.0), from its years: start is the day of its
    first visit in scope, and each x is round(x * 365.25) days after it."""
    def day(x):
        return start + round(x * tables.YEAR_DAYS)

    found = dict(lane, follow_days=(day(lane.get('follow_from', 0)), day(lane['follow'])),
                 chain_days=tuple(map(day, lane['chain'])) if lane['chain'] else None,
                 after_days=tuple(map(day, lane['after'])) if lane['after'] else None)
    found['visits'] = [dict(v, day=day(v['x'])) for v in lane['visits']]
    return found


def lanes():
    rng = random.Random(9)
    found = []
    for row in range(1, 36):
        follow = round(rng.uniform(0, 5), 2)
        group = tables.GROUPS[row % len(tables.GROUPS)]
        chain_ = (0.0, round(follow * 0.8, 2)) if group == 'qualifies' else None
        after = (0.0, follow) if group in ('qualifies', 'after review') else None
        found.append(with_days(
            {'row': row, 'subject': f'P{row:03d}', 'group': group, 'follow': follow, 'chain': chain_, 'after': after,
             'visits': [{'x': 0.0, 'not_ready': False, 'cells': ['filled', 'review']},
                        {'x': follow, 'not_ready': row % 3 == 0, 'cells': ['none', 'filled']}]},
            START + 40 * row))
    return found


def measure_plots():
    """summarize --measure's plots (0.11.0; one per set and per span since 0.12.0), over a random study of
    test_measure's."""
    from mri_dicom_pipeline.summarize import measure
    from test_measure import matched, random_study
    visits, rows = random_study(13, subjects=60)
    m = measure.counts(matched(visits, rows))
    return tables.measure_plots(m, [], 'scope', measure.skip(m))


def all_plots():
    visits = study()
    found = tables.study_plots(visits, ['T1', 'FLAIR', 'DWI'], [], 'scope', every=True) + measure_plots()
    days = [sorted({v['day'] for v in visits if v['subject'] == f's{s}'}) for s in range(40)]
    found_lanes = lanes()
    found += [tables.overview(found_lanes, ['select: x', 'criteria: y']),
              tables.funnel(35, Counter({'no_qualifying_visit': 5, 'too_few_visits': 10}), 12, 15, 2, '', '', []),
              tables.sensitivity(days, 2, 0, None, 365, '1y', 20, [], ''),
              tables.qualifying_gaps(days, 273, 457, '9m to 15m', []),
              tables.timelines(found_lanes, ['T1', 'FLAIR'], ['select: x', 'criteria: y'], '')]
    master = tables.funnel(35, Counter({'no_qualifying_visit': 5}), 30, None, 1, '', '', [])  # nothing pending
    master.name = 'master_funnel'
    found.insert(len(found) - 1, master)
    return found


def drawn(plot):
    from mri_dicom_pipeline.plots import draw, style
    with style.context():
        return draw.DRAW[plot.kind](plot)


def bars(fig):
    from matplotlib.patches import Rectangle
    return [p for ax in fig.axes for p in ax.patches if isinstance(p, Rectangle) and p.get_gid() not in ('window',
                                                                                                         'marked')]


def test_the_table_is_what_is_drawn():
    pytest.importorskip('matplotlib')
    for plot in all_plots():
        if plot.kind == 'timelines':
            continue
        fig = drawn(plot)
        rows = plot.rows
        if plot.kind == 'stacked_bars':  # each part, all 3D first, then each bar in it
            assert [b.get_height() for b in bars(fig)] == [r['sessions'] for part in tables.COMBINATION_PARTS
                                                           for r in rows if r['part'] == part]
            assert sum(r['sessions'] for r in rows) > 0
        elif plot.kind == 'set_rows':  # the top bars, then each set's two panels
            sets = list(dict.fromkeys(r['set'] for r in rows))
            assert [b.get_height() for b in bars(fig)] == [r['subjects'] for r in rows if r['panel'] == 'subjects'] + [
                r['subjects'] for s in sets for panel in ('sessions each', 'first to last') for r in rows
                if r['set'] == s and r['panel'] == panel]
            assert len(fig.axes) == 1 + 2 * len(sets)
        elif plot.kind == 'quality':
            assert [round(b.get_width(), 6) for b in bars(fig)] == [r['percent'] for r in rows if r['percent']]
        elif plot.kind == 'protocols':
            assert [round(b.get_width(), 6) for b in bars(fig)] == [r['percent'] for r in rows]
        elif plot.kind == 'stacked_years':
            names = list(dict.fromkeys(r['scanner'] for r in rows))
            assert [b.get_height() for b in bars(fig)] == [r['sessions'] for n in names for r in rows
                                                           if r['scanner'] == n]
        elif plot.kind in ('two_panels', 'at_least'):  # 0.26.0: sessions_at_least, one column per row
            assert [b.get_height() for b in bars(fig)] == [r['subjects'] for r in rows]
        elif plot.kind == 'grouped_steps':  # each panel, then each set in it
            d = plot.data
            panels, sets = list(dict.fromkeys(r[d['panel']] for r in rows)), list(dict.fromkeys(r['set'] for r in rows))
            assert [b.get_height() for b in bars(fig)] == [r['subjects'] for p in panels for s in sets for r in rows
                                                           if r[d['panel']] == p and r['set'] == s]
            assert sum(r['subjects'] for r in rows) > 0
        elif plot.kind == 'gaps':
            assert [b.get_height() for b in bars(fig)] == [r['gaps'] for r in rows if r['kind'] == 'bin']
        elif plot.kind == 'funnel':
            after = rows[-1]['step'] == 'up to, after review'
            steps = rows[:-2] if after else rows[:-1]
            widths = [b.get_width() for b in bars(fig)]
            assert widths[:len(steps)] == [r['subjects'] for r in steps]
            assert widths[len(steps):] == ([rows[-1]['subjects'] - rows[-2]['subjects']] if after else [])
        elif plot.kind == 'sensitivity':
            lines = [r for r in rows if r['kind'] == 'line']
            drawn_lines = [line for line in fig.axes[0].get_lines() if len(line.get_xdata()) > 1]
            keys = [c for c in plot.columns if c.startswith('sessions_') and lines[0].get(c, '') != '']
            assert [list(line.get_ydata()) for line in drawn_lines] == [[r[k] for r in lines] for k in keys]
            assert list(drawn_lines[0].get_xdata()) == [r['min_span_years'] for r in lines]
        elif plot.kind == 'overview':
            from matplotlib.collections import LineCollection
            collections = [c for c in fig.axes[0].collections if isinstance(c, LineCollection)]
            follow, after, chain_ = ([s.tolist() for s in c.get_segments()] for c in collections)
            assert [s[1][0] for s in follow] == [max(r['follow_up_years'], 5 * 0.004) for r in rows]
            assert [[s[0][0], s[1][0]] for s in chain_] == [[r['chain_from_years'], r['chain_to_years']] for r in rows
                                                            if r['chain_from_years'] != '']
            assert [[s[0][0], s[1][0]] for s in after] == [[r['after_from_years'], r['after_to_years']] for r in rows
                                                           if r['after_from_years'] != '']
        else:
            pytest.fail(f'no check for {plot.kind}')


def test_the_timelines_take_30_lanes_a_page_in_subjects_csv_order(tmp_path):
    """0.12.0: every subject in scope has a lane: with criteria grouped by result (the overview's groups), each group
    in subjects.csv order; without criteria in subjects.csv order."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import style, timelines
    plot = next(p for p in all_plots() if p.kind == 'timelines')
    order = [lane['row'] for lane in plot.data['lanes']]
    groups = [lane['group'] for lane in plot.data['lanes']]
    assert len(order) == 35 and order == sorted(order, key=lambda r: (tables.GROUPS.index(groups[order.index(r)]), r))
    assert (plot.data['now'], plot.data['after'], plot.data['rest']) == (5, 6, 24)
    plain = tables.timelines(lanes(), ['T1', 'FLAIR'], ['included: x'], '', 'master', False)
    assert [lane['row'] for lane in plain.data['lanes']] == list(range(1, 36))
    assert timelines.page_count(plot) == 2
    plot.data['lanes'] = plot.data['lanes'] * 2 + plot.data['lanes'][:7]  # 77 lanes: pages of 30, 30 and 17
    assert timelines.page_count(plot) == 3
    with style.context():
        texts = style.figure_text(timelines.page(plot, 2))
    assert [t for t in texts if t.startswith('row ')] == [f"row {lane['row']}" for lane in plot.data['lanes'][60:]]
    assert 'Subject timelines: page 3 of 3' in texts


def test_a_short_timeline_page_is_only_as_tall_as_its_lanes(tmp_path):
    """0.10.1: 77 lanes give pages of 30, 30 and 17 lanes; the last is shorter, with the same width, lane height,
    header, legends and x axis as a full page. A single page of fewer than 30 lanes is short, timelines_p1.png too."""
    pytest.importorskip('matplotlib')
    from matplotlib.text import Text
    from mri_dicom_pipeline.plots import style, timelines
    plot = next(p for p in all_plots() if p.kind == 'timelines')
    plot.data['lanes'] = plot.data['lanes'][:11]
    single = len(plot.data['lanes'])

    def layout(fig):
        """Inches: (width, height, lane height, axis top from the page's top, axis bottom, each text's top)."""
        height = fig.get_figheight()
        box = fig.axes[0].get_position()
        low, high = fig.axes[0].get_ylim()
        tops = [round((1 - t.get_position()[1]) * height, 6) for t in fig.texts if isinstance(t, Text)]
        return (fig.get_figwidth(), height, round((box.y1 - box.y0) * height / (high - low), 6),
                round((1 - box.y1) * height, 6), round(box.y0 * height, 6), tops)

    with style.context():
        one = layout(timelines.page(plot, 0))
        plot.data['lanes'] = plot.data['lanes'] * 7  # 77 lanes
        full, last = layout(timelines.page(plot, 1)), layout(timelines.page(plot, 2))
    assert full[:2] == (10, 11)
    assert last[0] == one[0] == 10 and last[1] < 11 and one[1] < last[1]
    assert last[2:5] == full[2:5] and one[2:5] == full[2:5]  # lane height, axis top and bottom
    assert last[5][:-1] == full[5][:-1] == one[5][:-1]  # the title, subtitle and legends; the note sits at the foot
    assert abs(last[1] - 0.77 - last[3] - last[2] * 17.2) < 1e-4  # 17 lanes and the margins of 30
    plot.data['lanes'] = plot.data['lanes'][:single]
    folder = tmp_path / 'plots'
    folder.mkdir()
    with style.context():
        assert timelines.write(plot, folder) == 1
    from test_summarize import png_chunks
    ihdr = png_chunks(folder / 'timelines_p1.png')[0][1]
    assert int.from_bytes(ihdr[:4], 'big') == 1500 and abs(int.from_bytes(ihdr[4:8], 'big') - one[1] * 150) < 1


LONG_ID = 'SITE-A_PROJECT-XYZ_0001-BASELN'  # 30 characters, as the IDs SAFE_ID allows


def lane_boxes(fig, labels):
    """In pixels: the axes, each lane label's box (by its text) and the left edge of the leftmost timeline cell."""
    from matplotlib.collections import PatchCollection
    fig.canvas.draw()
    renderer, ax = fig.canvas.get_renderer(), fig.axes[0]
    boxes = {t.get_text(): t.get_window_extent(renderer) for t in ax.texts if t.get_text() in labels}
    cells = min(path.get_extents(c.get_transform()).x0 for c in ax.collections if isinstance(c, PatchCollection)
                for path in c.get_paths())
    return ax.get_window_extent(renderer), boxes, cells


def page_words(fig):
    """A timeline page's own texts, the figure's (title, subtitle, legends, note) and the lanes' labels, each with its
    whitespace joined: not the axis's ticks and label."""
    fig.canvas.draw()
    return [' '.join(t.get_text().split()) for t in [*fig.texts, *fig.axes[0].texts] if t.get_text()]


def test_the_data_copy_of_the_timelines_is_labelled_with_subject_ids(tmp_path):
    """0.12.1: the copy with IDs labels each lane with its subject ID. 0.17.0: it is plots/'s copy, on calendar years,
    and its note names plots/deidentified/timelines.pdf as the copy to share. With short IDs its pages are
    plots/deidentified/'s but for the labels, the note, the subtitle's words for x ("x is the session's date") and the x
    axis, labelled "year": the same size, the axes in the same place, every other text the same. A 30-character ID is
    drawn whole and inside the page: the left margin grows to fit it, the same on the full page of 30 lanes and on the
    short last page of 5, so the lanes line up; no label overlaps a cell, and no text another."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import style, timelines
    plot = next(p for p in all_plots() if p.kind == 'timelines')  # 35 lanes: a page of 30, then one of 5
    lanes_ = plot.data['lanes']
    rows = [f"row {lane['row']}" for lane in lanes_]
    notes = ('"row N" is the subject\'s row in subjects.csv',
             'Lanes are labelled by subject ID; plots/deidentified/timelines.pdf is the copy to share')
    x_words = ("x is years since the subject's first session", "x is the session's date")
    with style.context():
        for k, (first, last) in enumerate(((0, 30), (30, 35))):
            plain, copy = timelines.page(plot, k), timelines.page(plot, k, ids=True)
            ids = [lane['subject'] for lane in lanes_[first:last]]
            plain_texts, copy_texts = page_words(plain), page_words(copy)
            assert [t for t in copy_texts if t in ids] == ids and not [t for t in copy_texts if t.startswith('row ')]
            assert notes[1] in copy_texts and notes[0] not in copy_texts and notes[0] in plain_texts
            assert [t for t in copy_texts if t not in ids and t != notes[1]] == [
                t.replace(*x_words) for t in plain_texts if t not in rows and t != notes[0]]
            assert x_words[1] in ' '.join(copy_texts) and x_words[0] in ' '.join(plain_texts)
            assert (plain.axes[0].get_xlabel(), copy.axes[0].get_xlabel()) == (
                "years since the subject's first session", 'year')
            assert tuple(copy.get_size_inches()) == tuple(plain.get_size_inches())
            assert copy.axes[0].get_position().bounds == plain.axes[0].get_position().bounds
            assert copy.axes[0].get_position().x0 == timelines.LEFT
        lanes_[6]['subject'] = LONG_ID
        assert len(LONG_ID) == 30
        every = [lane['subject'] for lane in lanes_]
        pages = [timelines.page(plot, k, ids=True) for k in (0, 1)]
        assert pages[0].get_figheight() == 11 and pages[1].get_figheight() < 11 / 2
        lefts = {fig.axes[0].get_position().x0 for fig in pages}
        assert len(lefts) == 1 and lefts.pop() > timelines.LEFT + 0.05
        for k, fig in enumerate(pages):
            axes, boxes, cells = lane_boxes(fig, every)
            assert sorted(boxes) == sorted(every[k * 30:(k + 1) * 30])
            assert all(box.x1 < axes.x0 < cells for box in boxes.values())
            assert_texts_clear(fig, f'data copy, page {k + 1}')
        _, boxes, _ = lane_boxes(pages[0], [LONG_ID])
        assert abs(boxes[LONG_ID].x0 - timelines.LABEL_PAD * 1500) < 1.5  # whole, from the title's left edge
        assert timelines.write(plot, tmp_path, ids=True) == 2
    assert sorted(p.name for p in tmp_path.iterdir()) == ['timelines.pdf', 'timelines_p1.png']


def test_a_long_subject_id_widens_the_measure_timelines_left_margin():
    """0.12.1: the measure timeline's rows are labelled with subject IDs. A 30-character ID is drawn whole, inside the
    page and left of the rows, and both pages of 151 subjects get the same left margin; the right margin (each row's
    other sets, the groups' brackets and names) keeps its place on the page, and no text overlaps another."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import measure_timeline, style
    from mri_dicom_pipeline.summarize import measure
    from test_measure import matched, random_study
    visits, rows = random_study(15, subjects=151)
    data = measure.timeline(matched(visits, rows))

    def right_margin(fig):
        """The pixel x of each text and bracket right of the rows: the other sets, the groups' brackets and names."""
        fig.canvas.draw()
        ax = fig.axes[0]
        return [t.get_window_extent().x0 for t in ax.texts] + [
            ax.transAxes.transform((line.get_xdata()[0], 0))[0] for line in ax.lines
            if len(line.get_xdata()) == 2 and 1 < line.get_xdata()[0] < 1.5]

    def same_place(a, b):
        return len(a) == len(b) > 10 and all(abs(x - y) < 0.01 for x, y in zip(a, b))

    with style.context():
        short = measure_timeline.page(data, 0)
        assert short.axes[0].get_position().x0 == measure_timeline.LEFT
        data['lanes'][3]['subject'] = LONG_ID
        pages = [measure_timeline.page(data, k) for k in (0, 1)]
        lefts = {fig.axes[0].get_position().x0 for fig in pages}
        assert len(lefts) == 1 and lefts.pop() > measure_timeline.LEFT + 0.05
        assert same_place(right_margin(pages[0]), right_margin(short))
        ax = pages[0].axes[0]
        label = next(t for t in ax.get_yticklabels() if t.get_text() == LONG_ID)
        box, axes = label.get_window_extent(), ax.get_window_extent()
        assert pages[0].bbox.x0 <= box.x0 and box.x1 < axes.x0
        assert abs(box.x0 - measure_timeline.LABEL_PAD * 1500) < 1.5
        assert_texts_clear(pages[0], 'measure timeline, a long ID')


def test_two_runs_write_the_same_bytes_and_the_pdf_has_no_creation_date(tmp_path):
    pytest.importorskip('matplotlib')
    for k in (1, 2):
        folder = tmp_path / str(k)
        folder.mkdir()
        plots.write(folder, all_plots(), 'draw')
    first = {p.relative_to(tmp_path / '1').as_posix(): p.read_bytes() for p in (tmp_path / '1').rglob('*')
             if p.is_file()}
    second = {p.relative_to(tmp_path / '2').as_posix(): p.read_bytes() for p in (tmp_path / '2').rglob('*')
              if p.is_file()}
    assert first == second
    for name in ('plots/timelines.pdf', 'plots/deidentified/timelines.pdf'):
        assert b'/CreationDate' not in first[name], name
    # 0.17.0: every PNG in plots/ and again in plots/deidentified/ (22 each since 0.15.0, 23 since 0.26.0 with
    # sessions_at_least); every plot but the timelines copied byte for byte, and the timelines drawn twice, the copy
    # with IDs on calendar years.
    pngs = sorted(name.rsplit('/', 1)[1] for name in first if name.startswith('plots/') and name.endswith('.png')
                  and name.count('/') == 1)
    assert len(pngs) == 23 and sorted(name for name in first if name.startswith('plots/deidentified/')) == sorted(
        f'plots/deidentified/{name}' for name in pngs + ['timelines.pdf'])
    for name in pngs:
        same = first[f'plots/{name}'] == first[f'plots/deidentified/{name}']
        assert same != name.startswith('timelines'), name
    assert first['plots/timelines.pdf'] != first['plots/deidentified/timelines.pdf']
    # ids=False (--no-data): plots/ without the timelines; plots/deidentified/ the same bytes.
    folder = tmp_path / '3'
    folder.mkdir()
    plots.write(folder, all_plots(), 'draw', ids=False)
    third = {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob('*') if p.is_file()}
    assert {name for name in third if name.startswith(('tables/', 'plots/deidentified/'))} == {
        name for name in first if name.startswith(('tables/', 'plots/deidentified/'))}
    assert {name: data for name, data in third.items() if name.startswith('plots/deidentified/')} == {
        name: data for name, data in first.items() if name.startswith('plots/deidentified/')}
    assert sorted(name for name in third if name.count('/') == 1 and name.startswith('plots/')) == sorted(
        f'plots/{name}' for name in pngs if not name.startswith('timelines'))


SEVEN_SETS = ['3D T1', '3D T1 + FLAIR', '3D T1 + FLAIR + T2', '3D T1 + FLAIR + SWI', '3D T1 + FLAIR + DWI',
              '3D T1 + FLAIR + QSM', '3D T1 + FLAIR + T1_POST']
FUNNEL_BINS = ['all subjects', '1+ sessions w/ scan set', '2+ sessions w/ scan set', '3+ sessions w/ scan set',
               '4+ sessions w/ scan set', '5+ sessions w/ scan set']


def test_measure_plots_draw_exactly_their_tables():
    """0.11.0, split in 0.12.0: one measure_pairs figure per set, in its colour, and one measure_spans figure per
    minimum span, with a bar for each set in every step. Each panel's tick labels are its bins (joined back from
    their lines), each bar's label is its height, each set has its colour, and the main window is marked in
    bold and labelled 'main' (0.13.1: the main window only)."""
    pytest.importorskip('matplotlib')
    from matplotlib.colors import to_hex
    from mri_dicom_pipeline.plots import style
    found = measure_plots()
    assert [p.name for p in found] == [f'measure_pairs_{key}' for key, *_ in tables.SCAN_SETS] + [
        'measure_spans_3y', 'measure_spans_5y'] and not found[0].skip
    pairs = found[1]
    assert [r['bin'] for r in pairs.rows if r['panel'] == 'funnel'] == FUNNEL_BINS  # 0.13.0: visits only
    for plot in found:
        d = plot.data
        fig = drawn(plot)
        panels = list(dict.fromkeys(r[d['panel']] for r in plot.rows))
        sets = list(dict.fromkeys(r['set'] for r in plot.rows))
        assert sets == (SEVEN_SETS if plot.name.startswith('measure_spans') else [SEVEN_SETS[found.index(plot)]])
        assert len(fig.axes) == len(panels) == (1 if plot.name.startswith('measure_spans') else 3)
        for ax, panel in zip(fig.axes, panels):
            here = [r for r in plot.rows if r[d['panel']] == panel]
            bins = list(dict.fromkeys(r[d['bin']] for r in here))
            assert [t.get_text().replace('\n', ' ') for t in ax.get_xticklabels()] == bins
            drawn_bars = [b for b in bars(fig) if b.axes is ax]
            assert [str(int(b.get_height())) for b in drawn_bars] == [t.get_text() for t in ax.texts
                                                                       if t.get_text() != 'main'
                                                                       and t.get_gid() != 'letter']
            assert [to_hex(b.get_facecolor()) for b in drawn_bars] == [style.SET_COLORS[s] for s in sets
                                                                       for _ in bins]
            marked = d['marked'].get(panel, [])
            assert [t.get_text() for t in ax.get_xticklabels() if t.get_fontweight() == 'bold'] == marked
            assert sum(t.get_text() == 'main' for t in ax.texts) == len(marked)
    assert pairs.data['marked'] == {'windows': ['90 d']}
    assert not [t for t in style.figure_text(drawn(pairs)) if t == 'given']
    texts = style.figure_text(drawn(pairs))
    assert pairs.title in texts and 'Scans at both sessions:' in texts
    assert found[-1].title == 'score: two MRI sessions at least 5 years apart and a test near the later'
    assert found[0].title == 'score and 3D T1: two MRI sessions and a test near the later'


def made_up_counts(seed, low, high, **given):
    """summarize.measure.counts' shape with made-up numbers, every bar from low to high: for drawing at a scale no
    synthetic study reaches."""
    from mri_dicom_pipeline.summarize import measure
    from test_measure import options
    s = measure.settings(options(column='score', **given))
    rng = random.Random(seed)

    def n():
        return rng.randint(low, high)

    sets = [{'key': key, 'name': tables.MEASURE_SET_NAMES[key], 'subjects': high,
             **{f'visits_{k}plus': n() for k in range(1, 6)}, 'windows': {w: n() for w in s['sensitivity']},
             'spans': dict(zip(describe.SPAN_STEPS, sorted((n() for _ in describe.SPAN_STEPS), reverse=True))),
             'min_spans': [{'years': y, 'days': d, 'pair': n(), 'windows': {w: n() for w in s['widest']}}
                           for y, d in zip(s['min_years'], s['min_days'])]} for key in s['sets']]
    return {'settings': s, 'subjects': high, 'with_test': high, 'two_visits': True, 'sets': sets}


def drawn_texts(fig):
    """(text, window extent) of every text drawn: the figure's texts, and in each axes its title, labels,
    annotations and the tick labels inside its view."""
    from matplotlib.text import Text
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    found = [t for t in fig.texts if isinstance(t, Text)]
    for ax in fig.axes:
        found += [ax.title, ax._left_title, ax._right_title, ax.xaxis.label, ax.yaxis.label, *ax.texts]
        for axis, (low, high) in ((ax.xaxis, ax.get_xlim()), (ax.yaxis, ax.get_ylim())):
            found += [label for loc, label in zip(axis.get_ticklocs(), axis.get_ticklabels())
                      if min(low, high) - 1e-9 <= loc <= max(low, high) + 1e-9]
    return [(t.get_text(), t.get_window_extent(renderer)) for t in found if t.get_visible() and t.get_text().strip()]


def assert_texts_clear(fig, where):
    """No drawn text of a figure overlaps another, and none leaves the figure."""
    boxes = drawn_texts(fig)
    inside = fig.bbox
    outside = [text for text, b in boxes if b.x0 < inside.x0 - 0.5 or b.y0 < inside.y0 - 0.5
               or b.x1 > inside.x1 + 0.5 or b.y1 > inside.y1 + 0.5]
    assert not outside, (where, outside)
    overlaps = [(a, b) for k, (a, box) in enumerate(boxes) for b, other in boxes[k + 1:]
                if min(box.x1, other.x1) - max(box.x0, other.x0) > 0.5
                and min(box.y1, other.y1) - max(box.y0, other.y0) > 0.5]
    assert not overlaps, (where, overlaps[:5])


def test_measure_plot_texts_never_overlap():
    """0.11.0, every split figure since 0.12.0: drawn three ways: every bar a 3-digit number under the default
    settings, all seven sets (0.15.0; six before); every bar a 4-digit number with as many windows and minimum spans as
    the options take, all seven sets; and a small study. Each drawn text keeps clear of all the others and of the
    figure's edges. Counts that can't stand side by side are turned upright, every one of the figure; the small study's
    stay level."""
    pytest.importorskip('matplotlib')
    from matplotlib.text import Annotation
    cases = {'default, 3 digits': made_up_counts(1, 100, 999),
             'widest, 4 digits': made_up_counts(2, 1000, 9999, windows='45,90,180,400', min_years='1,3,5,10'),
             'small': made_up_counts(3, 1, 99)}
    for case, m in cases.items():
        found = tables.measure_plots(m, [], '9999 visits of 9999 subjects, every converted visit', '')
        assert len(found) == 7 + len(m['settings']['min_years'])
        for plot in found:
            fig = drawn(plot)
            assert_texts_clear(fig, (case, plot.name))
            counts = [t for ax in fig.axes for t in ax.texts if isinstance(t, Annotation) and t.get_gid() != 'letter']
            assert len(counts) == len(plot.rows)
            upright = {t.get_rotation() for t in counts}
            if case == 'small':
                assert upright == {0.0}, (case, plot.name)
            elif plot.name.startswith('measure_spans'):  # seven sets side by side: no room for level 3-digit counts
                assert upright == {90.0}, (case, plot.name)
            else:
                assert len(upright) == 1, (case, plot.name)
            for ax in fig.axes:  # every count label inside its axes
                box = ax.get_window_extent()
                assert all(t.get_window_extent().y1 <= box.y1 + 0.5 for t in ax.texts if isinstance(t, Annotation)
                           and t.get_gid() != 'letter')


def real_scale_study(seed=12, subjects=130):
    """A synthetic study at the real study's scale: 130 subjects with 1 to 15 visits over 16 years (about 1,000
    visits), each modality's acquisitions 3D, 2D or of unknown type, so every set, bar and bin fills."""
    rng = random.Random(seed)
    visits = []
    for k in range(subjects):
        day = rng.randint(0, 1500)
        for _ in range(rng.randint(1, 15)):
            found = {}
            for m, p in (('T1', 0.97), ('FLAIR', 0.9), ('T2', 0.6), ('SWI', 0.55), ('DWI', 0.7), ('QSM', 0.2),
                         ('T1_POST', 0.3)):
                if rng.random() < p:
                    found[m] = rng.choices(['3D', '2D', ''], [6, 3, 1], k=rng.randint(1, 2))
            visits.append(dict(record(f's{k:03d}', day, **found),
                               scanner=rng.choice(['GE 3 T', 'SIEMENS 3 T', 'GE 1.5 T', 'PHILIPS 3 T'])))
            day += rng.randint(30, 700)
    return visits


def quality_study(seed=21):
    """real_scale_study's visits with a size bin drawn for each 3D acquisition, so every quality bin fills (0.14.0)."""
    rng = random.Random(seed)
    sizes = {'3D': ['3D <=1.0 mm', '3D <=1.3 mm', '3D <=1.5 mm', '3D coarser'], '2D': ['2D'], '': ['unknown']}
    visits = real_scale_study()
    for v in visits:
        for found in v['modalities'].values():
            for u in found:
                u['quality'] = rng.choice(sizes[u['acq']])
    return visits


def contrast_ratio(a, b):
    """WCAG contrast of two hex colours."""
    def luminance(color):
        c = [int(color[k:k + 2], 16) / 255 for k in (1, 3, 5)]
        c = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_the_scan_quality_plot_shows_the_six_bins_at_the_real_scale():
    """0.14.0: scan_quality at the real study's scale (about 1,000 visits) with every bin filled. A segment per
    nonzero row, in QUALITY_BINS order and in its bin's colour: the blue ramp from dark to light for the four 3D bins,
    3D <=1.5 mm in step 350 between <=1.3 (450) and coarser (250). The legend names the six bins in order, each beside
    a key of its colour. Each share label wears its bin's text colour: ink on the new bin, at 6:1 or more; no text
    overlaps another or leaves the figure."""
    pytest.importorskip('matplotlib')
    from matplotlib.colors import to_hex
    from matplotlib.patches import Rectangle
    from mri_dicom_pipeline.plots import style
    assert [style.QUALITY_COLORS[b] for b in describe.QUALITY_BINS] == [
        '#0f4a96', '#257de0', '#519ced', '#84b9f3', '#c9c9c9', '#ececec']
    assert style.QUALITY_TEXT['3D <=1.5 mm'] == style.INK
    assert contrast_ratio(style.QUALITY_TEXT['3D <=1.5 mm'], style.QUALITY_COLORS['3D <=1.5 mm']) >= 6
    assert all(contrast_ratio(style.QUALITY_TEXT[b], style.QUALITY_COLORS[b]) >= 4 for b in describe.QUALITY_BINS)
    visits = quality_study()
    assert 800 < len(visits) < 1300
    plot = tables.quality(visits, ['T1', 'T2', 'FLAIR', 'DWI', 'SWI', 'QSM'], ['included: All data'], 'scope')
    assert [r['bin'] for r in plot.rows] == list(describe.QUALITY_BINS) * 6
    assert all(r['sessions'] >= 10 for r in plot.rows if r['modality'] == 'T1')  # every bin of T1 filled
    fig = drawn(plot)
    shown = [r for r in plot.rows if r['percent']]
    segments = bars(fig)
    assert [round(b.get_width(), 6) for b in segments] == [r['percent'] for r in shown]
    assert [to_hex(b.get_facecolor()) for b in segments] == [style.QUALITY_COLORS[r['bin']] for r in shown]
    assert [t.get_text() for t in fig.texts if t.get_text() in describe.QUALITY_BINS] == list(describe.QUALITY_BINS)
    keys = [to_hex(p.get_facecolor()) for p in fig.patches if isinstance(p, Rectangle)]
    assert keys == [style.QUALITY_COLORS[b] for b in describe.QUALITY_BINS]
    labelled = [r for r in shown if r['percent'] >= 7]
    labels = [t for ax in fig.axes for t in ax.texts if t.get_text().endswith('%')]
    assert [to_hex(t.get_color()) for t in labels] == [style.QUALITY_TEXT[r['bin']] for r in labelled]
    assert sum(r['bin'] == '3D <=1.5 mm' for r in labelled) >= 3
    assert_texts_clear(fig, plot.name)


def test_changed_plot_texts_never_overlap():
    """0.12.0: every figure the owner's notes changed, drawn at the real study's scale (130 subjects, about 1,000
    visits, 3-digit counts) and with every bin filled: modality_combinations, scan_sets, visits_follow_up and the
    gaps on their years axis, for the study and the chain visits; and the measure timeline with its row labels. No
    drawn text overlaps another or leaves the figure."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import measure_timeline, style
    from mri_dicom_pipeline.summarize import measure
    from test_measure import matched, random_study
    visits = real_scale_study()
    assert 800 < len(visits) < 1300
    names = ['T1', 'T2', 'FLAIR', 'DWI', 'SWI', 'QSM']
    found = tables.study_plots(visits, names, ['included: All data'], 'scope') + tables.chain_plots(
        visits, names, ['included: All data', 'criteria: x'], 'scope', '')
    changed = [p for p in found if p.kind in ('stacked_bars', 'set_rows', 'two_panels', 'gaps')]
    assert sorted(p.name for p in changed) == ['chain_modality_combinations', 'gaps', 'modality_combinations',
                                               'scan_sets', 'sessions_follow_up']
    days = [sorted({v['day'] for v in visits if v['subject'] == s}) for s in sorted({v['subject'] for v in visits})]
    changed.append(tables.qualifying_gaps(days, 273, 457, '9m to 15m', []))
    for plot in changed:
        assert not plot.skip, plot.name
        assert max(r.get('subjects', r.get('sessions', r.get('gaps', 0))) or 0 for r in plot.rows) >= 10, plot.name
        assert_texts_clear(drawn(plot), plot.name)
    study, rows = random_study(15, subjects=150)
    data = measure.timeline(matched(study, rows))
    # 0.15.0: a row can name five other sets, "+T2 +SWI +DWI +QSM +T1_POST": the axes' right edge moves left for it.
    assert ['T2', 'SWI', 'DWI', 'QSM', 'T1_POST'] in [lane['extras'] for lane in data['lanes']]
    assert measure_timeline.label_right(data['lanes']) < measure_timeline.RIGHT
    with style.context():
        fig = measure_timeline.page(data, 0)
        assert_texts_clear(fig, 'measure timeline')
        # The rows' labels of extra sets stay left of the groups' brackets (lines, which drawn_texts doesn't see).
        renderer, ax = fig.canvas.get_renderer(), fig.axes[0]
        ends = [t.get_window_extent(renderer).x1 for t in ax.texts if t.get_text().startswith('+')]
        brackets = [ax.transAxes.transform((line.get_xdata()[0], 0))[0] for line in ax.lines
                    if len(line.get_xdata()) and 1 < line.get_xdata()[0] < 1.5]
        assert ends and brackets and max(ends) + 10 < min(brackets)


def test_the_measure_timeline_pages_at_150_rows(tmp_path):
    """0.11.0: 151 subjects give a page of 150 rows and a page of 1, shorter, as wide and with the same row height.
    Every mark drawn is counted back to the lanes; one PNG per page and one PDF of both, with no creation date."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import measure_timeline, style
    from mri_dicom_pipeline.summarize import measure
    from test_measure import matched, random_study
    from test_summarize import png_chunks
    visits, rows = random_study(14, subjects=151)
    data = measure.timeline(matched(visits, rows))
    assert [measure_timeline.page_count(n) for n in (1, 150, 151, 300, 301)] == [1, 1, 2, 2, 3]
    with style.context():
        pages = [measure_timeline.page(data, k) for k in (0, 1)]
    keys = ['other', *data['sets'], 'test', 'paired']
    for k, fig in enumerate(pages):
        lanes = data['lanes'][k * 150:(k + 1) * 150]
        ax = fig.axes[0]
        assert [t.get_text() for t in ax.get_yticklabels()] == [lane['subject'] for lane in lanes]  # 0.12.1
        assert 'Rows are labelled by subject ID, in the order of measure_subjects.csv' in [t.get_text()
                                                                                           for t in fig.texts]
        counted = {line.get_label(): len(line.get_xdata()) for line in ax.lines if line.get_label() in keys}
        expected = {key: sum(icon == key for lane in lanes for _, icon in lane['visits']) for key in keys}
        expected['test'] = sum(not p for lane in lanes for _, p in lane['tests'])
        expected['paired'] = sum(p for lane in lanes for _, p in lane['tests'])
        assert counted == expected
        from matplotlib.collections import LineCollection
        segments = sum(len(c.get_segments()) for c in ax.collections if isinstance(c, LineCollection))
        assert segments == sum(lane['pair'] is not None for lane in lanes) == expected['paired']
    (w0, h0), (w1, h1) = (fig.get_size_inches() for fig in pages)
    assert w0 == w1 == 10 and 24 < h0 < 26 and h1 < h0 / 3

    def row_height(fig):
        box, (low, high) = fig.axes[0].get_position(), fig.axes[0].get_ylim()
        return round((box.y1 - box.y0) * fig.get_figheight() / (high - low), 6)

    assert row_height(pages[0]) == row_height(pages[1]) == 0.15
    with style.context():
        assert measure_timeline.write(data, tmp_path) == 2
    assert sorted(p.name for p in tmp_path.iterdir()) == ['measure_timeline.pdf', 'measure_timeline_p1.png',
                                                          'measure_timeline_p2.png']
    pdf = (tmp_path / 'measure_timeline.pdf').read_bytes()
    assert b'/CreationDate' not in pdf and pdf.count(b'/Type /Page\n') + pdf.count(b'/Type /Page ') == 2
    assert int.from_bytes(png_chunks(tmp_path / 'measure_timeline_p1.png')[0][1][:4], 'big') == 1500


def test_the_summary_line_names_skipped_plots_once_per_reason():
    found = tables.chain_plots([], ['T1'], [], 'scope', 'no subject qualifies now', True)
    assert plots.summary_line(found, 'draw') == "Plots: none drawn, their tables are in tables/; skipped: the " \
                                                "chains' scans (no subject qualifies now)"
    assert plots.summary_line(found, 'no_plots', ['FLAIR not plotted']) == \
        'Plots: not drawn (--no-plots); their tables are in tables/; FLAIR not plotted'
    assert plots.summary_line(found, 'missing') == plots.SKIPPED == 'plots skipped: install mri-dicom-pipeline[plots]'
    assert plots.summary_line(found, 'dry_run') == 'Plots: not drawn (dry run)'
    # 0.17.0: the files in plots/ (subject IDs and visit dates, with the timelines' PDFs and pages) and in
    # plots/deidentified/, the copy to share; 0.16.1 said 'Plots: 2 written in plots/ (timelines: 1 PDF, 2 pages), with
    # their tables in tables/'.
    timeline = tables.timelines(lanes(), ['T1'], [], '')
    held = 'subject IDs and session dates; timelines:'
    assert plots.summary_line([timeline], 'draw') == \
        f'Plots: 2 written in plots/ ({held} 1 PDF, 2 pages), 2 in plots/deidentified/ to share, with their tables ' \
        'in tables/'
    # 0.13.0: the scan sets' timelines, counted as PDFs and pages; those skipped for one reason are named together.
    set_lanes = [dict(lane, set_visits=1, set_span=0.0) for lane in lanes()[:3]]
    sets = [tables.set_timeline(key, set_lanes if key == 't1' else [], [], 'derivative', 5,
                                '' if key in ('t1', 't1_flair') else tables.SET_TIMELINE_UNLISTED)
            for key, *_ in tables.SCAN_SETS]
    assert plots.summary_line([timeline] + sets, 'draw') == \
        f'Plots: 4 written in plots/ ({held} 2 PDFs, 3 pages), 4 in plots/deidentified/ to share, with their tables ' \
        'in tables/; skipped: 3D T1 + FLAIR timeline (no subject has a session with the set); 3D T1 + FLAIR + T2, ' \
        '3D T1 + FLAIR + SWI, 3D T1 + FLAIR + DWI, 3D T1 + FLAIR + QSM and 3D T1 + FLAIR + T1_POST timelines (select ' \
        'did not list every modality of the set)'
    for plot in sets:
        plot.skip = tables.SET_TIMELINE_UNLISTED
    assert plots.summary_line([timeline] + sets, 'draw') == \
        f"Plots: 2 written in plots/ ({held} 1 PDF, 2 pages), 2 in plots/deidentified/ to share, with their tables " \
        "in tables/; skipped: the scan sets' timelines (select did not list every modality of the set)"
    # 0.15.0: the seven-modality timeline, right after timelines.pdf: one more PDF, with its pages; skipped, it is
    # named alone, by its label, before the sets' timelines.
    modalities = tables.modality_timeline(lanes()[:3], [], 'derivative', 5, timeline)
    assert plots.summary_line([timeline, modalities] + sets, 'draw') == \
        f"Plots: 4 written in plots/ ({held} 2 PDFs, 3 pages), 4 in plots/deidentified/ to share, with their tables " \
        "in tables/; skipped: the scan sets' timelines (select did not list every modality of the set)"
    modalities.skip = tables.MODALITY_TIMELINE_UNLISTED
    assert plots.summary_line([timeline, modalities] + sets, 'draw') == \
        f"Plots: 2 written in plots/ ({held} 1 PDF, 2 pages), 2 in plots/deidentified/ to share, with their tables " \
        "in tables/; skipped: seven-modality timeline (select did not list all seven modalities); the scan sets' " \
        "timelines (select did not list every modality of the set)"
    # 0.17.0: the measure timeline, in plots/ only: its PDF and a PNG a page (151 rows: 2 pages); --no-data leaves it
    # and the timelines out of plots/, which then holds no ID or date, and names the timelines with
    # plots/deidentified/; skipped, it is named with its reason. With no timeline, plots/ holds no ID.
    pairs = measure_plots()
    assert len(pairs) == 9 and not [p for p in pairs if p.skip]
    measured = tables.Plot('measure_timeline', 'measure_timeline', 'measure timeline', '', '', None, [], '',
                           {'lanes': [{}] * 151})
    assert plots.summary_line(pairs + [measured, timeline], 'draw') == \
        f'Plots: 14 written in plots/ ({held} 1 PDF, 2 pages; measure timeline: 2 pages), 11 in plots/deidentified/ ' \
        'to share, with their tables in tables/'
    assert plots.summary_line(pairs + [measured, timeline], 'draw', ids=False) == \
        'Plots: 9 written in plots/ (no subject IDs or dates: --no-data), 11 in plots/deidentified/ to share ' \
        '(timelines: 1 PDF, 2 pages), with their tables in tables/'
    assert plots.summary_line(pairs + [measured], 'draw') == \
        'Plots: 12 written in plots/ (subject IDs and session dates; measure timeline: 2 pages), 9 in ' \
        'plots/deidentified/ to share, with their tables in tables/'
    measured.skip = 'no subject has a test'
    assert plots.summary_line(pairs + [measured], 'draw') == plots.summary_line(pairs + [measured], 'draw', ids=False) \
        == 'Plots: 9 written in plots/, 9 in plots/deidentified/ to share, with their tables in tables/; skipped: ' \
        'measure timeline (no subject has a test)'
    assert plots.summary_line([measured, timeline], 'no_plots') == 'Plots: not drawn (--no-plots); their tables are ' \
        'in tables/'


def test_a_study_spanning_years_is_drawn_in_one_figure_per_plot():
    """A long study: 11 modalities wrap into rows of small multiples (the protocols, 3 a row), and the gaps fold past
    120 months (10+ on the years axis, 0.12.0)."""
    pytest.importorskip('matplotlib')
    names = [m for m in describe.MODALITY_ORDER if m != 'LOCALIZER'][:11]
    visits = [visit('a', 0, {m: ['x'] for m in names}), visit('a', 4500, {m: ['y'] for m in names})]
    found = tables.study_plots(visits, names, [], 'scope', every=True)
    assert found[-1].rows[-1]['from_months'] == 120 and found[-1].rows[-1]['gaps'] == 1
    fig = drawn(next(p for p in found if p.name == 'protocols'))
    assert len(fig.axes) == 11
    assert fig.get_figwidth() == 10 and fig.dpi == 150
    gaps = drawn(found[-1])
    assert [t.get_text() for t in gaps.axes[0].get_xticklabels()][-1] == '10+'
    assert gaps.axes[0].get_xlabel() == 'years'
    for plot in found:
        assert drawn(plot).get_figwidth() == 10
    assert date.fromordinal(START + 4500) - date.fromordinal(START) == timedelta(days=4500)


# ---- 0.13.0: the owner's plot notes -------------------------------------------------------------------------------

def test_the_measure_funnel_shows_visits_only():
    """0.13.0: the first panel of each measure_pairs figure is all subjects, then 1+ to 5+ visits with the set, in
    that order, each bar its count from summarize.measure.counts, and no test bar; it is titled "Subjects by visits
    with the scans". The windows panel still has every window, the main one marked. No text overlaps another."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.summarize import measure
    from test_measure import matched, random_study
    visits, rows = random_study(13, subjects=60)
    m = measure.counts(matched(visits, rows))
    found = tables.measure_pairs(m, [], 'scope')
    assert any(c['visits_5plus'] for c in m['sets'])
    for plot, c in zip(found, m['sets']):
        steps = [c['subjects']] + [c[f'visits_{k}plus'] for k in range(1, 6)]
        assert steps == sorted(steps, reverse=True)
        funnel = [r for r in plot.rows if r['panel'] == 'funnel']
        assert [(r['bin'], r['subjects']) for r in funnel] == list(zip(FUNNEL_BINS, steps))
        assert [(r['bin'], r['subjects']) for r in plot.rows if r['panel'] == 'windows'] == [
            (f'{w} d', c['windows'][w]) for w in m['settings']['sensitivity']]
        assert plot.data['titles']['funnel'] == 'Subjects by sessions with the scans'
        fig = drawn(plot)
        first = fig.axes[0]
        assert [t.get_text().replace('\n', ' ') for t in first.get_xticklabels()] == FUNNEL_BINS
        assert [b.get_height() for b in bars(fig) if b.axes is first] == steps
        assert first.get_title(loc='left').replace('\n', ' ') == 'Subjects by sessions with the scans'
        assert not [t for t in first.get_xticklabels() if 'test' in t.get_text()]
        assert [t.get_text() for t in fig.axes[2].get_xticklabels()] == [f'{w} d' for w in m['settings']['sensitivity']]
        assert_texts_clear(fig, plot.name)


def test_the_first_to_last_panels_are_labelled_by_their_upper_year():
    """0.13.0: visits_follow_up's second panel is titled "years between first and last visit", and each scan set's
    row of scan_sets "<set>: years between first and last visit with the set"; every other bar is labelled by its
    upper year (1-2 y reads 2 y), as 1 visit, 2 y, 4 y, 6 y, 8 y and 10+ y, and the bars between keep a bare tick. The
    tables keep the bin names. The visits panels are unchanged. 0.26.0: sessions_follow_up runs to 20+, stacked: its
    span panel labels every other bar to 18 y, then 20+ y; its sessions panel, whose labels fit, every bar."""
    from mri_dicom_pipeline.plots import draw
    assert [draw.upper_year(b) for b in describe.FOLLOW_LABELS] == [
        '1 session', '1 y', '2 y', '3 y', '4 y', '5 y', '6 y', '7 y', '8 y', '9 y', '10 y', '10+ y']
    pytest.importorskip('matplotlib')
    visits = real_scale_study()
    follow = tables.visits_follow_up(visits, [], 'scope')
    sets = tables.scan_sets(visits, [], 'scope')
    assert [r['bin'] for r in follow.rows if r['panel'] == 'first to last'] == list(describe.LONG_FOLLOW_LABELS)
    assert [r['bin'] for r in sets.rows if r['panel'] == 'first to last'][:12] == list(describe.FOLLOW_LABELS)
    shown = ['1 session', '', '2 y', '', '4 y', '', '6 y', '', '8 y', '', '', '10+ y']
    visits_shown = ['1', '', '3', '', '5', '', '7', '', '', '10+']
    fig = drawn(follow)
    long_shown = ['1 session'] + ['' if k % 2 else f'{k} y' for k in range(1, 19)] + ['', '', '20+ y']
    assert fig.axes[1].get_title(loc='left') == 'years from first to last session'
    assert [t.get_text() for t in fig.axes[1].get_xticklabels()] == long_shown and len(fig.axes[1].get_xticks()) == 22
    assert fig.axes[0].get_title(loc='left') == 'sessions per subject'
    assert [t.get_text() for t in fig.axes[0].get_xticklabels()] == list(describe.LONG_VISIT_BINS)
    fig = drawn(sets)
    for i, name in enumerate(SEVEN_SETS):
        each, span = fig.axes[1 + 2 * i], fig.axes[2 + 2 * i]
        assert span.get_title(loc='left') == f'{name}: years from first to last session with the set'
        assert [t.get_text() for t in span.get_xticklabels()] == shown
        assert each.get_title(loc='left') == f'{name}: sessions with the set, per subject'
        assert [t.get_text() for t in each.get_xticklabels()] == visits_shown
    assert_texts_clear(fig, 'scan_sets')


def timeline_record(subject, day, status='described', **acqs):
    return dict(record(subject, day, **acqs), status=status, counted=True)


def timeline_boxes(fig):
    """A timeline page's boxes, from its drawn patches: {state (the collection's gid): [(outer width, outer height in
    pixels, face colour, edge colour or None)]}. The outer size includes the edge's line width, when one is drawn."""
    from matplotlib.collections import PatchCollection
    from matplotlib.colors import to_hex
    fig.canvas.draw()
    found = {}
    for c in fig.axes[0].collections:
        if not isinstance(c, PatchCollection):
            continue
        width = c.get_linewidths()[0]
        line = width * fig.dpi / 72 if width else 0.0
        faces, edges = c.get_facecolors(), c.get_edgecolors()
        for k, path in enumerate(c.get_paths()):
            box = path.get_extents(c.get_transform())
            face = to_hex(faces[k % len(faces)])
            edge = to_hex(edges[k % len(edges)]) if width and len(edges) else None
            found.setdefault(c.get_gid(), []).append((round(box.width + line, 3), round(box.height + line, 3), face,
                                                      edge))
    return found


def test_every_timeline_box_has_the_same_outer_size():
    """0.13.0, from the drawn patches: every box has the same outer size, its outline included; no patch for a
    modality with no acquisition; a 2D-only modality is a hollow box (white face, an edge in the modality's colour)
    and a 3D one a filled box with no edge; a modality that is never 3D (DWI) is filled, never hollow. On a select
    folder a scan waiting for review is a gray box, and a visit not converted yet a circle. 0.16.1: each box in its
    modality's colour (T1 blue, FLAIR green, DWI yellow), and the gray box has an INK2 outline drawn inside, so it
    keeps the same outer size."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import style, timelines
    from mri_dicom_pipeline.summarize import data, longitudinal
    records = [timeline_record('a', 0, T1=['3D'], FLAIR=['2D'], DWI=['2D']),
               timeline_record('a', 400, T1=['2D', '2D'], DWI=['2D']),
               timeline_record('a', 900, T1=['2D', '3D'], FLAIR=['3D']),
               timeline_record('b', 30, FLAIR=['2D']),
               timeline_record('b', 3000, T1=['3D'], FLAIR=['3D'], DWI=['3D'])]
    plotted = ['T1', 'FLAIR', 'DWI']
    found_lanes = longitudinal.lanes(data.scope_of(records), plotted, 'master', False)
    cells = [c for lane in found_lanes for v in lane['visits'] for c in v['cells']]
    assert cells.count('none') == 4 and cells.count('hollow') == 3
    plot = tables.timelines(found_lanes, plotted, ['included: All data'], '', 'master', False)
    with style.context():
        boxes = timeline_boxes(timelines.page(plot, 0))
    assert sorted(boxes) == ['filled', 'hollow']
    assert sum(len(found) for found in boxes.values()) == len(cells) - cells.count('none')
    assert len({(w, h) for found in boxes.values() for w, h, *_ in found}) == 1  # one outer size
    assert {(face, edge) for *_, face, edge in boxes['hollow']} == {('#ffffff', style.BLUE),
                                                                    ('#ffffff', style.GREEN)}  # never DWI's
    assert {edge for *_, edge in boxes['filled']} == {None}
    assert sorted({face for *_, face, _ in boxes['filled']}) == sorted([style.BLUE, style.GREEN, style.YELLOW])
    assert len(boxes['hollow']) == 3 and len(boxes['filled']) == 8
    # A select folder: filled, hollow (a chosen 2D scan), review (gray), none; a circle for a visit not converted yet.
    found = [{'row': 1, 'subject': 'a', 'group': '', 'follow': 2.0, 'chain': None, 'after': None,
              'visits': [{'x': 0.0, 'not_ready': False, 'cells': ['filled', 'hollow', 'review']},
                         {'x': 1.0, 'not_ready': True, 'cells': ['none', 'none', 'none']},
                         {'x': 2.0, 'not_ready': False, 'cells': ['review', 'none', 'filled']}]}]
    plot = tables.timelines(found, plotted, ["included: select's choices"], '', 'derivative', False)
    with style.context():
        fig = timelines.page(plot, 0)
        boxes = timeline_boxes(fig)
    assert {state: len(found) for state, found in boxes.items()} == {'filled': 2, 'review': 2, 'hollow': 1}
    assert {(face, edge) for *_, face, edge in boxes['review']} == {(timelines.REVIEW, style.INK2)}
    assert len({(w, h) for found in boxes.values() for w, h, *_ in found}) == 1
    circles = [line for line in fig.axes[0].get_lines() if line.get_marker() == 'o']
    assert len(circles) == 1 and list(circles[0].get_xdata()) == [1.0]


def test_the_timeline_legend_shows_each_modalitys_symbols():
    """0.13.0: the cells' legend names each plotted modality, top to bottom, with its own symbols, the same size as
    the cells: on the master data filled 3D and hollow not 3D (0.17.0; 2D only until 0.16.1) for a modality that can be
    3D, filled acquired for one that never is; on a select folder selected and selected, 2D, then the gray box
    waiting for review and the circle not converted yet, once. Nothing for no box: no light gray and no "(any,
    ...)". Four long names, with the lines' legend under them, fit in the legends' lines, and no text overlaps another.
    0.16.1: each key in its modality's colour, whatever its row (DWI yellow as the third row and as the second), and
    the review key with the review box's INK2 outline."""
    pytest.importorskip('matplotlib')
    from matplotlib.colors import to_hex
    from matplotlib.patches import Rectangle
    from mri_dicom_pipeline.plots import style, timelines
    blue, green, yellow = style.BLUE, style.GREEN, style.YELLOW
    assert timelines.cell_keys(['T1', 'FLAIR', 'DWI'], 'master') == [
        ('T1', [('filled', blue, '3D'), ('hollow', blue, 'not 3D')]),
        ('FLAIR', [('filled', green, '3D'), ('hollow', green, 'not 3D')]),
        ('DWI', [('filled', yellow, 'acquired')])]
    assert timelines.cell_keys(['T1', 'DWI'], 'derivative') == [
        ('T1', [('filled', blue, 'selected'), ('hollow', blue, 'selected, 2D')]),
        ('DWI', [('filled', yellow, 'selected')]),
        (None, [('review', timelines.REVIEW, 'waiting for review'), ('circle', style.INK2, 'not converted yet')])]
    words = {'master': ['Cells, top to bottom:', 'T1', '3D', 'not 3D', 'FLAIR', '3D', 'not 3D', 'DWI', 'acquired'],
             'derivative': ['Cells, top to bottom:', 'T1', 'selected', 'selected, 2D', 'FLAIR', 'selected',
                            'selected, 2D', 'DWI', 'selected', 'waiting for review', 'not converted yet']}
    for kind, expected in words.items():
        plot = tables.timelines(lanes(), ['T1', 'FLAIR', 'DWI'], ['included: x'], '', kind, False)
        with style.context():
            fig = timelines.page(plot, 0)
            texts = [t.get_text() for t in fig.texts]
        assert [t for t in texts if t in set(expected)] == expected, kind
        joined = ' '.join(texts)
        assert not [w for w in ('light gray', '(any', 'pale', 'outline') if w in joined], kind
        keys = [p for p in fig.patches if isinstance(p, Rectangle)]
        fig.canvas.draw()
        sizes = {(round(k.get_window_extent().width + k.get_linewidth() * fig.dpi / 72, 3),
                  round(k.get_window_extent().height + k.get_linewidth() * fig.dpi / 72, 3)) for k in keys}
        assert len(sizes) == 1, (kind, sizes)
        faces = [(to_hex(k.get_facecolor()), to_hex(k.get_edgecolor()) if k.get_linewidth() else None) for k in keys]
        filled = [(color, None) for color in (blue, green, yellow)]
        hollow = [('#ffffff', color) for color in (blue, green)]
        assert faces == [filled[0], hollow[0], filled[1], hollow[1], filled[2]] + (
            [(timelines.REVIEW, style.INK2)] if kind == 'derivative' else []), kind
    for names in (['T1_POST', 'FLAIR', 'T2', 'QSM'], ['PERFUSION', 'SWI_MINIP', 'T1_POST', 'FLAIR']):
        assert timelines.legend_lines(names, 'derivative') == 2
        plot = tables.timelines(lanes(), names, ['included: x', 'criteria: y'], '', 'derivative')
        with style.context():
            assert_texts_clear(timelines.page(plot, 0), names)
    assert timelines.legend_lines(['T1', 'FLAIR'], 'master') == 1


def test_a_scan_sets_timeline_shows_its_subjects_with_its_modalities():
    """0.13.0 (summarize.longitudinal.set_lanes, plots.tables.set_timeline): a lane for each subject with at least
    one visit with the set, in subjects.csv order and labelled by that row; each visit of theirs with the set (0.17.0;
    every visit of theirs until 0.16.1, so c's visit with none of the set's modalities drew no box), with the set's
    modalities as cells; x from the subject's first visit in scope, on the x axis given; each lane's label its visits
    with the set and their span. No chain line and no group. Skipped when no subject has a visit with the set, or with
    a select folder's reason."""
    from mri_dicom_pipeline.summarize import data, longitudinal
    records = [timeline_record('a', 0, T1=['3D'], FLAIR=['2D']),  # 3D T1; 3D T1 + FLAIR
               timeline_record('a', 400, T1=['2D'], FLAIR=['3D'], QSM=['3D']),  # no 3D T1: no set
               timeline_record('a', 800, T1=['3D'], QSM=['3D']),  # 3D T1 only: no FLAIR
               timeline_record('b', 10, FLAIR=['3D']),  # no set
               timeline_record('c', 20, T1=['3D'], FLAIR=['3D'], QSM=['3D']),  # every set with QSM
               timeline_record('c', 1000, DWI=['2D']),  # none of the QSM set's modalities
               timeline_record('c', 1500, T1=['3D'], FLAIR=['2D'], QSM=['2D'])]
    scope = data.scope_of(records)
    qsm = longitudinal.set_lanes(scope, 't1_flair_qsm', ['T1', 'FLAIR', 'QSM'], 'master')
    assert [(lane['row'], lane['subject'], lane['set_visits'], lane['set_span'], lane['follow']) for lane in qsm] == [
        (3, 'c', 2, 4.05, 4.05)]
    assert [(v['x'], v['cells']) for v in qsm[0]['visits']] == [
        (0.0, ['filled', 'filled', 'filled']), (4.05, ['filled', 'hollow', 'hollow'])]
    t1 = longitudinal.set_lanes(scope, 't1', ['T1'], 'master')
    assert [(lane['row'], lane['set_visits'], lane['set_span']) for lane in t1] == [(1, 2, 2.19), (3, 2, 4.05)]
    assert [(v['x'], v['cells']) for v in t1[0]['visits']] == [(0.0, ['filled']), (2.19, ['filled'])]
    assert [(lane['row'], lane['set_visits']) for lane in longitudinal.set_lanes(
        scope, 't1_flair', ['T1', 'FLAIR'], 'master')] == [(1, 1), (3, 2)]
    plot = tables.set_timeline('t1_flair_qsm', qsm, ['included: All data'], 'master', 5)
    assert (plot.name, plot.kind, plot.label, plot.skip, plot.columns) == (
        'timelines_t1_flair_qsm', 'timelines', '3D T1 + FLAIR + QSM timeline', '', None)
    assert (plot.data['plotted'], plot.data['x_max'], plot.data['criteria'], plot.data['set']) == (
        ['T1', 'FLAIR', 'QSM'], 5, False, '3D T1 + FLAIR + QSM')
    assert tables.set_timeline('t1_flair_t2', [], [], 'master', 5).skip == 'no subject has a session with the set'
    assert tables.set_timeline('t1_flair_t2', [], [], 'derivative', 5, tables.SET_TIMELINE_UNLISTED).skip == \
        'select did not list every modality of the set'
    pytest.importorskip('matplotlib')
    from matplotlib.collections import LineCollection
    from mri_dicom_pipeline.plots import style, timelines
    with style.context():
        fig = timelines.page(plot, 0)
        texts = style.figure_text(fig)
        boxes = timeline_boxes(fig)
        assert_texts_clear(fig, 'set timeline')
    assert 'Subject timelines, 3D T1 + FLAIR + QSM: page 1 of 1' in texts
    assert [t for t in texts if t.startswith('row ')] == ['row 3']
    assert '2 sessions with the set · 4.0 y' in texts or '2 sessions with the set · 4.1 y' in texts
    assert not {'Lines:', 'qualifying chain'} & set(texts)
    assert [t for t in texts if t in ('T1', 'FLAIR', 'QSM')] == ['T1', 'FLAIR', 'QSM']
    assert sum(len(found) for found in boxes.values()) == 6
    assert sorted({face for *_, face, _ in boxes['filled']}) == sorted([style.BLUE, style.GREEN, style.VIOLET])
    lines = [c for c in fig.axes[0].collections if isinstance(c, LineCollection)]
    assert len(lines) == 1 and len(lines[0].get_segments()) == 1  # the follow-up line alone
    assert fig.axes[0].get_xlim() == (timelines.X_FROM * 5, 5 * timelines.X_TO)
    with style.context():
        copy = style.figure_text(timelines.page(plot, 0, ids=True))
    assert 'c' in copy and 'Lanes are labelled by subject ID; plots/deidentified/timelines_t1_flair_qsm.pdf is the ' \
        'copy to share' in copy


# ---- 0.15.0: the seventh scan set, and the timeline with seven modalities --------------------------------------------

def test_the_t1_post_set_needs_a_3d_t1_a_flair_and_a_t1_post():
    """0.15.0: 3D T1 + FLAIR + T1_POST, the seventh set, last, so the six keep their order: a visit has it with a 3D
    acquisition of the pre-contrast T1 and an acquisition, 2D or 3D, of FLAIR and of T1_POST; not without FLAIR, not
    without T1_POST, and not when the only 3D T1 is post-contrast (identity splits it off as T1_POST). It lies inside 3D
    T1 + FLAIR, so the measure's group order and leads don't change; measure.ADDED gives it T1_POST. Its row in the
    scan_sets table and plot, its summary block, its columns in data/'s files and its timeline follow."""
    from mri_dicom_pipeline.summarize import data, longitudinal, measure, summary
    assert [key for key, *_ in tables.SCAN_SETS] == ['t1', 't1_flair', 't1_flair_t2', 't1_flair_swi', 't1_flair_dwi',
                                                    't1_flair_qsm', 't1_flair_t1post']
    assert tables.SCAN_SETS[-1] == ('t1_flair_t1post', '3D T1 + FLAIR + T1_POST', ('FLAIR', 'T1_POST'),
                                    'T1 3D; FLAIR and T1_POST 2D or 3D')
    visits = [timeline_record('a', 0, T1=['3D'], FLAIR=['2D'], T1_POST=['2D']),  # a 2D T1_POST
              timeline_record('a', 500, T1=['3D'], FLAIR=['3D'], T1_POST=['3D']),  # a 3D T1_POST
              timeline_record('b', 0, T1=['3D'], T1_POST=['3D']),  # no FLAIR
              timeline_record('b', 400, T1=['3D'], FLAIR=['3D']),  # no T1_POST
              timeline_record('c', 0, T1_POST=['3D'], FLAIR=['3D']),  # the only 3D T1 is post-contrast
              timeline_record('c', 300, T1=['2D'], T1_POST=['3D'], FLAIR=['2D'])]  # a 2D T1, a 3D T1_POST
    assert [tables.visit_sets(v) for v in visits] == [['t1', 't1_flair', 't1_flair_t1post']] * 2 + [
        ['t1'], ['t1', 't1_flair'], [], []]
    assert tables.scan_set_days(visits)['t1_flair_t1post'] == {'a': [START, START + 500]}
    every = measure.settings(argparse_options())['sets']
    assert every == [key for key, *_ in tables.SCAN_SETS]
    assert measure.ADDED['t1_flair_t1post'] == 'T1_POST'
    assert measure.group_order(every) == ['t1_flair', 't1'] + every[2:] and measure.lead_sets(every) == ['t1_flair',
                                                                                                      't1']
    plot = tables.scan_sets(visits, [], 'scope')
    assert [(r['panel'], r['bin'], r['subjects']) for r in plot.rows
            if r['set'] == '3D T1 + FLAIR + T1_POST' and r['subjects']] == [
        ('subjects', '', 1), ('sessions each', '2', 1), ('first to last', '1-2 y', 1)]
    counts = dict(tables.scan_set_counts(visits))
    assert summary._scan_set('t1_flair_t1post', counts['t1_flair_t1post'], 3)[:3] == [
        '', '3D T1 + FLAIR + T1_POST at one session, 1 of 3 subjects (33%), 2 sessions',
        '  scans           T1 3D; FLAIR and T1_POST 2D or 3D']
    assert summary._scan_set('t1_flair_t1post', None, 3, 'select did not list T1_POST') == [
        '', '3D T1 + FLAIR + T1_POST at one session: skipped (select did not list T1_POST)']
    assert data.SET_COLUMNS[-1] == 'set_3d_t1_flair_t1_post' and data.VISIT_FIELDS[-1] == 'set_3d_t1_flair_t1_post'
    assert data.SUBJECT_FIELDS[-2:] == ['set_3d_t1_flair_t1_post_sessions', 'set_3d_t1_flair_t1_post_span_days']
    found = longitudinal.set_lanes(data.scope_of(visits), 't1_flair_t1post', ['T1', 'FLAIR', 'T1_POST'], 'master')
    assert [(lane['row'], lane['set_visits'], lane['set_span']) for lane in found] == [(1, 2, 1.37)]
    assert [v['cells'] for v in found[0]['visits']] == [['filled', 'hollow', 'hollow'], ['filled', 'filled', 'filled']]
    timeline = tables.set_timeline('t1_flair_t1post', found, ['included: All data'], 'master', 5)
    assert (timeline.name, timeline.label, timeline.title, timeline.data['plotted'], timeline.skip) == (
        'timelines_t1_flair_t1post', '3D T1 + FLAIR + T1_POST timeline', 'Subject timelines, 3D T1 + FLAIR + T1_POST',
        ['T1', 'FLAIR', 'T1_POST'], '')


def argparse_options(**given):
    """summarize's --measure options, all at their defaults but the value column."""
    from test_measure import options
    return options(column='score', **given)


def seven_cell_records():
    """Visits for the seven-modality timeline: a has every cell state, b a DWI alone, c no modality of the seven."""
    return [timeline_record('a', 0, T1=['3D'], FLAIR=['2D'], T2=['2D', '2D'], DWI=['2D'], SWI=['3D'], QSM=['2D', '3D'],
                            T1_POST=['2D']),
            timeline_record('a', 400, T1=['2D'], T1_POST=['3D']),
            timeline_record('b', 30, DWI=['2D']),
            timeline_record('c', 0, GRE=['3D']),
            timeline_record('c', 2000, T2=['3D'], FLAIR=['3D'])]


def drawn_cells(fig):
    """A timeline page's boxes by visit, top to bottom: {(lane's y, x): [(state, colour)]}, the colour a filled or
    review box's face and a hollow box's edge."""
    from matplotlib.collections import PatchCollection
    from matplotlib.colors import to_hex
    found = {}
    for c in fig.axes[0].collections:
        if not isinstance(c, PatchCollection):
            continue
        faces, edges = c.get_facecolors(), c.get_edgecolors()
        for k, path in enumerate(c.get_paths()):
            box = path.get_extents()
            color = edges[k % len(edges)] if c.get_gid() == 'hollow' else faces[k % len(faces)]
            middle = (box.y0 + box.y1) / 2
            found.setdefault((round(middle), round((box.x0 + box.x1) / 2, 4)), []).append(
                (middle, c.get_gid(), to_hex(color)))
    return {key: [(state, color) for _, state, color in sorted(boxes, reverse=True)] for key, boxes in found.items()}


def test_the_seven_modality_timeline_on_the_master_data():
    """0.15.0 (summarize.longitudinal.build, plots.tables.modality_timeline): right after timelines.pdf, a lane for
    every subject in scope, in subjects.csv order and labelled "row N", every visit of theirs with seven cells, top
    to bottom T1, FLAIR, T2, DWI, SWI, QSM and T1_POST, whatever the timeline cells of timelines.pdf (--modalities
    doesn't change them). Each cell as the other timelines draw it: filled for 3D (any acquisition, for DWI), hollow for
    2D only, no box for none; each in its modality's colour (0.16.1: style.MODALITY_COLORS; until 0.16.0 by row,
    the same seven colours in another order). Its x axis is timelines.pdf's; each lane's label its
    visits and span, as timelines.pdf's without criteria; no chain line, no group. The legend names the seven, top to
    bottom, each with its symbols."""
    from mri_dicom_pipeline.summarize import data, longitudinal
    assert tables.MODALITY_CELLS == ('T1', 'FLAIR', 'T2', 'DWI', 'SWI', 'QSM', 'T1_POST')
    scope = data.scope_of(seven_cell_records())
    found = longitudinal.build(None, 'master', (['included: All data'], ['included: All data']), scope, None,
                               ['T1', 'FLAIR'], ['T1'], True)
    assert [p.name for p in found] == ['timelines', 'timelines_modalities'] + [
        f'timelines_{key}' for key, *_ in tables.SCAN_SETS]
    plot = found[1]
    assert (plot.kind, plot.label, plot.title, plot.skip, plot.columns) == (
        'timelines', 'seven-modality timeline', 'Subject timelines, seven modalities', '', None)
    assert plot.data['plotted'] == list(tables.MODALITY_CELLS) and found[0].data['plotted'] == ['T1']
    assert plot.data['x_max'] == found[0].data['x_max'] == 6 and plot.data['lanes_per_page'] == 18
    assert plot.data['boxes_like'] is found[0] and not plot.data['criteria']
    cells = [(lane['row'], v['x'], v['cells']) for lane in plot.data['lanes'] for v in lane['visits']]
    assert cells == [
        (1, 0.0, ['filled', 'hollow', 'hollow', 'filled', 'filled', 'filled', 'hollow']),
        (1, 1.1, ['hollow', 'none', 'none', 'none', 'none', 'none', 'filled']),
        (2, 0.0, ['none', 'none', 'none', 'filled', 'none', 'none', 'none']),
        (3, 0.0, ['none'] * 7), (3, 5.48, ['none', 'filled', 'filled', 'none', 'none', 'none', 'none'])]
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import style, timelines
    with style.context():
        fig = timelines.page(plot, 0)
        texts = style.figure_text(fig)
        boxes = drawn_cells(fig)
        assert_texts_clear(fig, 'seven-modality timeline')
    assert 'Subject timelines, seven modalities: page 1 of 1' in texts
    assert [t for t in texts if t.startswith('row ')] == ['row 1', 'row 2', 'row 3']
    assert [t for t in texts if ' · ' in t] == ['2 sessions · 1.1 y', '1 session · 0.0 y', '2 sessions · 5.5 y']
    assert [t for t in texts if t in tables.MODALITY_CELLS] == list(tables.MODALITY_CELLS)
    assert not {'Lines:', 'qualifying chain'} & set(texts)
    assert fig.axes[0].get_xlim() == (timelines.X_FROM * 6, 6 * timelines.X_TO)
    colours = style.cell_colors(tables.MODALITY_CELLS)
    assert colours == [style.MODALITY_COLORS[m] for m in tables.MODALITY_CELLS]
    expected = {}
    for lane in plot.data['lanes']:
        y = len(plot.data['lanes']) - lane['row'] + 1
        for v in lane['visits']:
            shown = [(state, colours[j]) for j, state in enumerate(v['cells']) if state != 'none']
            if shown:
                expected[(y, v['x'])] = shown
    assert boxes == expected


def seven_cell_lanes(n=40):
    """n lanes of two visits, each with seven cells in every state (and one with fewer), as summarize builds them; and
    the same subjects' lanes with timelines.pdf's two cells."""
    states = ['filled', 'hollow', 'none', 'filled', 'filled', 'hollow', 'filled']
    seven, two = [], []
    for row in range(1, n + 1):
        follow = round(1 + (row * 7 % 11) * 0.9, 2)
        lane = {'row': row, 'subject': f'P{row:03d}', 'group': '', 'follow': follow, 'chain': None, 'after': None}
        seven.append(with_days(dict(lane, visits=[{'x': 0.0, 'not_ready': False, 'cells': states},
                                                  {'x': follow, 'not_ready': False, 'cells': states[::-1]}]),
                               START + 30 * row))
        two.append(with_days(dict(lane, visits=[{'x': 0.0, 'not_ready': False, 'cells': states[:2]},
                                                {'x': follow, 'not_ready': False, 'cells': states[:2]}]),
                             START + 30 * row))
    return seven, two


def test_the_seven_modality_timeline_has_timelines_pdfs_boxes_at_18_lanes_a_page():
    """0.15.0: 18 lanes a page, so ceil(n / 18) pages, the last one shorter with a full page's lane height; every
    other timeline keeps 30. Every box has the outer size of timelines.pdf's, in inches, and the same gap: measured
    from the drawn patches of both, in plots/deidentified/ and in plots/'s copy with subject IDs on calendar years
    (0.17.0; data/'s until 0.16.1). The seven cells of a lane stay
    inside it: about four fifths of a lane, so lanes keep room between them."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import style, timelines
    seven, two = seven_cell_lanes()
    head = ['included: All data']
    like = tables.timelines(two, ['T1', 'FLAIR'], head, '', 'master', False)
    plot = tables.modality_timeline(seven, head, 'master', like.data['x_max'], like)
    assert timelines.per_page(plot) == 18 and timelines.per_page(like) == timelines.LANES == 30
    assert timelines.page_count(plot) == 3 == -(-40 // 18) and timelines.page_count(like) == 2
    for ids in (False, True):
        with style.context():
            pages = [timelines.page(plot, k, ids) for k in range(3)]
            reference = timelines.page(like, 0, ids)
            sizes = {(w, h) for found in timeline_boxes(reference).values() for w, h, *_ in found}
            assert len(sizes) == 1
            (width, height), = sizes
            for k, fig in enumerate(pages):
                found = timeline_boxes(fig)
                assert sorted(found) == ['filled', 'hollow']
                drawn = {(w, h) for boxes in found.values() for w, h, *_ in boxes}
                assert all(abs(w - width) < 0.01 and abs(h - height) < 0.01 for w, h in drawn), (ids, k, drawn,
                                                                                                    sizes)
                ax = fig.axes[0]
                rows = round(ax.get_ylim()[1] - 0.6)
                assert rows == (18 if k < 2 else 4)
                lane_px = ax.get_window_extent().height / (rows + 0.2)
                stack = [path.get_extents(c.get_transform()) for c in ax.collections
                         if c.get_gid() in ('filled', 'hollow') for path in c.get_paths()]
                for lane in range(1, rows + 1):
                    middle = ax.transData.transform((0, lane))[1]
                    here = [b for b in stack if abs((b.y0 + b.y1) / 2 - middle) < lane_px / 2]
                    low, high = min(b.y0 for b in here), max(b.y1 for b in here)
                    assert middle - lane_px / 2 < low and high < middle + lane_px / 2, (k, lane)
                    assert 0.7 < (high - low) / lane_px < 0.9, (k, lane, (high - low) / lane_px)
            heights = [fig.get_figheight() for fig in pages]
            assert heights[:2] == [timelines.PAGE_IN] * 2 and heights[2] < timelines.PAGE_IN / 2
            lanes_in = {round(fig.axes[0].get_position().height * fig.get_figheight()
                              / (fig.axes[0].get_ylim()[1] - fig.axes[0].get_ylim()[0]), 6) for fig in pages}
            assert len(lanes_in) == 1


def test_the_cell_colours_and_the_seventh_set_colour():
    """0.15.0: the seventh set takes the reference palette's slot 7, violet, after QSM's green; the six keep theirs.
    0.16.1: the timeline cells take one colour per modality, style.MODALITY_COLORS, in MODALITY_CELLS' order: T1
    blue, FLAIR green (orange until 0.16.0), T2 aqua, DWI yellow, SWI magenta, QSM violet and T1_POST red (slot 8),
    seven distinct colours, none of them the review box's gray. SLOTS stays four (the sensitivity plot zips over it
    and the scanners plot indexes it), and SET_COLORS is unchanged: a scan set is not a modality."""
    from mri_dicom_pipeline.plots import style
    assert style.SLOTS == ('#257de0', '#f47230', '#00b894', '#f2a600')
    assert style.SET_COLORS == {'3D T1': '#f47230', '3D T1 + FLAIR': '#257de0', '3D T1 + FLAIR + T2': '#00b894',
                                '3D T1 + FLAIR + SWI': '#f2a600', '3D T1 + FLAIR + DWI': '#ee7fac',
                                '3D T1 + FLAIR + QSM': '#008a17', '3D T1 + FLAIR + T1_POST': '#6a4ce2'}
    assert list(style.SET_COLORS) == [name for _, name, *_ in tables.SCAN_SETS]
    assert style.MODALITY_COLORS == {'T1': '#257de0', 'FLAIR': '#008a17', 'T2': '#00b894', 'DWI': '#f2a600',
                                     'SWI': '#ee7fac', 'QSM': '#6a4ce2', 'T1_POST': '#ec4647'}
    assert list(style.MODALITY_COLORS) == list(tables.MODALITY_CELLS) and style.RED == '#ec4647'
    assert len(set(style.MODALITY_COLORS.values())) == 7 and style.OTHER not in style.MODALITY_COLORS.values()
    assert style.ORANGE not in style.MODALITY_COLORS.values() and style.OUTSIDE_COLOR == style.ORANGE
    assert not hasattr(style, 'CELL_COLORS')
    for color in (style.GREEN, style.VIOLET, style.RED):  # a hollow box's outline on white
        assert contrast_ratio(color, style.SURFACE) > 3
    assert contrast_ratio(style.GREEN, style.SURFACE) > 4.5  # FLAIR's, whose 2D-only boxes are common
    from mri_dicom_pipeline.plots import measure_timeline
    keys = [key for key, *_ in tables.SCAN_SETS]
    assert {key: mark['mfc'] for key, mark in measure_timeline.marks(keys).items() if key in keys} == {
        key: style.SET_COLORS[name] for key, name, *_ in tables.SCAN_SETS}  # the measure timeline's circles
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import timelines
    keys = timelines.cell_keys(list(tables.MODALITY_CELLS), 'derivative')
    assert [name for name, _ in keys] == list(tables.MODALITY_CELLS) + [None]
    assert [group[0][1] for _, group in keys[:7]] == list(style.MODALITY_COLORS.values())
    assert [len(group) for _, group in keys] == [2, 2, 2, 1, 2, 2, 2, 2]  # DWI is never 3D: no hollow key


def test_a_modality_has_one_colour_in_every_timeline():
    """0.16.1 (style.cell_colors): a cell takes its modality's colour whatever its row, so the legend and the boxes of
    timelines.pdf (with the default cells, --modalities T2,SWI and --modalities all), each set's timeline and the
    seven-modality timeline agree. A modality outside the seven is orange; a second one takes the first colour, in
    MODALITY_CELLS' order, that no other cell of the timeline uses."""
    from mri_dicom_pipeline.plots import style
    blue, green, aqua, yellow, magenta, violet, red = style.MODALITY_COLORS.values()
    assert style.cell_colors(['T1', 'FLAIR']) == [blue, green]
    assert style.cell_colors(['T2', 'SWI']) == [aqua, magenta]  # not blue then green, the rows' colours until 0.16.0
    assert style.cell_colors(['T1', 'T1_POST', 'T2', 'FLAIR']) == [blue, red, aqua, green]  # --modalities all
    for key, _, others, _ in tables.SCAN_SETS:
        assert style.cell_colors(['T1', *others]) == [style.MODALITY_COLORS[m] for m in ('T1', *others)], key
    assert style.cell_colors(tables.MODALITY_CELLS) == [blue, green, aqua, yellow, magenta, violet, red]
    assert style.cell_colors(['T1', 'ADC']) == [blue, style.ORANGE]
    assert style.cell_colors(['T1', 'FLAIR', 'ADC', 'GRE']) == [blue, green, style.ORANGE, aqua]
    assert style.cell_colors(['ADC', 'GRE', 'T1', 'MRA']) == [style.ORANGE, green, blue, aqua]  # T1's blue is taken
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import timelines
    for plotted in (['T2', 'SWI'], ['T1', 'T1_POST', 'T2', 'FLAIR'], ['T1', 'FLAIR', 'ADC', 'GRE'],
                    ['DWI', 'T1_POST', 'QSM']):
        found = [{'row': 1, 'subject': 'a', 'group': '', 'follow': 1.0, 'chain': None, 'after': None,
                  'visits': [{'x': 0.0, 'not_ready': False, 'cells': ['filled'] * len(plotted)},
                             {'x': 1.0, 'not_ready': False, 'cells': ['hollow'] * len(plotted)}]}]
        plot = tables.timelines(found, plotted, ['included: x'], '', 'master', False)
        with style.context():
            fig = timelines.page(plot, 0)
            cells = drawn_cells(fig)
        colours = style.cell_colors(plotted)
        assert cells[(1, 0.0)] == [('filled', c) for c in colours], plotted
        assert cells[(1, 1.0)] == [('hollow', c) for c in colours], plotted
        assert [keys[0][1] for _, keys in timelines.cell_keys(plotted, 'master')] == colours


def test_the_review_box_has_an_outline_drawn_inside():
    """0.16.1: a scan waiting for review keeps its gray face and gains an INK2 outline of HOLLOW_PT, drawn inside the
    box's outer size as the hollow box's is, so it differs from a filled box by its outline and from a hollow box by
    its face, and every box keeps one outer size. Its legend key is drawn the same way, the same size as the others."""
    pytest.importorskip('matplotlib')
    from matplotlib.colors import to_hex
    from matplotlib.patches import Rectangle
    from mri_dicom_pipeline.plots import style, timelines
    found = [{'row': 1, 'subject': 'a', 'group': '', 'follow': 2.0, 'chain': None, 'after': None,
              'visits': [{'x': 0.0, 'not_ready': False, 'cells': ['filled', 'hollow', 'review', 'review']},
                         {'x': 2.0, 'not_ready': False, 'cells': ['review', 'filled', 'hollow', 'filled']}]}]
    plot = tables.timelines(found, ['T1', 'FLAIR', 'T2', 'SWI'], ["included: select's choices"], '', 'derivative',
                            False)
    with style.context():
        fig = timelines.page(plot, 0)
        boxes = timeline_boxes(fig)
    review = next(c for c in fig.axes[0].collections if c.get_gid() == 'review')
    assert list(review.get_linewidths()) == [timelines.HOLLOW_PT] and review.get_joinstyle() == 'miter'
    assert {(face, edge) for *_, face, edge in boxes['review']} == {(timelines.REVIEW, style.INK2)}
    assert len(boxes['review']) == 3
    assert len({(w, h) for state in boxes.values() for w, h, *_ in state}) == 1  # one outer size, outlines included
    filled = next(c for c in fig.axes[0].collections if c.get_gid() == 'filled')
    inner = [path.get_extents(review.get_transform()) for path in review.get_paths()]
    outer = [path.get_extents(filled.get_transform()) for path in filled.get_paths()]
    line = timelines.HOLLOW_PT * fig.dpi / 72
    assert abs((inner[0].width + line) - outer[0].width) < 0.01  # the outline inside the outer size
    keys = [p for p in fig.patches if isinstance(p, Rectangle)]
    fig.canvas.draw()
    sizes = {(round(k.get_window_extent().width + k.get_linewidth() * fig.dpi / 72, 3),
              round(k.get_window_extent().height + k.get_linewidth() * fig.dpi / 72, 3)) for k in keys}
    assert len(sizes) == 1
    found_keys = [(to_hex(k.get_facecolor()), to_hex(k.get_edgecolor()), k.get_linewidth()) for k in keys]
    assert found_keys[-1] == (timelines.REVIEW, style.INK2, timelines.HOLLOW_PT)


def test_the_other_timelines_keep_30_lanes_their_boxes_and_colours():
    """0.15.0 makes lanes a page and the box size settings of the seven-modality timeline only: timelines.pdf and a
    scan set's timeline keep 30 lanes a page and 0.14.0's boxes, CELL_HEIGHT of a lane tall and CELL_WIDTH of the x
    range wide, outline included. 0.16.1: their colours are their modalities' (T1 blue, FLAIR green, DWI yellow)."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import style, timelines
    seven, two = seven_cell_lanes(35)
    head = ['included: All data']
    timeline = tables.timelines(two, ['T1', 'FLAIR'], head, '', 'master', False)
    three = [dict(lane, set_visits=2, set_span=lane['follow'],
                  visits=[dict(v, cells=v['cells'] + ['filled']) for v in lane['visits']]) for lane in two]
    set_plot = tables.set_timeline('t1_flair_dwi', three, head, 'master', timeline.data['x_max'])
    for plot, n in ((timeline, 2), (set_plot, 3)):
        assert timelines.per_page(plot) == 30 and timelines.page_count(plot) == 2
        assert timelines.fit(plot, False)['box'] is None
        with style.context():
            fig = timelines.page(plot, 0)
            boxes = timeline_boxes(fig)
        ax = fig.axes[0]
        box = ax.get_window_extent()
        (x0, x1), (y0, y1) = ax.get_xlim(), ax.get_ylim()
        width = round(timelines.CELL_WIDTH * plot.data['x_max'] * box.width / (x1 - x0), 3)
        height = round(timelines.CELL_HEIGHT * box.height / (y1 - y0), 3)
        drawn = {(w, h) for found in boxes.values() for w, h, *_ in found}
        assert all(abs(w - width) < 0.01 and abs(h - height) < 0.01 for w, h in drawn), (plot.name, drawn)
        assert {face for *_, face, _ in boxes['filled']} == {style.BLUE, *[style.YELLOW][:n - 2]}  # T1, and DWI
        assert {edge for *_, edge in boxes['hollow']} == {style.GREEN}  # FLAIR, 2D only
        assert fig.get_figheight() == timelines.PAGE_IN and round(y1 - y0, 6) == 30.2


# ---- 0.16.1: a colour per modality in every timeline, and the measure timeline's group names ---------------------

def test_every_timeline_colours_a_cell_by_its_modality():
    """0.16.1, on the master data (summarize.longitudinal.build): timelines.pdf with the default cells (T1, FLAIR),
    the seven-modality timeline and every scan set's timeline draw each box, and each legend key, in its modality's
    colour (style.MODALITY_COLORS), whatever its row: FLAIR is green in every one, and SWI, DWI, QSM and T1_POST,
    the third row of their sets' timelines, are magenta, yellow, violet and red, as in the seven-modality one."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import style, timelines
    from mri_dicom_pipeline.summarize import data, longitudinal
    visits = seven_cell_records() + [timeline_record('d', 0, T1=['3D'], FLAIR=['2D'], SWI=['2D'], DWI=['2D'],
                                                     QSM=['3D'], T2=['3D'])]
    found = longitudinal.build(None, 'master', (['included: All data'], ['included: All data']),
                               data.scope_of(visits), None, ['T1', 'FLAIR'], ['T1', 'FLAIR'], True)
    drawn, hollow = [plot for plot in found if not plot.skip], set()
    assert [plot.name for plot in drawn] == ['timelines', 'timelines_modalities'] + [
        f'timelines_{key}' for key, *_ in tables.SCAN_SETS]
    assert drawn[0].data['plotted'] == ['T1', 'FLAIR']
    for plot in drawn:
        plotted = plot.data['plotted']
        with style.context():
            fig = timelines.page(plot, 0)
            cells = drawn_cells(fig)
        n = len(plot.data['lanes'])
        expected = {}
        for i, lane in enumerate(plot.data['lanes']):
            for v in lane['visits']:
                shown = [(state, style.MODALITY_COLORS[plotted[j]]) for j, state in enumerate(v['cells'])
                         if state != 'none']
                if shown:
                    expected[(n - i, v['x'])] = shown
        assert cells == expected, plot.name
        hollow |= {color for found_ in cells.values() for state, color in found_ if state == 'hollow'}
        assert [keys[0][1] for _, keys in timelines.cell_keys(plotted, 'master')] == [
            style.MODALITY_COLORS[m] for m in plotted], plot.name
    assert style.ORANGE not in hollow and style.GREEN in hollow  # FLAIR's 2D-only boxes


def measure_group_labels(fig):
    """A measure timeline page's group names: (text, right end as a page fraction), measured with the renderer."""
    renderer = fig.canvas.get_renderer()
    return [(t.get_text(), t.get_window_extent(renderer).x1 / fig.bbox.width) for t in fig.axes[0].texts
            if ' subject' in t.get_text()]


def measure_places(fig):
    """A measure timeline page's places: the axes' edges, the brackets' x, the group names' x and the labels of other
    sets' x, the last three in the axes' fraction, as page() gives them."""
    ax = fig.axes[0]
    position = ax.get_position()
    brackets = {line.get_xdata()[0] for line in ax.lines
                if len(line.get_xdata()) == 2 and 1 < line.get_xdata()[0] < 1.5}
    groups = {t.get_position()[0] for t in ax.texts if ' subject' in t.get_text()}
    extras = {t.get_position()[0] for t in ax.texts if t.get_text().startswith('+')}
    return position.x0, position.x1, brackets, groups, extras


def test_a_group_name_never_runs_off_the_measure_timeline():
    """0.16.1: with a narrow --measure-sets (only the T1_POST set; the QSM and T1_POST sets) a group is named after an
    added set ("3D T1 + FLAIR + T1_POST, N subjects"), which ran off the page. The brackets and the group names move
    left by the overflow, and the axes' right edge with them; every group name ends inside 1 - LABEL_PAD of the page,
    measured with the renderer; the labels of other sets stay left of the brackets; both pages of 151 subjects share
    the places; no text overlaps another."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import measure_timeline, style
    from mri_dicom_pipeline.summarize import measure
    from test_measure import matched, random_study
    study, rows = random_study(15, subjects=151)
    for sets in ('t1_flair_t1post', 't1_flair_qsm,t1_flair_t1post'):
        data = measure.timeline(matched(study, rows, sets=sets))
        assert data['leads'] == data['sets'] == sets.split(',')
        assert '3D T1 + FLAIR + T1_POST' in {measure_timeline.MEASURE_SET_NAMES[lane['group']]
                                            for lane in data['lanes'] if lane['group']}
        shift = measure_timeline.group_overflow(data['lanes'])
        assert shift > 0.03, sets
        right = measure_timeline.label_right(data['lanes'])
        assert right <= measure_timeline.RIGHT - shift
        with style.context():
            pages = [measure_timeline.page(data, k) for k in (0, 1)]
            for fig in pages:
                fig.canvas.draw()
                labels = measure_group_labels(fig)
                assert labels and all(end <= 1 - measure_timeline.LABEL_PAD + 1e-9 for _, end in labels), (sets,
                                                                                                         labels)
                assert_texts_clear(fig, f'measure timeline, {sets}')
            ax = pages[0].axes[0]
            renderer = pages[0].canvas.get_renderer()
            ends = [t.get_window_extent(renderer).x1 for t in ax.texts if t.get_text().startswith('+')]
            brackets = [ax.transAxes.transform((line.get_xdata()[0], 0))[0] for line in ax.lines
                        if len(line.get_xdata()) == 2 and 1 < line.get_xdata()[0] < 1.5]
            assert brackets and (not ends or max(ends) < min(brackets)), sets
            bracket_page = min(brackets) / pages[0].bbox.width
            assert abs(bracket_page - (measure_timeline.LEFT + measure_timeline.BRACKET_AT
                                       * (measure_timeline.RIGHT - measure_timeline.LEFT) - shift)) < 1e-6
        first, second = (measure_places(fig) for fig in pages)
        assert first[:2] == second[:2] and first[2] == second[2] and first[3] == second[3], sets


def old_label_right(lanes):
    """0.16.0's measure_timeline.label_right, written out."""
    from mri_dicom_pipeline.plots import measure_timeline as m, style
    fig = style.figure(1.0)
    probe = fig.text(0, 0, '', fontsize=6.5)
    widest = 0.0
    for text in {m.extras_text(lane) for lane in lanes} - {''}:
        probe.set_text(text)
        widest = max(widest, style.text_width(fig, probe))
    bracket = m.LEFT + m.BRACKET_AT * (m.RIGHT - m.LEFT)
    return min(m.RIGHT, bracket - m.EXTRAS_PAD - widest - (m.EXTRAS_AT - 1) * (m.RIGHT - m.LEFT))


def test_the_measure_timeline_keeps_0_16_0s_places_with_the_default_sets():
    """0.16.1 moves the measure timeline's brackets and group names only for a group name that would run off the
    page: with the default sets (every set given; groups 3D T1 + FLAIR, 3D T1 and no set) every place equals 0.16.0's,
    with the labels of five other sets (the right edge moved left, 0.15.0) and without them (RIGHT), and with a long
    ID. "3D T1 + FLAIR, 1xx subjects" ends inside the page, though a little past 1 - LABEL_PAD."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import measure_timeline as m, style
    from mri_dicom_pipeline.summarize import measure
    from test_measure import matched, random_study
    study, rows = random_study(15, subjects=150)
    data = measure.timeline(matched(study, rows))
    assert data['leads'] == ['t1_flair', 't1'] and m.group_overflow(data['lanes']) == 0.0
    plain = dict(data, lanes=[dict(lane, extras=[]) for lane in data['lanes']])
    long_id = dict(data, lanes=[dict(lane, subject=LONG_ID if k == 3 else lane['subject'])
                                for k, lane in enumerate(data['lanes'])])
    for case, found in (('five other sets', data), ('no other set', plain), ('a long ID', long_id)):
        lanes = found['lanes']
        left, right = m.label_left(lanes), old_label_right(lanes)
        assert m.label_right(lanes) == right, case
        with style.context():
            places = measure_places(m.page(found, 0))
        if right == m.RIGHT and left == m.LEFT:
            bracket, group, extras = m.BRACKET_AT, m.GROUP_AT, m.EXTRAS_AT
        else:
            bracket, group = ((m.LEFT + at * (m.RIGHT - m.LEFT) - left) / ((m.RIGHT if right == m.RIGHT else right)
                                                                            - left) for at in (m.BRACKET_AT,
                                                                                               m.GROUP_AT))
            extras = (m.LEFT + m.EXTRAS_AT * (m.RIGHT - m.LEFT) - left) / (m.RIGHT - left) if right == m.RIGHT \
                else 1 + (m.EXTRAS_AT - 1) * (m.RIGHT - m.LEFT) / (right - left)
        assert abs(places[0] - left) < 1e-12 and abs(places[1] - right) < 1e-12, case
        assert places[2] == {bracket} and places[3] == {group}, case
        assert places[4] == ({extras} if case != 'no other set' else set()), case
    assert m.label_right(data['lanes']) < m.RIGHT  # the five other sets' case is the moved one
    with style.context():
        fig = m.page(data, 0)
        fig.canvas.draw()
    assert max(end for _, end in measure_group_labels(fig)) < 1


# ---- 0.17.0: plots/'s timelines on calendar years, the set timelines' visits, the span panel ----------------------

def day_of(text):
    return date.fromisoformat(text).toordinal()


def calendar_scope(first='2005-03-01'):
    """Subjects for the calendar axis, as summarize evaluates them with criteria: a qualifies, its chain its first and
    last visits (its 2012 visit a 2D T1, so its chain skips it); b has one visit; c no 3D T1."""
    def visit_(subject, text, acq, chain_=False):
        return {'subject': subject, 'day': day_of(text), 'year': int(text[:4]), 'status': 'described', 'counted': True,
                'modalities': {'T1': [{'acq': acq, 'quality': '3D <=1.0 mm' if acq == '3D' else '2D'}]},
                'criteria': {'in_chain': chain_, 'in_chain_after_review': False}}

    from mri_dicom_pipeline.summarize import data
    scope = data.scope_of([visit_('a', first, '3D', True), visit_('a', '2012-07-15', '2D'),
                           visit_('a', '2022-11-30', '3D', True), visit_('b', '2015-01-01', '3D'),
                           visit_('c', '2020-05-05', '2D')])
    for s, reason in zip(scope, ('', 'too_few_visits', 'no_qualifying_visit')):
        s.update(qualifies=not reason, qualifies_after_review=not reason, reason=reason)
    return scope


def box_middles(fig):
    """Each drawn box's middle, (x, y) in data units, from the timeline page's patch collections."""
    from matplotlib.collections import PatchCollection
    return sorted(((p.get_extents().x0 + p.get_extents().x1) / 2, round((p.get_extents().y0 + p.get_extents().y1) / 2))
                  for c in fig.axes[0].collections if isinstance(c, PatchCollection) for p in c.get_paths())


def test_plots_copy_of_the_timelines_is_on_calendar_years():
    """0.17.0: the timelines labelled by subject ID (plots/'s) put each visit at its date in calendar years
    (measure_timeline.year_x: 1 January 2016 is 2016.0): its boxes, the chain's ends and the follow-up line's ends
    alike, from the lanes' day numbers. The axis runs from 1 January of the earliest year of any visit drawn to 1
    January after the latest: 2005 to 2023, 18 years, labelled every year (19 labels), "year"; 2004 to 2023, 19 years,
    every second year (the measure timeline's rule, which counts the years it labels, so its own ticks are unchanged).
    The boxes keep their size and the labels their places as shares of the range. plots/deidentified/'s copy is
    0.16.1's: x in years since the subject's first visit."""
    pytest.importorskip('matplotlib')
    from matplotlib.collections import LineCollection
    from mri_dicom_pipeline.plots import measure_timeline, style, timelines
    from mri_dicom_pipeline.summarize import longitudinal
    assert measure_timeline.year_x(day_of('2016-01-01')) == 2016.0
    assert measure_timeline.year_ticks(2005, 2023, 18) == list(range(2005, 2024))
    assert measure_timeline.year_ticks(2004, 2023, 19) == list(range(2004, 2024, 2))
    assert measure_timeline.year_ticks(2005, 2022, 18) == list(range(2005, 2023))  # the measure timeline's 18 labels
    assert measure_timeline.year_ticks(2004, 2022, 19) == list(range(2004, 2023, 2))
    found = longitudinal.lanes(calendar_scope(), ['T1'], 'master', True)
    plot = tables.timelines(found, ['T1'], ['included: All data', 'criteria: x'], '', 'master', True)
    assert timelines.year_range([plot]) == (2005, 2023)
    with style.context():
        copy, plain = timelines.page(plot, 0, ids=True), timelines.page(plot, 0)
        copy.canvas.draw()
        plain.canvas.draw()
    ax = copy.axes[0]
    assert ax.get_xlim() == (2005 + timelines.X_FROM * 18, 2005 + 18 * timelines.X_TO)
    assert ax.get_xlabel() == 'year' and [t.get_text() for t in ax.get_xticklabels()] == [
        str(y) for y in range(2005, 2024)]
    lanes_ = plot.data['lanes']  # a qualifies, then b and c, who do not
    rows = len(lanes_)
    y = {lane['subject']: rows - i for i, lane in enumerate(lanes_)}
    assert [x for x, _ in box_middles(copy)] == pytest.approx(sorted(
        measure_timeline.year_x(v['day']) for lane in lanes_ for v in lane['visits']), abs=1e-9)
    assert [(round(x, 9), row) for x, row in box_middles(plain)] == sorted(
        (round(v['x'], 9), y[lane['subject']]) for lane in lanes_ for v in lane['visits'])
    follow, chain_ = [c.get_segments() for c in ax.collections if isinstance(c, LineCollection)]
    a, b = lanes_[0], next(lane for lane in lanes_ if lane['subject'] == 'b')
    assert [tuple(point[0] for point in s) for s in chain_] == [
        tuple(measure_timeline.year_x(d) for d in a['chain_days'])]
    assert a['chain_days'] == (day_of('2005-03-01'), day_of('2022-11-30'))
    assert tuple(follow[0][:, 0]) == tuple(measure_timeline.year_x(d) for d in a['follow_days'])
    start = measure_timeline.year_x(b['follow_days'][0])  # one visit: the shortest line, from its date
    assert tuple(follow[lanes_.index(b)][:, 0]) == (start, start + timelines.STUB * 18)
    # The label places and the boxes' size are shares of the range: in inches as on the copy to share.
    texts = {t.get_text(): t.get_position()[0] for t in ax.texts}
    assert texts['a'] == 2005 + timelines.LABEL_X * 18 and texts['qualifies · 17.8 y'] == 2005 + 18 * timelines.RIGHT_X
    widths = {round(w, 3) for fig in (copy, plain) for boxes in timeline_boxes(fig).values() for w, *_ in boxes}
    assert len(widths) == 1
    # The copy to share: x in years since each subject's first visit, 0 to x_max (18), every second year.
    assert plain.axes[0].get_xlim() == (timelines.X_FROM * 18, 18 * timelines.X_TO)
    assert plain.axes[0].get_xlabel() == "years since the subject's first session"
    assert [t.get_text() for t in plain.axes[0].get_xticklabels()] == [str(k) for k in range(0, 19, 2)]
    # 19 years: every second year, from the first.
    wider = tables.timelines(longitudinal.lanes(calendar_scope('2004-12-31'), ['T1'], 'master', True), ['T1'], [], '',
                             'master', True)
    assert timelines.year_range([wider]) == (2004, 2023)
    with style.context():
        fig = timelines.page(wider, 0, ids=True)
        fig.canvas.draw()
    assert [t.get_text() for t in fig.axes[0].get_xticklabels()] == [str(y) for y in range(2004, 2024, 2)]


def test_every_timeline_of_a_run_shares_one_calendar_axis(tmp_path, monkeypatch):
    """0.17.0, through plots.write: timelines.pdf, a set's timeline (its visits from 2015 only) and the problem
    timeline (a held ZIP of 2024, after every visit) share plots/'s axis, 2005 to 2025, and the not-converted circle
    of a select folder sits at its date; plots/deidentified/'s keep their own x_max."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import measure_timeline, style, timelines
    from mri_dicom_pipeline.summarize import health, longitudinal
    scope = calendar_scope()
    found = longitudinal.build(None, 'master', (['included: x'], ['included: x']), scope, None, ['T1'], ['T1'], True,
                               problems=({'placed': {'b': {day_of('2024-02-01'): {'held'}}}, 'unplaced': 0}, None))
    drawn_ = [p for p in found if not p.skip]
    assert [p.name for p in drawn_] == ['timelines', 'timelines_modalities', 'timelines_problems', 'timelines_t1']
    assert health.problem_lanes(scope, {'b': {day_of('2024-02-01'): {'held'}}})[0]['follow_days'] == (
        day_of('2015-01-01'), day_of('2024-02-01'))
    saved, pdf = {}, style.save_pdf
    monkeypatch.setattr(style, 'save_pdf', lambda figures, path: (saved.update({
        f'{path.parent.name}/{path.name}': figures}), pdf(figures, path)))
    plots.write(tmp_path, found, 'draw')
    limits = {name: fig.axes[0].get_xlim() for name, (fig,) in saved.items()}
    assert {limits[f'plots/{p.name}.pdf'] for p in drawn_} == {
        (2005 + timelines.X_FROM * 20, 2005 + 20 * timelines.X_TO)}
    assert {limits[f'deidentified/{p.name}.pdf'] for p in drawn_} == {
        (timelines.X_FROM * p.data['x_max'], p.data['x_max'] * timelines.X_TO) for p in drawn_}
    # A select folder's visit not converted yet: its circle at its date.
    lane = with_days({'row': 1, 'subject': 'S1', 'group': '', 'follow': 1.0, 'chain': None, 'after': None,
                      'visits': [{'x': 0.0, 'not_ready': False, 'cells': ['filled']},
                                 {'x': 1.0, 'not_ready': True, 'cells': ['none']}]}, day_of('2016-03-03'))
    plot = tables.timelines([lane], ['T1'], [], '', 'derivative', False)
    with style.context():
        fig = timelines.page(plot, 0, ids=True)
    (circle,) = [line for line in fig.axes[0].get_lines() if line.get_marker() == 'o']
    assert list(circle.get_xdata()) == [measure_timeline.year_x(lane['visits'][1]['day'])]


def test_a_set_timeline_draws_only_the_visits_with_the_set():
    """0.17.0, on the real study's scale (summarize.longitudinal.build, master data): on every lane of every set's
    timeline, the visits drawn are the label's n (tables.visit_sets, as the scan_sets plot counts them), each of them
    with a filled T1 box (a 3D T1, as the set needs: the box fill and the sets agree), and the follow-up line runs from
    the first of them to the last, in both copies. x is still years since the subject's first visit in scope, so a
    lane may start after 0."""
    pytest.importorskip('matplotlib')
    from matplotlib.collections import LineCollection
    from mri_dicom_pipeline.plots import measure_timeline, style, timelines
    from mri_dicom_pipeline.summarize import data, longitudinal
    visits = [dict(v, status='described', counted=True) for v in real_scale_study()]
    scope = data.scope_of(visits)
    found = longitudinal.build(None, 'master', (['included: x'], ['included: x']), scope, None, ['T1', 'FLAIR'],
                               ['T1', 'FLAIR'], True)
    sets = {p.data['set']: p for p in found if p.data.get('set') and not p.skip}
    assert len(sets) == 7
    counts = dict(tables.scan_set_counts(visits))
    later = 0
    for key, name, *_ in tables.SCAN_SETS:
        plot = sets[name]
        assert len(plot.data['lanes']) == counts[key]['subjects']
        assert sum(len(lane['visits']) for lane in plot.data['lanes']) == counts[key]['visits']
        for lane in plot.data['lanes']:
            own = [v for v in scope[lane['row'] - 1]['visits'] if key in tables.visit_sets(v)]
            assert [v['day'] for v in lane['visits']] == [v['day'] for v in own] and len(own) == lane['set_visits']
            assert all(v['cells'][0] == 'filled' for v in lane['visits']), (name, lane['row'])
            assert (lane['follow_from'], lane['follow']) == (lane['visits'][0]['x'], lane['visits'][-1]['x'])
            assert lane['follow_days'] == (lane['visits'][0]['day'], lane['visits'][-1]['day'])
            later += lane['follow_from'] > 0
    assert later > 10  # lanes starting after 0
    plot = sets['3D T1 + FLAIR']
    for ids in (False, True):
        with style.context():
            fig = timelines.page(plot, 0, ids)
        follow = next(c for c in fig.axes[0].collections if isinstance(c, LineCollection)).get_segments()
        middles = box_middles(fig)
        for i, lane in enumerate(plot.data['lanes'][:timelines.LANES]):
            row = len(plot.data['lanes'][:timelines.LANES]) - i
            xs = [measure_timeline.year_x(v['day']) if ids else v['x'] for v in lane['visits']]
            assert sorted({round(x, 9) for x, y in middles if y == row}) == sorted({round(x, 9) for x in xs})
            assert follow[i][0][0] == pytest.approx(xs[0]) and follow[i][1][0] == pytest.approx(
                max(xs[-1], xs[0] + timelines.STUB * (fig.axes[0].get_xlim()[1] - fig.axes[0].get_xlim()[0])
                    / (timelines.X_TO - timelines.X_FROM)))


def test_the_span_panel_title_fits_on_one_line():
    """0.17.0: the measure_pairs span panel counts "at least": its bins are any, 1+ y, 2+ y and 5+ y, and its title,
    "Years apart, at <main window> d", is one line, in the narrowest panel the options allow (four windows, none of
    them a sensitivity window: nine bins beside it), with no text overlapping another. Until 0.16.1 it ("Span at 90 d,
    earlier to later visit") wrapped before "visit"."""
    pytest.importorskip('matplotlib')
    for m, main in ((made_up_counts(4, 100, 999), 90),
                    (made_up_counts(5, 1000, 9999, windows='365,45,120,400', min_years='1,3,5,10'), 365)):
        for plot in tables.measure_pairs(m, ['included: All data'], 'scope'):
            assert [r['bin'] for r in plot.rows if r['panel'] == 'span'] == list(describe.SPAN_STEPS)
            fig = drawn(plot)
            title = fig.axes[1].get_title(loc='left')
            assert title == f'Years apart, at {main} d' and '\n' not in title, (plot.name, title)
            assert_texts_clear(fig, plot.name)


# ---- 0.24.1: the polish after the real-data check of 0.24.0 ---------------------------------------------------------

def test_no_lead_repeats_a_count_of_the_included_line():
    """0.24.1: a lead whose count is, by construction, the Included line's own (the study's sessions or subjects, on
    the master data and on a select folder) no longer gives it: modality_combinations ("A session counts ..."),
    scan_sets ("A session has a set ..."), select_outcomes (its evaluated sessions), and overview and funnel
    ("Subjects in scope"); the chain copy of modality_combinations has its count in its scope only. The counts that
    can differ stay: each modality's in scan_quality, the gaps', the chain plots' scope and the funnel's steps."""
    from mri_dicom_pipeline.summarize import summary
    visits = real_scale_study()
    days = {}
    for v in visits:
        days.setdefault(v['subject'], []).append(v['day'])
    subjects, sessions = len(days), len(visits)
    several = sum(len(d) > 1 for d in days.values())
    assert several < subjects
    chained = visits[:300]
    scope = f"the 300 chain sessions of the {len({v['subject'] for v in chained})} subjects who qualify now"
    names = ['T1', 'FLAIR', 'DWI']
    for head, chosen in (([summary.included_line('All data', subjects, sessions)], False),
                         ([summary.included_line('cohort_a cohort', subjects, sessions), 'Select: x'], True)):
        found = tables.study_plots(visits, names, head, '', chosen=chosen) + tables.chain_plots(
            chained, names, head + ['Criteria: x'], scope, '', chosen=chosen)
        leads = {}
        for plot in found:
            lines = plot.subtitle.split('\n')
            assert lines[:len(head)] == head, plot.name
            leads[plot.name] = '\n'.join(line for line in lines[len(head):] if line != 'Criteria: x')
            assert f'{subjects} subject' not in leads[plot.name] and f'{sessions} session' not in leads[plot.name], \
                (chosen, plot.name)
        assert leads['modality_combinations'].startswith('A session counts in every bar whose modalities it has (')
        assert leads['chain_modality_combinations'].startswith('A session counts in every bar ')
        assert leads['chain_modality_combinations'].endswith(f'its scan set. · {scope}')  # 0.26.0: the lead's period
        assert leads['scan_sets'].startswith('A session has a set when it has a 3D T1 and an acquisition')
        with_t1 = sum(bool(v['modalities'].get('T1')) for v in visits)
        assert f'· {with_t1} T1, ' in leads['scan_quality']
        assert leads['gaps'] == f'{sessions - subjects} gaps in {several} subjects with two or more sessions'
    head = [summary.included_line('cohort_a cohort', 35, 140), 'Select: x']
    outcomes = tables.select_outcomes({'evaluated': 140, 'not_ready': 3, 'outside': None,
                                       'roles': [('T1', Counter(selected=130, missing=10))]}, head,
                                      ['selected', 'missing'])
    assert outcomes.subtitle.split('\n')[2:] == ['3 sessions not ready (source_not_ready) not in the bars']
    criteria = head + ['Criteria: x']
    overview = tables.overview(lanes(), criteria)  # 35 subjects in scope
    assert overview.subtitle.split('\n')[3:] == [
        "Subjects in scope, one thin row each, grouped by result, then by span; x is years since the subject's first "
        "session"]
    funnel = tables.funnel(35, Counter({'no_qualifying_visit': 5, 'too_few_visits': 10}), 12, 15, 2, '', '', criteria)
    assert funnel.subtitle.split('\n')[3:] == [
        'Subjects in scope, 30 with a qualifying session, 12 qualify now, up to 15 after review']
    assert funnel.rows[0] == {'step': 'subjects in scope', 'subjects': 35}  # the table and the bar keep it


def test_the_folded_gap_bin_stands_alone_on_the_years_axis():
    """0.24.1: with the gaps past 10 years folded into one bin, the whole-year ticks stop at 9, so the bin's "10+"
    stands alone (0.24.0 drew a "10" at the bin's left edge, 0.04 years from it: "1010+"). Drawn at the real study's
    scale with one subject's two gaps past 10 years, for the study's gaps and the qualifying gaps with a window; no
    text overlaps another. Without the fold every whole year keeps its tick."""
    pytest.importorskip('matplotlib')
    visits = real_scale_study() + [visit('S001', day, {'T1': ['x']}) for day in (0, 4000, 8200)]
    days = [sorted({v['day'] for v in visits if v['subject'] == s}) for s in sorted({v['subject'] for v in visits})]
    head = ['Included: All data; 131 subjects with 984 sessions']
    for plot in (tables.visit_gaps(visits, head, ''), tables.qualifying_gaps(days, 273, 457, '9m to 15m', head)):
        assert [r for r in plot.rows if r['kind'] == 'bin'][-1] == {'kind': 'bin', 'from_months': 120,
                                                                     'to_months': '', 'gaps': 2}, plot.name
        fig = drawn(plot)
        ax = fig.axes[0]
        assert [t.get_text() for t in ax.get_xticklabels()] == [str(y) for y in range(10)] + ['10+'], plot.name
        ticks = [float(x) for x in ax.get_xticks()]
        assert ticks[:-1] == list(range(10)) and ticks[-1] == pytest.approx(121 / 12 - 0.5 / 12), plot.name
        assert_texts_clear(fig, plot.name)
    plain = tables.visit_gaps(real_scale_study(), head, '')
    end = ([r for r in plain.rows if r['kind'] == 'bin'][-1]['from_months'] + 1) / 12
    assert end == 2 and [t.get_text() for t in drawn(plain).axes[0].get_xticklabels()] == ['0', '1', '2']


def test_a_share_at_100_percent_stays_inside_the_protocols_figure():
    """0.24.1: one modality whose units are all one family drew its "100%" past the figure's right edge (0.23.0 and
    0.24.0; 100.5% of the width). Every panel's x axis now runs past 100, all alike, just far enough for each share to
    end SHARE_EDGE_PX inside the figure; the bars keep the table's percents. The same with three modalities, the last,
    at the figure's right, at 100%. A figure whose shares fit keeps its axes at 0 to 100, as before."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import draw
    head = ['Included: All data; 130 subjects with 981 sessions']
    one = tables.protocols(real_scale_study(), ['T1'], head, '')  # every acquisition's family is x
    assert [(r['family'], r['percent']) for r in one.rows] == [('x', 100.0)]
    three = tables.protocols([visit(f'S{k:03d}', 0, {'T1': ['A' if k % 3 else 'B'], 'FLAIR': ['A', 'B'], 'DWI': ['D']})
                              for k in range(60)], ['T1', 'FLAIR', 'DWI'], head, '')
    assert [(r['modality'], r['percent']) for r in three.rows] == [('T1', 66.7), ('T1', 33.3), ('FLAIR', 50.0),
                                                                    ('FLAIR', 50.0), ('DWI', 100.0)]
    for plot in (one, three):
        fig = drawn(plot)
        assert_texts_clear(fig, plot.name)
        renderer = fig.canvas.get_renderer()
        shares = [t for ax in fig.axes for t in ax.texts if t.get_text().endswith('%')]
        assert len(shares) == len(plot.rows)
        assert max(t.get_window_extent(renderer).x1 for t in shares) <= fig.bbox.x1 - draw.SHARE_EDGE_PX + 0.5
        assert len({ax.get_xlim() for ax in fig.axes}) == 1
        assert [round(b.get_width(), 6) for b in bars(fig)] == [r['percent'] for r in plot.rows]
    assert drawn(one).axes[0].get_xlim()[1] > 100
    fits = drawn(tables.protocols(study(), ['T1', 'FLAIR', 'DWI'], head, ''))
    assert {ax.get_xlim() for ax in fits.axes} == {(0.0, 100.0)}
