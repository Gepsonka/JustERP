"""The API app's implementation of the module SDK (issue #347).

Modules call :mod:`erp_core.sdk`; this adapter is what answers. It is
registered as the ``erp.sdk:engine`` entry point (``pyproject.toml``), so
the SDK finds it in every process with the API app installed (API, worker,
CLI, tests) without the kernel importing ``erp_api``. Each method forwards
to the resource engine; the engine's internals stay free to change behind
it as long as the :class:`~erp_core.sdk.backend.EngineBackend` contract
holds (``mypy`` checks the conformance below).

``host`` (``erp.sdk:host``) serves :mod:`erp_core.testing`: module
integration tests build the app and reset its caches through it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from typing import Any, cast, override
from uuid import UUID

from erp_core import errors
from erp_core.db import EngineConnection, EngineTransaction
from erp_core.deps import RequestContext
from erp_core.engine import EngineHandle
from erp_core.filters import FilterField
from erp_core.i18n.metadata_labels import (
    label_catalogs,
    label_path_for_field,
    label_path_for_option,
    resolve_label,
    select_choices,
)
from erp_core.metadata.compiler import CompiledEntity, get_compiled_entity
from erp_core.modules.registration import RouterRegistration
from erp_core.permissions import PermissionBundle, forbidden_document
from erp_core.sdk.backend import AmountCurrency, EngineBackend, ReadSpec, SortPlan, WriteSpec
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from erp_api import i18n, idempotency, models, problem, ratelimit
from erp_api.resource import batch_locks, lifecycle, read, write
from erp_api.resource.aggregate import (
    _aggregate_sql,
    _date_groups,
    _link_labels,
    _resolve_group_field,
    _resolve_measure_field,
    _text_label,
)
from erp_api.resource.common import (
    _check_identifier,
    _filter_fields,
    _json_body,
    _offset_placeholders,
    _row_to_document,
    _split_table,
)
from erp_api.resource.compiled import (
    CompiledRequest,
    _bundle_for,
    _ensure_any_grant,
    _field_levels,
    _qualified,
    _read_spec,
    _readable_names,
    _record_clause,
    _strip_unreadable,
    right_held,
)
from erp_api.resource.currencies import amount_currency, places_sql
from erp_api.resource.emptying import refuse_empty, still_empty
from erp_api.resource.filters import (
    _compile_list_filter,
    _resolve_link_column,
    _resolve_sort,
)
from erp_api.resource.links import check_link_values
from erp_api.resource.replays import readable_answer, records_in
from erp_api.resource.row_access import access_rule, sees_every_row

__all__ = ["ApiEngineBackend", "ApiIntegrationHost", "engine", "host"]


def _write_spec(spec: WriteSpec) -> models.WriteSpec:
    return cast("models.WriteSpec", spec)


def _request(spec: ReadSpec) -> CompiledRequest:
    return cast("CompiledRequest", spec)


class ApiEngineBackend(EngineBackend):
    """:class:`~erp_core.sdk.backend.EngineBackend` over the generic resource engine."""

    # -- documents ----------------------------------------------------------------
    @override
    async def read_document(
        self,
        engine: EngineHandle,
        entity_key: str,
        document_id: UUID,
        *,
        fields: str | None = None,
    ) -> dict[str, Any]:
        return await read.read_document(engine, entity_key, document_id, fields=fields)

    @override
    def read_documents(
        self,
        engine: EngineHandle,
        entity_key: str,
        document_ids: Sequence[UUID],
        *,
        max_rows: int | None = None,
    ) -> AsyncIterator[list[dict[str, Any]]]:
        return read.read_documents(engine, entity_key, document_ids, max_rows=max_rows)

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
        return await read.list_documents(
            engine,
            entity_key,
            filters=filters,
            fields=fields,
            order_by=order_by,
            limit=limit,
            cursor=cursor,
        )

    @override
    async def create_document(
        self, engine: EngineHandle, entity_key: str, values: dict[str, Any]
    ) -> dict[str, Any]:
        return await write.create_document(engine, entity_key, values)

    @override
    async def lock_new_documents(
        self, engine: EngineHandle, entity_key: str, documents: Sequence[Mapping[str, Any]]
    ) -> None:
        await batch_locks.lock_new_documents(engine, entity_key, documents)

    @override
    async def patch_document(
        self, engine: EngineHandle, entity_key: str, document_id: UUID, body: dict[str, Any]
    ) -> dict[str, Any]:
        return await write.patch_document(engine, entity_key, document_id, body)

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
        return await lifecycle.submit_document(
            engine, entity_key, document_id, body, skip_workflow=skip_workflow
        )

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
        return await lifecycle.cancel_document(
            engine, entity_key, document_id, body, skip_workflow=skip_workflow
        )

    @override
    async def delete_document(
        self, engine: EngineHandle, entity_key: str, document_id: UUID, body: dict[str, Any]
    ) -> dict[str, Any] | None:
        return await lifecycle.delete_document(engine, entity_key, document_id, body)

    @override
    async def ensure_document_right(
        self, engine: EngineHandle, entity_key: str, right: str, document: Mapping[str, Any]
    ) -> None:
        bundle = await _bundle_for(engine, entity_key)
        request, _ = await _read_spec(engine.tx, engine.tenant_id, entity_key)
        if not await right_held(engine, bundle, request, document, right):
            raise forbidden_document(entity_key, right)

    @override
    async def validate_document(
        self, engine: EngineHandle, entity_key: str, values: Mapping[str, Any]
    ) -> dict[str, Any]:
        entity, etag = await get_compiled_entity(
            engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
        )
        spec = models.get_write_spec(str(engine.tenant_id), entity_key, entity, etag)
        new = await write.prepare_new_values(
            engine, entity_key=entity_key, compiled=entity, spec=spec, values=values
        )
        document: dict[str, Any] = {"docstatus": 0, **new.fields}
        hook_ctx = write.RequestHookContext(
            tenant_id=engine.tenant_id,
            user_id=engine.user_id,
            engine=engine,
            provided_fields=write.provided_fields(values),
            emptied_fields=new.emptied,
            sent_fields=frozenset(values),
            new_rows=new.new_rows(),
        )
        hooks = engine.registries.hooks
        await hooks.dispatch(entity_key, "before_validate", document, hook_ctx, controller=None)
        await hooks.dispatch(entity_key, "validate", document, hook_ctx, controller=None)
        # A ``before_insert`` hook may write, so it does not run here: what only
        # such a hook would fill counts as empty.
        refuse_empty(spec, still_empty(spec, document, spec.writable))
        rows = {name: [row for _, row in table] for name, (_, table) in new.children.items()}
        return {**new.fields, **rows}

    # -- metadata and permissions --------------------------------------------------
    @override
    async def read_spec(
        self,
        tx: EngineTransaction,
        tenant_id: UUID,
        entity_key: str,
        *,
        alias: str | None = None,
    ) -> tuple[ReadSpec, str]:
        return await _read_spec(tx, tenant_id, entity_key, alias=alias)

    @override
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
        await check_link_values(
            engine, compiled, values, existing=existing, emptied=emptied, person=person
        )

    @override
    async def permission_bundle(self, engine: EngineHandle, entity_key: str) -> PermissionBundle:
        return await _bundle_for(engine, entity_key)

    @override
    async def ensure_any_grant(
        self,
        bundle: PermissionBundle,
        *,
        engine: EngineHandle,
        entity_key: str,
        right: str,
        document_id: UUID | str | None = None,
    ) -> None:
        await _ensure_any_grant(
            bundle, engine=engine, entity_key=entity_key, right=right, document_id=document_id
        )

    @override
    def field_levels(self, compiled: CompiledEntity) -> list[tuple[str, int]]:
        return _field_levels(compiled)

    @override
    async def reject_singleton_resource(self, engine: EngineHandle, entity_key: str) -> None:
        await write.reject_singleton_resource(engine, entity_key)

    @override
    def readable_standard_fields(self) -> frozenset[str]:
        return frozenset(models.READABLE_STANDARD_FIELDS)

    # -- SQL building blocks ---------------------------------------------------------
    @override
    def check_identifier(self, kind: str, value: str) -> str:
        return _check_identifier(kind, value)

    @override
    def split_table(self, table: str) -> tuple[str, str]:
        return _split_table(table)

    @override
    def qualified(self, spec: ReadSpec) -> str:
        source = _request(spec).entity.source
        # Modules put the alias behind it, which a derived table takes only once.
        return _qualified(_request(spec)) if source is None else f"({source.select})"

    @override
    def offset_placeholders(self, sql: str, offset: int) -> str:
        return _offset_placeholders(sql, offset)

    @override
    def filter_fields(
        self, spec: WriteSpec, *, table_alias: str | None = None
    ) -> dict[str, FilterField]:
        return _filter_fields(_write_spec(spec), table_alias=table_alias)

    @override
    def row_to_document(self, row: Any, spec: WriteSpec) -> dict[str, Any]:
        return _row_to_document(row, _write_spec(spec))

    @override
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
        return await _record_clause(
            engine,
            bundle,
            _write_spec(spec),
            entity_key,
            right,
            offset=offset,
            table_alias=table_alias,
            roles=roles,
            user_id=user_id,
        )

    @override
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
        page = await read.list_documents(
            engine,
            entity_key,
            filters=filters,
            fields=fields,
            order_by=order_by,
            limit=limit,
            cursor=None,
            max_limit=limit,
        )
        return page["items"], page["next_cursor"] is not None

    @override
    async def access_rule(self, engine: EngineHandle, entity_key: str) -> dict[str, Any]:
        return await access_rule(engine, entity_key)

    @override
    async def sees_every_row(self, engine: EngineHandle, entity_key: str) -> bool:
        return await sees_every_row(engine, entity_key)

    @override
    def readable_names(
        self,
        bundle: PermissionBundle,
        *,
        engine: EngineHandle,
        entity_key: str,
        spec: WriteSpec,
        compiled: CompiledEntity,
    ) -> set[str]:
        return _readable_names(
            bundle, engine=engine, entity_key=entity_key, spec=_write_spec(spec), compiled=compiled
        )

    @override
    def strip_unreadable(self, document: dict[str, Any], *, readable: set[str]) -> dict[str, Any]:
        return _strip_unreadable(document, readable=readable)

    @override
    async def compile_list_filter(
        self,
        engine: EngineHandle,
        *,
        bundle: ReadSpec,
        grants: PermissionBundle,
        filters: str | None,
    ) -> tuple[str | None, list[Any]]:
        return await _compile_list_filter(
            engine, bundle=_request(bundle), grants=grants, filters=filters
        )

    @override
    async def resolve_sort(
        self,
        engine: EngineHandle,
        *,
        bundle: ReadSpec,
        grants: PermissionBundle,
        order_by: str | None,
    ) -> SortPlan:
        return await _resolve_sort(
            engine, bundle=_request(bundle), grants=grants, order_by=order_by
        )

    @override
    async def resolve_link_column(
        self, engine: EngineHandle, *, bundle: ReadSpec, grants: PermissionBundle, name: str
    ) -> tuple[str, list[Any]]:
        return await _resolve_link_column(engine, bundle=_request(bundle), grants=grants, name=name)

    @override
    async def amount_currency(
        self, engine: EngineHandle, *, bundle: ReadSpec, grants: PermissionBundle, name: str
    ) -> AmountCurrency | None:
        return await amount_currency(engine, bundle=_request(bundle), grants=grants, name=name)

    @override
    def places_sql(self, lines: str, *, by_date: bool, measure: str, split: bool) -> str:
        return places_sql(lines, by_date=by_date, measure=measure, split=split)

    @override
    def aggregate_sql(self, measure: str, value_expr: str | None) -> tuple[str, str, str | None]:
        return _aggregate_sql(measure, value_expr)

    @override
    def date_groups(self, *, rows: list[Any], bucket: str) -> list[dict[str, Any]]:
        return _date_groups(rows=rows, bucket=bucket)

    @override
    async def link_labels(
        self, engine: EngineHandle, *, target_key: str, keys: list[str]
    ) -> dict[str, str]:
        return await _link_labels(engine, target_key=target_key, keys=keys)

    @override
    def resolve_group_field(
        self,
        *,
        entity_key: str,
        spec: WriteSpec,
        readable: set[str],
        group_by: str,
        bucket: str | None,
    ) -> tuple[str, str, bool]:
        return _resolve_group_field(
            entity_key=entity_key, spec=spec, readable=readable, group_by=group_by, bucket=bucket
        )

    @override
    def resolve_measure_field(
        self,
        *,
        entity_key: str,
        spec: WriteSpec,
        readable: set[str],
        measure: str,
        field: str | None,
    ) -> tuple[str, str] | None:
        return _resolve_measure_field(
            entity_key=entity_key, spec=spec, readable=readable, measure=measure, field=field
        )

    @override
    def text_label(self, *, field_type: str, key: str | None, link_names: dict[str, str]) -> str:
        return _text_label(field_type=field_type, key=key, link_names=link_names)

    # -- HTTP helpers ----------------------------------------------------------------
    @override
    async def json_body(self, request: Request) -> dict[str, Any]:
        return await _json_body(request)

    @override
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
        return problem.problem_response(
            status,
            problem_type,
            title,
            detail=detail,
            errors=errors,
            details=details,
            retry_after=retry_after,
            headers=headers,
            language=language,
        )

    @override
    async def require_rate_limit(
        self, request: Request, ctx: RequestContext, response: Response
    ) -> None:
        await ratelimit.require_rate_limit(request, ctx, response)

    @override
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
        tx, raw = engine.tx, await request.body()
        key, replay = await idempotency.claim_for_request(request, ctx, tx, raw)
        if replay is not None:
            return idempotency.replay_response(await readable_answer(engine, records, replay))
        result = await run()
        if key is not None:
            status_code, body = stored(result)
            await idempotency.complete_for_request(
                tx,
                ctx,
                key,
                status_code=status_code,
                body=body,
                records=records_in(records, body),
            )
        return result

    @override
    async def field_labels(
        self, request: Request, engine: EngineHandle, entity_key: str
    ) -> dict[str, str]:
        compiled, _ = await get_compiled_entity(
            engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
        )
        language = await i18n.resolve_request_language(
            engine.tx.connection,
            tenant_id=engine.tenant_id,
            user_id=engine.user_id,
            accept_language=request.headers.get("accept-language"),
        )
        name = await _labeller(engine, entity_key, language)
        return {
            field.name: name(label_path_for_field(entity_key, field.name), field.label)
            for field in compiled.fields
        }

    # -- texts for a person --------------------------------------------------------
    @override
    async def reader_language(
        self,
        connection: EngineConnection,
        *,
        tenant_id: UUID,
        user_id: UUID,
        accept_language: str | None,
    ) -> str:
        return await i18n.resolve_request_language(
            connection, tenant_id=tenant_id, user_id=user_id, accept_language=accept_language
        )

    @override
    async def choice_labels(
        self, engine: EngineHandle, entity_key: str, *, language: str
    ) -> dict[str, dict[str, str]]:
        compiled, _ = await get_compiled_entity(
            engine.tx, tenant_id=engine.tenant_id, entity_key=entity_key
        )
        name = await _labeller(engine, entity_key, language)
        return {
            field.name: {
                choice: name(label_path_for_option(entity_key, field.name, choice), choice)
                for choice in select_choices(field.options)
            }
            for field in compiled.fields
            if field.type == "select"
        }

    @override
    def explain(self, exc: errors.DomainError, *, language: str) -> list[dict[str, str]]:
        entries = i18n.localize_field_errors(
            getattr(exc, "field_errors", None), language=language, params=exc.params
        )
        if not entries:
            return [{"field": "", "message": i18n.localize_detail(exc, language=language)}]
        # An entry without a code of its own is English; the error's code says it better.
        whole = i18n.localize_detail(exc, language=language) if exc.code else None
        return [
            {
                "field": entry.get("field", ""),
                "message": entry["message"] if whole is None or entry.get("code") else whole,
            }
            for entry in entries
        ]


async def _labeller(
    engine: EngineHandle, entity_key: str, language: str
) -> Callable[[str, str], str]:
    """What looks up ``(label path, compiled text)``, the tenant's own names first."""
    overrides = await i18n.fetch_string_overrides(
        engine.tx.connection, tenant_id=engine.tenant_id, entity_key=entity_key, language=language
    )
    catalogs = label_catalogs(entity_key, language)

    def name(path: str, default: str) -> str:
        return resolve_label(
            path, default, language=language, catalogs=catalogs, overrides=overrides
        )

    return name


class ApiIntegrationHost:
    """What :mod:`erp_core.testing` needs from the app: build it, reset its caches."""

    def create_app(
        self, *, module_routers: tuple[RouterRegistration, ...] | None = None
    ) -> FastAPI:
        """The full API app (installed module routers unless ``module_routers`` is given)."""
        from erp_api.main import create_app

        return create_app(module_routers=module_routers)

    def clear_module_enabled_cache(self, *, tenant_id: UUID | str | None = None) -> None:
        """Forget cached module enablement (all tenants, or one) after a flip."""
        from erp_api.module_routers import clear_module_enabled_cache

        clear_module_enabled_cache(tenant_id=tenant_id)


engine: EngineBackend = ApiEngineBackend()
host = ApiIntegrationHost()
