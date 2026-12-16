"""In-memory double of the module SDK's document operations (issue #347).

Module unit tests run their business logic against :class:`InMemoryDocuments`
instead of Postgres and the API app: install it with
:meth:`InMemoryDocuments.install` and pass an engine from
:func:`memory_engine`::

    docs = InMemoryDocuments(name_prefixes={"crm.Lead": "LEAD"})
    with docs.install():
        engine = memory_engine(tenant_id=TENANT_A)
        lead = await sdk.create_document(engine, "crm.Lead", {"lead_name": "Ada"})

What it models, so tests stay honest about what they prove:

- **tenant scoping** — documents live per tenant; another tenant's id reads
  as ``NotFound``, exactly like the engine's record scope;
- documents as the engine returns them: ``id``, ``name`` (prefix plus a
  per-tenant counter), ``version``, ``docstatus``, ``owner_id``, timestamps,
  values serialized to JSON scalars (UUID, Decimal, dates as strings);
- optimistic locking (``ConflictError`` on a stale ``version``), the
  draft / submitted / cancelled ``docstatus`` steps and read-only
  non-drafts (``ImmutableDocument``);
- denied rights (:meth:`InMemoryDocuments.deny`) for permission branches.

What it does not model: metadata (field types, required fields, links),
hooks and controllers, record rules, naming series, audit and outbox. Those
need the real engine, so cover them with the module's ``db`` integration
tests. Anything that touches the database (``tx.connection``,
:mod:`erp_core.sdk.query`) raises :class:`NoDatabaseError`.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any, cast, override
from uuid import UUID, uuid4

from erp_core import errors
from erp_core.controllers import ControllerRegistry
from erp_core.db import EngineConnection, EngineTransaction
from erp_core.engine import EngineHandle
from erp_core.hooks import HookRegistry
from erp_core.permissions import forbidden
from erp_core.registries import EngineRegistries
from erp_core.sdk.backend import DocumentBackend, _documents_override

__all__ = ["InMemoryDocuments", "NoDatabaseError", "memory_engine", "override_documents"]

_DRAFT, _SUBMITTED, _CANCELLED = 0, 1, 2


@contextmanager
def override_documents(backend: DocumentBackend) -> Iterator[DocumentBackend]:
    """Route :mod:`erp_core.sdk`'s document operations to ``backend`` inside the block.

    Process-wide (not per task), so it is for tests only; overrides nest.
    Module sources never import :mod:`erp_core.testing` (the CI import
    guard refuses it outside ``modules/*/tests``).
    """
    _documents_override.append(backend)
    try:
        yield backend
    finally:
        _documents_override.remove(backend)


class NoDatabaseError(RuntimeError):
    """A unit test on the in-memory double reached for the database."""


class _NoDatabase:
    """Connection stand-in of :func:`memory_engine`: every use is a test bug."""

    def __getattr__(self, name: str) -> Any:
        raise NoDatabaseError(
            f"the in-memory engine has no database (tried connection.{name});"
            " cover this path with a `db` integration test"
        )


def memory_engine(
    *,
    tenant_id: UUID | None = None,
    user_id: UUID | None = None,
    roles: tuple[str, ...] = ("Tenant Admin",),
    registries: EngineRegistries | None = None,
) -> EngineHandle:
    """An :class:`EngineHandle` for unit tests: a tenant, a user, no database."""
    tenant = tenant_id or uuid4()
    connection = cast("EngineConnection", _NoDatabase())
    return EngineHandle(
        tx=EngineTransaction(connection, tenant_id=tenant),
        registries=registries
        or EngineRegistries(controllers=ControllerRegistry(), hooks=HookRegistry()),
        tenant_id=tenant,
        user_id=user_id or uuid4(),
        roles=roles,
    )


def _jsonable(value: Any) -> Any:
    """The engine's document serialization: JSON scalars only."""
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(item) for item in value]
    return value


class InMemoryDocuments(DocumentBackend):
    """A :class:`~erp_core.sdk.backend.DocumentBackend` keeping documents in memory."""

    def __init__(self, *, name_prefixes: Mapping[str, str] | None = None) -> None:
        self._prefixes = dict(name_prefixes or {})
        self._rows: dict[tuple[UUID, str], dict[str, dict[str, Any]]] = {}
        self._counters: dict[tuple[UUID, str], int] = {}
        self._denied: set[tuple[str, str]] = set()

    # -- test controls -------------------------------------------------------------
    @contextmanager
    def install(self) -> Iterator[InMemoryDocuments]:
        """Route :mod:`erp_core.sdk`'s document operations here inside the block."""
        with override_documents(self):
            yield self

    def deny(self, entity_key: str, right: str) -> None:
        """Refuse ``right`` on ``entity_key`` to every caller (``PermissionDenied``)."""
        self._denied.add((entity_key, right))

    def documents(self, tenant_id: UUID, entity_key: str) -> list[dict[str, Any]]:
        """Every stored document of one tenant and entity, in creation order."""
        return [dict(row) for row in self._table(tenant_id, entity_key).values()]

    # -- DocumentBackend -----------------------------------------------------------
    @override
    async def read_document(
        self,
        engine: EngineHandle,
        entity_key: str,
        document_id: UUID,
        *,
        fields: str | None = None,
    ) -> dict[str, Any]:
        self._check(entity_key, "read")
        document = dict(self._stored(engine, entity_key, document_id))
        if fields is None:
            return document
        keep = {name.strip() for name in fields.split(",") if name.strip()} | {"id", "name"}
        return {key: value for key, value in document.items() if key in keep}

    @override
    async def list_documents(
        self,
        engine: EngineHandle,
        entity_key: str,
        *,
        filters: str | None = None,
        fields: str | None = None,
        order_by: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        if filters is not None or order_by is not None:
            raise NotImplementedError(
                "the in-memory double lists in creation order without filters;"
                " cover filtered or sorted lists with a `db` integration test"
            )
        self._check(entity_key, "read")
        rows = list(self._table(engine.tenant_id, entity_key).values())
        start = int(cursor) if cursor else 0
        page = rows[start : start + limit]
        if fields is not None:
            keep = {name.strip() for name in fields.split(",") if name.strip()} | {"id", "name"}
            page = [{key: value for key, value in row.items() if key in keep} for row in page]
        else:
            page = [dict(row) for row in page]
        more = start + limit < len(rows)
        return {"items": page, "next_cursor": str(start + limit) if more else None}

    @override
    async def create_document(
        self, engine: EngineHandle, entity_key: str, values: dict[str, Any]
    ) -> dict[str, Any]:
        self._check(entity_key, "create")
        key = (engine.tenant_id, entity_key)
        self._counters[key] = self._counters.get(key, 0) + 1
        prefix = self._prefixes.get(entity_key, entity_key.rpartition(".")[2].upper())
        now = datetime.now(UTC)
        document = {
            **_jsonable(values),
            "id": str(uuid4()),
            "tenant_id": str(engine.tenant_id),
            "name": values.get("name") or f"{prefix}-{self._counters[key]:05d}",
            "docstatus": _DRAFT,
            "version": 1,
            "owner_id": str(engine.user_id),
            "created_by": str(engine.user_id),
            "modified_by": str(engine.user_id),
            "created_at": now.isoformat(),
            "modified_at": now.isoformat(),
        }
        self._table(engine.tenant_id, entity_key)[document["id"]] = document
        return dict(document)

    @override
    async def patch_document(
        self, engine: EngineHandle, entity_key: str, document_id: UUID, body: dict[str, Any]
    ) -> dict[str, Any]:
        self._check(entity_key, "write")
        stored = self._locked(engine, entity_key, document_id, body)
        if stored["docstatus"] != _DRAFT:
            raise errors.ImmutableDocument(f"{entity_key} {stored['name']} is not a draft")
        changes = {key: value for key, value in body.items() if key != "version"}
        return self._stamp(engine, stored, _jsonable(changes))

    @override
    async def submit_document(
        self, engine: EngineHandle, entity_key: str, document_id: UUID, body: dict[str, Any]
    ) -> dict[str, Any]:
        return await self._transition(
            engine, entity_key, document_id, body, right="submit", source=_DRAFT, target=_SUBMITTED
        )

    @override
    async def cancel_document(
        self, engine: EngineHandle, entity_key: str, document_id: UUID, body: dict[str, Any]
    ) -> dict[str, Any]:
        return await self._transition(
            engine,
            entity_key,
            document_id,
            body,
            right="cancel",
            source=_SUBMITTED,
            target=_CANCELLED,
        )

    @override
    async def ensure_document_right(
        self, engine: EngineHandle, entity_key: str, right: str, document: Mapping[str, Any]
    ) -> None:
        del engine, document  # grants are global in the double, see ``deny``
        self._check(entity_key, right)

    @override
    async def validate_document(
        self, engine: EngineHandle, entity_key: str, values: Mapping[str, Any]
    ) -> dict[str, Any]:
        del engine  # no metadata in the double: values pass as given
        self._check(entity_key, "create")
        return dict(values)

    # -- internals -----------------------------------------------------------------
    def _table(self, tenant_id: UUID, entity_key: str) -> dict[str, dict[str, Any]]:
        return self._rows.setdefault((tenant_id, entity_key), {})

    def _check(self, entity_key: str, right: str) -> None:
        if (entity_key, right) in self._denied:
            raise forbidden(entity_key, right)

    def _stored(self, engine: EngineHandle, entity_key: str, document_id: UUID) -> dict[str, Any]:
        # Keyed by the caller's tenant: another tenant's id is simply absent.
        stored = self._table(engine.tenant_id, entity_key).get(str(document_id))
        if stored is None:
            raise errors.NotFound(f"{entity_key} {document_id} not found")
        return stored

    def _locked(
        self, engine: EngineHandle, entity_key: str, document_id: UUID, body: Mapping[str, Any]
    ) -> dict[str, Any]:
        stored = self._stored(engine, entity_key, document_id)
        if body.get("version") != stored["version"]:
            raise errors.ConflictError(
                f"{entity_key} {stored['name']} was modified (version {stored['version']})"
            )
        return stored

    def _stamp(
        self, engine: EngineHandle, stored: dict[str, Any], changes: Mapping[str, Any]
    ) -> dict[str, Any]:
        stored.update(changes)
        stored["version"] += 1
        stored["modified_by"] = str(engine.user_id)
        stored["modified_at"] = datetime.now(UTC).isoformat()
        return dict(stored)

    async def _transition(
        self,
        engine: EngineHandle,
        entity_key: str,
        document_id: UUID,
        body: dict[str, Any],
        *,
        right: str,
        source: int,
        target: int,
    ) -> dict[str, Any]:
        self._check(entity_key, right)
        stored = self._locked(engine, entity_key, document_id, body)
        if stored["docstatus"] != source:
            raise errors.ValidationError(
                f"{entity_key} {stored['name']} cannot {right} from docstatus {stored['docstatus']}"
            )
        changes = {key: value for key, value in body.items() if key != "version"}
        return self._stamp(engine, stored, {**_jsonable(changes), "docstatus": target})
