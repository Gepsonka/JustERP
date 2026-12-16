"""CSV bank-statement import (issue #61).

This is the shipped importer, deliberately module-local: the kernel's
`import_export` module maps flat columns onto one entity through the
generic write path, while a statement is one batch plus signed lines with
their own fingerprints. `parse_statement_csv` is the documented seam for
MT940, CAMT.053 and OFX: a future parser returns the same
:class:`ParsedStatement` and the import orchestration does not change.
Manual line entry through the generic API always works, so a build with
no import module still reconciles.

Money is parsed with explicit decimal and thousands separators; any
ambiguous, malformed or over-precise cell is refused with its row number
instead of being silently reinterpreted. The file hash normalizes line
endings, and line fingerprints exclude the statement so a re-export with
overlapping dates skips the transactions already imported for that bank
account.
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

from erp_core import errors
from erp_core.naming import allocate_name
from erp_core.sdk import create_document, raw_write, read_document

from erp_payments.documents import (
    BANK_ACCOUNT,
    BANK_STATEMENT,
    STATEMENT_LINE_TABLE,
    statement_fingerprint,
)
from erp_payments.money import DEFAULT_PLACES, MAX_AMOUNT

__all__ = [
    "MAX_IMPORT_BYTES",
    "MAX_IMPORT_ROWS",
    "ImportResult",
    "ParsedLine",
    "ParsedStatement",
    "import_statement",
    "parse_statement_csv",
]

#: Mapping keys a CSV import must name.
REQUIRED_COLUMNS: Final = ("date", "description", "amount")
OPTIONAL_COLUMNS: Final = ("reference",)

#: Import limits (documented in the user/admin guide).
MAX_IMPORT_ROWS: Final = 1000
MAX_IMPORT_BYTES: Final = 2_000_000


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


def normalize_csv_text(csv_text: str) -> str:
    """Normalize line endings and a BOM so the same content hashes alike."""
    return csv_text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")


def _validate_separators(decimal_separator: str, thousands_separator: str) -> None:
    """Validate the per-file separator configuration exactly once."""
    for separator in (decimal_separator, thousands_separator):
        if len(separator) != 1 or separator.isdigit() or separator in "-+()":
            raise errors.ValidationError(
                "Invalid statement import: bad separator",
                field_errors=[{"field": "separators", "message": "use one non-digit character"}],
            )
    if decimal_separator == thousands_separator:
        raise errors.ValidationError(
            "Invalid statement import: decimal and thousands separators match",
            field_errors=[{"field": "separators", "message": "choose two different characters"}],
        )


def _parse_amount(
    raw: str,
    *,
    row: int,
    decimal_separator: str,
    thousands_separator: str,
    max_places: int,
) -> Decimal:
    """Parse a signed money cell with explicit separators."""
    text = raw.strip()
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1].strip()
    if text in ("", "+", "-"):
        raise _row_error(row, "amount", f"amount {raw!r} is empty")
    allowed = set("0123456789+-()")
    allowed.update({decimal_separator, thousands_separator})
    if thousands_separator == " ":
        allowed.add(" ")
    if any(character not in allowed for character in text):
        raise _row_error(row, "amount", f"amount {raw!r} contains non-numeric characters")
    if text.count(decimal_separator) > 1:
        raise _row_error(row, "amount", f"amount {raw!r} has more than one decimal separator")
    integer_part, _, fraction_part = text.partition(decimal_separator)
    if thousands_separator in fraction_part:
        raise _row_error(
            row, "amount", f"amount {raw!r} has a thousands separator after the decimal"
        )
    integer_part = text.split(decimal_separator, 1)[0]
    if thousands_separator in integer_part:
        groups = integer_part.split(thousands_separator)
        first = groups[0].lstrip("+-")
        if (
            not first.isdigit()
            or not 1 <= len(first) <= 3
            or any(len(group) != 3 or not group.isdigit() for group in groups[1:])
        ):
            raise _row_error(row, "amount", f"amount {raw!r} has malformed thousands groups")
    text = text.replace(thousands_separator, "")
    text = text.replace(" ", "")
    text = text.replace(decimal_separator, ".")
    text = text.removeprefix("+")
    try:
        amount = Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise _row_error(row, "amount", f"amount {raw!r} is not numeric") from exc
    if not amount.is_finite() or amount == 0 or abs(amount) >= MAX_AMOUNT:
        raise _row_error(row, "amount", "amount must be finite and non-zero")
    exponent = amount.as_tuple().exponent
    if not isinstance(exponent, int) or -exponent > max_places:
        raise _row_error(row, "amount", f"amount has more than {max_places} decimal places")
    if negative:
        amount = -abs(amount)
    return amount


def _row_error(row: int, field: str, message: str) -> errors.ValidationError:
    """A row-numbered statement import error."""
    return errors.ValidationError(
        f"Invalid statement row {row}: {message}",
        field_errors=[{"field": f"rows[{row}].{field}", "message": message}],
    )


def _parse_date(raw: str, *, row: int, fmt: str) -> date:
    """Parse a statement date with the requested format."""
    text = raw.strip()
    try:
        return datetime.strptime(text, fmt).date()
    except ValueError as exc:
        raise _row_error(row, "date", f"date {raw!r} does not match {fmt}") from exc


def parse_statement_csv(
    *,
    csv_text: str,
    mapping: dict[str, str],
    delimiter: str = ",",
    date_format: str = "%Y-%m-%d",
    decimal_separator: str = ".",
    thousands_separator: str = ",",
    max_places: int = DEFAULT_PLACES,
) -> ParsedStatement:
    """Parse a mapped CSV into signed statement lines.

    ``mapping`` maps canonical names (``date``, ``description``,
    ``amount``, optional ``reference``) to the file's column headers.
    The source hash covers the normalized file text, so importing the same
    file twice is idempotent. Lines are returned in file order; identical
    rows stay distinct through the per-file occurrence counter used when
    they are stored.
    """
    if len(csv_text.encode("utf-8")) > MAX_IMPORT_BYTES:
        raise errors.ValidationError(
            f"Invalid statement import: the file is larger than {MAX_IMPORT_BYTES} bytes",
            field_errors=[{"field": "csv", "message": "file is too large"}],
        )
    _validate_separators(decimal_separator, thousands_separator)
    missing = [name for name in REQUIRED_COLUMNS if not mapping.get(name)]
    if missing:
        raise errors.ValidationError(
            "Invalid statement import: missing column mapping",
            field_errors=[{"field": "mapping", "message": f"map {', '.join(missing)}"}],
        )
    normalized = normalize_csv_text(csv_text)
    reader = csv.DictReader(io.StringIO(normalized), delimiter=delimiter)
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
        if len(lines) >= MAX_IMPORT_ROWS:
            raise errors.ValidationError(
                f"Invalid statement import: at most {MAX_IMPORT_ROWS} rows",
                field_errors=[{"field": "csv", "message": f"limit {MAX_IMPORT_ROWS} rows"}],
            )
        raw_date = row.get(mapping["date"]) or ""
        raw_description = row.get(mapping["description"]) or ""
        raw_amount = row.get(mapping["amount"]) or ""
        if not raw_description.strip():
            raise _row_error(row_number, "description", "description is empty")
        reference = None
        column = mapping.get("reference")
        if column is not None:
            value = (row.get(column) or "").strip()
            reference = value or None
        lines.append(
            ParsedLine(
                line_date=_parse_date(raw_date, row=row_number, fmt=date_format),
                description=" ".join(raw_description.split()),
                amount=_parse_amount(
                    raw_amount,
                    row=row_number,
                    decimal_separator=decimal_separator,
                    thousands_separator=thousands_separator,
                    max_places=max_places,
                ),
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
        source_hash=hashlib.sha256(normalized.encode("utf-8")).hexdigest(),
    )


async def import_statement(
    engine: Any,
    *,
    bank_account_id: UUID,
    statement_date: date,
    opening_balance: Decimal | None,
    closing_balance: Decimal,
    csv_text: str,
    mapping: dict[str, str],
    delimiter: str = ",",
    date_format: str = "%Y-%m-%d",
    decimal_separator: str = ".",
    thousands_separator: str = ",",
    max_places: int = DEFAULT_PLACES,
    source_file_name: str | None = None,
    period_start: date | None = None,
    period_end: date | None = None,
) -> ImportResult:
    """Import one CSV batch idempotently and return its statement.

    The statement row is created through the generic write path (grants,
    validation, naming, audit), its lines directly in the same
    transaction, and the same bank account + normalized file hash returns
    the existing statement instead of a duplicate. Lines already imported
    for the bank account are skipped even when they arrive in another
    overlapping statement.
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
        decimal_separator=decimal_separator,
        thousands_separator=thousands_separator,
        max_places=max_places,
    )
    tenant_id = engine.tenant_id
    connection = engine.tx.connection
    # Serialize every import into one bank account, not only identical files:
    # two overlapping re-exports must not race their fingerprint checks.
    lock_key = f"payments:statement:{tenant_id}:{bank_account_id}"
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
        "opening_balance": format(
            opening_balance if opening_balance is not None else Decimal(0), "f"
        ),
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
    existing_rows = await connection.fetch(
        "SELECT fingerprint FROM payments.bank_statement_line"
        " WHERE tenant_id = $1 AND bank_account = $2 AND deleted_at IS NULL",
        tenant_id,
        bank_account_id,
    )
    taken = {str(row["fingerprint"]) for row in existing_rows}
    occurrences: dict[tuple[Any, ...], int] = {}
    fresh: list[tuple[str, ParsedLine, str]] = []
    for line in parsed.lines:
        key = (line.line_date, line.description, line.amount, line.reference)
        occurrence = occurrences.get(key, 0)
        occurrences[key] = occurrence + 1
        fingerprint = statement_fingerprint(
            bank_account=bank_account_id,
            line_date=line.line_date,
            description=line.description,
            amount=line.amount,
            reference=line.reference,
            occurrence=occurrence,
        )
        if fingerprint in taken:
            continue
        taken.add(fingerprint)
        line_name = await allocate_name(connection, tenant_id=tenant_id, series="BSL-.YYYY.-.#####")
        fresh.append((line_name, line, fingerprint))
    created = 0
    if fresh:
        # One statement for the whole file. The dedup conflict target is a
        # partial unique index (live rows only), which the write API cannot
        # name, hence raw_write; a concurrent import of the same rows loses.
        inserted = await raw_write(
            connection,
            STATEMENT_LINE_TABLE,
            "INSERT INTO payments.bank_statement_line"
            " (tenant_id, name, bank_account, statement, line_date, description,"
            "  amount, currency_code, reference, status, fingerprint,"
            "  owner_id, created_by, modified_by)"
            " SELECT $1::uuid, l.name, $2::uuid, $3::uuid, l.line_date, l.description,"
            "  l.amount, $4::text, l.reference, 'Unmatched', l.fingerprint,"
            "  $5::uuid, $5::uuid, $5::uuid"
            " FROM unnest($6::text[], $7::date[], $8::text[], $9::numeric[], $10::text[],"
            "  $11::text[]) AS l(name, line_date, description, amount, reference, fingerprint)"
            " ON CONFLICT (tenant_id, bank_account, fingerprint)"
            " WHERE deleted_at IS NULL DO NOTHING"
            " RETURNING *",
            tenant_id,
            bank_account_id,
            statement_id,
            currency,
            engine.user_id,
            [name for name, _, _ in fresh],
            [line.line_date for _, line, _ in fresh],
            [line.description for _, line, _ in fresh],
            [line.amount for _, line, _ in fresh],
            [line.reference for _, line, _ in fresh],
            [fingerprint for _, _, fingerprint in fresh],
            op="insert",
            tenant_id=tenant_id,
        )
        created = len(inserted)
    return ImportResult(statement=statement, created=True, line_count=created)
