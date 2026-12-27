"""When a finished file stays open although its owner's rules changed (issue #512).

:func:`erp_core.sdk.files.still_sees` compares two moments. It may only say
yes when the later rules open at least as much, and may say no when unsure.
"""

from __future__ import annotations

from typing import Any

import pytest
from erp_core.sdk.files import _covers, _implies


def _is(field: str, value: Any) -> dict[str, Any]:
    return {"field": field, "op": "=", "value": value}


def _in(field: str, *values: Any) -> dict[str, Any]:
    return {"field": field, "op": "in", "value": list(values)}


def _all(*nodes: Any) -> dict[str, Any]:
    return {"and": list(nodes)}


def _any(*nodes: Any) -> dict[str, Any]:
    return {"or": list(nodes)}


A, B, C = _is("a", 1), _is("b", 1), {"field": "c", "op": ">", "value": 5}

#: ``(before, now, whether everything that passed before still passes)``.
RULES: list[tuple[Any, Any, bool]] = [
    (None, None, True),
    (A, None, True),
    (None, A, False),
    (A, A, True),
    (A, B, False),
    (_all(A, B), A, True),
    (A, _all(A, B), False),
    (_all(A, B), _all(B, A), True),
    (A, _any(A, B), True),
    (_any(A, B), A, False),
    (_any(A, B), _any(C, B, A), True),
    (_all(A, B), _any(_all(A, B), C), True),
    (_all(_any(A, B), C), _all(C), True),
    (_in("a", 1), _in("a", 1, 2), True),
    (_in("a", 1, 2), _in("a", 1), False),
    (_is("a", 1), _in("a", 1, 2), True),
    (_in("a", 1), _in("b", 1, 2), False),
    # Not told apart from the outside, so no.
    (C, {**C, "value": 1}, False),
    ({**C, "op": "not_in", "value": [1]}, {**C, "op": "not_in", "value": [1, 2]}, False),
    (A, {"and": []}, False),
    ({"or": []}, A, False),
]


@pytest.mark.parametrize(("before", "now", "wider"), RULES)
def test_a_rule_is_wider_only_when_it_can_be_told(before: Any, now: Any, wider: bool) -> None:
    assert _implies(before, now) is wider


def _documents(rule: Any = None, *, granted: bool = True, shared: tuple[str, ...] = ()) -> Any:
    return {"granted": granted, "rule": rule, "shared": list(shared)}


NOTHING = _documents(granted=False)


@pytest.mark.parametrize(
    ("before", "now", "covered"),
    [
        (_documents(A), _documents(A, shared=("1",)), True),
        (_documents(A, shared=("1",)), _documents(A), False),
        (_documents(A, shared=("1",)), _documents(), True),
        (_documents(granted=False, shared=("1",)), _documents(A, shared=("1",)), True),
        (_documents(A), _documents(granted=False, shared=("1",)), False),
        (_documents(), NOTHING, False),
        (NOTHING, NOTHING, True),
        (_documents(), {"own": None, "parents": {}}, False),
    ],
)
def test_shares_are_judged_apart_from_the_rule(before: Any, now: Any, covered: bool) -> None:
    assert _covers(now, before) is covered


def _rows(
    documents: Any,
    *,
    own: Any = None,
    fields: tuple[str, ...] = ("lines",),
    shared_fields: tuple[str, ...] = (),
) -> dict[str, Any]:
    parent = {
        "fields": list(fields),
        "shared_fields": list(shared_fields),
        "shared": documents["shared"],
        "documents": documents,
    }
    return {"own": own, "parents": {"sales.Order": parent}}


ONE, TWO = _documents(A, shared=("1",)), _documents(A, shared=("1", "2"))


@pytest.mark.parametrize(
    ("before", "now", "covered"),
    [
        (_rows(ONE), _rows(TWO), True),
        (_rows(TWO), _rows(ONE), False),
        (_rows(ONE), _rows(_documents()), True),
        (_rows(ONE), {"own": None, "parents": {}}, False),
        (_rows(ONE, fields=("lines", "taxes")), _rows(ONE), False),
        # A table only a share opened needs the share, or the role on it.
        (_rows(ONE, fields=(), shared_fields=("lines",)), _rows(ONE), True),
        (
            _rows(ONE, fields=(), shared_fields=("lines",)),
            _rows(_documents(), fields=(), shared_fields=("lines",)),
            False,
        ),
        (_rows(ONE, own=_all(A, B)), _rows(ONE, own=A), True),
        (_rows(ONE, own=A), _rows(ONE, own=B), False),
        (_rows(ONE), _rows(ONE, own=B), False),
        # The share opened its rows past their own rule, and it is gone.
        (_rows(ONE, own=A), _rows(_documents(), own=A), False),
        (_rows(ONE, own=A), _rows(_documents()), True),
    ],
)
def test_rows_follow_every_document_type(before: Any, now: Any, covered: bool) -> None:
    assert _covers(now, before) is covered
