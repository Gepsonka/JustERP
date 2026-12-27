"""The kernel's own tables, defined once: ``core``, ``meta``, ``events``, ``queue``, ``audit``.

SQLAlchemy Core tables on :data:`KERNEL_METADATA`, one file per Postgres
schema (ADR 0013). Two things are derived from them, so no column list is
written twice:

- the platform migrations: ``erp db revision core`` writes the difference as
  the next file in ``db/migrations``, and ``erp db check`` fails when the two
  disagree (:mod:`erp_core.schema.kernel`);
- the write layer's :class:`~erp_core.data.Table` objects:
  :func:`~erp_core.kernel.schema.writes.kernel_table`.

The kernel's *entities* (Company, Comment, Tax Settings, User View Settings)
are not here: their YAML in ``erp_core.kernel.metadata`` defines them, as it
does for a module.

This package is imported by every process, so it needs only SQLAlchemy and
PyYAML (for the entities, in :mod:`~erp_core.kernel.schema.writes`). What it
means for the rest of the kernel is written next to each table.
"""

from __future__ import annotations

from erp_core.kernel.schema import audit, core, events, meta, queue, records
from erp_core.kernel.schema.base import KERNEL_METADATA, KERNEL_SCHEMAS, UUID_V7_SQL

__all__ = [
    "KERNEL_METADATA",
    "KERNEL_SCHEMAS",
    "UUID_V7_SQL",
    "audit",
    "core",
    "events",
    "meta",
    "queue",
    "records",
]
