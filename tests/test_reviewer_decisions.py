"""A reviewer's decisions hold for derived maps too, and a named overrides file must exist (0.29.2).

The code review of 0.29.0 found that an excluded QSM map was selected again when it followed its SWI or GRE source,
that an excluded processed map was still copied beside its selected parent, and that a mistyped --overrides path
dropped every decision without a word.
"""
import copy

import pytest

from mri_dicom_pipeline.selection import rules as sr
from test_selection import convert_sessions, exam, roles, select
from test_selection_rules import decide, fate_of, swi_parts, vol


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
