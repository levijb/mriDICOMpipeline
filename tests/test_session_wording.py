"""summarize's words since 0.24.0, the owner's: a session is one subject's scans on one date (a visit until 0.23.0),
and one prepared upload of the pipeline (a session until 0.23.0) an upload; the Included line that heads the summary
and every plot; the panels' letters; the options' new names, the old ones still read.

The study is test_summarize's, prepared and converted with the fake converter, then selected with the default
profile, so both data sets are summarized; the select folder's files are copied under neutral folder names. The
letters are checked at the real study's scale on synthetic records (test_plots' real_scale_study), as each drawing
takes them."""
import contextlib
import csv
import io
import re
import shutil
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from mri_dicom_pipeline import config, plots, runner
from mri_dicom_pipeline import summarize as command
from mri_dicom_pipeline.plots import tables
from mri_dicom_pipeline.summarize import data, health, summary
from support import fake_converter_script

from test_plots import made_up_counts, real_scale_study
from test_summarize import build_study, text_artists

MASTER = 'Included: All data; 2 subjects with 4 sessions'  # test_summarize's study: S001's 3 sessions, S002's 1
SELECT_FILES = ('selection.csv', 'selection_run.json', 'selection_volumes.csv')
SCORES = 'subject_id,date,score\nS001,2015-03-20,11\nS001,2016-04-01,12\nS001,2018-05-01,13\nS002,2017-01-15,9\n'


@pytest.fixture(autouse=True)
def realistic_converter(monkeypatch):
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')


def copy_select_folder(project, folder):
    folder.mkdir()
    for name in SELECT_FILES:
        shutil.copyfile(project / 'Selected' / name, folder / name)
    return folder


@pytest.fixture(scope='module')
def study(tmp_path_factory):
    """test_summarize's study, selected, with copies of its select folder named cohort_a, Study_Cohort and a name
    with a letter outside ASCII. Built once: the tests write their summaries outside the project or dry-run."""
    base = tmp_path_factory.mktemp('wording')
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv('FAKE_CONVERTER_DIMS', '1')
        project = base / 'project'
        project.mkdir()
        build_study(project, base, fake_converter_script(base / 'fake_converter.py'))
        assert runner.main('select', ['--project-root', str(project)]) == 0
    (base / 'scores.csv').write_text(SCORES)
    folders = {name: copy_select_folder(project, base / name)
               for name in ('cohort_a', 'Study_Cohort', 'kohorte_\u00e9')}
    return SimpleNamespace(base=base, project=project, folders=folders, scores=base / 'scores.csv')


def run(project, *args):
    """summarize's exit code, stdout and stderr."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = runner.main('summarize', ['--project-root', str(project), *map(str, args)])
    return code, out.getvalue(), err.getvalue()


def head(text):
    """(the Included line, the line after it) of a summary: the two lines after the version line."""
    lines = text.splitlines()
    k = next(i for i, line in enumerate(lines) if line.startswith('mri-dicom-pipeline summarize '))
    return lines[k + 1], lines[k + 2]


def scope_numbers(text):
    """(subjects, sessions) of the summary's Sessions block: what the Included line counts."""
    sessions, subjects = re.search(r'^Sessions, (\d+) of (\d+) subjects?$', text, re.M).groups()
    return int(subjects), int(sessions)


# ---- the Included line --------------------------------------------------------------------------------------------

def test_the_included_line_names_the_data_set_and_counts_its_scope(study):
    """The master data is All data; a select folder its folder's name and "cohort", or just its name when it ends with
    "cohort" (any letter case), or Selected cohort when its name is not printable ASCII; --data-name names either. The
    numbers are the scope's, as the Sessions block counts them, and the date window ends the line."""
    code, out, _ = run(study.project, '--dry-run')
    assert code == 0 and head(out) == (MASTER, summary.MASTER_COUNTED)
    assert scope_numbers(out) == (2, 4)
    code, out, _ = run(study.project, '--dry-run', '--sessions-from', '2016-01-01', '--sessions-to', '20171231')
    assert code == 0 and head(out)[0] == \
        'Included: All data; 2 subjects with 2 sessions; sessions dated 2016-01-01 to 2017-12-31 only'
    code, out, _ = run(study.project, '--dry-run', '--sessions-from', '2018-01-01')
    assert code == 0 and head(out)[0] == 'Included: All data; 1 subject with 1 session; sessions dated 2018-01-01 or ' \
                                         'later only'
    code, out, _ = run(study.project, '--dry-run', '--data-name', '  Pilot scans 2026  ')
    assert code == 0 and head(out)[0] == 'Included: Pilot scans 2026; 2 subjects with 4 sessions'
    expected = {'Selected': 'Selected cohort', 'cohort_a': 'cohort_a cohort', 'Study_Cohort': 'Study_Cohort',
                'kohorte_\u00e9': 'Selected cohort'}
    for name, words in expected.items():
        folder = study.project / 'Selected' if name == 'Selected' else study.folders[name]
        code, out, err = run(study.project, '--dry-run', '--output-root', folder)
        assert code == 0, err
        subjects, sessions = scope_numbers(out)
        included = f'Included: {words}; {subjects} subject{"" if subjects == 1 else "s"} with {sessions} ' \
                   f'session{"" if sessions == 1 else "s"}'
        assert head(out) == (included, summary.DERIVATIVE_COUNTED), name
    code, out, _ = run(study.project, '--dry-run', '--output-root', study.folders['cohort_a'], '--data-name', 'Arm B')
    assert code == 0 and head(out)[0].startswith('Included: Arm B; ')
    assert out.isascii()


@pytest.mark.parametrize('name', ['x' * 61, 'Kohorte \u00e9', '   ', 'tab\there'])
def test_a_data_name_that_cant_be_one_is_refused(study, name):
    code, out, err = run(study.project, '--dry-run', f'--data-name={name}')
    assert code == 2 and not out
    assert err.strip() == 'ERROR: --data-name: 1 to 60 printable ASCII characters (letters, digits, spaces and ' \
                          'punctuation)'


def test_the_names_rule_and_one_subject_with_one_session():
    assert summary.included_line('All data', 1, 1) == 'Included: All data; 1 subject with 1 session'
    assert summary.included_line('cohort_a cohort', 98, 812, '; sessions dated 2015-01-01 or later only') == \
        'Included: cohort_a cohort; 98 subjects with 812 sessions; sessions dated 2015-01-01 or later only'

    def named(folder, given=None):
        return command.data_set_name(SimpleNamespace(data_name=given, output=Path(folder)), False)

    assert command.data_set_name(SimpleNamespace(data_name=None, output=None), True) == 'All data'
    assert named('x/cohort_a') == 'cohort_a cohort' and named('x/MY_COHORT') == 'MY_COHORT'
    assert named('x/cohorts') == 'cohorts cohort' and named('x/a b') == 'a b cohort'
    assert named('x/' + 'a' * 53) == 'a' * 53 + ' cohort'  # 60 characters
    assert named('x/' + 'a' * 54) == command.DEFAULT_COHORT == 'Selected cohort'  # 61 with " cohort"
    assert named('x/' + 'a' * 54, 'Given') == 'Given'
    assert config.plain_name('~') and not config.plain_name('') and not config.plain_name('\u00e9')


# ---- the old option names -----------------------------------------------------------------------------------------

OLD_TO_NEW = (('--visits-from', '--sessions-from', '2016-01-01'), ('--visits-to', '--sessions-to', '20171231'),
              ('--min-visits', '--min-sessions', '2'))


def test_the_old_option_names_still_work_and_are_left_out_of_help(study):
    """The cluster's job files give --visits-from, --visits-to and --min-visits: the same destinations, the same
    summary. --help names only the new options; --min-s is ambiguous (--min-sessions, --min-span), --min-se and
    --min-sp are not."""
    assert {old: new for old, new, _ in OLD_TO_NEW} == config.OLD_SUMMARIZE_OPTIONS
    texts = []
    for k in (0, 1):
        args = [a for option in OLD_TO_NEW for a in (option[k], option[2])]
        code, out, err = run(study.project, '--dry-run', '--require', 'T1', *args)
        assert code == 0, err
        texts.append(out)
    assert texts[0] == texts[1] and 'at least 2 qualifying sessions' in texts[0]
    parser = config.summarize_parser()
    help_text = parser.format_help()
    assert not [old for old, *_ in OLD_TO_NEW if old in help_text]
    assert all(new in help_text for _, new, _ in OLD_TO_NEW) and '--data-name' in help_text
    assert 'visit' not in help_text.lower()
    found = parser.parse_args(['--min-se', '3', '--min-sp', '5y', '--visits-f', '20150101', '--sessions-t=20200101'])
    assert (found.min_visits, found.min_span, found.visits_from, found.visits_to) == (3, '5y', '20150101', '20200101')
    with pytest.raises(SystemExit) as error:
        parser.parse_args(['--min-s', '2'])
    assert error.value.code == 2


# ---- both data sets, written in full ------------------------------------------------------------------------------

@pytest.fixture(scope='module')
def written(study):
    """summarize on the master data and on the cohort_a folder, each with criteria and --measure, every plot drawn
    (when matplotlib is installed): their console text, folders, Plot objects (plots.write's) and saved figures'
    texts."""
    found = {}
    with pytest.MonkeyPatch.context() as patch:
        drawn = text_artists(patch) if plots.available() else []
        made = []
        write = plots.write
        patch.setattr(plots, 'write', lambda folder, found_, how, ids=True: (made.extend(found_),
                                                                              write(folder, found_, how, ids)))
        for kind, extra in (('master', ()), ('derivative', ('--output-root', study.folders['cohort_a']))):
            root = study.base / f'summaries_{kind}'
            drawn.clear()
            made.clear()
            code, out, err = run(study.project, *extra, '--summary-root', root, '--require', 'T1',
                                 '--min-sessions', 2, '--min-interval', '6m', '--measure', study.scores,
                                 '--measure-column', 'score', '--modalities', 'all')
            assert code == 0, err
            [folder] = root.iterdir()
            found[kind] = SimpleNamespace(out=out, err=err, folder=folder, plots=list(made), figures=list(drawn))
    return found


def test_the_included_line_heads_the_summary_and_every_figure(written):
    """summary.txt's second line is the Included line and the counted line follows it; every plot's subtitle starts
    with it (the timelines' and the measure timeline's head lines too), in plots/ and in plots/deidentified/; the head
    lines after it start with a capital."""
    for kind, run_ in written.items():
        text = (run_.folder / 'summary.txt').read_text(encoding='utf-8')
        included, counted = head(text)
        assert text.splitlines()[1] == included and counted.startswith('counted: '), kind
        assert included.startswith('Included: All data; ' if kind == 'master' else 'Included: cohort_a cohort; ')
        assert run_.out == text
        for plot in run_.plots:
            lines = plot.data['head'] if plot.kind in ('timelines', 'measure_timeline') else plot.subtitle.split('\n')
            assert lines[0] == included, (kind, plot.name)
            if plot.kind == 'protocol_names':  # 0.28.0: its In this plot line right after the Included line
                assert lines[1].startswith('In this plot: '), (kind, plot.name)
                lines = lines[:1] + lines[2:]
            # 0.24.1: a lead can take several lines, a line per lettered part. The head lines after the Included line
            # are the Select line (a select folder) and the Criteria line (the plots with criteria), in that order;
            # no other line starts with either word, in any letter case.
            heads = lines[:1 + sum(line.startswith(('Select: ', 'Criteria: ')) for line in lines[1:3])]
            select = ['Select'] if kind == 'derivative' else []
            assert [line.split(': ')[0] for line in heads[1:]] in (select, select + ['Criteria']), (kind, plot.name)
            assert not [line for line in lines[len(heads):] if line.lower().startswith(('select', 'criteria'))], \
                (kind, plot.name)
        if not run_.figures:
            continue
        names = {name for name, _ in run_.figures}
        assert any(name.startswith('deidentified/') for name in names) and 'measure_timeline.pdf page 1' in names
        assert any(name.startswith('timelines_') and name.endswith('page 1') for name in names)
        for name, texts in run_.figures:
            subtitles = [t for t, _ in texts if t.startswith(included + '\n')]
            assert len(subtitles) == 1, (kind, name)


def test_no_visit_is_left(written):
    """A full run on either data set, with criteria and --measure (a neutral file and column): no "visit", in any
    letter case, in summary.txt, the console, the plots' titles and subtitles, any drawn text, tables/ or the
    headers of data/."""
    for kind, run_ in written.items():
        texts = {'summary.txt': (run_.folder / 'summary.txt').read_text(encoding='utf-8'),
                 'console': run_.out + run_.err}
        for plot in run_.plots:
            texts[f'plot {plot.name}'] = '\n'.join([plot.title, plot.subtitle, plot.skip, *plot.data.get('head', ())])
        for name, found in run_.figures:
            texts[f'figure {name}'] = '\n'.join(t for t, _ in found)
        for path in sorted((run_.folder / 'tables').iterdir()):
            texts[f'tables/{path.name}'] = path.read_text(encoding='utf-8')
        for path in sorted((run_.folder / 'data').iterdir()):
            texts[f'data/{path.name}'] = path.read_text(encoding='utf-8').splitlines()[0]
        assert len(texts) > 40, kind
        assert {name for name, text in texts.items() if 'visit' in text.lower()} == set(), kind


def columns(path):
    with path.open(newline='', encoding='utf-8') as f:
        return next(csv.reader(f))


def test_the_renamed_files_and_columns(written):
    """data/'s and tables/' 0.24.0 names, and the columns that said visit, or session for an upload."""
    master, derived = written['master'].folder, written['derivative'].folder
    assert sorted(p.name for p in (master / 'data').iterdir()) == [  # 0.26.0: listed_sessions.csv joins
        'flagged_scans.csv', 'image_measures.csv', 'listed_sessions.csv', 'measure_subjects.csv',
        'measure_tests.csv', 'pipeline_uploads.csv', 'protocol_names.csv', 'protocol_names.txt',
        'protocol_odd_scans.csv', 'protocol_settings.csv', 'qualifying_subjects.csv', 'scans.csv', 'sessions.csv',
        'shared_sittings.csv', 'subjects.csv']  # 0.28.0: protocol_names.csv and .txt on both data sets; 0.30.0: the
    # protocol check's two; 0.31.0: the image check's two, on the master data
    assert sorted(p.name for p in (derived / 'data').iterdir()) == [
        'measure_subjects.csv', 'measure_tests.csv', 'protocol_names.csv', 'protocol_names.txt',
        'protocol_odd_scans.csv', 'protocol_settings.csv', 'qualifying_subjects.csv', 'scans.csv', 'sessions.csv',
        'subjects.csv']
    for folder in (master, derived):
        names = {p.name for p in (folder / 'tables').iterdir()}
        assert 'sessions_follow_up.csv' in names and not [n for n in names if 'visit' in n]
        if plots.available():
            assert (folder / 'plots/sessions_follow_up.png').is_file()
            assert (folder / 'plots/deidentified/sessions_follow_up.png').is_file()
    assert columns(master / 'data/pipeline_uploads.csv')[:3] == ['subject_id', 'upload', 'date']
    assert columns(master / 'data/shared_sittings.csv') == ['sitting', 'subject_id', 'upload', 'other_subject_id',
                                                           'other_upload']
    for folder in (master, derived):
        assert columns(folder / 'data/sessions.csv')[:5] == ['subject_id', 'session', 'date', 'uploads',
                                                             'session_number' if folder == master else 'counted']
        assert columns(folder / 'data/scans.csv')[:3] == ['subject_id', 'session', 'date']
        subjects = columns(folder / 'data/subjects.csv')
        assert subjects[2:5] == ['sessions', 'first_session', 'last_session']
        assert {'set_3d_t1_sessions', 'sessions_qualifying', 'chain_sessions'} <= set(subjects)
        sensitivity = columns(folder / 'tables/sensitivity.csv')
        assert sensitivity[3:] == ['sessions_2', 'sessions_3', 'sessions_4']
        assert columns(folder / 'tables/modality_combinations.csv')[3] == 'sessions'
        assert columns(folder / 'data/measure_subjects.csv')[3] == 'sessions'
        assert 't1_sessions_1plus' in columns(folder / 'data/measure_subjects.csv')
    assert {'sessions_not_ready', 'sessions_excluded', 'sessions_pending'} <= \
        set(columns(derived / 'data/subjects.csv'))
    assert columns(master / 'tables/pipeline_status.csv')[0] == 'panel'
    with (master / 'tables/pipeline_status.csv').open(newline='', encoding='utf-8') as f:
        assert {r['panel'] for r in csv.DictReader(f)} == {'uploads', 'zips'}
    reasons = {r['reason'] for r in csv.DictReader(io.StringIO((master / 'data/subjects.csv').read_text('utf-8')))}
    assert reasons <= {'', 'intervals', 'span', 'too_few_sessions', 'no_qualifying_session'} and len(reasons) > 1
    assert data.REASON_VALUES == {'too_few_visits': 'too_few_sessions', 'no_qualifying_visit': 'no_qualifying_session'}


# ---- the panels' letters ------------------------------------------------------------------------------------------

def lettered_plots():
    """Every figure kind summarize draws with two or more panels, and some with one, at the real study's scale and
    the widest options: the study and chain plots of all seven modalities, a select folder's scan sets with two sets
    left out, pipeline_status with an empty panel, date_gaps, and the measure plots with four windows and spans."""
    visits = real_scale_study()
    head = [summary.included_line('All data', 130, len(visits))]
    every = ['T1', 'T1_POST', 'T2', 'FLAIR', 'DWI', 'SWI', 'QSM']
    found = tables.study_plots(visits, every, head, '') + tables.chain_plots(
        visits, every, head + ['Criteria: x'], 'the chain sessions', '')
    found.append(tables.protocols(visits, ['T1'], head, '', name='protocols_one'))
    found.append(tables.scan_sets(visits, head + ['Select: x'], '', name='scan_sets_select', skipped={
        't1_flair_qsm': 'select did not list QSM', 't1_flair_t1post': 'select did not list T1_POST'}))
    counts = {'sessions': Counter(), 'zips': Counter({(c, f): 3 for c in health.CATEGORIES for f, _ in health.FOLDERS}),
              'total': 1650, 'described': 1650, 'outside': None, 'duplicates': 4, 'causes': health.SESSION_CAUSES,
              'categories': health.CATEGORIES, 'folders': health.FOLDERS}
    found.append(tables.pipeline_status(counts, head))
    gaps = {'left': Counter({(b, p): 20 + k for k, b in enumerate(health.GAP_BINS)
                             for p in (health.PREPARED_PART, health.HELD_PART)}),
            'right': Counter({b: 30 for b in health.GAP_BINS + (health.NOT_KNOWN, health.NO_DATES)})}
    found.append(tables.date_gaps(gaps, head, health.GAP_BINS, (health.NOT_KNOWN, health.NO_DATES),
                                  (health.PREPARED_PART, health.HELD_PART)))
    found += tables.measure_plots(made_up_counts(2, 100, 999, windows='45,90,180,400', min_years='1,3,5,10'), head,
                                  '', '')
    return found


LETTERED = {'protocols', 'chain_protocols', 'sessions_follow_up', 'scan_sets', 'scan_sets_select', 'pipeline_status',
            'date_gaps'}


def lead_lines(plot):
    """A subtitle's lines after its head lines (0.24.1: a lead can take several, a line per lettered part)."""
    return [line for line in plot.subtitle.split('\n') if not line.startswith(('Included: ', 'Select: ', 'Criteria: '))]


def named_letters(plot):
    """The letters a subtitle names after its head lines: 'A: ...', 'B to O: ...', '(B, D, ..., N)'."""
    lead = '\n'.join(lead_lines(plot))
    return set(re.findall(r'(?<![\w+])([A-Z])(?=: | to |, |\))', lead))


def test_each_panel_has_its_letter_in_reading_order():
    """A figure with two or more panels draws Plot.data's letters, one per panel, bold, before each panel's title, in
    reading order (left to right, then top to bottom); every letter its subtitle names is drawn; in a lettered figure
    no text overlaps another or leaves the figure. A figure of one panel has none. The scan sets' subtitle names its
    rows' letters from the panels drawn: a select folder that leaves two sets out has eleven. 0.24.1: each lettered
    part of a subtitle starts a line of its own, so the wrap never leaves a letter at the end of a line."""
    pytest.importorskip('matplotlib')
    from matplotlib.text import Text
    from mri_dicom_pipeline.plots import draw, style
    from test_plots import assert_texts_clear
    found = lettered_plots()
    names = {p.name for p in found}
    assert {p.name for p in found if p.data.get('letters')} == LETTERED | {n for n in names if n.startswith(
        'measure_pairs_')}
    assert len([n for n in names if n.startswith('measure_spans_')]) == 4
    # 0.24.1: after the plot's own lead line, when it has one, each lettered part starts a line; a note that names no
    # panel (the sets left out, the duplicate copies) takes the last line
    leads = {p.name: lead_lines(p) for p in found}
    assert leads['sessions_follow_up'] == ['A: sessions per subject',
                                           'B: years from each subject\'s first session to the last']
    rows_line = 'B to O: one row per set: on the left (B, D, ..., N) its subjects by their sessions with the set, on ' \
                'the right (C, E, ..., O) from their first such session to the last'
    assert leads['scan_sets'] == [
        'A session has a set when it has a 3D T1 and an acquisition, 2D or 3D, of each other modality of the set (a '
        'phase-only SWI is no SWI)', 'A: subjects with at least one such session', rows_line]
    assert leads['scan_sets_select'][1:] == [
        'A: subjects with at least one such session',
        'B to K: one row per set: on the left (B, D, ..., J) its subjects by their sessions with the set, on the right '
        '(C, E, ..., K) from their first such session to the last',
        '3D T1 + FLAIR + QSM not counted: select did not list QSM; 3D T1 + FLAIR + T1_POST not counted: select did '
        'not list T1_POST']
    assert [line.split(';')[0].split(' (')[0] for line in leads['pipeline_status']] == [
        'A: 1650 of 1650 uploads described', 'B: 120 ZIPs not prepared',
        '4 duplicate copies of prepared uploads wait in DUPLICATES/ to be deleted: leftovers, not problems']
    assert [line[:3] for line in leads['date_gaps']] == ['A: ', 'B: ']
    for plot in found:  # and the wrap (style.subtitle_lines) never ends a line with a letter
        assert not re.search(r'[.;] [A-Z]( to [A-Z])?: ', '\n'.join(lead_lines(plot))), plot.name
        assert not [line for line in style.subtitle_lines(plot.subtitle)
                    if re.search(r'(?<![\w+])[A-Z](:| to|,)?$', line)], plot.name
    with style.context():
        for plot in found:
            fig = draw.DRAW[plot.kind](plot)
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
            letters = [t for t in fig.findobj(Text) if t.get_gid() == 'letter']
            expected = list(plot.data.get('letters', {}).values())
            assert expected == [chr(ord('A') + k) for k in range(len(expected))], plot.name
            boxes = [(t.get_window_extent(renderer), t) for t in letters]
            rows = sorted({round(box.y0 / 4) for box, _ in boxes}, reverse=True)
            ordered = sorted(boxes, key=lambda b: (rows.index(round(b[0].y0 / 4)), b[0].x0))
            assert [t.get_text() for _, t in ordered] == expected, plot.name
            assert all(t.get_fontweight() == 'bold' for t in letters), plot.name
            assert named_letters(plot) <= set(expected), plot.name
            if plot.name in ('sessions_follow_up', 'scan_sets', 'scan_sets_select', 'pipeline_status', 'date_gaps'):
                assert named_letters(plot), plot.name
            if expected:
                assert_texts_clear(fig, plot.name)
            titles = [t for t in fig.findobj(Text) if t.get_gid() != 'letter' and t.get_text()]
            # just before a title on its line, in the title's size: 0.26.0, 4 pt and up to four spaces before it
            most = (draw.LETTER_GAP_PT / 72 + draw.spaces_inches(fig, 9.5)) * fig.dpi + 3
            for box, letter in boxes:
                after = [t for t in titles if 0 <= t.get_window_extent(renderer).x0 - box.x1 <= most
                         and abs(t.get_window_extent(renderer).y1 - box.y1) < 3]
                assert len(after) == 1 and after[0].get_fontsize() == letter.get_fontsize(), (plot.name, letter)
