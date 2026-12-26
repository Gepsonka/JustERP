"""What every kernel table definition uses: the metadata, names and common columns."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

__all__ = [
    "KERNEL_METADATA",
    "KERNEL_SCHEMAS",
    "UUID_V7_SQL",
    "flag",
    "foreign_key",
    "id_column",
    "json_object",
    "tenant_column",
    "tenant_key",
    "text_list",
    "timestamp",
    "user_key",
]

#: The Postgres schemas the kernel owns.
KERNEL_SCHEMAS: Final = ("core", "meta", "events", "queue", "audit")

#: The only database function left: the default of every ``id`` (ADR 0005).
#: Issue #363 moves it to Python. ``db/migrations/0001_prerequisites.sql``
#: creates it, and ``erp db check`` compares the two.
UUID_V7_SQL: Final = """\
CREATE FUNCTION core.uuid_v7() RETURNS uuid LANGUAGE sql VOLATILE AS $$
  select encode(
    set_bit(set_bit(
      overlay(uuid_send(gen_random_uuid())
        placing substring(
          int8send(floor(extract(epoch from clock_timestamp()) * 1000)::bigint) from 3)
        from 1 for 6),
      52, 1), 53, 1),
    'hex')::uuid
$$"""


def _last_column(constraint: Any, _table: sa.Table) -> str:
    """The column a composite ``(tenant_id, <column>)`` key is about."""
    return str(constraint.column_keys[-1])


#: ``<kind>_<table>_<what>``, like the module schemas. Unique constraints and
#: indexes are always named by hand: code reports conflicts by those names.
_NAMES: Final[dict[Any, Any]] = {
    "last_column": _last_column,
    "pk": "pk_%(table_name)s",
    "fk": "fk_%(table_name)s_%(last_column)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
}

KERNEL_METADATA: Final = sa.MetaData(naming_convention=_NAMES)


def id_column() -> sa.Column[Any]:
    """The generated ``id`` of a table."""
    return sa.Column("id", sa.Uuid, nullable=False, server_default=sa.text("core.uuid_v7()"))


def tenant_column() -> sa.Column[Any]:
    """The tenant a row belongs to."""
    return sa.Column("tenant_id", sa.Uuid, nullable=False)


def timestamp(name: str, *, now: bool = True) -> sa.Column[Any]:
    """A point in time: set on insert, or nullable when ``now`` is false.

    The ``now()`` defaults go to Python with issue #363.
    """
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=not now,
        server_default=sa.text("now()") if now else None,
    )


def flag(name: str, *, default: bool = False) -> sa.Column[Any]:
    """A two-valued column with a default."""
    return sa.Column(
        name, sa.Boolean, nullable=False, server_default=sa.text("TRUE" if default else "FALSE")
    )


def json_object(name: str, *, default: str = "{}") -> sa.Column[Any]:
    """A JSON document that is never NULL."""
    return sa.Column(name, postgresql.JSONB, nullable=False, server_default=sa.text(f"'{default}'"))


def text_list(name: str, *, default: str = "{}") -> sa.Column[Any]:
    """A list of strings that is never NULL."""
    return sa.Column(
        name, postgresql.ARRAY(sa.Text), nullable=False, server_default=sa.text(f"'{default}'")
    )


def foreign_key(
    columns: Sequence[str], target: str, references: Sequence[str] = ("id",), *, on_delete: str
) -> sa.ForeignKeyConstraint:
    """A foreign key to ``target`` (``schema.table``), added after every table exists."""
    return sa.ForeignKeyConstraint(
        list(columns),
        [f"{target}.{column}" for column in references],
        ondelete=on_delete,
        use_alter=True,
    )


def tenant_key() -> sa.ForeignKeyConstraint:
    """Rows go with their tenant."""
    return foreign_key(["tenant_id"], "core.tenant", on_delete="CASCADE")


def user_key(column: str, *, on_delete: str = "SET NULL") -> sa.ForeignKeyConstraint:
    """A user this row names: forgotten with the user, unless the row goes too."""
    return foreign_key([column], "core.user", on_delete=on_delete)
