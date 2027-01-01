"""A scan whose contrast tags and name disagree has a warning (0.33.4). The tags decide its contrast phase, as before;
one of the two is wrong, and nothing said so. Every scan here is made up."""
import copy

import pytest

from mri_dicom_pipeline.selection import identity
from test_review_sheet import KEY, only_sheet, review, timeline_rows
from test_selection import FLAIR, T1, convert_sessions, exam_export, roles, rows, select
from test_selection_rules import by_series, decide, ge_flair, ge_t1, ge_t2, reformat_of, vol

CODE = 'contrast_tag_name_disagree'


def outcomes(decisions):
    return {role: (d['outcome'], d['decided_by'], d['candidate_id'], d['reasons']) for role, d in decisions.items()}


@pytest.mark.parametrize('fields, others, warned', [
    # An agent tag, with a name that says without.
    (dict(contrast_agent=True, desc_phase='pre'), {}, True),
    # The time of the bolus, with a name that says the other thing.
    (dict(bolus_rel_s=100.0, desc_phase='pre'), {}, True), (dict(bolus_rel_s=900.0, desc_phase='post'), {}, True),
    # They agree, or one says nothing.
    (dict(contrast_agent=True, desc_phase='post'), {}, False), (dict(contrast_agent=True), {}, False),
    (dict(bolus_rel_s=900.0, desc_phase='pre'), {}, False), (dict(desc_phase='pre'), {}, False), ({}, {}, False),
    # A tag on every series of the exam says nothing about one of them (the rule for it is unchanged).
    (dict(contrast_agent=True, desc_phase='pre'), dict(contrast_agent=True), False),
])
def test_when_a_scan_has_the_warning(fields, others, warned):
    t1, flair = ge_t1(**fields), ge_flair(**others)
    session, decisions, _, _ = decide([vol(t1, 'T1'), vol(flair, 'FLAIR')])
    [v] = by_series(session, 't1')
    assert (CODE in v.warnings) is warned and CODE not in by_series(session, 'flair')[0].warnings
    # Both T1 rows say so, as the scan is missing from one of them; no other row does.
    assert {role for role, d in decisions.items() if CODE in d['warnings']} == ({'T1', 'T1_POST'} if warned else set())
    # The phase, and all that is decided with it, is what the tags say.
    if warned:
        silent = dict(copy.deepcopy(t1), desc_phase=None)
        plain, before, _, _ = decide([vol(silent, 'T1'), vol(flair, 'FLAIR')])
        assert outcomes(decisions) == outcomes(before)
        assert v.acq.phase == by_series(plain, 't1')[0].acq.phase == ('pre' if fields.get('bolus_rel_s') == 900.0
                                                                      else 'post')


def test_both_t1_rows_say_so_when_another_scan_is_chosen():
    """The likely case: the tag was left on a scan before the injection. T1 is empty, and T1_POST has its real scan."""
    wrong = ge_t1('wrong', 3, contrast_agent=True, desc_phase='pre', pixel_mm=[0.6, 0.6], thick_mm=1.5, step_mm=1.5)
    post = ge_t1('post', 8, contrast_agent=True, desc_phase='post', acq_rel_s=1500.0)
    session, decisions, _, _ = decide([vol(wrong, 'T1'), vol(post, 'T1_POST'), vol(ge_flair(), 'FLAIR')])
    assert decisions['T1']['outcome'] == 'missing' and decisions['T1_POST']['winner'] is by_series(session, 'post')[0].acq
    assert CODE in decisions['T1']['warnings'] and CODE in decisions['T1_POST']['warnings']


def test_another_role_has_the_warning_of_its_chosen_scan():
    flair = ge_flair(contrast_agent=True, desc_phase='pre')
    _, decisions, _, _ = decide([vol(ge_t1(), 'T1'), vol(flair, 'FLAIR')])
    assert {role for role, d in decisions.items() if CODE in d['warnings']} == {'FLAIR'}
    worse = ge_t2('worse', 9, contrast_agent=True, desc_phase='pre', thick_mm=6.0, step_mm=6.0, n_positions=24)
    session, decisions, _, _ = decide([vol(ge_t1(), 'T1'), vol(ge_t2(), 'T2'), vol(worse, 'T2')])
    assert decisions['T2']['winner'] is by_series(session, 't2')[0].acq and CODE not in decisions['T2']['warnings']
    assert CODE in by_series(session, 'worse')[0].warnings


def test_a_reformat_and_a_mixed_series():
    t1 = ge_t1()
    reformat = reformat_of(t1, 'mpr', 300, desc_phase='pre', contrast_agent=True)
    session, _, _, _ = decide([vol(t1, 'T1'), vol(reformat, 'T1')])
    assert CODE in by_series(session, 'mpr')[0].warnings and CODE not in by_series(session, 't1')[0].warnings
    mixed = {'series_key': 'm', 'mixed': True, 'desc_phase': 'pre', 'contrast_agent': True, 'image_type': []}
    assert not identity.tag_name_disagree(mixed, ('', ''))


def test_the_warning_reaches_the_reports_and_the_review_sheet(project, tmp_path, converter, monkeypatch):
    """selection.csv and selection_volumes.csv name it, and review can list the scans that have it."""
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')
    scans = [(3, 'SAG 3D T1 W/O CONTRAST', '100500', dict(T1, ContrastBolusAgent='GADAVIST')),
             (5, 'SAG 3D FLAIR', '101000', FLAIR)]
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam_export(tmp_path, scans)})
    assert select(project, tmp_path) == 0
    found = roles(project)
    assert found[(*KEY, 'T1')]['outcome'] == 'missing' and CODE in found[(*KEY, 'T1')]['warnings']
    assert found[(*KEY, 'T1_POST')]['outcome'].startswith('selected') and CODE in found[(*KEY, 'T1_POST')]['warnings']
    assert CODE not in found[(*KEY, 'FLAIR')]['warnings']
    volumes = {v['series_number']: v for v in rows(project / 'Selected/selection_volumes.csv')}
    assert CODE in volumes['3']['warnings'] and volumes['3']['contrast_evidence'] == 'agent_tag'
    assert volumes['3']['contrast_phase'] == 'post' and CODE not in volumes['5']['warnings']
    assert review(project, '--warnings', CODE) == 0
    page = (only_sheet(project) / 'rows/R001.html').read_text(encoding='utf-8')
    assert 'say one thing and its name the other' in page and 'SAG 3D T1 W/' in page
    assert any('post: agent tag' in line for line in timeline_rows(page))
