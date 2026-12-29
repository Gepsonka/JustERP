"""The module SDK: the one stable backend API JustERP modules build on (issue #347).

Module backends (``modules/<name>/src``) import the engine only through
this package and the public kernel modules (``erp_core.errors``,
``erp_core.permissions``, ``erp_core.data``, ...); they never import the
API app (``erp_api``) or a ``_private`` kernel name, and CI enforces both
(``tools/ci/check_module_imports.py``). The surface follows semantic
versioning through :data:`SDK_VERSION`: a minor release only adds, a
breaking change is a major release with a migration note.

Surface:

- **engine handle** — :class:`EngineHandle` (transaction, registries,
  actor), built per request from :func:`get_engine_registries`;
- **documents** — :func:`read_document`, :func:`list_documents`,
  :func:`create_document`, :func:`patch_document`,
  :func:`submit_document`, :func:`cancel_document`: the single write path,
  so grants, record rules, hooks, validation, audit and outbox apply;
- **permissions and validation** — :func:`ensure_document_right`,
  :func:`validate_document`, :func:`permission_bundle`,
  :func:`ensure_any_grant`, :func:`field_levels`,
  :func:`reject_singleton_resource`;
- **registries** — :class:`EngineRegistries`, :class:`HookRegistry`,
  :class:`ServiceRegistry`, :class:`FeaturesView`;
- **errors** — :mod:`erp_core.errors` as :data:`errors`;
- **table writes** (since 1.1.0) — :class:`Table`, :func:`insert`,
  :func:`insert_many`, :func:`update`, :func:`update_where`, :func:`delete`,
  :func:`delete_where`, :func:`upsert`, :func:`upsert_many`,
  :func:`raw_write`, the value expressions and predicates, and the write
  hooks (:func:`before_write`, :func:`after_write`, :class:`WriteEvent`):
  the single write path for every row a module writes outside the document
  lifecycle (:mod:`erp_core.data.writes`);
- **document rules on module tables** (since 1.2.0) —
  :func:`register_document_rules`: the kernel's draft-only delete and
  version bump on a module table that is no entity; and
  :func:`ensure_catalog_hooks`, which a module path that writes entity
  tables outside an engine transaction awaits first;
- **audit** (since 1.3.0) — :func:`audit_table` audits a module table that
  is not a metadata entity (entity tables are audited already),
  :func:`unaudit_table` takes one off again (tests), and
  :func:`audit_scrub` lets an anonymization rewrite old audit diffs
  (:mod:`erp_core.kernel.audit`);
- **job queue and after-commit messages** (since 1.4.0) —
  :func:`queue_send` enqueues a job message in the caller's transaction
  (:func:`erp_core.queue.send`; :class:`QueueError` for an unknown or
  malformed queue), and :func:`publishing_transaction` is the
  ``connection.transaction()`` whose ``meta_changed`` / ``outbox_events``
  messages go out after it commits (:mod:`erp_core.data.publish`);
- **member addresses** (since 1.5.0) — :func:`member_emails`: the sign-in
  addresses of a tenant's role holders, in one lookup
  (:mod:`erp_core.kernel.directory`). Modules read sign-in data only through
  it, never through :mod:`erp_core.identity`;
- **documents under an approval workflow** (since 1.6.0) —
  ``skip_workflow="reason"`` on :func:`submit_document` and
  :func:`cancel_document`, for documents the system derives itself;
- **what a hook knows of a new document** (since 1.7.0) — ``provided_fields``
  (on an amendment, the copied ones) and ``amended_from`` on
  :class:`HookContext`, which also declares ``features`` and ``services``;
- **whether anything is hidden from the caller** (since 1.8.0) —
  :func:`erp_core.sdk.query.sees_every_row`, for SQL that cannot carry the
  record clause;
- **the hook ``before_transition``** (since 1.9.0) — refuses a workflow step
  with the module's own message (:mod:`erp_core.hooks`);
- **the order of a list as SQL** (since 1.10.0) — ``order_sql`` on
  :class:`SortPlan`, which lets the query use the sort's index;
- **the rows of a new document** (since 1.11.0) — ``new_rows`` on
  :class:`HookContext`, for a ``before_insert`` hook that locks what they
  refer to;
- **queries that rename their table** (since 1.12.0) — ``read_spec(...,
  alias=...)``, whose filters and sorts then use that name, and
  :func:`erp_core.sdk.query.resolve_link_column` for the field of a linked
  document as a column;
- **what a write empties** (since 1.13.0) — ``emptied_fields`` on
  :class:`HookContext`: the fields the client sent as ``null``;
- **files of records** (since 1.14.0) — :mod:`erp_core.sdk.files`: what the
  caller may take away as a file, cells that are safe in a spreadsheet, and
  how an anonymization finds the files;
- **several documents in one request** (since 1.15.0) — the hook
  ``lock_sources`` (:mod:`erp_core.hooks`) and :func:`lock_new_documents`;
- **stored custom values** (since 1.16.0) —
  :func:`erp_core.sdk.query.row_to_document` takes the entity's spec as its
  second argument, because a value that does not fit its field's type is
  ``None``; and :func:`live_custom_fields` tells which stored values and which
  history still belong to a field (a deleted field leaves its values behind);
- **locks for long writes** (since 1.16.0) — :func:`lock_records`: hold records
  before you read what you will write back, in the order in which people save;
- **the page "My files"** (since 1.17.0) — ``ctx.files.provide`` in
  ``Module.register`` with a :class:`erp_core.sdk.files.FileSource`: the
  module's finished files, offered to the people who asked for them;
- **texts for a person** (since 1.17.0) — :mod:`erp_core.sdk.language`: the
  language they read, what their screens call the choices of a field, and a
  refusal in their words;
- **what a write names** (since 1.19.0) — ``sent_fields`` on
  :class:`HookContext`, for a hook that must know whether the caller saw a value;
- **amounts by currency** (since 1.20.0) — :func:`erp_core.sdk.query.amount_currency`
  and :func:`erp_core.sdk.query.places_sql`, for a query that adds amounts up;
- **many documents at once** (since 1.21.0) — :func:`read_documents`;
- **the documents of child rows** (since 1.22.0) — :func:`documents_of`;
- **numbers and dates from a file** (since 1.24.0) — :mod:`erp_core.sdk.written`:
  read as the person says that they are written, or refused, never guessed;
- **definitions in Python** (since 1.25.0) — :mod:`erp_core.definitions`, all that the
  files that describe a module's entities and tables may import (ADR 0015);
- **days and times** (since 1.26.0) — :mod:`erp_core.time_zones`: which day it is
  for the person, and what a time without an offset means;
- **copies of records** (since 1.27.0) — :func:`forget_copies` empties every copy
  of anonymized records (stored answers, events, deliveries, notifications);
  :func:`keeps_copies` declares a module's table that holds copies, and
  :func:`record_name` and :data:`ANY_RECORD` name the records in a row;
- **sending a job** (since 1.30.0) — :func:`enqueue_job`, the one way to have the
  worker call a ``@job`` (:func:`erp_core.queue.enqueue_job`);
- **deleting a document** (since 1.31.0) — :func:`delete_document`;
- **SQL building blocks** for module aggregates — :mod:`erp_core.sdk.query`;
- **HTTP helpers** for module routes — :mod:`erp_core.sdk.http`
  (``field_labels`` since 1.14.0, ``repeat_safe`` for routes that create
  something since 1.18.0).

The API app implements the engine half (:mod:`erp_core.sdk.backend`);
unit tests swap the documents half for the in-memory double in
:mod:`erp_core.testing`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from erp_core import errors
from erp_core.data import (
    NOW,
    AddExcluded,
    Append,
    Cast,
    Coalesce,
    Column,
    Excluded,
    In,
    Increment,
    InRows,
    JsonbMerge,
    Like,
    Lt,
    Ne,
    NotIn,
    NowMinus,
    NowPlus,
    RowChange,
    Table,
    TenantConnection,
    WriteError,
    WriteEvent,
    WriteHook,
    after_write,
    before_write,
    delete,
    delete_where,
    insert,
    insert_many,
    raw_write,
    update,
    update_where,
    upsert,
    upsert_many,
    write_hooks,
)
from erp_core.data.publish import publishing_transaction
from erp_core.db import EngineTransaction
from erp_core.engine import EngineHandle
from erp_core.hooks import HookContext, HookRegistry
from erp_core.kernel.audit import audit_scrub, audit_table, unaudit_table
from erp_core.kernel.catalog_hooks import ensure_catalog_hooks
from erp_core.kernel.directory import member_emails
from erp_core.kernel.document_guards import register_document_rules
from erp_core.kernel.erasures import ANY_RECORD, record_name
from erp_core.kernel.record_copies import forget_copies, keeps_copies
from erp_core.kernel.record_locks import documents_of, lock_records
from erp_core.metadata.custom_fields import live_custom_fields
from erp_core.modules.features import FeaturesView
from erp_core.queue import QueueError, enqueue_job
from erp_core.queue import send as queue_send
from erp_core.registries import EngineRegistries, build_engine_registries, get_engine_registries
from erp_core.sdk.backend import (
    DocumentBackend,
    EngineBackend,
    ReadSpec,
    SortPlan,
    WriteSpec,
    document_backend,
    engine_backend,
)
from erp_core.services import ServiceRegistry

if TYPE_CHECKING:
    from uuid import UUID

    from erp_core.metadata.compiler import CompiledEntity
    from erp_core.permissions import PermissionBundle

__all__ = [
    "ANY_RECORD",
    "NOW",
    "SDK_VERSION",
    "AddExcluded",
    "Append",
    "Cast",
    "Coalesce",
    "Column",
    "DocumentBackend",
    "EngineBackend",
    "EngineHandle",
    "EngineRegistries",
    "EngineTransaction",
    "Excluded",
    "FeaturesView",
    "HookContext",
    "HookRegistry",
    "In",
    "InRows",
    "Increment",
    "JsonbMerge",
    "Like",
    "Lt",
    "Ne",
    "NotIn",
    "NowMinus",
    "NowPlus",
    "QueueError",
    "ReadSpec",
    "RowChange",
    "ServiceRegistry",
    "SortPlan",
    "Table",
    "TenantConnection",
    "WriteError",
    "WriteEvent",
    "WriteHook",
    "WriteSpec",
    "after_write",
    "audit_scrub",
    "audit_table",
    "before_write",
    "build_engine_registries",
    "cancel_document",
    "create_document",
    "delete",
    "delete_document",
    "delete_where",
    "documents_of",
    "enqueue_job",
    "ensure_any_grant",
    "ensure_catalog_hooks",
    "ensure_document_right",
    "errors",
    "field_levels",
    "forget_copies",
    "get_engine_registries",
    "insert",
    "insert_many",
    "keeps_copies",
    "list_documents",
    "live_custom_fields",
    "lock_new_documents",
    "lock_records",
    "member_emails",
    "patch_document",
    "permission_bundle",
    "publishing_transaction",
    "queue_send",
    "raw_write",
    "read_document",
    "read_documents",
    "record_name",
    "register_document_rules",
    "reject_singleton_resource",
    "submit_document",
    "unaudit_table",
    "update",
    "update_where",
    "upsert",
    "upsert_many",
    "validate_document",
    "write_hooks",
]

#: Version of this surface (semver): bump minor to add, major to break.
SDK_VERSION = "1.31.0"


# ---------------------------------------------------------------------------
# Documents (the single write path)
# ---------------------------------------------------------------------------
async def read_document(
    engine: EngineHandle, entity_key: str, document_id: UUID, *, fields: str | None = None
) -> dict[str, Any]:
    """Read one document the caller may see.

    ``NotFound`` when it does not exist, belongs to another tenant or is
    hidden by a record rule; ``fields`` is the comma list of the ``fields``
    query parameter (dot paths allowed).
    """
    return await document_backend().read_document(engine, entity_key, document_id, fields=fields)


def read_documents(
    engine: EngineHandle,
    entity_key: str,
    document_ids: Sequence[UUID],
    *,
    max_rows: int | None = None,
) -> AsyncIterator[list[dict[str, Any]]]:
    """Read many documents the caller may see, in pages.

    Since 1.21.0::

        async for page in read_documents(engine, "sales.SalesOrder", ids):
            for order in page: ...

    Each document is what :func:`read_document` returns, table rows included,
    but a page takes a few queries however many documents it has. A page has up
    to 200 documents and about 20,000 rows, so only that much is in memory. The
    order is that of ``document_ids``; an id given twice is read once, and no
    ids give no page, whatever the caller may read. The first document that
    cannot be read raises what reading it alone would. More table rows than
    ``max_rows`` in all are a ``ValidationError`` with the code
    ``too_many_rows``; they are counted before they are read.
    """
    return document_backend().read_documents(engine, entity_key, document_ids, max_rows=max_rows)


async def list_documents(
    engine: EngineHandle,
    entity_key: str,
    *,
    filters: str | None = None,
    fields: str | None = None,
    order_by: str | None = None,
    limit: int = 20,
    cursor: str | None = None,
) -> dict[str, Any]:
    """One keyset page of visible documents: ``{"items": [...], "next_cursor": ...}``.

    ``filters`` is the JSON filter DSL of the list endpoint; pass the
    returned ``next_cursor`` back to read the next page.
    """
    return await document_backend().list_documents(
        engine,
        entity_key,
        filters=filters,
        fields=fields,
        order_by=order_by,
        limit=limit,
        cursor=cursor,
    )


async def create_document(
    engine: EngineHandle, entity_key: str, values: dict[str, Any]
) -> dict[str, Any]:
    """Create one document through the full write lifecycle; return it as stored."""
    return await document_backend().create_document(engine, entity_key, values)


async def lock_new_documents(
    engine: EngineHandle, entity_key: str, documents: Sequence[Mapping[str, Any]]
) -> None:
    """Take the locks that creating ``documents`` will need, before the first one.

    For a request that creates several documents of one entity: otherwise it
    can deadlock with other requests over the rows they bill or deliver and a
    gap-free number. Call it with the same values as :func:`create_document`.
    A document that cannot be created is refused by its create, not here.
    """
    await document_backend().lock_new_documents(engine, entity_key, documents)


async def patch_document(
    engine: EngineHandle, entity_key: str, document_id: UUID, body: dict[str, Any]
) -> dict[str, Any]:
    """Update one document; ``body["version"]`` must match (``ConflictError`` otherwise)."""
    return await document_backend().patch_document(engine, entity_key, document_id, body)


async def submit_document(
    engine: EngineHandle,
    entity_key: str,
    document_id: UUID,
    body: dict[str, Any],
    *,
    skip_workflow: str | None = None,
) -> dict[str, Any]:
    """Submit a draft document; ``body`` carries ``version``.

    While the entity has an approval workflow this is refused
    (``ValidationError``), because only the workflow's transitions submit.
    ``skip_workflow`` is for documents the system itself derives from one
    that is already approved, such as the stock entry of a receipt. Pass the
    reason as a literal, never user input: it goes into the audit trail
    (action ``workflow_skip``). The caller's ``submit`` right still applies,
    and without a workflow the option does nothing.
    """
    return await document_backend().submit_document(
        engine, entity_key, document_id, body, skip_workflow=skip_workflow
    )


async def cancel_document(
    engine: EngineHandle,
    entity_key: str,
    document_id: UUID,
    body: dict[str, Any],
    *,
    skip_workflow: str | None = None,
) -> dict[str, Any]:
    """Cancel a submitted document; ``body`` carries ``version``.

    Refused while the entity's approval workflow has a transition into a
    cancelled state; ``skip_workflow`` as in :func:`submit_document`.
    """
    return await document_backend().cancel_document(
        engine, entity_key, document_id, body, skip_workflow=skip_workflow
    )


async def delete_document(
    engine: EngineHandle, entity_key: str, document_id: UUID, body: dict[str, Any]
) -> dict[str, Any] | None:
    """Delete a draft for good, or hide a cancelled document; ``body`` carries ``version``.

    Since 1.31.0. Returns ``None`` for a draft and the hidden document
    otherwise. A submitted document is refused (``ValidationError``), and so
    is one that other records link to (``ConflictError``).
    """
    return await document_backend().delete_document(engine, entity_key, document_id, body)


# ---------------------------------------------------------------------------
# Permissions and validation
# ---------------------------------------------------------------------------
async def ensure_document_right(
    engine: EngineHandle, entity_key: str, right: str, document: Mapping[str, Any]
) -> None:
    """Raise ``PermissionDenied`` unless the caller holds ``right`` on ``document``.

    ``document`` is a stored document (as read): owner-only grants
    (``if_owner``) judge its ``owner_id``. A document the caller sees only
    because it was shared needs ``right`` on the share.
    """
    await document_backend().ensure_document_right(engine, entity_key, right, document)


async def validate_document(
    engine: EngineHandle, entity_key: str, values: Mapping[str, Any]
) -> dict[str, Any]:
    """Validate ``values`` as a new document without writing anything.

    Runs type coercion, link checks and the ``before_validate`` /
    ``validate`` hooks; raises ``ValidationError`` (with ``field_errors``)
    on the first failure and returns the coerced values otherwise.
    """
    return await document_backend().validate_document(engine, entity_key, values)


async def permission_bundle(engine: EngineHandle, entity_key: str) -> PermissionBundle:
    """The caller's effective grants on ``entity_key`` (cached per request)."""
    return await engine_backend().permission_bundle(engine, entity_key)


async def ensure_any_grant(
    bundle: PermissionBundle,
    *,
    engine: EngineHandle,
    entity_key: str,
    right: str,
    document_id: UUID | str | None = None,
) -> None:
    """Raise unless one of the caller's roles grants ``right`` on ``entity_key``.

    With ``document_id`` a missing grant reads as ``NotFound`` (never leak
    that a hidden document exists).
    """
    await engine_backend().ensure_any_grant(
        bundle, engine=engine, entity_key=entity_key, right=right, document_id=document_id
    )


def field_levels(compiled: CompiledEntity) -> list[tuple[str, int]]:
    """``(field, permlevel)`` pairs for :func:`erp_core.permissions.writable_fields`."""
    return engine_backend().field_levels(compiled)


async def reject_singleton_resource(engine: EngineHandle, entity_key: str) -> None:
    """Refuse generic document access to a singleton entity (use its settings API)."""
    await engine_backend().reject_singleton_resource(engine, entity_key)
