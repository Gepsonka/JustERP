"""Unit tests for the singleton settings snapshots (issue #37).

Pure tests: the snapshot model derives from the compiled entity the same
way the resource write model does, defaults fill missing documents, and
the per-tenant cache keys on the metadata state.
"""

from __future__ import annotations

from typing import Any

import pydantic
import pytest
from erp_core.metadata.compiler import CompiledEntity, CompiledField
from erp_core.settings import (
    build_settings_model,
    get_settings_model,
    settings_defaults,
    snapshot_from_stored,
)


def _entity() -> CompiledEntity:
    return CompiledEntity(
        key="t37.Settings",
        module="t37",
        table="t37.settings",
        label="Settings",
        metadata_version=1,
        singleton=True,
        fields=[
            CompiledField(
                name="mode",
                type="data",
                label="Mode",
                storage="column",
                module="t37",
                default="auto",
            ),
            CompiledField(name="limit", type="int", label="Limit", storage="column", module="t37"),
            CompiledField(
                name="secret",
                type="data",
                label="Secret",
                storage="column",
                module="t37",
                read_only=True,
            ),
            CompiledField(
                name="lines",
                type="table",
                label="Lines",
                storage="virtual",
                module="t37",
                target="t37.Line",
            ),
        ],
    )


def test_snapshot_model_is_frozen_and_typed() -> None:
    model = build_settings_model(_entity())
    snapshot: Any = model(mode="auto", limit=3)
    assert snapshot.mode == "auto"
    assert snapshot.limit == 3
    assert model.model_config.get("frozen") is True
    assert model.model_config.get("extra") == "forbid"
    assert set(model.model_fields) == {"mode", "limit"}


def test_snapshot_defaults_fill_missing_document() -> None:
    entity = _entity()
    model = build_settings_model(entity)
    snapshot: Any = snapshot_from_stored(model, entity, {})
    assert snapshot.mode == "auto"
    assert snapshot.limit is None


def test_snapshot_overlays_stored_row_and_ignores_unknown_keys() -> None:
    entity = _entity()
    model = build_settings_model(entity)
    snapshot: Any = snapshot_from_stored(
        model, entity, {"mode": "manual", "limit": 9, "retired_column": "x"}
    )
    assert snapshot.mode == "manual"
    assert snapshot.limit == 9


def test_settings_defaults_cover_snapshot_fields_only() -> None:
    assert settings_defaults(_entity()) == {"mode": "auto", "limit": None}


def test_settings_model_cache_keys_on_etag() -> None:
    entity = _entity()
    first = get_settings_model("tenant-a", "t37.Settings", entity, "v1")
    assert get_settings_model("tenant-a", "t37.Settings", entity, "v1") is first
    assert get_settings_model("tenant-a", "t37.Settings", entity, "v2") is not first
    assert get_settings_model("tenant-b", "t37.Settings", entity, "v1") is not first


def test_snapshot_rejects_unknown_fields() -> None:
    model = build_settings_model(_entity())
    with pytest.raises(pydantic.ValidationError):
        model(mode="auto", limit=1, bogus=2)
