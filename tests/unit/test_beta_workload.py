"""Measured workload summaries are bounded observations, not SLO assertions."""

import math

import pytest

from tests.integration.test_beta_workload import Samples


def test_empty_workload_summary_has_no_invented_observations() -> None:
    assert Samples().summary() == {"count": 0, "p50": 0.0, "p95": 0.0, "max": 0, "errors": 0}


def test_summary_uses_nearest_rank_and_preserves_observed_failures() -> None:
    values = Samples()
    for milliseconds in range(1, 101):
        values.record(float(milliseconds), failed=milliseconds == 100)
    assert values.summary() == {"count": 100, "p50": 50.0, "p95": 95.0, "max": 100.0, "errors": 1}


@pytest.mark.parametrize("value", [-1.0, math.inf, math.nan])
def test_nonfinite_or_negative_timings_are_not_reported(value: float) -> None:
    with pytest.raises(AssertionError):
        Samples().record(value)
