"""Columns that are no fields: no form shows them and no filter knows them (ADR 0013).

In an entity they stand next to the fields, marked by the module's name::

    from erp_core.definitions import Data, Entity, column

    class PrintJob(Entity):
        table = "printing.print_job"

        entity_key = Data(required=True)
        attempts = column.Int(default=0)

A table without an entity has nothing else, so its file imports the types from
here.
"""

from __future__ import annotations

from typing import Annotated, ClassVar, Final, Required, TypedDict, Unpack

from pydantic import Field as Rule
from pydantic import JsonValue

from erp_core.definitions.options import ColumnArgs, OnDelete, Target
from erp_core.definitions.parts import Part

__all__ = [
    "COLUMN_TYPES",
    "Binary",
    "Check",
    "Column",
    "Currency",
    "Data",
    "Date",
    "DateTime",
    "Decimal",
    "Int",
    "Json",
    "Link",
    "LongText",
    "MultiSelect",
    "Percent",
    "Quantity",
    "RichText",
    "Select",
    "Text",
    "Time",
    "Uuid",
    "UuidList",
]


class _TextArgs(ColumnArgs, total=False):
    default: str


class _IntArgs(ColumnArgs, total=False):
    default: int


class _NumberArgs(ColumnArgs, total=False):
    default: float


class _CheckArgs(ColumnArgs, total=False):
    default: bool


class _JsonArgs(ColumnArgs, total=False):
    default: JsonValue


class _ListArgs(ColumnArgs, total=False):
    default: list[str]


class _LinkArgs(ColumnArgs, total=False):
    on_delete: OnDelete


class _Target(TypedDict):
    target: Target


class _SelectOptions(TypedDict, total=False):
    choices: Required[Annotated[list[str], Rule(min_length=1)]]


class _SelectListOptions(TypedDict, total=False):
    choices: Annotated[list[str], Rule(min_length=1)]


class Column(Part):
    """A column that is not a field. With a default it is NOT NULL."""

    args: ClassVar[type] = ColumnArgs

    def __init__(self, **options: Unpack[ColumnArgs]) -> None:
        super().__init__(options)


class Uuid(Column):
    """An id without a foreign key."""

    type_name = "uuid"


class UuidList(Column):
    """Several ids."""

    type_name = "uuid_list"


class Binary(Column):
    """Bytes."""

    type_name = "binary"


class Date(Column):
    """A day."""

    type_name = "date"


class DateTime(Column):
    """A moment. Python sets it, never the database."""

    type_name = "datetime"


class Time(Column):
    """A time of day."""

    type_name = "time"


class Text(Column):
    """Text of any length."""

    type_name = "text"
    args = _TextArgs

    def __init__(self, **options: Unpack[_TextArgs]) -> None:
        Part.__init__(self, options)


class Data(Text):
    """A short text."""

    type_name = "data"


class LongText(Text):
    """Text with several lines."""

    type_name = "long_text"


class RichText(Text):
    """Formatted text."""

    type_name = "rich_text"


class Int(Column):
    """A whole number."""

    type_name = "int"
    args = _IntArgs

    def __init__(self, **options: Unpack[_IntArgs]) -> None:
        Part.__init__(self, options)


class Decimal(Column):
    """An exact number."""

    type_name = "decimal"
    args = _NumberArgs

    def __init__(self, **options: Unpack[_NumberArgs]) -> None:
        Part.__init__(self, options)


class Currency(Decimal):
    """An amount of money."""

    type_name = "currency"


class Percent(Decimal):
    """A percentage."""

    type_name = "percent"


class Quantity(Decimal):
    """A quantity."""

    type_name = "quantity"


class Check(Column):
    """Yes or no; no unless there is a default."""

    type_name = "check"
    args = _CheckArgs

    def __init__(self, **options: Unpack[_CheckArgs]) -> None:
        Part.__init__(self, options)


class Json(Column):
    """Any JSON value."""

    type_name = "json"
    args = _JsonArgs

    def __init__(self, **options: Unpack[_JsonArgs]) -> None:
        Part.__init__(self, options)


class Select(Column):
    """One of a closed list."""

    type_name = "select"
    args = _TextArgs
    nested = _SelectOptions

    def __init__(self, *choices: str, **options: Unpack[_TextArgs]) -> None:
        Part.__init__(self, {"choices": list(choices), **options})


class MultiSelect(Column):
    """Several values, from a closed list if there are choices."""

    type_name = "multi_select"
    args = _ListArgs
    nested = _SelectListOptions

    def __init__(self, *choices: str, **options: Unpack[_ListArgs]) -> None:
        Part.__init__(self, {**({"choices": list(choices)} if choices else {}), **options})


class Link(Column):
    """An entity (``crm.Customer``), or a table that this module declares (``crm.lead_import``)."""

    type_name = "link"
    args = _LinkArgs
    positional = _Target

    def __init__(self, target: str, /, **options: Unpack[_LinkArgs]) -> None:
        Part.__init__(self, {"target": target, **options})


#: Every column type by its name in the data.
COLUMN_TYPES: Final[dict[str, type[Column]]] = {
    kind.type_name: kind
    for kind in (
        Data,
        Text,
        LongText,
        RichText,
        Select,
        MultiSelect,
        Int,
        Decimal,
        Currency,
        Percent,
        Quantity,
        Check,
        Date,
        DateTime,
        Time,
        Link,
        Json,
        Uuid,
        UuidList,
        Binary,
    )
}
