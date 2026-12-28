"""Theme validation hardening (issue #109, review round 2).

Every invalid identity, key, type or size must be a 400 naming the
field — never a 500 from a TypeError/ValueError deep in the resolver, a
broken CSS selector, or an unbounded value echoed to every user at
boot. Table-driven cases pin the field for each shape; the fuzz loop
feeds hostile mutations at every token position and asserts the only
exits are ``ValidationError`` (with field errors) or a resolved theme.
"""

from __future__ import annotations

import contextlib
import json
import os
import random
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import erp_core
import pytest
from erp_core import errors
from erp_core.metadata.theme import load_base_theme, resolve_theme, validate_theme_override

_CASES: list[tuple[str, Any, list[str]]] = [
    ("non-dict-top", ["not", "a", "dict"], ["theme"]),
    (
        "unknown-top-level-key",
        {"id": "t", "name": "T", "extends": "justerp", "bogus": {}},
        ["bogus"],
    ),
    (
        "schema-pointer-ignored",
        {
            "$schema": "x",
            "id": "t",
            "name": "T",
            "extends": "justerp",
            "colors": {"primary": {"light": "#1d4f91", "dark": "#7fb0f0"}},
        },
        [],
    ),
    ("numeric-id", {"id": 123, "name": "T", "extends": "justerp"}, ["id"]),
    ("empty-id", {"id": "", "name": "T", "extends": "justerp"}, ["id"]),
    ("uppercase-id", {"id": "Acme", "name": "T", "extends": "justerp"}, ["id"]),
    ("newline-id", {"id": "acme\n", "name": "T", "extends": "justerp"}, ["id"]),
    ("newline-carriage-id", {"id": "acme\r", "name": "T", "extends": "justerp"}, ["id"]),
    ("space-id", {"id": "ac me", "name": "T", "extends": "justerp"}, ["id"]),
    ("long-id", {"id": "a" * 64, "name": "T", "extends": "justerp"}, ["id"]),
    ("dict-name", {"id": "t", "name": {"first": "T"}, "extends": "justerp"}, ["name"]),
    ("empty-name", {"id": "t", "name": "", "extends": "justerp"}, ["name"]),
    ("long-name", {"id": "t", "name": "N" * 201, "extends": "justerp"}, ["name"]),
    ("huge-name", {"id": "t", "name": "N" * 5_000_000, "extends": "justerp"}, ["name"]),
    (
        "huge-description",
        {"id": "t", "name": "T", "extends": "justerp", "description": "d" * 2001},
        ["description"],
    ),
    (
        "dict-description",
        {"id": "t", "name": "T", "extends": "justerp", "description": {"x": 1}},
        ["description"],
    ),
    (
        "non-dict-colors",
        {"id": "t", "name": "T", "extends": "justerp", "colors": ["#ffffff"]},
        ["colors"],
    ),
    (
        "non-dict-radius",
        {"id": "t", "name": "T", "extends": "justerp", "radius": "8px"},
        ["radius"],
    ),
    (
        "non-dict-shadow",
        {"id": "t", "name": "T", "extends": "justerp", "shadow": 5},
        ["shadow"],
    ),
    (
        "newline-hex",
        {"id": "t", "name": "T", "extends": "justerp", "colors": {"primary": "#1d4f91\n"}},
        [
            "colors.chart-1.dark",
            "colors.chart-1.light",
            "colors.primary.dark",
            "colors.primary.light",
            "colors.ring.light",
        ],
    ),
    (
        "carriage-hex",
        {"id": "t", "name": "T", "extends": "justerp", "colors": {"primary": "#1d4f91\r"}},
        [
            "colors.chart-1.dark",
            "colors.chart-1.light",
            "colors.primary.dark",
            "colors.primary.light",
            "colors.ring.light",
        ],
    ),
    (
        "newline-length",
        {"id": "t", "name": "T", "extends": "justerp", "radius": {"radius-md": "8px\n"}},
        ["radius.radius-md"],
    ),
    (
        "newline-shadow",
        {"id": "t", "name": "T", "extends": "justerp", "shadow": {"shadow-sm": "none\n"}},
        ["shadow.shadow-sm.light", "shadow.shadow-sm.dark"],
    ),
    (
        "unbalanced-double-quote",
        {"id": "t", "name": "T", "extends": "justerp", "fonts": {"sans": 'Arial"'}},
        ["fonts.sans"],
    ),
    (
        "unbalanced-single-quote",
        {"id": "t", "name": "T", "extends": "justerp", "fonts": {"sans": "Arial'"}},
        ["fonts.sans"],
    ),
    (
        "numeric-color-mode",
        {"id": "t", "name": "T", "extends": "justerp", "colors": {"primary": {"light": 123}}},
        ["colors.primary.light"],
    ),
    (
        "dict-color-mode",
        {
            "id": "t",
            "name": "T",
            "extends": "justerp",
            "colors": {"primary": {"light": {"r": 1}}},
        },
        ["colors.primary.light"],
    ),
]


@pytest.mark.parametrize(("case_id", "payload", "fields"), _CASES, ids=[c[0] for c in _CASES])
def test_invalid_shapes_are_400s_naming_the_field(
    case_id: str, payload: Any, fields: list[str]
) -> None:
    if not fields:
        validate_theme_override(payload)
        return
    with pytest.raises(errors.ValidationError) as excinfo:
        validate_theme_override(payload)
    assert sorted(e["field"] for e in excinfo.value.field_errors) == sorted(fields), case_id


def test_huge_name_never_reaches_clients() -> None:
    with pytest.raises(errors.ValidationError) as excinfo:
        validate_theme_override({"id": "t", "name": "N" * 5_000_000, "extends": "justerp"})
    assert excinfo.value.field_errors == [
        {"field": "name", "message": "name must be 1-200 characters of text"}
    ]


_EVILS: tuple[str, ...] = (
    "#fff\n",
    "#ffffff\r\n",
    "acme\n",
    "8px\n",
    "none\n",
    'Arial"',
    "url(x)",
    ";",
    "{",
    "}",
    ":root{--x:1}",
    "</style>",
    "\x00",
    "A" * 10_000,
    "1" * 10_000,
    "#",
    "#gggggg",
    "expression(alert(1))",
)


def _mutated(rng: random.Random, template: dict[str, Any]) -> dict[str, Any]:
    """One hostile mutation: evil values at random token positions."""
    import copy

    payload: dict[str, Any] = copy.deepcopy(template)
    spots = [
        ("colors", rng.choice(["primary", "sidebar", "ring", "chart-1"])),
        ("radius", "radius-md"),
        ("shadow", "shadow-sm"),
        ("fonts", "sans"),
        ("spacing", "space-2"),
        ("opacity", "opacity-disabled"),
        ("borderWidth", "border-width"),
    ]
    for _ in range(rng.randint(1, 4)):
        group, token = rng.choice(spots)
        evil: Any = rng.choice(_EVILS)
        if rng.random() < 0.2:
            evil = {"light": evil, "dark": rng.choice(_EVILS)}
        payload.setdefault(group, {})[token] = evil
    if rng.random() < 0.3:
        payload[rng.choice(["bogus", "$other", "ID", "Name"])] = rng.choice(_EVILS)
    return payload


def test_fuzz_never_500s_and_always_names_fields() -> None:
    rng = random.Random(109)
    template: dict[str, Any] = {"id": "t", "name": "T", "extends": "justerp"}
    for _ in range(300):
        payload = _mutated(rng, template)
        try:
            validate_theme_override(payload)
        except errors.ValidationError as exc:
            assert exc.field_errors, payload
            assert all(isinstance(e.get("field"), str) and e["field"] for e in exc.field_errors), (
                payload
            )
        else:
            resolved = validate_theme_override(payload)
            assert isinstance(resolved.id, str)
            assert isinstance(resolved.name, str)


def test_fuzz_resolve_paths_never_raise_bare() -> None:
    rng = random.Random(1109)
    base = load_base_theme()
    template: dict[str, Any] = {"id": "t", "name": "T", "extends": "justerp"}
    for _ in range(300):
        payload = _mutated(rng, template)
        if rng.random() < 0.2:
            payload["id"] = rng.choice([123, None, ["x"], {"x": 1}, "A" * 70, "a\nb"])
            payload["name"] = rng.choice([456, None, ["y"], "N" * 500])
        from erp_core.metadata.theme import ThemeValidationError

        with contextlib.suppress(ThemeValidationError):
            resolve_theme(base, payload)


def test_the_built_in_theme_is_the_one_of_the_web_app() -> None:
    source = Path(__file__).resolve().parents[3] / "packages/ui/themes/justerp.theme.json"
    assert load_base_theme() == json.loads(source.read_text(encoding="utf-8"))


def test_the_built_in_theme_is_found_without_the_repository(tmp_path: Path) -> None:
    """Issue #633: an image has only the installed package. There, no theme could be saved."""
    package = Path(erp_core.__file__).parent
    shutil.copytree(package, tmp_path / "erp_core", ignore=shutil.ignore_patterns("__pycache__"))
    code = (
        "import erp_core; from erp_core.metadata.theme import brand_tokens;"
        "print(erp_core.__file__); print(brand_tokens(None, None)['colors']['primary'])"
    )
    ran = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert ran.returncode == 0, ran.stderr
    where, primary = ran.stdout.split()
    assert Path(where).is_relative_to(tmp_path.resolve())
    assert primary.startswith("#")
