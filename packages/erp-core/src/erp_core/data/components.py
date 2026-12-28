"""Which component may reach which tables: declared here, enforced here (issue #362).

Postgres holds one application role and no per-component grants: the API,
the worker and the CLI all connect with ``DATABASE_URL``. What each part of
the backend may touch is declared in :data:`COMPONENT_ACCESS` and enforced by
the data layer, the way tenant isolation is (issue #343):

- :class:`Component.ENGINE` — the engine: every request transaction and every
  worker job or event-handler transaction (a
  :class:`~erp_core.data.TenantConnection`). Business data, the kernel
  catalogue, the audit log and the outbox; it may *send* to a queue
  (``queue.q_*``) but never reads the archives (``queue.a_*``) or the queue
  registry, and never touches the index registry, the migration ledgers or
  the sign-in service's ``identity`` schema;
- :class:`Component.WORKER` — the worker's own connections (outbox dispatch,
  queue consumption, the scheduler, audit partition and index maintenance).
  The queues, the outbox and the audit log, plus the catalogue rows its
  maintenance reads; **no business data**: handlers reach it through engine
  transactions;
- :class:`Component.PLATFORM` — platform administration on the owner
  connection (module install, tenant provisioning, the platform API);
- :class:`Component.CLI` — the operator CLI (migrations, installs, tenants).

No component reaches ``identity``: that schema belongs to the sign-in
service (the BetterAuth sidecar), which reaches nothing else.

Enforcement:

- at run time, every statement on a :class:`~erp_core.data.TenantConnection`
  (always the engine) and every write through :mod:`erp_core.data.writes`
  is checked against the current component (:func:`acting_as` sets it for
  a block; :func:`current_component` reads it). A refused table raises
  :class:`ComponentAccessError` before anything reaches Postgres;
- in CI, ``tools/ci/check_component_tables.py`` reads every SQL literal and
  :class:`~erp_core.data.Table` declaration in the sources and checks it
  against the component that code belongs to (:data:`COMPONENT_CODE`).
"""

from __future__ import annotations

import enum
import fnmatch
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Final

__all__ = [
    "COMPONENT_ACCESS",
    "COMPONENT_CODE",
    "ENGINE_QUEUES",
    "KERNEL_SCHEMAS",
    "RESERVED_SCHEMAS",
    "Component",
    "ComponentAccess",
    "ComponentAccessError",
    "acting_as",
    "check_component_access",
    "check_queue_operation",
    "component_of",
    "current_component",
    "refused_tables",
]


class Component(enum.StrEnum):
    """A part of the backend with its own declared table access."""

    ENGINE = "engine"
    WORKER = "worker"
    PLATFORM = "platform"
    CLI = "cli"


class ComponentAccessError(PermissionError):
    """A component reached a table its declaration does not list."""


#: The kernel's own schemas. Any other schema (outside :data:`RESERVED_SCHEMAS`
#: and the system catalogues) belongs to a module.
KERNEL_SCHEMAS: Final[frozenset[str]] = frozenset(
    {"core", "meta", "audit", "events", "queue", "migrations"}
)

#: Schemas no Python component may reach: the sign-in service's data.
RESERVED_SCHEMAS: Final[frozenset[str]] = frozenset({"identity"})

#: System catalogues every component may read.
_SYSTEM_SCHEMAS: Final[frozenset[str]] = frozenset(
    {"pg_catalog", "information_schema", "extensions"}
)


@dataclass(frozen=True, slots=True)
class ComponentAccess:
    """The tables one component may reach.

    Args:
        schemas: Kernel schemas whose every table is reachable.
        tables: Further tables (``schema.table`` or an ``fnmatch`` pattern
            such as ``queue.q_*``), reachable even outside ``schemas``.
        denied: Tables (or patterns) refused even inside ``schemas``.
        module_schemas: Whether every module's schema is reachable.
    """

    schemas: frozenset[str]
    tables: frozenset[str] = frozenset()
    denied: frozenset[str] = frozenset()
    module_schemas: bool = False

    def allows(self, key: str) -> bool:
        """Whether ``key`` (``schema.table``, lower case) is reachable."""
        schema, dot, _ = key.partition(".")
        # A bare name is a CTE, a function or a catalogue relation.
        if not dot or schema in _SYSTEM_SCHEMAS or schema.startswith("pg_"):
            return True
        if schema in RESERVED_SCHEMAS or _matches(key, self.denied):
            return False
        if _matches(key, self.tables):
            return True
        if schema in KERNEL_SCHEMAS:
            return schema in self.schemas
        return self.module_schemas


def _matches(key: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatchcase(key, pattern) for pattern in patterns)


#: The index registry and maintenance tables: platform and worker work, never
#: a request's (the engine creates no index at request time, ADR 0006).
_INDEX_TABLES: Final = frozenset(
    {"core.managed_index", "core.custom_field_index_quota", "core.custom_field_index_proposal"}
)

#: The migration ledgers: written by the migration runner and installs only.
_LEDGERS: Final = frozenset({"meta.module_migrations", "migrations.*"})

#: The message tables the engine may send to; it never reads, archives or
#: deletes messages and never creates a queue.
ENGINE_QUEUES: Final = frozenset({"queue.q_default", "queue.q_long", "queue.q_webhooks"})

#: Queue operations by who may run them; ``send`` is open to every component
#: that may reach the queue's table.
_QUEUE_CONSUMERS: Final = frozenset(
    {"read", "holds", "extend", "release", "archive", "delete", "pop"}
)

#: What each component may reach.
COMPONENT_ACCESS: Final[dict[Component, ComponentAccess]] = {
    Component.ENGINE: ComponentAccess(
        schemas=frozenset({"core", "meta", "audit", "events"}),
        # The queues engine code enqueues on (notifications, prints, webhooks): it
        # only sends to them, see :func:`check_queue_operation`.
        tables=frozenset(ENGINE_QUEUES),
        # Platform jobs are platform-global: a tenant session never reads them.
        denied=_INDEX_TABLES | _LEDGERS | {"core.platform_job"},
        module_schemas=True,
    ),
    Component.WORKER: ComponentAccess(
        schemas=frozenset({"events", "queue", "audit"}),
        tables=frozenset(
            {
                # Scheduler fan-out and the orphan sweep: which tenants exist
                # and which modules they enabled.
                "core.tenant",
                "meta.tenant_module",
                # Index maintenance: the registry and what it is checked against.
                *_INDEX_TABLES,
                "meta.entity",
                "meta.field",
                "meta.customization",
                # Clearings that lost their job.
                "meta.deleted_custom_field",
                # Expired answers of repeatable requests, which it deletes.
                "core.idempotency_key",
                # Whether a handler ran beside an anonymization.
                "core.tenant_erasures",
            }
        ),
    ),
    Component.PLATFORM: ComponentAccess(
        schemas=KERNEL_SCHEMAS - {"migrations"}, module_schemas=True
    ),
    Component.CLI: ComponentAccess(schemas=KERNEL_SCHEMAS, module_schemas=True),
}

#: Which source files belong to which component, for the CI guard: the first
#: matching ``fnmatch`` pattern (repository-relative path) wins. Shared code
#: (the kernel, the modules) runs inside engine transactions, so it is held
#: to the engine's declaration unless listed here.
COMPONENT_CODE: Final[tuple[tuple[str, Component], ...]] = (
    # The worker's own connections. Handler modules (attachments, ledger,
    # workflow_sla) run in engine transactions and stay engine code.
    ("apps/worker/src/erp_worker/dispatcher.py", Component.WORKER),
    ("apps/worker/src/erp_worker/scheduler.py", Component.WORKER),
    ("apps/worker/src/erp_worker/runner.py", Component.WORKER),
    ("apps/worker/src/erp_worker/maintenance.py", Component.WORKER),
    ("apps/worker/src/erp_worker/indexes.py", Component.WORKER),
    ("apps/worker/src/erp_worker/realtime_hints.py", Component.WORKER),
    ("apps/worker/src/erp_worker/stored_answers.py", Component.WORKER),
    ("packages/erp-core/src/erp_core/queue.py", Component.WORKER),
    ("packages/erp-core/src/erp_core/metadata/index_builds.py", Component.WORKER),
    ("packages/erp-core/src/erp_core/metadata/indexes.py", Component.WORKER),
    # Platform administration on the owner connection.
    ("apps/api/src/erp_api/platform.py", Component.PLATFORM),
    ("apps/api/src/erp_api/owner_db.py", Component.PLATFORM),
    ("packages/erp-core/src/erp_core/platform/*", Component.PLATFORM),
    ("packages/erp-core/src/erp_core/modules/*", Component.PLATFORM),
    ("packages/erp-core/src/erp_core/metadata/sync.py", Component.PLATFORM),
    ("packages/erp-core/src/erp_core/kernel/sync.py", Component.PLATFORM),
    # The operator CLIs (the kernel's and the modules' plugins).
    ("tools/erp-cli/src/*", Component.CLI),
    ("modules/*/src/*/cli.py", Component.CLI),
    # The developer MCP server: install status for authoring tools.
    ("apps/mcp/src/*", Component.CLI),
    # Everything else that runs SQL is engine code.
    ("apps/*/src/*", Component.ENGINE),
    ("packages/*/src/*", Component.ENGINE),
    ("modules/*/src/*", Component.ENGINE),
)


def component_of(path: str) -> Component | None:
    """The component ``path`` (repository-relative) belongs to, if any."""
    for pattern, component in COMPONENT_CODE:
        if fnmatch.fnmatchcase(path, pattern):
            return component
    return None


_current: ContextVar[Component | None] = ContextVar("erp_component", default=None)


def current_component() -> Component | None:
    """The component the running code acts as (``None``: not declared, unchecked)."""
    return _current.get()


@contextmanager
def acting_as(component: Component) -> Iterator[Component]:
    """Run the block as ``component``: the data layer checks its table access.

    Tasks started inside the block inherit it (context variables).
    """
    token = _current.set(component)
    try:
        yield component
    finally:
        _current.reset(token)


def refused_tables(component: Component, tables: Iterable[str]) -> list[str]:
    """The tables of ``tables`` that ``component`` may not reach, sorted."""
    access = COMPONENT_ACCESS[component]
    return sorted({key for key in tables if not access.allows(key.lower())})


def check_queue_operation(operation: str, component: Component | None) -> None:
    """Raise :class:`ComponentAccessError` when ``component`` may not run a queue operation.

    The engine only sends; consuming a queue (``read``, ``extend``,
    ``release``, ``archive``, ``delete``, ``pop``) is the worker's. Creating a queue is DDL: only
    the platform and the CLI (or undeclared code: migrations, tests) do it.
    """
    if component is None:
        return
    if component is Component.ENGINE and operation in _QUEUE_CONSUMERS:
        raise ComponentAccessError(f"the engine component may not {operation} queue messages")
    if operation == "create" and component in {Component.ENGINE, Component.WORKER}:
        raise ComponentAccessError(f"the {component.value} component may not create queues")


def check_component_access(tables: Iterable[str], component: Component | None = None) -> None:
    """Raise :class:`ComponentAccessError` unless the component may reach every table.

    ``component`` defaults to :func:`current_component`; with none declared
    nothing is checked.
    """
    acting = component if component is not None else current_component()
    if acting is None:
        return
    refused = refused_tables(acting, tables)
    if refused:
        raise ComponentAccessError(
            f"the {acting.value} component may not reach {', '.join(refused)}"
            " (erp_core.data.components)"
        )
