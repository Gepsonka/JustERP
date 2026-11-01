"""Engine shapes for configuration as code (issue #106, issue #224).

Owned by the optional ``config_as_code`` module: the plan/apply/report
shapes the engine (export, diff/plan, apply) and the ``/api/v1/config``
endpoints pass around. The kind contract (:class:`ConfigKind`,
:class:`ApplyContext`) stays in the kernel
(:mod:`erp_core.config_kinds`) so modules contribute kinds without
depending on this module.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

__all__ = [
    "FORMAT_VERSION",
    "ApplyReport",
    "ConfigAction",
    "ConfigItem",
    "ConfigPlan",
    "ConfigPlanAction",
    "TenantConfig",
]

#: What the planner decides per item. ``noop`` never writes; ``conflict``
#: never writes unless the plan was forced; ``delete`` only writes when
#: the apply prunes; ``skip`` is informational (orphans, secrets pending).
ConfigAction = Literal["create", "update", "delete", "noop", "conflict", "skip"]

#: Version written into every ``config.yaml`` and accepted by
#: :func:`erp_config_as_code.engine.parse_desired`. Bump when the on-disk
#: shape changes and keep the previous reader while a migration path exists.
FORMAT_VERSION: int = 1


@dataclass(frozen=True, slots=True)
class ConfigItem:
    """One configuration item inside a kind.

    ``identifier`` is the stable natural key (never a database id);
    ``fingerprint`` is the stored base value for conflict detection
    (``None`` for hand-written items, which update without conflicts);
    ``data`` is the normalized, YAML-safe mapping the kind exports.
    """

    identifier: str
    fingerprint: str | None
    data: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class TenantConfig:
    """One tenant's whole desired or exported state, keyed by kind name."""

    format_version: int
    tenant_slug: str | None
    exported_at: str | None
    metadata_hash: Mapping[str, str]
    combined_hash: str | None
    kinds: Mapping[str, tuple[ConfigItem, ...]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ConfigPlanAction:
    """The planner's verdict for one item (dry run, never writes)."""

    kind: str
    identifier: str
    action: ConfigAction
    detail: str = ""
    current_fingerprint: str | None = None
    desired_fingerprint: str | None = None
    base_fingerprint: str | None = None
    secret_ref: str | None = None
    secret_ok: bool = True
    will_apply: bool = False


@dataclass(frozen=True, slots=True)
class ConfigPlan:
    """Dry-run result: one action per item plus blocking errors.

    ``errors`` holds unresolvable secret references and unknown kinds —
    :func:`apply_plan` refuses to run while any remain. ``desired`` is the
    full desired state the plan was computed from, so apply needs no
    second parse.
    """

    tenant_id: UUID
    actions: tuple[ConfigPlanAction, ...]
    desired: TenantConfig
    errors: tuple[str, ...] = ()

    @property
    def has_changes(self) -> bool:
        """True when applying would create, update, or hit a conflict."""
        return any(action.will_apply or action.action == "conflict" for action in self.actions)


@dataclass(frozen=True, slots=True)
class ApplyReport:
    """What one apply did, per kind, in apply order.

    A failure rolls back its own kind (one transaction per layer) and
    stops: kinds after ``failed_kind`` never run, kinds before it stay
    applied. ``ok`` is False exactly when ``errors`` is non-empty.
    """

    ok: bool
    applied: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    skipped: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    failed_kind: str | None = None
