"""Kernel lifecycle hooks (``ARCHITECTURE.md`` §9.11, issue #63).

The kernel owns a few entities but is not a module, so its hooks cannot
come from ``Module.register``. They register with no owning module and run
before/alongside module hooks, exactly like the kernel's features.
"""

from __future__ import annotations

from typing import Any

from erp_core import errors
from erp_core.hooks import HookRegistry
from erp_core.tax import (
    TaxProvider,
    provider_feature,
    provider_service_name,
)
from erp_core.tax.simple import SIMPLE_PROVIDER_CODE

__all__ = ["register_kernel_hooks", "validate_tax_settings"]

TAX_SETTINGS = "core.TaxSettings"


async def validate_tax_settings(doc: Any, ctx: Any) -> None:
    """Normalize and validate the active tax provider at settings save time.

    ``simple`` and an empty value are the built-in fallback. Any other code
    must resolve to a provider service in this build and its
    ``tax.provider.<code>`` feature must be enabled for the tenant, so a
    typo never strands invoice writes with an error on an invoice field.
    """
    if not isinstance(doc, dict):
        return
    raw = doc.get("provider")
    code = str(raw or "").strip().lower() or SIMPLE_PROVIDER_CODE
    doc["provider"] = code
    if code == SIMPLE_PROVIDER_CODE:
        return
    services = getattr(ctx, "services", None)
    provider = None
    if services is not None:
        provider = services.optional(provider_service_name(code))
    if provider is None:
        raise errors.ValidationError(
            f"Invalid {TAX_SETTINGS} document: unknown tax provider {code!r}",
            field_errors=[
                {
                    "field": "provider",
                    "message": "is not available in this deployment",
                }
            ],
        )
    if not isinstance(provider, TaxProvider):
        raise errors.ValidationError(
            f"Invalid {TAX_SETTINGS} document: tax provider {code!r} is incompatible",
            field_errors=[{"field": "provider", "message": "does not implement the tax protocol"}],
        )
    features = getattr(ctx, "features", None)
    if features is not None and not await features.available(provider_feature(code)):
        raise errors.ValidationError(
            f"Invalid {TAX_SETTINGS} document: tax provider {code!r} is not enabled",
            field_errors=[
                {
                    "field": "provider",
                    "message": "enable the country pack for this tenant first",
                }
            ],
        )


def register_kernel_hooks(registry: HookRegistry) -> None:
    """Register the kernel's entity hooks (idempotent registration is not assumed)."""
    registry.register(TAX_SETTINGS, "validate", validate_tax_settings, module=None)
