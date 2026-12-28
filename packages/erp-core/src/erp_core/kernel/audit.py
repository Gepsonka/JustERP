"""The audit trail as kernel write hooks (issue #357, ``ARCHITECTURE.md`` §19).

Every write to an audited table leaves one ``audit.change_log`` row per
changed row, in the writer's transaction: a kernel after-write hook
(``module=None``) on each audited table, so it holds on every path that
writes through :mod:`erp_core.data.writes` (typed writes, bulk writes,
child rows, :func:`~erp_core.data.raw_write`). It replaces the
``audit.log_change`` trigger and keeps its row shape:

- ``action`` is ``insert``, ``update`` or ``delete`` (an upsert logs an
  ``insert`` or an ``update`` per row, as the row trigger did);
- ``diff`` is the whole row for an insert or a delete, and for an update
  ``{column: {"old": ..., "new": ...}}`` over the columns whose value
  changed, ignoring the bookkeeping columns ``modified_at``, ``modified_by``
  and ``version``; an update that changed nothing else logs nothing. Values
  are rendered as ``to_jsonb`` renders them (``json``/``jsonb`` columns
  nested, numbers exact, timestamps in ISO form, ``bytea`` as hex text);
- ``tenant_id`` and ``document_id`` come from the row (``document_id`` is
  ``NULL`` for a row without a single ``id``); rows that carry no tenant
  (global catalogue rows) are not audited;
- ``actor`` is the user of the transaction (:func:`audit_actor`, set by
  :func:`erp_core.db.engine_transaction_for` and its job twin) and
  ``request_id`` the API request (:func:`audit_request`, set by the API's
  request-id middleware). Both are Python context, never SQL session state.

One ``INSERT`` writes the audit rows of a whole statement batch, so a bulk
write stays set-based.

**Which tables, and where they are registered.** This is the one list of
entry points:

- the kernel tables of :data:`KERNEL_AUDITED_TABLES`: :func:`register_kernel_audit`,
  on import (:mod:`erp_core.tables` imports this module) and at API and
  worker startup;
- every entity table of the metadata catalogue (``meta.entity``) and the
  cascading foreign keys: the ``audit`` catalog loader
  (:mod:`erp_core.kernel.audit_catalog`), run by the shared
  :func:`~erp_core.kernel.catalog_hooks.ensure_catalog_hooks` on every path
  that writes entity tables (API and worker startup, engine transactions,
  module enablement and upgrade, the CLI, the config apply) and again after
  a metadata change (``meta_changed``, a module sync or migration);
- entity tables as metadata sync and the compiler meet them
  (:func:`audit_table`), so a module installed at runtime is audited at once;
- module tables that are not entities: :func:`audit_table` at the module's
  import (the printing module's history tables).

**Append-only.** A kernel before-write hook on ``audit.change_log`` refuses
deletes and every update except an anonymization scrub
(:func:`audit_scrub`), which may rewrite ``diff`` and nothing else; it
replaces the ``audit.reject_unsafe_change_log_update`` trigger with the
same messages. Inserting stamps the request id on rows written without
one. Partition maintenance is DDL, not a row write (see
``erp_worker.maintenance``).

**Foreign-key cascades** run past the write layer; the parents' delete
hooks audit them (:mod:`erp_core.kernel.audit_catalog`). The row shape and
the ``to_jsonb`` rendering live in :mod:`erp_core.kernel.audit_render`.

Writes that bypass the write layer otherwise (``COPY``, SQL run outside
the engine) are not audited.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.data import RowChange, Table, WriteEvent, insert_many, write_hooks
from erp_core.kernel.audit_render import audit_row, json_columns
from erp_core.kernel.schema.records import COPY_COLUMNS, RECORD_TABLE, ROW_TABLE
from erp_core.tables import CHANGE_LOG

__all__ = [
    "AUDIT_TABLE",
    "KERNEL_AUDITED_TABLES",
    "audit_actor",
    "audit_request",
    "audit_scrub",
    "audit_table",
    "audited_tables",
    "current_actor",
    "current_request_id",
    "log_changes",
    "on_new_audited_table",
    "redaction_of",
    "register_kernel_audit",
    "unaudit_table",
]

#: The audit trail itself (§19); never audited, append-only.
AUDIT_TABLE: Final = "audit.change_log"

#: What the tables of the entities made in the app have besides a record's own columns.
_SHARED_COLUMNS: Final = frozenset(
    {"entity_id", *(column for columns in COPY_COLUMNS.values() for column in columns)}
)

#: Kernel tables audited outside the entity catalogue, or with keys that their
#: diffs leave out (``core.tenant_asset`` stores up to 256 KiB of bytes; the
#: hash of a secret is nobody's business).
#: ``meta.permission`` and ``meta.record_rule`` hold global rows too: only
#: their tenant rows are audited. A definition is kept whole in its own table, and
#: the copies of a record's values (ADR 0016) say nothing that ``custom`` does not.
KERNEL_AUDITED_TABLES: Final[Mapping[str, frozenset[str]]] = {
    "core.role": frozenset(),
    "core.user_role": frozenset(),
    "core.user_permission": frozenset(),
    "core.role_profile": frozenset(),
    "core.role_profile_role": frozenset(),
    "core.user_role_profile": frozenset(),
    "core.module_profile": frozenset(),
    "core.user_module_profile": frozenset(),
    "core.doc_share": frozenset(),
    "core.tenant_member": frozenset(),
    "core.invitation": frozenset(),
    "core.tenant_asset": frozenset({"data"}),
    "core.service_account": frozenset({"version"}),
    # The hash never reaches the trail, and using a secret is no change to it.
    "core.service_account_secret": frozenset({"secret_hash", "last_used_at"}),
    # Saved filters look for people: a copy here would outlive their anonymization.
    "core.user_view_settings": frozenset({"settings"}),
    "meta.customization": frozenset(),
    "meta.deleted_custom_field": frozenset(),
    "meta.permission": frozenset(),
    "meta.record_rule": frozenset(),
    "meta.custom_entity": frozenset({"draft", "draft_permissions"}),
    "meta.custom_entity_version": frozenset({"definition"}),
    RECORD_TABLE: _SHARED_COLUMNS,
    ROW_TABLE: _SHARED_COLUMNS,
}

# ---------------------------------------------------------------------------
# Who and which request: Python context, never SQL session state
# ---------------------------------------------------------------------------
_actor: ContextVar[UUID | None] = ContextVar("erp_audit_actor", default=None)
_request_id: ContextVar[str | None] = ContextVar("erp_audit_request_id", default=None)
_scrubbing: ContextVar[bool] = ContextVar("erp_audit_scrubbing", default=False)


def current_actor() -> UUID | None:
    """The user audit rows written now are attributed to (``None``: no user)."""
    return _actor.get()


def current_request_id() -> str | None:
    """The API request audit rows written now belong to (``None`` outside one)."""
    return _request_id.get()


def _actor_id(actor: UUID | str | None) -> UUID | None:
    if actor is None or actor == "":
        return None
    try:
        return actor if isinstance(actor, UUID) else UUID(str(actor))
    except ValueError:
        return None  # not a user id (a service subject): nothing to attribute


@contextmanager
def audit_actor(actor: UUID | str | None) -> Iterator[None]:
    """Attribute the audit rows written inside the block to ``actor``.

    The engine transactions set it for their user (``None`` or a value that
    is not a UUID records no actor, as an unset ``app.user_id`` did).
    """
    token = _actor.set(_actor_id(actor))
    try:
        yield
    finally:
        _reset(_actor, token, default=None)


@contextmanager
def audit_request(request_id: str | None) -> Iterator[None]:
    """Stamp the audit rows written inside the block with ``request_id``."""
    token = _request_id.set(request_id or None)
    try:
        yield
    finally:
        _reset(_request_id, token, default=None)


@contextmanager
def audit_scrub() -> Iterator[None]:
    """Allow rewriting ``audit.change_log.diff`` inside the block.

    Only the anonymization scrub uses it: it replaces superseded personal
    values in old diffs. Everything else about an audit row stays
    immutable, and nothing may delete one.
    """
    token = _scrubbing.set(True)
    try:
        yield
    finally:
        _reset(_scrubbing, token, default=False)


def _reset[T](var: ContextVar[T], token: Any, *, default: T) -> None:
    """Undo a context set; a block left in another context restores the default."""
    try:
        var.reset(token)
    except ValueError:
        var.set(default)


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------
_audited: dict[str, frozenset[str]] = {}
#: Called with each newly audited table (the cascade watcher subscribes).
_new_table_listeners: list[Callable[[str], None]] = []


def on_new_audited_table(listener: Callable[[str], None]) -> None:
    """Call ``listener(table)`` whenever a table starts being audited."""
    if listener not in _new_table_listeners:
        _new_table_listeners.append(listener)


def audit_table(table: str | Table, *, redact: Iterable[str] = ()) -> None:
    """Audit every write to ``table`` (``schema.table``); idempotent.

    ``redact`` names columns left out of the diffs (large or binary
    values); it is fixed by the first registration. A table registered
    again keeps one hook, and asking for another redaction then is refused,
    so no caller can hide columns of a table someone else audits.
    """
    name = table if isinstance(table, str) else table.name
    if name == AUDIT_TABLE:
        raise ValueError("the audit log itself is not audited")
    known = _audited.get(name)
    wanted = frozenset(redact)
    if known is not None:
        if wanted and wanted != known:
            raise ValueError(f"{name} is audited already; its redaction cannot change")
        return
    _audited[name] = wanted
    write_hooks.register(name, _write_audit, when="after")
    for listener in _new_table_listeners:
        listener(name)


def unaudit_table(table: str | Table) -> None:
    """Stop auditing ``table`` (tests and reloads; a no-op when not audited)."""
    name = table if isinstance(table, str) else table.name
    if _audited.pop(name, None) is None:
        return
    for registration in write_hooks.registrations(name, "after"):
        if registration.hook is _write_audit:
            registration.remove()


def audited_tables() -> frozenset[str]:
    """The tables this process audits so far."""
    return frozenset(_audited)


def redaction_of(table: str) -> frozenset[str]:
    """The columns left out of ``table``'s diffs."""
    return _audited.get(table, frozenset())


# ---------------------------------------------------------------------------
# The audit hook
# ---------------------------------------------------------------------------
async def _write_audit(event: WriteEvent) -> None:
    """Write one audit row per changed row of ``event`` (one INSERT per tenant)."""
    entity = event.entity.key if event.entity is not None else None
    await log_changes(event.connection, event.table, event.changes, entity=entity)


async def log_changes(
    connection: Any, table: str, changes: Sequence[RowChange], *, entity: str | None = None
) -> None:
    """Write the audit rows of ``changes`` to ``table``: one INSERT per tenant.

    ``entity`` is what they are called in the log when the table says too little,
    because many entities made in the app share it.
    """
    redact = _audited.get(table, frozenset())
    json_names = await json_columns(connection, table, changes)
    by_tenant: dict[UUID, list[dict[str, Any]]] = {}
    actor = _actor.get()
    for change in changes:
        audit = audit_row(entity or table, change, json_names, redact)
        if audit is None:
            continue
        tenant, row = audit
        row["actor"] = actor
        by_tenant.setdefault(tenant, []).append(row)
    for tenant, rows in by_tenant.items():
        await insert_many(connection, CHANGE_LOG, rows, tenant_id=tenant)


# ---------------------------------------------------------------------------
# The audit log is append-only
# ---------------------------------------------------------------------------
async def _guard_change_log(event: WriteEvent) -> None:
    """Refuse deletes and unsanctioned updates; stamp the request id on inserts."""
    if event.op == "delete":
        raise errors.ImmutableDocument("audit.change_log is append-only")
    rewrites = [change for change in event.changes if change.old is not None]
    if rewrites:
        if not _scrubbing.get():
            raise errors.ImmutableDocument(
                "audit.change_log may only be updated by the anonymization service"
            )
        if event.raw or set(event.assignments) - {"diff"}:
            raise errors.ImmutableDocument("audit.change_log updates may only rewrite the diff")
    request_id = _request_id.get()
    if request_id is not None:
        for change in event.changes:
            if change.old is None and change.new is not None:
                change.new.setdefault("request_id", request_id)


def register_kernel_audit() -> None:
    """Register the kernel audit hooks (idempotent).

    Called by the API and the worker at startup, next to
    :func:`~erp_core.kernel.access_guards.register_kernel_guards`, and when
    this module is imported (:mod:`erp_core.tables` imports it), so scripts
    and tests that write audited tables have them too. Hook order does not
    matter for the guards: a hooked write runs in a savepoint, so a write a
    guard refuses (before or after) leaves no audit row either.
    """
    for name, redact in KERNEL_AUDITED_TABLES.items():
        audit_table(name, redact=redact)
    registered = write_hooks.registrations(AUDIT_TABLE, "before")
    if not any(entry.hook is _guard_change_log for entry in registered):
        write_hooks.register(AUDIT_TABLE, _guard_change_log, when="before")


register_kernel_audit()
