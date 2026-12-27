"""What a run executes: a query report, or a builder definition on a record type."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.sdk import EngineHandle, read_document

from erp_reporting import query_reports

__all__ = [
    "REPORT",
    "ReportSource",
    "check_allowed_roles",
    "open_saved_report",
    "resolve_source",
]

REPORT = "reporting.Report"


@dataclass(frozen=True, slots=True)
class ReportSource:
    """``query`` when set, else ``definition`` run on ``entity_key``."""

    entity_key: str
    query: query_reports.QueryReport | None = None
    definition: dict[str, Any] = field(default_factory=dict)


async def open_saved_report(engine: EngineHandle, report_id: UUID) -> dict[str, Any]:
    """A saved report the caller may open (404 otherwise).

    The generic read enforces the read grant and shares. Which rows the report
    shows is decided when it runs, as the caller.
    """
    saved = await read_document(engine, REPORT, report_id)
    check_allowed_roles(engine, saved)
    return saved


async def resolve_source(
    engine: EngineHandle,
    *,
    report_id: UUID | None = None,
    query_name: str | None = None,
    entity_key: str = "",
    definition: dict[str, Any] | None = None,
) -> ReportSource:
    """Find what the one given target stands for (404 for a report the caller may not see)."""
    if query_name:
        query = query_reports.load_query_report(query_name)
        return ReportSource(query.entity, query=query)
    if definition:
        return ReportSource(_require_entity_key(entity_key), definition=definition)
    if report_id is not None:
        saved = await open_saved_report(engine, report_id)
        if saved.get("kind") == "query":
            query = query_reports.load_query_report(str(saved.get("query_name", "")))
            return ReportSource(query.entity, query=query)
        stored = saved.get("definition") or {}
        if isinstance(stored, str):
            stored = json.loads(stored)
        return ReportSource(
            _require_entity_key(str(saved.get("entity_key", ""))), definition=dict(stored)
        )
    raise errors.ValidationError(
        "A run names exactly one of report_id, query_name or definition",
        field_errors=[{"field": "report_id", "message": "exactly one target is required"}],
    )


def _require_entity_key(entity_key: str) -> str:
    """Ad-hoc definitions always name their entity (400 otherwise)."""
    if not entity_key:
        raise errors.ValidationError(
            "Ad-hoc runs need an 'entity_key'",
            field_errors=[{"field": "entity_key", "message": "entity_key is required"}],
        )
    return entity_key


def check_allowed_roles(engine: Any, saved: dict[str, Any]) -> None:
    """Refuse reports whose ``allowed_roles`` exclude the caller (as 404).

    Query-kind rows never run for everyone: an empty list defaults to
    Tenant Admin only, because field permission levels do not apply to
    query reports and the roles list is the access gate.
    """
    allowed = saved.get("allowed_roles") or []
    if isinstance(allowed, str):
        allowed = json.loads(allowed)
    allowed = [str(role) for role in allowed]
    if not allowed and str(saved.get("kind", "")) == "query":
        allowed = ["Tenant Admin"]
    if allowed and set(engine.roles).isdisjoint(allowed):
        raise errors.NotFound(
            "Unknown report",
            code="not_found",
            params={"report": str(saved.get("id", ""))},
        )
