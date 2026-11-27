"""Kernel navigation entries (``ARCHITECTURE.md`` §9.11, §12).

The kernel has no manifest, so its menu entries cannot come from
``modules/*/module.yaml``. They live here instead: the curated entries
the web shell renders for kernel entities, in the same shape as manifest
``navigation:`` lists. Entity rows without an entry here still get an
automatic row (as with modules), so new kernel entities appear before
this list grows.
"""

from __future__ import annotations

from erp_core.modules.manifest import NavigationEntry

__all__ = ["KERNEL_NAVIGATION"]

#: Curated kernel menu: Companies (the kernel's reference entity) and
#: Tax Settings (the active tax provider, issue #63).
KERNEL_NAVIGATION: tuple[NavigationEntry, ...] = (
    NavigationEntry(label="Companies", icon="Building2", entity="core.Company", section="Core"),
    NavigationEntry(
        label="Tax Settings",
        icon="Percent",
        entity="core.TaxSettings",
        section="Accounting",
    ),
)
