"""An exam whose every series has the contrast agent tag (0.33.5, rules revision 16). Such a tag says nothing about one
scan, so what the scan's name says decides, as in an exam without the tag. A scan whose name says nothing stays unknown,
as before. Every scan here is made up."""
import copy
import json
import random

import pytest

from mri_dicom_pipeline.selection import identity, metadata
from test_burned_in_look_at import cache_path
from test_selection import FLAIR, LOCALIZER, T1, convert_sessions, exam_export, roles, rows, select
from test_selection_rules import by_series, decide, ge_flair, ge_t1, ge_t2, reformat_of, vol

DAY = ('S001', '20260725')
TAG = dict(T1, ContrastBolusAgent='GADAVIST')
EVERY = ('unknown', 'agent_tag_exam_wide')


@pytest.fixture(autouse=True)
def real_grids(monkeypatch):
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')


def tagged(make, *args, **fields):
    return make(*args, contrast_agent=True, **fields)


def phase(session, key):
    [v] = by_series(session, key)
    return v.acq.phase, v.acq.evidence


def test_the_names_decide():
    """A T1 before and one after the injection: both went to review as the plain T1."""
    pre = tagged(ge_t1, 'pre', 3, desc_phase='pre')
    post = tagged(ge_t1, 'post', 12, desc_phase='post', acq_rel_s=1800.0)
    session, decisions, _, _ = decide([vol(pre, 'T1'), vol(post, 'T1_POST'), vol(tagged(ge_flair), 'FLAIR')])
    assert phase(session, 'pre') == ('pre', 'description') and phase(session, 'post') == ('post', 'description')
    assert phase(session, 'flair') == EVERY  # its name says nothing
    for role, key in (('T1', 'pre'), ('T1_POST', 'post')):
        assert (decisions[role]['outcome'], decisions[role]['reasons']) == ('selected', [])
        assert decisions[role]['winner'] is by_series(session, key)[0].acq
        # The tag says nothing here, so there is nothing for a name to disagree with.
        assert identity.TAG_NAME_DISAGREE not in decisions[role]['warnings']


@pytest.mark.parametrize('others', [(), ('pre',), ('post',), ('pre', 'post')])
def test_a_scan_whose_name_says_nothing_stays_in_review(others):
    """Whatever the other scans' names say: no timing against them, and no presumed pre."""
    volumes = [vol(tagged(ge_t1, 'silent', 3), 'T1'), vol(tagged(ge_flair), 'FLAIR')]
    for number, said in enumerate(others, 20):  # a thicker T1, so that the silent one is the better scan
        volumes.append(vol(tagged(ge_t1, said, number, desc_phase=said, acq_rel_s=100.0 * number, pixel_mm=[1.5, 1.5],
                                  rows=160, cols=160, acq_matrix=[0, 160, 160, 0], thick_mm=3.0, step_mm=3.0,
                                  n_positions=60), 'T1'))
    session, decisions, _, _ = decide(volumes)
    assert phase(session, 'silent') == EVERY
    assert decisions['T1']['outcome'] == 'review_required' and 'contrast_unknown' in decisions['T1']['reasons']
    assert (decisions['T1_POST']['winner'] is not None) is ('post' in others)


def test_a_reformats_name_still_says_nothing_about_its_scan():
    t1 = tagged(ge_t1)
    reformat = reformat_of(t1, 'mpr', 300, 'pre', contrast_agent=True)
    session, decisions, _, _ = decide([vol(t1, 'T1'), vol(reformat, 'T1')])
    assert phase(session, 't1') == EVERY and decisions['T1']['reasons'] == ['contrast_unknown']
    [mpr] = by_series(session, 'mpr')
    assert (mpr.group.phase, mpr.group.evidence) == ('pre', 'description')


def test_the_time_of_the_bolus_still_comes_first():
    """And so does a tag that some series of the exam does not have."""
    timed = tagged(ge_t1, 'timed', 3, bolus_rel_s=100.0, desc_phase='pre')
    session, _, _, _ = decide([vol(timed, 'T1'), vol(tagged(ge_flair), 'FLAIR')])
    assert phase(session, 'timed') == ('post', 'bolus_time')
    assert identity.TAG_NAME_DISAGREE in by_series(session, 'timed')[0].warnings
    session, _, _, _ = decide([vol(tagged(ge_t1, desc_phase='pre'), 'T1'), vol(ge_flair(), 'FLAIR')])
    assert phase(session, 't1') == ('post', 'agent_tag')


def test_a_part_whose_name_says_nothing_does_not_contradict_the_others():
    """A scan in two series, one of them named: as when only the other one has no tag, its phase is the named one's."""
    parts = [vol(tagged(ge_t1, key, number, te_ms=te, desc_phase=said), 'T1')
             for key, number, te, said in (('e1', 3, 2.4, 'post'), ('e2', 4, 5.0, None))]
    session, decisions, _, _ = decide([*parts, vol(tagged(ge_flair), 'FLAIR')])
    assert len(session.acquisitions) == 2 and phase(session, 'e1') == phase(session, 'e2') == ('post', 'description')
    assert 'contrast_members_disagree' not in decisions['T1_POST']['warnings']
    parts[1].series['desc_phase'] = 'pre'
    session, _, _, _ = decide([vol(p.series, 'T1') for p in parts] + [vol(tagged(ge_flair), 'FLAIR')])
    assert phase(session, 'e1') == ('unknown', 'members_disagree')
    # Without a name that says something it is as before: the time of the bolus is in one of the two only.
    for p, bolus in zip(parts, (900.0, None)):
        p.series.update(desc_phase=None, bolus_rel_s=bolus)
    session, _, _, _ = decide([vol(p.series, 'T1') for p in parts] + [vol(tagged(ge_flair), 'FLAIR')])
    assert phase(session, 'e1') == ('unknown', 'members_disagree')


def test_a_flair_named_post_gives_way_to_one_that_is_not():
    """FLAIR, T2, SWI, QSM and GRE prefer a scan that is not named post, as in every other exam."""
    better = tagged(ge_flair, 'post', 5, desc_phase='post')
    plain = tagged(ge_flair, 'plain', 15, acq_rel_s=2000.0)
    session, decisions, _, _ = decide([vol(better, 'FLAIR'), vol(plain, 'FLAIR')])
    assert decisions['FLAIR']['winner'] is by_series(session, 'plain')[0].acq


@pytest.mark.parametrize('seconds, number, expected', [
    (-7200.0, -7, ('pre', 'timing')), (7200.0, 1003, ('post', 'timing'))])
def test_another_exam_of_the_day_is_timed_against_the_named_scans(seconds, number, expected):
    """Its own scans have no tag and no name that says something, so they were presumed to be before any contrast."""
    first = [tagged(ge_t1, 'pre', 3, desc_phase='pre', visit_part=0, visit_sitting=0),
             tagged(ge_t1, 'post', 12, desc_phase='post', acq_rel_s=1800.0, visit_part=0, visit_sitting=0)]
    other = ge_t2('other', number, acq_rel_s=seconds, visit_part=1, visit_sitting=1)
    session, _, _, _ = decide([vol(r, 'T1') for r in first] + [vol(other, 'T2')])
    assert phase(session, 'other') == expected
    silent = [dict(r, desc_phase=None) for r in first]
    session, _, _, _ = decide([vol(r, 'T1') for r in silent] + [vol(other, 'T2')])
    assert phase(session, 'other') == ('pre', 'presumed')


def test_random_exams_are_decided_as_without_the_tag():
    """With a tag on every scan, an exam whose names all say something is decided as the same exam without the tag. Take
    some of the words away, and those scans, and no others, have an unknown phase."""
    makers = {'T1': (ge_t1, ['T1', 'T1_POST']), 'FLAIR': (ge_flair, ['FLAIR']), 'T2': (ge_t2, ['T2'])}

    def decided(records):
        session, decisions, fates, _ = decide([vol(copy.deepcopy(r), folder) for r, folder in records])
        phases = {v.series['series_key']: (v.acq.phase, v.acq.evidence) for v in session.volumes}
        return phases, ({v.series['series_key']: f for v, f in fates.items()},
                        {role: (d['outcome'], d['reasons'], d['warnings'], d['candidate_id'])
                         for role, d in decisions.items()})
    for seed in range(300):
        rng, records = random.Random(seed), []
        for i in range(rng.randrange(1, 6)):
            make, folders = makers[rng.choice(['T1', 'T1', 'FLAIR', 'T2'])]
            thick = rng.choice([1.0, 1.4, 3.0]) if make is not ge_t2 else 4.0
            records.append((make(f's{i}', i + 2, acq_rel_s=60.0 * rng.randrange(60), thick_mm=thick, step_mm=thick,
                                 desc_phase=rng.choice(['pre', 'post'])), rng.choice(folders)))
        phases, result = decided(records)
        every = [(dict(r, contrast_agent=True), folder) for r, folder in records]
        assert decided(every) == (phases, result), seed
        silent = {r['series_key'] for r, _ in records if rng.random() < 0.4}
        partly, _ = decided([(dict(r, desc_phase=None if r['series_key'] in silent else r['desc_phase']), folder)
                             for r, folder in every])
        assert partly == {key: EVERY if key in silent else said for key, said in phases.items()}, seed


# ---- from the ZIP to the reports --------------------------------------------------------------------------------

def every_scan_tagged(project, tmp_path, converter, *names):
    scans = [(1, '3-pl Localizer', '100000', dict(LOCALIZER, ContrastBolusAgent='GADAVIST')),
             (5, 'SAG 3D FLAIR', '101000', dict(FLAIR, ContrastBolusAgent='GADAVIST')),
             *((number, name, time, TAG) for name, number, time in zip(names, (3, 8), ('100500', '103000')))]
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam_export(tmp_path, scans)})


def test_both_t1s_are_published_by_their_names(project, tmp_path, converter):
    every_scan_tagged(project, tmp_path, converter, 'SAG 3D T1 BRAVO PRE', 'SAG 3D T1 BRAVO DOTAREM')
    assert select(project, tmp_path, '--publish') == 0
    for role, number, said in (('T1', '3', 'pre'), ('T1_POST', '8', 'post')):
        row = roles(project)[(*DAY, role)]
        assert (row['outcome'], row['series_numbers'], row['warnings']) == ('selected', number, '')
        assert (row['contrast_phase'], row['contrast_evidence']) == (said, 'description')
        assert len(list((project / 'Selected/Subjects/S001/20260725' / role).glob('*.nii.gz'))) == 1


def test_a_t1_whose_name_says_nothing_waits_for_review(project, tmp_path, converter):
    every_scan_tagged(project, tmp_path, converter, 'SAG 3D T1 POST FOSSA', 'SAG 3D T1 BRAVO W/ CON')
    assert select(project, tmp_path, '--publish') == 2
    found = roles(project)
    assert (found[(*DAY, 'T1')]['outcome'], found[(*DAY, 'T1')]['reasons']) == ('review_required', 'contrast_unknown')
    assert (found[(*DAY, 'T1_POST')]['outcome'], found[(*DAY, 'T1_POST')]['series_numbers']) == ('selected', '8')
    [v] = [v for v in rows(project / 'Selected/selection_volumes.csv') if v['series_number'] == '3']
    assert (v['contrast_phase'], v['contrast_evidence']) == EVERY


def test_the_headers_of_0_33_4_are_read_once_more_for_the_new_words(project, tmp_path, converter, monkeypatch):
    """The header cache keeps what a name says about contrast and never the name, so the new words need the headers
    again: once. The folder that convert chose by the old words stays, and needs no new conversion."""
    import pydicom
    from mri_dicom_pipeline import classify
    with monkeypatch.context() as mp:
        mp.setattr(metadata, 'CACHE_VERSION', 5)
        for name in ('contrast_phase', 'contrast_words'):
            mp.setattr(classify, name, lambda *a: None)
        mp.setattr(identity, 'contrast_phase', lambda *a: None)
        every_scan_tagged(project, tmp_path, converter, 'SAG 3D T1 PRE', 'SAG 3D T1CE')
        assert select(project, tmp_path) == 2
    assert roles(project)[(*DAY, 'T1')]['outcome'] == 'review_required'
    read, dcmread = [], pydicom.dcmread
    monkeypatch.setattr(pydicom, 'dcmread', lambda file, *a, **k: read.append(str(file)) or dcmread(file, *a, **k))
    assert select(project, tmp_path) == 0
    assert read and json.loads(cache_path(project, 'S001').read_text())['cache_version'] == 6
    found = roles(project)
    assert (found[(*DAY, 'T1')]['series_numbers'], found[(*DAY, 'T1_POST')]['series_numbers']) == ('3', '8')
    assert '/T1/' in found[(*DAY, 'T1_POST')]['source']  # where 0.33.4 converted it to
    read.clear()
    assert select(project, tmp_path) == 0
    assert not read
