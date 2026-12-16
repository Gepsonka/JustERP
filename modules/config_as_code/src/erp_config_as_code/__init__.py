"""Tenant configuration as code (issues #106, #224).

The optional ``config_as_code`` module owns the whole export/plan/apply
feature: the engine (export, canonical form, diff/plan, apply, the
file/directory format, the top-level safety checks), the admin API router
(``/api/v1/config``), the ``erp config`` CLI group and
``schemas/config.schema.json``. The kernel keeps only the kind interface
(:mod:`erp_core.config_kinds`): the ``ConfigKind`` contract, the
registry, the apply context and the safety primitives — so any module
can contribute a kind without depending on this module. Kinds for
kernel-owned objects (roles, profiles, customizations, settings, the
enabled-modules list) register from the kernel; kinds for module-owned
objects (webhook subscriptions today, notifications next) register from
their own module and are simply unused when this module is absent.

A tenant's configuration — every customization layer, role and profile
definition, permission rules, settings documents, webhook subscriptions
(without secrets) and enabled modules — moves between deployments as
versioned YAML. The layout is one directory per tenant export:
``config.yaml`` (format version, the compiled-metadata hash and the kinds
present) plus one file per kind, so diffs stay reviewable.

User assignments are deliberately **not** configuration: per-user rows
(``core.user_role``, ``core.user_permission``, ``core.doc_share``,
profile assignments) are data and stay out of the export.
"""

from __future__ import annotations

from erp_core.modules.registration import Module, RegistrationContext

__all__ = ["ConfigAsCodeModule", "module"]


class ConfigAsCodeModule(Module):
    """Optional configuration-as-code module: registers routes and features."""

    name = "config_as_code"

    def register(self, ctx: RegistrationContext) -> None:
        """Register the module's routes, jobs and services."""
        from erp_config_as_code import api as config_api
        from erp_config_as_code.engine import export_tenant

        ctx.routers.add(config_api.router)
        # Callers (compliance's full export) run the export through
        # ``ctx.features.call("config.export", connection, tenant_id=...)``
        # instead of importing this package (ARCHITECTURE.md §9.12).
        ctx.features.provide("config.export", export_tenant)
        ctx.features.provide("config.apply")


module = ConfigAsCodeModule()
