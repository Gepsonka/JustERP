"""Theme layer merging for per-company themes (issue #109, §8, §17.7).

A company override layers over the tenant override: per-token (per mode
for colors/shadows) merges, identity falls back to the tenant brand, and
the merged override validates as one theme so contrast runs on what the
user actually sees. Pure unit tests, no database.
"""

from __future__ import annotations

from typing import Any

import pytest
from erp_core.metadata.theme import (
    COMPANY_THEME_PREFIX,
    THEME_TARGET,
    brand_tokens,
    company_id_for_target,
    company_theme_target,
    fetch_brand_asset,
    fetch_theme_layers,
    merge_theme_overrides,
    theme_layer_has_tokens,
    validate_theme_override,
)

_TENANT: dict[str, Any] = {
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


class _FakeConnection:
    """Minimal asyncpg stand-in: theme rows by target, assets by scope."""

    def __init__(
        self,
        layers: dict[str, Any] | None = None,
        assets: dict[tuple[str, str | None], dict[str, Any]] | None = None,
    ) -> None:
        self._layers = layers or {}
        self._assets = assets or {}

    async def fetchrow(self, query: str, *args: Any) -> Any:
        if "meta.customization" in query:
            payload = self._layers.get(args[1])
            return None if payload is None else {"payload": payload}
        kind = args[1]
        scope = args[2] if len(args) > 2 else None
        return self._assets.get((kind, scope))


async def test_brand_tokens_default_to_builtin() -> None:
    tokens = brand_tokens(None, None)
    assert tokens["id"] == "justerp"
    assert tokens["company_id"] is None
    assert tokens["colors"]["primary"] == "#0b6168"


async def test_brand_tokens_merge_company_over_tenant() -> None:
    tokens = brand_tokens(
        {"extends": "justerp", "colors": {"primary": "#1d4f91"}},
        {"colors": {"primary": "#8a2be2"}},
        company_id="company-1",
    )
    assert tokens["colors"]["primary"] == "#8a2be2"
    assert tokens["company_id"] == "company-1"


async def test_brand_tokens_degrade_past_bad_layers() -> None:
    tokens = brand_tokens(
        {"extends": "justerp", "colors": {"primary": "#1d4f91"}},
        {"colors": {"card": "#1d4f91"}},  # kills the primary-on-card pair
    )
    assert tokens["colors"]["primary"] == "#1d4f91"


async def test_fetch_theme_layers_reads_both_scopes() -> None:
    company = "12345678-1234-1234-1234-1234567890ab"
    tenant_layer = {"extends": "justerp"}
    company_layer = {"colors": {"sidebar": "#101010"}}
    connection = _FakeConnection(
        {THEME_TARGET: tenant_layer, company_theme_target(company): company_layer}
    )
    assert await fetch_theme_layers(connection, tenant_id="t") == (tenant_layer, None)
    assert await fetch_theme_layers(connection, tenant_id="t", company_id=company) == (
        tenant_layer,
        company_layer,
    )


async def test_fetch_brand_asset_prefers_company() -> None:
    tenant_asset = {"media_type": "image/png", "data": b"tenant", "updated_at": None}
    company_asset = {"media_type": "image/png", "data": b"company", "updated_at": None}
    connection = _FakeConnection(
        assets={("logo", None): tenant_asset, ("logo", "company-1"): company_asset}
    )
    asset = await fetch_brand_asset(connection, tenant_id="t", kind="logo")
    assert asset is not None
    assert asset["data"] == b"tenant"
    assert asset["company_id"] is None
    asset = await fetch_brand_asset(connection, tenant_id="t", kind="logo", company_id="company-1")
    assert asset is not None
    assert asset["data"] == b"company"
    assert asset["company_id"] == "company-1"
    assert await fetch_brand_asset(connection, tenant_id="t", kind="favicon") is None
    # Exact mode reads one scope only: no silent tenant fallback.
    assert (
        await fetch_brand_asset(
            connection, tenant_id="t", kind="logo", company_id="company-1", exact=True
        )
    ) is not None
    assert (
        await fetch_brand_asset(
            _FakeConnection(assets={("logo", None): tenant_asset}),
            tenant_id="t",
            kind="logo",
            company_id="company-1",
            exact=True,
        )
        is None
    )


class _BrokenConnection:
    """Raises like an aborted Postgres transaction."""

    async def fetchrow(self, *_args: object, **_kwargs: object) -> None:
        raise RuntimeError("connection lost")


async def test_fetch_theme_layers_propagates_infrastructure_errors() -> None:
    """Storage failures must surface, not read as "no theme".

    Swallowing them would let a caller (print render, notification send)
    believe the tenant has no brand while the transaction is already
    aborted.
    """
    with pytest.raises(RuntimeError, match="connection lost"):
        await fetch_theme_layers(_BrokenConnection(), tenant_id="t")


async def test_fetch_brand_asset_propagates_infrastructure_errors() -> None:
    with pytest.raises(RuntimeError, match="connection lost"):
        await fetch_brand_asset(_BrokenConnection(), tenant_id="t", kind="logo")
