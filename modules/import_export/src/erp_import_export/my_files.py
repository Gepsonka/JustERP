"""List exports on the page "My files" (issue #524)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.i18n import module_translate
from erp_core.sdk import EngineHandle
from erp_core.sdk.files import FileContent, FilePosition, FileState, FinishedFile

from erp_import_export import access, limits, service, tables

__all__ = ["ExportFiles"]


class ExportFiles:
    """The exports of the person who asks. Uploads and error reports stay in their dialog."""

    async def recent(
        self, engine: EngineHandle, *, language: str, before: FilePosition | None, limit: int
    ) -> Sequence[FinishedFile]:
        """The person's exports, the newest first."""
        rows = await tables.recent_exports(
            engine.tx.connection,
            tenant_id=engine.tenant_id,
            requested_by=engine.user_id,
            before=before,
            limit=limit,
        )
        return [_file(row, language) for row in rows]

    async def fetch(self, engine: EngineHandle, file_id: UUID) -> FileContent:
        """The file, checked as in the export dialog."""
        await access.visible_job(engine, file_id, kind="export", own_only=True)
        name, media_type, data = await service.download_result(engine, file_id, kind="export")
        return FileContent(name=name, media_type=media_type, data=data)

    async def repeat(self, engine: EngineHandle, file_id: UUID, *, language: str) -> None:
        """The same columns, filters and order, from the records of now."""
        del language  # An export has the stored values, in no language.
        job = await access.visible_job(engine, file_id, kind="export", own_only=True)
        params: Mapping[str, Any] = job["params"]
        if not params:  # Emptied when it expired.
            raise errors.NotFound(f"Unknown export {file_id}")
        await service.start_export(
            engine,
            str(job["entity_key"]),
            columns=params.get("columns"),
            filters=params.get("filters"),
            order_by=params.get("order_by"),
            file_format=str(params.get("format", "csv")),
            limit=int(params.get("limit", limits.EXPORT_DEFAULT_ROWS)),
        )


def _file(row: Mapping[str, Any], language: str) -> FinishedFile:
    def text(key: str) -> str:
        return module_translate("import_export", key, language=language)

    return FinishedFile(
        id=row["id"],
        made_at=row["created_at"],
        kind=text("import_export.files.export"),
        state=_state(row),
        entity_key=row["entity_key"],
        format=row["format"],
        available_until=row["expires_at"],
        note=text("import_export.export.truncated") if row["truncated"] else None,
        repeatable=row["format"] is not None,
    )


def _state(row: Mapping[str, Any]) -> FileState:
    if row["status"] == "failed":
        return "failed"
    if row["status"] == "expired" or row["expires_at"] <= datetime.now(UTC):
        return "expired"
    return "ready" if row["status"] == "done" else "waiting"
