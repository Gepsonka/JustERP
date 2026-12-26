"""Posting-rule unit tests (issue #59 review, item 13).

Pure tests, no database: the shared gates in `rules.py` refuse
non-numeric and boolean amounts, enforce currency scale and the sane
magnitude bound, and map database guard failures to 400s.
"""

from __future__ import annotations

from decimal import Decimal

import asyncpg
import pytest
from erp_accounting import rules
from erp_core import errors


def test_coerce_decimal_gates() -> None:
    assert rules.coerce_decimal("100.25", where="lines[0]", field="debit", voucher="V") == (
        Decimal("100.25")
    )
    for bad in ("abc", True, "NaN", "Infinity", "-Infinity", None):
        with pytest.raises(errors.ValidationError):
            rules.coerce_decimal(bad, where="lines[0]", field="debit", voucher="V")


def test_scale_and_magnitude_gates() -> None:
    rules.check_scale(Decimal("1.00"), 2, where="w", field="f", voucher="V")
    with pytest.raises(errors.ValidationError, match="decimal places"):
        rules.check_scale(Decimal("1.001"), 2, where="w", field="f", voucher="V")
    rules.check_magnitude(Decimal(9999999999999999), where="w", field="f", voucher="V")
    with pytest.raises(errors.ValidationError, match="too large"):
        rules.check_magnitude(Decimal(10000000000000000), where="w", field="f", voucher="V")
    with pytest.raises(errors.ValidationError, match="finite"):
        rules.require_finite(Decimal("NaN"), where="w", field="f", voucher="V")


def test_map_db_error_names_the_check() -> None:
    mapped = rules.map_db_error(
        asyncpg.CheckViolationError('check constraint "ck_x" is violated'),
        voucher="GL voucher",
    )
    assert isinstance(mapped, errors.ValidationError)
    assert "GL voucher" in str(mapped)


def test_map_db_error_keeps_guard_words() -> None:
    mapped = rules.map_db_error(
        asyncpg.RaiseError("GL posting refused: the account is disabled"),
        voucher="GL voucher",
    )
    assert isinstance(mapped, errors.ValidationError)
    assert "account is disabled" in str(mapped)


def test_map_db_error_says_a_link_is_gone() -> None:
    mapped = rules.map_db_error(
        asyncpg.ForeignKeyViolationError('insert on table "gl_entry" violates "fk_x"'),
        voucher="GL voucher",
    )
    assert str(mapped) == "Invalid GL voucher: a linked account or fiscal year no longer exists"
