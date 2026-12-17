"""The owner's plot requests of 0.26.0: more room between a panel's letter and its title; measure_pairs' subtitle, a
line per panel; modality_combinations' shorter lead; sessions_follow_up to 20+, its panels stacked, and the new
sessions_at_least; the In this plot line of every timeline; and the timeline of the reference CSV's sessions not
processed yet (summarize.listed), with its summary line and data/listed_sessions.csv.

The figures are drawn at the real study's scale (test_plots.real_scale_study, and long_study for the 20+ bins), and
no drawn text may overlap another or leave the figure (test_plots.assert_texts_clear). The drawing tests need
matplotlib and skip without it.
"""
from collections import Counter
from datetime import date
import random
from types import SimpleNamespace

import pytest

from mri_dicom_pipeline import describe
from mri_dicom_pipeline.plots import tables
from mri_dicom_pipeline.summarize import data, health, listed, longitudinal, measure, study, summary

from test_plots import assert_texts_clear, contrast_ratio, drawn, made_up_counts, real_scale_study, record

HEAD = [summary.included_line('All data', 130, 981)]


# ---- 1. the letter stays, the title moves four spaces right ----------------------------------------------------------

def letters_and_titles(fig):
    """[(letter, its extent, its title's extent)] of a drawn figure: each title the text on the letter's line that
    starts nearest right of it."""
    from matplotlib.text import Text
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    texts = [t for t in fig.findobj(Text) if t.get_text()]
    found = []
    for letter in (t for t in texts if t.get_gid() == 'letter'):
        box = letter.get_window_extent(renderer)
        after = [t.get_window_extent(renderer) for t in texts if t.get_gid() != 'letter'
                 and 0 <= t.get_window_extent(renderer).x0 - box.x1 <= 80
                 and abs(t.get_window_extent(renderer).y1 - box.y1) < 3]
        found.append((letter, box, min(after, key=lambda b: b.x0)))
    return found


def test_the_title_moves_four_spaces_right_and_the_letter_stays(monkeypatch):
    """Every lettered figure (test_session_wording's, at the real scale and the widest options, and measure_pairs with
    a 3-digit main window among four), drawn as 0.24.1 drew it (no spaces) and as 0.26.0 does: each letter where it
    was; each title four spaces of its font further right, or less where that would end it past the figure's right
    edge (TITLE_EDGE_PX inside), or on measure_pairs past its panel, to which its title wraps; never left of 0.24.1's
    place. Most titles take the whole move; the span title of the narrowest measure_pairs panel less."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import draw, style
    from test_session_wording import lettered_plots
    full_moves = reduced = 0
    found = lettered_plots() + tables.measure_pairs(
        made_up_counts(5, 1000, 9999, windows='365,45,120,400', min_years='1,3,5,10'), HEAD, '')[:2]
    with style.context():
        for plot in found:
            if not plot.data.get('letters'):
                continue
            monkeypatch.setattr(draw, 'TITLE_SPACES', 0)
            before = letters_and_titles(draw.DRAW[plot.kind](plot))
            monkeypatch.undo()
            fig = draw.DRAW[plot.kind](plot)
            after = letters_and_titles(fig)
            assert len(before) == len(after) == len(plot.data['letters']), plot.name
            right = fig.bbox.x1 - draw.TITLE_EDGE_PX
            for (letter, old, old_title), (_, new, new_title) in zip(before, after):
                assert abs(new.x0 - old.x0) < 0.5 and abs(new.y0 - old.y0) < 0.5, (plot.name, letter.get_text())
                spaces = draw.spaces_inches(fig, letter.get_fontsize()) * fig.dpi
                shift = new_title.x0 - old_title.x0
                assert -0.5 <= shift <= spaces + 0.5, (plot.name, letter.get_text(), shift, spaces)
                if shift >= spaces - 0.5:
                    full_moves += 1
                    continue
                reduced += 1
                limits = [right] + [ax.get_window_extent().x1 for ax in fig.axes if plot.kind == 'grouped_steps'
                                    and abs(ax.get_window_extent().x0 - new.x0) < 2]
                assert new_title.x1 >= min(limits) - 1.5, (plot.name, letter.get_text())
            assert_texts_clear(fig, plot.name)
    assert full_moves > 40 and reduced >= 1


def test_the_gap_is_four_spaces_wider_and_less_at_the_edge():
    """letter_gap: LETTER_GAP_PT and four spaces' width, in points, for a title with room; only the part of the spaces
    that keeps it TITLE_EDGE_PX inside the figure's right edge (or inside right_in); and LETTER_GAP_PT, 0.24.1's gap,
    for a title too long for any."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import draw, style
    fig = style.figure(2.0)
    spaces = draw.spaces_inches(fig, 9.5)
    assert 0.1 < spaces < 0.25  # four spaces of 9.5 pt DejaVu Sans: about 12 points
    full = draw.LETTER_GAP_PT + spaces * 72
    assert draw.letter_gap(fig, 'A', 'sessions per subject', 9.5, 0.8) == pytest.approx(full)
    letter_in = draw._text_inches(fig, 'A', 9.5, 'bold')[0]
    title = 'years from first to last session'
    title_in = draw._text_inches(fig, title, 9.5)[0]
    limit = style.WIDTH_IN - draw.TITLE_EDGE_PX / style.DPI
    # a title whose letter starts where the whole gap would end it half the spaces past the limit
    left = limit - (letter_in + draw.LETTER_GAP_PT / 72 + title_in) - spaces / 2
    gap = draw.letter_gap(fig, 'A', title, 9.5, left)
    assert gap == pytest.approx(draw.LETTER_GAP_PT + spaces / 2 * 72)
    assert left + letter_in + gap / 72 + title_in == pytest.approx(limit)
    assert draw.letter_gap(fig, 'A', title * 10, 9.5, 0.8) == draw.LETTER_GAP_PT
    room = 0.8 + letter_in + draw.LETTER_GAP_PT / 72 + 0.01 + title_in  # a panel's edge: 0.01 in past 4 pt
    assert draw.letter_gap(fig, 'A', title, 9.5, 0.8, right_in=room) == pytest.approx(draw.LETTER_GAP_PT + 0.72)
    assert draw.letter_gap(fig, 'A', title, 9.5, 0.8, right_in=room - 0.05) == draw.LETTER_GAP_PT


# ---- 2. measure_pairs: a line per panel ------------------------------------------------------------------------------

PAIRS_LEAD = 'Two MRI sessions with the scan set: the later session requires a test within the time window'


def test_measure_pairs_has_a_lead_and_a_line_per_panel():
    """The subtitle after the head lines: the lead, then A, B and C, each by its letter; B with the side's words for
    --measure-side before or after, none for either; the measure's name and the main window filled in. summary.txt's
    rule keeps measure_rule's words, and measure_spans' subtitle is unchanged. Drawn at the real scale with every
    side, no text overlaps another."""
    shown = []
    for side, words in (('either', ''), ('before', ', on or before it'), ('after', ', on or after it')):
        m = made_up_counts(7, 100, 999, name='SDMT', side=side)
        pairs = tables.measure_pairs(m, HEAD, '')
        assert len(pairs) == 7
        shown.append(pairs[1])
        for plot in pairs:
            assert plot.subtitle.split('\n') == HEAD + [
                PAIRS_LEAD,
                'A: every subject, then those with 1+ to 5+ sessions with the scans; no test is needed',
                f'B: subjects whose later session has an SDMT test within 90 days{words}, by the years between the '
                'two sessions',
                'C: the same pairs at each test window, at any time span; 90 days, the main window, is shaded and '
                'equals B\'s "any"'], (side, plot.name)
            assert plot.data['letters'] == {'funnel': 'A', 'span': 'B', 'windows': 'C'}
        for plot in tables.measure_spans(m, HEAD, ''):  # unchanged: one lead line, no letter
            assert len(plot.subtitle.split('\n')) == 2 and plot.subtitle.split('\n')[1].startswith(
                'two MRI sessions with the scans, ')
    other = tables.measure_pairs(made_up_counts(8, 1, 9, name='MoCA', windows='45,90', side='after'), HEAD, '')
    assert other[0].subtitle.split('\n')[3] == 'B: subjects whose later session has a MoCA test within 45 days, ' \
        'on or after it, by the years between the two sessions'
    assert [tables.article(name) for name in ('SDMT', 'MMSE', 'MoCA', 'score', 'UPDRS', 'eGFR', 'HVLT', 'BVMT')] == [
        'an', 'an', 'a', 'a', 'a', 'an', 'an', 'a']
    pytest.importorskip('matplotlib')
    for plot in shown:
        assert_texts_clear(drawn(plot), plot.name)


def test_the_summarys_measure_block_keeps_measure_rules_words():
    """summary.txt's rule line is measure_rule's, as in 0.24.1: no panel letter, the window in words."""
    from test_measure import matched, random_study
    result = matched(*random_study(13, subjects=60), name='SDMT', side='before')
    block = summary._measure({'read': measure.read_counts(result), 'counts': measure.counts(result)})
    start = next(k for k, line in enumerate(block) if line.startswith('  rule'))
    end = next(k for k in range(start + 1, len(block)) if not block[k].startswith(' ' * 18))
    rule = ' '.join(' '.join(block[start:end]).split())
    assert rule.startswith('rule a test within the window of the later session, on or before it; both sessions have '
                           'the scans; the earlier session is the subject\'s first with them and needs no test')
    assert PAIRS_LEAD not in '\n'.join(block)


# ---- 3. modality_combinations: the shorter lead ----------------------------------------------------------------------

COMBINATION_LEAD = (
    'A session counts in every bar whose modalities it has (at least one acquisition of each). All 3D: every modality '
    'of the bar that can be 3D has a 3D acquisition (DWI never does, so its bar needs only T1 and FLAIR in 3D); an '
    'unknown acquisition type counts as 2D. The first two parts of a bar are the sessions with its scan set.')


def test_modality_combinations_has_the_shorter_lead():
    """The study's and the chain copy's lead, word for word; the chain copy's scope after it. On a select folder,
    "chosen scan" for "acquisition" where 0.24.1 said so, "acquisition type" kept, and a set left out after the lead.
    No number changes."""
    visits = real_scale_study()
    plot = tables.modality_combinations(visits, HEAD, '')
    assert plot.subtitle == '\n'.join(HEAD + [COMBINATION_LEAD])
    scope = 'the 300 chain sessions of the 40 subjects who qualify now'
    chain = tables.chain_plots(visits[:300], ['T1', 'FLAIR'], HEAD + ['Criteria: x'], scope, '')[0]
    assert chain.subtitle.split('\n')[2] == f'{COMBINATION_LEAD} · {scope}'
    chosen = tables.modality_combinations(visits, HEAD, '', chosen=True,
                                          skipped={'t1_flair_qsm': 'select did not list QSM'})
    assert chosen.subtitle.split('\n')[1] == COMBINATION_LEAD.replace(
        'one acquisition of each', 'one chosen scan of each').replace('has a 3D acquisition', 'has a 3D chosen scan') \
        + ' T1 + FLAIR + QSM not counted: select did not list QSM'
    assert 'an unknown acquisition type counts as 2D' in chosen.subtitle
    assert [r['sessions'] for r in plot.rows] == [r['sessions'] for r in tables.modality_combinations(visits, [], '')
                                                  .rows]
    pytest.importorskip('matplotlib')
    assert_texts_clear(drawn(plot), plot.name)


# ---- 4. sessions_follow_up to 20+, stacked; sessions_at_least --------------------------------------------------------

def long_study():
    """real_scale_study's visits and 24 subjects followed longer: 16 to 25 sessions each, over 1 to 24 years, so every
    bin to 20+ fills."""
    visits = real_scale_study()
    for k in range(24):
        n, years = 16 + k % 10, k + 1
        for i in range(n):
            visits.append(record(f'L{k:03d}', round(i * years * 365.25 / (n - 1)), T1=['3D'], FLAIR=['2D']))
    return visits


def test_the_long_bins_and_their_edges():
    """describe's 20+ bins beside the 10+ ones, which the summary and the scan sets keep."""
    assert describe.LONG_VISIT_BINS == tuple(str(n) for n in range(1, 20)) + ('20+',)
    assert describe.LONG_FOLLOW_LABELS[:3] == ('1 session', '<1 y', '1-2 y')
    assert describe.LONG_FOLLOW_LABELS[-2:] == ('19-20 y', '20+ y') and len(describe.LONG_FOLLOW_LABELS) == 22
    assert describe.LONG_FOLLOW_LIMITS[:10] == describe.FOLLOW_LIMITS and describe.LONG_FOLLOW_LIMITS[-1] == 7305
    long = describe.LONG_FOLLOW_LABELS
    assert [describe.follow_bin(n, d, long) for n, d in ((1, 0), (2, 364), (2, 3652), (2, 7304), (2, 7305))] == [
        '1 session', '<1 y', '10-11 y', '19-20 y', '20+ y']
    assert [describe.follow_bin(2, d) for d in (3651, 3652, 7305)] == ['9-10 y', '10+ y', '10+ y']
    assert [describe.visits_bin(n, 20) for n in (1, 10, 19, 20, 37)] == ['1', '10', '19', '20+', '20+']
    assert [describe.visits_bin(n) for n in (9, 10, 25)] == ['9', '10+', '10+']


def test_sessions_follow_up_runs_to_20_and_its_panels_are_stacked():
    """Its table: the bins to 20+, each panel the same subjects. The summary's blocks and the scan sets keep 10+.
    Drawn: A above B, each the full width; panel A labels every bin, panel B every second (its "1 session" is wider
    than a bin) and 20+ y; each column its count; no text overlaps another."""
    visits = long_study()
    plot = tables.visits_follow_up(visits, HEAD, '')
    subjects = len({v['subject'] for v in visits})
    each = [r for r in plot.rows if r['panel'] == 'sessions each']
    span = [r for r in plot.rows if r['panel'] == 'first to last']
    assert [r['bin'] for r in each] == list(describe.LONG_VISIT_BINS)
    assert [r['bin'] for r in span] == list(describe.LONG_FOLLOW_LABELS)
    assert sum(r['subjects'] for r in each) == sum(r['subjects'] for r in span) == subjects
    assert all(r['subjects'] for r in each[15:]) and all(r['subjects'] for r in span[17:])
    assert set(study.count(visits, [])['visits_each']) <= set(describe.VISIT_BINS)
    assert {r['bin'] for r in tables.scan_sets(visits, HEAD, '').rows if r['panel'] == 'sessions each'} == \
        set(describe.VISIT_BINS)
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import draw
    fig = drawn(plot)
    a, b = fig.axes
    assert a.get_position().y0 > b.get_position().y1
    assert a.get_position().x0 == b.get_position().x0 == pytest.approx(draw.LEFT)
    assert a.get_position().x1 == b.get_position().x1 == pytest.approx(draw.RIGHT)
    assert [t.get_text() for t in a.get_xticklabels()] == list(describe.LONG_VISIT_BINS)
    assert [t.get_text() for t in b.get_xticklabels()] == ['1 session'] + [
        '' if k % 2 else f'{k} y' for k in range(1, 19)] + ['', '', '20+ y']
    assert [t.get_text() for ax in (a, b) for t in ax.texts if t.get_gid() != 'letter'] == [
        str(r['subjects']) for r in plot.rows]
    assert_texts_clear(fig, plot.name)


def test_sessions_at_least_never_rises_and_counts_the_same_subjects():
    """A bar per 1+ to 20+: the subjects with at least that many sessions, from sessions_follow_up's panel A, so the
    bars never rise; 1+ is every subject and 20+ panel A's 20+. In study_plots after sessions_follow_up, for the
    master data and a select folder. Skipped with no subject. Drawn: its bars and counts, one panel, no letter."""
    visits = long_study()
    plot = tables.sessions_at_least(visits, HEAD, '')
    assert plot.name == 'sessions_at_least' and plot.title == 'Subjects with at least N sessions'
    assert plot.subtitle == '\n'.join(HEAD + ['Each bar counts the subjects with at least that many sessions'])
    assert plot.columns == ['bin', 'subjects'] and [r['bin'] for r in plot.rows] == [f'{n}+' for n in range(1, 21)]
    counts = [r['subjects'] for r in plot.rows]
    assert counts == sorted(counts, reverse=True) and counts[-1] > 0
    each = {r['bin']: r['subjects'] for r in tables.visits_follow_up(visits, HEAD, '').rows
            if r['panel'] == 'sessions each'}
    assert counts == [sum(n for b, n in each.items() if int(b.rstrip('+')) >= k) for k in range(1, 21)]
    assert counts[0] == len({v['subject'] for v in visits}) and counts[-1] == each['20+']
    for chosen in (False, True):
        names = [p.name for p in tables.study_plots(visits, ['T1'], HEAD, '', chosen=chosen)]
        assert names[names.index('sessions_follow_up') + 1] == 'sessions_at_least'
    assert tables.sessions_at_least([], HEAD, '').skip == 'no subject'
    pytest.importorskip('matplotlib')
    fig = drawn(plot)
    assert len(fig.axes) == 1
    assert [t.get_text() for t in fig.axes[0].texts] == [str(n) for n in counts]
    assert [t.get_text() for t in fig.axes[0].get_xticklabels()] == [f'{n}+' for n in range(1, 21)]
    assert_texts_clear(fig, plot.name)


# ---- 5. every timeline: In this plot ---------------------------------------------------------------------------------

def test_every_timeline_says_what_it_holds_after_the_included_line():
    """The main timeline, the seven-modality one and each scan set's: 'In this plot: S subjects with N sessions',
    a set's '... with <set>' (its subjects and sessions as the scan_sets plot counts them), on every page's line after
    the Included line, before the Select and Criteria lines. A session counts when the timeline draws it a mark: one
    with none of the cells' modalities does not; a select folder's session not converted yet (a circle) does."""
    from mri_dicom_pipeline.plots import timelines
    visits = [dict(v, status='described', counted=True) for v in real_scale_study()]  # as summarize's records
    scope = data.scope_of(visits)
    head = HEAD + ['Select: x', 'Criteria: x']
    lanes = longitudinal.lanes(scope, ['T1', 'FLAIR'], 'master', False)
    main = tables.timelines(lanes, ['T1', 'FLAIR'], head, '', 'master', False)
    with_cells = sum(bool(v['modalities'].get('T1') or v['modalities'].get('FLAIR')) for v in visits)
    assert with_cells < len(visits)  # a session with neither has no mark
    assert main.data['holds'] == f'In this plot: {len(scope)} subjects with {with_cells} sessions'
    for k in range(timelines.page_count(main)):
        assert timelines._subtitle(main, k).split('\n')[:4] == [HEAD[0], main.data['holds'], 'Select: x',
                                                                'Criteria: x']
        assert timelines._subtitle(main, k, ids=True).split('\n')[1] == main.data['holds']
    seven = tables.modality_timeline(longitudinal.lanes(scope, tables.MODALITY_CELLS, 'master', False), HEAD, 'master',
                                     main.data['x_max'], main)
    assert seven.data['holds'] == f'In this plot: {len(scope)} subjects with {len(visits)} sessions'
    for key, c in tables.scan_set_counts(visits):
        others = next(s[2] for s in tables.SCAN_SETS if s[0] == key)
        plot = tables.set_timeline(key, longitudinal.set_lanes(scope, key, ['T1', *others], 'master'), HEAD, 'master',
                                   main.data['x_max'])
        assert plot.data['holds'] == f"In this plot: {c['subjects']} subjects with {c['visits']} sessions with " \
                                     f'{tables.SET_NAMES[key]}', key
        if not plot.skip:
            assert timelines._subtitle(plot, 0).split('\n')[1] == plot.data['holds']
    one = [{'visits': [{'not_ready': True, 'cells': ['none']}, {'not_ready': False, 'cells': ['none', 'none']},
                       {'not_ready': False, 'cells': ['review', 'none']}]}]
    assert tables.drawn_sessions(one) == 2
    assert tables.holds_line(1, 1) == 'In this plot: 1 subject with 1 session'
    assert tables.with_holds([], 'x') == ['x'] and tables.with_holds(['a', 'b'], '') == ['a', 'b']


def test_the_problem_and_measure_timelines_say_what_they_hold(tmp_path):
    """The problem timeline counts the sessions it draws (a box, a mark or both: test_data_health's S1 has 4, S2 2
    and S9 1); the measure timeline its subjects, the MRI sessions it draws (not one with neither T1 nor FLAIR) and
    its tests, on the page's line after the Included line."""
    from test_data_health import cfg_at, problem_state
    state, rows, scope = problem_state(tmp_path)
    found = health.problems(state, rows, cfg_at(tmp_path, date(2015, 1, 1)))
    plot = tables.problem_timeline(health.problem_lanes(scope, found['placed']), HEAD, None, found['unplaced'])
    assert plot.data['holds'] == 'In this plot: 3 subjects with 7 sessions'
    from mri_dicom_pipeline.plots import timelines
    assert timelines._subtitle(plot, 0).split('\n')[:2] == [HEAD[0], plot.data['holds']]
    from test_measure import matched, random_study
    result = matched(*random_study(15, subjects=150), name='SDMT')
    m = measure.counts(result)
    timeline = measure.timeline_plot(result, m, HEAD + ['Select: x'])
    lanes = timeline.data['lanes']
    drawn_mri = sum(icon is not None for lane in lanes for _, icon in lane['visits'])
    hidden = sum(icon is None for lane in lanes for _, icon in lane['visits'])
    tests = sum(len(r['tests']) for r in result['subjects'])
    assert hidden and tests
    assert timeline.data['holds'] == f'In this plot: {len(lanes)} subjects with {drawn_mri} MRI sessions and ' \
                                     f'{tests} SDMT tests'
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import measure_timeline, style
    with style.context():
        fig = measure_timeline.page(timeline.data, 0)
    subtitle = next(t.get_text() for t in fig.texts if t.get_text().startswith('Included:'))
    assert subtitle.split('\n')[:3] == [HEAD[0], timeline.data['holds'], 'Select: x']
    assert_texts_clear(fig, 'measure timeline')


# ---- 6. the not-processed timeline -----------------------------------------------------------------------------------

def reference(tmp_path, text, given=True, date_from=None, name='listed.csv', **columns):
    path = tmp_path / name
    path.write_bytes(text if isinstance(text, bytes) else text.encode())
    return SimpleNamespace(reference=path, reference_csv=path if given else None, date_from=date_from, date_to=None,
                           reference_subject_column=columns.get('subject', 'subject_id'),
                           reference_date_column=columns.get('date', 'scan_date'))


LISTED = 'subject_id,scan_date\nS1,2015-01-01\nS1,01/01/2016\nS1,20170101\nS1,2018-01-01\nS2,2015-06-01\n' \
         'S3,2016-03-01\nS4,2014-12-31\n'


def listed_found(tmp_path):
    """test_data_health's problem state against a reference CSV: S1's four dates (two described, the second with a
    held second copy; one not converted; one a damaged ZIP), S2's one (described; its partial 2016 upload is not
    listed), S3's one (no upload), S4's one before the dates; S9's held ZIP is not listed."""
    from test_data_health import cfg_at, problem_state
    state, rows, scope = problem_state(tmp_path)
    problems = health.problems(state, rows, cfg_at(tmp_path, date(2015, 1, 1)))
    described = {(s['subject_id'], v['day']) for s in scope for v in s['visits']}
    cfg = reference(tmp_path, LISTED, date_from=date(2015, 1, 1))
    return listed.statuses(listed.read(cfg), described, problems)


def test_each_listed_session_has_one_status(tmp_path):
    """processed when described (and over a stuck second copy); uploaded but not processed when an upload of the
    date is stuck, with health's cause; not uploaded otherwise. Only the dates inside the window. A subject whose
    sessions are all processed has no lane; the lanes go by subject ID, row N their number. The plot's In this plot
    line, its note on what it can't place, the right labels and the summary's line."""
    found = listed_found(tmp_path)
    assert listed.csv_rows(found) == [
        {'subject_id': 'S1', 'date': '2015-01-01', 'status': 'processed', 'cause': ''},
        {'subject_id': 'S1', 'date': '2016-01-01', 'status': 'processed', 'cause': ''},
        {'subject_id': 'S1', 'date': '2017-01-01', 'status': 'uploaded_not_processed', 'cause': 'not converted yet'},
        {'subject_id': 'S1', 'date': '2018-01-01', 'status': 'uploaded_not_processed',
         'cause': 'damaged or cut short'},
        {'subject_id': 'S2', 'date': '2015-06-01', 'status': 'processed', 'cause': ''},
        {'subject_id': 'S3', 'date': '2016-03-01', 'status': 'not_uploaded', 'cause': ''}]
    assert found['unplaced'] == 3 and found['unlisted'] == Counter({'uploaded_not_processed': 2, 'processed': 0})
    assert listed.summary_text(found) == '6 sessions in the reference CSV: 3 processed, 2 uploaded not processed, ' \
                                         '1 not uploaded'
    lanes = listed.lanes(found)
    assert [(lane['row'], lane['subject']) for lane in lanes] == [(1, 'S1'), (2, 'S3')]  # S2: all processed
    assert [v['status'] for v in lanes[0]['visits']] == ['processed', 'processed', 'uploaded_not_processed',
                                                         'uploaded_not_processed']
    assert [v['x'] for v in lanes[0]['visits']] == [0.0, 1.0, 2.0, 3.0] and lanes[0]['follow'] == 3.0
    assert lanes[1]['follow_days'] == (date(2016, 3, 1).toordinal(),) * 2
    plot = tables.not_processed_timeline(lanes, HEAD, found['unplaced'], found['unlisted'], listed.skip(found))
    assert (plot.name, plot.kind, plot.skip) == ('timelines_not_processed', 'timelines', '')
    assert plot.data['holds'] == 'In this plot: 2 subjects with 5 listed sessions: 2 processed, 2 uploaded but not ' \
                                 'processed, 1 not uploaded'
    assert plot.data['note'] == 'Not drawn: 3 uploads not processed with no subject or date; 2 sessions whose ' \
                                'subject and date the reference CSV does not list: 0 processed, 2 uploaded but not ' \
                                'processed'
    from mri_dicom_pipeline.plots import timelines
    lines = timelines._subtitle(plot, 0).split('\n')
    assert lines == [HEAD[0], plot.data['holds'],
                     'lanes 1-2 of 2: the subjects with a listed session not processed yet, by subject ID; x is years '
                     "since the subject's first listed session", plot.data['note']]
    assert "x is the session's date" in timelines._subtitle(plot, 0, ids=True)
    assert [timelines._right_label(plot.data, lane) for lane in lanes] == ['2 processed · 2 uploaded',
                                                                           '1 not uploaded']
    assert [timelines.lane_label(lane, False) for lane in lanes] == ['row 1', 'row 2']
    assert [timelines.lane_label(lane, True) for lane in lanes] == ['S1', 'S3']
    assert timelines.note(plot, False) == '"row N" is the Nth subject of this plot, by subject ID'
    assert tables.not_processed_timeline([], HEAD).skip == 'every listed session is processed'


def test_a_missing_or_unreadable_reference_csv_only_skips_the_plot(tmp_path):
    """No reason names a path, a subject or a date; listed_sessions.csv then has no row, and the summary's line says
    why there is none."""
    problems = {'placed': {}, 'unplaced': 0, 'causes': {}}
    missing = SimpleNamespace(reference=tmp_path / 'none.csv', reference_csv=None, date_from=None, date_to=None,
                              reference_subject_column='subject_id', reference_date_column='scan_date')
    cases = [(missing, 'no reference CSV (PROJECT_ROOT/sessions.csv; give --reference-csv)'),
             (SimpleNamespace(**dict(vars(missing), reference_csv=missing.reference)),
              'the --reference-csv file was not found'),
             (reference(tmp_path, LISTED, name='a.csv', subject='sid'), "reference CSV must contain 'sid' and "
                                                                        "'scan_date'"),
             (reference(tmp_path, b'subject_id,scan_date\nS1,2015-01-01\n\xff\xfe\n', name='b.csv'),
              'the reference CSV is not UTF-8 text'),
             (reference(tmp_path, 'subject_id,scan_date\n,\n', name='c.csv'),
              'reference CSV contains no valid subject/date pairs')]
    for cfg, reason in cases:
        found = listed.statuses(listed.read(cfg), set(), problems)
        assert (found['read'], found['reason'], found['rows']) == (False, reason, []), reason
        assert listed.skip(found) == reason and listed.summary_text(found) == f'none: {reason}'
        assert not found['unlisted'] and listed.lanes(found) == []
        plot = tables.not_processed_timeline([], HEAD, 0, found['unlisted'], listed.skip(found))
        assert plot.skip == reason
    early = reference(tmp_path, 'subject_id,scan_date\nS1,2014-01-01\n', date_from=date(2015, 1, 1), name='d.csv')
    found = listed.statuses(listed.read(early), set(), problems)
    assert found['read'] and listed.skip(found) == 'no listed session inside the dates'
    assert listed.summary_text(found) == '0 sessions in the reference CSV: 0 processed, 0 uploaded not processed, ' \
                                         '0 not uploaded'


def test_the_three_marks_are_drawn_by_status(tmp_path):
    """Page 1 in plots/deidentified/ and with IDs in plots/: each listed session a mark of its status on its lane,
    processed a hollow dark-green ring, uploaded but not processed a filled deep-amber diamond, not uploaded a filled
    deep-red circle, each at least 3:1 on white; the legend names the three; x is years since the subject's first
    listed session, or the date; no text overlaps another."""
    pytest.importorskip('matplotlib')
    from matplotlib.colors import to_hex
    from mri_dicom_pipeline.plots import style, timelines
    from mri_dicom_pipeline.plots.measure_timeline import year_x
    found = listed_found(tmp_path)
    lanes = listed.lanes(found)
    plot = tables.not_processed_timeline(lanes, HEAD, found['unplaced'], found['unlisted'])
    with style.context():
        fig = timelines.page(plot, 0)
        calendar = timelines.page(plot, 0, ids=True)
    for page_, xs in ((fig, lambda v: v['x']), (calendar, lambda v: year_x(v['day']))):
        marks = {line.get_gid(): line for line in page_.axes[0].get_lines() if (line.get_gid() or '').startswith(
            'listed ')}
        assert sorted(marks) == ['listed not_uploaded', 'listed processed', 'listed uploaded_not_processed']
        for status, line in marks.items():
            status = status.split(' ', 1)[1]
            expected = [(xs(v), 2 - i) for i, lane in enumerate(lanes) for v in lane['visits']
                        if v['status'] == status]
            assert list(zip(line.get_xdata(), line.get_ydata())) == expected, status
            color, marker, _, filled = style.LISTED_MARKS[status]
            assert line.get_marker() == marker and to_hex(line.get_markeredgecolor()) == color
            assert to_hex(line.get_markerfacecolor()) == (color if filled else style.SURFACE)
            assert contrast_ratio(color, style.SURFACE) >= 3
        assert_texts_clear(page_, 'not-processed timeline')
    texts = [t.get_text() for t in fig.texts]
    assert [t for t in texts if t in ('Listed sessions:', 'processed', 'uploaded, not processed', 'not uploaded')] == \
        ['Listed sessions:', 'processed', 'uploaded, not processed', 'not uploaded']
    assert fig.axes[0].get_xlabel() == "years since the subject's first listed session"
    assert calendar.axes[0].get_xlabel() == 'year'
    assert style.LISTED_MARKS['processed'][1] == style.LISTED_MARKS['not_uploaded'][1] == 'o'
    assert style.LISTED_MARKS['uploaded_not_processed'][1] == 'D'


def real_scale_listed(subjects=70, seed=34):
    """listed.statuses' shape for 70 subjects with 1 to 14 listed sessions each over up to 15 years, every status at
    every scale: three pages of the not-processed timeline."""
    rng = random.Random(seed)
    rows = []
    for k in range(subjects):
        day = date(2008, 1, 1).toordinal() + rng.randint(0, 1500)
        for _ in range(rng.randint(1, 14)):
            status = rng.choices(tables.LISTED_STATUSES, [6, 2, 2])[0]
            rows.append({'subject_id': f'S{k:03d}', 'date': date.fromordinal(day).isoformat(), 'status': status,
                         'cause': '', 'day': day})
            day += rng.randint(60, 500)
    return {'rows': rows, 'counts': Counter(r['status'] for r in rows), 'unplaced': 2,
            'unlisted': Counter({'processed': 1, 'uploaded_not_processed': 3}), 'read': True, 'reason': ''}


def test_the_not_processed_timeline_at_the_real_scale():
    """Three pages of 30 lanes at most, every page's texts clear of each other, in both copies; the widest right
    label keeps inside the page."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import style, timelines
    found = real_scale_listed()
    lanes = listed.lanes(found)
    assert 50 < len(lanes) <= 70
    plot = tables.not_processed_timeline(lanes, HEAD, found['unplaced'], found['unlisted'])
    assert timelines.page_count(plot) == -(-len(lanes) // 30)
    with style.context():
        for ids in (False, True):
            shared = timelines.fit(plot, ids)
            for k in range(timelines.page_count(plot)):
                assert_texts_clear(timelines.page(plot, k, ids, shared), ('not processed', ids, k))


# ---- 6. on a project: the summary line, data/listed_sessions.csv, the plot -------------------------------------------

@pytest.fixture(scope='module')
def listed_study(tmp_path_factory):
    """test_summarize's study, built once: sessions.csv lists its five sessions; four are described, S003's waits for
    its conversion."""
    from support import fake_converter_script
    from test_summarize import build_study
    base = tmp_path_factory.mktemp('listed_study')
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv('FAKE_CONVERTER_DIMS', '1')
        project = base / 'project'
        project.mkdir()
        build_study(project, base, fake_converter_script(base / 'fake_converter.py'))
    return project


def read_rows(path):
    import csv
    with path.open(newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def test_summarize_reads_the_reference_csv(listed_study, monkeypatch, capsys):
    """The default sessions.csv: the Pipeline status block's listed line, data/listed_sessions.csv, and the
    not-processed timeline, S003's one lane, drawn into plots/ with its ID and into plots/deidentified/ as "row 1".
    --reference-csv naming a missing file, or a column the file lacks, only skips the plot and says why; the summary
    names no path."""
    from test_summarize import folders, new_folder, summarize
    project = listed_study
    before = set(folders(project))
    capsys.readouterr()
    assert summarize(project) == 0
    out = capsys.readouterr().out
    assert '\n  listed          5 sessions in the reference CSV: 4 processed, 1 uploaded not processed, 0 not ' \
           'uploaded\n' in out
    folder = new_folder(project, before)
    assert read_rows(folder / 'data/listed_sessions.csv') == [
        {'subject_id': 'S001', 'date': '2015-03-10', 'status': 'processed', 'cause': ''},
        {'subject_id': 'S001', 'date': '2016-04-15', 'status': 'processed', 'cause': ''},
        {'subject_id': 'S001', 'date': '2018-05-20', 'status': 'processed', 'cause': ''},
        {'subject_id': 'S002', 'date': '2017-01-01', 'status': 'processed', 'cause': ''},
        {'subject_id': 'S003', 'date': '2017-06-01', 'status': 'uploaded_not_processed',
         'cause': 'not converted yet'}]
    from mri_dicom_pipeline import plots
    if plots.available():
        for name in ('timelines_not_processed.pdf', 'timelines_not_processed_p1.png'):
            assert (folder / 'plots' / name).is_file() and (folder / 'plots/deidentified' / name).is_file()
    for args, reason in (((f'--reference-csv={project / "missing.csv"}',), 'the --reference-csv file was not found'),
                         (('--reference-subject-column=sid',), "reference CSV must contain 'sid' and 'scan_date'")):
        before = set(folders(project))
        assert summarize(project, '--no-plots', *args) == 0
        out = capsys.readouterr().out
        assert f'\n  listed          none: {reason}\n' in out and str(project) not in out
        folder = new_folder(project, before)
        assert (folder / 'data/listed_sessions.csv').read_text(encoding='utf-8') == 'subject_id,date,status,cause\n'
    before = set(folders(project))
    assert summarize(project, '--reference-subject-column=subject_id', '--reference-date-column=scan_date',
                     '--no-plots', '--sessions-from', '2017-01-01') == 0
    folder = new_folder(project, before)
    assert [r['date'] for r in read_rows(folder / 'data/listed_sessions.csv')] == ['2018-05-20', '2017-01-01',
                                                                                    '2017-06-01']


def test_a_select_folder_has_no_not_processed_timeline(listed_study, tmp_path, capsys):
    """On a select folder: no listed line, no listed_sessions.csv, no not-processed timeline, and the reference CSV's
    options are refused, as the master data's roots are."""
    from mri_dicom_pipeline import runner
    from test_selection import select
    project = listed_study
    assert select(project, tmp_path) == 0
    output = project / 'Selected'
    capsys.readouterr()
    assert runner.main('summarize', ['--project-root', str(project), '--output-root', str(output)]) == 0
    out = capsys.readouterr().out
    assert '  listed  ' not in out and 'not-processed' not in out
    folder = sorted((output / 'summary').iterdir())[-1]
    assert not (folder / 'data/listed_sessions.csv').exists()
    assert not [p for p in folder.rglob('timelines_not_processed*')]
    for option in ('--reference-csv=x.csv', '--reference-subject-column=sid', '--reference-date-column=d'):
        assert runner.main('summarize', ['--project-root', str(project), '--output-root', str(output), option]) == 2
        err = capsys.readouterr().err
        assert f"ERROR: {option.split('=')[0]} is for the master data: a select folder is read from its " \
               'selection.csv' in err
