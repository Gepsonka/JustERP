"""The field types of an entity.

Each class is one type of ``ARCHITECTURE.md`` section 7.2; in the data it keeps
the name it has there (``long_text``). The keyword arguments are declared in
:mod:`erp_core.definitions.options`.
"""

from __future__ import annotations

from typing import Annotated, Any, ClassVar, Final, Unpack, override

from pydantic import Field as Rule

from erp_core.definitions.options import (
    MAX_LABEL,
    AmountArgs,
    AmountOptions,
    CheckArgs,
    DataArgs,
    DynamicLinkArgs,
    DynamicLinkOptions,
    FieldArgs,
    FieldOptions,
    IntArgs,
    JsonArgs,
    LinkArgs,
    NumberArgs,
    SelectListArgs,
    SelectListOptions,
    SelectOptions,
    TargetData,
    TextArgs,
    TextDefaultArgs,
    TextOptions,
)
from erp_core.definitions.parts import Part

__all__ = [
    "FIELD_TYPES",
    "Attachment",
    "Check",
    "Computed",
    "Currency",
    "Data",
    "Date",
    "DateTime",
    "Decimal",
    "DynamicLink",
    "Field",
    "Image",
    "Int",
    "Json",
    "Link",
    "LongText",
    "MultiSelect",
    "Percent",
    "Quantity",
    "RichText",
    "Rows",
    "Select",
    "Text",
    "Time",
    "derived_label",
]


def derived_label(name: str) -> str:
    """The label of a field that has none: ``due_date`` is "Due date"."""
    return name.replace("_", " ").capitalize()


class Field(Part):
    """A field of an entity."""

    nested: ClassVar[type | None] = FieldOptions

    @override
    def _named_data(self, name: str) -> dict[str, Any]:
        data = {"label": derived_label(name), **super()._named_data(name)}
        # `label=None` asks for no label in the data; the field's name is shown.
        return {key: value for key, value in data.items() if key != "label" or value is not None}

    @classmethod
    @override
    def _keys(cls) -> dict[str, Any]:
        # `None` is only for the constructor: in the data the key is not there.
        return {
            **super()._keys(),
            "label": Annotated[str, Rule(min_length=1, max_length=MAX_LABEL)],
        }


class Text(Field):
    """Text of any length, one line to edit."""

    type_name = "text"
    args = TextArgs
    nested = TextOptions

    def __init__(self, **options: Unpack[TextArgs]) -> None:
        super().__init__(options)


class LongText(Text):
    """Text with several lines."""

    type_name = "long_text"


class RichText(Text):
    """Formatted text."""

    type_name = "rich_text"


class Data(Field):
    """A short text, such as a name or a code."""

    type_name = "data"
    args = DataArgs
    nested = TextOptions

    def __init__(self, **options: Unpack[DataArgs]) -> None:
        super().__init__(options)


class Int(Field):
    """A whole number."""

    type_name = "int"
    args = IntArgs

    def __init__(self, **options: Unpack[IntArgs]) -> None:
        super().__init__(options)


class Quantity(Field):
    """A quantity."""

    type_name = "quantity"
    args = NumberArgs

    def __init__(self, **options: Unpack[NumberArgs]) -> None:
        super().__init__(options)


class Percent(Quantity):
    """A percentage: 27 is 27 %."""

    type_name = "percent"


class Decimal(Field):
    """An exact number: a rate, a factor, or an amount in the ledger."""

    type_name = "decimal"
    args = AmountArgs
    nested = AmountOptions

    def __init__(self, **options: Unpack[AmountArgs]) -> None:
        super().__init__(options)


class Currency(Decimal):
    """An amount of money, shown with the decimals of its currency."""

    type_name = "currency"


class Check(Field):
    """Yes or no; no unless there is a default."""

    type_name = "check"
    args = CheckArgs

    def __init__(self, **options: Unpack[CheckArgs]) -> None:
        super().__init__(options)


class Date(Field):
    """A day."""

    type_name = "date"
    args = TextDefaultArgs

    def __init__(self, **options: Unpack[TextDefaultArgs]) -> None:
        super().__init__(options)


class DateTime(Date):
    """A moment."""

    type_name = "datetime"


class Time(Date):
    """A time of day."""

    type_name = "time"


class Select(Field):
    """One of a closed list."""

    type_name = "select"
    args = TextDefaultArgs
    nested = SelectOptions

    def __init__(self, *choices: str, **options: Unpack[TextDefaultArgs]) -> None:
        super().__init__({"choices": list(choices), **options})


class MultiSelect(Field):
    """Several values, from a closed list if there are choices."""

    type_name = "multi_select"
    args = SelectListArgs
    nested = SelectListOptions

    def __init__(self, *choices: str, **options: Unpack[SelectListArgs]) -> None:
        super().__init__({**({"choices": list(choices)} if choices else {}), **options})


class Link(Field):
    """A record of the entity ``target``, by its key: ``Link("crm.Customer")``."""

    type_name = "link"
    args = LinkArgs
    positional = TargetData

    def __init__(self, target: str, /, **options: Unpack[LinkArgs]) -> None:
        super().__init__({"target": target, **options})


class DynamicLink(Field):
    """A record of the entity that the field ``entity_field`` names."""

    type_name = "dynamic_link"
    args = DynamicLinkArgs
    nested = DynamicLinkOptions

    def __init__(self, **options: Unpack[DynamicLinkArgs]) -> None:
        super().__init__(options)


class Rows(Field):
    """The rows of the child entity ``target``, edited with the document."""

    type_name = "table"
    args = FieldArgs
    positional = TargetData

    def __init__(self, target: str, /, **options: Unpack[FieldArgs]) -> None:
        super().__init__({"target": target, **options})


class Json(Field):
    """Any JSON value."""

    type_name = "json"
    args = JsonArgs

    def __init__(self, **options: Unpack[JsonArgs]) -> None:
        super().__init__(options)


class Attachment(Field):
    """A file."""

    type_name = "attachment"
    args = FieldArgs

    def __init__(self, **options: Unpack[FieldArgs]) -> None:
        super().__init__(options)


class Image(Attachment):
    """A picture."""

    type_name = "image"


class Computed(Field):
    """A value that the server computes and nobody stores."""

    type_name = "computed"
    args = FieldArgs

    def __init__(self, **options: Unpack[FieldArgs]) -> None:
        super().__init__(options)


#: Every field type by its name in the data.
FIELD_TYPES: Final[dict[str, type[Field]]] = {
    kind.type_name: kind
    for kind in (
        Data,
        Text,
        LongText,
        RichText,
        Int,
        Decimal,
        Currency,
        Percent,
        Quantity,
        Check,
        Date,
        DateTime,
        Time,
        Select,
        MultiSelect,
        Link,
        DynamicLink,
        Rows,
        Attachment,
        Image,
        Json,
        Computed,
    )
}
