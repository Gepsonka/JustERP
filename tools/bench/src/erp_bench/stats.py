"""Latency statistics (pure, unit-tested)."""

from __future__ import annotations

import math
from typing import Any


def percentile(sorted_samples: list[float], pct: float) -> float:
    """Linear-interpolation percentile of pre-sorted samples (0 <= pct <= 100)."""
    if not sorted_samples:
        raise ValueError("percentile of empty samples")
    if not 0.0 <= pct <= 100.0:
        raise ValueError(f"percentile {pct} out of range 0..100")
    if len(sorted_samples) == 1:
        return sorted_samples[0]
    rank = (len(sorted_samples) - 1) * (pct / 100.0)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return sorted_samples[low]
    frac = rank - low
    return sorted_samples[low] + (sorted_samples[high] - sorted_samples[low]) * frac


def summarize(samples_ms: list[float]) -> dict[str, Any]:
    """Aggregate latency samples (milliseconds) into a small stats dict."""
    ordered = sorted(samples_ms)
    return {
        "count": len(ordered),
        "min_ms": ordered[0] if ordered else 0.0,
        "mean_ms": (sum(ordered) / len(ordered)) if ordered else 0.0,
        "p50_ms": percentile(ordered, 50) if ordered else 0.0,
        "p95_ms": percentile(ordered, 95) if ordered else 0.0,
        "p99_ms": percentile(ordered, 99) if ordered else 0.0,
        "max_ms": ordered[-1] if ordered else 0.0,
    }


def merge(*groups: list[float]) -> list[float]:
    """Concatenate sample groups (used to merge repeats)."""
    out: list[float] = []
    for group in groups:
        out.extend(group)
    return out
