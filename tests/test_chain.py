"""The chain search and the durations of summarize's criteria (summarize.chain; the cohort command's, 0.9.0): pure
functions, shared by the master data and a select folder. The tests through the command are in test_derivative.py
and test_summarize.py.
"""
from itertools import combinations
import math
import random

import pytest

from mri_dicom_pipeline.summarize import chain


def brute_force(days, n_min, lo, hi, span_min):
    """Every subsequence, as the definition says (chain.py), sorted by (-visits, -span, dates)."""
    if not days:
        return None, 'no_qualifying_visit'
    if len(days) < n_min:
        return None, 'too_few_visits'
    valid = [c for k in range(1, len(days) + 1) for c in combinations(days, k)
             if all(lo <= c[i + 1] - c[i] <= hi for i in range(k - 1))]
    if not any(len(c) >= n_min for c in valid):
        return None, 'intervals'
    qualifying = [c for c in valid if len(c) >= n_min and c[-1] - c[0] >= span_min]
    if not qualifying:
        return None, 'span'
    return min(qualifying, key=lambda c: (-len(c), -(c[-1] - c[0]), c)), ''


def test_chain_matches_a_brute_force_search():
    """3,000 seeded random visit sets: the qualifying visits now, and with the pending ones (after review)."""
    rng = random.Random(20261208)
    for case in range(3000):
        visits = sorted(rng.sample(range(0, 3000), rng.randint(0, 9)))
        status = {d: rng.choice(('qualifying', 'qualifying', 'pending', 'not_qualifying')) for d in visits}
        n_min = rng.randint(1, 4)
        lo = rng.choice([0, 0, 42, 273, 365])
        hi = rng.choice([None, None, 200, 457, 800])
        span_min = rng.choice([0, 0, 365, 730, 1826])
        for counted in (('qualifying',), ('qualifying', 'pending')):
            days = [d for d in visits if status[d] in counted]
            expected = brute_force(days, n_min, lo, math.inf if hi is None else hi, span_min)
            assert chain.best_chain(days, n_min, lo, hi, span_min) == expected, (case, days, n_min, lo, hi, span_min)


def test_interval_and_span_bounds_are_inclusive():
    assert chain.best_chain([0, 273], 2, lo=273) == ((0, 273), '')
    assert chain.best_chain([0, 272], 2, lo=273) == (None, 'intervals')
    assert chain.best_chain([0, 457], 2, hi=457) == ((0, 457), '')
    assert chain.best_chain([0, 458], 2, hi=457) == (None, 'intervals')
    assert chain.best_chain([0, 365], 2, span_min=365) == ((0, 365), '')
    assert chain.best_chain([0, 364], 2, span_min=365) == (None, 'span')
    assert chain.best_chain([0], 1, span_min=1) == (None, 'span')  # a lone visit spans 0 days
    assert chain.best_chain([0, 100, 200], 2, lo=150) == ((0, 200), '')  # the visit between is skipped
    assert chain.best_chain([], 1) == (None, 'no_qualifying_visit')
    assert chain.best_chain([0], 2) == (None, 'too_few_visits')


@pytest.mark.parametrize('text,days,lower,upper', [
    ('400d', 400, 400, 400), ('6w', 42, 42, 42), ('9m', 273.9375, 273, 274), ('15m', 456.5625, 456, 457),
    ('1y', 365.25, 365, 366), ('1.5y', 547.875, 547, 548), ('2y', 730.5, 730, 731), ('5y', 1826.25, 1826, 1827),
    ('12M', 365.25, 365, 366), ('0d', 0, 0, 0)])
def test_durations_round_to_whole_days(text, days, lower, upper):
    assert chain.parse_duration(text) == pytest.approx(days)
    assert chain.bound_days(chain.parse_duration(text), True) == lower
    assert chain.bound_days(chain.parse_duration(text), False) == upper


@pytest.mark.parametrize('text', ['9', 'm', '-1y', '1.2.3y', '1yr', '', 'y1', '1 y d'])
def test_bad_durations_are_refused(text):
    with pytest.raises(ValueError, match='400d, 6w, 9m, 1y or 1.5y'):
        chain.parse_duration(text)
