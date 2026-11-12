"""Shipped theme examples resolve identically on the Python engine (issue #109).

Mirrors ``packages/ui/tests/theme-examples.test.ts``: every committed
``packages/ui/themes/examples/*.theme.json`` resolves and passes the
base contrast rules, so a drift between ``resolveTheme``/``checkContrast``
and the Python port fails a test on one side or the other. The
``theme-examples`` TS test pins the committed CSS; this pins resolution.
"""

from __future__ import annotations

import json
from pathlib import Path

from erp_core.metadata.theme import check_contrast, load_base_theme, resolve_theme

_HERE = Path(__file__).resolve().parents[3] / "packages" / "ui" / "themes"
_BASE = load_base_theme()


def _examples() -> list[Path]:
    return sorted(_HERE.glob("examples/*.theme.json"))


def test_examples_directory_is_not_empty() -> None:
    assert _examples(), "expected at least one shipped theme example"


def test_every_example_resolves_and_passes_contrast() -> None:
    for path in _examples():
        payload = json.loads(path.read_text(encoding="utf-8"))
        override = {key: value for key, value in payload.items() if key != "$schema"}
        resolved = resolve_theme(_BASE, override)
        assert resolved.id == override["id"], path.name
        assert check_contrast(resolved, _BASE["contrast"]) == [], path.name
