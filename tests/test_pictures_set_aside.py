"""A marked picture beside a real scan (0.33.4, rules revision 15): the real scans of a visit are decided as if it held
no screenshot, secondary capture or scanned document. Until 0.33.3 such a picture was a candidate like any scan: named
like a map, it sent the scanner's own map to review.

A real scan can be marked by mistake. So a marked one still takes part where the visit has no real scan to choose, and
it counts as a scan when a real map was made from it or a real image is part of it. Every image here is made up.
"""
import copy
import json
import random

from pydicom.uid import generate_uid
import pytest

from mri_dicom_pipeline.selection import bids, command, identity
from mri_dicom_pipeline.selection import rules as sr
from support import fake_converter_script
from test_burned_in_text import ADC_MAP, DAY, DWI_READOUT, mr_images, new_project, picture, rows, scans, volumes
from test_export import report_rows, reports, run_export
from test_selection import SWI, convert_sessions, select, series
from test_selection_rules import decide, dwi, dwi_vol, ge_flair, ge_t1, ge_t2, rec, reformat_of, swi_parts, vol

PROFILE = sr.load_profile()


def result(d):
    return d['outcome'], d['decided_by'], d['candidate_id'], d['rule_recommendation'], d['reasons']


def scans_alone(real, pictures):
    """The decisions about the real volumes when the visit has no picture but its series record: what a picture's
    header says about contrast still counts (5.7: any sign that contrast was given is a reason to doubt)."""
    real, records = copy.deepcopy(real), {v.series['series_key']: v.series for v in [*real, *pictures]}
    return sr.decide_session(identity.analyze(records, real), PROFILE)[0]


def visit(scans, pictures=(), overrides=None, profile=PROFILE):
    """command.decide_visit of real volumes and marked ones."""
    volumes = [*scans, *pictures]
    series = {v.series['series_key']: v.series for v in volumes}
    marked = {v.relpath for v in pictures}
    records = [dict(relpath=v.relpath, sha256=v.sha256, folder=v.folder, token=v.token, companions=v.companions,
                    sidecar=v.sidecar, dims=v.dims, gradients=v.gradients, series_ref=v.series['series_key'],
                    json_sha256='', burned_in=['workstation_capture'] if v.relpath in marked else [])
               for v in volumes]
    return command.decide_visit(series, records, profile, overrides)


def map_of(source, key, number, name, **kw):
    """A series that says it is derived, with its source's place and settings: a scanner's map, or a picture of one."""
    r = dict(copy.deepcopy(source), series_key=key, series_number=number, image_type=['DERIVED', 'SECONDARY', name],
             **kw)
    return vol(r, name)


SPEC = dwi()
SOURCE = SPEC[0]
MAG, SWI_VOLUMES = swi_parts()
ELSEWHERE = dict(for_hash='F7')  # a picture's own frame of reference: it can be tied to no scan


def adc(key='adc', number=901, **kw):
    return map_of(SOURCE, key, number, 'ADC', **kw)


def qsm(key='qsm', number=41, **kw):
    return map_of(MAG, key, number, 'QSM', **kw)


def swi_map(key='swimap', number=42, **kw):
    return map_of(MAG, key, number, 'SWI', **kw)


def aside_of(found):
    return {v.series['series_key'] for v in found[4]}


@pytest.mark.parametrize('real, picture, role, before, after', [
    # Two maps of one source.
    ([dwi_vol(SPEC), adc()], adc('pic', 990), 'ADC', 'multiple_derived_for_source', 'follows_source'),
    # A map without a source in the visit, twice.
    ([adc()], adc('pic', 990), 'ADC', 'derived_unlinked', 'no_parent'),
    ([swi_map()], swi_map('pic', 990), 'SWI', 'derived_unlinked', 'no_parent'),
    # A picture with a T1's settings: it ties with the real one, or is chosen before it.
    ([vol(ge_t1(), 'T1')], vol(ge_t1('pic', 990, for_hash='F7'), 'T1'), 'T1', 'order_unreliable', 'only_eligible'),
    ([vol(ge_t2(), 'T2')], vol(ge_t2('pic', 990, thick_mm=3.0, step_mm=3.0, n_positions=48), 'T2'), 'T2', None,
     'only_eligible'),
    # A picture that is taken for a source: the real QSM map can't be tied to one of the two.
    ([swi_parts(phase=False)[1][0], qsm(acq_rel_s=2060.0)],
     vol(dict(copy.deepcopy(MAG), series_key='pic', series_number=40, acq_rel_s=2050.0), 'SWI'), 'QSM',
     'derived_unlinked', 'follows_source'),
], ids=['two maps of a source', 'two maps without a source', 'two processed SWI', 'a tie', 'outranked', 'a source'])
def test_a_picture_changes_nothing_about_a_real_scan(real, picture, role, before, after):
    """before: the reason for review that 0.33.3 gave (None: it chose the picture, or its reasons vary)."""
    old = decide(copy.deepcopy([*real, picture]))[1][role]
    alone = decide(copy.deepcopy(real))[1]
    assert old['outcome'] == 'review_required' or old['candidate_id'] != alone[role]['candidate_id']
    if before:
        assert old['reasons'] == [before]
    session, decisions, fates, info, aside = found = visit(real, [picture])
    assert decisions[role]['decided_by'] == after and decisions[role]['outcome'] in ('selected', 'selected_fallback')
    assert {r: result(d) for r, d in decisions.items()} == {r: result(d) for r, d in alone.items()}
    assert decisions[role]['n_candidates'] == alone[role]['n_candidates']
    # The picture is still in the reports, with its candidate ID and why it was no candidate.
    assert aside_of(found) == {'pic'}
    [v] = aside
    assert v in session.volumes and session.volumes == sorted(session.volumes, key=lambda x: x.relpath)
    assert len(session.volumes) == len(real) + 1 and set(fates) == set(session.volumes)
    assert fates[v]['fate'] == 'excluded' and fates[v]['folder'] == f'OTHER/{v.role}' and fates[v]['candidate_id']
    assert info[fates[v]['candidate_id']]['reasons'] == ['burned_in_text']
    assert 'burned_in_text' in v.warnings and not any('burned_in_text' in d['warnings'] for d in decisions.values())
    # The row of its role says so, and no other row.
    assert {r for r, d in decisions.items() if command.SET_ASIDE in d['warnings']} == {v.role}


@pytest.mark.parametrize('real, picture, role', [
    ([dwi_vol(SPEC)], adc('pic', 990), 'ADC'),                       # no map at all
    ([vol(ge_flair(), 'FLAIR')], vol(ge_t1('pic', 990), 'T1'), 'T1'),
    # A map whose source was not selected, so it can't be.
    ([dwi_vol(SPEC), dwi_vol(dwi('low', 10, dirs=3, for_hash='F2')), adc(for_hash='F2')], adc('pic', 990), 'ADC')],
    ids=['no map', 'no T1', 'no map of the selected DWI'])
def test_a_picture_takes_part_where_no_real_scan_can_be_chosen(real, picture, role):
    """As before: it may be a real map, marked by mistake. It has its warning, and a BIDS root never holds it."""
    old = decide(copy.deepcopy([*real, picture]))
    found = visit(real, [picture])
    assert not found[4]
    assert {r: result(d) for r, d in found[1].items()} == {r: result(d) for r, d in old[1].items()}
    assert found[1][role]['outcome'] in ('selected', 'selected_fallback')
    assert 'burned_in_text' in found[1][role]['warnings']
    assert not any(command.SET_ASIDE in d['warnings'] for d in found[1].values())


def marked(volumes, *numbers):
    """(real, marked) of a list of volumes, by their places in it."""
    return [v for n, v in enumerate(volumes) if n not in numbers], [volumes[n] for n in numbers]


def named_reformat(source, key='mpr', number=300):
    """A reformat of a scan, whose name says post: the only thing that says that its source is postcontrast."""
    return vol(reformat_of(source, key, number, desc_phase='post'), 'T1')


PHASE_PAIR = swi_parts('pair', 45, acq_rel_s=2900.0)[1]  # the magnitude and the phase of one scan
T1_SERIES = ge_t1()
FIRST_T1 = vol(ge_t1('first', 2, acq_rel_s=None), 'T1')  # with no time: only its number says that it came first


@pytest.mark.parametrize('real, picture, chosen', [
    # Its map would be a map without a source: from a review for a QSM map, and the DWI would be missing.
    (*marked([swi_parts(phase=False)[1][0], qsm()], 0), {'SWI': 'swi', 'QSM': 'qsm'}),
    (*marked([dwi_vol(SPEC), adc()], 0), {'DWI': 'dwi', 'ADC': 'adc'}),
    (*marked([dwi_vol(SPEC), adc(), vol(ge_t1(), 'T1')], 0), {'DWI': 'dwi', 'ADC': 'adc', 'T1': 't1'}),
    # The processed SWI of the same scan is not marked, and could stand in for it. It still goes with the scan.
    (*marked([swi_parts(phase=False)[1][0], swi_map(), qsm()], 0), {'SWI': 'swi', 'QSM': 'qsm'}),
    # The magnitude is marked and its phase image is not, beside another scan: a phase image without its magnitude.
    (*marked([*PHASE_PAIR, swi_parts(phase=False)[1][0]], 0), {'SWI': 'pair'}),
    # A marked reformat is no candidate, and still says that its source is postcontrast.
    (*marked([vol(T1_SERIES, 'T1_POST'), named_reformat(T1_SERIES), vol(ge_flair(), 'FLAIR')], 1),
     {'T1_POST': 't1', 'FLAIR': 'flair'}),
    # A marked postcontrast T1, known by its reformat, tells the other T1 apart from it.
    (*marked([vol(T1_SERIES, 'T1_POST'), named_reformat(T1_SERIES), FIRST_T1], 0, 1),
     {'T1': 'first', 'T1_POST': 't1'}),
], ids=['SWI and its QSM', 'DWI and its ADC', 'DWI, ADC and a T1', 'SWI, processed SWI and QSM', 'magnitude and phase',
        'a reformat', 'T1 before and after'])
def test_a_real_scan_marked_by_mistake_keeps_its_place_when_a_real_scan_needs_it(real, picture, chosen):
    """Everything is chosen as in 0.33.3 (decide): the marked scan with its warning, and the real scan that needs it."""
    old = decide(copy.deepcopy([*real, *picture]))[1]
    found = visit(real, picture)
    assert not found[4]
    assert {r: result(d) for r, d in found[1].items()} == {r: result(d) for r, d in old.items()}
    assert {r: d['winner'].primary.series['series_key'] if hasattr(d['winner'], 'primary')
            else d['winner'].series['series_key'] for r, d in found[1].items() if d['winner']} == chosen
    without = decide(copy.deepcopy(real))[1]
    assert any(result(without[r]) != result(found[1][r]) for r in chosen)  # it is needed


def test_a_map_is_never_tied_to_another_scan_because_its_source_is_marked():
    """Two SWI scans, and a QSM map made from the marked one. Without the marked one, the map would follow the other
    scan and nobody would know. Both are candidates, as in 0.33.3."""
    other = swi_parts('other', 60, phase=False, acq_rel_s=300.0)[1][0]
    real, picture = [qsm(), other], swi_parts(phase=False)[1]
    wrong = decide(copy.deepcopy(real))
    assert wrong[1]['QSM']['outcome'] == 'selected' and parent_of(wrong, 'qsm') == 'other'
    found, old = visit(real, picture), decide(copy.deepcopy([*real, *picture]))
    assert not found[4] and parent_of(found, 'qsm') == parent_of(old, 'qsm') == 'swi'
    assert {r: result(d) for r, d in found[1].items()} == {r: result(d) for r, d in old[1].items()}


def parent_of(found, key):
    [group] = [g for g in found[0].groups if g.series['series_key'] == key]
    return group.parent and group.parent.primary.series['series_key']


@pytest.mark.parametrize('reformat_marked', [False, True])
def test_a_reformat_never_gives_another_scan_its_phase_because_its_source_is_marked(reformat_marked):
    """A T1 without contrast evidence, a marked T1, and a reformat named post that could be of either (no times).
    Without the marked T1, the reformat would be tied to the other one and make it postcontrast."""
    first, second = (vol(ge_t1(key, n, acq_rel_s=None), 'T1') for key, n in (('first', 2), ('second', 6)))
    reformat = vol(reformat_of(second.series, 'mpr', 300, desc_phase='post', acq_rel_s=None), 'T1')
    wrong = decide(copy.deepcopy([first, reformat]))
    assert wrong[1]['T1_POST']['winner'].primary.series['series_key'] == 'first'
    real, pictures = [first], [second, reformat]
    if not reformat_marked:
        real, pictures = [first, reformat], [second]
    old, found = decide(copy.deepcopy([*real, *pictures])), visit(real, pictures)
    assert phases(found)['first'] == phases(old)['first'] != ('post', 'reformat_description')
    assert found[1]['T1_POST']['winner'] is None


def phases(found):
    """{series key: (phase, evidence)} of the unmarked volumes."""
    return {v.series['series_key']: ((v.acq or v.group).phase, (v.acq or v.group).evidence)
            for v in found[0].volumes if not v.burned_in and (v.acq or v.group)}


NO_TIES = dict(for_hash=None, orientation=None, pos_min=None, pos_max=None, tr_ms=None, te_ms=None, flip_deg=None,
               acq_rel_s=None, mr_acq='', scan_seq=[])  # a secondary capture has none of a scan's header values
MAPS = {'ADC': SOURCE, 'EADC': SOURCE, 'SWI_MINIP': MAG, 'QSM': MAG}


@pytest.mark.parametrize('fields', [{}, NO_TIES], ids=['tied', 'loose'])
@pytest.mark.parametrize('token', ['REFORMATTED', 'MPR', 'MIP', 'MIN IP', 'PROJECTION IMAGE', 'OTHER'])
@pytest.mark.parametrize('role', MAPS)
def test_a_picture_of_any_image_type_leaves_the_real_map_alone(role, token, fields):
    """A reformat is never a candidate, but until 0.33.3 one named ADC, EADC or minIP competed with the real map."""
    real = [dwi_vol(SPEC), *SWI_VOLUMES, *(map_of(source, name.lower(), 900 + n, name)
                                           for n, (name, source) in enumerate(MAPS.items()))]
    alone = decide(copy.deepcopy(real))[1]
    assert all(alone[name]['outcome'] == 'selected' for name in MAPS)
    pic = map_of(MAPS[role], 'pic', 990, role, **fields)
    pic = vol(dict(pic.series, image_type=['DERIVED', 'SECONDARY', token]), role)
    found = visit(real, [pic])
    assert {r: result(d) for r, d in found[1].items()} == {r: result(d) for r, d in alone.items()}
    [v] = [v for v in found[0].volumes if v.series['series_key'] == 'pic']
    assert aside_of(found) == {'pic'} and command.SET_ASIDE in found[1][role]['warnings']
    assert (found[2][v]['fate'], found[2][v]['folder']) == ('excluded', 'OTHER/' + role)
    # A row that names it holds, as in 0.33.3.
    named = found[2][v]['candidate_id']
    chosen = visit(real, [pic], {role: row(choose=named)})[1][role]
    assert (chosen['decided_by'], chosen['candidate_id']) == ('override', named)
    assert visit(real, [pic], {role: row(exclude={named})})[1][role]['candidate_id'] == alone[role]['candidate_id']
    # Alone, a reformat is no map, marked or not, and the role's row says that there is a picture.
    if token in ('REFORMATTED', 'MPR'):
        real = [v for v in real if v.series['series_key'] != role.lower()]
        assert role not in (v.role for v in visit(real)[0].volumes)
        lone = visit(real, [pic])
        assert lone[1][role]['outcome'] == 'missing' and command.SET_ASIDE in lone[1][role]['warnings']


def test_no_real_scan_is_lost_with_the_pictures():
    """Two minIP images, of which one was made at the time of the real SWI. The other could be of the SWI that is
    marked, or of the real one, and is tied to neither. Without the picture it is tied to the only SWI that is left,
    and the role has two maps. So this visit is decided with the picture, as in 0.33.3."""
    real = [*SWI_VOLUMES, map_of(MAG, 'mip', 90, 'SWI_MINIP'),
            map_of(MAG, 'mip2', 91, 'SWI_MINIP', acq_rel_s=1600.0)]
    pictures = [vol(dict(copy.deepcopy(MAG), series_key='pic', series_number=92, acq_rel_s=1200.0), 'SWI')]
    assert decide(copy.deepcopy(real))[1]['SWI_MINIP']['reasons'] == ['multiple_derived_for_source']
    old, found = decide(copy.deepcopy([*real, *pictures]))[1], visit(real, pictures)
    assert old['SWI_MINIP']['winner'].series['series_key'] == 'mip' and not found[4]
    assert {r: result(d) for r, d in found[1].items()} == {r: result(d) for r, d in old.items()}


def test_the_row_of_a_poorer_scan_says_that_a_better_one_was_set_aside():
    """The best T1 is marked, by mistake or not: the coarser one is chosen, and its row says where to look."""
    coarse = vol(ge_t1('coarse', 9, pixel_mm=[.6, .6], thick_mm=1.5, step_mm=1.5, acq_rel_s=900.0), 'T1')
    assert decide(copy.deepcopy([vol(ge_t1(), 'T1'), coarse]))[1]['T1']['winner'].primary.series['series_key'] == 't1'
    found = visit([coarse], [vol(ge_t1(), 'T1')])
    assert found[1]['T1']['winner'].primary.series['series_key'] == 'coarse'
    assert command.SET_ASIDE in found[1]['T1']['warnings'] and 'burned_in_text' not in found[1]['T1']['warnings']


def test_a_picture_that_fills_one_role_never_costs_another_its_real_map():
    """The visit has no DWI, so a picture of one would be taken. The real ADC map would then be one whose source is not
    there, and go to review: it is decided first, and the picture stays out."""
    pictures = [dwi_vol(dwi('pic', 990, for_hash='F7'))]
    real = [vol(ge_t1(), 'T1'), adc()]
    alone = decide(copy.deepcopy(real))[1]
    assert alone['ADC']['outcome'] == 'selected_fallback'
    assert decide(copy.deepcopy([*real, *pictures]))[1]['ADC']['reasons'] == ['derived_unlinked']
    found = visit(real, pictures)
    assert result(found[1]['ADC']) == result(alone['ADC']) and aside_of(found) == {'pic'}
    assert found[1]['DWI']['outcome'] == 'missing' and command.SET_ASIDE in found[1]['DWI']['warnings']
    # One picture does not take another's place down with it: the T2 picture harms no scan and is used as before.
    found = visit(real, [*pictures, vol(ge_t2('pic2', 991), 'T2')])
    assert found[1]['T2']['winner'].primary.series['series_key'] == 'pic2' and aside_of(found) == {'pic'}


def test_what_a_pictures_header_says_about_contrast_still_counts():
    """A capture named T1 POST is a sign that contrast was given, so a T1 without any evidence of its own is not
    presumed precontrast (5.7, as for a scanned contrast form). That rule is unchanged."""
    real = [vol(ge_t1(), 'T1')]
    assert decide(copy.deepcopy(real))[1]['T1']['outcome'] == 'selected'
    screen = vol(rec('pic', 0, image_type=['DERIVED', 'SECONDARY', 'SCREEN SAVE'], mr_acq='', scan_seq=[],
                     desc_phase='post', acq_rel_s=None), 'T1_POST')
    for found in (decide(copy.deepcopy([*real, screen])), visit(real, [screen])):
        assert found[1]['T1']['reasons'] == ['contrast_unknown']


def test_a_real_scan_in_review_stays_there_without_the_picture():
    """Two real maps of one source need a reviewer, who is not shown a third choice by the rules."""
    real = [dwi_vol(SPEC), adc(), adc('adc2', 902)]
    found = visit(real, [adc('pic', 990)])
    assert found[1]['ADC']['reasons'] == ['multiple_derived_for_source'] and found[1]['ADC']['n_candidates'] == 2
    assert aside_of(found) == {'pic'}


def test_a_visit_without_a_picture_or_with_nothing_else_is_decided_as_before():
    real = [dwi_vol(SPEC), adc(), *SWI_VOLUMES, qsm(), vol(ge_t1(), 'T1')]
    old, found = decide(copy.deepcopy(real)), visit(real)
    assert {r: result(d) for r, d in found[1].items()} == {r: result(d) for r, d in old[1].items()} and not found[4]
    old, found = decide(copy.deepcopy(real)), visit([], real)
    assert {r: result(d) for r, d in found[1].items()} == {r: result(d) for r, d in old[1].items()} and not found[4]


# ---- a reviewer's rows -----------------------------------------------------------------------------------------------

def row(**kw):
    return dict(dict(choose=None, none=False, exclude=set(), seen=set()), **kw)


def candidate(found, key):
    [v] = [v for v in found[0].volumes if v.series['series_key'] == key]
    return found[2][v]['candidate_id']


def test_the_rows_a_reviewer_wrote_for_a_picture_still_hold():
    """An exclude row of the picture, the way out until 0.33.3, is not stale; a choose row still takes it; and a row for
    the real scan is applied as before."""
    real, picture = [dwi_vol(SPEC), adc()], adc('pic', 990)
    found = visit(real, [picture])
    pic, own = candidate(found, 'pic'), candidate(found, 'adc')
    assert found[1]['ADC']['candidate_id'] == own and 'override_applied' not in found[1]['ADC']['warnings']
    for excluded in ({pic}, {own}, {pic, own}):
        old = decide(copy.deepcopy([*real, picture]), overrides={'ADC': row(exclude=excluded)})
        new = visit(real, [picture], {'ADC': row(exclude=excluded)})
        if own not in excluded:
            assert old[1]['ADC']['candidate_id'] == new[1]['ADC']['candidate_id'] == own
            assert new[1]['ADC']['outcome'] == 'selected' and aside_of(new) == {'pic'}
        else:
            assert {r: result(d) for r, d in new[1].items()} == {r: result(d) for r, d in old[1].items()}
        assert 'override_applied' in new[1]['ADC']['warnings']
        assert new[1]['ADC']['reasons'] != ['override_stale']
    # A none row stays the reviewer's answer: the picture does not come back as a scan that the row doesn't know.
    for seen in (set(), {own}, {own, pic}):
        none = visit(real, [picture], {'ADC': row(none=True, seen=seen)})[1]['ADC']
        assert (none['outcome'], none['decided_by']) == ('no_eligible_candidate', 'override')
    chosen = visit(real, [picture], {'ADC': row(choose=pic)})
    assert (chosen[1]['ADC']['candidate_id'], chosen[1]['ADC']['decided_by']) == (pic, 'override')
    assert not chosen[4] and 'burned_in_text' in chosen[1]['ADC']['warnings']
    kept = visit(real, [picture], {'ADC': row(choose=own)})
    assert (kept[1]['ADC']['candidate_id'], kept[1]['ADC']['decided_by']) == (own, 'override')
    # A row that names nothing in the visit is stale as before, and so is one for the picture under another role.
    for overrides in ({'ADC': row(exclude={'0' * 12})}, {'T2': row(exclude={'0' * 12})}):
        [role] = overrides
        assert visit(real, [picture], overrides)[1][role]['reasons'] == ['override_stale']


# ---- random visits ---------------------------------------------------------------------------------------------------

def random_visit(rng):
    """Real volumes and pictures drawn from the same kinds of series."""
    def draw(key, number):
        frame = dict(for_hash=rng.choice(['F1', 'F1', 'F7']), acq_rel_s=float(rng.randrange(0, 4000, 100)))
        kind = rng.choice(['t1', 't1post', 't2', 'flair', 'dwi', 'adc', 'eadc', 'swi', 'swimap', 'minip', 'qsm', 'gre',
                           'mpr'])
        if kind == 't1':
            return vol(ge_t1(key, number, **frame), 'T1')
        if kind == 't1post':
            return vol(ge_t1(key, number, desc_phase='post', **frame), 'T1_POST')
        if kind == 'mpr':
            return vol(reformat_of(ge_t1('of', 1, **frame), key, number, desc_phase=rng.choice([None, 'post'])), 'T1')
        if kind == 't2':
            return vol(ge_t2(key, number, **frame), 'T2')
        if kind == 'flair':
            return vol(ge_flair(key, number, **frame), 'FLAIR')
        if kind == 'dwi':
            return dwi_vol(dwi(key, number, dirs=rng.choice([3, 30]), **frame))
        if kind in ('adc', 'eadc'):
            return odd(map_of(SOURCE, key, number, kind.upper(), **frame))
        if kind == 'swi':
            return swi_parts(key, number, phase=False, **frame)[1][0]
        if kind == 'gre':
            return vol(rec(key, number, tr_ms=30.0, te_ms=20.0, flip_deg=15.0, orientation='AX', thick_mm=2.0,
                           step_mm=2.0, n_positions=72, **frame), 'GRE')
        return odd(map_of(MAG, key, number, {'swimap': 'SWI', 'minip': 'SWI_MINIP', 'qsm': 'QSM'}[kind], **frame))

    def odd(v):
        """Now and then the map is a reformat or a projection."""
        token = rng.choice([None, None, None, None, 'REFORMATTED', 'MPR', 'MIP'])
        return vol(dict(v.series, image_type=['DERIVED', 'SECONDARY', token]), v.folder) if token else v
    real = [draw(f's{n}', n) for n in range(2, 2 + rng.randrange(1, 7))]
    return real, [draw(f'p{n}', n) for n in range(90, 90 + rng.randrange(1, 4))]


def test_random_visits():
    """Whatever the visit holds, compared with 0.33.3 (decide): a role that had a real scan has one, and no real scan
    has another phase. Where the real scans alone give one, a real one is chosen, unless a marked scan that counts as
    a scan is chosen as before or leaves it to a person. Every volume is in the reports once."""
    def real_one(d):
        return d['winner'] is not None and not all(m.burned_in for m in d['winner'].members)

    gained = helped = counted = 0
    for seed in range(600):
        rng = random.Random(seed)
        real, pictures = random_visit(rng)
        marks = {v.relpath for v in pictures}
        volumes = copy.deepcopy([*real, *pictures])
        for v in volumes:
            v.burned_in = ['workstation_capture'] if v.relpath in marks else []
        old, alone, found = decide(volumes), scans_alone(real, pictures), visit(real, pictures)
        session, decisions, fates, _, aside = found
        assert phases(found) == phases(old), seed
        for role, d in decisions.items():
            assert real_one(d) or not real_one(old[1][role]), (seed, role)
            gained += real_one(d) and not real_one(old[1][role])
            if real_one(alone[role]) and not real_one(d):
                assert result(d) == result(old[1][role]) or d['outcome'] == 'review_required', (seed, role)
                counted += 1
            helped += d['winner'] is not None and not real_one(d)
        assert sorted(v.relpath for v in session.volumes) == sorted(v.relpath for v in [*real, *pictures])
        assert set(fates) == set(session.volumes) and all(v.burned_in and fates[v]['fate'] == 'excluded' for v in aside)
    assert gained > 50 and helped > 50 and counted  # the draws reach every case


# ---- the whole way ---------------------------------------------------------------------------------------------------

@pytest.fixture(scope='module')
def project(tmp_path_factory):
    """7951: a DWI with its ADC map and a secondary capture named ADC, a processed SWI and a workstation's capture of
    it, and a secondary capture named ADC that says REFORMATTED. 7952: the same exam without a picture. Both have a
    reformat of the ADC map, without any mark. 7953: a DWI whose only ADC is a secondary capture. 7954: an SWI scan
    that is marked by mistake (BurnedInAnnotation YES), and its QSM map. 7955: the same for a DWI and its ADC map."""
    tmp = tmp_path_factory.mktemp('aside')
    capture = dict(ConversionType='WSD', ScanningSequence=None, RepetitionTime=None, EchoTime=None,
                   ImageType=['DERIVED', 'SECONDARY', 'OTHER'])
    built = {}
    for code in ('7951', '7952', '7953'):
        study, frame = generate_uid(), generate_uid()
        built[code] = scans(tmp, study, frame, dwi=True, adc=code != '7953')
        if code != '7953':
            built[code] += mr_images(tmp, study, frame, 20, 'SWI',
                                     dict(SWI, ImageType=['DERIVED', 'PRIMARY', 'SWI']), 10)
            built[code] += series(tmp, study, frame, 11, 'ADC', '102000',
                                  dict(ADC_MAP, ImageType=['DERIVED', 'SECONDARY', 'REFORMATTED', 'AVERAGE']))
        if code != '7952':
            built[code] += picture(tmp, study, 90, 'ADC')
        if code == '7951':
            built[code] += mr_images(tmp, study, frame, 91, 'SWI', capture)
            built[code] += picture(tmp, study, 92, 'ADC', image_type=['DERIVED', 'SECONDARY', 'REFORMATTED'])
    marked = dict(BurnedInAnnotation='YES')
    study, frame = generate_uid(), generate_uid()
    built['7954'] = (scans(tmp, study, frame) + mr_images(tmp, study, frame, 20, 'SWI', dict(SWI, **marked), 10)
                     + mr_images(tmp, study, frame, 21, 'QSM', dict(SWI, ImageType=['DERIVED', 'PRIMARY', 'QSM']), 10))
    study, frame = generate_uid(), generate_uid()
    built['7955'] = (scans(tmp, study, frame)
                     + series(tmp, study, frame, 9, 'AX DWI', '102000', dict(DWI_READOUT, **marked))
                     + series(tmp, study, frame, 10, 'ADC', '102000', ADC_MAP))
    with pytest.MonkeyPatch.context() as mp:
        for name in ('FAKE_CONVERTER_DIMS', 'FAKE_CONVERTER_SCANNER'):
            mp.setenv(name, '1')
        found = new_project(tmp, built)
        convert_sessions(found, tmp, fake_converter_script(tmp / 'fake_converter.py'),
                         {f'{code}_{DAY}.zip': objects for code, objects in built.items()})
        assert select(found, tmp, '--bids', '--publish') in (0, 2)
        assert select(found, tmp, '--publish') in (0, 2)
    return found


def decisions_of(root, code):
    return {r['role']: (r['outcome'], r['decided_by'], r['reasons'], r['warnings'], r['n_candidates'])
            for r in rows(root / 'selection.csv') if r['subject_id'] == code}


def test_the_real_map_is_published_beside_a_picture(project):
    """The visit with the pictures is decided and named like the one without, in both layouts, and its pictures are in
    neither."""
    for root in (project / 'BIDS', project / 'Selected'):
        with_pictures, without = decisions_of(root, '7951'), decisions_of(root, '7952')
        assert {role for role in without if with_pictures[role] != without[role]} == {'ADC', 'SWI'}
        for role in ('ADC', 'SWI'):  # their rows say that a picture was set aside, and nothing else differs
            warnings = with_pictures[role][3].split(';')
            assert command.SET_ASIDE in warnings
            warnings.remove(command.SET_ASIDE)
            assert (*with_pictures[role][:3], ';'.join(warnings), with_pictures[role][4]) == without[role]
        assert with_pictures['ADC'][0] == 'selected' and with_pictures['SWI'][0] == 'selected_fallback'
        names = {code: sorted(p.relative_to(root).as_posix().replace(code, 'X').split('_')[-1]
                              if root.name == 'BIDS' else p.parent.name
                              for p in root.rglob('*.nii.gz') if code in p.name) for code in ('7951', '7952')}
        assert names['7951'] == names['7952'] and names['7951']
        found = volumes(root, '7951')
        for number in ('90', '91', '92'):
            assert (found[number]['fate'], found[number]['exclusion_reasons'], found[number]['selected_path']) == (
                'excluded', 'burned_in_text', '') and found[number]['candidate_id']
            assert 'burned_in_text' in found[number]['warnings']
        assert (found['11']['fate'], found['11']['selected_path']) == ('reformat', '')


def test_a_lone_picture_is_treated_as_before(project):
    """Without a real ADC map: the default layout copies the picture with its warning, and a BIDS root leaves it out."""
    found = volumes(project / 'Selected', '7953')['90']
    assert found['fate'] == 'selected_derived' and found['selected_path']
    assert 'burned_in_text' in decisions_of(project / 'Selected', '7953')['ADC'][3]
    found = volumes(project / 'BIDS', '7953')['90']
    assert (found['fate'], found['export_status'], found['export_reason']) == ('selected_derived', 'omitted',
                                                                               'burned_in_text')


def test_a_real_map_is_published_when_its_source_is_marked_by_mistake(project, tmp_path):
    """The map stays selected and is exported. Its source has the warning, is in the default layout, and stays out of a
    BIDS root: only a person can say that its mark is wrong."""
    for code, source, name, number in (('7954', 'SWI', 'QSM', '20'), ('7955', 'DWI', 'ADC', '9')):
        for root in (project / 'BIDS', project / 'Selected'):
            found = decisions_of(root, code)
            assert found[name][:3] == ('selected', 'follows_source', '') and found[source][0] == 'selected'
            assert 'burned_in_text' in found[source][3].split(';') and command.SET_ASIDE not in found[source][3]
        assert volumes(project / 'Selected', code)[number]['selected_path']
        assert volumes(project / 'BIDS', code)[number]['export_reason'] == 'burned_in_text'
    assert run_export(tmp_path, project / 'BIDS') == 0
    exported = [r['source'] for r in report_rows(reports(tmp_path)[0] / 'files.csv') if r['source'].endswith('.nii.gz')]
    for code, name in (('7954', '_QSM.'), ('7955', '_ADC.')):
        assert [f for f in exported if f'sub-{code}' in f and name in f], exported


def test_the_pictures_that_were_set_aside_are_listed_as_left_out(project, tmp_path, capsys):
    """The visit's manifest and the private report of an export name every picture of an exported visit, whether it was
    set aside or was the only one of its kind."""
    manifest = json.loads((project / f'BIDS/sub-7951/ses-{DAY}/{bids.MANIFEST}').read_text())
    found = volumes(project / 'BIDS', '7951')
    assert {item['source']: item['reason'] for item in manifest['omitted'] if item.get('burned_in')} == {
        found[n]['source']: 'burned_in_text' for n in ('90', '91', '92')}
    capsys.readouterr()
    assert run_export(tmp_path, project / 'BIDS') == 0
    assert 'Not exported: 6 scans that may hold burned-in text' in capsys.readouterr().out
    report = reports(tmp_path)[0]
    listed = {r['source']: r['outcome'] for r in report_rows(report / 'burned_in.csv')}
    assert listed == {volumes(project / 'BIDS', code)[n]['source']: 'left_out'
                      for code, n in (('7951', '90'), ('7951', '91'), ('7951', '92'), ('7953', '90'), ('7954', '20'),
                                      ('7955', '9'))}
    exported = [r['source'] for r in report_rows(report / 'files.csv') if r['source'].endswith('.nii.gz')]
    assert sum('sub-7951' in name and name.endswith('ADC.nii.gz') for name in exported) == 1


def test_a_picture_among_scans_that_are_all_kept_is_kept():
    """identity has no acquisition or group for a role whose every volume is kept (MRA, a localizer): nothing competes
    there, so a picture filed with them is kept as before."""
    tof = vol(rec('tof', 60, tr_ms=22.0, te_ms=3.4, flip_deg=18.0), 'MRA')
    pic = vol(rec('pic', 61, tr_ms=22.0, te_ms=3.4, flip_deg=18.0), 'MRA')
    assert 'MRA' in identity.KEPT_ROLES
    found = visit([tof], [pic])
    assert not found[4] and {fate['fate'] for fate in found[2].values()} == {'kept'}
