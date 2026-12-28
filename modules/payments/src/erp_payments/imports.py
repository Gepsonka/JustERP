"""CSV bank-statement import (issue #61).

This is the shipped importer, deliberately module-local: the kernel's
`import_export` module maps flat columns onto one entity through the
generic write path, while a statement is one batch plus signed lines with
their own fingerprints. `parse_statement_csv` is the documented seam for
MT940, CAMT.053 and OFX: a future parser returns the same
:class:`ParsedStatement` and the import orchestration does not change.
Manual line entry through the generic API always works, so a build with
no import module still reconciles.

Money and dates are read the way the caller says the file writes them, or the way
that the file itself proves (:mod:`erp_core.sdk.written`). Any other, malformed or
over-precise cell is refused with its row number instead of being silently
reinterpreted, and so is a file that can be read in more than one way. The file hash normalizes line
endings, and line fingerprints exclude the statement so a re-export with
overlapping dates skips the transactions already imported for that bank
account. A statement that was read in the wrong way can be replaced, as long as
no line of it has a payment (:mod:`erp_payments.statements`).
"""

from __future__ import annotations

import csv
import hashlib
import io
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final, Literal
from uuid import UUID

from erp_core import errors
from erp_core.naming import allocate_name
from erp_core.sdk import create_document, delete_document, read_document, upsert_many
from erp_core.sdk.written import (
    DATE_ORDERS,
    DECIMAL_SIGNS,
    DateOrder,
    DecimalSign,
    csv_delimiter,
    cut_decimals,
    read_amount,
    read_date,
    read_number,
)

from erp_payments import matching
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
    "Reading",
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
class Reading:
    """A value of the file that is another one in another way of writing, and how it was read."""

    field: Literal["date", "amount"]
    row: int
    written: str
    value: str


@dataclass(frozen=True, slots=True)
class ParsedStatement:
    """A parsed statement file, ready for the import orchestration.

    ``readings`` has the first date and the first amount that could have been
    read differently. One mistyped value can prove the wrong way for a whole
    file, so the person must see what became of the others.
    """

    lines: tuple[ParsedLine, ...]
    source_hash: str
    readings: tuple[Reading, ...] = ()


@dataclass(frozen=True, slots=True)
class ImportResult:
    """Outcome of one statement import.

    Without ``created`` the file was imported before and ``statement`` is the
    one it made then; ``lines_with_payment`` of its lines keep it from being replaced.
    """

    statement: dict[str, Any]
    created: bool
    line_count: int
    lines_with_payment: int = 0
    readings: tuple[Reading, ...] = ()


def normalize_csv_text(csv_text: str) -> str:
    """Normalize line endings and a BOM so the same content hashes alike."""
    return csv_text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")


def _way_shown[Way](
    field: str,
    cells: list[tuple[int, str]],
    read: Callable[[str, Way], object],
    ways: tuple[Way, ...],
) -> Way | None:
    """The way of writing that the values of the file prove, or a refusal.

    ``None`` if no value depends on it. A value that fits no way is left to its row.
    """
    left = frozenset(ways)
    fitting: list[tuple[int, str, dict[Way, object]]] = []
    for row, raw in cells:
        meanings = _meanings(raw, read, ways)
        if meanings:
            fitting.append((row, raw, meanings))
            left &= meanings.keys()
    if not left:
        row, raw, other_row, other = next(
            (row, raw, other_row, other)
            for row, raw, one in fitting
            for other_row, other, two in fitting
            if not one.keys() & two.keys()
        )
        raise _row_error(
            row,
            field,
            raw,
            f"and {other!r} in row {other_row} are written in two ways",
            reason="two_ways",
            other=other.strip(),
            other_row=str(other_row),
        )
    for row, raw, meanings in fitting:
        if len({meanings[way] for way in left}) > 1:
            raise _row_error(row, field, raw, "can be read in two ways", reason="undecided")
    return next(way for way in ways if way in left) if fitting else None


def _meanings[Way](
    raw: str, read: Callable[[str, Way], object], ways: tuple[Way, ...]
) -> dict[Way, object]:
    """What ``raw`` means in each way that it can be read."""
    found = {}
    for way in ways:
        with suppress(ValueError):
            found[way] = read(raw, way)
    return found


def _names_currency(raw: str, sign: DecimalSign) -> bool:
    try:
        return read_amount(raw, sign)[1] is not None
    except ValueError:
        return False


def _parse_amount(raw: str, *, row: int, sign: DecimalSign | None, max_places: int) -> Decimal:
    """Parse a signed money cell; ``sign`` is what the file puts before the decimals."""
    try:
        amount = read_number(raw, sign)
    except ValueError as exc:
        if any(_names_currency(raw, sign) for sign in DECIMAL_SIGNS):
            raise _row_error(row, "amount", raw, "names a currency", reason="currency") from exc
        raise _row_error(row, "amount", raw, "is not written as chosen") from exc
    if amount == 0 or abs(amount) >= MAX_AMOUNT:
        raise _row_error(row, "amount", raw, "must be finite and non-zero", reason="size")
    exponent = amount.as_tuple().exponent
    if not isinstance(exponent, int) or -exponent > max_places:
        raise _row_error(
            row, "amount", raw, f"has more than {max_places} decimal places", reason="places"
        )
    return amount


def _row_error(
    row: int, field: str, raw: str, problem: str, *, reason: str = "unreadable", **more: str
) -> errors.ValidationError:
    """A row-numbered statement import error; ``raw`` is what the file has there.

    Without ``field_errors``: the dialog would add them to the translated
    sentence, which names the row and the value already.
    """
    return errors.ValidationError(
        f"Invalid statement row {row}: {field} {raw!r} {problem}",
        code=f"payments.import.{field}_{reason}",
        params={"row": str(row), "value": raw.strip(), **more},
    )


def _parse_date(raw: str, *, row: int, order: DateOrder | None) -> date:
    """Parse a statement date; ``order`` is which part of it comes first."""
    try:
        return read_date(raw, order)
    except ValueError as exc:
        raise _row_error(row, "date", raw, "is not written as chosen") from exc


def _parse_description(raw: str, *, row: int) -> str:
    if not raw.strip():
        raise _row_error(row, "description", raw, "is empty", reason="empty")
    return " ".join(raw.split())


def _refused(problem: str, code: str, **params: Any) -> errors.ValidationError:
    """An error of the whole file, for the dialog as :func:`_row_error`."""
    return errors.ValidationError(
        f"Invalid statement import: {problem}", code=f"payments.import.{code}", params=params
    )


type _Rows = list[tuple[int, list[str]]]


def _table(normalized: str, delimiter: str) -> tuple[list[str], _Rows]:
    """The headings, and the rows below that are not empty by their number in the file."""
    grid = csv.reader(io.StringIO(normalized), delimiter=delimiter)
    try:
        filled = [
            (number, cells)
            for number, cells in enumerate(grid, start=1)
            if any(cell.strip() for cell in cells)
        ]
    except csv.Error as exc:
        raise _refused(f"the file is no CSV ({exc})", "no_csv") from exc
    if not filled:
        raise _refused("the file has no header row", "no_heading")
    (_, heading), *rows = filled
    for number, cells in rows:
        if len(cells) > len(heading):  # An unquoted 1234,56 in a file with commas is two cells.
            raise errors.ValidationError(
                f"Invalid statement row {number}: it has more cells than the header",
                code="payments.import.too_many_cells",
                params={"row": str(number)},
            )
        cells.extend([""] * (len(heading) - len(cells)))
    if len(rows) > MAX_IMPORT_ROWS:
        raise _refused(f"at most {MAX_IMPORT_ROWS} rows", "too_many_rows", count=MAX_IMPORT_ROWS)
    if not rows:
        raise _refused("the file has no rows", "no_rows")
    return heading, rows


def _positions(heading: list[str], mapping: dict[str, str]) -> dict[str, int]:
    """In which cell of a row each mapped field is."""
    found = {}
    for canonical in (*REQUIRED_COLUMNS, *OPTIONAL_COLUMNS):
        name = mapping.get(canonical)
        if not name:
            continue
        if name not in heading:
            raise _refused(f"column {name!r} is not in the file", "column_missing", column=name)
        if heading.count(name) > 1:
            raise _refused(f"column {name!r} is in the file twice", "column_twice", column=name)
        found[canonical] = heading.index(name)
    return found


def _refuse_cut_amounts(rows: _Rows, position: int) -> None:
    """Refuse a file with commas between the cells that may have cut ``1234,56`` in two."""
    pairs = [(cells[position], (cells[position + 1 :] or [""])[0]) for _, cells in rows]
    cut = cut_decimals(pairs)
    if cut is None:
        return
    (one, two), (row, _) = pairs[cut], rows[cut]
    raise _row_error(
        row, "amount", one, f"may be the first half of '{one},{two}'", reason="cut", next=two
    )


def _reading[Way](
    field: Literal["date", "amount"],
    cells: Sequence[tuple[int, str]],
    read: Callable[[str, Way], object],
    ways: tuple[Way, ...],
    way: Way | None,
) -> list[Reading]:
    """The first value that means something else in another way, and what it means in ``way``."""
    for row, raw in cells:
        meanings = _meanings(raw, read, ways)
        if way in meanings and len(set(meanings.values())) > 1:
            return [Reading(field, row, raw.strip(), str(meanings[way]))]
    return []


def parse_statement_csv(
    *,
    csv_text: str,
    mapping: dict[str, str],
    delimiter: str | None = None,
    date_order: DateOrder | None = None,
    decimal_sign: DecimalSign | None = None,
    max_places: int = DEFAULT_PLACES,
) -> ParsedStatement:
    """Parse a mapped CSV into signed statement lines.

    ``mapping`` maps canonical names (``date``, ``description``,
    ``amount``, optional ``reference``) to the file's column headers.
    Without a ``delimiter`` the file shows it. Without a ``date_order`` or a
    ``decimal_sign`` the values must prove it: one of them can be read in one way
    only, and it counts for all. A file that leaves it open is refused, and so is
    one where a comma may have cut the amounts, unless ``decimal_sign`` is a point.
    The source hash covers the normalized file text, so importing the same
    file twice is idempotent. Lines are returned in file order; identical
    rows stay distinct through the per-file occurrence counter used when
    they are stored.
    """
    if len(csv_text.encode("utf-8")) > MAX_IMPORT_BYTES:
        raise _refused(
            f"the file is larger than {MAX_IMPORT_BYTES} bytes",
            "too_large",
            megabytes=MAX_IMPORT_BYTES // 1_000_000,
        )
    if not all(mapping.get(name) for name in REQUIRED_COLUMNS):
        raise _refused("missing column mapping", "column_not_named")
    normalized = normalize_csv_text(csv_text)
    delimiter = delimiter or csv_delimiter(normalized)
    heading, rows = _table(normalized, delimiter)
    position = _positions(heading, mapping)
    if delimiter == "," and decimal_sign != ".":
        _refuse_cut_amounts(rows, position["amount"])
    dates = [(number, cells[position["date"]]) for number, cells in rows]
    amounts = [(number, cells[position["amount"]]) for number, cells in rows]
    if date_order is None:
        date_order = _way_shown("date", dates, read_date, DATE_ORDERS)
    if decimal_sign is None:
        decimal_sign = _way_shown("amount", amounts, read_number, DECIMAL_SIGNS)
    reference = position.get("reference")
    lines = [
        ParsedLine(
            description=_parse_description(cells[position["description"]], row=number),
            line_date=_parse_date(cells[position["date"]], row=number, order=date_order),
            amount=_parse_amount(
                cells[position["amount"]], row=number, sign=decimal_sign, max_places=max_places
            ),
            reference=None if reference is None else cells[reference].strip() or None,
        )
        for number, cells in rows
    ]
    return ParsedStatement(
        lines=tuple(lines),
        source_hash=hashlib.sha256(normalized.encode("utf-8")).hexdigest(),
        readings=(
            *_reading("date", dates, read_date, DATE_ORDERS, date_order),
            *_reading("amount", amounts, read_number, DECIMAL_SIGNS, decimal_sign),
        ),
    )


async def _remove_replaced(engine: Any, statement_id: UUID, *, bank_account_id: UUID) -> None:
    """Delete the statement that an import takes the place of, with its lines."""
    try:
        replaced = await read_document(engine, BANK_STATEMENT, statement_id)
    except errors.NotFound as exc:
        raise errors.NotFound(
            f"The statement to replace is gone: {statement_id}",
            code="payments.error.statement_gone",
        ) from exc
    if str(replaced["bank_account"]) != str(bank_account_id):
        raise errors.ValidationError(
            "Invalid statement import: the statement to replace is of another bank account",
            field_errors=[{"field": "replaces", "message": "must be of the same bank account"}],
        )
    await delete_document(engine, BANK_STATEMENT, statement_id, {"version": replaced["version"]})


async def import_statement(
    engine: Any,
    *,
    bank_account_id: UUID,
    statement_date: date,
    opening_balance: Decimal | None,
    closing_balance: Decimal,
    csv_text: str,
    mapping: dict[str, str],
    delimiter: str | None = None,
    date_order: DateOrder | None = None,
    decimal_sign: DecimalSign | None = None,
    max_places: int = DEFAULT_PLACES,
    source_file_name: str | None = None,
    period_start: date | None = None,
    period_end: date | None = None,
    replaces: UUID | None = None,
) -> ImportResult:
    """Import one CSV batch idempotently and return its statement.

    The statement row is created through the generic write path (grants,
    validation, naming, audit), its lines directly in the same
    transaction, and the same bank account + normalized file hash returns
    the existing statement instead of a duplicate. Lines already imported
    for the bank account are skipped even when they arrive in another
    overlapping statement. ``replaces`` names a statement that is deleted first,
    in the same transaction: a refused import leaves it as it is.
    """
    bank = await read_document(engine, BANK_ACCOUNT, bank_account_id)
    if not bool(bank.get("active")):
        raise errors.ValidationError(
            "Invalid statement import: the bank account is inactive",
            code="payments.import.account_inactive",
        )
    parsed = parse_statement_csv(
        csv_text=csv_text,
        mapping=mapping,
        delimiter=delimiter,
        date_order=date_order,
        decimal_sign=decimal_sign,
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
    if existing is not None and existing["id"] != replaces:
        count = await connection.fetchval(
            "SELECT count(*) FROM payments.bank_statement_line"
            " WHERE tenant_id = $1 AND statement = $2 AND deleted_at IS NULL",
            tenant_id,
            existing["id"],
        )
        return ImportResult(
            statement=dict(existing),
            created=False,
            line_count=int(count),
            lines_with_payment=await matching.lines_with_payment(
                connection, tenant_id=tenant_id, statement_id=existing["id"]
            ),
        )
    if replaces is not None:
        await _remove_replaced(engine, replaces, bank_account_id=bank_account_id)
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
    occurrences: dict[tuple[Any, ...], int] = {}
    by_fingerprint: dict[str, ParsedLine] = {}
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
        by_fingerprint.setdefault(fingerprint, line)
    # The lock waits for a statement that is being deleted: its lines don't count.
    existing_rows = await connection.fetch(
        "SELECT fingerprint FROM payments.bank_statement_line"
        " WHERE tenant_id = $1 AND bank_account = $2 AND fingerprint = ANY($3::text[])"
        " AND deleted_at IS NULL ORDER BY id FOR KEY SHARE",
        tenant_id,
        bank_account_id,
        list(by_fingerprint),
    )
    taken = {str(row["fingerprint"]) for row in existing_rows}
    fresh = [
        (
            await allocate_name(connection, tenant_id=tenant_id, series="BSL-.YYYY.-.#####"),
            line,
            fingerprint,
        )
        for fingerprint, line in by_fingerprint.items()
        if fingerprint not in taken
    ]
    created = 0
    if fresh:
        # One statement per batch for the whole file. The dedup key is the
        # partial unique index on live rows; a concurrent import of the same
        # rows loses (DO NOTHING: only the inserted rows come back).
        inserted = await upsert_many(
            connection,
            STATEMENT_LINE_TABLE,
            [
                {
                    "name": name,
                    "bank_account": bank_account_id,
                    "statement": statement_id,
                    "line_date": line.line_date,
                    "description": line.description,
                    "amount": line.amount,
                    "currency_code": currency,
                    "reference": line.reference,
                    "status": "Unmatched",
                    "fingerprint": fingerprint,
                    "owner_id": engine.user_id,
                    "created_by": engine.user_id,
                    "modified_by": engine.user_id,
                }
                for name, line, fingerprint in fresh
            ],
            conflict=["bank_account", "fingerprint"],
            conflict_where={"deleted_at": None},
            update=None,
            tenant_id=tenant_id,
        )
        created = len(inserted)
    return ImportResult(
        statement=statement, created=True, line_count=created, readings=parsed.readings
    )
