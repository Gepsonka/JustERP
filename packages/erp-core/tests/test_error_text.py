"""Error texts without row values (issue #403)."""

from __future__ import annotations

from collections.abc import Callable

import asyncpg
import pytest
from erp_core import error_text as error_text_module
from erp_core.error_text import error_message, error_text, error_traceback, has_row_values

ROW = "Failing row contains (7, Jane Roe,\njane@example.com)."


def _not_null() -> asyncpg.PostgresError:
    error = asyncpg.NotNullViolationError('null value in column "name" violates not-null')
    error.detail = ROW
    return error


def _raised[E: Exception](error: E, cause: Exception | None = None) -> E:
    """``error`` with a traceback."""
    with pytest.raises(type(error)):
        raise error from cause
    return error


def _bad_argument() -> asyncpg.PostgresError:
    """What asyncpg raises for an argument it cannot encode, cause included."""
    return _raised(
        asyncpg.DataError(
            "invalid input for query argument $1: 'Jane Roe' (invalid literal: 'Jane Roe')"
        ),
        _raised(ValueError("invalid literal: 'Jane Roe'")),
    )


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


def _postgres(error: asyncpg.PostgresError, **fields: str) -> asyncpg.PostgresError:
    """``error`` with fields that the server sends."""
    for name, value in fields.items():
        setattr(error, name, value)
    return error


@pytest.mark.parametrize(
    "error",
    [
        _postgres(asyncpg.RaiseError("no such customer: Jane"), hint="Did you mean Jane Doe?"),
        _postgres(
            asyncpg.CheckViolationError("Jane is locked"), server_source_function="exec_stmt_raise"
        ),
        _postgres(
            asyncpg.InvalidTextRepresentationError("bad date"), hint='Try "Jane" as an ISO date'
        ),
        _postgres(
            asyncpg.PostgresSyntaxError('syntax error in tsquery: "Jane &"'),
            server_source_filename="tsquery.c",
        ),
    ],
    ids=["raised", "raised under another state", "hint", "tsquery"],
)
def test_texts_that_quote_values_are_left_out(error: asyncpg.PostgresError) -> None:
    text = error_text(error)

    assert "[left out]" in text
    assert "Jane" not in text


@pytest.mark.parametrize("error", [_not_null(), _bad_argument()], ids=["detail", "argument"])
@pytest.mark.parametrize(
    "quote",
    [
        str,
        repr,
        lambda error: str(error)[:-9],
        lambda error: repr(str(error)[:-9]),
        lambda error: repr(RuntimeError(f"refused: {error}")),
    ],
    ids=["whole", "repr", "cut", "repr of cut", "repr of wrapped"],
)
def test_an_error_raised_while_handling_one_repeats_no_value(
    error: Exception, quote: Callable[[Exception], str]
) -> None:
    """No ``from``: only ``__context__`` links the two."""
    later = RuntimeError(f"import failed: {quote(error)}, row 7")
    later.__context__ = error

    text = error_text(later)
    assert "Jane" not in text
    assert "jane@" not in text
    assert text.startswith("RuntimeError: import failed: ")
    assert text.endswith(", row 7")


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (
            _not_null(),
            (
                'NotNullViolationError (23502): null value in column "name" violates not-null\n'
                "DETAIL:  [left out]"
            ),
        ),
        (
            _bad_argument(),
            "DataError (22000): invalid input for query argument $1: [left out]",
        ),
        (
            asyncpg.InvalidTextRepresentationError('invalid syntax for type uuid: "Jane"'),
            "InvalidTextRepresentationError (22P02): invalid syntax for type uuid: [left out]",
        ),
        (
            asyncpg.InvalidTextRepresentationError("érvénytelen szintaxis: „Jane”"),
            "InvalidTextRepresentationError (22P02): érvénytelen szintaxis: [left out]",
        ),
        (
            asyncpg.StringDataRightTruncationError("value too long for type character varying(5)"),
            "StringDataRightTruncationError (22001): value too long for type character varying(5)",
        ),
        (
            _postgres(
                asyncpg.PostgresSyntaxError('syntax error at or near "FRM"'),
                server_source_filename="scan.l",
            ),
            'PostgresSyntaxError (42601): syntax error at or near "FRM"',
        ),
    ],
)
def test_what_helps_to_find_the_error_is_kept(error: Exception, text: str) -> None:
    assert error_text(error) == text


@pytest.mark.parametrize("quote", [str, repr, lambda error: repr(RuntimeError(str(error)))])
def test_a_repr_is_recognised_past_its_first_escaped_character(
    quote: Callable[[Exception], str],
) -> None:
    error = asyncpg.InvalidTextRepresentationError(
        'invalid syntax for type integer: "O\'Brien \\ Jane\nBudapest, Fő u. 1"'
    )
    later = RuntimeError(f"import failed: {quote(error)}")
    later.__cause__ = error

    text = error_message(later)

    assert "invalid syntax for type integer: [left out]" in text
    for value in ("Brien", "Jane", "Budapest"):
        assert value not in text


@pytest.mark.parametrize("quote", [str, repr, lambda error: str(error)[:-9]])
def test_a_huge_value_is_not_searched_character_by_character(
    quote: Callable[[Exception], str], monkeypatch: pytest.MonkeyPatch
) -> None:
    searched = 0
    matched = error_text_module._matched

    def count(text: str, start: int, safe: list[str], values: list[str]) -> tuple[int, int]:
        nonlocal searched
        searched += len(values)
        return matched(text, start, safe, values)

    monkeypatch.setattr(error_text_module, "_matched", count)
    error = asyncpg.InvalidTextRepresentationError(f'bad integer: "{"Jane Roe\n" * 300_000}"')
    later = RuntimeError(f"import failed: {quote(error)}")
    later.__cause__ = error

    text = error_message(later)

    assert "bad integer: [left out]" in text
    assert "Jane" not in text
    assert searched <= 4 * error_text_module._SEARCHED


def test_the_traceback_is_kept() -> None:
    wrapped = _raised(RuntimeError(f"import failed: {_bad_argument()}"), _bad_argument())

    trace = error_traceback(wrapped)

    kept = "invalid input for query argument $1: [left out]"
    assert trace.startswith("Traceback (most recent call last):")
    assert "test_error_text.py" in trace
    assert f"asyncpg.exceptions.DataError: {kept}" in trace
    assert trace.endswith(f"RuntimeError: import failed: {kept}")


def test_other_errors_are_unchanged() -> None:
    error = _raised(ValueError("bad input"))

    assert not has_row_values(error)
    assert error_text(error) == "ValueError: bad input"


def test_the_text_can_be_stored() -> None:
    """Postgres text holds neither NUL nor a lone surrogate."""
    assert error_message(ValueError("a\x00b\udc80c")) == "ab?c"
