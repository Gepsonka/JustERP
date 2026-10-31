"""Unit tests for the percentile maths (pure, no database)."""

import pytest
from erp_bench.stats import merge, percentile, summarize


def test_percentile_rejects_empty() -> None:
    with pytest.raises(ValueError):
        percentile([], 95)


def test_percentile_rejects_out_of_range() -> None:
    with pytest.raises(ValueError):
        percentile([1.0], -1)
    with pytest.raises(ValueError):
        percentile([1.0], 101)


def test_percentile_single_sample() -> None:
    assert percentile([7.5], 95) == 7.5


def test_percentile_exact_rank() -> None:
    samples = [10.0, 20.0, 30.0, 40.0, 50.0]
    assert percentile(samples, 0) == 10.0
    assert percentile(samples, 50) == 30.0
    assert percentile(samples, 100) == 50.0


def test_percentile_interpolates() -> None:
    # rank = (4 - 1) * 0.95 = 2.85 -> between 30 and 40.
    assert percentile([10.0, 20.0, 30.0, 40.0], 95) == pytest.approx(38.5)


def test_summarize_counts_and_orders() -> None:
    stats = summarize([5.0, 1.0, 3.0])
    assert stats["count"] == 3
    assert stats["min_ms"] == 1.0
    assert stats["max_ms"] == 5.0
    assert stats["mean_ms"] == pytest.approx(3.0)
    assert stats["p50_ms"] == 3.0


def test_summarize_empty_is_zeroed() -> None:
    stats = summarize([])
    assert stats["count"] == 0
    assert stats["p95_ms"] == 0.0


def test_merge_concatenates() -> None:
    assert merge([1.0], [2.0, 3.0], []) == [1.0, 2.0, 3.0]
