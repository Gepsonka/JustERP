"""Shared message-format conformance vectors, Python side (issue #254).

Runs the SAME ``erp_core/i18n/vectors.json`` file as the TypeScript test
(``packages/engine-web/tests/i18n-vectors.test.ts``): a drift between the
Python twin and the ``intl-messageformat`` reference fails a test on one
side or the other. Both runners normalize Unicode spaces before
comparing (see the vectors ``$comment``).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from erp_core.i18n.messageformat import MAX_NESTING, MessageFormatError, format_message

_VECTORS = json.loads(
    (Path(__file__).resolve().parents[1] / "src" / "erp_core" / "i18n" / "vectors.json").read_text(
        encoding="utf-8"
    )
)

_SPACE_RE = re.compile(r"[\u0020\u00a0\u202f\u2009]+")


def _normalize(text: str) -> str:
    return _SPACE_RE.sub(" ", text).strip()


@pytest.mark.parametrize("vector", _VECTORS["cases"], ids=lambda v: v["id"])
def test_shared_vectors_format_identically(vector: dict[str, Any]) -> None:
    rendered = format_message(vector["pattern"], vector["locale"], dict(vector.get("args", {})))
    assert _normalize(rendered) == _normalize(vector["expected"])


@pytest.mark.parametrize("vector", _VECTORS["errors"], ids=lambda v: v["id"])
def test_shared_error_vectors_raise(vector: dict[str, Any]) -> None:
    with pytest.raises(MessageFormatError):
        format_message(vector["pattern"], vector.get("locale", "en"), dict(vector.get("args", {})))


def test_hostile_nesting_fails_with_the_parsers_own_error() -> None:
    """A deeply nested message is refused, not a stack overflow (overrides are user input)."""
    ok_depth = MAX_NESTING - 1
    ok = "{a, select, other {" * ok_depth + "x" + "}}" * ok_depth
    assert format_message(ok, "en", {"a": "other"}) == "x"

    for depth in (MAX_NESTING + 1, 500, 5000):
        hostile = "{a, select, other {" * depth + "x" + "}}" * depth
        try:
            format_message(hostile, "en", {"a": "other"})
        except MessageFormatError:
            continue
        raise AssertionError(f"nesting {depth} was accepted")
