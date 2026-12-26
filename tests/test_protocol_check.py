"""The protocol check of 0.30.0: select's protocol_change, which now also compares TR, TE, inversion time and flip
angle (selection.command), and summarize's odd settings (summarize.settings): the scans whose TR, TE, TI or flip angle
is the odd one out among the scans of their modality and family, in data/protocol_odd_scans.csv, with every value of
every scan type in data/protocol_settings.csv and counts in the summary's Protocol check block.

The rule's tests work on rows written here. The end-to-end tests run prepare, convert, select and summarize on a
synthetic study of 3 subjects with 4 sessions each, a 3D T1 and a 3D FLAIR at every session; one T1 has another TR
and flip angle. Every ID, date and value is made up.
"""
import csv
import json

from pydicom.uid import generate_uid
import pytest

from mri_dicom_pipeline import runner
from mri_dicom_pipeline.selection import command as selection
from mri_dicom_pipeline.summarize import settings, summary
from support import archive_objects, call, fake_converter_script

from test_selection import FLAIR, T1, select, series


@pytest.fixture(autouse=True)
def realistic_converter(monkeypatch):
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')


# ---- one value or two ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize('a, b, differs', [
    (2300.0, 2300.0, False), (2300.0, 2400.0, False), (2300.0, 2415.0, False),  # within 5% of the larger
    (2300.0, 2430.0, True), (2300.0, 1900.0, True), (8.0, 9.0, True), (2.98, 3.1, False),
    (None, None, False), (900.0, None, True), (None, 900.0, True), (0.0, 0.0, False)])
def test_two_values_of_a_setting_differ_past_5_percent_or_when_one_is_missing(a, b, differs):
    assert selection.setting_differs(a, b) is differs
    assert selection.setting_differs(b, a) is differs


def change_rows(*facts):
    """One subject's T1 rows, one session per dict of facts (None: a session without a winner)."""
    base = {'manufacturer': 'GE', 'model': 'Premier', 'field_t': 3.0, 'family': 'T1_3D_IRGRE', 'mr_acq': '3D',
            'native_max_mm': 1.0, 'tr_ms': 6.0, 'te_ms': 2.4, 'ti_ms': 450.0, 'flip_deg': 13.0}
    return [{'subject_id': 'S001', 'session': f'2026010{k}', 'role': 'T1',
             '_change': None if own is None else dict(base, **own)} for k, own in enumerate(facts, 1)]


def changes(*facts):
    rows = change_rows(*facts)
    selection._protocol_changes(rows)
    return [row.get('protocol_change') for row in rows]


def test_protocol_change_names_the_settings_that_differ_from_the_previous_session():
    # a subject's first session has nothing to compare with; the same settings change nothing
    assert changes({}, {}) == [None, []]
    # each setting alone, then all four, in a fixed order after the fields of before 0.30.0
    assert changes({}, {'tr_ms': 9.0}) == [None, ['tr_ms']]
    assert changes({}, {'te_ms': 4.0}) == [None, ['te_ms']]
    assert changes({}, {'ti_ms': 900.0}) == [None, ['ti_ms']]
    assert changes({}, {'flip_deg': 8.0}) == [None, ['flip_deg']]
    assert changes({}, {'model': 'Signa', 'native_max_mm': 1.5, 'tr_ms': 9.0, 'te_ms': 4.0, 'ti_ms': 900.0,
                        'flip_deg': 8.0}) == [None, ['model', 'native_max_mm', 'tr_ms', 'te_ms', 'ti_ms', 'flip_deg']]
    # within 5% is the same value
    assert changes({}, {'tr_ms': 6.2, 'te_ms': 2.5, 'ti_ms': 460.0}) == [None, []]
    # a setting one scan records and the other does not is a change; one neither records is none
    assert changes({}, {'ti_ms': None}) == [None, ['ti_ms']]
    assert changes({'ti_ms': None}, {'ti_ms': None}) == [None, []]
    # each session is compared with the one before it, and a session without a winner is skipped
    assert changes({}, {'tr_ms': 9.0}, {'tr_ms': 9.0}, None, {}) == [None, ['tr_ms'], [], None, ['tr_ms']]


# ---- the rule: which values are odd -------------------------------------------------------------------------------

def test_values_with_no_gap_between_them_are_one_value():
    assert settings.value_groups([]) == []
    assert settings.value_groups([2300.0, 1900.0, 2300.0]) == [[1900.0], [2300.0, 2300.0]]
    # each within 5% of the one below it: one group, however wide the run
    assert settings.value_groups([100.0, 104.0, 108.0, 113.0, 118.0]) == [[100.0, 104.0, 108.0, 113.0, 118.0]]
    assert settings.value_groups([100.0, 104.0, 111.0]) == [[100.0, 104.0], [111.0]]


@pytest.mark.parametrize('sizes, found', [
    ([], []),
    ([9], ['too_few_scans']), ([8, 1], ['too_few_scans'] * 2),  # fewer than 10 scans record the setting
    ([10], ['usual']), ([9, 1], ['usual', 'odd']), ([8, 1, 1], ['usual', 'odd', 'odd']),
    ([7, 1, 1, 1], ['no_usual_value'] * 4),  # 3 of 10 would be odd: more than 1 in 5
    ([1] * 10, ['no_usual_value'] * 10),
    ([18, 2], ['usual', 'usual']), ([37, 2], ['usual', 'usual']),  # 2 scans are odd from 40 scans on
    ([38, 2], ['usual', 'odd']), ([38, 2, 1], ['usual', 'odd', 'odd']),
    ([60, 40], ['usual', 'usual']), ([60, 37, 3], ['usual', 'usual', 'odd']),  # two usual protocols
    ([95, 5], ['usual', 'odd']), ([94, 6], ['usual', 'usual']),  # at most 1 in 20
    ([70, 5, 5, 5, 5, 5, 5], ['no_usual_value'] * 7)])
def test_a_value_few_scans_have_is_odd_when_the_type_has_a_usual_one(sizes, found):
    assert settings.judge(sizes) == found


def scan_row(subject, session, role='T1', family='T1_3D_IRGRE', number=3, **values):
    own = {'tr_ms': '6', 'te_ms': '2.4', 'ti_ms': '450', 'flip_deg': '13', **values}
    return {'subject_id': subject, 'session': session, 'date': f'{session[:4]}-{session[4:6]}-{session[6:]}',
            'role': role, 'family': family, 'counted': 'true', 'series_number': str(number),
            'source': f'{subject}/{session}/{role}_{number}.nii.gz', 'manufacturer': 'GE', 'model': 'Premier',
            'field_t': '3', **own}


def visits(rows):
    found = {}
    for row in rows:
        found.setdefault((row['subject_id'], row['session']), []).append(row)
    return [{'scans': own} for _, own in sorted(found.items())]


def study_rows():
    """12 T1 scans of 3 subjects: 10 alike, one with TR 9 and flip angle 20, one with no TI and a TE within 5%. With
    them: 3 T1 scans of another family (too few), 10 FLAIR scans whose TR is 6000 in 6 and 9000 in 4 (two usual
    values), a reformat select does not count, and a DWI, which is not listed."""
    rows = [scan_row(f'S00{1 + k % 3}', f'2015010{1 + k // 3}') for k in range(10)]
    rows += [scan_row('S002', '20150104', tr_ms='9', flip_deg='20'),
             scan_row('S003', '20150104', ti_ms='', te_ms='2.5')]
    rows += [scan_row('S001', f'2016020{k}', family='T1_2D_SE', tr_ms='500', te_ms='10', ti_ms='', flip_deg='90')
             for k in (1, 2, 3)]
    rows += [scan_row(f'S00{1 + k % 3}', f'2015010{1 + k // 3}', 'FLAIR', 'FLAIR_3D', 5,
                      tr_ms='6000' if k < 6 else '9000', te_ms='120', ti_ms='1700', flip_deg='90') for k in range(10)]
    rows += [dict(scan_row('S001', '20150101', number=300, tr_ms='99'), counted='false'),
             scan_row('S001', '20150101', 'DWI', 'DWI_TENSOR', 9, tr_ms='8000')]
    return rows


LISTED = ['T1', 'T1_POST', 'FLAIR']


def test_the_check_finds_the_odd_scans_of_each_type():
    found = settings.scans(visits(study_rows()), LISTED)
    assert len(found) == 25  # the counted scans of the listed modalities
    result = settings.check(found)
    assert [(t['modality'], t['family'], t['scans']) for t in result['types']] == [
        ('T1', 'T1_3D_IRGRE', 12), ('FLAIR', 'FLAIR_3D', 10), ('T1', 'T1_2D_SE', 3)]
    assert [(s['row']['subject_id'], s['row']['session'], odd, usual, n) for s, odd, usual, n in result['odd']] == [
        ('S002', '20150104', ['tr_ms', 'flip_deg'],
         {'tr_ms': [6.0], 'te_ms': [2.4], 'ti_ms': [450.0], 'flip_deg': [13.0]}, 12)]
    assert settings.odd_rows(result, LISTED) == [{
        'subject_id': 'S002', 'session': '20150104', 'date': '2015-01-04', 'modality': 'T1', 'family': 'T1_3D_IRGRE',
        'series_number': '3', 'source': 'S002/20150104/T1_3.nii.gz', 'odd_settings': 'tr_ms;flip_deg',
        'tr_ms': '9', 'usual_tr_ms': '6', 'te_ms': '2.4', 'usual_te_ms': '2.4', 'ti_ms': '450', 'usual_ti_ms': '450',
        'flip_deg': '20', 'usual_flip_deg': '13', 'scans_of_type': '12', 'manufacturer': 'GE', 'model': 'Premier',
        'field_t': '3'}]
    assert list(settings.odd_rows(result, LISTED)[0]) == settings.ODD_FIELDS


def test_the_settings_table_has_every_value_of_every_type():
    result = settings.check(settings.scans(visits(study_rows()), LISTED))
    rows = [tuple(r[k] for k in settings.SETTINGS_FIELDS) for r in settings.settings_rows(result, LISTED)]
    assert rows == [
        # modality, family, setting, value, lowest, highest, scans, sessions, subjects, status
        ('T1', 'T1_2D_SE', 'tr_ms', '500', '500', '500', '3', '3', '1', 'too_few_scans'),
        ('T1', 'T1_2D_SE', 'te_ms', '10', '10', '10', '3', '3', '1', 'too_few_scans'),
        ('T1', 'T1_2D_SE', 'ti_ms', '', '', '', '3', '3', '1', 'not_recorded'),
        ('T1', 'T1_2D_SE', 'flip_deg', '90', '90', '90', '3', '3', '1', 'too_few_scans'),
        ('T1', 'T1_3D_IRGRE', 'tr_ms', '6', '6', '6', '11', '11', '3', 'usual'),
        ('T1', 'T1_3D_IRGRE', 'tr_ms', '9', '9', '9', '1', '1', '1', 'odd'),
        # 2.4 and 2.5 are one value, named by what most scans have
        ('T1', 'T1_3D_IRGRE', 'te_ms', '2.4', '2.4', '2.5', '12', '12', '3', 'usual'),
        ('T1', 'T1_3D_IRGRE', 'ti_ms', '450', '450', '450', '11', '11', '3', 'usual'),
        ('T1', 'T1_3D_IRGRE', 'ti_ms', '', '', '', '1', '1', '1', 'not_recorded'),  # never odd
        ('T1', 'T1_3D_IRGRE', 'flip_deg', '13', '13', '13', '11', '11', '3', 'usual'),
        ('T1', 'T1_3D_IRGRE', 'flip_deg', '20', '20', '20', '1', '1', '1', 'odd'),
        ('FLAIR', 'FLAIR_3D', 'tr_ms', '6000', '6000', '6000', '6', '6', '3', 'usual'),
        ('FLAIR', 'FLAIR_3D', 'tr_ms', '9000', '9000', '9000', '4', '4', '3', 'usual'),
        ('FLAIR', 'FLAIR_3D', 'te_ms', '120', '120', '120', '10', '10', '3', 'usual'),
        ('FLAIR', 'FLAIR_3D', 'ti_ms', '1700', '1700', '1700', '10', '10', '3', 'usual'),
        ('FLAIR', 'FLAIR_3D', 'flip_deg', '90', '90', '90', '10', '10', '3', 'usual')]


def test_the_summary_block_counts_and_names_no_scan():
    result = settings.check(settings.scans(visits(study_rows()), LISTED))
    counts = settings.counts(result, LISTED)
    assert counts == [
        ('T1', {'scans': 15, 'types': 2, 'odd': 1, 'by_setting': {'tr_ms': 1, 'te_ms': 0, 'ti_ms': 0, 'flip_deg': 1},
                'too_few': 1, 'no_usual': {'tr_ms': 0, 'te_ms': 0, 'ti_ms': 0, 'flip_deg': 0}}),
        ('T1_POST', {'scans': 0, 'types': 0, 'odd': 0, 'by_setting': dict.fromkeys(settings.SETTINGS, 0),
                     'too_few': 0, 'no_usual': dict.fromkeys(settings.SETTINGS, 0)}),
        ('FLAIR', {'scans': 10, 'types': 1, 'odd': 0, 'by_setting': dict.fromkeys(settings.SETTINGS, 0),
                   'too_few': 0, 'no_usual': dict.fromkeys(settings.SETTINGS, 0)})]
    block = summary._settings({'counts': counts, 'skip': '', 'chosen': False,
                               'file': 'data/protocol_odd_scans.csv'})
    assert block == [
        '',
        'Protocol check, scans with an odd TR, TE, TI or flip angle for their scan type (listed in '
        'data/protocol_odd_scans.csv)',
        '  T1              15 acquisitions of 2 types; 1 with an odd setting (TR 1, flip angle 1); not compared: 1 '
        'type with',
        '                  fewer than 10',
        '  T1_POST         none',
        '  FLAIR           10 acquisitions of 1 type; no odd setting']
    assert all(len(line) <= summary.WIDTH for line in block)
    assert not any(word in '\n'.join(block) for word in ('S001', 'S002', 'S003', '2015', '.nii'))
    # a select folder counts chosen scans; with --no-data no file is named; without the volume facts, why
    chosen = summary._settings({'counts': counts[2:], 'skip': '', 'chosen': True, 'file': ''})
    assert chosen == ['', 'Protocol check, scans with an odd TR, TE, TI or flip angle for their scan type',
                      '  FLAIR           10 chosen scans of 1 type; no odd setting']
    assert summary._settings({'counts': [], 'skip': 'no volume facts', 'chosen': True, 'file': ''}) == [
        '', 'Protocol check: not done (no volume facts)']


def test_a_type_where_every_scanner_had_its_own_settings_has_no_odd_one_out():
    rows = [scan_row('S001', f'201501{k:02d}', tr_ms=str(1000 + 200 * k)) for k in range(1, 13)]
    result = settings.check(settings.scans(visits(rows), LISTED))
    assert result['odd'] == []
    assert {g['status'] for g in result['types'][0]['settings']['tr_ms']} == {'no_usual_value'}
    [(_, counts)] = settings.counts(result, ['T1'])
    assert counts['no_usual'] == {'tr_ms': 1, 'te_ms': 0, 'ti_ms': 0, 'flip_deg': 0}
    assert settings.counts_text(counts, 'T1') == '12 acquisitions of 1 type; no odd setting; no usual TR in 1 type'


def test_the_odd_scans_are_listed_by_subject_session_and_modality():
    rows = [scan_row(f'S{k:03d}', '20150101') for k in range(1, 11)]
    rows += [scan_row(f'S{k:03d}', '20150101', 'FLAIR', 'FLAIR_3D', 5, tr_ms='6000') for k in range(1, 11)]
    rows += [scan_row('S002', '20140101', 'FLAIR', 'FLAIR_3D', 5, tr_ms='9000'),
             scan_row('S002', '20140101', tr_ms='9'), scan_row('S001', '20160101', tr_ms='12')]
    result = settings.check(settings.scans(visits(rows), ['FLAIR', 'T1']))
    assert [(r['subject_id'], r['session'], r['modality'], r['tr_ms'], r['usual_tr_ms'])
            for r in settings.odd_rows(result, ['FLAIR', 'T1'])] == [
        ('S001', '20160101', 'T1', '12', '6'), ('S002', '20140101', 'T1', '9', '6'),
        ('S002', '20140101', 'FLAIR', '9000', '6000')]


def test_the_rule_is_recorded():
    assert settings.criteria() == {
        'settings': ['tr_ms', 'te_ms', 'ti_ms', 'flip_deg'], 'scan_type': ['modality', 'family'],
        'one_value_within': 0.05, 'min_scans': 10, 'odd_at_most_one_in': 20, 'no_usual_value_above_one_in': 5}
    assert settings.SETTINGS == selection.CHANGE_SETTINGS  # one list for select's column and summarize's check


# ---- end to end: prepare, convert, select, summarize -------------------------------------------------------------

SUBJECTS = ('S001', 'S002', 'S003')
DAYS = ('20150310', '20160415', '20170520', '20180601')
ODD = ('S002', '20170520')  # this session's T1 has another TR and flip angle
ODD_T1 = dict(T1, RepetitionTime=9.0, FlipAngle=20.0)


def build(project, base):
    (project / 'sessions.csv').write_text('subject_id,scan_date\n' + ''.join(
        f'{s},{d[4:6]}/{d[6:]}/{d[:4]}\n' for s in SUBJECTS for d in DAYS))
    for subject in SUBJECTS:
        for day in DAYS:
            study, frame = generate_uid(), generate_uid()
            t1 = ODD_T1 if (subject, day) == ODD else T1
            objects = series(base, study, frame, 3, 'SAG 3D T1', '100500', dict(t1, StudyDate=day)) + \
                series(base, study, frame, 5, 'SAG 3D FLAIR', '101000', dict(FLAIR, StudyDate=day))
            archive_objects(project, f'{subject}_{day}.zip', objects)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', fake_converter_script(base / 'fake_converter.py')) == 0
    return project


@pytest.fixture(scope='module')
def study(tmp_path_factory):
    base = tmp_path_factory.mktemp('protocol_check')
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv('FAKE_CONVERTER_DIMS', '1')
        project = base / 'project'
        project.mkdir()
        build(project, base)
        assert select(project, base) == 0
    return project


def read(path):
    with path.open(newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def newest(root):
    return sorted(p for p in root.iterdir() if not p.name.startswith('.'))[-1]


BLOCK = [
    'Protocol check, scans with an odd TR, TE, TI or flip angle for their scan type (listed in '
    'data/protocol_odd_scans.csv)',
    '  T1              12 {units} of 1 type; 1 with an odd setting (TR 1, flip angle 1)',
    '  T1_POST         none', '  T2              none',
    '  FLAIR           12 {units} of 1 type; no odd setting',
    '  DWI             none', '  SWI             none', '  QSM             none']


def block(text):
    lines = text.splitlines()
    start = next(k for k, line in enumerate(lines) if line.startswith('Protocol check'))
    return lines[start:lines.index('', start)]


def test_select_writes_the_changed_settings_in_protocol_change(study):
    rows = [r for r in read(study / 'Selected/selection.csv') if r['subject_id'] == ODD[0]]
    assert [(r['session'], r['protocol_change']) for r in rows if r['role'] == 'T1'] == [
        ('20150310', ''), ('20160415', ''), ('20170520', 'tr_ms;flip_deg'), ('20180601', 'tr_ms;flip_deg')]
    assert {r['protocol_change'] for r in rows if r['role'] == 'FLAIR'} == {''}
    others = [r for r in read(study / 'Selected/selection.csv') if r['subject_id'] != ODD[0]]
    assert {r['protocol_change'] for r in others} == {''}
    # the settings stay in selection_volumes.csv: selection.csv gained no column
    assert list(read(study / 'Selected/selection.csv')[0]) == selection.SELECTION_FIELDS
    assert not set(selection.CHANGE_SETTINGS) & set(selection.SELECTION_FIELDS)
    assert set(selection.CHANGE_SETTINGS) < set(selection.VOLUME_FIELDS)


def test_summarize_lists_the_odd_scan_of_the_master_data(study, capsys):
    assert runner.main('summarize', ['--project-root', str(study), '--no-plots']) == 0
    out = capsys.readouterr().out
    assert block(out) == [line.format(units='acquisitions') for line in BLOCK]
    assert 'Data: 12 files in data/' in out  # 0.31.0: with the image check's two
    folder = newest(study / 'Reports/summary')
    assert (folder / 'summary.txt').read_text(encoding='utf-8').splitlines() == out.splitlines()
    odd = read(folder / 'data/protocol_odd_scans.csv')
    assert [list(r) for r in odd] == [settings.ODD_FIELDS]
    scan = next(r for r in read(folder / 'data/scans.csv')
                if (r['subject_id'], r['session'], r['role'], r['counted']) == (*ODD, 'T1', 'true'))
    assert odd == [{
        'subject_id': 'S002', 'session': '20170520', 'date': '2017-05-20', 'modality': 'T1', 'family': scan['family'],
        'series_number': '3', 'source': scan['source'], 'odd_settings': 'tr_ms;flip_deg', 'tr_ms': '9',
        'usual_tr_ms': '6', 'te_ms': '2.4', 'usual_te_ms': '2.4', 'ti_ms': '450', 'usual_ti_ms': '450',
        'flip_deg': '20', 'usual_flip_deg': '13', 'scans_of_type': '12', 'manufacturer': scan['manufacturer'],
        'model': scan['model'], 'field_t': '3'}]
    values = read(folder / 'data/protocol_settings.csv')
    assert [(r['modality'], r['setting'], r['value'], r['scans'], r['sessions'], r['subjects'], r['status'])
            for r in values] == [
        ('T1', 'tr_ms', '6', '11', '11', '3', 'usual'), ('T1', 'tr_ms', '9', '1', '1', '1', 'odd'),
        ('T1', 'te_ms', '2.4', '12', '12', '3', 'usual'), ('T1', 'ti_ms', '450', '12', '12', '3', 'usual'),
        ('T1', 'flip_deg', '13', '11', '11', '3', 'usual'), ('T1', 'flip_deg', '20', '1', '1', '1', 'odd'),
        ('FLAIR', 'tr_ms', '6000', '12', '12', '3', 'usual'), ('FLAIR', 'te_ms', '120', '12', '12', '3', 'usual'),
        ('FLAIR', 'ti_ms', '1700', '12', '12', '3', 'usual'), ('FLAIR', 'flip_deg', '90', '12', '12', '3', 'usual')]
    record = json.loads((folder / 'criteria.json').read_text(encoding='utf-8'))
    assert record['protocol_check'] == settings.criteria()
    assert record['data']['files'][-2:] == ['data/protocol_settings.csv', 'data/protocol_odd_scans.csv']
    # the summary counts only: the subject and the date of the odd scan are in data/ alone
    text = (folder / 'summary.txt').read_text(encoding='utf-8') + (folder / 'criteria.json').read_text(encoding='utf-8')
    assert 'S002' not in text and '20170520' not in text and '2017-05-20' not in text


def test_no_data_and_a_dry_run_count_and_write_no_file(study, capsys):
    before = set((study / 'Reports/summary').iterdir()) if (study / 'Reports/summary').is_dir() else set()
    assert runner.main('summarize', ['--project-root', str(study), '--dry-run']) == 0
    lines = block(capsys.readouterr().out)
    assert lines[0] == 'Protocol check, scans with an odd TR, TE, TI or flip angle for their scan type'
    assert lines[1:] == [line.format(units='acquisitions') for line in BLOCK[1:]]
    assert runner.main('summarize', ['--project-root', str(study), '--no-plots', '--no-data']) == 0
    assert block(capsys.readouterr().out) == lines
    [folder] = set((study / 'Reports/summary').iterdir()) - before
    assert not (folder / 'data').exists()
    assert json.loads((folder / 'criteria.json').read_text(encoding='utf-8'))['data'] == {'written': False,
                                                                                         'files': []}


def test_summarize_lists_the_odd_scan_of_a_select_folder(study, capsys):
    root = study / 'Selected'
    assert runner.main('summarize', ['--project-root', str(study), '--output-root', str(root), '--no-plots']) == 0
    out = capsys.readouterr().out
    assert block(out) == [line.format(units='chosen scans') for line in BLOCK]
    folder = newest(root / 'summary')
    odd = read(folder / 'data/protocol_odd_scans.csv')
    assert [(r['subject_id'], r['session'], r['modality'], r['odd_settings'], r['tr_ms'], r['usual_tr_ms'],
             r['flip_deg'], r['usual_flip_deg'], r['scans_of_type']) for r in odd] == [
        ('S002', '20170520', 'T1', 'tr_ms;flip_deg', '9', '6', '20', '13', '12')]
    # the same scan as select's own row: join on source
    chosen = next(r for r in read(root / 'selection.csv')
                  if (r['subject_id'], r['session'], r['role']) == (*ODD, 'T1'))
    assert odd[0]['source'] == chosen['source'] and odd[0]['family'] == chosen['family']
    record = json.loads((folder / 'criteria.json').read_text(encoding='utf-8'))
    assert record['protocol_check'] == settings.criteria()
    assert 'data/protocol_odd_scans.csv' in record['data']['files']


def test_a_select_folder_without_its_volume_report_is_not_compared(study, tmp_path, capsys):
    root = tmp_path / 'copied'
    root.mkdir()
    for name in ('selection.csv', selection.RUN_RECORD):
        (root / name).write_bytes((study / 'Selected' / name).read_bytes())
    assert runner.main('summarize', ['--project-root', str(study), '--output-root', str(root), '--no-plots']) == 0
    out = capsys.readouterr().out
    assert block(out) == ['Protocol check: not done (no selection_volumes.csv that matches selection.csv:'
                          ' it holds the settings)']
    folder = newest(root / 'summary')
    for name, fields in ((settings.ODD_FILE, settings.ODD_FIELDS), (settings.SETTINGS_FILE, settings.SETTINGS_FIELDS)):
        assert (folder / 'data' / name).read_text(encoding='utf-8').splitlines() == [','.join(fields)]
