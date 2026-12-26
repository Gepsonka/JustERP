"""Error texts without row values (issue #403)."""

from __future__ import annotations

import asyncpg
import pytest
from erp_core.error_text import error_message, error_text, error_traceback, has_row_values

ROW = "Failing row contains (7, Jane Roe,\njane@example.com)."


def _not_null() -> asyncpg.PostgresError:
    error = asyncpg.NotNullViolationError('null value in column "name" violates not-null')
    error.detail = ROW
    return error


def _bad_argument() -> asyncpg.PostgresError:
    """What asyncpg raises for an argument it cannot encode, cause included."""
    try:
        try:
            raise ValueError("invalid literal: 'Jane Roe'")
        except ValueError as exc:
            raise asyncpg.DataError(
                "invalid input for query argument $1: 'Jane Roe' (invalid literal: 'Jane Roe')"
            ) from exc
    except asyncpg.DataError as exc:
        return exc


def _raised(error: Exception, cause: Exception | None = None) -> Exception:
    try:
        raise error from cause
    except Exception as exc:
        return exc


@pytest.mark.parametrize("error", [_not_null(), _bad_argument()], ids=["detail", "argument"])
@pytest.mark.parametrize("wrapped", [None, "from", "group"])
def test_no_row_value_is_left(error: Exception, wrapped: str | None) -> None:
    if wrapped == "from":
        error = _raised(RuntimeError(f"import failed: {error}"), error)
    elif wrapped == "group":
        error = _raised(ExceptionGroup("two", [_raised(error), ValueError("other")]))

    for text in (error_message(error), error_text(error), error_traceback(error)):
        assert "Jane" not in text
        assert "jane@" not in text


def test_what_helps_to_find_the_error_is_kept() -> None:
    assert error_text(_not_null()) == (
        'NotNullViolationError: null value in column "name" violates not-null\nDETAIL:  [left out]'
    )
    wrapped = _raised(RuntimeError(f"import failed: {_bad_argument()}"), _bad_argument())
    trace = error_traceback(wrapped)
    assert trace.startswith("Traceback (most recent call last):")
    assert "test_error_text.py" in trace
    assert "asyncpg.exceptions.DataError: [left out]" in trace
    assert trace.endswith("RuntimeError: import failed: [left out]")


def test_other_errors_are_unchanged() -> None:
    error = _raised(ValueError("bad input"))

    assert not has_row_values(error)
    assert error_text(error) == "ValueError: bad input"


def test_the_text_can_be_stored() -> None:
    """Postgres text holds neither NUL nor a lone surrogate."""
    assert error_message(ValueError("a\x00b\udc80c")) == "ab?c"
