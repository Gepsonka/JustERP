"""Worker feature and service access (``ARCHITECTURE.md`` §9.12).

``HandlerContext.features`` degrades for a disabled provider without
touching the database beyond the enablement read; ``services.optional``
never raises. The stub connection keeps this suite hermetic: no rows,
no pool, nothing to clean up.
"""

from __future__ import annotations

import os
from typing import Any
from uuid import uuid4

import pytest
from erp_core.modules.features import (
    FeatureRegistry,
    FeatureSkipped,
    get_feature_registry,
    set_feature_registry,
)
from erp_worker.runner import HandlerContext

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db


class _StubConnection:
    """Minimal asyncpg stand-in: only the enablement read is implemented."""

    def __init__(self, enabled: set[str]) -> None:
        self._enabled = enabled

    async def fetch(self, _query: str, _tenant_id: object) -> list[dict[str, Any]]:
        return [{"module": name} for name in sorted(self._enabled)]


@pytest.fixture(autouse=True)
def _fresh_feature_registry() -> Any:
    previous = get_feature_registry()
    registry = FeatureRegistry()
    registry.provide("post.send", module="courier")
    set_feature_registry(registry)
    yield
    set_feature_registry(previous)


async def test_handler_features_degrade_without_provider() -> None:
    ctx = HandlerContext(
        tenant_id=uuid4(),
        event_id=None,
        connection=_StubConnection(set()),
    )

    assert await ctx.features.available("post.send") is False
    skipped = await ctx.features.call("post.send", "ada", "hi")
    assert isinstance(skipped, FeatureSkipped)
    assert skipped.fallback == "skip"


async def test_handler_features_available_when_enabled() -> None:
    ctx = HandlerContext(
        tenant_id=uuid4(),
        event_id=None,
        connection=_StubConnection({"courier"}),
    )

    assert await ctx.features.available("post.send") is True
    assert ctx.services.optional("courier.rates") is None
