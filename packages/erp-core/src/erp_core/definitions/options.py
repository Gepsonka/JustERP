"""Every option a definition can have, each declared once (ADR 0015).

The classes here are used three times: as the keyword arguments of the
authoring classes (so mypy and the editor know them), as the rules a
definition is checked against when it is loaded, and as the source of the JSON
schemas. An option that is left out stays out of the data: ``submittable =
False`` and no ``submittable`` are the same to the engine, but not the same
text in ``meta.entity``.
"""

from __future__ import annotations

from typing import Annotated, Final, Literal, Required, TypedDict

from pydantic import Discriminator, JsonValue, Tag
from pydantic import Field as Rule

__all__ = [
    "MAX_LABEL",
    "MAX_PARTS",
    "NAME_PATTERN",
    "AmountArgs",
    "AmountOptions",
    "ChangeArgs",
    "ChangeOptions",
    "CheckArgs",
    "CheckData",
    "ColumnArgs",
    "DataArgs",
    "DynamicLinkArgs",
    "DynamicLinkOptions",
    "FieldArgs",
    "FieldOptions",
    "IndexArgs",
    "IndexData",
    "IndexPart",
    "IntArgs",
    "JsonArgs",
    "Ledger",
    "LineOf",
    "LinkArgs",
    "Name",
    "Naming",
    "NumberArgs",
    "OnDelete",
    "SelectListArgs",
    "SelectListOptions",
    "SelectOptions",
    "Stored",
    "TableName",
    "Target",
    "TargetData",
    "TextArgs",
    "TextDefaultArgs",
    "TextOptions",
    "Tree",
]

#: No underscore at the end: the class attribute gets one where the name is taken.
NAME_PATTERN: Final = r"^[a-z]([a-z0-9_]*[a-z0-9])?$"

#: The most fields, columns, checks or indexes of one definition. Postgres has at
#: most 1,600 columns in a table, and nobody fills in a form with 500 fields.
MAX_PARTS: Final = 500
#: The longest label.
MAX_LABEL: Final = 200

#: The name of a field or column.
type Name = Annotated[str, Rule(pattern=NAME_PATTERN, max_length=63)]
#: ``schema.table``.
type TableName = Annotated[
    str,
    Rule(
        pattern=r"^[a-z][a-z0-9_]*\.[a-z_][a-z0-9_]*$",
        description="schema.table; the schema is the module's name",
    ),
]
#: ``module.Entity``, or ``module.table`` for a table without an entity.
type Target = Annotated[
    str,
    Rule(
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$",
        description="An entity by its key (crm.Customer), never by import: its module may be"
        " missing from the build",
    ),
]
type _Text = Annotated[str, Rule(min_length=1)]
type _Names = Annotated[list[_Text], Rule(min_length=1)]
type _Choices = Annotated[list[str], Rule(min_length=1)]

type OnDelete = Annotated[
    Literal["restrict", "cascade", "set_null"],
    Rule(
        description="What deleting the linked record does (ADR 0013): refuse it (the default),"
        " delete this row too, or clear the field. Only for links with a database foreign key"
        " (own module, kernel, 'depends')."
    ),
]


# -- Blocks of an entity or a field --------------------------------------------
class Naming(TypedDict, total=False):
    """How documents get their name."""

    series: Required[_Text]
    gap_free: bool


class Ledger(TypedDict, total=False):
    """An append-only ledger (ARCHITECTURE.md section 20): entries, never balances."""

    dimensions: Required[
        Annotated[_Names, Rule(description="Column fields the balance cache is keyed by")]
    ]
    amounts: Required[
        Annotated[_Names, Rule(description="Numeric fields summed into the balance cache")]
    ]
    allow_negative: Annotated[
        bool,
        Rule(description="Without it a posting that drives a balance below zero is rejected"),
    ]


class Tree(TypedDict, total=False):
    """Records that form a tree through a link to their own entity."""

    parent: Required[
        Annotated[
            _Text, Rule(description="The link field to the same entity that holds the parent")
        ]
    ]
    max_depth: Annotated[
        int,
        Rule(ge=1, le=1000, description="Deepest root-to-leaf chain, the root counts as 1 (32)"),
    ]


class Stored(TypedDict, total=False):
    """Where the database column differs from what the field says (ADR 0013); never shown."""

    default: Annotated[
        JsonValue,
        Rule(description="Column default instead of the field's own default; null for none"),
    ]
    nullable: Annotated[
        bool,
        Rule(
            description="Whether the column accepts NULL (default: only without 'required' and"
            " without a default)"
        ),
    ]
    type: Annotated[
        Literal["uuid"],
        Rule(description="Column type of a 'data' field that holds a record id"),
    ]


class LineOf(TypedDict):
    """The field holds the id of a line of another document, checked at every save."""

    document: Annotated[
        _Text,
        Rule(
            description="Field of the document this row belongs to that names the other"
            " document. While it is empty, any line the user can read is accepted."
        ),
    ]
    entity: Annotated[
        str,
        Rule(
            pattern=r"^[a-z_][a-z0-9_]*\.[A-Za-z][A-Za-z0-9_]*$",
            description="Child entity of the line, for example sales.SalesOrderLine",
        ),
    ]


# -- Indexes -------------------------------------------------------------------
class IndexPart(TypedDict, total=False):
    """One part of an index that is more than a column name."""

    column: _Text
    expression: _Text
    descending: bool


type _IndexColumn = Annotated[
    Annotated[_Text, Tag("name")] | Annotated[IndexPart, Tag("part")],
    Discriminator(lambda value: "part" if isinstance(value, dict) else "name"),
]


class IndexArgs(TypedDict, total=False):
    """The keyword arguments of an index."""

    unique: bool
    where: Annotated[_Text, Rule(description="SQL condition of a partial index")]


class IndexData(IndexArgs, total=False):
    """An index as data."""

    name: Required[Annotated[str, Rule(pattern=r"^(ix|uq|ux)_[a-z0-9_]+$", max_length=63)]]
    columns: Required[Annotated[list[_IndexColumn], Rule(min_length=1)]]


class CheckData(TypedDict):
    """A CHECK constraint as data."""

    name: Annotated[str, Rule(pattern=r"^ck_[a-z0-9_]+$", max_length=63)]
    expression: _Text


# -- Fields: what is stored under 'options' ------------------------------------
class FieldOptions(TypedDict, total=False):
    """Settings of the widget that every field type has."""

    help: Annotated[_Text, Rule(description="Help text under the field")]
    in_grid: Annotated[
        bool,
        Rule(
            description="Child entities: the parent's line grid shows this column. Without any"
            " marked column it shows all of them; the rest stays reachable in the row's sheet."
            " The parent's form view can choose otherwise."
        ),
    ]
    width: Annotated[
        float,
        Rule(
            gt=0,
            description="Child entities: width of the column in the parent's line grid, in"
            " pixels at the browser's normal text size. Without it the type decides.",
        ),
    ]


class TextOptions(FieldOptions, total=False):
    """Settings of text fields."""

    max_length: Annotated[int, Rule(ge=1, description="Longest text accepted")]


class AmountOptions(FieldOptions, total=False):
    """Settings of amounts."""

    currency_field: Annotated[
        _Text,
        Rule(
            description="The field that holds the currency code of this amount. A field of the"
            " same entity, or for the rows of a child entity 'parent.<field>', a field of the"
            " document that holds them. Reports add up amounts per currency with it. An amount"
            " that names none, and is not 'company_currency', has an unknown currency."
        ),
    ]
    company_currency: Annotated[
        bool,
        Rule(
            description="Every value is in the company's own currency, whatever the document's"
            " is. Excludes 'currency_field'."
        ),
    ]
    unit_price: Annotated[
        bool,
        Rule(
            description="A price per unit. Shows every stored decimal place, at least as many as"
            " the currency has, where an amount is rounded to the currency's."
        ),
    ]


class SelectOptions(FieldOptions, total=False):
    """Settings of select fields."""

    choices: Required[_Choices]


class SelectListOptions(FieldOptions, total=False):
    """Settings of a list of values; without choices any value is accepted."""

    choices: _Choices


class DynamicLinkOptions(FieldOptions, total=False):
    """Settings of dynamic links."""

    entity_field: Annotated[
        _Text, Rule(description="The field that holds the key of the linked entity")
    ]


# -- Fields: keyword arguments -------------------------------------------------
class FieldArgs(FieldOptions, total=False):
    """What every field type accepts."""

    label: Annotated[
        str | None,
        Rule(
            max_length=MAX_LABEL,
            description="Shown to users; derived from the field's name when left out",
        ),
    ]
    description: str
    required: bool
    read_only: bool
    unique: bool
    in_list_view: bool
    in_filter: bool
    permlevel: Annotated[int, Rule(ge=0)]
    allow_on_submit: bool
    depends_on: str
    ignore_user_permissions: bool
    personal_data: Annotated[
        bool,
        Rule(
            description="GDPR flag (ARCHITECTURE.md section 19): the field holds personal data"
            " and is irreversibly replaced by the anonymization service. Module patches may set"
            " it; tenant customizations inherit it from the payload."
        ),
    ]
    server_default: Annotated[
        bool,
        Rule(
            description="The effective default is owned by the server (country pack or tenant"
            " settings). New-document forms leave the field blank and omit it from the POST"
            " until the user edits it."
        ),
    ]
    storage: Literal["column", "custom", "virtual"]
    column: Stored


class TextArgs(FieldArgs, TextOptions, total=False):
    """Text."""

    default: str


class DataArgs(TextArgs, total=False):
    """One line of text."""

    line_of: LineOf


class IntArgs(FieldArgs, total=False):
    """Whole numbers."""

    default: int


class NumberArgs(FieldArgs, total=False):
    """Numbers with decimals."""

    default: float


class AmountArgs(NumberArgs, AmountOptions, total=False):
    """Money."""


class CheckArgs(FieldArgs, total=False):
    """Yes or no."""

    default: bool


class TextDefaultArgs(FieldArgs, total=False):
    """A field whose default is written as text: a choice or a date (``2026-12-31``)."""

    default: str


class SelectListArgs(FieldArgs, total=False):
    """Several of a list."""

    default: list[str]


class JsonArgs(FieldArgs, total=False):
    """Any JSON value."""

    default: JsonValue


class LinkArgs(FieldArgs, total=False):
    """A link to one entity."""

    default: str
    on_delete: OnDelete


class DynamicLinkArgs(FieldArgs, DynamicLinkOptions, total=False):
    """A link whose entity another field names."""


class ChangeOptions(TextOptions, total=False):
    """The settings of a field that a patch may change."""

    choices: _Choices


class ChangeArgs(ChangeOptions, total=False):
    """What a patch may change about a field."""

    label: _Text
    required: bool
    read_only: bool
    unique: bool
    in_list_view: bool
    in_filter: bool
    permlevel: Annotated[int, Rule(ge=0)]


class TargetData(TypedDict):
    """The other entity of a link or of rows."""

    target: Target


# -- Columns that are not fields -----------------------------------------------
class ColumnArgs(TypedDict, total=False):
    """What every declared column accepts."""

    required: bool
    description: str
