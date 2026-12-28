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
from erp_core.i18n import module_translate
from erp_core.tax import (
    TaxAccounts,
    TaxBreakdown,
    TaxCalculationError,
    TaxContext,
    TaxLineInput,
    TaxLineResult,
    format_rate,
    text_or_none,
)
from erp_core.tax.breakdown import build_breakdown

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
        "GR",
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
    is_system: bool

    def reason(self, language: str) -> str | None:
        """Why no tax is charged: the tenant's own text, else the pack's in ``language``."""
        if self.treatment == "vat":
            return None
        if self.exemption_reason or not self.is_system:
            return self.exemption_reason
        return module_translate("tax_hu", f"tax_hu.reason.{self.code}", language=language)


@dataclass(frozen=True, slots=True)
class _Rate:
    code: str
    rate: Decimal


@dataclass(frozen=True, slots=True)
class _Settings:
    default_category: str
    allow_line_override: bool


def _line_error(
    index: int, field: str, message: str, *, code: str | None = None
) -> errors.ValidationError:
    """One tax-line refusal with an optional module-localized catalog code."""
    entry = {"field": f"lines[{index}].{field}", "message": message}
    if code:
        entry["code"] = code
    return errors.ValidationError(
        f"Invalid tax line {index}: {message}",
        field_errors=[entry],
        code=code,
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
            default_category=text_or_none(row["default_category"]) or "standard",
            allow_line_override=bool(row["allow_line_override"]),
        )

    async def _categories(self, connection: Any, tenant_id: UUID) -> dict[str, _Category]:
        rows = await connection.fetch(
            "SELECT id, code, treatment, exemption_reason, is_system FROM tax_hu.tax_category"
            " WHERE tenant_id = $1 AND active AND deleted_at IS NULL",
            tenant_id,
        )
        return {
            str(row["code"]).strip().lower(): _Category(
                id=UUID(str(row["id"])),
                code=str(row["code"]),
                treatment=str(row["treatment"]),
                exemption_reason=text_or_none(row["exemption_reason"]),
                is_system=bool(row["is_system"]),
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
                and text_or_none(context.party_tax_number) is not None
            ):
                # A sale is an intra-EU supply; the buyer self-assesses an
                # acquisition, so a purchase from another EU member defaults
                # to reverse charge.
                return "intra_eu" if context.transaction_kind == "sale" else "reverse_charge"
            if buyer not in EU_COUNTRIES:
                return "export"
        return settings.default_category

    def _price_line(
        self,
        index: int,
        line: TaxLineInput,
        *,
        context: TaxContext,
        settings: _Settings,
        categories: dict[str, _Category],
        rates: dict[UUID, _Rate],
    ) -> TaxLineResult:
        """Price one line from its category, rate and optional override."""
        category_code = text_or_none(line.tax_category) or self._default_category(context, settings)
        category = categories.get(category_code.lower())
        if category is None:
            raise _line_error(
                index,
                "tax_category",
                f"unknown tax category {category_code!r}",
                code="tax_hu.error.unknown_category",
            )
        rate_row = rates.get(category.id)
        if rate_row is None:
            raise _line_error(
                index,
                "tax_category",
                f"no {category.code!r} tax rate is valid on {context.document_date.isoformat()}",
                code="tax_hu.error.no_valid_rate",
            )
        rate = rate_row.rate
        code = rate_row.code
        if line.tax_rate is not None:
            if not settings.allow_line_override:
                raise _line_error(
                    index,
                    "tax_rate",
                    "this tenant does not allow an explicit line tax rate",
                )
            override = line.tax_rate
            if override < 0 or override > 100:
                raise _line_error(index, "tax_rate", "must be between 0 and 100")
            if override != rate:
                code = f"{rate_row.code}-override-{format_rate(override)}"
            rate = override
        treatment = category.treatment
        if treatment in ("exempt", "intra_eu", "export"):
            if line.tax_rate is not None and rate != rate_row.rate:
                raise _line_error(
                    index,
                    "tax_rate",
                    "cannot override an exempt or zero-rated category",
                )
            rate = rate_row.rate
            code = rate_row.code
        base = context.quantize(line.net_amount)
        tax = context.quantize(base * rate / Decimal(100))
        reverse = treatment == "reverse_charge"
        return TaxLineResult(
            line_index=index,
            tax_code=code,
            tax_category=category.code,
            rate=rate,
            taxable_base=base,
            tax_amount=tax,
            account_role="output" if context.transaction_kind == "sale" else "input",
            reverse_charge=reverse,
            exemption_reason=category.reason(context.language),
            charged=not reverse,
        )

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
        results = [
            self._price_line(
                index,
                line,
                context=context,
                settings=settings,
                categories=categories,
                rates=rates,
            )
            for index, line in enumerate(lines)
        ]
        return build_breakdown(self.code, results, context)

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
