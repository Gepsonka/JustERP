"""The one place that turns a custom field's JSON text into a typed SQL value.

Tenants share tables, and the same custom field can be a number for one tenant
and a text for another. A cast that meets another tenant's text fails the whole
statement and names the text in the error (issue #474). A ``WHERE tenant_id``
beside it does not prevent that: Postgres promises no order for the conditions,
and rechecks whole pages when a bitmap scan runs out of ``work_mem``.

So the tenant is part of the expression, ``CASE WHEN tenant_id = ... THEN
CAST(...) END``: ``CASE`` evaluates the cast only for the tenant's own rows.
Filters, links, aggregates and the custom-field indexes all build it here, which
also lets Postgres match an index to a query. The tenant SQL guard
(:mod:`erp_core.data.tenant_sql`) finds the usual casts made any other way.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.sql.elements import ColumnClause, ColumnElement

if TYPE_CHECKING:
    from erp_core.filters import FieldType

__all__ = ["custom_value", "custom_value_sql"]

_POSTGRES: Final[Dialect] = postgresql.dialect()  # type: ignore[no-untyped-call]

#: The SQL type of each value type; a text value needs no cast.
_SQL_TYPES: Final[dict[FieldType, sa.types.TypeEngine[Any]]] = {
    "int": sa.BigInteger(),
    "decimal": sa.Numeric(),
    "boolean": sa.Boolean(),
    "date": sa.Date(),
    "datetime": sa.DateTime(timezone=True),
    "time": sa.Time(),
    "uuid": sa.Uuid(),
}


def custom_value(
    key: str,
    fieldtype: FieldType,
    *,
    tenant: ColumnElement[Any],
    table: str | None = None,
) -> ColumnElement[Any]:
    """The value of custom field ``key`` in the rows of ``tenant``, NULL in all others.

    A text is the bare extraction, for every row: it cannot fail. ``key`` and
    ``table`` (the table's name or alias in the statement) are identifiers the
    caller has checked.
    """
    custom: ColumnClause[Any] = sa.column("custom")
    owner: ColumnClause[Any] = sa.column("tenant_id", sa.Uuid)
    if table is not None:
        sa.table(table, custom, owner)  # qualifies both columns
    text = custom.op("->>")(sa.literal(key))
    if fieldtype == "text":
        return text
    return sa.case((owner == tenant, text.cast(_SQL_TYPES[fieldtype])))


def custom_value_sql(
    key: str, fieldtype: FieldType, *, tenant: str | UUID, table: str | None = None
) -> str:
    """:func:`custom_value` as SQL text, in parentheses.

    ``tenant`` is the placeholder the statement binds the tenant to (``"$1"``),
    or the id itself for a statement without parameters, such as an index.
    """
    owner = sa.literal(tenant, sa.Uuid) if isinstance(tenant, UUID) else sa.literal_column(tenant)
    compiled = custom_value(key, fieldtype, tenant=owner, table=table).compile(
        dialect=_POSTGRES, compile_kwargs={"literal_binds": True}
    )
    return f"({compiled})"
