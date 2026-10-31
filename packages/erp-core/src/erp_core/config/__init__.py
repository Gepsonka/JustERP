"""Tenant configuration as code (issue #106, ``ARCHITECTURE.md`` §8).

A tenant's configuration — every customization layer, role and profile
definition, permission rules, settings documents, webhook subscriptions
(without secrets) and enabled modules — moves between deployments as
versioned YAML. The layout is one directory per tenant export:
``config.yaml`` (format version, the compiled-metadata hash and the kinds
present) plus one file per kind, so diffs stay reviewable.

Kinds plug in through :class:`ConfigKind` (``export``, ``identifier``,
``fingerprint``, ``apply_item``); :data:`KIND_REGISTRY` lists the kinds
that exist today. User assignments are deliberately **not** configuration
(see :mod:`erp_core.config.kinds`): per-user rows (``core.user_role``,
``core.user_permission``, ``core.doc_share``, profile assignments) are
data and stay out of the export.
"""

from __future__ import annotations

from erp_core.config.engine import (
    ApplyReport,
    ConfigAction,
    ConfigItem,
    ConfigPlan,
    TenantConfig,
    apply_plan,
    compute_metadata_hashes,
    export_tenant,
    parse_desired,
    plan_for_apply,
)
from erp_core.config.files import export_to_dir, load_from_dir
from erp_core.config.kinds import KIND_ORDER, KIND_REGISTRY, ConfigKind
from erp_core.config.model import FORMAT_VERSION

__all__ = [
    "FORMAT_VERSION",
    "KIND_ORDER",
    "KIND_REGISTRY",
    "ApplyReport",
    "ConfigAction",
    "ConfigItem",
    "ConfigKind",
    "ConfigPlan",
    "TenantConfig",
    "apply_plan",
    "compute_metadata_hashes",
    "export_tenant",
    "export_to_dir",
    "load_from_dir",
    "parse_desired",
    "plan_for_apply",
]
