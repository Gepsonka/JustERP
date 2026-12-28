"""Shared plumbing for the compliance module (issue #71): identifiers, JSON,
progress channel, link graph, S3 helpers.

One home for the pieces the export service, the anonymizer, the API and
the jobs all reach for, so a fix here (quoting, encoding, cancel checks)
applies to every path. Nothing here knows HTTP: callers pass the engine
handle, the tenant connection and the S3 client in.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import threading
import zipfile
from collections.abc import AsyncIterator, Container, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from importlib import metadata as importlib_metadata
from typing import IO, Any, Final, Protocol
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.custom_entities.applied import applied_entities
from erp_core.custom_entities.names import is_custom
from erp_core.data.connection import TenantConnection
from erp_core.db import CheckedConnection, EngineConnection
from erp_core.sdk import EngineHandle
from erp_core.storage import attachment_key

from erp_compliance import copies, limits
from erp_compliance import tables as compliance_tables

__all__ = [
    "ANONYMIZE_SETTING",
    "REDACTED_TEXT",
    "EngineHandle",
    "HashWriter",
    "JsonValue",
    "LinkTarget",
    "Placeholder",
    "S3Client",
    "cancel_requested",
    "child_row_ids",
    "close_side_pool",
    "column_types",
    "delete_key",
    "deleted_field_values",
    "entities_left_out",
    "export_storage_key",
    "fetch_child_rows",
    "link_targets",
    "paged_list",
    "parse_custom",
    "platform_version",
    "qi",
    "refuse_made_entity",
    "row_to_json",
    "sanitize_segment",
    "side_connection",
    "stream_blob_to_zip",
    "upload_fileobj",
    "write_job",
    "zip_name",
]

#: What a run leaves in a required text (never a hash of the original).
REDACTED_TEXT: Final = "[redacted]"

#: Transaction-local setting the kernel's lifecycle rules honour for the
#: anonymization service, and only for `personal_data` columns
#: (`erp_core.kernel.document_guards`). Neutral on purpose: the kernel
#: never names the module.
ANONYMIZE_SETTING: Final = "app.anonymize_entity"


def refuse_made_entity(entity_key: str) -> None:
    """Say plainly that records of entities made in the app are not covered yet (#564)."""
    if is_custom(entity_key):
        message = f"{entity_key} was made in the app: exports and anonymization do not cover it yet"
        raise errors.ValidationError(
            message, field_errors=[{"field": "entity", "message": message}]
        )


async def entities_left_out(engine: EngineHandle) -> list[str]:
    """The entities made in the app, whose records an export or a run does not reach yet.

    Every one of them, linked to the person or not: a text can name somebody too.
    Rows are part of their documents, but a document of any entity can have them.
    """
    return sorted(await applied_entities(engine.tx.connection, tenant_id=engine.tenant_id))


#: JSON values the export and the placeholders traffic in.
JsonValue = str | int | float | bool | list["JsonValue"] | dict[str, "JsonValue"] | None

#: Placeholder values placeholders may take (dates travel natively to asyncpg).
Placeholder = str | int | float | bool | None | list[Any] | date | datetime | time


class S3Client(Protocol):
    """Structural S3 surface the services use (boto3 or the test double)."""

    def get_object(self, Bucket: str, Key: str, Range: str | None = ...) -> dict[str, Any]:
        """S3 ``get_object`` (boto3 signature)."""

    def put_object(self, Bucket: str, Key: str, Body: Any, ContentType: str = ...) -> Any:
        """S3 ``put_object`` (boto3 signature)."""

    def delete_object(self, Bucket: str, Key: str) -> Any:
        """S3 ``delete_object`` (boto3 signature)."""


@dataclass(frozen=True)
class LinkTarget:
    """One `(entity, field)` pair pointing at the subject (one hop)."""

    entity: str
    field: str


_SEGMENT = re.compile(r"^[A-Za-z0-9_.-]+$")


def qi(identifier: str) -> str:
    """Quote a SQL identifier from metadata (defense in depth)."""
    if not _SEGMENT.match(identifier):
        raise errors.ValidationError(f"Invalid identifier {identifier!r}")
    return '"' + identifier + '"'


def sanitize_segment(value: str) -> str:
    """Make one ZIP path segment safe: no traversal, no separators, non-empty."""
    # Defang hostile content in place (separators become underscores, leading
    # dots are stripped) so a hostile attachment name can neither escape the
    # archive nor fail the whole export; the id prefix keeps names unique.
    cleaned = re.sub(r"[/\\\\]+", "_", value)
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "_", cleaned).lstrip(".")
    return cleaned or "unnamed"


def zip_name(*parts: str) -> str:
    """Join sanitized segments into a ZIP arcname that cannot escape.

    Data-derived segments are defanged into safe names (explicit checks,
    never ``assert``): empty or non-string segments are rejected as
    programmer errors, while hostile content such as directory traversal
    collapses to a harmless basename. A final backstop check rejects
    anything still unsafe, which is unreachable by construction.
    """
    if not parts or any(not isinstance(part, str) or not part.strip() for part in parts):
        raise errors.ValidationError(f"Invalid archive path {list(parts)!r}")
    name = "/".join(sanitize_segment(part) for part in parts)
    if ".." in name.split("/") or name.startswith("/"):
        raise errors.ValidationError(f"Invalid archive path {name!r}")
    return name


def _jsonable_scalar(value: Any) -> JsonValue:
    """Encode one scalar without ever raising (shared by both encoders)."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (date, time, datetime)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"$bytes_base64": base64.b64encode(bytes(value)).decode("ascii")}
    return str(value)


def _jsonable_loose(value: Any) -> JsonValue:
    """Encode array elements and unknown values without ever raising."""
    if isinstance(value, (list, tuple)):
        return [_jsonable_loose(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _jsonable_loose(item) for key, item in value.items()}
    return _jsonable_scalar(value)


def parse_custom(value: Any) -> dict[str, Any]:
    """Decode a ``custom`` JSONB column (str without codec, or mapping)."""
    try:
        parsed = json.loads(value) if isinstance(value, str) else dict(value or {})
    except (json.JSONDecodeError, ValueError, TypeError, AttributeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def deleted_field_values(custom: Mapping[str, Any], live: Container[str]) -> dict[str, Any]:
    """The values of a ``custom`` document that no field of ``live`` holds.

    A deleted custom field leaves its values in the records, where they come
    back with a new field of the same name.
    """
    return {
        name: value
        for name, value in custom.items()
        if name not in live and value is not None and value != ""
    }


def jsonable(value: Any, pgtype: str | None) -> JsonValue:
    """Render one database value losslessly for the NDJSON output.

    Numerics encode as strings (a Decimal never survives a float round
    trip), arrays stay arrays, and ``json``/``jsonb`` columns embed as
    parsed JSON instead of a double-encoded string. Plain text is never
    parsed, even when it looks like JSON. The ``json`` check comes first
    because asyncpg hands ``jsonb`` back as ``str`` without a codec.
    """
    if isinstance(value, str) and pgtype in ("json", "jsonb"):
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            return value
        if isinstance(parsed, (dict, list)):
            return _jsonable_loose(parsed)
        return value
    if isinstance(value, (list, tuple)):
        return [_jsonable_loose(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _jsonable_loose(item) for key, item in value.items()}
    return _jsonable_scalar(value)


async def column_types(connection: EngineConnection, schema: str, table: str) -> dict[str, str]:
    """Column ``format_type`` per name for one table (drives the encoder)."""
    rows = await connection.fetch(
        "SELECT a.attname AS name, format_type(a.atttypid, a.atttypmod) AS type"
        " FROM pg_attribute a"
        " JOIN pg_class c ON c.oid = a.attrelid"
        " JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = $1 AND c.relname = $2"
        " AND a.attnum > 0 AND NOT a.attisdropped",
        schema,
        table,
    )
    return {str(row["name"]): str(row["type"]) for row in rows}


def row_to_json(row: dict[str, Any], types: dict[str, str]) -> bytes:
    """One NDJSON line for a table row (sorted keys: stable hashes).

    ``dict(row)`` is deliberate, not ``for key in row``: iterating an
    asyncpg Record yields its VALUES, so indexing back by key raises
    KeyError (ruff SIM118 suggests the broken form here; do not apply it).
    """
    return (
        json.dumps(
            {key: jsonable(value, types.get(key)) for key, value in row.items()},
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")


def platform_version() -> str:
    """JustERP version for the manifest (the ``erp-core`` package version)."""
    try:
        return importlib_metadata.version("erp-core")
    except importlib_metadata.PackageNotFoundError:
        return "unknown"


def export_storage_key(tenant_id: UUID, job_id: UUID) -> str:
    """Tenant-namespaced S3 key for a finished export ZIP (§20 layout)."""
    return attachment_key(str(tenant_id), "compliance", str(job_id), "export.zip")


class HashWriter:
    """File-like tee: everything written also feeds a SHA-256 digest."""

    def __init__(self, dest: IO[bytes]) -> None:
        self._dest = dest
        self._hash = hashlib.sha256()

    def write(self, data: bytes) -> int:
        """Write through while digesting (returns bytes written)."""
        self._hash.update(data)
        return self._dest.write(data)

    def hexdigest(self) -> str:
        """Hex digest of everything written so far."""
        return self._hash.hexdigest()


#: Side-channel pools keyed by event loop. asyncpg connections bind to
#: the loop that created them and pytest gives every test a fresh loop,
#: so a single process-global pool would serve foreign-loop connections
#: (InterfaceError under concurrency); the per-test close below is the
#: primary lifecycle and the loop key is the backstop for combined runs.
_SIDE_POOLS: dict[int, Any] = {}

#: Guards side-pool installation only, like ``erp_core.db``: never held
#: across an await, so concurrent creation races just close the spare.
_side_pool_lock = threading.Lock()


async def _side_pool() -> Any:
    """Side-channel pool for the running loop, created lazily (see ``limits``)."""
    loop_key = id(asyncio.get_running_loop())
    pool = _SIDE_POOLS.get(loop_key)
    if pool is None:
        from erp_core.db import EngineSettings

        resolved = EngineSettings()
        fresh = await asyncpg.create_pool(
            resolved.database_url.get_secret_value(),
            # min_size 1: asyncpg does not support a zero floor (two
            # racers could share one connection); the pool itself is
            # still created lazily on first side-channel use.
            min_size=1,
            max_size=limits.SIDE_POOL_MAX_SIZE,
            # Same PgBouncer caveat as the engine pool (see erp_core.db).
            statement_cache_size=0,
            connection_class=CheckedConnection,
        )
        with _side_pool_lock:
            pool = _SIDE_POOLS.get(loop_key)
            if pool is None:
                _SIDE_POOLS[loop_key] = fresh
                return fresh
        await fresh.close()
    assert pool is not None
    return pool


async def close_side_pool() -> None:
    """Close the running loop's side-channel pool (tests, shutdown)."""
    loop_key = id(asyncio.get_running_loop())
    with _side_pool_lock:
        pool = _SIDE_POOLS.pop(loop_key, None)
    if pool is not None:
        await pool.close()


@asynccontextmanager
async def side_connection(tenant_id: UUID) -> AsyncIterator[EngineConnection]:
    """Second engine connection for progress writes and cancel checks.

    The request transaction stays invisible to pollers until it commits,
    so progress and the cancel flag live on this autocommitted side
    channel (tenant-scoped like the request: every statement goes through
    the same tenant guard and carries the tenant predicate). The pool is
    the module's own (never the request pool), so a request holding its
    connection while the side channel works cannot deadlock or starve the
    engine pool; acquisition fails fast with a
    503 instead of queueing. Yields a connection inside an explicit
    transaction, scoped to the tenant (a ``TenantConnection``), plus short
    lock/statement timeouts so a lock wait can never hang the request.
    """
    pool = await _side_pool()
    try:
        conn = await pool.acquire(timeout=limits.SIDE_POOL_ACQUIRE_TIMEOUT_S)
    except TimeoutError as exc:
        raise errors.FeatureUnavailable(
            "Compliance side channel is busy; retry shortly.",
            feature="compliance.side_channel",
            reason="side-pool acquire timed out",
        ) from exc
    try:
        async with conn.transaction():
            await conn.execute("SET LOCAL lock_timeout = '10s'")
            await conn.execute("SET LOCAL statement_timeout = '30s'")
            yield TenantConnection(conn, tenant_id)
    finally:
        await pool.release(conn)


async def cancel_requested(tenant_id: UUID, *, job_id: UUID, kind: str) -> bool:
    """Whether the tenant cancelled the job (side channel, committed read)."""
    table = "compliance.export_job" if kind == "export" else "compliance.anonymization_run"
    async with side_connection(tenant_id) as conn:
        row = await conn.fetchrow(
            "SELECT cancel_requested, status FROM " + table + " WHERE id = $1 AND tenant_id = $2",
            job_id,
            tenant_id,
        )
    if row is None:
        return True
    return bool(row["cancel_requested"]) or str(row["status"]) == "cancelled"


async def write_job(tenant_id: UUID, op: str, **kwargs: Any) -> Any:
    """Mutate an export/anonymization row through the side channel.

    Commits immediately, so pollers see progress and the runner can never
    deadlock against its own row lock: the request transaction only ever
    READS these rows. ``op`` names a ``tables`` helper from its
    ``__all__``; anything else is a programming error, never tenant
    input.
    """
    if op not in compliance_tables.__all__:
        raise errors.IntegrationError(f"Unknown compliance job operation {op!r}")
    helper = getattr(compliance_tables, op)
    async with side_connection(tenant_id) as conn:
        return await helper(conn, tenant_id=tenant_id, **kwargs)


async def paged_list(
    engine: EngineHandle,
    entity_key: str,
    *,
    filters: str | None,
    fields: str | None,
    page_size: int = 200,
) -> AsyncIterator[list[dict[str, Any]]]:
    """Yield list-endpoint pages (record rules and field levels apply)."""
    from erp_core.sdk import list_documents

    cursor: str | None = None
    while True:
        page = await list_documents(
            engine,
            entity_key,
            filters=filters,
            fields=fields,
            order_by=None,
            limit=page_size,
            cursor=cursor,
        )
        yield page["items"]
        cursor = page["next_cursor"]
        if cursor is None:
            return


async def fetch_child_rows(
    connection: EngineConnection,
    tenant_id: UUID,
    *,
    schema: str,
    table: str,
    parent_id: UUID,
    parent_field: str,
    include_deleted: bool = False,
) -> list[dict[str, Any]]:
    """Child rows of one parent through the request connection (tenant-scoped)."""
    query = (
        "SELECT * FROM " + qi(schema) + "." + qi(table) + " WHERE tenant_id = $1"
        " AND parent_id = $2 AND parent_field = $3"
        + ("" if include_deleted else " AND deleted_at IS NULL")
        + " ORDER BY idx, id"
    )
    rows = await connection.fetch(query, tenant_id, parent_id, parent_field)
    return [dict(row) for row in rows]


async def child_row_ids(
    connection: EngineConnection,
    tenant_id: UUID,
    *,
    schema: str,
    table: str,
    parent_ids: list[UUID],
    parent_field: str,
) -> dict[UUID, UUID]:
    """The rows of one table of several documents, each with its document; deleted ones too."""
    rows = await connection.fetch(
        "SELECT id, parent_id FROM " + qi(schema) + "." + qi(table) + " WHERE tenant_id = $1"
        " AND parent_id = ANY($2::uuid[]) AND parent_field = $3"
        " ORDER BY parent_id, idx, id",
        tenant_id,
        parent_ids,
        parent_field,
    )
    return {row["id"]: row["parent_id"] for row in rows}


async def link_targets(engine: EngineHandle, entity_key: str) -> list[LinkTarget]:
    """Entities with a link field targeting ``entity_key`` (one hop).

    Read from the COMPILED metadata of the tenant's enabled modules, so
    module-patch-added and tenant custom link fields count, and
    ``dynamic_link`` fields are deliberately excluded: their target is
    only known at runtime and the list endpoint cannot filter on them,
    so following them would be guessing. A compile failure fails closed
    instead of silently dropping links.
    """
    from erp_core.metadata.compiler import get_compiled_entity

    connection = engine.tx.connection
    tenant_id = engine.tenant_id
    rows = await connection.fetch(
        "SELECT e.key FROM meta.entity AS e"
        " WHERE e.is_active"
        " AND (e.module = 'core' OR e.module IN ("
        "   SELECT module FROM meta.tenant_module"
        "   WHERE tenant_id = $1 AND state = 'enabled'))",
        tenant_id,
    )
    targets: list[LinkTarget] = []
    for row in rows:
        key = str(row["key"])
        if key == entity_key:
            continue
        compiled, _ = await get_compiled_entity(engine.tx, tenant_id=tenant_id, entity_key=key)
        for field in compiled.fields:
            if field.type == "link" and field.target == entity_key:
                targets.append(LinkTarget(entity=key, field=field.name))
            # dynamic_link is excluded (see docstring).
    # Copies of the record that a module keeps without a link.
    targets += [
        LinkTarget(entity=entity, field=field)
        for entity, field in await copies.copy_links(engine, entity_key)
    ]
    targets.sort(key=lambda item: (item.entity, item.field))
    return targets


def _is_missing_key(exc: Exception) -> bool:
    """Whether a storage error means "already gone" (safe to forget)."""
    name = type(exc).__name__
    if "NoSuch" in name or "NotFound" in name or "Missing" in name:
        return True
    response = getattr(exc, "response", None)
    code = ""
    if isinstance(response, dict):
        error = response.get("Error", {})
        code = error.get("Code", "") if isinstance(error, dict) else ""
    return code in ("NoSuchKey", "404", "NoSuchBucket")


async def delete_key(s3: S3Client, bucket: str, key: str) -> tuple[bool, str | None]:
    """Delete one object: ``(True, None)`` when gone, ``(False, error)`` otherwise."""
    try:
        await asyncio.to_thread(s3.delete_object, Bucket=bucket, Key=key)
    except Exception as exc:
        if _is_missing_key(exc):
            return True, None
        return False, str(exc)
    return True, None


def _copy_blob_sync(s3: S3Client, bucket: str, key: str, dest: Any) -> str:
    """Stream one blob S3 -> file (blocking: always called in a thread)."""
    response = s3.get_object(Bucket=bucket, Key=key)
    body = response["Body"]
    digest = hashlib.sha256()
    while True:
        chunk = body.read(limits.STREAM_CHUNK_BYTES)
        if not chunk:
            break
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        digest.update(chunk)
        dest.write(chunk)
    return digest.hexdigest()


async def stream_blob_to_zip(
    s3: S3Client, bucket: str, key: str, zf: zipfile.ZipFile, arcname: str
) -> str:
    """Stream one blob into a ZIP entry off the event loop; return its SHA-256."""
    with zf.open(arcname, "w", force_zip64=True) as dest:
        return await asyncio.to_thread(_copy_blob_sync, s3, bucket, key, dest)


async def upload_fileobj(s3: S3Client, bucket: str, key: str, fp: Any, content_type: str) -> None:
    """PUT one file object (blocking boto3 call runs in a thread)."""
    fp.seek(0)
    await asyncio.to_thread(
        s3.put_object, Bucket=bucket, Key=key, Body=fp, ContentType=content_type
    )
