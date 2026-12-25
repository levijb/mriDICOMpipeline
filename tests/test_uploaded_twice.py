"""Exams that were uploaded twice or in parts, found by the second review of the whole package (0.29.5).

A copy of a scan the reviewer excluded stays out; three uploads of one exam are one exam on one clock, or have no
clock; a copy is recognised without an acquisition time; and one map in two uploads is one map.
"""
import copy

import pytest

from mri_dicom_pipeline.selection import command as selection
from test_blocked_sessions import adc_of, analyzed, record, row, uploaded
import test_selection_rules as cases


def times(merged, field='acq_rel_s'):
    return {key: r[field] for key, r in merged.items()}


# ---- one exam in three uploads ---------------------------------------------------------------------------------------

def three_uploads():
    """The FLAIR without a sitting, the T1 with the sitting K, and the whole exam with K."""
    flair = {k: dict(r, sitting_key=None, t0_after_study_s=None) for k, r in record('flair').items()}
    pre = record('pre', t0_after_study_s=100.0)
    whole = {**record('pre', acq_rel_s=0.0, t0_after_study_s=100.0),
             **record('flair', acq_rel_s=300.0, series_number=5, t0_after_study_s=100.0),
             **record('post', acq_rel_s=900.0, series_number=8, t0_after_study_s=100.0)}
    return flair, pre, whole


@pytest.mark.parametrize('order', [(0, 1, 2), (0, 2, 1), (1, 0, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0)])
def test_uploads_joined_by_a_later_one_are_one_exam_on_one_clock(order):
    parts = [three_uploads()[i] for i in order]
    assert selection.visit_sittings(parts) == [0, 0, 0]
    found = {}
    for key, t in times(selection.visit_series(parts)).items():
        found.setdefault(key.split('@')[0], set()).add(t)
    assert found == {'pre': {0.0}, 'flair': {300.0}, 'post': {900.0}}


def test_sittings_are_numbered_by_first_appearance_after_a_join():
    flair, pre, whole = three_uploads()
    other = {k: dict(r, sitting_key='L') for k, r in record('other').items()}
    last = {k: dict(r, sitting_key='M') for k, r in record('last').items()}
    assert selection.visit_sittings([flair, other, pre, last, whole]) == [0, 1, 0, 2, 0]


def test_a_shared_series_without_an_acquisition_time_aligns_by_its_series_time():
    whole = {**record('flair', acq_rel_s=None, series_rel_s=600.0), **record('post', acq_rel_s=900.0)}
    alone = {k: dict(r, sitting_key=None, t0_after_study_s=None) for k, r in {
        **record('flair', acq_rel_s=None, series_rel_s=0.0), **record('t1', acq_rel_s=500.0)}.items()}
    assert times(selection.visit_series([whole, alone]))['t1'] == 1100.0


def test_uploads_that_nothing_aligns_give_no_time_order():
    """The times of the upload with fewer series are dropped, not compared; what its bolus time says is kept."""
    whole = {**record('flair', acq_rel_s=None, series_rel_s=None), **record('pre', acq_rel_s=10.0),
             **record('post', acq_rel_s=900.0)}
    alone = {k: dict(r, sitting_key=None, t0_after_study_s=None) for k, r in {
        **record('flair', acq_rel_s=None, series_rel_s=None),
        **record('t1', acq_rel_s=500.0, bolus_rel_s=100.0)}.items()}
    for parts in ([whole, alone], [alone, whole]):
        merged = selection.visit_series(parts)
        assert (times(merged)['pre'], times(merged)['post'], times(merged)['t1']) == (10.0, 900.0, None)
        assert selection.identity.series_phases(merged.values())['t1'] == ('post', 'bolus_time')


# ---- a copy the reviewer excluded -------------------------------------------------------------------------------------

def flairs(same=True, overrides=None, **fields):
    volumes = [uploaded(part, dict(cases.ge_flair(), **fields), 'FLAIR') for part in (0, 1)]
    return analyzed(volumes, same=same, overrides=overrides)


@pytest.mark.parametrize('key', ['flair@0', 'flair@1'])
def test_an_excluded_scan_stays_out_with_its_copy(key):
    session, decisions, _ = flairs()
    assert decisions['FLAIR']['decided_by'] == 'duplicate_copy'
    _, decisions, fates = flairs(overrides={'FLAIR': row(session, key)})
    assert decisions['FLAIR']['winner'] is None and set(fates.values()) == {'excluded'}
    # A copy that isn't the same image is another candidate.
    _, decisions, _ = flairs(same=False, overrides={'FLAIR': row(session, key)})
    assert decisions['FLAIR']['outcome'] == 'selected'
    # So is the one the reviewer chose.
    other = {'flair@0': 'flair@1', 'flair@1': 'flair@0'}[key]
    both = dict(row(session, key), choose=row(session, other, 'choose')['choose'])
    assert flairs(overrides={'FLAIR': both})[2][other] == 'selected'


def test_an_excluded_reverse_b0_stays_out_with_its_copy():
    volumes = [uploaded(0, cases.dwi(), 'DWI')] + [
        uploaded(part, cases.dwi('b0', 8, dirs=0, b=0, pe='j'), 'DWI') for part in (0, 1)]
    session, _, fates = analyzed(volumes)
    assert fates['b0@0'] == 'companion'
    _, _, fates = analyzed(volumes, overrides={'DWI': row(session, 'b0@0')})
    assert (fates['b0@0'], fates['b0@1'], fates['dwi@0']) == ('excluded', 'excluded', 'selected')


# ---- a copy without an acquisition time --------------------------------------------------------------------------------

def test_a_repeated_series_without_an_acquisition_time_is_a_copy():
    _, decisions, _ = flairs(acq_rel_s=None)
    assert (decisions['FLAIR']['outcome'], decisions['FLAIR']['decided_by']) == ('selected', 'duplicate_copy')
    _, decisions, _ = flairs(acq_rel_s=None, same=False)
    assert decisions['FLAIR']['reasons'] == ['duplicate_copies_differ']


# ---- one map in two uploads --------------------------------------------------------------------------------------------

def lone_maps(folder, source, image_type):
    r = dict(adc_of(source), series_key='map', ref_series_keys=[], image_type=image_type)
    return [uploaded(part, r, folder) for part in (0, 1)]


@pytest.mark.parametrize('folder, role, image_type', [
    ('ADC', 'ADC', ['DERIVED', 'PRIMARY', 'ADC']), ('SWI', 'SWI', ['DERIVED', 'PRIMARY', 'SWI'])])
def test_a_map_without_a_source_in_two_uploads_is_one_map(folder, role, image_type):
    source = cases.dwi()[0] if role == 'ADC' else cases.swi_parts()[0]
    volumes = lone_maps(folder, source, image_type)
    session, decisions, fates = analyzed(volumes)
    assert (decisions[role]['outcome'], decisions[role]['decided_by']) == ('selected_fallback', 'no_parent')
    assert sorted(fates.values()) == ['selected_derived', 'unlinked']
    assert analyzed(volumes, same=False)[1][role]['reasons'] == ['derived_unlinked']  # two maps
    review = analyzed(volumes, profile={'duplicate_policy': 'review'})[1][role]
    assert (review['outcome'], review['reasons']) == ('review_required', ['duplicate_series'])
    for key in ('map@0', 'map@1'):
        _, decisions, fates = analyzed(volumes, overrides={role: row(session, key)})
        assert decisions[role]['winner'] is None and 'selected_derived' not in fates.values(), key


def test_a_map_that_names_no_source_follows_the_one_of_its_own_upload():
    source = cases.dwi()
    volumes = [uploaded(part, r, folder) for part in (0, 1)
               for r, folder in ((source, 'DWI'), (dict(adc_of(source[0]), ref_series_keys=[]), 'ADC'))]
    session, decisions, _ = analyzed(volumes)
    parents = {g.series['series_key']: g.parent and g.parent.primary.series['series_key'] for g in session.groups}
    assert parents == {'adc@0': 'dwi@0', 'adc@1': 'dwi@1'}
    assert (decisions['ADC']['outcome'], decisions['ADC']['decided_by']) == ('selected', 'follows_source')


def two_qsm_sources(gre_second=False):
    """The SWI in both uploads, its QSM map in the upload whose copy isn't selected, and a GRE with its own map."""
    mag, _ = cases.swi_parts()
    gre = dict(cases.swi_parts('g', 30)[0], series_key='gre', acq_rel_s=3000.0)

    def qsm(source, key, number):
        return dict(copy.deepcopy(source), series_key=key, series_number=number, ref_series_keys=[source['series_key']],
                    image_type=['DERIVED', 'PRIMARY', 'QSM'])
    copies = [uploaded(0, mag, 'SWI'), uploaded(1, mag, 'SWI')]
    chosen = next(k for k, fate in analyzed(copies)[2].items() if fate == 'selected')
    part = 1 - int(chosen[-1])
    volumes = [*copies, uploaded(part, qsm(mag, 'q1', 12), 'QSM'), uploaded(0, gre, 'GRE'),
               uploaded(0, qsm(gre, 'q2', 32), 'QSM')]
    if gre_second:
        volumes.append(uploaded(0, dict(gre, series_key='gre2', series_number=40, acq_rel_s=4000.0), 'GRE'))
    return volumes


def test_each_source_counts_its_map_in_the_other_upload():
    _, decisions, _ = analyzed(two_qsm_sources())
    assert decisions['SWI']['outcome'] == decisions['GRE']['outcome'] == 'selected'
    assert decisions['QSM']['reasons'] == ['multiple_derived_for_source']


def test_a_map_of_a_selected_sources_copy_does_not_wait_for_another_source():
    _, decisions, fates = analyzed(two_qsm_sources(gre_second=True))
    assert decisions['GRE']['outcome'] == 'review_required'
    assert decisions['QSM']['decided_by'] == 'follows_source'
    assert 'selected_derived' in {fate for key, fate in fates.items() if key.startswith('q1')}


# ---- from the review of these fixes ------------------------------------------------------------------------------------

def unaligned(*records):
    """A visit of two uploads of one exam that nothing aligns, records in the smaller one: its merged records."""
    lost = dict(acq_rel_s=None, series_rel_s=None)
    whole = {**record('flair', **lost), **record('a', acq_rel_s=10.0), **record('b', acq_rel_s=20.0),
             **record('c', acq_rel_s=30.0), **record('d', acq_rel_s=40.0)}
    alone = {k: dict(r, sitting_key=None, t0_after_study_s=None)
             for k, r in {**record('flair', **lost), **{r['series_key']: r for r in records}}.items()}
    return selection.visit_series([whole, alone])


def test_an_upload_without_a_shared_clock_keeps_its_own_order():
    """Its series are compared with one another by their own times, never with the other upload's."""
    mag, _ = cases.swi_parts()
    phase = dict(copy.deepcopy(mag), series_key='swip', series_number=11, parts={'phase': 60})
    merged = unaligned(mag, phase)
    volumes = [cases.vol(merged['swi'], 'SWI'),
               cases.vol(merged['swip'], 'SWI_PHASE', image_type=['ORIGINAL', 'PRIMARY', 'P', 'ND'])]
    session, decisions, _ = analyzed(volumes)
    assert len(session.acquisitions) == 1 and decisions['SWI']['outcome'] == 'selected'


def test_repeats_in_an_upload_without_a_shared_clock_have_an_order():
    merged = unaligned(cases.ge_flair('r1', 5, acq_rel_s=600.0), cases.ge_flair('r2', 9, acq_rel_s=1200.0))
    _, decisions, fates = analyzed([cases.vol(merged[k], 'FLAIR') for k in ('r1', 'r2')],
                                   profile={'repeat_policy': 'later'})
    assert decisions['FLAIR']['decided_by'] == 'repeat_order' and fates['r2'] == 'selected'


@pytest.mark.parametrize('uploads', [1, 2])
def test_a_map_with_nothing_that_links_it_goes_to_review(uploads):
    """One candidate source is no evidence: it isn't linked as the source of its own upload."""
    source = cases.dwi()
    lost = dict.fromkeys(['orientation', 'pos_min', 'pos_max', 'tr_ms', 'te_ms', 'ti_ms', 'flip_deg',
                          'acq_rel_s', 'series_number'])
    lone = dict(adc_of(source[0]), ref_series_keys=[], **lost)
    volumes = [uploaded(0, source, 'DWI'), uploaded(0, lone, 'ADC')]
    volumes[1].series['for_hash'] = None
    if uploads == 1:
        for v in volumes:
            v.series.pop('visit_part'), v.series.pop('visit_sitting')
    session, decisions, _ = analyzed(volumes)
    assert [g.link_state for g in session.groups] == ['ambiguous']
    assert decisions['ADC']['outcome'] == 'review_required'
