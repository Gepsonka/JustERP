"""The one error the schema compiler raises."""

from __future__ import annotations

from erp_core.modules.errors import ModuleError

__all__ = ["SchemaError"]


class SchemaError(ModuleError):
    """Entity metadata that cannot become a database schema.

    The message names the entity, the field or constraint, and the fix.
    """
