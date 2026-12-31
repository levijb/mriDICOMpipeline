"""A marked picture beside a real scan (0.33.4, rules revision 15): the real scans of a visit are decided as if it held no
screenshot, secondary capture or scanned document. Until 0.33.3 such a picture was a candidate like any scan: named like
a map, it sent the scanner's own map to review.

A picture still takes part where the visit has no real scan to choose, because a real map can be marked by mistake.
Every image here is made up.
"""
import copy
import json
import random

from pydicom.uid import generate_uid
import pytest

from mri_dicom_pipeline.selection import bids, command, identity
from mri_dicom_pipeline.selection import rules as sr
from support import fake_converter_script
from test_burned_in_text import DAY, mr_images, new_project, picture, rows, scans, volumes
from test_export import report_rows, reports, run_export
from test_selection import SWI, convert_sessions, select
from test_selection_rules import decide, dwi, dwi_vol, ge_flair, ge_t1, ge_t2, rec, swi_parts, vol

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


@pytest.mark.parametrize('real, picture, role', [
    ([dwi_vol(SPEC)], adc('pic', 990), 'ADC'),                       # no map at all
    ([vol(ge_flair(), 'FLAIR')], vol(ge_t1('pic', 990), 'T1'), 'T1'),
    # A map whose source was not selected, so it can't be.
    ([dwi_vol(SPEC), dwi_vol(dwi('low', 10, dirs=3, for_hash='F2')), adc(for_hash='F2')], adc('pic', 990), 'ADC')],
    ids=['no map', 'no T1', 'no map of the selected DWI'])
def test_a_picture_takes_part_where_no_real_scan_can_be_chosen(real, picture, role):
    """As before: it may be a real map that was marked by mistake. It has its warning, and a BIDS root never holds it."""
    old = decide(copy.deepcopy([*real, picture]))
    found = visit(real, [picture])
    assert not found[4]
    assert {r: result(d) for r, d in found[1].items()} == {r: result(d) for r, d in old[1].items()}
    assert found[1][role]['outcome'] in ('selected', 'selected_fallback')
    assert 'burned_in_text' in found[1][role]['warnings']


def test_a_picture_that_fills_one_role_never_costs_another_its_real_map():
    """The visit has no SWI scan, so a picture of one would be taken. A real QSM map would then wait for that picture's
    copy as its source: it is decided first, and the picture stays out."""
    pictures = [vol(dict(copy.deepcopy(MAG), series_key='pic', series_number=990), 'SWI'),
                vol(dict(copy.deepcopy(MAG), series_key='pic2', series_number=991, acq_rel_s=2900.0), 'SWI')]
    real = [vol(ge_t1(), 'T1'), qsm()]
    alone = decide(copy.deepcopy(real))[1]
    assert result(decide(copy.deepcopy([*real, *pictures]))[1]['QSM']) != result(alone['QSM'])
    found = visit(real, pictures)
    assert result(found[1]['QSM']) == result(alone['QSM']) and aside_of(found) == {'pic', 'pic2'}
    # One picture does not take another's place down with it: the ADC picture harms no scan and is used as before.
    found = visit([dwi_vol(SPEC), *real], [*pictures, adc('pic3', 992)])
    assert found[1]['ADC']['outcome'] == 'selected' and aside_of(found) == {'pic', 'pic2'}


def test_what_a_pictures_header_says_about_contrast_still_counts():
    """A capture named T1 POST is a sign that contrast was given, so a T1 without any evidence of its own is not presumed
    precontrast (5.7, as for a scanned contrast form). That rule is unchanged."""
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


# ---- a reviewer's rows ------------------------------------------------------------------------------------------------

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
    chosen = visit(real, [picture], {'ADC': row(choose=pic)})
    assert (chosen[1]['ADC']['candidate_id'], chosen[1]['ADC']['decided_by']) == (pic, 'override')
    assert not chosen[4] and 'burned_in_text' in chosen[1]['ADC']['warnings']
    kept = visit(real, [picture], {'ADC': row(choose=own)})
    assert (kept[1]['ADC']['candidate_id'], kept[1]['ADC']['decided_by']) == (own, 'override')
    # A row that names nothing in the visit is stale as before, and so is one for the picture under another role.
    for overrides in ({'ADC': row(exclude={'0' * 12})}, {'T2': row(exclude={'0' * 12})}):
        [role] = overrides
        assert visit(real, [picture], overrides)[1][role]['reasons'] == ['override_stale']


# ---- random visits ----------------------------------------------------------------------------------------------------

def random_visit(rng):
    """Real volumes and pictures drawn from the same kinds of series."""
    def draw(key, number):
        frame = dict(for_hash=rng.choice(['F1', 'F1', 'F7']), acq_rel_s=float(rng.randrange(0, 4000, 100)))
        kind = rng.choice(['t1', 't1post', 't2', 'flair', 'dwi', 'adc', 'eadc', 'swi', 'swimap', 'minip', 'qsm', 'gre'])
        if kind == 't1':
            return vol(ge_t1(key, number, **frame), 'T1')
        if kind == 't1post':
            return vol(ge_t1(key, number, desc_phase='post', **frame), 'T1_POST')
        if kind == 't2':
            return vol(ge_t2(key, number, **frame), 'T2')
        if kind == 'flair':
            return vol(ge_flair(key, number, **frame), 'FLAIR')
        if kind == 'dwi':
            return dwi_vol(dwi(key, number, dirs=rng.choice([3, 30]), **frame))
        if kind in ('adc', 'eadc'):
            return map_of(SOURCE, key, number, kind.upper(), **frame)
        if kind == 'swi':
            return swi_parts(key, number, phase=False, **frame)[1][0]
        if kind == 'gre':
            return vol(rec(key, number, tr_ms=30.0, te_ms=20.0, flip_deg=15.0, orientation='AX', thick_mm=2.0,
                           step_mm=2.0, n_positions=72, **frame), 'GRE')
        return map_of(MAG, key, number, {'swimap': 'SWI', 'minip': 'SWI_MINIP', 'qsm': 'QSM'}[kind], **frame)
    real = [draw(f's{n}', n) for n in range(2, 2 + rng.randrange(1, 7))]
    return real, [draw(f'p{n}', n) for n in range(90, 90 + rng.randrange(1, 4))]


def test_random_visits():
    """Whatever the visit holds: a role with a real scan to choose is decided as without the pictures, a picture is
    chosen only where the scans alone leave nothing, and every volume is in the reports once."""
    changed = helped = 0
    for seed in range(400):
        rng = random.Random(seed)
        real, pictures = random_visit(rng)
        alone, old = scans_alone(real, pictures), decide(copy.deepcopy([*real, *pictures]))[1]
        session, decisions, fates, _, aside = visit(real, pictures)
        for role, d in alone.items():
            if d['outcome'] not in command.NOTHING_REAL:
                assert result(decisions[role]) == result(d), (seed, role)
                changed += result(old[role]) != result(d)
            elif decisions[role]['winner'] is not None:
                assert all(m.burned_in for m in decisions[role]['winner'].members), (seed, role)
                helped += 1
        assert sorted(v.relpath for v in session.volumes) == sorted(v.relpath for v in [*real, *pictures])
        assert set(fates) == set(session.volumes) and all(v.burned_in and fates[v]['fate'] == 'excluded' for v in aside)
    assert changed > 50 and helped > 50  # the draws reach both cases


# ---- the whole way ----------------------------------------------------------------------------------------------------

@pytest.fixture(scope='module')
def project(tmp_path_factory):
    """7951: a DWI with its ADC map and a secondary capture named ADC, a processed SWI and a workstation's capture of it.
    7952: the same exam without a picture. 7953: a DWI whose only ADC is a secondary capture."""
    tmp = tmp_path_factory.mktemp('aside')
    capture = dict(ConversionType='WSD', ScanningSequence=None, RepetitionTime=None, EchoTime=None,
                   ImageType=['DERIVED', 'SECONDARY', 'OTHER'])
    built = {}
    for code in ('7951', '7952', '7953'):
        study, frame = generate_uid(), generate_uid()
        built[code] = scans(tmp, study, frame, dwi=True, adc=code != '7953')
        if code != '7953':
            built[code] += mr_images(tmp, study, frame, 20, 'SWI', dict(SWI, ImageType=['DERIVED', 'PRIMARY', 'SWI']), 10)
        if code != '7952':
            built[code] += picture(tmp, study, 90, 'ADC')
        if code == '7951':
            built[code] += mr_images(tmp, study, frame, 91, 'SWI', capture)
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
        with_pictures = decisions_of(root, '7951')
        assert with_pictures == decisions_of(root, '7952')
        assert with_pictures['ADC'][0] == 'selected' and with_pictures['SWI'][0] == 'selected_fallback'
        names = {code: sorted(p.relative_to(root).as_posix().replace(code, 'X').split('_')[-1]
                              if root.name == 'BIDS' else p.parent.name
                              for p in root.rglob('*.nii.gz') if code in p.name) for code in ('7951', '7952')}
        assert names['7951'] == names['7952'] and names['7951']
        found = volumes(root, '7951')
        for number in ('90', '91'):
            assert (found[number]['fate'], found[number]['exclusion_reasons'], found[number]['selected_path']) == (
                'excluded', 'burned_in_text', '') and found[number]['candidate_id']
            assert 'burned_in_text' in found[number]['warnings']


def test_a_lone_picture_is_treated_as_before(project):
    """Without a real ADC map: the default layout copies the picture with its warning, and a BIDS root leaves it out."""
    found = volumes(project / 'Selected', '7953')['90']
    assert found['fate'] == 'selected_derived' and found['selected_path']
    assert 'burned_in_text' in decisions_of(project / 'Selected', '7953')['ADC'][3]
    found = volumes(project / 'BIDS', '7953')['90']
    assert (found['fate'], found['export_status'], found['export_reason']) == ('selected_derived', 'omitted',
                                                                               'burned_in_text')


def test_the_pictures_that_were_set_aside_are_listed_as_left_out(project, tmp_path, capsys):
    """The visit's manifest and the private report of an export name every picture of an exported visit, whether it was
    set aside or was the only one of its kind."""
    manifest = json.loads((project / f'BIDS/sub-7951/ses-{DAY}/{bids.MANIFEST}').read_text())
    found = volumes(project / 'BIDS', '7951')
    assert {item['source']: item['reason'] for item in manifest['omitted'] if item.get('burned_in')} == {
        found[n]['source']: 'burned_in_text' for n in ('90', '91')}
    capsys.readouterr()
    assert run_export(tmp_path, project / 'BIDS') == 0
    assert 'Not exported: 3 scans that may hold burned-in text' in capsys.readouterr().out
    report = reports(tmp_path)[0]
    listed = {r['source']: r['outcome'] for r in report_rows(report / 'burned_in.csv')}
    assert listed == {volumes(project / 'BIDS', code)[n]['source']: 'left_out'
                      for code, n in (('7951', '90'), ('7951', '91'), ('7953', '90'))}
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
