"""Invoicing lifecycle hooks: totals, status, posting and reversal (issue #60).

All hooks run inside the document's transaction (``ARCHITECTURE.md``
§10.3): raising rolls the write back, so a refused total, an
over-billed source line or a missing posting account leaves no trace.

Totals run in ``after_insert`` / ``after_update`` rather than in
``validate``: the engine hands ``validate`` only the parent columns (the
child rows land after ``before_insert``), so the math needs the stored
lines. Submitting validates and posts the ledger voucher in the same
transaction through the accounting posting service; cancelling appends
the reversals. The server-managed ``status`` moves only here (Draft ->
Unpaid on submit, or Paid when it is worth zero; Cancelled on cancel) — clients cannot write it.

One factory builds the hooks per invoice entity so the two registrations
stay identical; the entity travels with the closure instead of the eight
near-duplicate functions. The submit plan is built once in
``before_submit`` and reused by ``on_submit`` (same request transaction),
so the totals are not recalculated, relocked and rewritten twice.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.competing_drafts import competing_drafts
from erp_core.countries import (
    country_pack_feature,
    country_pack_for_tenant,
    normalize_country_code,
    resolve_country_pack,
)
from erp_core.hooks import HookEvent
from erp_core.sdk import NOW, Column, update

from erp_invoicing import posting
from erp_invoicing.buyer import ADDRESS_FIELDS, check_lengths, follow_party
from erp_invoicing.currency import (
    base_currency,
    currency_info,
    currency_service,
    valid_currency_code,
)
from erp_invoicing.documents import (
    check_posting_date,
    parent_write_table,
    recalculate,
    to_date,
)
from erp_invoicing.kinds import InvoiceKind, kind_for
from erp_invoicing.ledger_currency import book_base_currency
from erp_invoicing.money import to_decimal
from erp_invoicing.service import invoice_status
from erp_invoicing.shares import SourceShares
from erp_invoicing.source_access import check_named_sources
from erp_invoicing.sources import OverBilledError

__all__ = ["HOOK_EVENTS", "PLAN_ATTR", "entity_hooks", "validate_settings"]

#: Attribute the submit hooks use to hand the plan from before_submit to on_submit.
PLAN_ATTR: Final = "_invoicing_posting_plan"
#: Set when a draft update states another exchange rate than the stored one.
NEW_RATE_ATTR: Final = "_invoicing_new_rate"

#: Most years that issued invoices can be kept for.
MAX_RETENTION_YEARS: Final = 100

#: The registered hook events, in lifecycle order.
HOOK_EVENTS: tuple[HookEvent, ...] = (
    "lock_sources",
    "before_insert",
    "before_update",
    "after_insert",
    "after_update",
    "before_submit",
    "on_submit",
    "before_cancel",
    "on_cancel",
)

Hook = Callable[[Any, Any], Awaitable[None]]


def _request_state(ctx: Any, entity: str) -> tuple[Any, UUID, UUID | None]:
    """Connection, tenant and document id from a request hook context."""
    engine = getattr(ctx, "engine", None)
    connection = getattr(getattr(engine, "tx", None), "connection", None)
    if engine is None or connection is None:
        raise errors.IntegrationError(f"{entity} hooks need the request transaction connection")
    try:
        tenant_id = UUID(str(ctx.tenant_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise errors.IntegrationError(f"{entity} hooks need a tenant-scoped context") from exc
    raw = getattr(ctx, "document_id", None)
    document_id = UUID(str(raw)) if raw is not None else None
    return engine, tenant_id, document_id


async def _document_id(
    ctx: Any, doc: Any, kind: InvoiceKind, tenant_id: UUID, connection: Any
) -> UUID:
    """The hook's document id (after_insert runs before the context carries it)."""
    raw = getattr(ctx, "document_id", None)
    if raw is not None:
        return UUID(str(raw))
    name = doc.get("name") if isinstance(doc, dict) else None
    if not name:
        raise errors.IntegrationError(f"{kind.entity} hook document has no name to resolve")
    found = await connection.fetchval(
        f"SELECT id FROM {kind.parent_table}"
        " WHERE tenant_id = $1 AND name = $2 AND deleted_at IS NULL",
        tenant_id,
        str(name),
    )
    if found is None:
        raise errors.IntegrationError(f"{kind.entity} hook document {name!r} is not stored")
    return UUID(str(found))


def _build(entity: str) -> dict[HookEvent, Hook]:
    """Build every lifecycle hook for one invoice entity."""
    kind = kind_for(entity)

    async def reset_status(doc: Any, ctx: Any) -> None:
        """New invoices start Draft and take the country pack defaults.

        An explicit request value always wins, and so does a value an
        amendment copied (issue #436); only the rest is filled, so a
        Hungarian company creates HUF invoices by default while a clerk
        can still bill in EUR (issue #64).
        """
        if not isinstance(doc, dict):
            return
        doc["status"] = "Draft"
        engine, tenant_id, _ = _request_state(ctx, entity)
        pack = await country_pack_for_tenant(
            engine.tx.connection,
            tenant_id=tenant_id,
            services=ctx.services,
            features=ctx.features,
        )
        provided = set(getattr(ctx, "provided_fields", frozenset()))
        if "currency_code" not in provided:
            doc["currency_code"] = await base_currency(
                engine.tx.connection,
                tenant_id=tenant_id,
                services=ctx.services,
                features=ctx.features,
            )
        if pack is not None and "tax_country" not in provided and not doc.get("tax_country"):
            doc["tax_country"] = pack.code

    async def before_insert(doc: Any, ctx: Any) -> None:
        """Set what a new invoice starts with, and follow its customer or supplier.

        Several invoices of one request share a transaction, and the numbers of
        the earlier ones are locks. So nothing here may lock: it only reads.
        """
        await reset_status(doc, ctx)
        if isinstance(doc, dict):
            # An amendment copies the date of the original, so it can be corrected.
            if ctx.amended_from is None:
                check_posting_date(doc.get("posting_date"))
            await follow_party(doc, ctx, kind=kind, stored=None)

    async def lock_sources(doc: Any, ctx: Any) -> None:
        """Lock what the lines of new invoices bill.

        The lock comes before the invoice's number, as in ``make-invoice``: a
        gap-free number is a lock too (issue #456).
        """
        del doc
        engine, tenant_id, _ = _request_state(ctx, entity)
        await SourceShares.lock(
            engine.tx.connection,
            tenant_id=tenant_id,
            kind=kind,
            lines=ctx.new_rows.get("lines", ()),
            features=ctx.features,
            services=ctx.services,
        )

    async def guard_status(doc: Any, ctx: Any) -> None:
        """Refuse foreign draft edits and client-driven status changes.

        ``if_owner`` write grants filter reads but the generic write path
        judges the ``write`` right owner-blind, so a draft edit must be
        checked here: the owner, an Invoicing Manager and a Tenant Admin
        pass, everyone else gets a 403 naming the rule. Submitted and
        cancelled documents are frozen by the lifecycle guard anyway.
        ``status`` stays server-managed through the submit/cancel hooks.
        Defence in depth: the field is ``read_only``, so the write model
        refuses a client PATCH before this hook; the check keeps direct
        hook/engine writes honest too.
        """
        if not isinstance(doc, dict):
            return
        engine, tenant_id, document_id = _request_state(ctx, entity)
        stored = await engine.tx.connection.fetchrow(
            f"SELECT status, owner_id, docstatus, exchange_rate, posting_date, tax_number,"
            f" {kind.party_field}, {kind.party_id_field}, {', '.join(ADDRESS_FIELDS)}"
            f" FROM {kind.parent_table}"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            document_id,
            tenant_id,
        )
        if stored is None:
            return
        rate = doc.get("exchange_rate")
        if rate is not None and (
            stored["exchange_rate"] is None or to_decimal(rate) != stored["exchange_rate"]
        ):
            setattr(ctx, NEW_RATE_ATTR, True)
        roles = tuple(getattr(engine, "roles", None) or ())
        if int(stored["docstatus"]) == 0 and not (
            {"Tenant Admin", "Invoicing Manager"} & set(roles)
        ):
            owner = stored["owner_id"]
            owner_id = UUID(str(owner)) if owner is not None else None
            caller = getattr(ctx, "user_id", None)
            caller_id = UUID(str(caller)) if caller is not None else None
            if caller_id is None or caller_id != owner_id:
                raise errors.PermissionDenied(
                    f"Only its owner or an Invoicing Manager may edit this {entity} draft"
                )
        if doc.get("status") != stored["status"]:
            raise errors.ValidationError(
                f"Invalid {entity} document: status is server-managed",
                field_errors=[
                    {
                        "field": "status",
                        "message": "status moves only through submit and cancel",
                    }
                ],
            )
        if int(stored["docstatus"]) == 0:
            # A draft with such a date from before can still be changed, but not submitted.
            if to_date(doc.get("posting_date")) != stored["posting_date"]:
                check_posting_date(doc.get("posting_date"))
            await follow_party(doc, ctx, kind=kind, stored=stored)

    async def _stored_sources(ctx: Any) -> Mapping[str, Any]:
        """The orders and deliveries the invoice names already, an amended one's included."""
        if ctx.amended_from is not None:
            original: Mapping[str, Any] = ctx.amended_from
            return original
        engine, tenant_id, document_id = _request_state(ctx, entity)
        if document_id is None:
            return {}
        row = await engine.tx.connection.fetchrow(
            f"SELECT {', '.join(kind.header_sources)} FROM {kind.parent_table}"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            document_id,
            tenant_id,
        )
        return dict(row) if row is not None else {}

    async def validate(doc: Any, ctx: Any) -> None:
        """Check what the form shows; the lines are not stored yet."""
        await validate_details(doc, ctx)
        if isinstance(doc, dict) and any(doc.get(field) for field in kind.header_sources):
            await check_named_sources(ctx.engine, kind, doc, stored=await _stored_sources(ctx))

    async def validate_details(doc: Any, ctx: Any) -> None:
        """Refuse a due date before the posting date, and an address that is too long.

        The database CHECKs hold the same rules; this hook runs first so
        the API answers with the field named instead of a generic
        constraint message.
        """
        del ctx
        if not isinstance(doc, dict):
            return
        check_lengths(doc)
        if doc.get("due_date") is None:
            return
        posting = to_date(doc.get("posting_date"))
        due = to_date(doc.get("due_date"), field="due_date")
        if due < posting:
            raise errors.ValidationError(
                f"Invalid {entity} document: the due date precedes the posting date",
                field_errors=[
                    {
                        "field": "due_date",
                        "code": "invoicing.error.due_before_posting",
                        "message": "must be on or after the posting date",
                    }
                ],
                code="invoicing.error.due_before_posting",
            )

    async def validate_tax_number(doc: Any, ctx: Any) -> None:
        """Validate the party tax id against the active country pack."""
        if not isinstance(doc, dict):
            return
        value = doc.get("tax_number")
        if value is None or str(value).strip() == "":
            return
        # The number belongs to the party: validate it only when the
        # party country is explicit. Never infer it from the seller or the
        # company, or a HU tenant would reject every foreign tax number.
        country = normalize_country_code(str(doc.get("party_country") or ""))
        if not country:
            return
        pack = resolve_country_pack(ctx.services, country)
        if pack is None or not await ctx.features.available(country_pack_feature(pack.code)):
            return
        if not pack.validate_tax_id(str(value)):
            label = pack.defaults.tax_id_label
            message = f"is not a valid {label}"
            raise errors.ValidationError(
                f"Invalid {entity} document: tax_number {message}",
                field_errors=[
                    {
                        "field": "tax_number",
                        "code": "invoicing.error.invalid_tax_id",
                        "message": message,
                    }
                ],
                code="invoicing.error.invalid_tax_id",
                params={"label": label},
            )

    async def after_insert(doc: Any, ctx: Any) -> None:
        engine, tenant_id, _ = _request_state(ctx, entity)
        connection = engine.tx.connection
        document_id = await _document_id(ctx, doc, kind, tenant_id, connection)
        original = ctx.amended_from
        entered = ctx.provided_fields
        if original is not None:
            # A copied rate holds only against the original's base currency.
            entered = entered - {"exchange_rate"}
        await recalculate(
            connection,
            tenant_id=tenant_id,
            kind=kind,
            invoice_id=document_id,
            features=ctx.features,
            services=ctx.services,
            provided_fields=entered,
            stated_base=original.get("base_currency") if original else None,
        )

    async def after_update(doc: Any, ctx: Any) -> None:
        del doc
        engine, tenant_id, document_id = _request_state(ctx, entity)
        if document_id is None:
            raise errors.IntegrationError(f"{entity} update hook has no document id")
        connection = engine.tx.connection
        docstatus = await connection.fetchval(
            f"SELECT docstatus FROM {kind.parent_table}"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            document_id,
            tenant_id,
        )
        # Submitted and cancelled documents freeze their totals; an
        # allow_on_submit PATCH (the status field) must not rewrite lines.
        if docstatus is not None and int(docstatus) != 0:
            return
        await recalculate(
            connection,
            tenant_id=tenant_id,
            kind=kind,
            invoice_id=document_id,
            features=ctx.features,
            services=ctx.services,
            # An unchanged rate is no new statement: forms send every field.
            provided_fields={"exchange_rate"} if getattr(ctx, NEW_RATE_ATTR, False) else None,
            clear_old_rate=True,
        )

    async def before_submit(doc: Any, ctx: Any) -> None:
        del doc
        engine, tenant_id, document_id = _request_state(ctx, entity)
        if document_id is None:
            raise errors.IntegrationError(f"{entity} submit hook has no document id")
        try:
            plan = await posting.prepare_invoice(
                engine.tx.connection,
                tenant_id=tenant_id,
                entity=entity,
                invoice_id=document_id,
                features=ctx.features,
                services=ctx.services,
            )
        except OverBilledError as exc:
            exc.params.update(await competing_drafts(engine, entity, exc.drafts))
            raise
        # The hook context is per-request, so the before_submit and
        # on_submit phases of this submit share it. Stash the plan there
        # (keyed by invoice id in on_submit) instead of recalculating the
        # totals, re-locking the sources and rewriting the lines twice.
        setattr(ctx, PLAN_ATTR, plan)

    async def on_submit(doc: Any, ctx: Any) -> None:
        del doc
        engine, tenant_id, document_id = _request_state(ctx, entity)
        if document_id is None:
            raise errors.IntegrationError(f"{entity} submit hook has no document id")
        connection = engine.tx.connection
        plan = getattr(ctx, PLAN_ATTR, None)
        if plan is None or plan.invoice_id != document_id:
            plan = await posting.prepare_invoice(
                connection,
                tenant_id=tenant_id,
                entity=entity,
                invoice_id=document_id,
                features=ctx.features,
                services=ctx.services,
            )
        await posting.post_invoice(
            connection, tenant_id=tenant_id, plan=plan, services=ctx.services
        )
        await update(
            connection,
            parent_write_table(kind),
            document_id,
            {
                "status": invoice_status(plan.total, plan.total),
                "outstanding_amount": Column("grand_total"),
                "modified_at": NOW,
            },
            tenant_id=tenant_id,
        )

    async def before_cancel(doc: Any, ctx: Any) -> None:
        del doc
        engine, tenant_id, document_id = _request_state(ctx, entity)
        if document_id is None:
            raise errors.IntegrationError(f"{entity} cancel hook has no document id")
        row = await engine.tx.connection.fetchrow(
            "SELECT grand_total, outstanding_amount, posting_date"
            f" FROM {kind.parent_table}"
            " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
            document_id,
            tenant_id,
        )
        if row is None:
            raise errors.NotFound(f"{entity} {document_id} was not found")
        total = to_decimal(row["grand_total"])
        if to_decimal(row["outstanding_amount"]) != total:
            raise errors.ValidationError(
                f"Cannot cancel {entity} {document_id}: it has payments",
                field_errors=[
                    {
                        "field": "docstatus",
                        "message": "cancel the payments against this invoice first",
                    }
                ],
            )
        await posting.reverse_invoice(
            engine.tx.connection,
            tenant_id=tenant_id,
            entity=entity,
            invoice_id=document_id,
            total=total,
            posting_date=row["posting_date"],
            services=ctx.services,
        )

    async def on_cancel(doc: Any, ctx: Any) -> None:
        del doc
        engine, tenant_id, document_id = _request_state(ctx, entity)
        if document_id is None:
            raise errors.IntegrationError(f"{entity} cancel hook has no document id")
        await update(
            engine.tx.connection,
            parent_write_table(kind),
            document_id,
            {"status": "Cancelled", "outstanding_amount": 0, "modified_at": NOW},
            tenant_id=tenant_id,
        )

    # Hook names must be unique in registration logs and metrics; the
    # entity suffix keeps the two invoices' closures apart.
    for hook in (
        lock_sources,
        reset_status,
        guard_status,
        validate,
        after_insert,
        after_update,
        before_submit,
        on_submit,
        before_cancel,
        on_cancel,
    ):
        hook.__name__ = f"{hook.__name__}_{kind.parent_table.replace('.', '_')}"
    return {
        "lock_sources": lock_sources,
        "before_insert": before_insert,
        "validate": validate,
        "before_validate": validate_tax_number,
        "before_update": guard_status,
        "after_insert": after_insert,
        "after_update": after_update,
        "before_submit": before_submit,
        "on_submit": on_submit,
        "before_cancel": before_cancel,
        "on_cancel": on_cancel,
    }


def entity_hooks(entity: str) -> dict[HookEvent, Hook]:
    """The lifecycle hooks for one invoice entity, keyed by event."""
    return _build(entity)


async def book_for_journal_entry(doc: Any, ctx: Any) -> None:
    """A journal entry posts base amounts: fix a chosen currency before it does (#443)."""
    del doc
    # Module hooks run for every tenant: without Invoicing there is no
    # base currency to write down.
    if not await ctx.features.available("invoicing.invoices"):
        return
    engine, tenant_id, _ = _request_state(ctx, "accounting.JournalEntry")
    await book_base_currency(
        engine.tx.connection,
        tenant_id=tenant_id,
        services=ctx.services,
        features=ctx.features,
        only_chosen=True,
    )


def _check_retention_years(doc: Mapping[str, Any]) -> None:
    """Name the field and its range; the database check repeats the rule."""
    years = doc.get("retention_years")
    if years is None or 1 <= int(years) <= MAX_RETENTION_YEARS:
        return
    limit = {"limit": str(MAX_RETENTION_YEARS)}
    raise errors.ValidationError(
        "Invalid invoicing.InvoiceSettings document: retention_years is out of range",
        field_errors=[
            {
                "field": "retention_years",
                "code": "invoicing.error.retention_years",
                "message": f"must be from 1 to {MAX_RETENTION_YEARS}",
                **limit,
            }
        ],
        code="invoicing.error.retention_years",
        params=limit,
    )


async def validate_settings(doc: Any, ctx: Any) -> None:
    """Normalize and validate the tenant's base currency (issue #60 review).

    The base currency must be an ISO-4217 code. With Master data enabled
    it must also be an active currency, so a junk value cannot brick
    every later invoice; the value is uppercased on the way through.
    """
    if not isinstance(doc, dict):
        return
    _check_retention_years(doc)
    raw = doc.get("base_currency")
    if raw is None or str(raw).strip() == "":
        # Empty is the stored fact "no explicit choice": the effective base
        # follows the company, its country pack, or is USD.
        doc["base_currency"] = ""
        return
    code = valid_currency_code(raw)
    if code is None:
        raise errors.ValidationError(
            "Invalid invoicing.InvoiceSettings document: base_currency is not ISO 4217",
            field_errors=[
                {
                    "field": "base_currency",
                    "message": "must be three uppercase letters (for example USD)",
                }
            ],
        )
    doc["base_currency"] = code
    features = getattr(ctx, "features", None)
    services = getattr(ctx, "services", None)
    if await currency_service(features, services) is None:
        return
    engine = getattr(ctx, "engine", None)
    connection = getattr(getattr(engine, "tx", None), "connection", None)
    if connection is None:  # pragma: no cover - wiring guard
        raise errors.IntegrationError(
            "invoicing.InvoiceSettings hooks need the request transaction connection"
        )
    active = await currency_info(
        connection,
        tenant_id=UUID(str(ctx.tenant_id)),
        features=features,
        code=code,
        services=services,
    )
    if active is None:
        raise errors.ValidationError(
            f"Invalid invoicing.InvoiceSettings document: {code} is not an active currency",
            field_errors=[
                {"field": "base_currency", "message": "enable the currency in Master data"}
            ],
        )
