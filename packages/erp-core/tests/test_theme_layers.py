"""Theme layer merging for per-company themes (issue #109, §8, §17.7).

A company override layers over the tenant override: per-token (per mode
for colors/shadows) merges, identity falls back to the tenant brand, and
the merged override validates as one theme so contrast runs on what the
user actually sees. Pure unit tests, no database.
"""

from __future__ import annotations

from typing import Any

from erp_core.metadata.theme import (
    COMPANY_THEME_PREFIX,
    THEME_TARGET,
    company_id_for_target,
    company_theme_target,
    merge_theme_overrides,
    theme_layer_has_tokens,
    validate_theme_override,
)

_TENANT = {
    "id": "acme",
    "name": "Acme",
    "extends": "justerp",
    "colors": {
        "primary": {"light": "#1d4f91", "dark": "#7fb0f0"},
        "highlight": {"light": "#e9a325", "dark": "#e9ae45"},
    },
    "radius": {"radius-md": "8px"},
}


def test_company_target_round_trip() -> None:
    company_id = "12345678-1234-1234-1234-1234567890ab"
    target = company_theme_target(company_id)
    assert target.startswith(COMPANY_THEME_PREFIX)
    assert target != THEME_TARGET
    assert company_id_for_target(target) == company_id
    assert company_id_for_target(THEME_TARGET) is None
    assert company_id_for_target("theme/company/") is None


def test_merge_skips_none_layers() -> None:
    assert merge_theme_overrides(None, None) is None
    assert merge_theme_overrides(None, dict(_TENANT)) == _TENANT
    assert merge_theme_overrides(dict(_TENANT), None) == _TENANT


def test_merge_tokens_per_token_and_per_mode() -> None:
    company = {
        "colors": {
            "primary": {"dark": "#9cc3f5"},
            "sidebar": "#101010",
        },
        "radius": {"radius-md": "12px"},
    }
    merged = merge_theme_overrides(dict(_TENANT), company)
    assert merged is not None
    # Company dark primary wins; tenant light primary survives the per-mode merge.
    assert merged["colors"]["primary"] == {"light": "#1d4f91", "dark": "#9cc3f5"}
    # Untouched tenant tokens survive; plain company strings apply to both modes.
    assert merged["colors"]["highlight"] == _TENANT["colors"]["highlight"]
    assert merged["colors"]["sidebar"] == "#101010"
    assert merged["radius"] == {"radius-md": "12px"}


def test_merge_identity_falls_back_to_tenant_brand() -> None:
    merged = merge_theme_overrides(dict(_TENANT), {"colors": {"sidebar": "#101010"}})
    assert merged is not None
    assert merged["id"] == "acme"
    assert merged["name"] == "Acme"
    own = merge_theme_overrides(
        dict(_TENANT), {"id": "acme-berlin", "colors": {"sidebar": "#101010"}}
    )
    assert own is not None
    assert own["id"] == "acme-berlin"
    assert own["name"] == "Acme"


def test_merged_layers_validate_as_one_theme() -> None:
    merged = merge_theme_overrides(
        dict(_TENANT), {"colors": {"primary": {"light": "#1d4f91", "dark": "#7fb0f0"}}}
    )
    assert merged is not None
    resolved = validate_theme_override(merged)
    assert resolved.colors["light"]["primary"] == "#1d4f91"
    # The company layer alone is not a theme: only the merged result validates.


def test_layer_token_detection() -> None:
    assert not theme_layer_has_tokens(None)
    assert not theme_layer_has_tokens({})
    assert not theme_layer_has_tokens({"id": "acme", "extends": "justerp"})
    assert theme_layer_has_tokens({"radius": {"radius-md": "8px"}})
    assert theme_layer_has_tokens({"colors": {}, "shadow": {"shadow-sm": "none"}})


def test_merge_never_mutates_inputs() -> None:
    tenant: dict[str, Any] = {
        "colors": {"primary": {"light": "#1d4f91", "dark": "#7fb0f0"}},
    }
    company: dict[str, Any] = {"colors": {"primary": {"dark": "#9cc3f5"}}}
    merge_theme_overrides(tenant, company)
    assert tenant == {"colors": {"primary": {"light": "#1d4f91", "dark": "#7fb0f0"}}}
    assert company == {"colors": {"primary": {"dark": "#9cc3f5"}}}
