"""Prints on the page "My files" (issue #524)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.i18n import module_translate
from erp_core.sdk import EngineHandle, list_documents
from erp_core.sdk.files import FileLink, FilePosition, FileState, FinishedFile
from erp_core.storage import require_stored, s3_settings_from_env

from erp_printing.access import may_still_see
from erp_printing.files import download_url

__all__ = ["PrintFiles"]

_STATES: Final[Mapping[str, FileState]] = {
    "queued": "waiting",
    "rendering": "waiting",
    "done": "ready",
    "failed": "failed",
}

#: The caller's finished single print, batch or list, whichever has the id.
_FILE_SQL: Final = """
SELECT entity_key, ARRAY[document_id] AS document_ids, shown_fields, NULL AS list_columns,
       pdf_key AS file_key
  FROM printing.print_job
 WHERE tenant_id = $1 AND id = $2 AND requested_by = $3 AND status = 'done' AND deleted_at IS NULL
UNION ALL
SELECT entity_key, document_ids, shown_fields,
       CASE WHEN mode = 'list' THEN list_columns END, result_key
  FROM printing.print_batch
 WHERE tenant_id = $1 AND id = $2 AND requested_by = $3 AND status = 'done' AND deleted_at IS NULL
"""

#: The caller's prints of both kinds, the newest first.
_RECENT_SQL: Final = """
(SELECT id, created_at, entity_key, status, error, 'single' AS mode, document_id, 1 AS total
   FROM printing.print_job
  WHERE tenant_id = $1 AND requested_by = $2 AND deleted_at IS NULL
    AND ($3::timestamptz IS NULL OR (created_at, id) < ($3, $4::uuid))
  ORDER BY created_at DESC, id DESC LIMIT $5)
UNION ALL
(SELECT id, created_at, entity_key, status, error, mode, NULL, total
   FROM printing.print_batch
  WHERE tenant_id = $1 AND requested_by = $2 AND deleted_at IS NULL
    AND ($3::timestamptz IS NULL OR (created_at, id) < ($3, $4::uuid))
  ORDER BY created_at DESC, id DESC LIMIT $5)
ORDER BY created_at DESC, id DESC LIMIT $5
"""


class PrintFiles:
    """The prints of the person who asks. Their files stay, so none expires."""

    async def recent(
        self, engine: EngineHandle, *, language: str, before: FilePosition | None, limit: int
    ) -> Sequence[FinishedFile]:
        """The person's prints, the newest first."""
        rows = await engine.tx.connection.fetch(
            _RECENT_SQL, engine.tenant_id, engine.user_id, *(before or (None, None)), limit
        )
        names = await _document_names(engine, rows)
        return [_file(row, names, language) for row in rows]

    async def fetch(self, engine: EngineHandle, file_id: UUID) -> FileLink:
        """A link to the file, while the person may still see what it shows."""
        row = await engine.tx.connection.fetchrow(
            _FILE_SQL, engine.tenant_id, file_id, engine.user_id
        )
        if (
            row is None
            or not row["file_key"]
            or not await may_still_see(
                engine,
                str(row["entity_key"]),
                row["document_ids"],
                json.loads(row["shown_fields"]),
                columns=json.loads(row["list_columns"]) if row["list_columns"] else None,
            )
        ):
            raise errors.NotFound(f"unknown print {file_id}")
        settings = s3_settings_from_env()
        await require_stored(settings, row["file_key"])
        return FileLink(download_url(settings, row["file_key"]))

    async def repeat(self, engine: EngineHandle, file_id: UUID, *, language: str) -> None:
        """Never offered: a document is printed again from its own page."""
        del engine, language
        raise errors.NotFound(f"unknown print {file_id}")


async def _document_names(
    engine: EngineHandle, rows: Sequence[Mapping[str, Any]]
) -> dict[UUID, str]:
    """The names of the documents printed one by one, as far as the person may read them."""
    wanted: dict[str, set[str]] = {}
    for row in rows:
        if row["document_id"] is not None:
            wanted.setdefault(row["entity_key"], set()).add(str(row["document_id"]))
    names: dict[UUID, str] = {}
    for entity_key, ids in wanted.items():
        try:
            found = await list_documents(
                engine,
                entity_key,
                filters=json.dumps({"field": "id", "op": "in", "value": sorted(ids)}),
                fields="id,name",
                limit=200,
            )
        except errors.DomainError:  # No right any more, or the type is gone.
            continue
        names |= {UUID(str(item["id"])): str(item["name"]) for item in found["items"]}
    return names


def _file(row: Mapping[str, Any], names: Mapping[UUID, str], language: str) -> FinishedFile:
    def text(key: str, **args: Any) -> str:
        return module_translate("printing", key, language=language, args=args)

    return FinishedFile(
        id=row["id"],
        made_at=row["created_at"],
        kind=text(f"printing.files.{row['mode']}", count=row["total"]),
        state=_STATES[row["status"]],
        entity_key=row["entity_key"],
        document_id=row["document_id"] if row["document_id"] in names else None,
        name=names.get(row["document_id"]),
        format="zip" if row["mode"] == "zip" else "pdf",
        problem=text(f"printing.jobs.error.{row['error']}") if row["error"] else None,
    )
