"""Naming series rendering (pure unit tests; allocation needs a live DB)."""

from __future__ import annotations

import pytest
from erp_core import errors
from erp_core.naming import render_series


def test_comp_series_zero_pads_to_five() -> None:
    assert render_series("COMP-.#####", 7, year=2026) == "COMP-00007"


def test_so_series_fills_year_and_counter() -> None:
    assert render_series("SO-.YYYY.-.#####", 7, year=2026) == "SO-2026-00007"


def test_counter_wider_than_run_keeps_all_digits() -> None:
    assert render_series("COMP-.###", 12345, year=2026) == "COMP-12345"


def test_first_value_starts_at_one() -> None:
    assert render_series("CUST-.#####", 1, year=2026) == "CUST-00001"


def test_series_without_placeholder_is_rejected() -> None:
    with pytest.raises(errors.ValidationError):
        render_series("COMP-NOSEQ", 1, year=2026)


def test_negative_value_is_rejected() -> None:
    with pytest.raises(errors.ValidationError):
        render_series("COMP-.#####", -1, year=2026)
