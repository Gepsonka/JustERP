"""Shared shapes for configuration as code (issue #106).

Kept separate from :mod:`erp_core.config.kinds` and
:mod:`erp_core.config.engine` so both import the same dataclasses without
a cycle: kinds implement per-layer behavior, the engine orchestrates
export, planning and applying.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

from erp_core.db import EngineConnection

__all__ = [
    "ApplyContext",
    "ApplyReport",
    "ConfigAction",
    "ConfigItem",
    "ConfigKind",
    "ConfigPlan",
    "TenantConfig",
]

#: What the planner decides per item. ``noop`` never writes; ``conflict``
#: never writes unless the plan was forced; ``delete`` only writes when
#: the apply prunes; ``skip`` is informational (orphans, secrets pending).
ConfigAction = Literal["create", "update", "delete", "noop", "conflict", "skip"]

#: Version written into every ``config.yaml`` and accepted by
#: :func:`erp_core.config.engine.parse_desired`. Bump when the on-disk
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


@dataclass(frozen=True, slots=True)
class ApplyContext:
    """Everything a kind's ``apply_item`` needs beyond the item itself."""

    connection: EngineConnection
    tenant_id: UUID
    secrets: Mapping[str, str] = field(default_factory=dict)
    actor: UUID | None = None
    modules: Mapping[str, Any] | None = None


#: One pluggable configuration layer (issue #106 §"registry").
#:
#: ``export`` reads every item of the kind for ``tenant_id`` (explicit
#: tenant filter, so owner and engine connections agree); ``identifier``
#: and ``fingerprint`` are pure functions of the normalized data;
#: ``apply_item`` creates, updates or deletes one item (raising
#: :class:`erp_core.errors.ValidationError` for hostile input) and returns
#: a short outcome (``"created"``, ``"updated"``, ``"deleted"`` or
#: ``"skipped: <reason>"``). New kinds (workflows, print formats,
#: label templates, reports, automation) plug in by constructing one of
#: these and adding it to :data:`erp_core.config.kinds.KIND_REGISTRY`.
@dataclass(frozen=True, slots=True)
class ConfigKind:
    """One pluggable configuration layer (see the module docstring)."""

    name: str
    file: str
    export: Callable[[EngineConnection, UUID], Awaitable[list[dict[str, Any]]]]
    identifier: Callable[[Mapping[str, Any]], str]
    fingerprint: Callable[[Mapping[str, Any]], str]
    apply_item: Callable[[ApplyContext, Mapping[str, Any], str], Awaitable[str]]
