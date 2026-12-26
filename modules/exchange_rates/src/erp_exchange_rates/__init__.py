"""Automatic exchange rates from central banks (issue #95, optional module).

A daily job brings published rates into ``masterdata.CurrencyRate``, where
invoices, payments and accounting already look rates up. The module owns the
settings per company, the log of fetches and the origin of every rate it
wrote; nothing depends on it, and without it rates are entered by hand as
before.
"""

from __future__ import annotations

from erp_core.modules.registration import Module, RegistrationContext, TenantContext
from erp_core.services import get_service_registry

from erp_exchange_rates import hooks
from erp_exchange_rates import jobs as rate_jobs
from erp_exchange_rates.companies import ensure_settings

__all__ = ["ExchangeRatesModule", "module"]


class ExchangeRatesModule(Module):
    """Settings and fetch guards, the schedule, and the care for people's rates."""

    name = "exchange_rates"

    def register(self, ctx: RegistrationContext) -> None:
        """Register hooks and jobs."""
        hooks.register_write_hooks()
        ctx.jobs.load(rate_jobs)
        settings, fetch = "exchange_rates.RateSettings", "exchange_rates.RateFetch"
        ctx.hooks.register(settings, "before_update", hooks.lock_settings)
        ctx.hooks.register(settings, "after_update", hooks.check_settings)
        ctx.hooks.register(fetch, "before_insert", hooks.check_fetch_allowed)
        ctx.hooks.register(fetch, "before_update", hooks.refuse_log_change)
        ctx.hooks.register(fetch, "after_insert", hooks.queue_fetch)
        rate = "masterdata.CurrencyRate"
        ctx.hooks.register(rate, "before_validate", hooks.label_persons_rate)
        ctx.hooks.register(rate, "after_insert", hooks.settle_held_back)
        ctx.hooks.register(rate, "after_update", hooks.mark_replaced)
        ctx.hooks.register(rate, "after_update", hooks.settle_held_back)
        currency = "masterdata.Currency"
        ctx.hooks.register(currency, "after_insert", hooks.fetch_for_new_currency)
        ctx.hooks.register(currency, "after_update", hooks.fetch_for_new_currency)

    async def on_install(self, tenant_ctx: TenantContext) -> None:
        """Give the companies the tenant already has their settings, switched off."""
        await ensure_settings(
            tenant_ctx.connection,
            tenant_id=tenant_ctx.tenant_id,
            services=get_service_registry(),
        )


module = ExchangeRatesModule()
