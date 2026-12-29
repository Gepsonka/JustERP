"""The engine contract behind the module SDK, and how a process finds it.

:mod:`erp_core.sdk` is what modules call; this module is what an engine
implements (issue #347). The document operations, field validation and the
SQL building blocks live in the API app (``erp_api``), which the kernel must
never import: the app advertises one object satisfying :class:`EngineBackend`
under the ``erp.sdk`` entry-point group (name ``engine``), and the SDK loads
it once (the API and the worker resolve it at startup). Every process that
runs module code (API, worker, CLI, test suites) therefore reaches the same
implementation without a static import. Only the ``erp-api`` distribution
may declare these entry points; any other is refused. A module test swaps
the documents half for the in-memory double with
:func:`erp_core.testing.override_documents`.

The ``Protocol`` types below are the stable shapes the SDK promises; the
engine's own classes carry more, but module code may rely only on what is
listed here.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from importlib.metadata import entry_points
from typing import TYPE_CHECKING, Any, Literal, Protocol

if TYPE_CHECKING:
    from uuid import UUID

    from fastapi import Request, Response
    from fastapi.responses import JSONResponse

    from erp_core import errors
    from erp_core.data.pages import PagePart
    from erp_core.db import EngineConnection, EngineTransaction
    from erp_core.deps import RequestContext
    from erp_core.engine import EngineHandle
    from erp_core.filters import FilterField
    from erp_core.metadata.compiler import CompiledEntity
    from erp_core.permissions import PermissionBundle

__all__ = [
    "ENGINE_DISTRIBUTION",
    "ENTRY_POINT_GROUP",
    "AmountCurrency",
    "DocumentBackend",
    "EngineBackend",
    "ReadSpec",
    "SortPlan",
    "WriteSpec",
    "document_backend",
    "engine_backend",
    "load_entry_point",
    "select_entry_point",
]

#: Entry-point group an engine registers its SDK implementations under.
ENTRY_POINT_GROUP = "erp.sdk"


class WriteSpec(Protocol):
    """What module code may read from an entity's compiled write model."""

    @property
    def column_fields(self) -> list[str]:
        """Fields stored as real columns (filterable and sortable in SQL)."""
        ...

    @property
    def custom_fields(self) -> list[str]:
        """Tenant custom fields, stored in the ``custom`` JSON column."""
        ...

    @property
    def writable(self) -> set[str]:
        """Fields a client may send on create or update."""
        ...

    @property
    def required(self) -> set[str]:
        """Fields a create must carry (metadata ``required``)."""
        ...

    @property
    def is_child(self) -> bool:
        """True for a child-table entity (rows carry ``parent``/``parentfield``)."""
        ...


class ReadSpec(Protocol):
    """One entity resolved against its compiled metadata for a query."""

    @property
    def entity(self) -> CompiledEntity:
        """The compiled entity (fields, table, flags)."""
        ...

    @property
    def etag(self) -> str:
        """Metadata version the spec was built from."""
        ...

    @property
    def spec(self) -> WriteSpec:
        """The entity's write model (column, writable and required fields)."""
        ...

    @property
    def schema(self) -> str:
        """Postgres schema of the entity table (validated identifier)."""
        ...

    @property
    def table(self) -> str:
        """Entity table name without the schema (validated identifier)."""
        ...

    @property
    def alias(self) -> str | None:
        """What the query calls the table (``FROM … AS "alias"``), if not its own name."""
        ...


@dataclass(frozen=True, slots=True)
class AmountCurrency:
    """In which currency the amounts of one field are (since SDK 1.20.0).

    ``field``: each row says it; ``sql`` is the code in capitals, ``NULL``
    where a row has none, with local ``$n`` placeholders for ``params``.
    ``company``: all are in the company's currency. ``unknown``: the metadata
    does not say, so amounts in several currencies may be among them.
    """

    kind: Literal["field", "company", "unknown"]
    #: The field with the currency: of the entity, of its document for a row, or ``link.field``.
    field: str | None = None
    sql: str = ""
    params: tuple[Any, ...] = ()


class SortPlan(Protocol):
    """How one list query is ordered: a base column or a dot-path subquery."""

    def parts(self) -> Sequence[PagePart]:
        """The parts to read the list in, for ``query.page_sql``; often none.

        With parts the statement must select :attr:`column` (since SDK 1.28.0).
        """
        ...

    @property
    def direction(self) -> str:
        """``asc`` or ``desc``."""
        ...

    @property
    def is_dot(self) -> bool:
        """True when ordering follows a link (``customer.customer_name``)."""
        ...

    @property
    def column(self) -> str | None:
        """Base column when ``is_dot`` is false."""
        ...

    @property
    def expr_sql(self) -> str:
        """Ordering expression with local ``$n`` placeholders."""
        ...

    @property
    def order_sql(self) -> str:
        """Everything after ``ORDER BY``: direction, NULLs last, then the id.

        Binds :attr:`expr_params`. Use it as it is, so that the query can use
        the sort's index.
        """
        ...

    @property
    def expr_params(self) -> list[Any]:
        """Values bound by :attr:`expr_sql` and by :attr:`order_sql`."""
        ...


class DocumentBackend(Protocol):
    """Document operations: the half of the engine the in-memory double fakes.

    Every operation runs as ``engine``'s user in ``engine``'s tenant: role
    grants, record rules, field permissions, hooks, validation, the audit
    trail and the outbox apply exactly as on the generic resource routes.
    """

    async def read_document(
        self,
        engine: EngineHandle,
        entity_key: str,
        document_id: UUID,
        *,
        fields: str | None = None,
    ) -> dict[str, Any]:
        """Read one visible document (``NotFound`` when absent or hidden)."""
        ...

    def read_documents(
        self,
        engine: EngineHandle,
        entity_key: str,
        document_ids: Sequence[UUID],
        *,
        max_rows: int | None = None,
    ) -> AsyncIterator[list[dict[str, Any]]]:
        """Read visible documents together, page by page."""
        ...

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
        """One keyset page: ``{"items": [...], "next_cursor": str | None}``."""
        ...

    async def create_document(
        self, engine: EngineHandle, entity_key: str, values: dict[str, Any]
    ) -> dict[str, Any]:
        """Create one document through the full write lifecycle."""
        ...

    async def lock_new_documents(
        self, engine: EngineHandle, entity_key: str, documents: Sequence[Mapping[str, Any]]
    ) -> None:
        """Take the locks that creating ``documents`` will need."""
        ...

    async def patch_document(
        self, engine: EngineHandle, entity_key: str, document_id: UUID, body: dict[str, Any]
    ) -> dict[str, Any]:
        """Update one document; ``body["version"]`` is the optimistic lock."""
        ...

    async def submit_document(
        self,
        engine: EngineHandle,
        entity_key: str,
        document_id: UUID,
        body: dict[str, Any],
        *,
        skip_workflow: str | None = None,
    ) -> dict[str, Any]:
        """Submit a draft (``docstatus`` 0 to 1); ``body["version"]`` locks."""
        ...

    async def cancel_document(
        self,
        engine: EngineHandle,
        entity_key: str,
        document_id: UUID,
        body: dict[str, Any],
        *,
        skip_workflow: str | None = None,
    ) -> dict[str, Any]:
        """Cancel a submitted document (``docstatus`` 1 to 2)."""
        ...

    async def delete_document(
        self, engine: EngineHandle, entity_key: str, document_id: UUID, body: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Delete a draft (``None``) or hide a cancelled document; ``body["version"]`` locks."""
        ...

    async def ensure_document_right(
        self, engine: EngineHandle, entity_key: str, right: str, document: Mapping[str, Any]
    ) -> None:
        """Raise ``PermissionDenied`` unless the caller holds ``right`` on ``document``."""
        ...

    async def validate_document(
        self, engine: EngineHandle, entity_key: str, values: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Run create-time validation without writing; return the coerced values."""
        ...


class EngineBackend(DocumentBackend, Protocol):
    """The full engine contract: documents plus metadata, permissions and SQL blocks."""

    # -- metadata and permissions ------------------------------------------------
    async def read_spec(
        self,
        tx: EngineTransaction,
        tenant_id: UUID,
        entity_key: str,
        *,
        alias: str | None = None,
    ) -> tuple[ReadSpec, str]:
        """Compiled spec of an entity plus its readable ``SELECT`` list."""
        ...

    async def permission_bundle(self, engine: EngineHandle, entity_key: str) -> PermissionBundle:
        """The caller's effective grants on ``entity_key`` (request-cached)."""
        ...

    async def ensure_any_grant(
        self,
        bundle: PermissionBundle,
        *,
        engine: EngineHandle,
        entity_key: str,
        right: str,
        document_id: UUID | str | None = None,
    ) -> None:
        """Raise unless some role grants ``right`` (404 for a hidden document)."""
        ...

    def field_levels(self, compiled: CompiledEntity) -> list[tuple[str, int]]:
        """``(field, permlevel)`` pairs for the field-permission helpers."""
        ...

    async def check_links(
        self,
        engine: EngineHandle,
        compiled: CompiledEntity,
        values: Mapping[str, Any],
        *,
        existing: Mapping[str, Any] | None = None,
        emptied: frozenset[str] = frozenset(),
        person: bool = True,
    ) -> None:
        """Hold the links in ``values`` to the rule a saved form holds them to.

        For what is not written as a document: the kernel's own callers, not
        part of the module surface.
        """
        ...

    async def reject_singleton_resource(self, engine: EngineHandle, entity_key: str) -> None:
        """Refuse generic document access to a singleton (settings) entity."""
        ...

    def readable_standard_fields(self) -> frozenset[str]:
        """Standard columns every readable document carries (``id``, ``name``, ...)."""
        ...

    # -- SQL building blocks ------------------------------------------------------
    def check_identifier(self, kind: str, value: str) -> str:
        """Validate a SQL identifier taken from metadata; return it."""
        ...

    def split_table(self, table: str) -> tuple[str, str]:
        """``schema.table`` into its validated parts."""
        ...

    def qualified(self, spec: ReadSpec) -> str:
        """Quoted ``"schema"."table"`` of a read spec."""
        ...

    def offset_placeholders(self, sql: str, offset: int) -> str:
        """Shift ``$n`` placeholders by ``offset`` to append a fragment."""
        ...

    def filter_fields(
        self, spec: WriteSpec, *, table_alias: str | None = None
    ) -> dict[str, FilterField]:
        """Filterable fields of an entity for :func:`erp_core.filters.compile_filter`."""
        ...

    def row_to_document(self, row: Any, spec: WriteSpec) -> dict[str, Any]:
        """A fetched row as an API document (custom fields folded in)."""
        ...

    async def record_clause(
        self,
        engine: EngineHandle,
        bundle: PermissionBundle,
        spec: WriteSpec,
        entity_key: str,
        right: str,
        *,
        offset: int,
        table_alias: str | None = None,
        roles: Sequence[str] | None = None,
        user_id: UUID | str | None = None,
    ) -> tuple[str | None, list[Any]]:
        """Record-rule ``WHERE`` fragment and its values (``None`` when unrestricted)."""
        ...

    async def list_at_once(
        self,
        engine: EngineHandle,
        entity_key: str,
        *,
        filters: str | None,
        fields: str,
        order_by: str | None,
        limit: int,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Visible documents as they are at one moment, and whether there are more."""
        ...

    async def access_rule(self, engine: EngineHandle, entity_key: str) -> dict[str, Any]:
        """By which rules and shares the caller reads documents of the entity."""
        ...

    async def sees_every_row(self, engine: EngineHandle, entity_key: str) -> bool:
        """Whether no access rule can hide a document of the entity from the caller."""
        ...

    def readable_names(
        self,
        bundle: PermissionBundle,
        *,
        engine: EngineHandle,
        entity_key: str,
        spec: WriteSpec,
        compiled: CompiledEntity,
    ) -> set[str]:
        """Fields the caller may read (field permissions applied)."""
        ...

    def strip_unreadable(self, document: dict[str, Any], *, readable: set[str]) -> dict[str, Any]:
        """Drop fields outside ``readable`` (standard fields always stay)."""
        ...

    async def compile_list_filter(
        self,
        engine: EngineHandle,
        *,
        bundle: ReadSpec,
        grants: PermissionBundle,
        filters: str | None,
    ) -> tuple[str | None, list[Any]]:
        """The list filter DSL compiled to SQL with local placeholders."""
        ...

    async def resolve_sort(
        self,
        engine: EngineHandle,
        *,
        bundle: ReadSpec,
        grants: PermissionBundle,
        order_by: str | None,
    ) -> SortPlan:
        """The ``order_by`` parameter resolved to a sort plan."""
        ...

    async def resolve_link_column(
        self, engine: EngineHandle, *, bundle: ReadSpec, grants: PermissionBundle, name: str
    ) -> tuple[str, list[Any]]:
        """The value of ``link.field`` as SQL with local placeholders."""
        ...

    async def amount_currency(
        self, engine: EngineHandle, *, bundle: ReadSpec, grants: PermissionBundle, name: str
    ) -> AmountCurrency | None:
        """In which currency the amounts of a field are; ``None`` when it holds none."""
        ...

    def places_sql(self, lines: str, *, by_date: bool, measure: str, split: bool) -> str:
        """``lines`` per group and currency with the ``place`` of their group."""
        ...

    def aggregate_sql(self, measure: str, value_expr: str | None) -> tuple[str, str, str | None]:
        """``(group SELECT, total SELECT, HAVING)`` SQL for one measure."""
        ...

    def date_groups(self, *, rows: list[Any], bucket: str) -> list[dict[str, Any]]:
        """Chronological date groups from ``gkey``/``gval`` rows (NULL bucket last)."""
        ...

    async def link_labels(
        self, engine: EngineHandle, *, target_key: str, keys: list[str]
    ) -> dict[str, str]:
        """Display labels of link targets the caller may read."""
        ...

    def resolve_group_field(
        self,
        *,
        entity_key: str,
        spec: WriteSpec,
        readable: set[str],
        group_by: str,
        bucket: str | None,
    ) -> tuple[str, str, bool]:
        """Validate ``group_by``; return ``(expression, field type, is_date)``."""
        ...

    def resolve_measure_field(
        self,
        *,
        entity_key: str,
        spec: WriteSpec,
        readable: set[str],
        measure: str,
        field: str | None,
    ) -> tuple[str, str] | None:
        """Validate ``measure``/``field``; ``(expression, field type)``, ``None`` for count."""
        ...

    def text_label(self, *, field_type: str, key: str | None, link_names: dict[str, str]) -> str:
        """Display label of one group key."""
        ...

    # -- HTTP helpers for module routes ------------------------------------------
    async def json_body(self, request: Request) -> dict[str, Any]:
        """The request body as a JSON object (400 problem otherwise)."""
        ...

    def problem_response(
        self,
        status: int,
        problem_type: str,
        title: str,
        *,
        detail: str | None = None,
        errors: list[dict[str, str]] | None = None,
        details: dict[str, Any] | None = None,
        retry_after: int | None = None,
        headers: dict[str, str] | None = None,
        language: str | None = None,
    ) -> JSONResponse:
        """An RFC 9457 ``application/problem+json`` response."""
        ...

    async def require_rate_limit(
        self, request: Request, ctx: RequestContext, response: Response
    ) -> None:
        """The per-user request rate limit (429 problem when exceeded)."""
        ...

    async def run_once[T](
        self,
        request: Request,
        engine: EngineHandle,
        ctx: RequestContext,
        *,
        run: Callable[[], Awaitable[T]],
        stored: Callable[[T], tuple[int, Any]],
        records: str | Mapping[str, str],
    ) -> T | JSONResponse:
        """Run the request unless its ``Idempotency-Key`` has an answer already.

        ``stored`` turns the result into the status and JSON body to answer
        repeats with. ``records`` are the entities of the records in it, by
        their name there, or the entity of the answer itself.
        """
        ...

    async def field_labels(
        self, request: Request, engine: EngineHandle, entity_key: str
    ) -> dict[str, str]:
        """Field labels by name in the caller's language, the tenant's own names included."""
        ...

    # -- texts for a person --------------------------------------------------------
    async def reader_language(
        self,
        connection: EngineConnection,
        *,
        tenant_id: UUID,
        user_id: UUID,
        accept_language: str | None,
    ) -> str:
        """Their own choice, else the tenant's, else the browser's."""
        ...

    async def choice_labels(
        self, engine: EngineHandle, entity_key: str, *, language: str
    ) -> dict[str, dict[str, str]]:
        """``{field: {value: label}}`` of the select fields."""
        ...

    def explain(self, exc: errors.DomainError, *, language: str) -> list[dict[str, str]]:
        """A refusal as translated ``{"field", "message"}`` entries."""
        ...


#: The only distribution allowed to provide the ``erp.sdk`` entry points.
ENGINE_DISTRIBUTION = "erp-api"

#: Test overrides of the document half, innermost last. Kernel-internal:
#: :func:`erp_core.testing.override_documents` is the only writer.
_documents_override: list[DocumentBackend] = []


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _distribution_of(entry_point: Any) -> str:
    dist = getattr(entry_point, "dist", None)
    return _normalize(str(getattr(dist, "name", "") or "")) or "<unknown distribution>"


def select_entry_point(name: str, candidates: Iterable[Any]) -> Any:
    """The one ``erp.sdk:<name>`` entry point the engine distribution declares.

    Raises :class:`RuntimeError` when any other distribution declares it (a
    module must never replace the engine) or when the engine provides none
    or several.
    """
    found = list(candidates)
    strangers = sorted({_distribution_of(item) for item in found} - {ENGINE_DISTRIBUTION})
    if strangers:
        raise RuntimeError(
            f"{ENTRY_POINT_GROUP}:{name} is reserved for the engine ({ENGINE_DISTRIBUTION});"
            f" refusing the entry point declared by {', '.join(strangers)}"
        )
    if len(found) != 1:
        raise RuntimeError(
            f"The module SDK needs exactly one engine providing {ENTRY_POINT_GROUP}:{name}"
            f" (found {len(found)}); install the API app ({ENGINE_DISTRIBUTION}) or use the"
            " in-memory double from erp_core.testing in unit tests"
        )
    return found[0]


def load_entry_point(name: str) -> Any:
    """The object the installed engine registered as ``erp.sdk:<name>``.

    Scans the same distributions as module discovery (the runtime module
    store included), so a store module declaring the group is refused too;
    see :func:`select_entry_point`.
    """
    from erp_core.modules.runtime import ensure_module_store_on_sys_path

    ensure_module_store_on_sys_path()
    return select_entry_point(name, entry_points(group=ENTRY_POINT_GROUP, name=name)).load()


@cache
def engine_backend() -> EngineBackend:
    """The installed engine implementation (loaded once per process).

    The API and the worker call it at startup so a missing, duplicate or
    foreign backend stops the process instead of failing module requests.
    """
    loaded: EngineBackend = load_entry_point("engine")
    return loaded


def document_backend() -> DocumentBackend:
    """The document backend in force: a test override, else the engine."""
    if _documents_override:
        return _documents_override[-1]
    return engine_backend()
