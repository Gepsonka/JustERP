"""Kind contract for configuration as code (issue #224, ``ARCHITECTURE.md`` §9.11).

The kernel owns this interface so any module can contribute a
configuration kind without depending on the optional ``config_as_code``
module: a kind is a :class:`ConfigKind` (per-layer behavior) plus an
:func:`register_config_kind` call (see :mod:`erp_core.config_kinds.registry`).
The engine (export, plan, apply), the file layout, the API router, the
``erp config`` commands and the JSON schema live in the module
(``modules/config_as_code/``, package ``erp_config_as_code``); kinds for
kernel-owned objects (roles, profiles, customizations, settings, the
enabled-modules list) live in :mod:`erp_core.config_kinds.kinds` and
kinds for module-owned objects (webhook subscriptions today) live in
their own module and register the same way.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from erp_core.db import EngineConnection
from erp_core.engine import EngineHandle

__all__ = [
    "ApplyContext",
    "ConfigKind",
]


@dataclass(frozen=True, slots=True)
class ApplyContext:
    """Everything a kind's ``apply_item`` needs beyond the item itself."""

    connection: EngineConnection
    tenant_id: UUID
    secrets: Mapping[str, str] = field(default_factory=dict)
    actor: UUID | None = None
    modules: Mapping[str, Any] | None = None
    #: Who applies, in the request: what the file sets is held to their rights.
    #: ``None`` on the operator's command line.
    caller: EngineHandle | None = None
    #: The items of the file, by kind: what an earlier layer of the same apply
    #: brings (a dry run can't see it in the database yet).
    file: Mapping[str, tuple[Mapping[str, Any], ...]] = field(default_factory=dict)


#: One pluggable configuration layer (issue #106 §"registry", issue #224).
#:
#: ``export`` reads every item of the kind for ``tenant_id`` (explicit
#: tenant filter, so owner and engine connections agree); ``identifier``
#: and ``fingerprint`` are pure functions of the normalized data;
#: ``apply_item`` creates, updates or deletes one item (raising
#: :class:`erp_core.errors.ValidationError` for hostile input) and returns
#: a short outcome (``"created"``, ``"updated"``, ``"deleted"`` or
#: ``"skipped: <reason>"``). ``leave_open(desired, live)``, if a kind has it, is
#: ``desired`` with the live values of what the file does not say and an apply
#: leaves alone; the plan compares that with the target. A module contributes
#: a kind by calling
#: :func:`erp_core.config_kinds.registry.register_config_kind` (or by
#: declaring it in :attr:`Module.config_kinds <erp_core.modules.registration.Module.config_kinds>`);
#: the config engine picks it up without importing the module.
@dataclass(frozen=True, slots=True)
class ConfigKind:
    """One pluggable configuration layer (see the module docstring)."""

    name: str
    file: str
    export: Callable[[EngineConnection, UUID], Awaitable[list[dict[str, Any]]]]
    identifier: Callable[[Mapping[str, Any]], str]
    fingerprint: Callable[[Mapping[str, Any]], str]
    apply_item: Callable[[ApplyContext, Mapping[str, Any], str], Awaitable[str]]
    leave_open: Callable[[Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]] | None = None
    #: Refuses, already in the dry run, an item no apply could accept (raises
    #: :class:`erp_core.errors.ValidationError`). Reads only, and judges nothing
    #: that an earlier layer of the same apply may still change.
    check_item: Callable[[ApplyContext, Mapping[str, Any]], Awaitable[None]] | None = None
