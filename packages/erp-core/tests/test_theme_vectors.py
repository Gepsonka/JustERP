"""Shared theme conformance vectors, Python side (issue #109).

Runs the SAME ``packages/ui/themes/vectors.json`` file as the TypeScript
test ``packages/ui/tests/theme-vectors.test.ts``: a drift between
``resolve_theme``/``check_contrast`` and ``resolveTheme``/``checkContrast``
fails a test on one side or the other.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from erp_core.metadata.theme import (
    ThemeValidationError,
    check_contrast,
    load_base_theme,
    merge_theme_overrides,
    resolve_theme,
    theme_to_css,
)

_VECTORS = json.loads(
    (Path(__file__).resolve().parents[3] / "packages" / "ui" / "themes" / "vectors.json").read_text(
        encoding="utf-8"
    )
)


def _base() -> dict[str, Any]:
    return load_base_theme()


@pytest.mark.parametrize("vector", _VECTORS["valid"], ids=lambda v: v["id"])
def test_valid_vectors_resolve_and_pass_contrast(vector: dict[str, Any]) -> None:
    base = _base()
    resolved = resolve_theme(base, vector["override"])
    assert check_contrast(resolved, base["contrast"]) == []
    assert theme_to_css(resolved)


@pytest.mark.parametrize("vector", _VECTORS["invalid"], ids=lambda v: v["id"])
def test_invalid_vectors_list_every_issue_at_once(vector: dict[str, Any]) -> None:
    with pytest.raises(ThemeValidationError) as excinfo:
        resolve_theme(_base(), vector["override"])
    assert sorted(i.path for i in excinfo.value.issues) == sorted(vector["paths"])


@pytest.mark.parametrize("vector", _VECTORS["contrast"], ids=lambda v: v["id"])
def test_contrast_vectors_fail_exactly_the_listed_pairs(vector: dict[str, Any]) -> None:
    base = _base()
    resolved = resolve_theme(base, vector["override"])
    actual = check_contrast(resolved, base["contrast"])
    assert [(f.mode, f.text, f.on, f.min) for f in actual] == [
        (f["mode"], f["text"], f["on"], f["min"]) for f in vector["failures"]
    ]
    for found, expected in zip(actual, vector["failures"], strict=True):
        assert found.ratio == pytest.approx(expected["ratio"], abs=0.01)


_SPOTS = (
    ("colors.primary", {"colors": {"primary": None}}),
    ("radius.radius-md", {"radius": {"radius-md": None}}),
    ("shadow.shadow-sm", {"shadow": {"shadow-sm": None}}),
    ("fonts.sans", {"fonts": {"sans": None}}),
)


def _with_evil(template: dict[str, Any], evil: str) -> dict[str, Any]:
    out: dict[str, Any] = {"id": "t", "name": "T", "extends": "justerp"}
    for group, tokens in template.items():
        out[group] = dict.fromkeys(tokens, evil)
    return out


@pytest.mark.parametrize("evil", _VECTORS["injections"])
def test_injection_strings_rejected_in_every_token_kind(evil: str) -> None:
    base = _base()
    for spot, template in _SPOTS:
        with pytest.raises(ThemeValidationError) as excinfo:
            resolve_theme(base, _with_evil(template, evil))
        assert any(
            p == spot or p.startswith(spot + ".") for p in (i.path for i in excinfo.value.issues)
        ), f"injection {evil!r} not pinned to {spot}"


def test_rejects_theme_id_breaking_out_of_css_selector() -> None:
    base = _base()
    resolved = resolve_theme(base, {"id": "t", "name": "T", "extends": "justerp"})
    resolved.id = 'evil"] :root{--x:1} /*'
    with pytest.raises(ThemeValidationError):
        theme_to_css(resolved)


@pytest.mark.parametrize("vector", _VECTORS["merge"], ids=lambda v: v["id"])
def test_merge_vectors_agree_with_typescript(vector: dict[str, Any]) -> None:
    assert merge_theme_overrides(vector["lower"], vector["upper"]) == vector["expected"]


@pytest.mark.parametrize("vector", _VECTORS["css"], ids=lambda v: v["id"])
def test_css_vectors_match_typescript_output(vector: dict[str, Any]) -> None:
    resolved = resolve_theme(_base(), vector["override"])
    assert theme_to_css(resolved) == vector["css"]
