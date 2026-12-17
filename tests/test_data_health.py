"""What holds data back, and what select did (0.16.0): the hold texts' categories and gaps, the sessions' causes, the
problem visits, and the four plots' tables and drawings (summarize.health, plots.tables, plots.draw,
plots.timelines). The summarize runs that draw them are in test_summarize.py and test_derivative.py.

Every text here is produced by the code that writes it (prepare.py, naming.py, roster.py), never typed, apart from
the wordings older releases wrote, which no code writes any more.
"""
import ast
from collections import Counter
from datetime import date
from pathlib import Path
from types import SimpleNamespace
import zipfile
import zlib

import pytest

from mri_dicom_pipeline import naming, prepare, roster
from mri_dicom_pipeline.plots import style, tables
from mri_dicom_pipeline.summarize import data, health, summary

HEAD = ['included: test']
DAMAGED, TOO_FAR, UNLISTED, UNNAMED, FILE_NAME, STUDIES, CONFLICT, ENCRYPTED, RECOVERY, OTHER = health.CATEGORIES


def cfg_at(root, date_from=None, date_to=None, **bounds):
    return SimpleNamespace(uploads=Path(root) / 'DicomUploads', date_from=date_from, date_to=date_to,
                           min_visits=bounds.get('min_visits', 2),
                           bounds={'min_interval': bounds.get('lo'), 'max_interval': bounds.get('hi'),
                                   'min_span': bounds.get('span')})


def state_of(sessions=None, issues=()):
    return SimpleNamespace(data={'sessions': sessions or {}, 'issues': {i['key']: i for i in issues}})


def issue(kind, path, subject='', session='', reason='', **fields):
    return {'key': f'{kind}:{path}', 'stage': 'prepare', 'subject': subject, 'session': session, 'reason': reason,
            'path': str(path), **fields}


def hold(path, reason, subject='', session='', **fields):
    """A prepare: issue as prepare.hold_issue writes it: held_reason for a hold that is not damaged or changed."""
    found = issue('prepare', path, subject, session, reason, **fields)
    if not {'zip_damaged', 'zip_changed'} & set(fields):
        found['held_reason'] = reason
    return found


# ---- the texts ------------------------------------------------------------------------------------------------

def test_the_moved_date_texts_are_byte_identical_to_0_15_0():
    """prepare's date: note and too-far hold, moved into functions, against the expressions 0.15.0 wrote inline;
    unlisted_reason was a function already."""
    for dates, name, sid, tolerance, listed in ((['20260101'], '20260105', 'S001', 2, None),
                                                (['20260101', '20260303'], '20260101', 'SITE-A_7', 28, {'20260101'}),
                                                (['2026'], '20261231', 'X', 0, set())):
        gap = prepare.days_apart(dates, name)
        assert prepare.date_note(dates, name, sid) == \
            f"Header StudyDate {', '.join(dates)} differs from the ZIP-name date {name} for {sid}; " \
            "ZIP-name date retained"
        assert prepare.too_far_reason(dates, gap, name, sid, tolerance, listed) == (
            f"DICOM StudyDate {', '.join(dates)} is {gap} days from the "
            f"ZIP-name date {name} for {sid} (more than the {tolerance}-day "
            "tolerance); correct the ZIP name, or accept it with "
            "--accept-date-mismatch SUBJECT/SESSION"
            + prepare.listed_note(dates, listed, sid))


def _name(func):
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None


def _render(node, module):
    """A message as the code builds it, each formatted value as '1'; None for one built by a call or a variable."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return ''.join(v.value if isinstance(v, ast.Constant) else '1' for v in node.values)
    if isinstance(node, (ast.Name, ast.Attribute)):
        owner = prepare if isinstance(node, ast.Attribute) and getattr(node.value, 'id', '') == 'prepare' else module
        value = getattr(owner, node.id if isinstance(node, ast.Name) else node.attr, None)
        return value if isinstance(value, str) else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _render(node.left, module), _render(node.right, module)
        return None if left is None or right is None else left + right
    return None


def code_texts(module):
    """(function, text) of every message prepare.py or naming.py gives an exception that can become a prepare:
    issue (a hold or a failure), and of planning's hold() of a ZIP waiting for crash recovery, in source order.
    zipfile.BadZipFile's own text is no issue's: the callers turn it into a damaged hold."""
    classes = {'HoldError', 'ZipChanged', 'Encrypted', 'ValueError', 'FileExistsError', 'InterruptedError'}
    found, stack = [], []

    class Finder(ast.NodeVisitor):
        def visit_FunctionDef(self, node):
            stack.append(node.name)
            self.generic_visit(node)
            stack.pop()

        def visit_Call(self, node):
            name, text = _name(node.func), None
            if name in classes and node.args:
                text = _render(node.args[0], module)
            elif name == 'hold' and len(node.args) > 1:
                text = _render(node.args[1], module)
            elif name == '__init__' and node.args:  # ZipDamaged's
                text = _render(node.args[0], module)
            if text is not None:
                found.append((stack[-1], text))
            self.generic_visit(node)

    Finder().visit(ast.parse(Path(module.__file__).read_text(encoding='utf-8')))
    return found


# Each function's messages, in source order, by category. A failure (no free space, an unreadable object, a stop)
# is an open prepare: issue too, and is "other". A new message fails this test until it is given its category here
# and, for a hold, a pattern in summarize.health.
CODE_CATEGORIES = {
    'prepare': [('__init__', DAMAGED), ('refuse_encrypted', ENCRYPTED), ('record_hold', UNNAMED),
                ('check_free_space', OTHER),
                *[('extract_archive', c) for c in (OTHER, OTHER, OTHER, OTHER, OTHER, OTHER, OTHER, CONFLICT, OTHER,
                                                   OTHER, OTHER, STUDIES)],
                ('move_archive', CONFLICT), ('move_archive', OTHER),
                *[('prepare_one', c) for c in (CONFLICT, CONFLICT, CONFLICT, ENCRYPTED, CONFLICT, CONFLICT, OTHER,
                                               OTHER)],
                ('header_dates', ENCRYPTED), ('plan_prepare', OTHER), ('plan_prepare', CONFLICT),
                ('plan_prepare', RECOVERY)],
    'naming': [('get', CONFLICT), ('name_uploads', OTHER), ('name_uploads', UNNAMED), ('name_uploads', ENCRYPTED),
               ('name_uploads', UNNAMED), ('name_uploads', UNNAMED)]}


def test_every_message_prepare_and_naming_write_has_its_category():
    """The messages are read from the code itself. Each hold maps to its category; a symbolic link and the
    failures are other."""
    for module in (prepare, naming):
        found = [(function, health.text_category(text)) for function, text in code_texts(module)]
        assert found == CODE_CATEGORIES[module.__name__.rsplit('.', 1)[1]], module.__name__


def test_every_text_from_a_function_has_its_category(tmp_path):
    """The texts prepare, naming and roster build in functions, called with every branch."""
    found = []
    # Damaged: the exception, and set_aside's three reasons (outside the folders; still copying in Uploads; once
    # quiet, with and without a session waiting); a dry run moves nothing.
    for error in (zipfile.BadZipFile(), zlib.error(), EOFError(), RuntimeError()):
        found.append((str(prepare.damage(error)), DAMAGED))
    cfg = cfg_at(tmp_path)
    for folder, label in (('elsewhere', ''), ('DicomUploads/Uploads', ''), ('DicomUploads/HELD_FOR_REVIEW', ''),
                          ('DicomUploads/HELD_FOR_REVIEW', '20260101')):
        path = tmp_path / folder / 'S001_20260101.zip'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'zip')
        found.append((prepare.set_aside(path, prepare.ZipDamaged('BadZipFile'), cfg, None, label, True)[1], DAMAGED))
    assert len({text for text, _ in found[-4:]}) == 4
    # An unnamed ZIP set aside in Subjects/UNKNOWN_SUBJECT/ (0.20.0): the hold that says what to do.
    unnamed = tmp_path / 'DicomUploads/Uploads/b.zip'
    unnamed.write_bytes(b'zip')
    found.append((prepare.set_aside(unnamed, prepare.HoldError('x'), cfg, None, '', True)[1], UNNAMED))
    assert found[-1][0] == prepare.NO_SUBJECT
    for dates in ([], ['20260101'], ['20260101', '20260301']):
        for listed in (None, set(), {'20260101'}):
            if dates:
                found.append((prepare.too_far_reason(dates, 40, '20260210', 'S001', 2, listed), TOO_FAR))
            for known in (True, False):
                found.append((prepare.unlisted_reason('S001', '20260210', dates, listed or set(), known), UNLISTED))
    for dates, listed in (([], {'20260101'}), (['20260101', '20260102'], {'20260101'}), (['2026AB01'], set()),
                          (['20260105'], {'20260104', '20260106'}), (['20260301'], {'20260101'}),
                          (['20260301'], set())):
        resolved, text = naming.resolve_date(dates, listed, False, 2, 'S001')
        assert resolved is None
        found.append((text, UNNAMED))
    for name in ('b.zip', 'S1_20261340.zip', 'S1_20260230.zip', 'S1_00000101.zip', 'S1_20260100.zip',
                 'CON_20260101.zip', 'S1_20260101_02.zip', 'S1_20260101_1.zip'):
        with pytest.raises(ValueError) as e:
            roster.parse_name(name)
        found.append((str(e.value), FILE_NAME))
    found += [(prepare.ENCRYPTED, ENCRYPTED), (prepare.UNSUPPORTED, ENCRYPTED), (prepare.AUDIT_HOLD, CONFLICT)]
    assert [(text, health.text_category(text)) for text, _ in found] == found


def test_an_issue_is_matched_on_its_held_reason_and_its_flags():
    """held_reason wins over reason (which can carry a note about where the ZIP is); zip_damaged is damaged and
    zip_changed a conflict whatever the text; an issue of 0.3.0 has no held_reason; no pattern: other."""
    clash = '; a ZIP with this name already waits in HELD_FOR_REVIEW; compare the two and delete one'
    text = prepare.too_far_reason(['20260101'], 40, '20260210', 'S001', 2, None)
    assert health.hold_category({'held_reason': text, 'reason': 'Expected ID_YYYYMMDD.zip' + clash}) == TOO_FAR
    assert health.hold_category({'reason': 'whatever', 'zip_damaged': 'EOFError'}) == DAMAGED
    assert health.hold_category({'reason': 'whatever', 'zip_changed': True}) == CONFLICT
    assert health.hold_category({'reason': 'The ZIP holds 2 studies; split it', 'zip_changed': True}) == STUDIES
    assert health.hold_category({'reason': 'Damaged, encrypted or still-copying ZIP; it is read again at the next '
                                           'run'}) == DAMAGED
    assert health.hold_category({'reason': 'Symbolic-link ZIPs are not accepted'}) == OTHER
    assert health.hold_category({'reason': 'something no release wrote'}) == OTHER
    # The naming step's holds before 51fbb10 (6d41a92), which gave no date and said "this subject".
    for text in OLD_NAMING:
        assert health.hold_category({'reason': text}) == UNNAMED, text


OLD_NAMING = ('The DICOM headers hold 2 StudyDates; split the ZIP, or name it ID_YYYYMMDD.zip by hand',
              'The DICOM StudyDate is not a valid date; name the ZIP ID_YYYYMMDD.zip by hand',
              'StudyDate is within 2 days of 2 listed dates for this subject; name the ZIP ID_YYYYMMDD.zip by hand',
              'StudyDate is not listed for this subject in the reference CSV (the nearest listed date is 5 days away); '
              'update the reference CSV or use --allow-unlisted-dates',
              'StudyDate is not listed for this subject in the reference CSV; update the reference CSV or use '
              '--allow-unlisted-dates')


# The date texts' wordings in the history (git log -S): the date: note had no dates before 51fbb10; the too-far hold
# (f93ecfb) gained its tolerance in 6d41a92 and its dates in 51fbb10, all before 0.3.0; the unlisted hold gained its
# dates and nearest listed date in 425269c (0.5.0).
OLD_TOO_FAR = ('DICOM StudyDate is {gap} days from the ZIP-name date; correct the ZIP name, or accept it with '
               '--accept-date-mismatch SUBJECT/SESSION',
               'DICOM StudyDate is {gap} days from the ZIP-name date (more than the 2-day tolerance); correct the ZIP '
               'name, or accept it with --accept-date-mismatch SUBJECT/SESSION',
               'DICOM StudyDate 20260101, 20260105 is {gap} days from the ZIP-name date 20260105 for S001 (more than '
               'the 2-day tolerance); correct the ZIP name, or accept it with --accept-date-mismatch SUBJECT/SESSION')
OLD_UNLISTED = 'Subject/date absent from reference CSV; update reference or use --allow-unlisted-dates for known IDs'


def test_every_date_wording_in_the_history_parses_to_its_gap():
    assert prepare.date_note_gap(prepare.OLD_DATE_NOTE) is None
    assert prepare.date_note_gap(prepare.date_note(['20260102'], '20260101', 'S001')) == 1
    assert prepare.date_note_gap(prepare.date_note(['20251201', '20260103'], '20260101', 'S-1_2 for x')) == 31
    assert prepare.date_note_gap(prepare.date_note(['2026', '20260111'], '20260101', 'S001')) == 10
    assert prepare.date_note_gap(prepare.date_note(['2026'], '20260101', 'S001')) is None  # no valid header date
    for wording in OLD_TOO_FAR:
        assert prepare.too_far_gap(wording.format(gap=40)) == 40
    for listed in (None, set(), {'20260101'}):
        assert prepare.too_far_gap(prepare.too_far_reason(['20260101', '20270101'], 365, '20260101', 'S001', 2,
                                                          listed)) == 365
    assert prepare.unlisted_gap(OLD_UNLISTED) == (None, '')
    assert health.hold_category({'reason': OLD_UNLISTED}) == UNLISTED
    assert prepare.unlisted_gap(prepare.unlisted_reason('S001', '20260110', ['20260110'], {'20260101'},
                                                        True)) == (9, '')
    assert prepare.unlisted_gap(prepare.unlisted_reason('S001', '20260102', [], {'20260101'}, True)) == (1, '')
    assert prepare.unlisted_gap(prepare.unlisted_reason('S001', '20260102', [], set(), True)) == (None, 'no_dates')
    assert prepare.unlisted_gap(prepare.unlisted_reason('S001', '20260102', ['20260102'], set(), False)) == \
        (None, 'not_known')
    for text in ('', 'Header StudyDate', 'something else'):
        assert prepare.date_note_gap(text) is None and prepare.too_far_gap(text) is None
        assert prepare.unlisted_gap(text) == (None, '')


# ---- plot 1: pipeline_status ---------------------------------------------------------------------------------------

def converted(status):
    return {'status': status, 'source_sha256': 'c'}


def session(sid, label, status='ready', conversion=None):
    return {'subject_id': sid, 'label': label, 'date': label[:8], 'status': status, 'content_sha256': 'c',
            **({'conversion': conversion} if conversion else {})}


# Each cause from a state with it: (key, entry, the reason select's readiness gives, the cause). The first match
# wins: a session not ready is "not prepared" whatever its reason, also when it belongs to no visit.
CAUSES = [('A/20200101', session('A', '20200101', 'failed'), 'not_converted', 'not prepared'),
          ('B/20200101', session('B', '20200101', conversion=converted('partial')), 'not_converted',
           'conversion partial'),
          ('C/20200101', session('C', '20200101', conversion=converted('failed')), 'not_converted',
           'conversion failed'),
          ('D/20200101', session('D', '20200101'), 'not_converted', 'not converted yet'),
          ('E/20200101', session('E', '20200101', conversion=converted('converted')), 'output_modified',
           'output modified'),
          ('F/20200101', session('F', '20200101', conversion=converted('converted')), 'needs_conversion',
           'needing a new conversion'),
          ('G/20200101', session('G', '20200101'), 'extraction_invalid', 'extraction changed'),
          ('H/20200101', session('H', '20200101'), 'recovery_open', "waiting for an interrupted run's recovery"),
          # 0.21.0: a session prepare or convert holds is not ready (selection.command.open_holds).
          ('P/20200101', session('P', '20200101'), 'held by prepare', 'held by prepare'),
          ('Q/20200101', session('Q', '20200101'), 'held by convert', 'held by convert'),
          ('I/20200101', session('I', '20200101'), 'accepted_partial', 'accepted partial, not allowed'),
          ('J/20200101', session('J', '20200101'), 'metadata_read_failed', 'headers unreadable'),
          ('K/2020XX01', session('K', '2020XX01'), 'undated', 'no session date'),
          ('L/20200101', session('L', '20200101'), data.WAITING, 'another upload of its session is not ready')]
NEXT_RUN = {'not converted yet', 'needing a new conversion', "waiting for an interrupted run's recovery",
            'another upload of its session is not ready'}


def cause_rows():
    """data.session_rows of a state with every cause, a described session and one outside the dates; two
    sessions of no visit (no subject), one prepared and one not."""
    sessions = {key: entry for key, entry, _, _ in CAUSES}
    sessions['M/20200101'] = session('M', '20200101', conversion=converted('converted'))
    sessions['N/20100101'] = session('N', '20100101', conversion=converted('converted'))
    sessions['unnamed'] = {'status': 'ready'}
    sessions['unnamed_failed'] = {'status': 'failed'}
    seen = [(key, entry, None if reason == 'undated' else date(2020, 1, 1), False, reason, False)
            for key, entry, reason, _ in CAUSES]
    seen += [('M/20200101', sessions['M/20200101'], date(2020, 1, 1), True, '', False),
             ('N/20100101', sessions['N/20100101'], date(2010, 1, 1), False, '', True)]
    return data.session_rows(state_of(sessions), seen)


def test_each_session_cause_and_who_acts():
    rows = cause_rows()
    causes = [health.session_cause(r) for r in rows]
    assert causes == [cause for *_, cause in CAUSES] + [None, None, 'no subject ID or label', 'not prepared']
    assert {cause for cause, who in health.SESSION_CAUSES if who == health.NEXT_RUN} == NEXT_RUN
    assert [cause for cause, _ in health.SESSION_CAUSES] == list(dict.fromkeys(
        [cause for *_, cause in CAUSES] + ['no subject ID or label']))


FOLDER_PATHS = {'HELD_FOR_REVIEW': 'DicomUploads/HELD_FOR_REVIEW/S9/x.zip',
                'CORRUPTED_FILE': 'DicomUploads/CORRUPTED_FILE/S9/x.zip', 'Uploads': 'DicomUploads/Uploads/x.zip',
                'elsewhere': 'DicomUploads/SubjectsSorted/S9/S9_20200101.zip'}


def test_the_zips_by_category_and_folder_and_the_fixed_table(tmp_path):
    """Every open prepare: issue is one ZIP, in the folder upload_root names (SubjectsSorted: elsewhere); the table
    lists every cause and every category in every folder, zeros included, and holds no issue's text."""
    cfg = cfg_at(tmp_path)
    issues = [hold(tmp_path / FOLDER_PATHS['CORRUPTED_FILE'], str(prepare.ZipDamaged('BadZipFile')),
                   zip_damaged='BadZipFile'),
              hold(tmp_path / FOLDER_PATHS['Uploads'], 'Damaged or still-copying ZIP (EOFError); checked again',
                   zip_damaged='EOFError'),
              hold(tmp_path / FOLDER_PATHS['elsewhere'], prepare.AUDIT_HOLD, 'S9', '20200101', zip_changed=True),
              hold(tmp_path / FOLDER_PATHS['HELD_FOR_REVIEW'],
                   prepare.unlisted_reason('S9', '20200101', ['20200101'], {'20200301'}, True), 'S9', '20200101'),
              hold(tmp_path / 'DicomUploads/HELD_FOR_REVIEW/a.zip', 'Symbolic-link ZIPs are not accepted'),
              issue('date', 'S9/20200101', 'S9', '20200101', prepare.date_note(['20200102'], '20200101', 'S9'))]
    status = {'zips': [('held for review', 2), ('damaged', 1), (('duplicate to delete', 'duplicates to delete'), 3)]}
    counts = health.pipeline_counts(state_of(issues=issues), cause_rows(), cfg, status)
    assert counts['zips'] == Counter({(DAMAGED, 'CORRUPTED_FILE'): 1, (DAMAGED, 'Uploads'): 1,
                                      (CONFLICT, 'elsewhere'): 1, (UNLISTED, 'HELD_FOR_REVIEW'): 1,
                                      (OTHER, 'HELD_FOR_REVIEW'): 1})
    assert (counts['total'], counts['described'], counts['outside'], counts['duplicates']) == (18, 1, None, 3)
    plot = tables.pipeline_status(counts, HEAD)
    assert len(plot.rows) == 15 + 10 * 4 and plot.columns == ['panel', 'cause', 'acts', 'folder', 'count']
    assert [(r['cause'], r['acts']) for r in plot.rows[:15]] == list(health.SESSION_CAUSES)
    assert [(r['cause'], r['folder']) for r in plot.rows[15:]] == [(c, f) for c in health.CATEGORIES
                                                                  for f in ('HELD_FOR_REVIEW', 'CORRUPTED_FILE',
                                                                            'Uploads', 'elsewhere')]
    assert sum(r['count'] for r in plot.rows[:15]) == 18 - 1 - 1  # every session but the described and outside
    # 0.24.1: a line per letter, then the duplicate copies, in neither panel, on their own line
    assert [line.split(' (')[0].split(';')[0] for line in plot.subtitle.split('\n')] == [
        HEAD[0], 'A: 1 of 18 uploads described', 'B: 5 ZIPs not prepared',
        '3 duplicate copies of prepared uploads wait in DUPLICATES/ to be deleted: leftovers, not problems']
    assert 'A: 1 of 18 uploads described; the other 16 by cause' in plot.subtitle
    needles = {'S9', '20200101', '20200102', str(tmp_path), *[i['reason'] for i in issues]}
    assert not [(v, n) for r in plot.rows for v in map(str, r.values()) for n in needles if n in v]
    # With dates, the subtitle counts the sessions outside them.
    counts = health.pipeline_counts(state_of(issues=issues), cause_rows(), cfg_at(tmp_path, date(2015, 1, 1)), status)
    assert counts['outside'] == 1 and '1 of 18 uploads described; 1 outside the dates; the other 16 by cause' in \
        tables.pipeline_status(counts, HEAD).subtitle
    assert '1 duplicate copy of prepared uploads waits' in tables.pipeline_status(
        dict(counts, duplicates=1), HEAD).subtitle


def test_held_why_lists_the_categories_largest_first_and_other_last():
    counts = {'zips': Counter({(OTHER, 'Uploads'): 5, (TOO_FAR, 'HELD_FOR_REVIEW'): 2, (DAMAGED, 'CORRUPTED_FILE'): 2,
                               (DAMAGED, 'Uploads'): 1, (STUDIES, 'HELD_FOR_REVIEW'): 2})}
    assert health.held_why(counts) == ['3 damaged or cut short', '2 DICOM date too far from the ZIP name',
                                       '2 several studies in one ZIP', '5 other']
    assert health.held_why({'zips': Counter()}) == []


def figure_texts(fig):
    return style.figure_text(fig)


def test_pipeline_status_draws_its_bars_and_says_when_a_panel_is_empty(tmp_path):
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import draw
    status = {'zips': [('held for review', 0), ('damaged', 0), (('duplicate to delete', 'duplicates to delete'), 0)]}
    rows = [r for r in cause_rows() if health.session_cause(r) is None]
    counts = health.pipeline_counts(state_of(), rows, cfg_at(tmp_path), status)
    with style.context():
        texts = figure_texts(draw.status_bars(tables.pipeline_status(counts, HEAD)))
        assert 'every upload is in the summary' in texts and 'no ZIP is held' in texts
        issues = [hold(tmp_path / FOLDER_PATHS[f], prepare.ENCRYPTED) for f in ('HELD_FOR_REVIEW', 'Uploads')]
        counts = health.pipeline_counts(state_of(issues=issues), cause_rows(), cfg_at(tmp_path), status)
        fig = draw.status_bars(tables.pipeline_status(counts, HEAD))
        texts = figure_texts(fig)
        left, right = fig.axes
        labels = sorted(((t.get_position()[1], t.get_text()) for t in left.get_yticklabels()), reverse=True)
        # Largest first (A's and the unnamed failed session), then the ties in the table's order.
        assert [text for _, text in labels][:3] == ['not prepared', 'conversion partial', 'conversion failed']
        colors = {tuple(p.get_facecolor()) for p in left.patches}
        from matplotlib.colors import to_rgba
        assert colors == {to_rgba(style.WHO_COLORS['the next run']), to_rgba(style.WHO_COLORS['a person'])}
        assert {tuple(p.get_facecolor()) for p in right.patches if p.get_width()} == {
            to_rgba(style.FOLDER_COLORS['HELD_FOR_REVIEW']), to_rgba(style.FOLDER_COLORS['Uploads'])}
        assert ENCRYPTED in texts and 'still in Uploads' in texts and 'Who acts next:' in texts


# ---- plot 2: date_gaps -----------------------------------------------------------------------------------------

def test_the_gap_bins_at_their_edges():
    assert [health.gap_bin(d) for d in (0, 2, 3, 7, 8, 31, 32, 365, 366, 4000, None)] == [
        '0-2 days', '0-2 days', '3-7 days', '3-7 days', '8-31 days', '8-31 days', '1-12 months', '1-12 months',
        'over a year', 'over a year', 'gap unknown']


def test_date_gaps_counts_prepared_against_held_and_the_csv_gaps(tmp_path):
    """Left: the date: notes (several header dates: the largest gap; the old wording: gap unknown) and the too-far
    holds; right: the unlisted holds by the gap to the nearest listed date, not in the CSV, no dates listed."""
    path = tmp_path / 'DicomUploads/HELD_FOR_REVIEW'
    issues = [issue('date', 'S1/20200101', 'S1', '20200101', prepare.date_note(['20200103'], '20200101', 'S1')),
              issue('date', 'S1/20200201', 'S1', '20200201', prepare.date_note(['20200202', '20200301'], '20200201',
                                                                                'S1')),
              issue('date', 'S2/20200101', 'S2', '20200101', prepare.OLD_DATE_NOTE),
              hold(path / 'a.zip', prepare.too_far_reason(['20200110'], 9, '20200101', 'S3', 2, None)),
              hold(path / 'b.zip', OLD_TOO_FAR[0].format(gap=400)),
              hold(path / 'c.zip', prepare.unlisted_reason('S4', '20200108', [], {'20200101'}, True)),
              hold(path / 'd.zip', prepare.unlisted_reason('S4', '20200108', [], set(), True)),
              hold(path / 'e.zip', prepare.unlisted_reason('S5', '20200108', [], set(), False)),
              hold(path / 'f.zip', OLD_UNLISTED),
              hold(path / 'g.zip', 'Encrypted ZIP; upload an unencrypted export')]
    counts = health.gap_counts(state_of(issues=issues))
    assert counts['left'] == Counter({('0-2 days', 'prepared'): 1, ('8-31 days', 'prepared'): 1,
                                      ('gap unknown', 'prepared'): 1, ('8-31 days', 'held'): 1,
                                      ('over a year', 'held'): 1})
    assert counts['right'] == Counter({'3-7 days': 1, health.NO_DATES: 1, health.NOT_KNOWN: 1, 'gap unknown': 1})
    plot = tables.date_gaps(counts, HEAD, health.GAP_BINS, (health.NOT_KNOWN, health.NO_DATES),
                            (health.PREPARED_PART, health.HELD_PART))
    assert not plot.skip and len(plot.rows) == 6 * 2 + 8
    assert [r['bin'] for r in plot.rows if r['panel'] == 'right'] == [*health.GAP_BINS, health.NOT_KNOWN,
                                                                     health.NO_DATES]
    assert 'A: 3 prepared uploads' in plot.subtitle and '2 ZIPs held for it' in plot.subtitle
    # 0.24.1: a line per letter
    assert [line[:3] for line in plot.subtitle.split('\n')[1:]] == ['A: ', 'B: ']
    assert plot.subtitle.split('\n')[1].endswith('in whole days')
    empty = tables.date_gaps(health.gap_counts(state_of(issues=issues[-1:])), HEAD, health.GAP_BINS,
                             (health.NOT_KNOWN, health.NO_DATES), (health.PREPARED_PART, health.HELD_PART))
    assert empty.skip == 'no dates differ'


def test_date_gaps_draws_its_two_panels():
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import draw
    counts = {'left': Counter({('0-2 days', 'prepared'): 30, ('1-12 months', 'held'): 3,
                               ('1-12 months', 'prepared'): 2}), 'right': Counter({'3-7 days': 2, health.NO_DATES: 1})}
    plot = tables.date_gaps(counts, HEAD, health.GAP_BINS, (health.NOT_KNOWN, health.NO_DATES),
                            (health.PREPARED_PART, health.HELD_PART))
    with style.context():
        fig = draw.gap_bins(plot)
        texts = figure_texts(fig)
    assert {'DICOM StudyDate against the ZIP-name date', 'ZIP-name date against the reference CSV',
            'prepared, ZIP-name date kept', 'held: too far apart', 'held: not in the reference CSV'} <= set(texts)
    left, right = fig.axes
    assert len(left.get_xticks()) == 6 and len(right.get_xticks()) == 8
    assert sorted(p.get_height() for p in left.patches) == [2, 3, 30]


# ---- plot 3: the problem timeline ------------------------------------------------------------------------------

def problem_state(tmp_path):
    """S1: described 2015 and 2016, not converted 2017, a held _2 ZIP on 2016's date, a damaged ZIP of 2018. S2:
    described 2015, a session waiting for another of its visit, which is partial. S9 has no described visit: a
    held ZIP of 2019. Unplaced: an undated session, a session of no subject, an unnamed held ZIP. Outside the dates
    (from 2015): a held ZIP of 2012."""
    path = tmp_path / 'DicomUploads/HELD_FOR_REVIEW'
    rows = [{'subject_id': s, 'upload': label, 'date': visit, 'prepared': 'ready', 'conversion': conversion,
             'accepted_partial': '', 'described': described, 'reason': reason, 'outside_dates': 'false'}
            for s, label, visit, conversion, described, reason in (
                ('S1', '20150101', '2015-01-01', 'converted', 'true', ''),
                ('S1', '20160101', '2016-01-01', 'converted', 'true', ''),
                ('S1', '20170101', '2017-01-01', 'not converted', 'false', 'not_converted'),
                ('S2', '20150601', '2015-06-01', 'converted', 'true', ''),
                ('S2', '20160601', '2016-06-01', 'converted', 'false', data.WAITING),
                ('S2', '20160601_2', '2016-06-01', 'partial', 'false', 'not_converted'),
                ('S3', '2015XX01', '', 'converted', 'false', 'undated'),
                ('', '', '', 'converted', 'false', data.NOT_IDENTIFIED))]
    issues = [hold(path / 'S1_20160101_2.zip', 'The ZIP holds 2 studies; split it', 'S1', '20160101_2'),
              hold(path / 'S1_20180101.zip', str(prepare.ZipDamaged('EOFError')), 'S1', '20180101',
                   zip_damaged='EOFError'),
              hold(path / 'S9_20190101.zip', prepare.ENCRYPTED, 'S9', '20190101'),
              hold(path / 'x.zip', 'No StudyDate in the DICOM headers; name the ZIP ID_YYYYMMDD.zip by hand', 'S1'),
              hold(path / 'S1_20120101.zip', prepare.ENCRYPTED, 'S1', '20120101')]
    scope = [{'subject_id': 'S1', 'visits': [{'day': date(2015, 1, 1).toordinal()},
                                             {'day': date(2016, 1, 1).toordinal()}]},
             {'subject_id': 'S2', 'visits': [{'day': date(2015, 6, 1).toordinal()}]}]
    return state_of(issues=issues), rows, scope


def test_the_problem_visits_their_kinds_and_the_unplaced(tmp_path):
    state, rows, scope = problem_state(tmp_path)
    found = health.problems(state, rows, cfg_at(tmp_path, date(2015, 1, 1)))
    d = {k: date(*k).toordinal() for k in ((2016, 1, 1), (2017, 1, 1), (2018, 1, 1), (2016, 6, 1), (2019, 1, 1))}
    assert found['placed'] == {'S1': {d[(2017, 1, 1)]: {'not converted'}, d[(2016, 1, 1)]: {'held'},
                                      d[(2018, 1, 1)]: {'damaged'}},
                               'S2': {d[(2016, 6, 1)]: {'not converted'}}, 'S9': {d[(2019, 1, 1)]: {'held'}}}
    assert found['unplaced'] == 3  # the undated session, the session of no subject, the unnamed ZIP
    # Without dates, the ZIP of 2012 is placed too.
    assert date(2012, 1, 1).toordinal() in health.problems(state, rows, cfg_at(tmp_path))['placed']['S1']
    lanes = health.problem_lanes(scope, found['placed'])
    assert [(lane['row'], lane['other'], lane['subject']) for lane in lanes] == [(1, None, 'S1'), (2, None, 'S2'),
                                                                               (None, 1, 'S9')]
    s1 = lanes[0]
    assert [(v['x'], v['described'], v['problems']) for v in s1['visits']] == [
        (0.0, True, []), (1.0, True, ['held']), (2.0, False, ['not converted']), (3.0, False, ['damaged'])]
    assert s1['follow'] == 3.0 and lanes[2]['visits'] == [{'x': 0.0, 'day': d[(2019, 1, 1)], 'described': False,
                                                           'problems': ['held']}]
    # 0.17.0: the day numbers plots/'s calendar axis reads: each visit's, and the follow-up line's ends.
    assert [v['day'] for v in s1['visits']] == [date(2015, 1, 1).toordinal(), d[(2016, 1, 1)], d[(2017, 1, 1)],
                                                d[(2018, 1, 1)]]
    assert s1['follow_days'] == (date(2015, 1, 1).toordinal(), d[(2018, 1, 1)])
    assert (s1['chain_days'], s1['after_days']) == (None, None)
    from mri_dicom_pipeline.plots import timelines
    data_ = tables.problem_timeline(lanes, HEAD, None, found['unplaced']).data
    assert [timelines._right_label(data_, lane) for lane in lanes] == [
        '2 described · 1 held · 1 damaged · 1 not converted', '1 described · 1 not converted', '1 held']
    assert [timelines.lane_label(lane, False) for lane in lanes] == ['row 1', 'row 2', 'other 1']
    assert [timelines.lane_label(lane, True) for lane in lanes] == ['S1', 'S2', 'S9']
    assert data_['x_max'] == 3
    assert tables.problem_timeline([], HEAD, None, 3).skip == 'no session has a problem'


def test_the_four_kinds_are_drawn_and_a_problem_on_a_described_visit_keeps_both(tmp_path):
    """Page 1 in plots/deidentified/ and with IDs: every described visit a box, every problem a mark of its kind below
    it; on S1's 2016 visit both the box and the held mark; the legend names the box and the four kinds; the subtitle
    the problems not drawn; the boxes take timelines.pdf's size. 0.17.0: the copy with IDs (plots/'s) places each box
    and mark at its date in calendar years."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import timelines
    state, rows, scope = problem_state(tmp_path)
    rows.append(dict(rows[0], subject_id='S2', upload='20170601', date='2017-06-01', described='false',
                     reason='metadata_read_failed'))
    found = health.problems(state, rows, cfg_at(tmp_path, date(2015, 1, 1)))
    lanes = health.problem_lanes(scope, found['placed'])
    like = tables.timelines([{'row': 1, 'subject': 'S1', 'group': '', 'follow': 1.0, 'chain': None, 'after': None,
                              'visits': [{'x': 0.0, 'not_ready': False, 'cells': ['filled', 'filled']}]}],
                            ['T1', 'FLAIR'], HEAD, '', 'master', False)
    plot = tables.problem_timeline(lanes, HEAD, like, found['unplaced'])
    with style.context():
        fig = timelines.page(plot, 0)
        texts = figure_texts(fig)
        calendar = timelines.page(plot, 0, ids=True)
        copy = figure_texts(calendar)
    ax = fig.axes[0]
    boxes = next(c for c in ax.collections if c.get_gid() == 'filled')
    assert len(boxes.get_paths()) == 3  # S1's two described visits and S2's one
    marks = {line.get_gid(): list(zip(line.get_xdata(), line.get_ydata())) for line in ax.get_lines()
             if (line.get_gid() or '').startswith('problem ')}
    assert sorted(marks) == ['problem damaged', 'problem held', 'problem not converted', 'problem other']
    s1_held = [(x, y) for x, y in marks['problem held'] if y > 2]
    assert s1_held and s1_held[0][0] == 1.0  # S1's lane is the top one, y 3
    box_x = [path.vertices[:, 0].mean() for path in boxes.get_paths()]
    box_y = [path.vertices[:, 1].min() for path in boxes.get_paths()]
    assert any(abs(x - 1.0) < 0.05 and y > 3 for x, y in zip(box_x, box_y))  # the box above the line, the mark below
    assert s1_held[0][1] < 3
    assert [t for t in texts if t in ('described session', 'held ZIP', 'damaged ZIP', 'not converted',
                                      'other problem')] == ['described session', 'held ZIP', 'damaged ZIP',
                                                            'not converted', 'other problem']
    joined = ' '.join(' '.join(texts).split())
    assert '3 problems have no subject or date and are not drawn' in joined and 'could qualify' not in joined
    assert "years since the subject's first described or problem session" in texts
    assert [t for t in texts if t.startswith(('row ', 'other ')) and t != 'other problem'] == [
        'row 1', 'row 2', 'other 1']
    assert [t for t in copy if t in ('S1', 'S2', 'S9')] == ['S1', 'S2', 'S9'] and 'other 1' not in copy
    assert '"row N" is the subject\'s row in subjects.csv; "other N" is a subject with no described session' in texts
    assert timelines.fit(plot, False)['box'] == timelines.box_inches(like, False)
    # 0.17.0: on calendar years, from 1 January 2015 to 1 January 2020 (S9's held ZIP of 2019), labelled "year".
    from mri_dicom_pipeline.plots.measure_timeline import year_x
    ax = calendar.axes[0]
    span = 2020 - 2015
    assert ax.get_xlim() == (2015 + timelines.X_FROM * span, 2015 + span * timelines.X_TO)
    assert ax.get_xlabel() == 'year' and "x is the session's date" in ' '.join(' '.join(copy).split())
    boxes = next(c for c in ax.collections if c.get_gid() == 'filled')
    days = [v['day'] for lane in lanes for v in lane['visits'] if v['described']]
    middles = [(path.get_extents().x0 + path.get_extents().x1) / 2 for path in boxes.get_paths()]
    assert sorted(round(x, 9) for x in middles) == sorted(round(year_x(day), 9) for day in days)
    held = [x for line in ax.get_lines() if line.get_gid() == 'problem held' for x in line.get_xdata()]
    assert sorted(held) == [year_x(date(2016, 1, 1).toordinal()), year_x(date(2019, 1, 1).toordinal())]


def evaluated(subject, *days, qualifies=False):
    return {'subject_id': subject, 'qualifies': qualifies,
            'visits': [{'day': d, 'criteria': {'status': status}} for d, status in days]}


def test_up_to_n_more_once_every_problem_visit_qualified():
    """2 visits 9 to 15 months apart: A has one qualifying visit and a problem a year later (counts); B qualifies
    now (never counted); C's problem is too close (no chain); D has no described visit, two problems a year apart
    (counts); E's not-qualifying visit stays out of its chain."""
    cfg = cfg_at('.', lo=273, hi=457, min_visits=2)
    scope = [evaluated('A', (0, 'qualifying')), evaluated('B', (0, 'qualifying'), (365, 'qualifying'), qualifies=True),
             evaluated('C', (0, 'qualifying')), evaluated('E', (0, 'not_qualifying'))]
    placed = {'A': {365: {'held'}}, 'B': {800: {'held'}}, 'C': {30: {'other'}}, 'D': {10: {'held'}, 400: {'damaged'}},
              'E': {365: {'not converted'}}}
    assert health.more_once_fixed(scope, placed, cfg) == 2
    assert health.more_once_fixed(scope, {'C': {30: {'other'}}}, cfg) == 0
    plot = tables.problem_timeline(health.problem_lanes([], {'D': placed['D']}), HEAD, None, 0, 2)
    from mri_dicom_pipeline.plots import timelines
    assert '; up to 2 more subjects could qualify, if every problem session qualified' in timelines._problem_notes(
        plot.data)


def result_text(once_fixed, master=True):
    r = {'status': Counter(qualifying=1), 'with_qualifying': 1, 'now': 1, 'after': 1, 'fail': Counter(),
         'chain_span': Counter()}
    if once_fixed is not None:
        r['once_fixed'] = once_fixed
    return '\n'.join(summary._result(r, master))


def test_the_once_fixed_line_shows_only_with_a_number():
    assert '  once fixed      up to 3 more subjects, if every problem session qualified' in result_text(3)
    assert '  once fixed      up to 1 more subject, if every problem session qualified' in result_text(1)
    assert 'once fixed' not in result_text(0) and 'once fixed' not in result_text(None)
    assert 'once fixed' not in result_text(3, master=False)


# ---- plot 4: select_outcomes -----------------------------------------------------------------------------------

AVAILABILITY = {'evaluated': 980, 'not_ready': 3, 'outside': None,
                'roles': [('T1', Counter(selected=700, selected_fallback=210, review_required=50,
                                         no_eligible_candidate=5, missing=15)),
                          ('FLAIR', Counter(selected=650, review_required=10, missing=320))]}


def test_select_outcomes_lists_every_outcome_and_draws_review_in_the_review_gray():
    plot = tables.select_outcomes(AVAILABILITY, HEAD, summary.OUTCOME_ORDER)
    assert plot.columns == ['modality', 'outcome', 'sessions', 'percent']
    assert [(r['modality'], r['outcome']) for r in plot.rows] == [(m, o) for m in ('T1', 'FLAIR')
                                                                  for o in summary.OUTCOME_ORDER]
    assert {(r['modality'], r['outcome']): r['sessions'] for r in plot.rows if r['sessions']} == {
        (m, o): n for m, c in AVAILABILITY['roles'] for o, n in c.items()}
    assert next(r['percent'] for r in plot.rows if (r['modality'], r['outcome']) == ('T1', 'review_required')) == 5.1
    # 0.24.1: no "980 evaluated sessions; " first: they are the Included line's sessions
    assert plot.subtitle == f'{HEAD[0]}\n3 sessions not ready (source_not_ready) not in the bars'
    assert tables.select_outcomes(dict(AVAILABILITY, roles=[]), HEAD, summary.OUTCOME_ORDER).skip == \
        'select listed no modality'
    assert tables.select_outcomes(dict(AVAILABILITY, evaluated=0, roles=[('T1', Counter())]), HEAD,
                                  summary.OUTCOME_ORDER).skip == 'no evaluated session'
    assert style.OUTCOME_COLORS['review_required'] == style.OTHER == '#b3b3b3'
    pytest.importorskip('matplotlib')
    from matplotlib.colors import to_hex
    from mri_dicom_pipeline.plots import draw
    with style.context():
        fig = draw.outcome_bars(plot)
        texts = figure_texts(fig)
    bars = [(round(p.get_y() + p.get_height() / 2), p.get_width(), to_hex(p.get_facecolor()))
            for p in fig.axes[0].patches]
    assert (1, 50, style.OTHER) in bars and (0, 10, style.OTHER) in bars  # T1 on top
    assert [b for b in bars if b[2] == style.OTHER] == [(1, 50, style.OTHER), (0, 10, style.OTHER)]
    assert {'700', '210', '50', '650', '320'} <= set(texts) and '10' not in texts  # too narrow for its count
    assert [t for t in texts if t in summary.OUTCOME_ORDER] == ['selected', 'selected_fallback', 'review_required',
                                                               'no_eligible_candidate', 'missing']


# ---- 0.16.1: a failed new session gets one mark, and one visit's marks sit side by side --------------------------

def failed_state(tmp_path, monkeypatch):
    """S1: a new session whose prepare failed for want of free space, as prepare writes it: a session entry with
    status failed and a prepare: issue with the same subject and label, its text check_free_space's own. S2: a ready,
    described session, and a ZIP of the same date held because its contents differ from that session's."""
    from collections import namedtuple
    source = tmp_path / 'S1_20200101.zip'
    with zipfile.ZipFile(source, 'w') as archive:
        archive.writestr('a.dcm', b'x' * 100)
    usage = namedtuple('usage', 'total used free')
    monkeypatch.setattr(prepare.shutil, 'disk_usage', lambda root: usage(1000, 1000, 0))
    with pytest.raises(ValueError) as error:
        prepare.check_free_space(source, tmp_path, tmp_path)
    failed = prepare.hold_issue('prepare:' + str(source), 'S1', '20200101', error.value, source)
    path = tmp_path / 'DicomUploads/HELD_FOR_REVIEW/S2_20190301.zip'
    text = next(t for _, t in code_texts(prepare) if t.startswith('Different DICOM contents'))  # prepare_one's
    conflict = prepare.hold_issue('prepare:' + str(path), 'S2', '20190301', prepare.HoldError(text), path)
    sessions = {'S1/20200101': {'subject_id': 'S1', 'label': '20200101', 'date': '20200101', 'status': 'failed'},
                'S2/20190301': session('S2', '20190301', conversion=converted('converted'))}
    seen = [('S2/20190301', sessions['S2/20190301'], date(2019, 3, 1), True, '', False),
            ('S1/20200101', sessions['S1/20200101'], date(2020, 1, 1), False, 'not_converted', False)]
    state = state_of(sessions, [failed, conflict])
    scope = [{'subject_id': 'S2', 'visits': [{'day': date(2019, 3, 1).toordinal()}]}]
    return state, data.session_rows(state, seen), scope


def test_a_failed_new_session_is_one_other_problem(tmp_path, monkeypatch):
    """0.16.1: the failed session's row is placed as other (not prepared), and the issue with its subject and label
    is not placed again: one other mark, the right label "1 other". pipeline_status's ZIP panel and the held, why line
    still count the issue, as they count ZIPs; the unplaced count is unchanged. S2's held ZIP of an existing, ready
    session still gets a held mark beside its described box."""
    state, rows, scope = failed_state(tmp_path, monkeypatch)
    assert [health.session_cause(r) for r in rows] == [None, health.NOT_PREPARED]
    assert health.text_category(state.data['issues']['prepare:' + str(tmp_path / 'S1_20200101.zip')]['reason']) \
        == OTHER
    cfg = cfg_at(tmp_path)
    found = health.problems(state, rows, cfg)
    d1, d2 = date(2020, 1, 1).toordinal(), date(2019, 3, 1).toordinal()
    # 0.26.0: and each placed problem's cause, for summarize.listed (data/listed_sessions.csv's cause column)
    assert found == {'placed': {'S1': {d1: {'other'}}, 'S2': {d2: {'held'}}}, 'unplaced': 0,
                     'causes': {('S1', d1): {health.NOT_PREPARED}, ('S2', d2): {CONFLICT}}}
    lanes = health.problem_lanes(scope, found['placed'])
    plot = tables.problem_timeline(lanes, HEAD, None, found['unplaced'])
    from mri_dicom_pipeline.plots import timelines
    assert [(timelines.lane_label(lane, False), timelines._right_label(plot.data, lane)) for lane in lanes] == [
        ('row 1', '1 described · 1 held'), ('other 1', '1 other')]
    status = {'zips': [('held for review', 1), ('damaged', 0), (('duplicate to delete', 'duplicates to delete'), 0)]}
    counts = health.pipeline_counts(state, rows, cfg, status)
    assert counts['zips'] == Counter({(OTHER, 'elsewhere'): 1, (CONFLICT, 'HELD_FOR_REVIEW'): 1})
    assert health.held_why(counts) == ['1 conflicts with a prepared upload', '1 other']
    assert counts['sessions'] == Counter({health.NOT_PREPARED: 1})
    pytest.importorskip('matplotlib')
    with style.context():
        fig = timelines.page(plot, 0)
    ax = fig.axes[0]
    marks = {line.get_gid(): list(zip(line.get_xdata(), line.get_ydata())) for line in ax.get_lines()
             if (line.get_gid() or '').startswith('problem ')}
    assert sorted(marks) == ['problem held', 'problem other']
    assert len(marks['problem other']) == 1 and marks['problem other'][0][1] < 1  # S1, the lower lane
    (held_x, held_y), = marks['problem held']
    boxes = next(c for c in ax.collections if c.get_gid() == 'filled')
    (box,) = [path.get_extents() for path in boxes.get_paths()]
    assert held_x == (box.x0 + box.x1) / 2 == 0.0 and box.y0 > 2 > held_y > 1  # S2's lane, its box above the mark


def drawn_marks(fig):
    """A problem timeline page's marks: [(kind, x, y)], sorted by y then x."""
    ax = fig.axes[0]
    return sorted(((line.get_gid()[len('problem '):], x, y) for line in ax.get_lines()
                   if (line.get_gid() or '').startswith('problem ') for x, y in zip(line.get_xdata(),
                                                                                       line.get_ydata())),
                  key=lambda m: (m[2], m[1]))


def test_one_visits_marks_sit_side_by_side_on_a_single_marks_row():
    """0.16.1: the marks of one visit sit on the row of a single mark, centred on the visit's x, in PROBLEM_MARKS'
    order, MARK_GAP_PT apart, at the y of a single mark of their largest size; a single mark is where 0.16.0 put it:
    at the visit's x, half its size below the top of the marks (the lane's line less half a box gap). Until 0.16.0 the
    second mark sat below the first, toward the next lane."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import timelines
    visits = [{'x': 0.0, 'described': True, 'problems': ['held', 'damaged']},
              {'x': 1.5, 'described': False, 'problems': ['held', 'not converted', 'other']},
              {'x': 3.0, 'described': True, 'problems': ['held']},
              {'x': 4.5, 'described': False, 'problems': ['other']}]
    lanes = [{'row': 1, 'other': None, 'subject': 'S1', 'group': '', 'follow': 4.5, 'chain': None, 'after': None,
              'visits': visits, 'counts': {'described': 2, 'held': 3, 'damaged': 1, 'not converted': 1, 'other': 2}},
             {'row': 2, 'other': None, 'subject': 'S2', 'group': '', 'follow': 4.5, 'chain': None, 'after': None,
              'visits': [{'x': 4.5, 'described': True, 'problems': []}],
              'counts': {'described': 1, 'held': 0, 'damaged': 0, 'not converted': 0, 'other': 0}}]
    plot = tables.problem_timeline(lanes, HEAD, None, 0)
    with style.context():
        fig = timelines.page(plot, 0)
    ax = fig.axes[0]
    position, (x0, x1) = ax.get_position(), ax.get_xlim()
    x_pt = position.width * style.WIDTH_IN * 72 / (x1 - x0)  # points per year
    lane_in = position.height * fig.get_figheight() / (len(lanes) + 0.2)
    top = 2 - timelines.CELL_GAP / 2  # S1's lane is y 2; no boxes_like, so the gap is CELL_GAP of a lane

    per_point = 1 / (lane_in * 72)

    def single_y(kind):
        return top - style.PROBLEM_MARKS[kind][2] * per_point * 0.5

    marks = drawn_marks(fig)
    assert all(1.5 < y < 2 for _, _, y in marks)  # all on S1's lane, below its line
    by_visit = {}
    for kind, x, y in marks:
        visit = min(visits, key=lambda v: abs(v['x'] - x))
        by_visit.setdefault(visit['x'], []).append((kind, x, y))
    for v in visits:
        found = sorted(by_visit[v['x']], key=lambda m: m[1])
        kinds = v['problems']
        assert [kind for kind, _, _ in found] == kinds  # left to right in PROBLEM_MARKS' order
        assert len({y for _, _, y in found}) == 1  # one row
        assert found[0][2] == single_y(max(kinds, key=lambda k: style.PROBLEM_MARKS[k][2]))
        widths = [timelines.mark_width(kind) for kind in kinds]
        offsets = [(x - v['x']) * x_pt for _, x, _ in found]
        left_end, right_end = offsets[0] - widths[0] / 2, offsets[-1] + widths[-1] / 2
        assert abs(left_end + right_end) < 1e-6  # symmetric about the visit's x
        for k in range(1, len(kinds)):  # each next to the one before, MARK_GAP_PT apart
            gap = (offsets[k] - widths[k] / 2) - (offsets[k - 1] + widths[k - 1] / 2)
            assert abs(gap - timelines.MARK_GAP_PT) < 1e-6
        if len(kinds) == 1:
            assert found == [(kinds[0], v['x'], single_y(kinds[0]))]  # where 0.16.0 put it
    lowest = min(single_y(kind) for kind in style.PROBLEM_MARKS)
    assert min(y for _, _, y in marks) >= lowest  # no mark sits lower than a single mark does
    assert timelines.mark_offsets(['held']) == [0.0]
    assert timelines.mark_width('other') == pytest.approx(5.5 * 2 ** 0.5 + 0.5)  # the diamond's corners
    assert timelines.mark_width('not converted') == 8.0
