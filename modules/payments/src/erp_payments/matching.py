"""Bank statement matching and auto-suggestions (issue #61).

The scoring rule is deliberately small and documented: a candidate must
move in the same direction, still have enough unmatched amount, and be
dated within :data:`DATE_WINDOW_DAYS`. Exact amounts score
:data:`SCORE_EXACT_AMOUNT`, a partial remaining amount
:data:`SCORE_PARTIAL_AMOUNT`, a shared non-empty reference
:data:`SCORE_REFERENCE`, and the payment date scores up to
:data:`SCORE_DATE_BASE` (down by :data:`SCORE_DATE_STEP` per day).
Sorted by score then date, then id. Matching locks the payment row first
and then the statement line, the same order cancellation uses, so
concurrent matches on one payment cannot overshoot it and a
match-versus-cancel race serializes. Un-matching clears the link and the
line's locked status. Everything is tenant-scoped.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core import errors
from erp_core.sdk import NOW, update

from erp_payments.documents import PAY, RECEIVE, STATEMENT_LINE_TABLE
from erp_payments.money import DEFAULT_PLACES, round_money, to_decimal

__all__ = [
    "DATE_WINDOW_DAYS",
    "SCORE_DATE_BASE",
    "SCORE_DATE_STEP",
    "SCORE_EXACT_AMOUNT",
    "SCORE_PARTIAL_AMOUNT",
    "SCORE_REFERENCE",
    "currency_places",
    "lines_with_payment",
    "match_score",
    "match_statement_line",
    "payment_from_line",
    "reconciliation_context",
    "reconciliation_summary",
    "refuse_second_payment",
    "unmatch_statement_line",
]

#: How far from a statement line a candidate payment may be dated.
DATE_WINDOW_DAYS: Final = 7
#: Exact remaining amount match.
SCORE_EXACT_AMOUNT: Final = 60
#: Candidate has more remaining amount than the line (partial settlement).
SCORE_PARTIAL_AMOUNT: Final = 45
#: Shared non-empty reference.
SCORE_REFERENCE: Final = 25
#: Same-day date score.
SCORE_DATE_BASE: Final = 15
#: Drop in date score per day away from the line.
SCORE_DATE_STEP: Final = 2


def _normalise_reference(value: object) -> str:
    """Case-folded, whitespace-collapsed reference text."""
    return " ".join(str(value or "").casefold().split())


def match_score(
    *,
    line_date: date,
    line_amount: Decimal,
    line_reference: object,
    payment: dict[str, Any],
    matched_amount: Decimal,
) -> int | None:
    """Score one candidate payment for a statement line (``None`` = no match).

    Direction and remaining amount are hard requirements; the score only
    orders the valid candidates (rule in the module docstring).
    """
    amount = abs(line_amount)
    remaining = to_decimal(payment["amount"]) - matched_amount
    if remaining < amount:
        return None
    if line_amount > 0 and str(payment["payment_type"]) != RECEIVE:
        return None
    if line_amount < 0 and str(payment["payment_type"]) != PAY:
        return None
    score = SCORE_EXACT_AMOUNT if remaining == amount else SCORE_PARTIAL_AMOUNT
    line_ref = _normalise_reference(line_reference)
    payment_ref = _normalise_reference(payment.get("reference"))
    if line_ref and payment_ref and (line_ref in payment_ref or payment_ref in line_ref):
        score += SCORE_REFERENCE
    payment_date = payment["posting_date"]
    if not isinstance(payment_date, date):
        payment_date = date.fromisoformat(str(payment_date))
    days = abs((payment_date - line_date).days)
    if days > DATE_WINDOW_DAYS:
        return None
    score += max(0, SCORE_DATE_BASE - SCORE_DATE_STEP * days)
    return score


async def _matched_totals(
    connection: asyncpg.Connection, *, tenant_id: UUID, payment_ids: list[UUID] | None = None
) -> dict[UUID, Decimal]:
    """Amount already matched to each payment from statement lines."""
    clauses = ["payment_entry IS NOT NULL", "deleted_at IS NULL"]
    params: list[Any] = [tenant_id]
    if payment_ids is not None:
        params.append(payment_ids)
        clauses.append(f"payment_entry = ANY(${len(params)}::uuid[])")
    rows = await connection.fetch(
        "SELECT payment_entry, COALESCE(SUM(matched_amount), 0) AS matched"
        " FROM payments.bank_statement_line"
        f" WHERE tenant_id = $1 AND {' AND '.join(clauses)} GROUP BY payment_entry",
        *params,
    )
    return {UUID(str(row["payment_entry"])): to_decimal(row["matched"]) for row in rows}


async def _candidate_payments(
    connection: asyncpg.Connection, *, tenant_id: UUID, bank_account: UUID, account: UUID
) -> list[dict[str, Any]]:
    rows = await connection.fetch(
        "SELECT id, name, payment_type, party, posting_date, amount, currency_code,"
        " reference, bank_account, payment_account"
        " FROM payments.payment_entry"
        " WHERE tenant_id = $1 AND docstatus = 1 AND status = 'Submitted'"
        " AND deleted_at IS NULL AND (bank_account = $2 OR payment_account = $3)"
        " ORDER BY posting_date DESC, id",
        tenant_id,
        bank_account,
        account,
    )
    return [dict(row) for row in rows]


#: A payment ``p`` that was created from a line and still stands for it. One that
#: another line took, or that was cancelled, does not count. The fingerprint says
#: which line it was: the record may have been deleted and imported again since.
_OPEN_PAYMENT: Final = (
    "p.docstatus IN (0, 1) AND p.deleted_at IS NULL AND NOT EXISTS ("
    " SELECT 1 FROM payments.bank_statement_line other WHERE other.tenant_id = p.tenant_id"
    " AND other.payment_entry = p.id AND other.fingerprint <> p.statement_line_fingerprint"
    " AND other.deleted_at IS NULL)"
)


async def lines_with_payment(
    connection: asyncpg.Connection, *, tenant_id: UUID, statement_id: UUID
) -> int:
    """How many lines of a statement are matched, or had a payment created from them."""
    count = await connection.fetchval(
        "SELECT count(*) FROM payments.bank_statement_line line"
        " WHERE line.tenant_id = $1 AND line.statement = $2 AND line.deleted_at IS NULL"
        " AND (line.payment_entry IS NOT NULL OR EXISTS ("
        " SELECT 1 FROM payments.payment_entry p WHERE p.tenant_id = line.tenant_id"
        f" AND p.statement_line_fingerprint = line.fingerprint AND {_OPEN_PAYMENT}))",
        tenant_id,
        statement_id,
    )
    return int(count)


async def payment_from_line(
    connection: asyncpg.Connection, *, tenant_id: UUID, line_id: UUID
) -> asyncpg.Record | None:
    """``name`` and ``docstatus`` of the payment that was created from a line and stands."""
    return await connection.fetchrow(
        "SELECT p.name, p.docstatus FROM payments.payment_entry p"
        " JOIN payments.bank_statement_line line ON line.tenant_id = p.tenant_id"
        " AND line.fingerprint = p.statement_line_fingerprint"
        f" WHERE p.tenant_id = $1 AND line.id = $2 AND {_OPEN_PAYMENT}"
        " ORDER BY p.docstatus DESC, p.name LIMIT 1",
        tenant_id,
        line_id,
    )


async def refuse_second_payment(
    connection: asyncpg.Connection, *, tenant_id: UUID, line_id: UUID
) -> None:
    """Refuse a statement line that a payment was already created from.

    Under an approval workflow the line stays open until someone matches the
    approved payment, and a second click would pay twice; so would amending a
    cancelled payment that was already replaced. The caller holds the line's lock.
    """
    payment = await payment_from_line(connection, tenant_id=tenant_id, line_id=line_id)
    if payment is None:
        return
    name = str(payment["name"])
    if int(payment["docstatus"]) == 1:
        raise errors.ConflictError(
            f"Payment {name} was already created from this statement line: match it with the"
            " line, or cancel it",
            code="payments.error.payment_exists",
            params={"payment": name},
        )
    raise errors.ConflictError(
        f"Payment {name} for this statement line is still a draft: have it approved or delete it",
        code="payments.error.draft_exists",
        params={"payment": name},
    )


async def reconciliation_context(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    bank_account_id: UUID,
    statement_id: UUID | None = None,
) -> dict[str, Any]:
    """Statement header, lines with suggestions and candidate payments.

    The latest statement for the bank account is used when no statement
    id is given. Every line carries its current match plus the scored
    candidate list (unmatched or partially matched payments).
    """
    bank = await connection.fetchrow(
        "SELECT id, name, bank_name, account, currency_code, active"
        " FROM payments.bank_account"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        bank_account_id,
        tenant_id,
    )
    if bank is None:
        raise errors.NotFound(f"Unknown bank account {bank_account_id} in this tenant")
    if statement_id is None:
        statement = await connection.fetchrow(
            "SELECT * FROM payments.bank_statement"
            " WHERE tenant_id = $1 AND bank_account = $2 AND deleted_at IS NULL"
            " ORDER BY statement_date DESC, created_at DESC LIMIT 1",
            tenant_id,
            bank_account_id,
        )
    else:
        statement = await connection.fetchrow(
            "SELECT * FROM payments.bank_statement"
            " WHERE id = $1 AND tenant_id = $2 AND bank_account = $3 AND deleted_at IS NULL",
            statement_id,
            tenant_id,
            bank_account_id,
        )
    payments = await _candidate_payments(
        connection,
        tenant_id=tenant_id,
        bank_account=bank_account_id,
        account=UUID(str(bank["account"])),
    )
    matched = await _matched_totals(
        connection, tenant_id=tenant_id, payment_ids=[UUID(str(p["id"])) for p in payments]
    )
    lines: list[dict[str, Any]] = []
    if statement is not None:
        rows = await connection.fetch(
            "SELECT * FROM payments.bank_statement_line"
            " WHERE tenant_id = $1 AND statement = $2 AND deleted_at IS NULL"
            " ORDER BY line_date, created_at, id",
            tenant_id,
            statement["id"],
        )
        matched_ids = [
            UUID(str(row["payment_entry"])) for row in rows if row["payment_entry"] is not None
        ]
        name_rows = (
            await connection.fetch(
                "SELECT id, name FROM payments.payment_entry"
                " WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
                tenant_id,
                matched_ids,
            )
            if matched_ids
            else []
        )
        payment_names = {UUID(str(row["id"])): str(row["name"]) for row in name_rows}
        for row in rows:
            line = dict(row)
            line_date = line["line_date"]
            if not isinstance(line_date, date):
                line_date = date.fromisoformat(str(line_date))
            suggestions: list[dict[str, Any]] = []
            if line["payment_entry"] is None:
                for payment in payments:
                    score = match_score(
                        line_date=line_date,
                        line_amount=to_decimal(line["amount"]),
                        line_reference=line["reference"],
                        payment=payment,
                        matched_amount=matched.get(UUID(str(payment["id"])), Decimal(0)),
                    )
                    if score is not None:
                        remaining = to_decimal(payment["amount"]) - matched.get(
                            UUID(str(payment["id"])), Decimal(0)
                        )
                        suggestions.append(
                            {
                                "payment_entry": payment,
                                "score": score,
                                "remaining_amount": format(remaining, "f"),
                            }
                        )

                def _sort_key(item: dict[str, Any]) -> tuple[int, str, str]:
                    payment = item["payment_entry"]
                    if not isinstance(payment, dict):  # pragma: no cover - built above
                        raise errors.IntegrationError("suggestion lacks its payment")
                    return (
                        -int(item["score"]),
                        str(payment["posting_date"]),
                        str(payment["id"]),
                    )

                suggestions.sort(key=_sort_key)
            if line["payment_entry"] is not None:
                line["payment_name"] = payment_names.get(UUID(str(line["payment_entry"])))
            lines.append({**line, "suggestions": suggestions})
    unmatched = sum(
        (abs(to_decimal(line["amount"])) for line in lines if line["payment_entry"] is None),
        Decimal(0),
    )
    return {
        "bank_account": dict(bank),
        "statement": dict(statement) if statement is not None else None,
        "lines": lines,
        "payments": payments,
        "matched_totals": {str(key): format(value, "f") for key, value in matched.items()},
        "unmatched_amount": format(unmatched, "f"),
    }


async def currency_places(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    features: Any,
    services: Any,
    currency: str,
) -> int:
    """Resolve one currency's decimal places through the invoicing seam."""
    service = services.optional("invoicing.invoices") if services is not None else None
    if service is None:
        return DEFAULT_PLACES
    info = await service.currency_info(
        connection, tenant_id=tenant_id, features=features, code=currency, services=services
    )
    return int(info[0]) if info is not None else DEFAULT_PLACES


async def reconciliation_summary(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    context: dict[str, Any],
    features: Any,
    services: Any,
) -> dict[str, Any]:
    """Build the as-of, bank-currency reconciliation summary.

    Transactions with a transaction-currency detail (payments) sum exactly
    in the bank currency; base-only ledger entries (manual journals) are
    converted with one quote at the statement date. When the ledger or a
    required rate is unavailable the GL side is ``None`` with a reason,
    never a misleading zero.
    """
    account = UUID(str(context["bank_account"]["account"]))
    bank_currency = str(context["bank_account"]["currency_code"])
    closing = (
        to_decimal(context["statement"]["closing_balance"])
        if context["statement"] is not None
        else Decimal(0)
    )
    as_of = None
    if context["statement"] is not None:
        raw_as_of = context["statement"].get("period_end") or context["statement"]["statement_date"]
        as_of = raw_as_of if isinstance(raw_as_of, date) else date.fromisoformat(str(raw_as_of))
    places = await currency_places(
        connection,
        tenant_id=tenant_id,
        features=features,
        services=services,
        currency=bank_currency,
    )

    def _money(value: Decimal) -> str:
        return format(round_money(value, places=places), "f")

    posting_service = services.optional("accounting.posting") if services is not None else None
    invoice_service = services.optional("invoicing.invoices") if services is not None else None
    summary: dict[str, Any] = {
        "statement_closing_balance": _money(closing),
        "unmatched_amount": context["unmatched_amount"],
        "currency_code": bank_currency,
        "places": places,
        "as_of": as_of.isoformat() if as_of is not None else None,
        "gl_available": posting_service is not None and invoice_service is not None,
        "gl_balance": None,
        "difference": None,
        "unavailable_reason": None,
    }
    if posting_service is None:
        summary["unavailable_reason"] = "accounting.posting is unavailable"
        return summary
    if invoice_service is None:
        summary["unavailable_reason"] = "invoicing.invoices is unavailable"
        return summary
    if as_of is None:
        return summary
    base = await invoice_service.base_currency(
        connection, tenant_id=tenant_id, services=services, features=features
    )
    if bank_currency == base:
        gl_bank = await posting_service.get_balance_as_of(
            connection, tenant_id=tenant_id, account=account, as_of=as_of
        )
    else:
        quote: Decimal | None = await invoice_service.quote_rate(
            connection,
            tenant_id=tenant_id,
            features=features,
            from_code=bank_currency,
            to_code=base,
            on_date=as_of,
            services=services,
        )
        if quote is None:
            summary["gl_available"] = False
            summary["unavailable_reason"] = "no exchange rate for the statement date"
            return summary
        currency_amount, base_only = await posting_service.get_currency_balance_as_of(
            connection,
            tenant_id=tenant_id,
            account=account,
            as_of=as_of,
            currency=bank_currency,
        )
        gl_bank = currency_amount + base_only / Decimal(str(quote))
    summary["gl_balance"] = _money(gl_bank)
    summary["difference"] = _money(gl_bank - closing)
    return summary


async def match_statement_line(
    connection: asyncpg.Connection,
    *,
    tenant_id: UUID,
    line_id: UUID,
    payment_entry_id: UUID,
) -> dict[str, Any]:
    """Match one line to a submitted payment, locking both rows first."""
    payment = await connection.fetchrow(
        "SELECT * FROM payments.payment_entry"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL FOR NO KEY UPDATE",
        payment_entry_id,
        tenant_id,
    )
    if payment is None:
        raise errors.NotFound(f"Unknown payment {payment_entry_id} in this tenant")
    line = await connection.fetchrow(
        "SELECT * FROM payments.bank_statement_line"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL FOR UPDATE",
        line_id,
        tenant_id,
    )
    if line is None:
        raise errors.NotFound(f"Unknown statement line {line_id} in this tenant")
    if line["payment_entry"] is not None or str(line["status"]) == "Matched":
        raise errors.ValidationError(
            "Invalid match: the statement line is already matched",
            field_errors=[
                {
                    "field": "payment_entry",
                    "code": "payments.error.line_already_matched",
                    "message": "un-match the line first",
                }
            ],
            code="payments.error.line_already_matched",
        )
    if int(payment["docstatus"]) != 1 or str(payment["status"]) != "Submitted":
        raise errors.ValidationError(
            "Invalid match: the payment is not submitted",
            field_errors=[
                {
                    "field": "payment_entry",
                    "code": "payments.error.payment_not_submitted",
                    "message": "submit the payment first",
                }
            ],
            code="payments.error.payment_not_submitted",
        )
    amount = to_decimal(line["amount"])
    if amount > 0 and str(payment["payment_type"]) != RECEIVE:
        raise errors.ValidationError(
            "Invalid match: a deposit matches a Receive payment",
            field_errors=[
                {
                    "field": "payment_entry",
                    "code": "payments.error.direction_mismatch",
                    "message": "choose a Receive payment",
                }
            ],
            code="payments.error.direction_mismatch",
        )
    if amount < 0 and str(payment["payment_type"]) != PAY:
        raise errors.ValidationError(
            "Invalid match: a withdrawal matches a Pay payment",
            field_errors=[
                {
                    "field": "payment_entry",
                    "code": "payments.error.direction_mismatch",
                    "message": "choose a Pay payment",
                }
            ],
            code="payments.error.direction_mismatch",
        )
    bank = await connection.fetchrow(
        "SELECT account FROM payments.bank_account"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL",
        line["bank_account"],
        tenant_id,
    )
    if bank is None:
        raise errors.ValidationError(
            "Invalid match: the statement's bank account is unknown",
            field_errors=[
                {
                    "field": "bank_account",
                    "code": "payments.error.bank_account_unknown",
                    "message": "unknown bank account",
                }
            ],
            code="payments.error.bank_account_unknown",
        )
    linked = (
        payment["bank_account"] is not None and payment["bank_account"] == line["bank_account"]
    ) or payment["payment_account"] == bank["account"]
    if not linked:
        raise errors.ValidationError(
            "Invalid match: the payment uses another bank account",
            field_errors=[
                {
                    "field": "payment_entry",
                    "code": "payments.error.bank_mismatch",
                    "message": "the payment does not use this bank account",
                }
            ],
            code="payments.error.bank_mismatch",
        )
    if str(payment["currency_code"]).upper() != str(line["currency_code"]).upper():
        raise errors.ValidationError(
            "Invalid match: the payment and the statement line use different currencies",
            field_errors=[
                {
                    "field": "payment_entry",
                    "code": "payments.error.currency_mismatch",
                    "message": "currencies must match",
                }
            ],
            code="payments.error.currency_mismatch",
        )
    matched = await _matched_totals(connection, tenant_id=tenant_id, payment_ids=[payment_entry_id])
    already = matched.get(payment_entry_id, Decimal(0))
    if already + abs(amount) > to_decimal(payment["amount"]):
        raise errors.ValidationError(
            "Invalid match: the payment is already fully matched",
            field_errors=[
                {
                    "field": "payment_entry",
                    "code": "payments.error.payment_exhausted",
                    "message": "the payment amount is used up",
                }
            ],
            code="payments.error.payment_exhausted",
        )
    row = await update(
        connection,
        STATEMENT_LINE_TABLE,
        line_id,
        {
            "payment_entry": payment_entry_id,
            "status": "Matched",
            "matched_amount": abs(amount),
            "modified_at": NOW,
        },
        tenant_id=tenant_id,
    )
    if row is None:  # pragma: no cover - the row was locked above
        raise errors.IntegrationError(f"statement line {line_id} vanished during match")
    return dict(row)


async def unmatch_statement_line(
    connection: asyncpg.Connection, *, tenant_id: UUID, line_id: UUID
) -> dict[str, Any]:
    """Clear one line's match (idempotent for an already unmatched line)."""
    line = await connection.fetchrow(
        "SELECT * FROM payments.bank_statement_line"
        " WHERE id = $1 AND tenant_id = $2 AND deleted_at IS NULL FOR UPDATE",
        line_id,
        tenant_id,
    )
    if line is None:
        raise errors.NotFound(f"Unknown statement line {line_id} in this tenant")
    if line["payment_entry"] is None:
        return dict(line)
    row = await update(
        connection,
        STATEMENT_LINE_TABLE,
        line_id,
        {
            "payment_entry": None,
            "status": "Unmatched",
            "matched_amount": 0,
            "modified_at": NOW,
        },
        tenant_id=tenant_id,
    )
    if row is None:  # pragma: no cover - the row was locked above
        raise errors.IntegrationError(f"statement line {line_id} vanished during match")
    return dict(row)
