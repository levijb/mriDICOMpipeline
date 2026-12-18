"""The protocol names of 0.28.0 (summarize.names, plots.tables.protocol_names, plots.draw.protocol_names): the
scanner's name of each scan summarize counts, cleaned; one figure per listed modality with a session, panel A a bar per
name and panel B the same names by scan year; data/protocol_names.csv; and the copy to share, which folds a name used
by fewer than 5 subjects into "other (rare names)".

Every name here is made up. The figures are drawn at the real study's scale (130 subjects, about 1,000 sessions over
20 years, 7 modalities, 24 names a modality of up to 60 characters), and no drawn text may overlap another or leave the
figure (test_plots.assert_texts_clear). The drawing tests need matplotlib and skip without it.
"""
import csv
from datetime import date
import json
from pathlib import Path
import random

from pydicom.uid import generate_uid
import pytest

from mri_dicom_pipeline import runner
from mri_dicom_pipeline.plots import tables
from mri_dicom_pipeline.summarize import names, summary
from support import archive_objects, call

from test_plots import assert_texts_clear, drawn
from test_selection import FLAIR, T1, select, series

HEAD = [summary.included_line('All data', 130, 981)]


@pytest.fixture(autouse=True)
def realistic_converter(monkeypatch):
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')


# ---- the cleaning --------------------------------------------------------------------------------------------------

CLEANED = [
    # 1. dates and long digits go first, in every form, before separators become spaces
    ('FLAIR 2015-03-12', 'flair'), ('FLAIR 2015.03.12', 'flair'), ('FLAIR_2015_03_12', 'flair'),
    ('T2 2015/3/12', 't2'), ('FLAIR 12.03.2015', 'flair'), ('T1 03-12-2015', 't1'), ('T1 12/3/2015', 't1'),
    ('T1 3/12/15', 't1'), ('T1 12.03.15', 't1'), ('T1 12Mar2015', 't1'), ('T1 Mar-12-2015', 't1'),
    ('T1 March 12, 2015', 't1'), ('T1-2015.03.12-POST', 't1 post'), ('DTI 20150312', 'dti'), ('T1 150312', 't1'),
    ('Accession 1234567', 'accession'), ('ID 123456789012', 'id'),
    # every other number stays (the owner's rule, 2026-12-17: full dates only): a lone 4-digit number, 5 digits, a
    # month with a year only
    ('MPRAGE 2015', 'mprage 2015'), ('MPRAGE_2015_ND', 'mprage 2015 nd'), ('1999 T2', '1999 t2'),
    ('augmented 2019', 'augmented 2019'), ('T1 12345', 't1 12345'), ('T1 mar2015', 't1 mar2015'),
    ('DWI b1000', 'dwi b1000'), ('DWI 1000', 'dwi 1000'), ('DWI 2000', 'dwi 2000'), ('DWI 3000', 'dwi 3000'),
    ('DWI b=2000', 'dwi b=2000'), ('DWI b 2000', 'dwi b 2000'), ('ep2d diff 2100', 'ep2d diff 2100'),
    ('T1 3.0.12', 't1 3.0.12'),
    # times of day go with the dates (the owner's rule, 2026-12-17), in range only
    ('T1 09h15m', 't1'), ('T1 9h15', 't1'), ('T1 18h00m30s', 't1'), ('T1 10:30', 't1'), ('T1 10:30:15', 't1'),
    ('T2 1h', 't2 1h'), ('T2 25h00m', 't2 25h00m'), ('T2 10:75', 't2 10:75'),
    # a stamp with a month's name and a dashed time, with its time zone (the owner's fix, 2026-12-17): the month and
    # day never stay, and the stamped names merge with the plain one
    ('ADC map:Jan 01 2020 10-00-00 EST', 'adc map'), ('eADC:Feb 02 2019 09-30-15 EDT', 'eadc'),
    ('T1 12:30:45 UTC', 't1'), ('T1 10-00-00', 't1'), ('T1 23-59-59 PST', 't1'),
    # a dot between two digits stays: decimals and versions are not split (the owner's fix, 2026-12-17)
    ('SAG T2 CUBE 0.7X0.7', 'sag t2 cube 0.7x0.7'), ('T1 1.5mm', 't1 1.5mm'),
    ('MIN IP sp:10.0_th:10.0', 'min ip sp:10.0 th:10.0'), ('T1.SAG', 't1 sag'), ('T1 3.', 't1'),
    # 2. lowercase; _, - and . become spaces; spaces collapse
    ('  SAG__3D-T1.BRAVO  ', 'sag 3d t1 bravo'), ('3-pl Localizer', '3 pl localizer'),
    # 3. the trailing repeat counters, each form once
    ('AX_FLAIR_2', 'ax flair'), ('T1_MPRAGE (1)', 't1 mprage'), ('T1_MPRAGE(12)', 't1 mprage'),
    ('flair 2 (1)', 'flair'), ('T1 v1.2.10', 't1 v1.2.10'), ('ep2d_diff_mddw_30', 'ep2d diff mddw 30'),
    ('dwi 64', 'dwi 64'),
    # 4. the meaningful suffixes stay
    ('T1_MPR_ND', 't1 mpr nd'), ('T2 SAG NORM', 't2 sag norm'), ('AX T2 COR 3D 2D', 'ax t2 cor 3d 2d'),
    ('FLAIR_3D_SAG_MPR_COR', 'flair 3d sag mpr cor'),
    # 5. empty after cleaning
    ('', tables.NO_NAME), ('   ', tables.NO_NAME), ('2015-03-12', tables.NO_NAME), ('_-.', tables.NO_NAME),
    ('2', tables.NO_NAME), ('12', '12'),
    # a series named after its timestamp: nothing, or a single character, is left
    ('20150312 09H15M', tables.NO_NAME), ('Q 20150312093015', tables.NO_NAME), ('D-20150312093015', tables.NO_NAME),
    ('t', tables.NO_NAME), ('T1', 't1'),
]


@pytest.mark.parametrize('raw, cleaned', CLEANED)
def test_each_cleaning_rule(raw, cleaned):
    assert names.clean(raw) == cleaned


# ---- the final names: the synonyms, then the words in any order (the owner's rule, 2026-12-18) -------------------

SPELLED = [
    # each row of the table: every spelling, in its final spelling
    ('axial t2', 'ax t2'), ('axi t2', 'ax t2'), ('ax t2', 'ax t2'), ('tra t2', 'ax t2'), ('trans t2', 'ax t2'),
    ('transverse t2', 'ax t2'), ('sagittal t1', 'sag t1'), ('sagit t1', 'sag t1'), ('sag t1', 'sag t1'),
    ('coronal t2', 'cor t2'), ('cor t2', 'cor t2'), ('oblique t2', 'obl t2'), ('obl t2', 'obl t2'),
    ('3 plane loc', '3 plane loc'), ('3 pl loc', '3 plane loc'), ('3pl loc', '3 plane loc'),
    ('three plane loc', '3 plane loc'), ('t1 reformat', 't1 mpr'), ('t1 reformatted', 't1 mpr'),
    ('t1 mpr', 't1 mpr'), ('t1 volume', 't1 vol'), ('t1 vol', 't1 vol'), ('t1w mprage', 't1 mprage'),
    ('t1 weighted mprage', 't1 mprage'), ('t2w tse', 't2 tse'), ('t2 weighted tse', 't2 tse'),
    ('t1 post contrast', 't1 post'), ('t1 postcontrast', 't1 post'), ('t1 post', 't1 post'),
    ('t1 pre contrast', 't1 pre'), ('t1 precontrast', 't1 pre'), ('t1 pre', 't1 pre'),
    # several in one name, each word once: sagittal t1 volume reformat
    ('sagittal t1 volume reformat', 'sag t1 vol mpr'), ('coronal oblique t2w', 'cor obl t2'),
    # the punctuation around a word stays, and the word still matches; a phrase's words are separated by a space only
    ('t1 (reformat)', 't1 (mpr)'), ('t1 (mpr)', 't1 (mpr)'), ('axial: t2', 'ax: t2'), ('pha: sagittal', 'pha: sag'),
    ('(post contrast) t1', '(post) t1'), ('t1 [volume],x', 't1 [volume],x'), ('t1 [volume]', 't1 [vol]'),
    ('post: contrast', 'post: contrast'), ('t1 weighted: mprage', 't1: mprage'),
    # whole words only
    ('axials t2', 'axials t2'), ('saxial t2', 'saxial t2'), ('t1 volumetric', 't1 volumetric'),
    ('ax/sag t2', 'ax/sag t2'), ('t1wi', 't1wi'), ('postop t1', 'postop t1'), ('t1 sagittal2', 't1 sagittal2'),
    # the phrases first: 3 pl is one phrase, t1 weighted one, before their words
    ('3 pl t1', '3 plane t1'), ('t1 weighted', 't1'), ('pre contrast post contrast', 'pre post'),
    # not merged, on purpose (the owner's list): recon, dti and dwi, nd, norm, 3d and 2d, b-values and resolutions
    ('t1 recon', 't1 recon'), ('dti 30', 'dti 30'), ('dwi b1000', 'dwi b1000'), ('t1 mpr nd', 't1 mpr nd'),
    ('t2 norm', 't2 norm'), ('3d t1', '3d t1'), ('2d t1', '2d t1'), ('dwi 0.9x0.9', 'dwi 0.9x0.9'),
    (tables.NO_NAME, tables.NO_NAME), (tables.UNREADABLE, tables.UNREADABLE),
]


@pytest.mark.parametrize('cleaned, spelled', SPELLED)
def test_each_synonym_in_its_final_spelling(cleaned, spelled):
    assert names.synonyms(cleaned) == spelled


def test_the_synonym_table_is_the_owners():
    assert names.SYNONYMS == {
        'ax': ('axial', 'axi', 'ax', 'tra', 'trans', 'transverse'), 'sag': ('sagittal', 'sagit', 'sag'),
        'cor': ('coronal', 'cor'), 'obl': ('oblique', 'obl'), '3 plane': ('3 plane', '3 pl', '3pl', 'three plane'),
        'mpr': ('reformat', 'reformatted', 'mpr'), 'vol': ('volume', 'vol'), 't1': ('t1w', 't1 weighted'),
        't2': ('t2w', 't2 weighted'), 'post': ('post contrast', 'postcontrast', 'post'),
        'pre': ('pre contrast', 'precontrast', 'pre')}


def test_the_words_in_any_order_are_one_final_name_labelled_by_its_most_common_spelling():
    """The names with the same words (a multiset) after the synonyms are one final name; its label is the group's most
    common spelling after the synonyms, by acquisitions: sag t1 vol has 3 + 1 (sagittal t1 volume), t1 sag vol 2,
    t1 vol sag 1. Ties go by the text; the label does not depend on the order the names come in. sag t1 and
    t1 sag t1 vol have other words; dti and dwi, recon and mpr stay apart; (no name) and (unreadable) pass through."""
    found = {'sag t1 vol': 3, 't1 sag vol': 2, 'sagittal t1 volume': 1, 't1 vol sag': 1, 'sag t1': 9,
             't1 sag t1 vol': 1, 't2 ax': 2, 'axial t2': 1, 'ax t2': 1, 'dti': 5, 'dwi': 4, 't1 recon': 1,
             't1 mpr': 1, 't1 reformat': 1, tables.NO_NAME: 1, tables.UNREADABLE: 1}
    expected = {'sag t1 vol': 'sag t1 vol', 't1 sag vol': 'sag t1 vol', 'sagittal t1 volume': 'sag t1 vol',
                't1 vol sag': 'sag t1 vol', 'sag t1': 'sag t1', 't1 sag t1 vol': 't1 sag t1 vol',
                't2 ax': 'ax t2', 'axial t2': 'ax t2', 'ax t2': 'ax t2',  # 2 against 1 + 1: a tie, by the text
                'dti': 'dti', 'dwi': 'dwi', 't1 recon': 't1 recon', 't1 mpr': 't1 mpr', 't1 reformat': 't1 mpr',
                tables.NO_NAME: tables.NO_NAME, tables.UNREADABLE: tables.UNREADABLE}
    assert names.final_names(found) == expected
    assert names.final_names(dict(reversed(found.items()))) == expected
    assert names.final_names({'t2 ax': 3, 'ax t2': 2})['ax t2'] == 't2 ax'  # the most common, whatever the text
    assert names.final_names({'name (no': 1, tables.NO_NAME: 1})[tables.NO_NAME] == tables.NO_NAME


def test_each_modality_has_its_own_labels():
    """finalize labels each modality's names by its own acquisitions."""
    found = [entry('T1', 's1', 0, 't1 sag'), entry('T1', 's2', 0, 't1 sag'), entry('T1', 's3', 0, 'sag t1'),
             entry('T1_POST', 's1', 0, 't1 sag'), entry('T1_POST', 's2', 0, 'sag t1'),
             entry('T1_POST', 's3', 0, 'sagittal t1')]
    assert [(e['modality'], e['name'], e['final']) for e in names.finalize(found)] == [
        ('T1', 't1 sag', 't1 sag'), ('T1', 't1 sag', 't1 sag'), ('T1', 'sag t1', 't1 sag'),
        ('T1_POST', 't1 sag', 'sag t1'), ('T1_POST', 'sag t1', 'sag t1'), ('T1_POST', 'sagittal t1', 'sag t1')]


def test_the_name_is_the_series_description_else_the_protocol_name(tmp_path):
    """SeriesDescription wins, else ProtocolName (each stripped, an empty one skipped), else (no name); a sidecar that
    can't be read, or is not an object, is (unreadable)."""
    cases = {'both': {'SeriesDescription': ' AX FLAIR ', 'ProtocolName': 'P_FLAIR'},
             'protocol': {'SeriesDescription': '  ', 'ProtocolName': 'FLAIR_SPACE_2'},
             'neither': {'StudyDescription': 'BRAIN'}, 'list': ['AX FLAIR']}
    for name, data in cases.items():
        (tmp_path / f'{name}.json').write_text(json.dumps(data), encoding='utf-8')
    (tmp_path / 'broken.json').write_text('{"SeriesDescription": ', encoding='utf-8')
    found = {name: names.sidecar_name(tmp_path / f'{name}.json')
             for name in ('both', 'protocol', 'neither', 'list', 'broken', 'missing')}
    assert found == {'both': ('AX FLAIR', 'ax flair'), 'protocol': ('FLAIR_SPACE_2', 'flair space'),
                     'neither': ('', tables.NO_NAME), 'list': ('', tables.UNREADABLE),
                     'broken': ('', tables.UNREADABLE), 'missing': ('', tables.UNREADABLE)}
    assert names.sidecar_of('Subjects/S001/20150310/T1/x_T1_1.nii.gz') == 'Subjects/S001/20150310/T1/x_T1_1.json'


# ---- the tables ----------------------------------------------------------------------------------------------------

START = date(2015, 1, 1).toordinal()


def entry(m, subject, day, name, family='T1_3D_IRGRE', raw=None):
    """A scan's entry as summarize.names.read gives it: its raw name (name when not given), its cleaned name and, here,
    its final name the cleaned one (names.finalize sets it)."""
    return {'modality': m, 'subject': subject, 'day': START + day, 'year': date.fromordinal(START + day).year,
            'family': family, 'raw': name if raw is None else raw, 'name': name, 'final': name}


def visits_of(entries):
    """The visit records the entries come from: one per subject and day, a unit per entry."""
    found = {}
    for e in entries:
        v = found.setdefault((e['subject'], e['day']), {'subject': e['subject'], 'day': e['day'], 'year': e['year'],
                                                         'modalities': {}})
        v['modalities'].setdefault(e['modality'], []).append({'family': e['family'], 'quality': '2D', 'acq': '2D'})
    return sorted(found.values(), key=lambda v: (v['subject'], v['day']))


def bar_rows(plot):
    return [(r['name'], r['family'], r['sessions'], r['subjects']) for r in plot.rows if r['panel'] == 'names']


def test_the_bars_count_sessions_the_top_20_and_other():
    """25 names: name k is used in 30 - k sessions of distinct subjects. A session with two acquisitions under one name
    counts once. The bars are the 20 names with the most sessions (a tie by name), then other: the sessions and
    subjects of the 5 others, each once across them. Panel B has the same rows, each by year, every year of the
    visits, zeros included."""
    found = []
    for k in range(25):
        name = f'name {chr(ord("a") + k)}'
        for s in range(30 - k):
            found.append(entry('T1', f's{s:02d}', 400 * (s % 4) + k, name))
    found.append(entry('T1', 's00', 0, 'name a'))  # a second acquisition of name a in s00's session on day 0
    found += [entry('T1', 's00', 1, 'name x'), entry('T1', 's00', 2, 'name y')]  # in no session of other's names
    plot, = tables.protocol_names(found, visits_of(found), ['T1', 'FLAIR'], HEAD)
    bars = bar_rows(tables.private_copy(plot))
    assert [b[0] for b in bars] == [f'name {chr(ord("a") + k)}' for k in range(20)] + ['other']
    assert bars[0] == ('name a', 'T1_3D_IRGRE', 30, 30) and bars[19] == ('name t', 'T1_3D_IRGRE', 11, 11)
    rest = {(e['subject'], e['day']) for e in found if e['name'] not in {b[0] for b in bars}}
    assert bars[-1] == ('other', 'T1_3D_IRGRE', len(rest), len({s for s, _ in rest}))
    years = [r for r in tables.private_copy(plot).rows if r['panel'] == 'years']
    assert [r['year'] for r in years[:4]] == [2015, 2016, 2017, 2018] and len(years) == 21 * 4
    assert all(sum(r['sessions'] for r in years if r['name'] == name) == sessions for name, _, sessions, _ in bars)
    assert plot.name == 'protocol_names_t1' and plot.kind == 'protocol_names' and plot.title == 'Protocol names, T1'
    assert plot.columns == ['panel', 'name', 'family', 'year', 'sessions', 'subjects']
    assert plot.data['letters'] == {'names': 'A', 'years': 'B'}


def test_the_rare_names_fold_only_in_the_copy_to_share():
    """A name used by 4 subjects folds into other (rare names) in the Plot's rows (tables/ and plots/deidentified/),
    after other, and stays in its private rows (plots/); one used by 5 stays in both; (no name) and (unreadable) hold
    no scanner text and never fold. The copy's subtitle ends with the rule."""
    found = [entry('FLAIR', f's{s}', s, 'ax flair', 'FLAIR_3D') for s in range(5)]
    found += [entry('FLAIR', f's{s}', 100 + s, 'flair 4 subjects', 'FLAIR_2D') for s in range(4)]
    found += [entry('FLAIR', 's0', 200, tables.NO_NAME, 'FLAIR_2D'), entry('FLAIR', 's1', 200, tables.UNREADABLE)]
    plot, = tables.protocol_names(found, visits_of(found), ['FLAIR'], HEAD)
    assert [b[0] for b in bar_rows(plot)] == ['ax flair', tables.NO_NAME, tables.UNREADABLE, tables.RARE_NAMES]
    assert bar_rows(plot)[-1] == (tables.RARE_NAMES, 'FLAIR_2D', 4, 4)
    assert [b[0] for b in bar_rows(tables.private_copy(plot))] == ['ax flair', 'flair 4 subjects', tables.NO_NAME,
                                                                    tables.UNREADABLE]
    assert 'flair 4 subjects' not in json.dumps(plot.rows) + plot.subtitle
    assert plot.subtitle.split('\n')[-1] == 'Names used by fewer than 5 subjects are folded into other (rare names)'
    assert tables.private_copy(plot).subtitle == '\n'.join(plot.subtitle.split('\n')[:-1])
    assert tables.RARE_SUBJECTS == 5 and names.criteria() == {
        'name_fields': ['SeriesDescription', 'ProtocolName'], 'top_names': 20,
        'shared_copy_folds_names_used_by_fewer_than': 5}


def grouped_entries():
    """Made-up raw names: SAGITTAL T1 VOLUME (s0, s1, s2 in 2015) and T1_SAG_VOL (s2 in the same session, s3, s4 in
    2016) differ in synonyms and word order only: one final name, sag t1 vol (3 acquisitions each spelling: a tie, by
    the text), 5 subjects; its cleaned names have 3 each. AX T1 (s0) and T1 Axial (s1) are ax t1, 2 subjects. One
    raw name holds a tab."""
    raw = [('SAGITTAL T1 VOLUME', s, 0) for s in (0, 1, 2)] + [('T1_SAG_VOL', 2, 0)]
    raw += [('T1_SAG_VOL', s, 400) for s in (3, 4)] + [('AX T1', 0, 500), ('T1\tAxial', 1, 500)]
    return names.finalize([entry('T1', f's{s}', day, names.clean(r), raw=r) for r, s, day in raw])


def test_names_that_differ_in_a_synonym_or_word_order_are_one_bar_one_row_and_one_table_row():
    """The bars, the heatmap rows and tables/ count the final names: sag t1 vol is one bar of 5 sessions and 5
    subjects (s2's session with both spellings counts once), one row per year in panel B, one name in the table. The
    copy to share counts the final name's subjects: sag t1 vol (5) stays, though each of its cleaned names has 3;
    ax t1 (2) folds."""
    found = grouped_entries()
    assert {(e['name'], e['final']) for e in found} == {
        ('sagittal t1 volume', 'sag t1 vol'), ('t1 sag vol', 'sag t1 vol'), ('ax t1', 'ax t1'),
        ('t1 axial', 'ax t1')}
    plot, = tables.protocol_names(found, visits_of(found), ['T1'], HEAD)
    full = tables.private_copy(plot)
    assert bar_rows(full) == [('sag t1 vol', 'T1_3D_IRGRE', 5, 5), ('ax t1', 'T1_3D_IRGRE', 2, 2)]
    assert [(r['name'], r['year'], r['sessions']) for r in full.rows if r['panel'] == 'years'] == [
        ('sag t1 vol', 2015, 3), ('sag t1 vol', 2016, 2), ('ax t1', 2015, 0), ('ax t1', 2016, 2)]
    assert bar_rows(plot) == [('sag t1 vol', 'T1_3D_IRGRE', 5, 5), (tables.RARE_NAMES, 'T1_3D_IRGRE', 2, 2)]
    assert 'ax t1' not in json.dumps(plot.rows)


def test_data_protocol_names_csv_and_txt_have_each_raw_name_with_its_cleaned_and_final_names():
    """data/protocol_names.csv: a row per raw name, by final, cleaned and raw name, with final_name after
    cleaned_name. data/protocol_names.txt: the modality's totals, then each final name by sessions, its cleaned names
    and their raw names under it, indented, the counts in aligned columns; a raw name's tab written \\t; a modality
    without a scan has its totals only. The summary counts the distinct names only."""
    found = grouped_entries()
    found.append(entry('T1', 's5', 600, tables.NO_NAME, raw=''))
    found = names.finalize(found)
    assert [(r['raw_name'], r['cleaned_name'], r['final_name'], r['acquisitions'], r['sessions'], r['subjects'])
            for r in names.rows(found, ['FLAIR', 'T1'])] == [
        ('', tables.NO_NAME, tables.NO_NAME, 1, 1, 1),
        ('AX T1', 'ax t1', 'ax t1', 1, 1, 1), ('T1\tAxial', 't1 axial', 'ax t1', 1, 1, 1),
        ('SAGITTAL T1 VOLUME', 'sagittal t1 volume', 'sag t1 vol', 3, 3, 3),
        ('T1_SAG_VOL', 't1 sag vol', 'sag t1 vol', 3, 3, 3)]
    assert list(names.rows(found, ['T1'])[0]) == ['modality', 'raw_name', 'cleaned_name', 'final_name',
                                                   'acquisitions', 'sessions', 'subjects']
    # the names start in column 36 (2 + 12 + 2 + 8 + 2 + 8 + 2), each level 2 further in
    assert names.text(found, ['FLAIR', 'T1']) == '\n'.join(names.TEXT_HEAD + [
        '',
        'T1: 4 raw names, 4 cleaned, 2 final; 9 acquisitions, 8 sessions, 6 subjects',
        '  acquisitions  sessions  subjects  final name',
        ' ' * 38 + 'cleaned name',
        ' ' * 40 + 'raw name',
        '             6         5         5  sag t1 vol',
        '             3         3         3    sagittal t1 volume',
        '             3         3         3      SAGITTAL T1 VOLUME',
        '             3         3         3    t1 sag vol',
        '             3         3         3      T1_SAG_VOL',
        '             2         2         2  ax t1',
        '             1         1         1    ax t1',
        '             1         1         1      AX T1',
        '             1         1         1    t1 axial',
        '             1         1         1      T1\\tAxial',
        '             1         1         1  (no name)',
        '             1         1         1    (no name)',
        '             1         1         1      (none)',
        '',
        'FLAIR: 0 raw names, 0 cleaned, 0 final; 0 acquisitions, 0 sessions, 0 subjects']) + '\n'
    assert names.text([], ['T1'], skip=names.NOT_PUBLISHED).endswith(f'\n\nNo name read: {names.NOT_PUBLISHED}.\n')
    assert names.counts(found, ['T1', 'FLAIR']) == [
        ('T1', {'raw': 4, 'cleaned': 4, 'final': 2, 'no_name': 1, 'unreadable': 0}),
        ('FLAIR', {'raw': 0, 'cleaned': 0, 'final': 0, 'no_name': 0, 'unreadable': 0})]
    assert names.counts_text(names.counts(found, ['T1'])[0][1]) == '4 raw names, 4 cleaned, 2 final'
    assert names.counts_text({'raw': 1, 'cleaned': 1, 'final': 1}) == '1 raw name, 1 cleaned, 1 final'


def test_a_bars_family_is_the_protocols_plots_and_mixed_without_a_majority():
    """The families in the protocols plot's order (its 5 with the most units, ties by name, then other); a bar's family
    the one with more than half of its acquisitions, a family past the 5 counted as other; mixed at half or less."""
    found = []
    for k, family in enumerate(['F_A', 'F_B', 'F_C', 'F_D', 'F_E', 'F_F', 'F_G']):
        found += [entry('T1', f'f{k}_{s}', k * 10 + s, f'family {family}', family) for s in range(10 - k)]
    found += [entry('T1', 'm0', 300, 'half', 'F_A'), entry('T1', 'm1', 300, 'half', 'F_B')]
    found += [entry('T1', 'o0', 301, 'others', 'F_F'), entry('T1', 'o1', 301, 'others', 'F_G'),
              entry('T1', 'o2', 301, 'others', 'F_A')]
    visits = visits_of(found)
    assert tables.family_order(visits, 'T1') == ['F_A', 'F_B', 'F_C', 'F_D', 'F_E', 'other']
    plot, = tables.protocol_names(found, visits, ['T1'], HEAD)
    families = {name: family for name, family, *_ in bar_rows(tables.private_copy(plot))}
    assert families['family F_A'] == 'F_A' and families['family F_E'] == 'F_E'
    assert families['family F_F'] == families['family F_G'] == 'other'
    assert families['half'] == tables.MIXED and families['others'] == 'other'  # F_F and F_G: 2 of 3 other


def test_the_subtitle_has_the_included_line_what_it_holds_and_a_line_per_panel():
    found = [entry('DWI', f's{s}', s * 40, 'ax dwi', 'DWI_TENSOR') for s in range(6)]
    found.append(entry('DWI', 's0', 0, 'ax dwi 2nd', 'DWI_TENSOR'))
    plot, = tables.protocol_names(found, visits_of(found), ['T1', 'DWI'], HEAD + ['Select: x'], chosen=True)
    lines = plot.subtitle.split('\n')
    assert lines[:3] == [HEAD[0], 'In this plot: 6 subjects with 6 sessions with DWI', 'Select: x']
    assert lines[3:] == [
        'A: sessions with each protocol name (SeriesDescription, else ProtocolName; lowercased, without dates, long '
        'numbers and repeat counters; synonyms such as axial and ax in one spelling, the words in any order), the top '
        '20, then the rest as other; a bar\'s colour is the sequence family of most of its chosen scans, mixed when '
        'none has more than half',
        'B: the same names\' sessions per scan year; a darker cell holds more sessions',
        'Names used by fewer than 5 subjects are folded into other (rare names)']
    master, = tables.protocol_names(found, visits_of(found), ['DWI'], HEAD)
    assert 'most of its acquisitions, mixed' in master.subtitle
    assert tables.protocol_names([], [], ['T1'], HEAD) == []  # no session with the modality: no figure


# ---- the figures, at the real scale --------------------------------------------------------------------------------

WORDS = ['sag', 'ax', 'cor', '3d', '2d', 'mprage', 't1', 'flair', 'space', 'nd', 'mpr', 'norm', 'fs', 'post', 'pre',
         'bravo', 'cube', 'tse', 'ep2d', 'diff', 'mddw', 'b1000', 'swi', 'qsm', 'gre', 'isotropic', 'high', 'res',
         'sense', 'grappa', 'accelerated', 'whole', 'brain', 'research', 'protocol', 'clinical']
FAMILIES = {'T1': ['T1_3D_IRGRE', 'T1_2D_SE', 'T1_3D_GRE', 'T1_3D_UNKNOWN', 'T1_2D_UNKNOWN', 'T1_3D_SE', 'T1_2D_GRE'],
            'FLAIR': ['FLAIR_3D', 'FLAIR_2D'], 'T2': ['T2_2D_TSE', 'T2_3D_TSE', 'T2_2D_SE'],
            'DWI': ['DWI_TENSOR', 'DWI_TRACE'], 'SWI': ['SWI_3D'], 'QSM': ['QSM_MAP'],
            'T1_POST': ['T1_3D_IRGRE', 'T1_2D_SE', 'T1_3D_GRE']}


def real_scale_names(seed=7):
    """(entries, visits): 130 subjects with 1 to 15 sessions from 2005 to 2024, 7 modalities, 24 made-up names a
    modality of 12 to 60 characters and (no name), drawn so the first names are common; each name mostly of one
    family, some of several."""
    rng = random.Random(seed)

    def made_name(length):
        words = []
        while len(' '.join(words)) < length:
            words.append(rng.choice(WORDS))
        return ' '.join(words)[:length].strip()

    pool = {m: [(made_name(rng.choice([12, 25, 40, 60])), rng.choice(FAMILIES[m])) for _ in range(24)] +
            [(tables.NO_NAME, FAMILIES[m][0])] for m in FAMILIES}
    found, visits = [], []
    start = date(2005, 1, 1).toordinal()
    for k in range(130):
        day = start + rng.randint(0, 1500)
        for _ in range(rng.randint(1, 15)):
            when = date.fromordinal(day)
            if when.year > 2024:
                break
            v = {'subject': f's{k:03d}', 'day': day, 'year': when.year, 'modalities': {}}
            for m, p in zip(FAMILIES, (0.97, 0.9, 0.6, 0.7, 0.55, 0.2, 0.3)):
                if rng.random() < p:
                    for _ in range(rng.randint(1, 2)):
                        name, family = pool[m][min(int(rng.expovariate(0.25)), len(pool[m]) - 1)]
                        family = family if rng.random() < 0.85 else rng.choice(FAMILIES[m])
                        v['modalities'].setdefault(m, []).append({'family': family, 'quality': '2D', 'acq': '2D'})
                        found.append({'modality': m, 'subject': v['subject'], 'day': day, 'year': when.year,
                                      'family': family, 'raw': name, 'name': name, 'final': name})
            visits.append(v)
            day += rng.randint(60, 700)
    day = date(2024, 6, 1).toordinal()  # the twentieth year
    found.append({'modality': 'T1', 'subject': 's000', 'day': day, 'year': 2024, 'family': FAMILIES['T1'][0],
                  'raw': pool['T1'][0][0], 'name': pool['T1'][0][0], 'final': pool['T1'][0][0]})
    visits.append({'subject': 's000', 'day': day, 'year': 2024,
                   'modalities': {'T1': [{'family': FAMILIES['T1'][0], 'quality': '2D', 'acq': '2D'}]}})
    return found, visits


def figure_parts(fig):
    """(bars, cells, the bars' labels, the cells' counts, the y tick labels, the letters) of a drawn protocol_names
    figure: panel A is its first axes, panel B its second."""
    from matplotlib.patches import Rectangle
    bars_ax, heat = fig.axes
    bars = [p for p in bars_ax.patches if isinstance(p, Rectangle)]
    cells = [p for p in heat.patches if p.get_gid() == 'cell']
    labels = [t.get_text() for t in bars_ax.texts if ' sess / ' in t.get_text()]
    counts = [t.get_text() for t in heat.texts if t.get_gid() != 'letter']
    ticks = [t.get_text() for t in bars_ax.get_yticklabels()]
    letters = [t.get_text() for t in fig.findobj(lambda a: getattr(a, 'get_gid', lambda: None)() == 'letter')]
    return bars, cells, labels, counts, ticks, letters


def test_every_figure_at_the_real_scale_draws_its_table_with_every_text_clear():
    """Seven modalities, 20 years, names of up to 60 characters: in both copies, panel A's bars are the table's rows
    in order, each as long as its sessions, labelled '412 sess / 96 subj', in its family's colour (name_colors; mixed
    hollow with an INK2 outline); panel B has a cell per row and year with sessions, none for 0, its colour the ramp
    step of its count; each name's label at most two lines, a longer name cut with '...'; the letters A and B; the
    legend names the families drawn, in the protocols plot's order, then mixed; and no text overlaps another or leaves
    the figure."""
    pytest.importorskip('matplotlib')
    from matplotlib.colors import to_hex
    from mri_dicom_pipeline.plots import draw, style
    found, visits = real_scale_names()
    plots = tables.protocol_names(found, visits, list(FAMILIES), HEAD)
    assert [p.name for p in plots] == ['protocol_names_t1', 'protocol_names_flair', 'protocol_names_t2',
                                       'protocol_names_dwi', 'protocol_names_swi', 'protocol_names_qsm',
                                       'protocol_names_t1_post']
    assert len(plots[0].data['years']) == 20
    long_names = 0
    for plot in plots:
        for copy in (plot, tables.private_copy(plot)):
            fig = drawn(copy)
            rows = [r for r in copy.rows if r['panel'] == 'names']
            years = [r for r in copy.rows if r['panel'] == 'years' and r['sessions']]
            bars, cells, labels, counts, ticks, letters = figure_parts(fig)
            assert [round(b.get_width(), 6) for b in bars] == [r['sessions'] for r in rows], copy.name
            assert labels == [f"{r['sessions']} sess / {r['subjects']} subj" for r in rows]
            colors = draw.name_colors(copy.data['families'])
            for b, r in zip(bars, rows):
                if r['family'] == tables.MIXED:
                    assert to_hex(b.get_facecolor()) == style.SURFACE and to_hex(b.get_edgecolor()) == '#666666'
                else:
                    assert to_hex(b.get_facecolor()) == colors[r['family']]
            assert len(cells) == len(years)
            top = max(r['sessions'] for r in years)
            assert [to_hex(c.get_facecolor()) for c in cells] == [draw.name_cell(r['sessions'], top) for r in years]
            assert set(counts) <= {str(r['sessions']) for r in years} and len(counts) > len(cells) / 2
            assert ticks == [draw.name_label(r['name']) for r in rows]
            assert all(t.count('\n') <= 1 for t in ticks)
            long_names += sum(t.endswith('...') for t in ticks)
            assert letters == ['A', 'B']
            texts = [t.get_text() for t in fig.texts]
            shown = [f for f in copy.data['families'] if f in {r['family'] for r in rows}]
            keys = [t for t in texts if t in set(copy.data['families']) | {tables.MIXED}]
            assert keys == shown + ([tables.MIXED] if tables.MIXED in {r['family'] for r in rows} else [])
            assert_texts_clear(fig, copy.name)
    assert long_names > 0


def test_the_family_colours_and_the_heatmap_ramp():
    """The five family slots, other the 2D gray, in the protocols plot's order; the ramp's five blue steps from 1 to
    the most sessions of a cell on a log scale, the most the darkest; a count in ink on the three light steps and in
    white on the two dark."""
    pytest.importorskip('matplotlib')
    from mri_dicom_pipeline.plots import draw, style
    colors = draw.name_colors(['F_A', 'F_B', 'F_C', 'F_D', 'F_E', 'other'])
    assert list(colors.values()) == [style.BLUE, style.RED, style.GREEN, style.YELLOW, style.AQUA, '#c9c9c9']
    assert draw.name_colors(['F_A'])['F_A'] == style.BLUE  # the first family is the protocols plot's blue
    assert [draw.name_cell(n, 100) for n in (1, 3, 7, 20, 100)] == list(style.NAME_RAMP)
    assert [draw.name_cell(n, 100) for n in (2, 6, 15, 39)] == list(style.NAME_RAMP[:4])  # each just below a step
    assert draw.name_cell(1, 1) == style.NAME_RAMP[-1]
    assert [draw._ink_on(c) for c in style.NAME_RAMP] == [style.INK] * 3 + [style.SURFACE] * 2
    assert draw.name_label('a' * 30 + ' ' + 'b' * 30) == 'a' * 30 + '\n' + 'b' * 30
    assert draw.name_label('word ' * 15).endswith('...') and draw.name_label('word ' * 15).count('\n') == 1


# ---- on a project: the master data and a select folder -------------------------------------------------------------

DATED = 'AX FLAIR 12.03.2014'  # a date in a name, which only data/ may hold
SAGITTAL = 'T1 BRAVO 3D Sagittal'  # S005's T1: sag 3d t1 bravo, as the others
SESSIONS = [(f'S00{k}', f'201{5 + k - 1}0310') for k in range(1, 6)]


def names_project(tmp_path, converter):
    """Five subjects, a session each, 2015 to 2019: a 3D T1 named SAG 3D T1 BRAVO, S005's T1 BRAVO 3D Sagittal (the
    same final name: sagittal is sag, the words in any order); S001 to S004 a 3D FLAIR named with a date, DATED (4
    subjects: rare); S005 a 3D FLAIR with no SeriesDescription, its ProtocolName FLAIR_SPACE_2."""
    project = tmp_path / 'names'
    project.mkdir()
    (project / 'sessions.csv').write_text('subject_id,scan_date\n' + ''.join(
        f'{s},{d[4:6]}/{d[6:]}/{d[:4]}\n' for s, d in SESSIONS))
    for subject, day in SESSIONS:
        study, frame = generate_uid(), generate_uid()
        objects = series(tmp_path, study, frame, 3, 'SAG 3D T1 BRAVO' if subject != 'S005' else SAGITTAL, '100500',
                         dict(T1, StudyDate=day))
        if subject != 'S005':
            objects += series(tmp_path, study, frame, 5, DATED, '101000', dict(FLAIR, StudyDate=day))
        else:
            objects += series(tmp_path, study, frame, 5, '', '101000', dict(FLAIR, StudyDate=day),
                              protocol='FLAIR_SPACE_2')
        archive_objects(project, f'{subject}_{day}.zip', objects)
    assert call(project, 'prepare') == 0
    assert call(project, 'convert', '--dcm2niix-bin', converter) == 0
    return project


def read_csv(path):
    with Path(path).open(newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def collect_figures(monkeypatch):
    """[(plots/ or deidentified, file name, texts)] of every figure saved."""
    from matplotlib.text import Text
    from mri_dicom_pipeline.plots import style
    saved, png = [], style.save_png

    def save_png(fig, path):
        fig.canvas.draw()
        saved.append((Path(path).parent.name, Path(path).name, [t.get_text() for t in fig.findobj(Text)]))
        png(fig, path)

    monkeypatch.setattr(style, 'save_png', save_png)
    return saved


EXPECTED_ROWS = [  # data/protocol_names.csv: by modality, final name, cleaned name, raw name
    {'modality': 'T1', 'raw_name': 'SAG 3D T1 BRAVO', 'cleaned_name': 'sag 3d t1 bravo',
     'final_name': 'sag 3d t1 bravo', 'acquisitions': '4', 'sessions': '4', 'subjects': '4'},
    {'modality': 'T1', 'raw_name': SAGITTAL, 'cleaned_name': 't1 bravo 3d sagittal', 'final_name': 'sag 3d t1 bravo',
     'acquisitions': '1', 'sessions': '1', 'subjects': '1'},
    {'modality': 'FLAIR', 'raw_name': DATED, 'cleaned_name': 'ax flair', 'final_name': 'ax flair',
     'acquisitions': '4', 'sessions': '4', 'subjects': '4'},
    {'modality': 'FLAIR', 'raw_name': 'FLAIR_SPACE_2', 'cleaned_name': 'flair space', 'final_name': 'flair space',
     'acquisitions': '1', 'sessions': '1', 'subjects': '1'}]
# data/protocol_names.txt's T1 and FLAIR (the names in column 36; chosen scans on a select folder, also 12 wide)
EXPECTED_TEXT = """\
T1: 2 raw names, 2 cleaned, 1 final; 5 {word}, 5 sessions, 5 subjects
  {words}  sessions  subjects  final name
                                      cleaned name
                                        raw name
             5         5         5  sag 3d t1 bravo
             4         4         4    sag 3d t1 bravo
             4         4         4      SAG 3D T1 BRAVO
             1         1         1    t1 bravo 3d sagittal
             1         1         1      T1 BRAVO 3D Sagittal
"""
EXPECTED_FLAIR_TEXT = """\
FLAIR: 2 raw names, 2 cleaned, 2 final; 5 {word}, 5 sessions, 5 subjects
  {words}  sessions  subjects  final name
                                      cleaned name
                                        raw name
             4         4         4  ax flair
             4         4         4    ax flair
             4         4         4      AX FLAIR 12.03.2014
             1         1         1  flair space
             1         1         1    flair space
             1         1         1      FLAIR_SPACE_2
"""


def names_block(modalities=('T1_POST', 'T2', 'DWI', 'SWI', 'QSM')):
    """The summary's Protocol names block of names_project: T1 and FLAIR, then the other listed modalities, with no
    scan, in their order."""
    zero = {m: '0 raw names, 0 cleaned, 0 final' for m in modalities}
    found = {'T1': '2 raw names, 2 cleaned, 1 final', 'FLAIR': '2 raw names, 2 cleaned, 2 final', **zero}
    order = [m for m in ('T1', 'T1_POST', 'T2', 'FLAIR', 'DWI', 'SWI', 'QSM') if m in found]
    return '\n\nProtocol names, distinct per modality (each raw -> cleaned -> final in data/protocol_names.txt)\n' + \
        ''.join(f'  {m:<16}{found[m]}\n' for m in order)


def test_the_master_data_reads_each_scans_name_from_its_sidecar(tmp_path, converter, monkeypatch, capsys):
    """summarize on the master data: data/protocol_names.csv has every raw name with its cleaned and final names and
    counts, and data/protocol_names.txt the same as a text table; a figure per modality with a session (T1, FLAIR),
    a bar per final name: T1's two spellings are one bar of 5 subjects, kept in the copy to share; tables/ and
    plots/deidentified/ fold FLAIR's names, each of fewer than 5 subjects, into other (rare names), while plots/ draws
    them; criteria.json records the rule. The name with a date is in data/ only: neither the date nor its year (no
    session is in 2014) is in the console, summary.txt, criteria.json, tables/ or the text of any figure; no protocol
    name is in the console or summary.txt, whose Protocol names block counts them; and the header cache holds no
    name."""
    pytest.importorskip('matplotlib')
    project = names_project(tmp_path, converter)
    saved = collect_figures(monkeypatch)
    capsys.readouterr()
    assert runner.main('summarize', ['--project-root', str(project)]) == 0
    captured = capsys.readouterr()
    folder, = (project / 'Reports/summary').iterdir()
    assert read_csv(folder / 'data/protocol_names.csv') == EXPECTED_ROWS
    text = (folder / 'data/protocol_names.txt').read_text(encoding='utf-8')
    words = {'word': 'acquisitions', 'words': 'acquisitions'}
    assert text.startswith('\n'.join(names.TEXT_HEAD) + '\n\n' + EXPECTED_TEXT.format(**words) + '\nT1_POST: ')
    assert '\n\n' + EXPECTED_FLAIR_TEXT.format(**words) + '\nDWI: ' in text
    assert names_block() + '\n' in captured.out
    assert names_block() + '\n' in (folder / 'summary.txt').read_text(encoding='utf-8')
    t1 = read_csv(folder / 'tables/protocol_names_t1.csv')
    assert [(r['name'], r['family'], r['sessions'], r['subjects']) for r in t1 if r['panel'] == 'names'] == [
        ('sag 3d t1 bravo', 'T1_3D_IRGRE', '5', '5')]
    assert [(r['year'], r['sessions']) for r in t1 if r['panel'] == 'years'] == [
        (str(y), '1') for y in range(2015, 2020)]
    flair = read_csv(folder / 'tables/protocol_names_flair.csv')
    assert [(r['name'], r['sessions'], r['subjects']) for r in flair if r['panel'] == 'names'] == [
        ('other (rare names)', '5', '5')]
    assert sorted(p.name for p in (folder / 'plots').iterdir() if p.name.startswith('protocol_names')) == \
        sorted(p.name for p in (folder / 'plots/deidentified').iterdir() if p.name.startswith('protocol_names')) == \
        ['protocol_names_flair.png', 'protocol_names_t1.png']
    texts = {(where, name): found for where, name, found in saved}
    assert {'ax flair', 'flair space'} <= set(texts[('plots', 'protocol_names_flair.png')])
    shared = texts[('deidentified', 'protocol_names_flair.png')]
    assert 'other (rare names)' in shared and 'ax flair' not in shared and 'flair space' not in shared
    assert 'Names used by fewer than 5 subjects are folded into other (rare names)' in '\n'.join(shared)
    criteria = json.loads((folder / 'criteria.json').read_text())
    assert criteria['protocol_names'] == names.criteria()
    outside = {'console': captured.out + captured.err, 'summary.txt': (folder / 'summary.txt').read_text('utf-8'),
               'criteria.json': (folder / 'criteria.json').read_text('utf-8'),
               'figures': '\n'.join(t for _, _, found in saved for t in found)}
    outside.update({f'tables/{p.name}': p.read_text('utf-8') for p in (folder / 'tables').iterdir()})
    for name, text in outside.items():
        assert not [n for n in ('12.03.2014', '12 03 2014', '03 2014') if n in text], name
    shared = ('figures', *[n for n in outside if n.startswith('tables/')])
    assert not [name for name in shared if '2014' in outside[name]]
    for name in ('console', 'summary.txt'):
        assert not [n for n in ('bravo', 'BRAVO', 'ax flair', 'AX FLAIR', 'space', 'SPACE', 'agittal')
                    if n in outside[name]]
    cache = b''.join(p.read_bytes() for p in (project / 'Reports/.selection_cache').rglob('*') if p.is_file())
    assert not [n for n in (DATED, 'FLAIR_SPACE_2', 'SAG 3D T1 BRAVO', SAGITTAL) if n.encode() in cache]


def test_a_select_folder_reads_the_chosen_scans_sidecars_in_its_output_root(tmp_path, converter, capsys):
    """summarize --output-root on a published select folder, the default layout and a BIDS root: the names of the
    chosen scans, from their sidecars in the output root (a changed NIfTI sidecar in the project changes nothing),
    with their final names, in data/protocol_names.csv and .txt and the summary's Protocol names block. A select
    folder of reports only has no session folder: the figures are skipped, with the reason in the Plots line and the
    Protocol names block; data/protocol_names.csv has its header only, and data/protocol_names.txt says why."""
    project = names_project(tmp_path, converter)
    assert select(project, tmp_path, '--publish') == 0
    bids_root = tmp_path / 'BIDS'
    assert select(project, tmp_path, '--bids', '--publish', '--output-root', bids_root) == 0
    explore = tmp_path / 'Explore'
    assert select(project, tmp_path, '--output-root', explore) == 0
    for sidecar in (project / 'Niftis/Subjects').rglob('*.json'):
        data = json.loads(sidecar.read_text(encoding='utf-8'))
        if data.get('SeriesDescription') == 'SAG 3D T1 BRAVO':
            sidecar.write_text(json.dumps(dict(data, SeriesDescription='CHANGED NAME')), encoding='utf-8')
    for root in (project / 'Selected', bids_root):
        capsys.readouterr()
        assert runner.main('summarize', ['--project-root', str(project), '--output-root', str(root),
                                         '--no-plots']) == 0
        folder, = (root / 'summary').iterdir()
        assert read_csv(folder / 'data/protocol_names.csv') == EXPECTED_ROWS, root.name
        text = (folder / 'data/protocol_names.txt').read_text(encoding='utf-8')
        words = {'word': 'chosen scans', 'words': 'chosen scans'}
        assert '\n\n' + EXPECTED_TEXT.format(**words) in text and '\n\n' + EXPECTED_FLAIR_TEXT.format(**words) in text
        assert sorted(p.name for p in (folder / 'tables').iterdir() if p.name.startswith('protocol_names')) == [
            'protocol_names_flair.csv', 'protocol_names_t1.csv']
        out = capsys.readouterr().out
        assert 'protocol names (' not in out
        assert names_block() + '\n' in out, root.name  # the same modalities listed
    assert runner.main('summarize', ['--project-root', str(project), '--output-root', str(explore)]) == 0
    out = capsys.readouterr().out
    assert '; protocol names (no session folder in the output root: select ran without --publish)' in out or \
        'plots skipped' in out
    assert '\n\nProtocol names: not read (no session folder in the output root: select ran without --publish)\n' in out
    folder, = (explore / 'summary').iterdir()
    assert (folder / 'data/protocol_names.csv').read_text(encoding='utf-8') == \
        'modality,raw_name,cleaned_name,final_name,acquisitions,sessions,subjects\n'
    assert (folder / 'data/protocol_names.txt').read_text(encoding='utf-8') == '\n'.join(names.TEXT_HEAD) + \
        f'\n\nNo name read: {names.NOT_PUBLISHED}.\n'
    assert (folder / 'tables/protocol_names_t1.csv').read_text(encoding='utf-8') == \
        'panel,name,family,year,sessions,subjects\n'
