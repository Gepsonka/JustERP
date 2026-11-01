"""Kernel feature registrations (``ARCHITECTURE.md`` §9.11, §9.12).

The kernel provides its capabilities through the same
:class:`~erp_core.modules.features.FeatureRegistry` optional modules use,
but it is not a module: this function runs at every process start (API,
worker, CLI) before any module registers, so kernel features are present
even in a build with no modules at all. Availability-only flags the UI
gates on; ``attachments.upload`` additionally needs the deployment's
storage endpoint configured.
"""

from __future__ import annotations

from erp_core.kernel import KERNEL_NAME
from erp_core.modules.features import FeatureRegistry
from erp_core.modules.manifest import AvailableWhen

__all__ = ["register_kernel_features"]


def register_kernel_features(registry: FeatureRegistry) -> None:
    """Provide the kernel's features on ``registry`` (idempotent per feature).

    Same-module re-provides merge, so calling this twice (tests, reloads)
    never fails; a module providing one of these ids still fails fast with
    ``DuplicateFeatureError``.
    """
    registry.provide("views.kanban", module=KERNEL_NAME)
    registry.provide("views.calendar", module=KERNEL_NAME)
    registry.provide("comments", module=KERNEL_NAME)
    registry.provide("themes", module=KERNEL_NAME)
    registry.provide(
        "attachments.upload",
        module=KERNEL_NAME,
        available_when=(AvailableWhen(kind="config", name="S3_ENDPOINT_URL"),),
    )
