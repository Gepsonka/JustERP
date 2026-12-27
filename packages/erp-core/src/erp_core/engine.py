"""The engine handle: what document operations need about one request.

Kernel type (issue #347): the API's generic routes, module routes, worker
jobs and the in-memory test double (:mod:`erp_core.testing`) all build one
:class:`EngineHandle` and pass it to the document operations of the module
SDK (:mod:`erp_core.sdk`). It carries the tenant-scoped transaction, the
frozen registries and the acting user; nothing in it reaches the API app.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from uuid import UUID

from erp_core.permissions import PermissionStore
from erp_core.service_accounts import AccountAccess

if TYPE_CHECKING:
    from erp_core.db import EngineTransaction
    from erp_core.deps import RequestContext
    from erp_core.modules.features import FeaturesView
    from erp_core.registries import EngineRegistries
    from erp_core.services import ServiceRegistry

__all__ = ["EngineHandle"]


@dataclass
class EngineHandle:
    """What nested engine calls need: transaction, registries, actor.

    Routes build it with :meth:`for_request`. A service account has no
    ``roles``; what it may do is in ``permissions`` (ADR 0014).
    """

    tx: EngineTransaction
    registries: EngineRegistries
    tenant_id: UUID
    user_id: UUID
    roles: tuple[str, ...] = ()
    permissions: PermissionStore = field(default_factory=PermissionStore)

    @classmethod
    def for_request(
        cls, ctx: RequestContext, tx: EngineTransaction, registries: EngineRegistries
    ) -> EngineHandle:
        """The engine for the caller of one request, person or service account."""
        return cls(
            tx=tx,
            registries=registries,
            tenant_id=UUID(ctx.tenant_id),
            user_id=UUID(ctx.user_id),
            roles=tuple(ctx.roles),
            permissions=PermissionStore.for_context(ctx),
        )

    @property
    def account(self) -> AccountAccess | None:
        """The service account acting here, or ``None`` for a person."""
        return self.permissions.account

    @property
    def features(self) -> FeaturesView:
        """Tenant-scoped feature facade for this request (§9.12)."""
        return self.tx.features

    @property
    def services(self) -> ServiceRegistry:
        """Process-wide services; ``services.optional(name)`` never raises."""
        return self.registries.services
