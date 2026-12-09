"""The plots (0.10.0): the pure tables of plots/tables.py, and the drawing, which must show exactly its table.

The study plots take synthetic visit records built here; the cohort plots take lanes and day lists. The drawing tests
need matplotlib (the plots extra) and skip without it.
"""
from collections import Counter
from datetime import date, timedelta
import random

import pytest

from mri_dicom_pipeline import describe, plots
from mri_dicom_pipeline.cohort import chain
from mri_dicom_pipeline.plots import tables

from test_cohort import brute_force

START = date(2015, 1, 1).toordinal()


def visit(subject, day, modalities, scanner='GE 3 T', quality='3D <=1.0 mm'):
    """A visit record: modalities {name: [family, ...]}."""
    return {'subject': subject, 'day': START + day, 'year': date.fromordinal(START + day).year, 'scanner': scanner,
            'modalities': {m: [{'quality': quality, 'family': f} for f in families]
                           for m, families in modalities.items()}}


def test_quality_bins_and_their_limits():
    q = describe.quality_bin
    assert q('3D', 1.0) == q('3D', 1.0000005) == q('3D', 0.5) == '3D <=1.0 mm'
    assert q('3D', 1.00001) == q('3D', 1.3) == q('3D', 1.3000005) == '3D <=1.3 mm'
    assert q('3D', 1.31) == q('3D', 6.0) == '3D coarser'
    assert q('2D', 0.5) == q('2D', 9.0) == q('2D', None) == '2D'
    assert q(None, 1.0) == q('', 1.0) == q('3D', None) == 'unknown'
    assert describe.best_quality(['2D', 'unknown', '3D coarser']) == '3D coarser'
    assert describe.best_quality([]) == 'unknown'
    assert describe.largest_side('0.94x0.94x1.20') == 1.2 and describe.largest_side('') is None
    assert describe.largest_side('1x1') is None


def test_scanner_and_field_labels():
    assert describe.scanner_label(3.0, 'SIEMENS') == 'SIEMENS 3 T'
    assert describe.scanner_label(15000, 'GE') == 'GE 1.5 T'  # gauss
    assert describe.scanner_label(2.89, 'GE') == 'GE 3 T'
    assert describe.scanner_label(4.7, 'GE') == 'GE 4.7 T'
    assert describe.scanner_label(None, 'GE') == 'GE, field unknown'
    assert describe.scanner_label(3.0, None) == 'unknown 3 T'
    assert describe.scanner_label(None, None) == describe.scanner_label('', '') == 'unknown'
    assert describe.field_label('2.89') == describe.field_label(3) == '3 T'


def test_visit_and_span_bins_at_their_edges():
    assert describe.SPAN_LIMITS == tuple(chain.bound_days(y * chain.UNIT_DAYS['y'], True) for y in (1, 2, 5)) == \
        (365, 730, 1826)
    assert [describe.span_bin(d) for d in (0, 364, 365, 729, 730, 1825, 1826)] == [
        '<1 y', '<1 y', '1-2 y', '1-2 y', '2-5 y', '2-5 y', '5+ y']
    assert [describe.visits_bin(n) for n in (1, 4, 5, 9)] == ['1', '4', '5+', '5+']
    assert describe.MODALITY_ORDER[0] == 'T1' and describe.MODALITY_ORDER[-1] == 'LOCALIZER'


def test_years_run_from_the_first_to_the_last_with_empty_years():
    visits = [visit('a', 0, {'T1': ['T1_3D_IRGRE']}), visit('b', 3 * 366, {'FLAIR': ['FLAIR_3D']})]
    plot = tables.modalities_by_year(visits, ['T1', 'FLAIR'], [], 'scope')
    assert [(r['modality'], r['year'], r['visits'], r['with_modality'], r['percent']) for r in plot.rows] == [
        ('T1', 2015, 1, 1, 100.0), ('T1', 2016, 0, 0, ''), ('T1', 2017, 0, 0, ''), ('T1', 2018, 1, 0, 0.0),
        ('FLAIR', 2015, 1, 0, 0.0), ('FLAIR', 2016, 0, 0, ''), ('FLAIR', 2017, 0, 0, ''),
        ('FLAIR', 2018, 1, 1, 100.0)]
    assert tables.modalities_by_year([], ['T1'], [], 'scope').skip == 'no visit'


def test_combinations_are_cut_to_the_most_common_with_their_total():
    names = ['T1', 'T2', 'FLAIR', 'DWI']
    visits = []
    for k in range(16):  # every subset of 4 modalities, the subset with k's bits k + 1 times
        listed = {m: ['x'] for i, m in enumerate(names) if k >> i & 1}
        visits += [visit(f's{k}', 0, listed)] * (k + 1)
    plot = tables.combinations(visits, names, [], 'scope', every=True)
    assert len(plot.rows) == 9 and plot.rows[-1] == {'combination': 'total', 'visits': 136, 'combinations': 16}
    assert [r['visits'] for r in plot.rows[:8]] == list(range(16, 8, -1))
    assert plot.rows[0]['combination'] == 'T1+T2+FLAIR+DWI'
    assert 'the 8 most common of 16 combinations of the 4 modalities present' in plot.subtitle
    few = tables.combinations([visit('a', 0, {'T1': ['x']}), visit('b', 0, {})], ['T1', 'FLAIR'], [], 'scope')
    assert [(r['combination'], r['visits']) for r in few.rows] == [('T1', 1), ('none', 1), ('total', 2)]
    assert 'the 2 combinations of T1 and FLAIR in these visits' in few.subtitle


def test_protocols_and_scanners_fold_into_other_with_ties_by_name():
    families = {'T1': ['A', 'A', 'A', 'B', 'B', 'C', 'D', 'E', 'F', 'G']}
    plot = tables.protocols([visit('a', 0, families)], ['T1'], [], 'scope')
    assert [(r['family'], r['units'], r['percent']) for r in plot.rows] == [
        ('A', 3, 30.0), ('B', 2, 20.0), ('C', 1, 10.0), ('D', 1, 10.0), ('E', 1, 10.0), ('other', 2, 20.0)]
    scanners = ['GE 3 T'] * 3 + ['SIEMENS 3 T'] * 2 + ['A 1.5 T', 'B 1.5 T', 'C 1.5 T', 'D 1.5 T']
    plot = tables.scanners_by_year([visit(str(i), 0, {}, scanner=s) for i, s in enumerate(scanners)], [], 'scope')
    assert [(r['scanner'], r['visits']) for r in plot.rows] == [
        ('GE 3 T', 3), ('SIEMENS 3 T', 2), ('A 1.5 T', 1), ('B 1.5 T', 1), ('other', 2)]
    assert 'past 4 scanners, the rest are other' in plot.subtitle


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
        ('subjects in scope', 100), ('with a qualifying visit', 90), ('with 2+ qualifying visits', 70),
        ('with each gap 9m to 15m', 40), ('spanning at least 2y', 35), ('qualify now', 35),
        ('up to, after review', 40)]
    plot = tables.funnel(100, Counter({'no_qualifying_visit': 10}), 90, 92, 1, '', '', [])
    assert [r['step'] for r in plot.rows] == ['subjects in scope', 'with a qualifying visit', 'qualify now',
                                              'up to, after review']
    assert plot.rows[1]['subjects'] == plot.rows[2]['subjects'] == 90
    assert tables.funnel(0, Counter(), 0, 0, 1, '', '', []).skip == 'no subject in scope'


def test_sensitivity_counts_match_a_brute_force_search():
    rng = random.Random(20261208)
    day_lists = [sorted(rng.sample(range(0, 2500), rng.randint(0, 6))) for _ in range(60)]
    lo, hi, n_min = 150, 600, 2
    now = sum(brute_force(d, n_min, lo, hi, 0)[0] is not None for d in day_lists)
    plot = tables.sensitivity(day_lists, n_min, lo, hi, None, None, now, [], '5m to 20m')
    lines = [r for r in plot.rows if r['kind'] == 'line']
    assert lines[0]['min_span_years'] == 0 and lines[1]['min_span_years'] == 0.25
    assert lines[-1]['min_span_years'] * 365.25 >= max(d[-1] - d[0] for d in day_lists if d)
    for r in lines:
        assert r['min_span_days'] == chain.bound_days(r['min_span_years'] * 365.25, True)
        for n in (2, 3, 4):
            if f'visits_{n}' in r:
                assert r[f'visits_{n}'] == sum(brute_force(d, n, lo, hi, r['min_span_days'])[0] is not None
                                               for d in day_lists), (r, n)
    marker = plot.rows[-1]
    assert marker == {'kind': 'marker', 'min_span_years': 0.0, 'min_span_days': 0, 'visits_2': now}
    assert lines[0]['visits_2'] == now
    assert 'marker: no --min-span' in plot.subtitle
    assert tables.sensitivity([[1], []], 1, 0, None, None, None, 1, [], '').skip == \
        'no subject has two qualifying visits'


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


def lanes():
    rng = random.Random(9)
    found = []
    for row in range(1, 36):
        follow = round(rng.uniform(0, 5), 2)
        group = tables.GROUPS[row % len(tables.GROUPS)]
        chain_ = (0.0, round(follow * 0.8, 2)) if group == 'qualifies' else None
        after = (0.0, follow) if group in ('qualifies', 'after review') else None
        found.append({'row': row, 'group': group, 'follow': follow, 'chain': chain_, 'after': after,
                      'visits': [{'x': 0.0, 'not_ready': False, 'cells': ['filled', 'outline']},
                                 {'x': follow, 'not_ready': row % 3 == 0, 'cells': ['empty', 'filled']}]})
    return found


def all_plots():
    visits = study()
    found = tables.study_plots(visits, ['T1', 'FLAIR', 'DWI'], [], 'scope', every=True)
    days = [sorted({v['day'] for v in visits if v['subject'] == f's{s}'}) for s in range(40)]
    found_lanes = lanes()
    found += [tables.overview(found_lanes, ['select: x', 'cohort: y']),
              tables.funnel(35, Counter({'no_qualifying_visit': 5, 'too_few_visits': 10}), 12, 15, 2, '', '', []),
              tables.sensitivity(days, 2, 0, None, 365, '1y', 20, [], ''),
              tables.qualifying_gaps(days, 273, 457, '9m to 15m', []),
              tables.timelines(found_lanes, ['T1', 'FLAIR'], ['select: x', 'cohort: y'], '')]
    found[-2].name = 'qualifying_gaps'  # cohort's gaps beside summarize's, here only
    return found


def drawn(plot):
    from mri_dicom_pipeline.plots import draw, style
    with style.context():
        return draw.DRAW[plot.kind](plot)


def bars(fig):
    from matplotlib.patches import Rectangle
    return [p for ax in fig.axes for p in ax.patches if isinstance(p, Rectangle) and p.get_gid() != 'window']


def test_the_table_is_what_is_drawn():
    pytest.importorskip('matplotlib')
    for plot in all_plots():
        if plot.kind == 'timelines':
            continue
        fig = drawn(plot)
        rows = plot.rows
        if plot.kind == 'years':
            assert [round(b.get_height(), 6) for b in bars(fig)] == [r['percent'] for r in rows if r['percent'] != '']
        elif plot.kind == 'combinations':
            assert [b.get_height() for b in bars(fig)] == [r['visits'] for r in rows[:-1]]
        elif plot.kind == 'quality':
            assert [round(b.get_width(), 6) for b in bars(fig)] == [r['percent'] for r in rows if r['percent']]
        elif plot.kind == 'protocols':
            assert [round(b.get_width(), 6) for b in bars(fig)] == [r['percent'] for r in rows]
        elif plot.kind == 'stacked_years':
            names = list(dict.fromkeys(r['scanner'] for r in rows))
            assert [b.get_height() for b in bars(fig)] == [r['visits'] for n in names for r in rows
                                                           if r['scanner'] == n]
        elif plot.kind == 'two_panels':
            assert [b.get_height() for b in bars(fig)] == [r['subjects'] for r in rows]
        elif plot.kind == 'gaps':
            assert [b.get_height() for b in bars(fig)] == [r['gaps'] for r in rows if r['kind'] == 'bin']
        elif plot.kind == 'funnel':
            steps = rows[:-2]
            widths = [b.get_width() for b in bars(fig)]
            assert widths[:len(steps)] == [r['subjects'] for r in steps]
            assert widths[len(steps):] == [rows[-1]['subjects'] - rows[-2]['subjects']]
        elif plot.kind == 'sensitivity':
            lines = [r for r in rows if r['kind'] == 'line']
            drawn_lines = [line for line in fig.axes[0].get_lines() if len(line.get_xdata()) > 1]
            keys = [c for c in plot.columns if c.startswith('visits_') and lines[0].get(c, '') != '']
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
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import style, timelines
    plot = next(p for p in all_plots() if p.kind == 'timelines')
    order = [lane['row'] for lane in plot.data['lanes']]
    groups = [lane['group'] for lane in plot.data['lanes']]
    assert groups == sorted(groups, key=['qualifies', 'after review'].index) and order == sorted(
        order, key=lambda r: (groups[order.index(r)] != 'qualifies', r))
    assert timelines.page_count(plot) == 1
    plot.data['lanes'] = plot.data['lanes'] * 7  # 84 lanes: pages of 30, 30 and 24
    assert timelines.page_count(plot) == 3
    with style.context():
        texts = style.figure_text(timelines.page(plot, 2))
    assert [t for t in texts if t.startswith('row ')] == [f"row {lane['row']}" for lane in plot.data['lanes'][60:]]
    assert 'Subject timelines: page 3 of 3' in texts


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
    assert 'plots/timelines.pdf' in first and b'/CreationDate' not in first['plots/timelines.pdf']
    assert len([name for name in first if name.endswith('.png')]) == 12


def test_the_summary_line_names_skipped_plots_once_per_reason():
    found = tables.scans_plots([], ['T1'], [], 'scope', 'no subject qualifies now', True)
    assert plots.summary_line(found, 'draw') == "Plots: none drawn, their tables are in tables/; skipped: the " \
                                                "cohort's scans (no subject qualifies now)"
    assert plots.summary_line(found, 'no_plots', ['FLAIR not plotted']) == \
        'Plots: not drawn (--no-plots); their tables are in tables/; FLAIR not plotted'
    assert plots.summary_line(found, 'missing') == plots.SKIPPED == 'plots skipped: install mri-dicom-pipeline[plots]'
    assert plots.summary_line(found, 'dry_run') == 'Plots: not drawn (dry run)'
    timeline = tables.timelines(lanes(), ['T1'], [], '')
    assert plots.summary_line([timeline], 'draw', pages=2) == \
        'Plots: 2 written in plots/ (timelines.pdf: 2 pages), with their tables in tables/'


def test_a_study_spanning_years_is_drawn_in_one_figure_per_plot():
    """A long study: 11 modalities wrap into rows of small multiples, and the gaps fold past 120 months."""
    pytest.importorskip('matplotlib')
    names = [m for m in describe.MODALITY_ORDER if m != 'LOCALIZER'][:11]
    visits = [visit('a', 0, {m: ['x'] for m in names}), visit('a', 4500, {m: ['y'] for m in names})]
    found = tables.study_plots(visits, names, [], 'scope', every=True)
    assert found[-1].rows[-1]['from_months'] == 120 and found[-1].rows[-1]['gaps'] == 1
    fig = drawn(found[0])
    assert len(fig.axes) == 11
    assert fig.get_figwidth() == 10 and fig.dpi == 150
    for plot in found:
        assert drawn(plot).get_figwidth() == 10
    assert date.fromordinal(START + 4500) - date.fromordinal(START) == timedelta(days=4500)
