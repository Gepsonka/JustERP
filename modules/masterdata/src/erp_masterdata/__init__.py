"""Master data module: currencies, exchange rates, units, countries.

``module`` is the ``erp.modules`` entry point (``ARCHITECTURE.md`` §9.3):
installing this package plus ``erp modules install masterdata`` makes the
module available to the API and the worker. The platform never imports
this package (``ARCHITECTURE.md`` §9.11); the API discovers it through
entry points and serves its entities through the generic resource routes —
the module ships no custom routers, only services and write guards.
"""

from __future__ import annotations

from erp_core.modules.registration import Module, RegistrationContext

from erp_masterdata import hooks
from erp_masterdata.errors import (
    MasterdataError,
    MissingConversionError,
    MissingRateError,
    UnknownCurrencyError,
    UnknownUomError,
    UomCategoryError,
)
from erp_masterdata.fixtures import ensure_fixtures, load_fixture_data
from erp_masterdata.money import (
    CURRENCY_SERVICE,
    CurrencyService,
    convert_currency,
    get_rate,
    round_currency,
)
from erp_masterdata.uom import UOM_SERVICE, UomService, convert_uom, resolve_factor

__all__ = [
    "CURRENCY_SERVICE",
    "UOM_SERVICE",
    "MasterdataError",
    "MasterdataModule",
    "MissingConversionError",
    "MissingRateError",
    "UnknownCurrencyError",
    "UnknownUomError",
    "UomCategoryError",
    "convert_currency",
    "convert_uom",
    "ensure_fixtures",
    "get_rate",
    "hooks",
    "load_fixture_data",
    "module",
    "resolve_factor",
    "round_currency",
]


class MasterdataModule(Module):
    """First-party master data module: services plus write guards.

    ``register`` exposes the currency and UOM services for other modules
    (``ARCHITECTURE.md`` §10.7) and attaches the code normalization and
    conversion guards (``ARCHITECTURE.md`` §10.3). Reference rows come
    from :func:`ensure_fixtures`, which tenant provisioning calls after
    enabling the module.
    """

    name = "masterdata"

    def register(self, ctx: RegistrationContext) -> None:
        """Provide ``masterdata.currency`` / ``masterdata.uom`` and hooks."""
        ctx.services.provide(CURRENCY_SERVICE, CurrencyService())
        ctx.services.provide(UOM_SERVICE, UomService())
        ctx.hooks.register("masterdata.Currency", "before_validate", hooks.normalize_codes)
        ctx.hooks.register("masterdata.Country", "before_validate", hooks.normalize_codes)
        ctx.hooks.register("masterdata.UomConversion", "validate", hooks.validate_conversion)


module = MasterdataModule()
