"""Unit tests for `erp i18n` (issue 254): pseudo generation freshness, the
hardcoded-string scanner, and catalog namespace/key helpers. Pure (no
database, no repo checkout needed except the real catalogs for the
freshness test).
"""

from __future__ import annotations

from pathlib import Path

from erp_cli.i18n import (
    catalog_namespaces,
    check_catalogs,
    hardcoded_strings,
    pseudo_catalog,
)

REPO = Path(__file__).resolve().parents[3]


def test_pseudo_catalogs_are_fresh() -> None:
    """Committed pseudo-locales match what `erp i18n pseudo --write` makes."""
    import json

    english = {
        key: value
        for key, value in json.loads(
            (REPO / "packages/erp-core/src/erp_core/i18n/catalogs/en.json").read_text(
                encoding="utf-8"
            )
        ).items()
        if key != "_meta"
    }
    for pseudo in ("en-XA", "ar-XB"):
        committed = json.loads(
            (REPO / f"packages/erp-core/src/erp_core/i18n/catalogs/{pseudo}.json").read_text(
                encoding="utf-8"
            )
        )
        assert committed == pseudo_catalog(pseudo, english)


def test_hardcoded_scanner_flags_rendered_text(tmp_path: Path) -> None:
    component = tmp_path / "Widget.tsx"
    component.write_text(
        "export function W(): JSX.Element {\n"
        "  return <p>Hello there</p>;\n"
        "}\n",
        encoding="utf-8",
    )
    findings = hardcoded_strings(component)
    assert any("jsx text" in finding for finding in findings)


def test_hardcoded_scanner_skips_code_and_symbols(tmp_path: Path) -> None:
    component = tmp_path / "Widget.tsx"
    component.write_text(
        "const t = (s: string): string => s;\n"
        "export function W(): JSX.Element {\n"
        "  return (\n"
        '    <button type=\"button\" aria-label={t(\"shell.nav.search\")}>\n'
        "      <kbd>⌘K</kbd>\n"
        "    </button>\n"
        "  );\n"
        "}\n",
        encoding="utf-8",
    )
    assert hardcoded_strings(component) == []


def test_hardcoded_scanner_flags_toasts(tmp_path: Path) -> None:
    module = tmp_path / "actions.ts"
    module.write_text('toast("Saved");\n', encoding="utf-8")
    assert hardcoded_strings(module) != []


def test_catalog_namespaces_cover_kernel_and_crm() -> None:
    namespaces = catalog_namespaces(REPO)
    assert "kernel" in namespaces
    assert "crm" in namespaces


def test_check_catalogs_is_green_on_the_repo() -> None:
    assert check_catalogs(REPO) == []
