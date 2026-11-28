"""The kernel: always present, never a module (``ARCHITECTURE.md`` §9.11).

``core`` is the registry itself — the platform packages plus the platform
migrations — responsible for loading modules and for the few essential
facilities every deployment needs (identity, tenancy, permissions,
metadata engine, themes, audit, comments, attachments, view renderers, the
module system, jobs). It has no manifest, cannot be enabled, disabled or
uninstalled, and is never listed among modules.

This package owns the kernel's own metadata (``core`` schema entities such
as Company, Comment and UserViewSettings), its feature registrations, and
its navigation entries. Optional modules never import from here to reach
the kernel; they declare dependencies and features instead (§9.12).
"""

from __future__ import annotations

__all__ = ["KERNEL_FEATURES", "KERNEL_NAME"]

#: The kernel's metadata identity: schema, entity keys (``core.Company``)
#: and feature provider. Not a module: never listed in ``modules:``,
#: ``meta.installed_module`` or ``meta.tenant_module``.
KERNEL_NAME = "core"

#: Features the kernel always provides (§9.12): availability-only flags
#: plus ``attachments.upload`` (needs ``S3_ENDPOINT_URL``) and
#: ``config.kinds`` (the configuration-kind registry interface in
#: :mod:`erp_core.config_kinds`; always present, even in a build without
#: the optional ``config_as_code`` module, where contributed kinds simply
#: stay unused). Single source
#: for :func:`erp_core.kernel.features.register_kernel_features` and the
#: degradation report (:func:`erp_core.modules.features.build_degradation`).
KERNEL_FEATURES: tuple[str, ...] = (
    "views.kanban",
    "views.calendar",
    "comments",
    "themes",
    "attachments.upload",
    "config.kinds",
    "tax.engine",
    "country.packs",
)
