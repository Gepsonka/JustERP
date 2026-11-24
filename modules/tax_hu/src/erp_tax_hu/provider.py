"""Hungarian VAT (ÁFA) provider for the kernel tax engine (issue #63).

Rates and categories are data rows with validity ranges, never code
constants: a rate change closes the old row and inserts a new one, and a
document dated in the old range keeps using the old rate. The provider
reads only its own tables through the request connection; the kernel
validates the returned breakdown before a document stores or posts it.

Rounding is per line on the document currency's places (the kernel
context), which the Hungarian rules allow. Reverse-charge purchases store
the self-assessed VAT on the line but do not add it to the invoice total;
the ledger posts both the input and output sides.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.tax import (
    TaxAccounts,
    TaxBreakdown,
    TaxCalculationError,
    TaxContext,
    TaxLineInput,
    TaxLineResult,
    TaxTotal,
)

__all__ = ["EU_COUNTRIES", "HungarianTaxProvider", "provider"]

#: EU member states used to pick the intra-EU supply category by default.
EU_COUNTRIES: Final = frozenset(
    {
        "AT",
        "BE",
        "BG",
        "CY",
        "CZ",
        "DE",
        "DK",
        "EE",
        "EL",
        "ES",
        "FI",
        "FR",
        "HR",
        "HU",
        "IE",
        "IT",
        "LT",
        "LU",
        "LV",
        "MT",
        "NL",
        "PL",
        "PT",
        "RO",
        "SE",
        "SI",
        "SK",
    }
)

PROVIDER_CODE: Final = "hu"


@dataclass(frozen=True, slots=True)
class _Category:
    id: UUID
    code: str
    treatment: str
    exemption_reason: str | None


@dataclass(frozen=True, slots=True)
class _Rate:
    code: str
    rate: Decimal


@dataclass(frozen=True, slots=True)
class _Settings:
    default_category: str
    allow_line_override: bool


def _text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _rate_text(rate: Decimal) -> str:
    normalized = rate.normalize()
    return "0" if normalized == 0 else format(normalized, "f")


def _line_error(index: int, field: str, message: str) -> errors.ValidationError:
    return errors.ValidationError(
        f"Invalid tax line {index}: {message}",
        field_errors=[{"field": f"lines[{index}].{field}", "message": message}],
    )


class HungarianTaxProvider:
    """Hungarian VAT categories, validity-dated rates and reverse charge."""

    code = PROVIDER_CODE

    async def _settings(self, connection: Any, tenant_id: UUID) -> _Settings:
        row = await connection.fetchrow(
            "SELECT default_category, allow_line_override FROM tax_hu.tax_settings"
            " WHERE tenant_id = $1 AND deleted_at IS NULL",
            tenant_id,
        )
        if row is None:
            return _Settings(default_category="standard", allow_line_override=True)
        return _Settings(
            default_category=_text(row["default_category"]) or "standard",
            allow_line_override=bool(row["allow_line_override"]),
        )

    async def _categories(self, connection: Any, tenant_id: UUID) -> dict[str, _Category]:
        rows = await connection.fetch(
            "SELECT id, code, treatment, exemption_reason FROM tax_hu.tax_category"
            " WHERE tenant_id = $1 AND active AND deleted_at IS NULL",
            tenant_id,
        )
        return {
            str(row["code"]).strip().lower(): _Category(
                id=UUID(str(row["id"])),
                code=str(row["code"]),
                treatment=str(row["treatment"]),
                exemption_reason=_text(row["exemption_reason"]),
            )
            for row in rows
        }

    async def _rates(self, connection: Any, tenant_id: UUID, on_date: date) -> dict[UUID, _Rate]:
        rows = await connection.fetch(
            "SELECT category, code, rate FROM tax_hu.tax_rate"
            " WHERE tenant_id = $1 AND active AND deleted_at IS NULL"
            " AND valid_from <= $2 AND (valid_to IS NULL OR valid_to >= $2)"
            " ORDER BY category, valid_from DESC, id DESC",
            tenant_id,
            on_date,
        )
        rates: dict[UUID, _Rate] = {}
        for row in rows:
            category = UUID(str(row["category"]))
            if category in rates:
                continue
            rate = row["rate"]
            try:
                value = Decimal(str(rate))
            except (InvalidOperation, ValueError, TypeError) as exc:
                raise TaxCalculationError(
                    f"Tax rate {row['code']!r} is not a decimal number", field="rate"
                ) from exc
            rates[category] = _Rate(code=str(row["code"]), rate=value)
        return rates

    def _default_category(self, context: TaxContext, settings: _Settings) -> str:
        status = (context.party_tax_status or "").strip().lower()
        if status == "exempt":
            return "exempt"
        # Selecting this pack means a Hungarian seller; an explicit
        # invoice/company country still wins when the tenant is established
        # elsewhere and only uses the Hungarian rates.
        seller = (context.tax_country or "HU").strip().upper()
        buyer = (context.party_country or "").strip().upper()
        if seller and buyer and seller != buyer:
            if (
                seller in EU_COUNTRIES
                and buyer in EU_COUNTRIES
                and _text(context.party_tax_number) is not None
            ):
                return "intra_eu"
            if buyer not in EU_COUNTRIES:
                return "export"
        return settings.default_category

    async def calculate(self, context: TaxContext, lines: Sequence[TaxLineInput]) -> TaxBreakdown:
        """Price every line from the valid Hungarian rates."""
        connection = context.connection
        if connection is None:
            raise TaxCalculationError(
                "The Hungarian tax provider needs the request connection", field="provider"
            )
        settings = await self._settings(connection, context.tenant_id)
        categories = await self._categories(connection, context.tenant_id)
        rates = await self._rates(connection, context.tenant_id, context.document_date)
        results: list[TaxLineResult] = []
        groups: dict[tuple[object, ...], TaxTotal] = {}
        for index, line in enumerate(lines):
            category_code = _text(line.tax_category) or self._default_category(context, settings)
            category = categories.get(category_code.lower())
            if category is None:
                raise _line_error(index, "tax_category", f"unknown tax category {category_code!r}")
            rate_row = rates.get(category.id)
            if rate_row is None:
                raise _line_error(
                    index,
                    "tax_category",
                    f"no {category.code!r} tax rate is valid on"
                    f" {context.document_date.isoformat()}",
                )
            rate = context.quantize(rate_row.rate)
            code = rate_row.code
            if line.tax_rate is not None:
                if not settings.allow_line_override:
                    raise _line_error(
                        index,
                        "tax_rate",
                        "this tenant does not allow an explicit line tax rate",
                    )
                override = context.quantize(line.tax_rate)
                if override < 0 or override > 100:
                    raise _line_error(index, "tax_rate", "must be between 0 and 100")
                if override != rate:
                    code = f"{rate_row.code}-override-{_rate_text(override)}"
                rate = override
            treatment = category.treatment
            if treatment in ("exempt", "intra_eu", "export"):
                rate = context.quantize(rate_row.rate)
            base = context.quantize(line.net_amount)
            tax = context.quantize(base * rate / Decimal(100))
            reverse = treatment == "reverse_charge"
            charged = not reverse
            reason = category.exemption_reason if treatment != "vat" else None
            result = TaxLineResult(
                line_index=index,
                tax_code=code,
                tax_category=category.code,
                rate=rate,
                taxable_base=base,
                tax_amount=tax,
                account_role="output" if context.transaction_kind == "sale" else "input",
                reverse_charge=reverse,
                exemption_reason=reason,
                charged=charged,
            )
            results.append(result)
            key = (
                result.tax_code,
                result.tax_category,
                result.rate,
                result.account_role,
                result.reverse_charge,
                result.exemption_reason,
                result.charged,
            )
            existing = groups.get(key)
            if existing is None:
                groups[key] = TaxTotal(
                    tax_code=result.tax_code,
                    tax_category=result.tax_category,
                    rate=result.rate,
                    taxable_base=base,
                    tax_amount=tax,
                    account_role=result.account_role,
                    reverse_charge=result.reverse_charge,
                    exemption_reason=result.exemption_reason,
                    charged=result.charged,
                )
            else:
                groups[key] = TaxTotal(
                    tax_code=existing.tax_code,
                    tax_category=existing.tax_category,
                    rate=existing.rate,
                    taxable_base=existing.taxable_base + base,
                    tax_amount=existing.tax_amount + tax,
                    account_role=existing.account_role,
                    reverse_charge=existing.reverse_charge,
                    exemption_reason=existing.exemption_reason,
                    charged=existing.charged,
                )
        tax_total = sum((result.tax_amount for result in results if result.charged), Decimal(0))
        return TaxBreakdown(
            provider=self.code,
            lines=tuple(results),
            totals=tuple(groups[key] for key in sorted(groups)),
            tax_total=context.quantize(tax_total),
        )

    async def resolve_accounts(self, connection: Any, *, tenant_id: UUID) -> TaxAccounts:
        """The pack's configured output/input VAT accounts (may be empty)."""
        row = await connection.fetchrow(
            "SELECT output_tax_account, input_tax_account FROM tax_hu.tax_settings"
            " WHERE tenant_id = $1 AND deleted_at IS NULL",
            tenant_id,
        )
        if row is None:
            return TaxAccounts()
        return TaxAccounts(
            output=UUID(str(row["output_tax_account"]))
            if row["output_tax_account"] is not None
            else None,
            input=UUID(str(row["input_tax_account"]))
            if row["input_tax_account"] is not None
            else None,
        )


provider = HungarianTaxProvider()
