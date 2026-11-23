"""CSV bank-statement import (issue #61).

This is the shipped importer, deliberately module-local: the kernel's
`import_export` module maps flat columns onto one entity through the
generic write path, while a statement is one batch plus signed lines with
their own fingerprints. `parse_statement_csv` is the documented seam for
MT940, CAMT.053 and OFX: a future parser returns the same
:class:`ParsedStatement` and the import orchestration does not change.
Manual line entry through the generic API always works, so a build with
no import module still reconciles.
"""

from __future__ import annotations

import csv
import hashlib
import io
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID

from erp_api.resource.read import read_document
from erp_api.resource.write import create_document
from erp_core import errors
from erp_core.naming import allocate_name

from erp_payments.documents import (
    BANK_ACCOUNT,
    BANK_STATEMENT,
    statement_fingerprint,
)
from erp_payments.money import MAX_AMOUNT

__all__ = [
    "ImportResult",
    "ParsedLine",
    "ParsedStatement",
    "import_statement",
    "parse_statement_csv",
]

#: Mapping keys a CSV import must name.
REQUIRED_COLUMNS: Final = ("date", "description", "amount")
OPTIONAL_COLUMNS: Final = ("reference",)


@dataclass(frozen=True, slots=True)
class ParsedLine:
    """One parsed statement row before it is stored."""

    line_date: date
    description: str
    amount: Decimal
    reference: str | None


@dataclass(frozen=True, slots=True)
class ParsedStatement:
    """A parsed statement file, ready for the import orchestration."""

    lines: tuple[ParsedLine, ...]
    source_hash: str


@dataclass(frozen=True, slots=True)
class ImportResult:
    """Outcome of one statement import."""

    statement: dict[str, Any]
    created: bool
    line_count: int


def _parse_amount(raw: str, *, row: int) -> Decimal:
    """Parse a signed money cell (parentheses mean negative)."""
    text = raw.strip()
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1]
    cleaned = []
    for char in text:
        if char.isdigit() or char in ".-+":
            cleaned.append(char)
        elif char in " ,\u00a0":
            continue
        else:
            # Currency symbols and letters are decoration around the number.
            continue
    candidate = "".join(cleaned)
    if candidate.count(",") == 1 and "." not in candidate:
        candidate = candidate.replace(",", ".")
    else:
        candidate = candidate.replace(",", "")
    try:
        amount = Decimal(candidate)
    except (InvalidOperation, ValueError) as exc:
        raise errors.ValidationError(
            f"Invalid statement row {row}: amount {raw!r} is not numeric",
            field_errors=[{"field": f"rows[{row}].amount", "message": "must be numeric"}],
        ) from exc
    if not amount.is_finite() or amount == 0 or abs(amount) >= MAX_AMOUNT:
        raise errors.ValidationError(
            f"Invalid statement row {row}: amount must be finite and non-zero",
            field_errors=[{"field": f"rows[{row}].amount", "message": "must be non-zero"}],
        )
    return -abs(amount) if negative and amount > 0 else amount


def _parse_date(raw: str, *, row: int, fmt: str) -> date:
    """Parse a statement date with the requested format."""
    text = raw.strip()
    try:
        return datetime.strptime(text, fmt).date()
    except ValueError as exc:
        raise errors.ValidationError(
            f"Invalid statement row {row}: date {raw!r} does not match {fmt}",
            field_errors=[{"field": f"rows[{row}].date", "message": f"must match {fmt}"}],
        ) from exc


def parse_statement_csv(
    *,
    csv_text: str,
    mapping: dict[str, str],
    delimiter: str = ",",
    date_format: str = "%Y-%m-%d",
) -> ParsedStatement:
    """Parse a mapped CSV into signed statement lines.

    ``mapping`` maps canonical names (``date``, ``description``,
    ``amount``, optional ``reference``) to the file's column headers. The
    source hash covers the file bytes, so importing the same file twice
    is idempotent. Lines are returned in file order; identical rows stay
    distinct through the per-file occurrence counter used when they are
    stored.
    """
    missing = [name for name in REQUIRED_COLUMNS if not mapping.get(name)]
    if missing:
        raise errors.ValidationError(
            "Invalid statement import: missing column mapping",
            field_errors=[{"field": "mapping", "message": f"map {', '.join(missing)}"}],
        )
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")), delimiter=delimiter)
    if reader.fieldnames is None:
        raise errors.ValidationError(
            "Invalid statement import: the file has no header row",
            field_errors=[{"field": "csv", "message": "missing header row"}],
        )
    for canonical in (*REQUIRED_COLUMNS, *OPTIONAL_COLUMNS):
        header = mapping.get(canonical)
        if header is not None and header not in reader.fieldnames:
            raise errors.ValidationError(
                f"Invalid statement import: column {header!r} is not in the file",
                field_errors=[
                    {"field": "mapping", "message": f"{canonical} names a missing column"}
                ],
            )
    lines: list[ParsedLine] = []
    for row_number, row in enumerate(reader, start=2):
        if not any((value or "").strip() for value in row.values()):
            continue
        raw_date = row.get(mapping["date"]) or ""
        raw_description = row.get(mapping["description"]) or ""
        raw_amount = row.get(mapping["amount"]) or ""
        if not raw_description.strip():
            raise errors.ValidationError(
                f"Invalid statement row {row_number}: description is empty",
                field_errors=[
                    {"field": f"rows[{row_number}].description", "message": "is required"}
                ],
            )
        reference = None
        column = mapping.get("reference")
        if column is not None:
            value = (row.get(column) or "").strip()
            reference = value or None
        lines.append(
            ParsedLine(
                line_date=_parse_date(raw_date, row=row_number, fmt=date_format),
                description=" ".join(raw_description.split()),
                amount=_parse_amount(raw_amount, row=row_number),
                reference=reference,
            )
        )
    if not lines:
        raise errors.ValidationError(
            "Invalid statement import: the file has no rows",
            field_errors=[{"field": "csv", "message": "at least one statement line is required"}],
        )
    return ParsedStatement(
        lines=tuple(lines),
        source_hash=hashlib.sha256(csv_text.encode("utf-8")).hexdigest(),
    )


async def import_statement(
    engine: Any,
    *,
    bank_account_id: UUID,
    statement_date: date,
    opening_balance: Decimal,
    closing_balance: Decimal,
    csv_text: str,
    mapping: dict[str, str],
    delimiter: str = ",",
    date_format: str = "%Y-%m-%d",
    source_file_name: str | None = None,
    period_start: date | None = None,
    period_end: date | None = None,
) -> ImportResult:
    """Import one CSV batch idempotently and return its statement.

    The statement row is created through the generic write path (grants,
    validation, naming, audit), its lines directly in the same
    transaction (they are an import detail), and the same bank account +
    file hash returns the existing statement instead of a duplicate.
    """
    bank = await read_document(engine, BANK_ACCOUNT, bank_account_id)
    if not bool(bank.get("active")):
        raise errors.ValidationError(
            "Invalid statement import: the bank account is inactive",
            field_errors=[{"field": "bank_account", "message": "enable the bank account first"}],
        )
    parsed = parse_statement_csv(
        csv_text=csv_text,
        mapping=mapping,
        delimiter=delimiter,
        date_format=date_format,
    )
    tenant_id = engine.tenant_id
    connection = engine.tx.connection
    lock_key = f"payments:statement:{tenant_id}:{bank_account_id}:{parsed.source_hash}"
    await connection.fetchval("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", lock_key)
    existing = await connection.fetchrow(
        "SELECT * FROM payments.bank_statement"
        " WHERE tenant_id = $1 AND bank_account = $2 AND source_hash = $3"
        " AND deleted_at IS NULL",
        tenant_id,
        bank_account_id,
        parsed.source_hash,
    )
    if existing is not None:
        count = await connection.fetchval(
            "SELECT count(*) FROM payments.bank_statement_line"
            " WHERE tenant_id = $1 AND statement = $2 AND deleted_at IS NULL",
            tenant_id,
            existing["id"],
        )
        return ImportResult(statement=dict(existing), created=False, line_count=int(count))
    currency = str(bank.get("currency_code") or "USD")
    statement_values: dict[str, Any] = {
        "bank_account": str(bank_account_id),
        "statement_date": statement_date.isoformat(),
        "opening_balance": format(opening_balance, "f"),
        "closing_balance": format(closing_balance, "f"),
        "currency_code": currency,
        "source_hash": parsed.source_hash,
    }
    if period_start is not None:
        statement_values["period_start"] = period_start.isoformat()
    if period_end is not None:
        statement_values["period_end"] = period_end.isoformat()
    if source_file_name is not None:
        statement_values["source_file_name"] = source_file_name
    statement = await create_document(engine, BANK_STATEMENT, statement_values)
    statement_id = UUID(str(statement["id"]))
    occurrences: dict[tuple[Any, ...], int] = {}
    created = 0
    for line in parsed.lines:
        key = (
            line.line_date,
            line.description,
            line.amount,
            line.reference,
        )
        occurrence = occurrences.get(key, 0)
        occurrences[key] = occurrence + 1
        fingerprint = statement_fingerprint(
            bank_account=bank_account_id,
            statement=statement_id,
            line_date=line.line_date,
            description=line.description,
            amount=line.amount,
            reference=line.reference,
            occurrence=occurrence,
        )
        name = await allocate_name(connection, tenant_id=tenant_id, series="BSL-.YYYY.-.#####")
        row = await connection.fetchrow(
            "INSERT INTO payments.bank_statement_line"
            " (tenant_id, name, bank_account, statement, line_date, description,"
            "  amount, currency_code, reference, status, fingerprint,"
            "  owner_id, created_by, modified_by)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, 'Unmatched', $10, $11, $11, $11)"
            " ON CONFLICT (tenant_id, statement, fingerprint)"
            " WHERE deleted_at IS NULL DO NOTHING"
            " RETURNING id",
            tenant_id,
            name,
            bank_account_id,
            statement_id,
            line.line_date,
            line.description,
            line.amount,
            currency,
            line.reference,
            fingerprint,
            engine.user_id,
        )
        if row is not None:
            created += 1
    return ImportResult(statement=statement, created=True, line_count=created)
