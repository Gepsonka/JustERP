"""The page "My files": finished files of the caller, whatever module made them.

``GET /api/v1/my-files`` puts the sources of the tenant's modules together
(:class:`erp_core.finished_files.FileSource`), the newest first. The kernel
knows none of them: a module that is switched off, or closed to the person by
their module profile, is left out, and one whose list fails takes nothing
away from the others. Downloads and "make it again" go to the module, which
checks the person's rights as on every other way to the file.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
from datetime import datetime
from typing import Annotated, Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.engine import EngineHandle
from erp_core.error_text import error_traceback
from erp_core.finished_files import FileLink, FilePosition, FileSource, FileState, FinishedFile
from erp_core.i18n.metadata_labels import label_catalogs, label_path_for_entity, resolve_label
from erp_core.registries import EngineRegistries, get_engine_registries
from fastapi import Depends, Query
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRouter
from pydantic import AwareDatetime, BaseModel

from erp_api.i18n import CallerLanguage, fetch_string_overrides
from erp_api.ratelimit import require_rate_limit
from erp_api.tenant_scope import enabled_modules

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/my-files", tags=["my files"], dependencies=[Depends(require_rate_limit)]
)

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]

_PAGE: Final = 30
#: So long the page waits for the list of one module.
_PATIENCE_SECONDS: Final = 5.0


class MyFile(BaseModel):
    """One file; ``module`` and ``id`` name it in the other routes."""

    module: str
    id: UUID
    made_at: AwareDatetime
    kind: str
    state: FileState
    #: The record type it shows, and what the caller's screens call it.
    entity_key: str | None = None
    record_type: str | None = None
    #: The one record it shows, if the caller may read it.
    document_id: UUID | None = None
    name: str | None = None
    format: str | None = None
    available_until: AwareDatetime | None = None
    problem: str | None = None
    #: What to know about a finished file, for example that it was cut off.
    note: str | None = None
    repeatable: bool = False


class MyFiles(BaseModel):
    """One page of the list, the newest first."""

    items: list[MyFile]
    next_cursor: str | None = None
    #: The files of a module could not be read, so some may be missing.
    incomplete: bool = False


class FileUrl(BaseModel):
    """Where the browser fetches a stored file; the link works for a few minutes."""

    url: str


async def _handle(
    ctx: CurrentContext, tx: TransactionContext, registries: RegistriesContext
) -> EngineHandle:
    return EngineHandle(
        tx=tx,
        registries=registries,
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        roles=tuple(ctx.roles),
    )


Engine = Annotated[EngineHandle, Depends(_handle)]


async def _sources(engine: EngineHandle) -> dict[str, FileSource]:
    """The sources of the modules that are switched on and open to the caller."""
    enabled = await enabled_modules(engine.tx, engine.tenant_id)
    blocked = await engine.permissions.for_blocked_modules(
        engine.tx.connection, tenant_id=engine.tenant_id, user_id=engine.user_id
    )
    return {
        module: source
        for module, source in engine.registries.files.items()
        if module in enabled and module not in blocked
    }


async def _source(engine: EngineHandle, module: str) -> FileSource:
    source = (await _sources(engine)).get(module)
    if source is None:
        raise errors.NotFound("Unknown file")
    return source


@router.get(
    "",
    response_model=MyFiles,
    summary="My finished files",
    operation_id="list_my_files",
)
async def list_my_files(
    engine: Engine,
    language: CallerLanguage,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = _PAGE,
) -> MyFiles:
    """The caller's own list exports, report files and prints, the newest first.

    ``next_cursor`` continues the list with older ones.
    """
    before = _position(cursor) if cursor else None
    found: list[MyFile] = []
    incomplete = False
    for module, source in (await _sources(engine)).items():
        try:
            found += await _recent(
                engine, module, source, language=language, before=before, limit=limit + 1
            )
        except Exception as exc:  # noqa: BLE001 - whatever it is, the others are listed
            incomplete = True
            # Not logger.exception: a database error quotes the row in its text.
            logger.error(  # noqa: TRY400
                "the files of module %s could not be listed\n%s", module, error_traceback(exc)
            )
    found.sort(key=lambda file: (file.made_at, file.id), reverse=True)
    page = found[:limit]
    types = await _type_names(
        engine, {file.entity_key for file in page if file.entity_key}, language
    )
    for file in page:
        file.record_type = types.get(file.entity_key, file.entity_key) if file.entity_key else None
    return MyFiles(
        items=page,
        next_cursor=_cursor(page[-1]) if len(found) > limit else None,
        incomplete=incomplete,
    )


async def _recent(
    engine: EngineHandle,
    module: str,
    source: FileSource,
    *,
    language: str,
    before: FilePosition | None,
    limit: int,
) -> list[MyFile]:
    """The answer of one module, checked; it raises what the module raised or got wrong."""
    # Rolled back in any case: neither a database error of the module nor a
    # setting it changed (a statement timeout) must reach the others.
    savepoint = engine.tx.connection.transaction()
    await savepoint.start()
    try:
        async with asyncio.timeout(_PATIENCE_SECONDS):
            files = await source.recent(engine, language=language, before=before, limit=limit)
    finally:
        await savepoint.rollback()
    return [_checked(module, file) for file in files]


@router.get(
    "/{module}/{file_id}/download",
    response_model=FileUrl,
    responses={
        200: {
            "description": "A link to the file, or the file itself with a Content-Disposition",
            "content": {"application/octet-stream": {}},
        },
        404: {"description": "Not theirs, not there any more, or rights lost since"},
    },
    summary="Download one of my files",
    operation_id="download_my_file",
)
async def download_my_file(engine: Engine, module: str, file_id: UUID) -> Response:
    """The file, checked like every download of the module that made it."""
    source = await _source(engine, module)
    file = await source.fetch(engine, file_id)
    if isinstance(file, FileLink):
        return JSONResponse(content={"url": file.url})
    return Response(
        content=file.data,
        media_type=file.media_type,
        headers={"Content-Disposition": f'attachment; filename="{_header_name(file.name)}"'},
    )


@router.post(
    "/{module}/{file_id}/repeat",
    status_code=204,
    responses={
        403: {"description": "The caller may not export this any more"},
        404: {"description": "Not theirs, or not there any more"},
        409: {"description": "Personal data is being anonymized; try again"},
    },
    summary="Make one of my files again",
    operation_id="repeat_my_file",
)
async def repeat_my_file(
    engine: Engine, language: CallerLanguage, module: str, file_id: UUID
) -> Response:
    """Make the file anew, from the records and with the rights of now."""
    source = await _source(engine, module)
    await source.repeat(engine, file_id, language=language)
    return Response(status_code=204)


def _checked(module: str, file: FinishedFile) -> MyFile:
    return MyFile(
        module=module,
        id=file.id,
        made_at=file.made_at,
        kind=file.kind,
        state=file.state,
        entity_key=file.entity_key,
        document_id=file.document_id,
        name=file.name,
        format=file.format,
        available_until=file.available_until,
        problem=file.problem,
        note=file.note,
        repeatable=file.repeatable,
    )


async def _type_names(engine: EngineHandle, keys: set[str], language: str) -> dict[str, str]:
    """The names of the record types as the caller's screens show them."""
    rows: list[Any] = await engine.tx.connection.fetch(
        "SELECT key, label FROM meta.entity WHERE key = ANY($1::text[])", sorted(keys)
    )
    names: dict[str, str] = {}
    for row in rows:
        key = str(row["key"])
        overrides = await fetch_string_overrides(
            engine.tx.connection, tenant_id=engine.tenant_id, entity_key=key, language=language
        )
        names[key] = resolve_label(
            label_path_for_entity(key),
            str(row["label"]),
            language=language,
            catalogs=label_catalogs(key, language),
            overrides=overrides,
        )
    return names


def _cursor(file: MyFile) -> str:
    text = f"{file.made_at.isoformat(timespec='microseconds')}|{file.id}"
    return base64.urlsafe_b64encode(text.encode()).decode()


def _position(cursor: str) -> FilePosition:
    try:
        made_at, file_id = base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
        # Without a time zone it isn't ours; the column has one.
        return datetime.strptime(made_at, "%Y-%m-%dT%H:%M:%S.%f%z"), UUID(file_id)
    except (binascii.Error, ValueError) as exc:
        raise errors.ValidationError(
            "Invalid cursor: use the next_cursor of the page before",
            field_errors=[{"field": "cursor", "message": "invalid cursor"}],
        ) from exc


def _header_name(name: str) -> str:
    """``name`` without what would end or break the header."""
    return "".join(char if char.isprintable() and char.isascii() else "_" for char in name).replace(
        '"', "_"
    )
