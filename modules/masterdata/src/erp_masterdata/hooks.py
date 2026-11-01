"""Write-time guards for master data (``ARCHITECTURE.md`` §10.3).

The generic API validates types and link targets, but two rules need
living data: code fields are stored uppercase so ``usd`` and ``USD`` never
become two currencies, and a conversion only connects two units of the
same category. Both run in ``validate``/``before_validate``, so imports,
the API and server scripts all obey them.
"""

from __future__ import annotations

from typing import Any

from erp_core.errors import ValidationError
from erp_core.hooks import HookContext

__all__ = ["normalize_codes", "validate_conversion"]


def _upper(doc: dict[str, Any], field: str) -> None:
    """Uppercase and strip one code field in place, when present."""
    value = doc.get(field)
    if isinstance(value, str) and value.strip():
        doc[field] = value.strip().upper()


async def validate_conversion(doc: dict[str, Any], ctx: HookContext) -> None:
    """Reject conversions whose units live in different categories.

    Runs in ``validate`` so it sees the link ids after coercion. Units the
    caller may not read surface as unknown — fail closed with a field
    error rather than storing a cross-category row.
    """
    from_id = doc.get("from_uom")
    to_id = doc.get("to_uom")
    if from_id is None or to_id is None:
        return
    try:
        from_uom = await ctx.get("masterdata.Uom", from_id)
        to_uom = await ctx.get("masterdata.Uom", to_id)
    except Exception as exc:
        raise ValidationError(
            "UOM conversion needs two readable units.",
            field_errors=[{"field": "from_uom", "message": f"cannot resolve units: {exc}"}],
        ) from exc
    from_category = from_uom.get("category") if isinstance(from_uom, dict) else None
    to_category = to_uom.get("category") if isinstance(to_uom, dict) else None
    if from_category != to_category:
        raise ValidationError(
            f"Cannot convert {from_category} to {to_category}:"
            " a conversion only connects units of the same category.",
            field_errors=[
                {
                    "field": "to_uom",
                    "message": f"unit is {to_category}, expected {from_category}",
                }
            ],
        )


async def normalize_codes(doc: dict[str, Any], ctx: HookContext) -> None:
    """Uppercase every ISO code field present on the document.

    ISO 4217 and ISO 3166 codes are uppercase by standard, so ``usd``
    becomes ``USD`` instead of a duplicate currency. Unit symbols stay
    untouched: SI symbols are case-sensitive (``m`` is not ``M``).
    """
    del ctx
    for field in ("code", "alpha2", "alpha3"):
        _upper(doc, field)
    numeric = doc.get("numeric_code")
    if isinstance(numeric, str) and numeric.strip().isdigit():
        doc["numeric_code"] = numeric.strip().zfill(3)
