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
- the engine's write rules and errors (same exception classes, ``code`` and
  ``params``): standard columns (``id``, ``tenant_id``, ``name``,
  ``docstatus``, ``owner_id``, ``created_*``, ``modified_*``, ...) in a
  create or patch body are a ``ValidationError`` (``invalid``); a missing
  or non-integer ``version`` is a ``ValidationError``; a stale one a
  ``ConflictError`` (``stale_version`` on patch, ``details.current_version``);
  ``NotFound`` carries ``not_found`` with ``{"entity": ...}``;
- the draft / submitted / cancelled ``docstatus`` steps: a submitted
  document only takes ``allow_on_submit`` fields, a cancelled one nothing;
  submit, cancel and delete bodies use only ``version``, like the engine;
- approval workflows (``InMemoryDocuments(workflows={entity: definition})``,
  the module YAML's shape): a new document starts in the initial state, and
  submit and cancel are refused as the engine refuses them unless the call
  passes ``skip_workflow``, which :attr:`InMemoryDocuments.workflow_skips`
  records in place of the audit trail;
- denied rights (:meth:`InMemoryDocuments.deny`) for permission branches;
- isolation of the store: documents are deep-copied in and out, so a test
  mutating a returned dict never changes what is stored.

What it does not model: metadata (field types, required fields, links),
hooks and controllers, record rules, naming series, audit and outbox. Those
need the real engine, so cover them with the module's ``db`` integration
tests. Anything that touches the database (``tx.connection``,
:mod:`erp_core.sdk.query`) raises :class:`NoDatabaseError`, except table
writes through :mod:`erp_core.data.writes` when the engine was built with
``memory_engine(tables=InMemoryTables())`` (:mod:`erp_core.testing.tables`).
"""

from __future__ import annotations

import copy
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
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
from erp_core.metadata.workflows import (
    cancels_by_transition,
    check_skip_reason,
    find_available_transitions,
    first_state_with,
    normalize_workflow,
    workflow_refusal,
)
from erp_core.permissions import forbidden
from erp_core.registries import EngineRegistries
from erp_core.sdk.backend import DocumentBackend, _documents_override
from erp_core.testing.tables import InMemoryTables, NoDatabaseError

__all__ = ["InMemoryDocuments", "NoDatabaseError", "memory_engine", "override_documents"]

_DRAFT, _SUBMITTED, _CANCELLED = 0, 1, 2

#: Engine-owned columns a create or patch body may never carry (the
#: engine's ``STANDARD_COLUMNS``): they are read-only there too.
STANDARD_COLUMNS: frozenset[str] = frozenset(
    {
        "id",
        "tenant_id",
        "name",
        "docstatus",
        "workflow_state",
        "owner_id",
        "created_at",
        "created_by",
        "modified_at",
        "modified_by",
        "version",
        "custom",
        "deleted_at",
    }
)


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
    tables: InMemoryTables | None = None,
) -> EngineHandle:
    """An :class:`EngineHandle` for unit tests: a tenant, a user, no database.

    With ``tables``, ``engine.tx.connection`` writes through the write layer
    into those in-memory tables (:mod:`erp_core.testing.tables`); any SQL
    still raises :class:`NoDatabaseError`.
    """
    tenant = tenant_id or uuid4()
    connection = cast("EngineConnection", tables if tables is not None else _NoDatabase())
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

    def __init__(
        self,
        *,
        name_prefixes: Mapping[str, str] | None = None,
        allow_on_submit: Mapping[str, set[str] | frozenset[str]] | None = None,
        workflows: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        self._prefixes = dict(name_prefixes or {})
        self._allow_on_submit = {
            key: frozenset(value) for key, value in (allow_on_submit or {}).items()
        }
        self._workflows = {
            key: normalize_workflow(value, source=key) for key, value in (workflows or {}).items()
        }
        #: Each submit or cancel past a workflow: ``(entity, document id, reason)``.
        self.workflow_skips: list[tuple[str, str, str]] = []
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
        """Every stored document of one tenant and entity, in creation order (copies)."""
        return [copy.deepcopy(row) for row in self._table(tenant_id, entity_key).values()]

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
        return _project(self._stored(engine, entity_key, document_id), fields)

    @override
    async def read_documents(
        self,
        engine: EngineHandle,
        entity_key: str,
        document_ids: Sequence[UUID],
        *,
        max_rows: int | None = None,
    ) -> AsyncIterator[list[dict[str, Any]]]:
        page = [
            await self.read_document(engine, entity_key, item)
            for item in dict.fromkeys(document_ids)
        ]
        values = [value for document in page for value in document.values()]
        rows = sum(len(value) for value in values if isinstance(value, list))
        if max_rows is not None and rows > max_rows:
            raise errors.ValidationError(
                f"These {entity_key} documents have more than {max_rows} rows",
                code="too_many_rows",
            )
        if page:
            yield page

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
        page = [_project(row, fields) for row in rows[start : start + limit]]
        more = start + limit < len(rows)
        return {"items": page, "next_cursor": str(start + limit) if more else None}

    @override
    async def create_document(
        self, engine: EngineHandle, entity_key: str, values: dict[str, Any]
    ) -> dict[str, Any]:
        self._check(entity_key, "create")
        _reject_standard_columns(entity_key, values)
        key = (engine.tenant_id, entity_key)
        self._counters[key] = self._counters.get(key, 0) + 1
        prefix = self._prefixes.get(entity_key, entity_key.rpartition(".")[2].upper())
        now = datetime.now(UTC).isoformat()
        actor = str(engine.user_id)
        document = {
            **_jsonable(copy.deepcopy(values)),
            "id": str(uuid4()),
            "tenant_id": str(engine.tenant_id),
            "name": f"{prefix}-{self._counters[key]:05d}",
            "docstatus": _DRAFT,
            "workflow_state": self._state_for(entity_key, _DRAFT),
            "version": 1,
            "owner_id": actor,
            "created_by": actor,
            "modified_by": actor,
            "created_at": now,
            "modified_at": now,
        }
        self._table(engine.tenant_id, entity_key)[document["id"]] = document
        return copy.deepcopy(document)

    @override
    async def lock_new_documents(
        self, engine: EngineHandle, entity_key: str, documents: Sequence[Mapping[str, Any]]
    ) -> None:
        """Nothing to lock in memory."""

    @override
    async def patch_document(
        self, engine: EngineHandle, entity_key: str, document_id: UUID, body: dict[str, Any]
    ) -> dict[str, Any]:
        expected = _require_version(body, f"PATCH {entity_key}", coded=True)
        self._check(entity_key, "write")
        stored = self._stored(engine, entity_key, document_id)
        changes = {key: value for key, value in body.items() if key != "version"}
        if stored["docstatus"] == _CANCELLED:
            raise errors.ValidationError(
                f"{entity_key} {stored['name']} is cancelled and read-only in v0",
                field_errors=[
                    {"field": "docstatus", "message": "cancelled documents cannot be changed"}
                ],
            )
        if stored["docstatus"] == _SUBMITTED:
            frozen = sorted(set(changes) - self._allow_on_submit.get(entity_key, frozenset()))
            if frozen:
                raise errors.ValidationError(
                    f"{entity_key} {stored['name']} is submitted:"
                    f" {len(frozen)} field(s) cannot change after submit",
                    field_errors=[
                        {"field": key, "message": f"field {key!r} is frozen after submit"}
                        for key in frozen
                    ],
                )
        _check_version(entity_key, stored, expected, code="stale_version")
        _reject_standard_columns(entity_key, changes)
        return self._stamp(engine, stored, _jsonable(copy.deepcopy(changes)))

    @override
    async def submit_document(
        self,
        engine: EngineHandle,
        entity_key: str,
        document_id: UUID,
        body: dict[str, Any],
        *,
        skip_workflow: str | None = None,
    ) -> dict[str, Any]:
        check_skip_reason(skip_workflow)
        expected = _require_version(body, f"submit {entity_key}")
        self._check(entity_key, "submit")
        stored = self._stored(engine, entity_key, document_id)
        _check_version(entity_key, stored, expected)
        if stored["docstatus"] != _DRAFT:
            raise errors.ValidationError(
                f"{entity_key} {stored['name']} is already submitted or cancelled",
                field_errors=[{"field": "docstatus", "message": "only drafts can be submitted"}],
            )
        skipped = self._check_workflow(engine, entity_key, stored, _SUBMITTED, skip_workflow)
        return self._move(engine, entity_key, stored, _SUBMITTED, skipped)

    @override
    async def cancel_document(
        self,
        engine: EngineHandle,
        entity_key: str,
        document_id: UUID,
        body: dict[str, Any],
        *,
        skip_workflow: str | None = None,
    ) -> dict[str, Any]:
        check_skip_reason(skip_workflow)
        expected = _require_version(body, f"cancel {entity_key}")
        self._check(entity_key, "cancel")
        stored = self._stored(engine, entity_key, document_id)
        _check_version(entity_key, stored, expected)
        skipped = self._check_workflow(engine, entity_key, stored, _CANCELLED, skip_workflow)
        if stored["docstatus"] != _SUBMITTED:
            raise errors.ValidationError(
                f"{entity_key} {stored['name']} is not submitted",
                field_errors=[
                    {"field": "docstatus", "message": "only submitted documents can be cancelled"}
                ],
            )
        return self._move(engine, entity_key, stored, _CANCELLED, skipped)

    @override
    async def delete_document(
        self, engine: EngineHandle, entity_key: str, document_id: UUID, body: dict[str, Any]
    ) -> dict[str, Any] | None:
        expected = _require_version(body, f"delete {entity_key}")
        self._check(entity_key, "delete")
        stored = self._stored(engine, entity_key, document_id)
        _check_version(entity_key, stored, expected)
        if stored["docstatus"] == _SUBMITTED:
            raise errors.ValidationError(
                f"{entity_key} {stored['name']} is submitted: cancel it before deleting",
                field_errors=[
                    {"field": "docstatus", "message": "submitted documents cannot be deleted"}
                ],
            )
        del self._table(engine.tenant_id, entity_key)[str(document_id)]
        if stored["docstatus"] == _DRAFT:
            return None
        return self._stamp(engine, stored, {"deleted_at": datetime.now(UTC).isoformat()})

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
        _reject_standard_columns(entity_key, values)
        return copy.deepcopy(dict(values))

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
            raise errors.NotFound(
                f"Unknown {entity_key} document {document_id}",
                code="not_found",
                params={"entity": entity_key},
            )
        return stored

    def _state_for(self, entity_key: str, docstatus: int) -> str | None:
        workflow = self._workflows.get(entity_key)
        return first_state_with(workflow, docstatus) if workflow else None

    def _check_workflow(
        self,
        engine: EngineHandle,
        entity_key: str,
        stored: dict[str, Any],
        docstatus: int,
        reason: str | None,
    ) -> str | None:
        """Refuse the plain action a workflow replaces; return the reason to record."""
        workflow = self._workflows.get(entity_key)
        if not workflow or (docstatus == _CANCELLED and not cancels_by_transition(workflow)):
            return None
        if reason is not None:
            return reason
        available: list[dict[str, Any]] = []
        if (entity_key, "write") not in self._denied:
            user = {"id": str(engine.user_id), "roles": list(engine.roles)}
            available = find_available_transitions(
                workflow, doc=stored, roles=engine.roles, user=user
            )
        raise workflow_refusal(
            workflow, entity_key=entity_key, name=stored["name"], available=available
        )

    def _move(
        self,
        engine: EngineHandle,
        entity_key: str,
        stored: dict[str, Any],
        docstatus: int,
        skipped: str | None,
    ) -> dict[str, Any]:
        if skipped is not None:
            self.workflow_skips.append((entity_key, stored["id"], skipped))
        state = self._state_for(entity_key, docstatus)
        return self._stamp(engine, stored, {"docstatus": docstatus, "workflow_state": state})

    def _stamp(
        self, engine: EngineHandle, stored: dict[str, Any], changes: Mapping[str, Any]
    ) -> dict[str, Any]:
        stored.update(changes)
        stored["version"] += 1
        stored["modified_by"] = str(engine.user_id)
        stored["modified_at"] = datetime.now(UTC).isoformat()
        return copy.deepcopy(stored)


def _project(document: Mapping[str, Any], fields: str | None) -> dict[str, Any]:
    """A deep copy of ``document``, limited to ``fields`` (plus ``id``/``name``)."""
    if fields is None:
        return copy.deepcopy(dict(document))
    keep = {name.strip() for name in fields.split(",") if name.strip()} | {"id", "name"}
    return copy.deepcopy({key: value for key, value in document.items() if key in keep})


def _reject_standard_columns(entity_key: str, values: Mapping[str, Any]) -> None:
    """The engine's read-only check: standard columns never come from a body."""
    # A patch strips its ``version`` lock before this check, like the engine.
    denied = sorted(key for key in values if key in STANDARD_COLUMNS)
    if denied:
        raise errors.ValidationError(
            f"Invalid {entity_key} document: {len(denied)} field problem(s)",
            field_errors=[
                {"field": key, "code": "invalid", "message": f"field {key!r} is read-only"}
                for key in denied
            ],
            code="invalid",
            params={"entity": entity_key},
        )


def _require_version(body: Mapping[str, Any], action: str, *, coded: bool = False) -> int:
    """The optimistic-lock ``version`` a patch or lifecycle body must carry."""
    if "version" not in body:
        raise errors.ValidationError(
            f"{action} requires the current 'version'",
            field_errors=[
                {"field": "version", "message": "this field is required"}
                | ({"code": "required"} if coded else {})
            ],
            code="required" if coded else None,
        )
    expected = body["version"]
    if isinstance(expected, bool) or not isinstance(expected, int):
        raise errors.ValidationError(
            f"{action} needs an integer 'version'",
            field_errors=[
                {"field": "version", "message": "must be an integer"}
                | ({"code": "invalid"} if coded else {})
            ],
            code="invalid" if coded else None,
        )
    return expected


def _check_version(
    entity_key: str, stored: Mapping[str, Any], expected: int, *, code: str | None = None
) -> None:
    """``ConflictError`` with ``details.current_version`` on a stale ``version``."""
    if stored["version"] != expected:
        conflict = errors.ConflictError(
            f"{entity_key} {stored['name']} was modified concurrently"
            f" (current version: {stored['version']})",
            code=code,
        )
        conflict.details["current_version"] = stored["version"]
        raise conflict
