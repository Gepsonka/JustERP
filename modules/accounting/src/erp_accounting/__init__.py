"""Accounting module: chart of accounts, general ledger and fiscal years.

``module`` is the ``erp.modules`` entry point (``ARCHITECTURE.md`` §9.3):
installing this package plus ``erp modules install accounting`` makes the
module available to the API and the worker. The platform never imports
this package (``ARCHITECTURE.md`` §9.11); the API discovers it through
entry points and mounts its routers under ``/api/v1/m/accounting`` (plus
the stable ``/api/v1/accounting`` prefix from the manifest).
"""

from __future__ import annotations

import logging

from erp_core.modules.registration import Module, RegistrationContext, TenantContext
from erp_core.naming import allocate_name
from erp_core.sdk import Table, insert

from erp_accounting import api as accounting_api
from erp_accounting import guards as accounting_guards
from erp_accounting import hooks as accounting_hooks
from erp_accounting import jobs as accounting_jobs
from erp_accounting.accounts import ACCOUNTS_SERVICE, AccountsService
from erp_accounting.chart import DEFAULT_CHART
from erp_accounting.posting import ACCOUNT, JOURNAL_ENTRY
from erp_accounting.service import POSTING_SERVICE, PostingService

__all__ = ["AccountingModule", "module"]

logger = logging.getLogger(__name__)

ACCOUNT_TABLE = Table(
    "accounting.account",
    columns=(
        "name",
        "account_code",
        "account_name",
        "root_type",
        "account_type",
        "parent_account",
        "is_group",
        "is_system",
        "owner_id",
        "version",
        "modified_at",
    ),
)


class AccountingModule(Module):
    """First-party accounting module: ledger, balances, periods, closing."""

    name = "accounting"

    def register(self, ctx: RegistrationContext) -> None:
        """Wire services, hooks, routes and jobs (§9.12, §10.7, §13.3)."""
        # Features + service behind one id: others gate on the feature
        # and call the service (``ARCHITECTURE.md`` §9.12, §10.7).
        ctx.features.provide("accounting.posting")
        ctx.features.provide("accounting.trial_balance")
        ctx.features.provide("accounting.statements")
        ctx.features.provide(ACCOUNTS_SERVICE)
        ctx.services.provide(POSTING_SERVICE, PostingService())
        ctx.services.provide(ACCOUNTS_SERVICE, AccountsService())
        ctx.hooks.register(
            JOURNAL_ENTRY, "before_submit", accounting_hooks.validate_journal_entry_before_submit
        )
        ctx.hooks.register(
            JOURNAL_ENTRY, "validate", accounting_hooks.guard_journal_entry_draft_owner
        )
        ctx.hooks.register(
            JOURNAL_ENTRY, "on_submit", accounting_hooks.post_journal_entry_on_submit
        )
        ctx.hooks.register(
            JOURNAL_ENTRY, "before_cancel", accounting_hooks.reverse_journal_entry_on_cancel
        )
        ctx.hooks.register(ACCOUNT, "validate", accounting_hooks.validate_account)
        ctx.hooks.register(
            "accounting.FiscalPeriod", "validate", accounting_hooks.guard_fiscal_period_dates
        )
        # Table guards (issue #359): after-write hooks on the module's
        # tables, owned by this module, in every writer's transaction.
        accounting_guards.register_write_hooks()
        ctx.routers.add(accounting_api.router)
        ctx.jobs.load(accounting_jobs)

    async def on_install(self, tenant_ctx: TenantContext) -> None:
        """Seed the default chart of accounts on first enable (idempotent).

        Runs once per tenant inside the enable transaction; re-enabling a
        disabled module keeps its data and does not run again. Existing
        codes (renamed or created by the tenant) are left alone, and
        parents resolve by code so a partial chart still links up.
        """
        tenant_id = tenant_ctx.tenant_id
        connection = tenant_ctx.connection
        ids: dict[str, object] = {}
        for code, name, root_type, account_type, is_group, parent_code in DEFAULT_CHART:
            existing = await connection.fetchval(
                "SELECT id FROM accounting.account"
                " WHERE tenant_id = $1 AND account_code = $2 AND deleted_at IS NULL",
                tenant_id,
                code,
            )
            if existing is not None:
                ids[code] = existing
                continue
            docname = await allocate_name(
                connection, tenant_id=tenant_id, series="ACC-.#####", gap_free=True
            )
            parent_id = None
            if parent_code is not None:
                parent_id = ids.get(str(parent_code))
                if parent_id is None:
                    parent_id = await connection.fetchval(
                        "SELECT id FROM accounting.account"
                        " WHERE tenant_id = $1 AND account_code = $2 AND deleted_at IS NULL",
                        tenant_id,
                        str(parent_code),
                    )
            row = await insert(
                connection,
                ACCOUNT_TABLE,
                {
                    "name": docname,
                    "account_code": code,
                    "account_name": name,
                    "root_type": root_type,
                    "account_type": account_type,
                    "parent_account": parent_id,
                    "is_group": bool(is_group),
                    "is_system": True,
                    "owner_id": None,
                },
                tenant_id=tenant_id,
            )
            ids[code] = row["id"]
        logger.info("accounting on_install seeded %d account(s) for tenant %s", len(ids), tenant_id)


module = AccountingModule()
