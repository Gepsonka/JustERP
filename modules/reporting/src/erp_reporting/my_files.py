"""Report files on the page "My files" (issue #524)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.i18n import module_translate
from erp_core.sdk import EngineHandle, list_documents
from erp_core.sdk.files import FileLink, FilePosition, FileState, FinishedFile

from erp_reporting import query_reports, runs, service
from erp_reporting.failures import failure_text
from erp_reporting.groups import cut_off_text
from erp_reporting.sources import REPORT

__all__ = ["ReportFiles"]

#: The most documents one list query may return.
_PAGE: Final = 200


class ReportFiles:
    """The report files of the person who asks."""

    async def recent(
        self, engine: EngineHandle, *, language: str, before: FilePosition | None, limit: int
    ) -> Sequence[FinishedFile]:
        """The person's report files, the newest first."""
        rows = await engine.tx.connection.fetch(
            "SELECT r.id, r.entity_key, r.status, r.format, r.report_id, r.query_name,"
            " r.created_at, r.expires_at, r.total_rows, r.found_rows, c.failure,"
            " (r.report_id IS NOT NULL OR r.query_name IS NOT NULL"
            " OR c.definition <> '{}') AS has_source"
            " FROM reporting.report_run r LEFT JOIN reporting.run_content c"
            " ON c.tenant_id = r.tenant_id AND c.run_id = r.id"
            " WHERE r.tenant_id = $1 AND r.requested_by = $2"
            " AND ($3::timestamptz IS NULL OR (r.created_at, r.id) < ($3, $4::uuid))"
            " ORDER BY r.created_at DESC, r.id DESC LIMIT $5",
            engine.tenant_id,
            engine.user_id,
            *(before or (None, None)),
            limit,
        )
        titles = await _titles(engine, {row["report_id"] for row in rows if row["report_id"]})
        return [_file(row, titles, language) for row in rows]

    async def fetch(self, engine: EngineHandle, file_id: UUID) -> FileLink:
        """A link to the file, checked as in the report viewer."""
        return FileLink(await runs.download_link(engine, file_id, own_only=True))

    async def repeat(self, engine: EngineHandle, file_id: UUID, *, language: str) -> None:
        """Order the same report again, with the same parameters."""
        row = await runs.visible_run(engine, file_id, own_only=True)
        if row["status"] == "expired":  # Its definition and parameters are gone.
            raise errors.NotFound(f"Unknown report run {file_id}")
        definition = json.loads(row["definition"])
        await service.create_run(
            engine,
            kind=str(row["kind"]),
            format=str(row["format"]),
            report_id=row["report_id"],
            query_name=row["query_name"],
            entity_key=str(row["entity_key"]),
            params=json.loads(row["params"]),
            definition=definition or None,
            language=language,
        )


async def _titles(engine: EngineHandle, ids: set[UUID]) -> dict[str, str]:
    """The titles of saved reports, as far as the person may read them."""
    if not ids:
        return {}
    try:
        found = await list_documents(
            engine,
            REPORT,
            filters=json.dumps({"field": "id", "op": "in", "value": [str(i) for i in ids]}),
            fields="id,title",
            limit=_PAGE,
        )
    except errors.DomainError:
        return {}
    return {str(item["id"]): str(item["title"]) for item in found["items"] if item.get("title")}


def _file(row: Mapping[str, Any], titles: Mapping[str, str], language: str) -> FinishedFile:
    def text(key: str) -> str:
        return module_translate("reporting", key, language=language)

    state = _state(row)
    cut_off = state == "ready" and (row["found_rows"] or 0) > (row["total_rows"] or 0)
    return FinishedFile(
        id=row["id"],
        made_at=row["created_at"],
        kind=text("reporting.files.report"),
        state=state,
        entity_key=row["entity_key"],
        name=titles.get(str(row["report_id"])) or _query_title(row["query_name"]),
        format=row["format"],
        available_until=row["expires_at"],
        problem=failure_text(row["failure"], language) if state == "failed" else None,
        note=cut_off_text(row["total_rows"], row["found_rows"], language) if cut_off else None,
        # What it ran is deleted when it expires, or with the saved report.
        repeatable=row["status"] in ("done", "failed") and bool(row["has_source"]),
    )


def _query_title(key: str | None) -> str | None:
    try:
        return query_reports.load_query_report(key).title if key else None
    except errors.DomainError:  # Its module is gone.
        return None


def _state(row: Mapping[str, Any]) -> FileState:
    if row["status"] == "failed":
        return "failed"
    if row["status"] == "expired" or service.run_expired(dict(row)):
        return "expired"
    return "ready" if row["status"] == "done" else "waiting"
