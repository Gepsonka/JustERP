"""Conformance suite: every vector in ``schemas/expressions/vectors.json`` must pass.

Both implementations (Python here, TypeScript in ``packages/engine-web``) load
the same file, so any divergence in grammar, decimal handling, null rules, or
error kinds fails loudly here. See ``schemas/expressions/GRAMMAR.md``.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
from erp_core.expressions import (
    ExpressionEvalError,
    ExpressionSyntaxError,
    evaluate,
    to_tagged,
)

_VECTORS_PATH = next(
    parent / "schemas" / "expressions" / "vectors.json"
    for parent in [Path(__file__).resolve(), *Path(__file__).resolve().parents]
    if (parent / "schemas" / "expressions" / "vectors.json").exists()
)


def _load_vectors() -> list[dict[str, Any]]:
    raw = json.loads(
        _VECTORS_PATH.read_text(encoding="utf-8"), parse_float=Decimal, parse_int=Decimal
    )
    if not isinstance(raw, dict) or not isinstance(raw.get("vectors"), list):
        raise ValueError(f"malformed vectors file: {_VECTORS_PATH}")
    vectors = raw["vectors"]
    if not all(isinstance(vector, dict) for vector in vectors):
        raise ValueError(f"malformed vectors file: {_VECTORS_PATH}")
    return cast("list[dict[str, Any]]", vectors)


def _canonical(tagged: Any) -> Any:
    """Normalize a tagged result so decimals compare by value, not by spelling."""
    if isinstance(tagged, dict) and set(tagged) <= {"type", "value"} and "type" in tagged:
        kind = tagged["type"]
        if kind == "decimal":
            return ("decimal", Decimal(str(tagged["value"])))
        if kind == "list":
            assert isinstance(tagged["value"], list)
            return ("list", tuple(_canonical(item) for item in tagged["value"]))
        if kind in ("null", "boolean", "string", "date"):
            return (kind, tagged.get("value"))
    raise AssertionError(f"malformed tagged value: {tagged!r}")


@pytest.mark.parametrize("vector", _load_vectors(), ids=[v["id"] for v in _load_vectors()])
def test_conformance_vector(vector: dict[str, Any]) -> None:
    expression = vector["expression"]
    context = vector.get("context", {})
    assert isinstance(expression, str)
    assert isinstance(context, dict)

    if "result" in vector:
        assert "error" not in vector, f"{vector['id']}: vector needs exactly one of result/error"
        assert _canonical(to_tagged(evaluate(expression, context))) == _canonical(vector["result"])
        return

    assert vector.get("error") in ("syntax", "eval"), f"{vector['id']}: bad error kind"
    expected = ExpressionSyntaxError if vector["error"] == "syntax" else ExpressionEvalError
    with pytest.raises(expected) as caught:
        evaluate(expression, context)
    assert caught.value.position is not None
