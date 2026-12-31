"""A reviewer's decisions hold for derived maps too, and a named overrides file must exist (0.29.2).

The code review of 0.29.0 found that an excluded QSM map was selected again when it followed its SWI or GRE source,
that an excluded processed map was still copied beside its selected parent, and that a mistyped --overrides path
dropped every decision without a word.
"""
import copy

import pytest

from mri_dicom_pipeline.selection import rules as sr
from test_selection import convert_sessions, exam, roles, select
from test_selection_rules import decide, dwi, dwi_vol, fate_of, swi_parts, vol


@pytest.fixture(autouse=True)
def realistic_converter(monkeypatch):
    monkeypatch.setenv('FAKE_CONVERTER_DIMS', '1')


def derived(mag, key, number, folder, *tokens):
    """A map the scanner made from mag."""
    return vol(dict(copy.deepcopy(mag), series_key=key, series_number=number,
                    image_type=['DERIVED', 'PRIMARY', *tokens]), folder)


def group_id(session, key):
    return next(v.group.id for v in session.volumes if v.series['series_key'] == key)


def exclude(role, *ids):
    return {role: {'choose': None, 'none': False, 'exclude': set(ids), 'seen': None}}


def test_an_excluded_qsm_map_is_not_selected():
    mag, parts = swi_parts()
    volumes = parts + [derived(mag, 'q', 12, 'QSM', 'QSM')]
    session, decisions, fates, _ = decide(volumes)
    assert decisions['QSM']['outcome'] == 'selected' and decisions['QSM']['decided_by'] == 'follows_source'
    session, decisions, fates, _ = decide(volumes, overrides=exclude('QSM', group_id(session, 'q')))
    qsm = decisions['QSM']
    assert (qsm['outcome'], qsm['reasons'], qsm['winner']) == ('no_eligible_candidate', ['excluded_by_reviewer(1)'],
                                                               None)
    assert 'override_applied' in qsm['warnings'] and qsm['n_candidates'] == 1
    assert fate_of(session, fates, 'q') == ({'excluded'}, {'OTHER/QSM'})
    assert decisions['SWI']['outcome'] == 'selected'


def test_excluding_one_of_two_qsm_maps_leaves_the_other():
    mag, parts = swi_parts()
    volumes = parts + [derived(mag, 'q1', 12, 'QSM', 'QSM'), derived(mag, 'q2', 13, 'QSM', 'QSM')]
    session, decisions, _, _ = decide(volumes)
    assert decisions['QSM']['reasons'] == ['multiple_derived_for_source']
    session, decisions, fates, _ = decide(volumes, overrides=exclude('QSM', group_id(session, 'q1')))
    assert decisions['QSM']['outcome'] == 'selected' and 'override_applied' in decisions['QSM']['warnings']
    assert fate_of(session, fates, 'q2')[0] == {'selected_derived'} and fate_of(session, fates, 'q1')[0] == {'excluded'}


def test_a_reformat_of_a_qsm_map_is_no_qsm_map():
    """A reformat is never copied, so it must not be the selected QSM when the map itself is excluded."""
    mag, parts = swi_parts()
    volumes = parts + [derived(mag, 'q', 12, 'QSM', 'QSM'), derived(mag, 'mpr', 13, 'QSM', 'QSM', 'MPR')]
    session, decisions, fates, _ = decide(volumes)
    assert decisions['QSM']['outcome'] == 'selected' and fate_of(session, fates, 'q')[0] == {'selected_derived'}
    session, decisions, fates, _ = decide(volumes, overrides=exclude('QSM', group_id(session, 'q')))
    qsm = decisions['QSM']
    assert (qsm['outcome'], qsm['reasons']) == ('no_eligible_candidate', ['excluded_by_reviewer(1)'])
    assert fate_of(session, fates, 'mpr') == ({'reformat'}, {'OTHER/QSM'})
    _, decisions, _, _ = decide(parts + volumes[-1:])  # only the reformat was sent
    assert decisions['QSM']['outcome'] == 'missing'


def maps_of(role):
    """(the source's volumes, its scanner's map for role, a function that makes another image derived from it)."""
    if role in ('ADC', 'EADC'):
        spec = dwi()
        mag, parts = spec[0], [dwi_vol(spec)]
    else:
        mag, parts = swi_parts()
    own = derived(mag, 'own', 901, role, 'MNIP' if role == 'SWI_MINIP' else role)
    return parts, own, lambda key, number, *tokens, **kw: derived(dict(mag, **kw), key, number, role, *tokens)


# A reformat as it is stored: resliced, or with nothing that ties it to its source.
RESLICED = dict(orientation='SAG', rows=128, cols=128, n_positions=99)
LOOSE = dict(for_hash=None, orientation=None, pos_min=None, pos_max=None, tr_ms=None, te_ms=None, flip_deg=None,
             acq_rel_s=None)


@pytest.mark.parametrize('fields', [{}, RESLICED, LOOSE], ids=['same place', 'resliced', 'loose'])
@pytest.mark.parametrize('tokens', [('REFORMATTED', 'AVERAGE'), ('MPR',), ('REFORMATTED', 'MIN IP')], ids='-'.join)
@pytest.mark.parametrize('role', ['ADC', 'EADC', 'SWI_MINIP', 'QSM'])
def test_a_reformat_of_a_map_is_no_second_map(role, tokens, fields):
    """0.33.4: beside the map it sent an ADC, an EADC and a minIP to review, and alone it was reported as the selected
    map, with nothing copied. For a QSM map since 0.29.2."""
    parts, own, another = maps_of(role)
    reformat = another('mpr', 990, *tokens, **fields)
    without = decide(parts + [own])[1]
    session, decisions, fates, _ = decide(parts + [own, reformat])
    for r in decisions:
        for key in ('outcome', 'decided_by', 'candidate_id', 'reasons', 'warnings', 'n_candidates'):
            assert decisions[r][key] == without[r][key], (r, key)
    assert decisions[role]['outcome'] == 'selected' and fate_of(session, fates, 'own')[0] == {'selected_derived'}
    assert fate_of(session, fates, 'mpr') == ({'reformat'}, {'OTHER/' + role})
    for volumes in (parts + [reformat], [reformat]):  # only the reformat was sent, with its source and without
        session, decisions, fates, _ = decide(volumes)
        assert (decisions[role]['outcome'], decisions[role]['winner']) == ('missing', None)
        assert fate_of(session, fates, 'mpr')[0] == {'reformat'}


@pytest.mark.parametrize('role', ['ADC', 'EADC', 'SWI_MINIP', 'QSM'])
def test_the_rows_that_name_a_reformat_of_a_map_still_hold(role):
    """An exclude row was the way out of the review, and a choose row takes what it names, as before."""
    parts, own, another = maps_of(role)
    volumes = parts + [own, another('mpr', 990, 'MPR', **RESLICED)]
    session, decisions, _, _ = decide(volumes)
    mpr, real = group_id(session, 'mpr'), group_id(session, 'own')
    found = decide(volumes, overrides=exclude(role, mpr))[1][role]
    assert (found['outcome'], found['candidate_id']) == ('selected', real) and 'override_applied' in found['warnings']
    found = decide(volumes, overrides=exclude(role, real))[1][role]
    assert (found['outcome'], found['winner']) == ('no_eligible_candidate', None)
    for named in (mpr, real):
        rows = {role: {'choose': named, 'none': False, 'exclude': set(), 'seen': {mpr, real}}}
        found = decide(volumes, overrides=rows)[1][role]
        assert (found['outcome'], found['decided_by'], found['candidate_id']) == ('selected', 'override', named)


@pytest.mark.parametrize('token', ['MIP', 'MIN IP', 'PROJECTION IMAGE'])
@pytest.mark.parametrize('role', ['ADC', 'EADC', 'QSM'])
def test_a_projection_of_a_map_gives_way_to_the_map(role, token):
    """0.33.4: a MIP of the map sent both to review. Alone it is taken as before."""
    parts, own, another = maps_of(role)
    mip = another('mip', 990, token)
    without = decide(parts + [own])[1]
    session, decisions, fates, _ = decide(parts + [own, mip])
    assert {k: decisions[role][k] for k in ('outcome', 'decided_by', 'candidate_id', 'warnings')} == {
        k: without[role][k] for k in ('outcome', 'decided_by', 'candidate_id', 'warnings')}
    assert decisions[role]['outcome'] == 'selected' and fate_of(session, fates, 'mip')[0] == {'alternative'}
    assert decide(parts + [mip])[1][role]['outcome'] == 'selected'
    # Two real maps still need a person, and so do two projections.
    for more in ([own, another('two', 902, role), mip], [mip, another('mip2', 991, token)]):
        assert decide(parts + more)[1][role]['reasons'] == ['multiple_derived_for_source']
    if role != 'QSM':  # without the source, the only map is a fallback
        session, decisions, _, _ = decide([own, mip])
        assert decisions[role]['outcome'] == 'selected_fallback'
        assert decisions[role]['candidate_id'] == group_id(session, 'own')


def test_two_minip_series_of_one_scan_still_go_to_review():
    """Every minIP series is a projection, so none gives way to another."""
    parts, own, another = maps_of('SWI_MINIP')
    assert decide(parts + [own, another('mip', 990, 'MNIP')])[1]['SWI_MINIP']['reasons'] == [
        'multiple_derived_for_source']


def test_an_excluded_map_that_no_longer_exists_is_stale_for_qsm_as_for_any_role():
    mag, parts = swi_parts()
    _, decisions, _, _ = decide(parts + [derived(mag, 'q', 12, 'QSM', 'QSM')], overrides=exclude('QSM', '0' * 12))
    assert (decisions['QSM']['outcome'], decisions['QSM']['reasons']) == ('review_required', ['override_stale'])


@pytest.mark.parametrize('role, folder, token', [('SWI', 'SWI', 'SWI'), ('QSM', 'QSM', 'QSM')])
def test_an_excluded_map_of_a_selected_source_is_not_copied(role, folder, token):
    """The processed SWI image, and a map of a selected native QSM acquisition."""
    if role == 'SWI':
        source, volumes = swi_parts()
    else:
        source, _ = swi_parts(phase=False)
        volumes = [vol(source, 'QSM')]
    volumes = volumes + [derived(source, 'map', 12, folder, token)]
    session, decisions, fates, _ = decide(volumes)
    assert decisions[role]['outcome'] in ('selected', 'selected_fallback')
    assert fate_of(session, fates, 'map') == ({'selected_derived'}, {folder})
    session, after, fates, _ = decide(volumes, overrides=exclude(role, group_id(session, 'map')))
    assert after[role]['winner'].id == decisions[role]['winner'].id  # the acquisition stays selected
    assert fate_of(session, fates, 'map') == ({'excluded'}, {f'OTHER/{folder}'})


@pytest.mark.parametrize('role, folder', [('ADC', 'ADC'), ('SWI_MINIP', 'SWI_MINIP')])
def test_a_following_roles_exclude_still_works(role, folder):
    from test_selection_rules import dwi, dwi_vol
    if role == 'ADC':
        spec = dwi()
        source, volumes = spec[0], [dwi_vol(spec)]
        token = 'ADC'
    else:
        source, volumes = swi_parts()
        token = 'MIN IP'
    volumes = volumes + [derived(source, 'map', 12, folder, token)]
    session, decisions, _, _ = decide(volumes)
    assert decisions[role]['outcome'] == 'selected'
    session, decisions, fates, _ = decide(volumes, overrides=exclude(role, group_id(session, 'map')))
    assert decisions[role]['outcome'] == 'no_eligible_candidate'
    assert fate_of(session, fates, 'map') == ({'excluded'}, {f'OTHER/{folder}'})


def test_a_named_overrides_file_that_does_not_exist_refuses_the_run(project, tmp_path, converter, capsys):
    convert_sessions(project, tmp_path, converter, {'S001_20260725.zip': exam(tmp_path)})
    assert select(project, tmp_path, '--publish') == 0  # no default file: no decisions, as before
    before = (project / 'Selected/selection.csv').read_bytes()
    capsys.readouterr()
    assert select(project, tmp_path, '--publish', '--overrides', tmp_path / 'selection_overides.csv') == 2
    err = capsys.readouterr().err
    assert '--overrides' in err and 'selection_overides.csv' in err and 'does not exist' in err
    assert (project / 'Selected/selection.csv').read_bytes() == before
    # The default file's own path, named: a typing error there is one too.
    assert select(project, tmp_path, '--overrides', project / 'selection_overrides.csv') == 2
    assert roles(project)[('S001', '20260725', 'T1')]['outcome'] == 'selected'
    assert sr.RULES_REVISION >= 9
