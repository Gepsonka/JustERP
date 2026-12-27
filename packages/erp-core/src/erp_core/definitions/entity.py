"""Entities: the documents of the system (ARCHITECTURE.md section 7)."""

from __future__ import annotations

import keyword
import re
from collections.abc import Mapping
from functools import cache
from typing import Annotated, Any, ClassVar, Required, override

from pydantic import Field as Rule

from erp_core.definitions.classes import Declared, class_options, read_class
from erp_core.definitions.column import COLUMN_TYPES, Column
from erp_core.definitions.contradictions import (
    repeated_names,
    unfit_defaults,
    unknown_fields,
)
from erp_core.definitions.fields import FIELD_TYPES, Field
from erp_core.definitions.index import Index
from erp_core.definitions.model import Definition, Problem, closed
from erp_core.definitions.options import (
    MAX_LABEL,
    MAX_PARTS,
    CheckData,
    IndexData,
    Ledger,
    Naming,
    TableName,
    Tree,
)
from erp_core.definitions.parts import list_of

__all__ = ["Entity", "EntityDefinition", "derived_entity_label"]


def derived_entity_label(name: str) -> str:
    """The label of an entity that has none: ``SalesInvoice`` is "Sales Invoice"."""
    return re.sub(r"(?<!^)(?=[A-Z][a-z])", " ", name)


class Entity:
    """An entity, defined by its subclass.

    ::

        class Address(Entity):
            table = "crm.address"
            title_field = "address_line1"

            customer = Link("crm.Customer", in_filter=True)
            kind = Select("Billing", "Shipping", default="Billing")
            address_line1 = Text(required=True, personal_data=True)

    The attributes below are its options, every other attribute is a field (or
    a :mod:`~erp_core.definitions.column`), in the order they are written in. A
    field that is called like an option or a Python keyword gets an underscore
    at the end: ``description_ = Text()``. The key is ``<module>.<class name>``.
    """

    table: ClassVar[TableName]
    label: ClassVar[
        Annotated[
            str,
            Rule(
                pattern=r"\S",
                max_length=MAX_LABEL,
                description="Derived from the name of the class when left out",
            ),
        ]
    ]
    module: ClassVar[
        Annotated[str, Rule(pattern=r"\S", description="The schema of the table when left out")]
    ]
    description: ClassVar[str]
    submittable: ClassVar[bool]
    singleton: ClassVar[
        Annotated[bool, Rule(description="Settings: one record per tenant, with a fixed name")]
    ]
    is_child: ClassVar[
        Annotated[bool, Rule(description="Rows that live and die with a document of the parent")]
    ]
    people_only: ClassVar[
        Annotated[
            bool,
            Rule(
                description="Closed to service accounts (ADR 0014): records that configure the"
                " system or belong to one person. No scope can open them. Settings entities"
                " (singleton) are closed without it."
            ),
        ]
    ]
    attachments: ClassVar[
        Annotated[
            bool,
            Rule(
                description="Show the attachments section on the document form (section 20)."
                " Files are stored in core.attachment on RustFS/S3, never on the document row."
            ),
        ]
    ]
    track_changes: ClassVar[bool]
    naming: ClassVar[Naming]
    title_field: ClassVar[str]
    search_fields: ClassVar[list[str]]
    ledger: ClassVar[Ledger]
    tree: ClassVar[Tree]
    checks: ClassVar[
        Annotated[
            dict[str, str],
            Rule(
                description="CHECK constraints by name: SQL conditions over the row's own"
                " columns, with built-in functions only and keywords in upper case, because the"
                " text is copied into the migration"
            ),
        ]
    ]
    indexes: ClassVar[list[Index]]

    _declared: ClassVar[Declared[EntityDefinition]]

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        body = read_class(cls, Entity, Field, Column)
        lists = {"fields": body.of(Field), "internal_columns": body.of(Column)}
        table = body.options.get("table")
        data = {
            "entity": cls.__name__,
            "label": derived_entity_label(cls.__name__),
            **({"module": table.partition(".")[0]} if isinstance(table, str) else {}),
            **body.options,
            **constraints(body.options),
            "fields": [part.data for part in lists["fields"]],
        }
        if lists["internal_columns"]:
            data["internal_columns"] = [part.data for part in lists["internal_columns"]]
        cls._declared = Declared(
            EntityDefinition, data, body.origin, lambda problem: body.locate(problem, lists)
        )


def constraints(options: dict[str, Any]) -> dict[str, Any]:
    """``checks`` and ``indexes`` of a class body in the form of the data."""
    data: dict[str, Any] = {}
    if isinstance(checks := options.get("checks"), dict):
        data["checks"] = [
            {"name": name, "expression": condition} for name, condition in checks.items()
        ]
    if isinstance(indexes := options.get("indexes"), list):
        data["indexes"] = [index.data if isinstance(index, Index) else index for index in indexes]
    return data


class EntityDefinition(Definition):
    """An entity as data."""

    __slots__ = ()
    kind: ClassVar[str] = "entity"

    @property
    @override
    def key(self) -> str:
        data = self.to_json()
        return f"{data['module']}.{data['entity']}"

    @classmethod
    @override
    def contradictions(cls, data: Mapping[str, Any]) -> list[Problem]:
        parts = ("fields", "internal_columns")
        name = data["entity"]
        return [
            *(
                [Problem(("entity",), f"{name!r} is a word of Python")]
                if keyword.iskeyword(name)
                else []
            ),
            *repeated_names(data, *parts),
            *repeated_names(data, "checks"),
            *repeated_names(data, "indexes"),
            *unfit_defaults(data, *parts),
            *unknown_fields(data),
        ]

    @classmethod
    @override
    @cache
    def schema(cls) -> type:
        options = {
            key: hint for key, hint in class_options(Entity).items() if not key.startswith("_")
        }
        return closed(
            "EntityDefinition",
            {
                "entity": Required[
                    Annotated[str, Rule(pattern=r"^[A-Za-z][A-Za-z0-9_]*$", max_length=63)]
                ],
                **options,
                **{key: Required[options[key]] for key in ("module", "table", "label")},
                "fields": Required[
                    Annotated[list_of(FIELD_TYPES.values()), Rule(max_length=MAX_PARTS)]
                ],
                "internal_columns": Annotated[
                    list_of(COLUMN_TYPES.values()),
                    Rule(
                        max_length=MAX_PARTS,
                        description="Columns of the table that no user sees and only the"
                        " module's own code uses",
                    ),
                ],
                "checks": Annotated[list[CheckData], Rule(max_length=MAX_PARTS)],
                "indexes": Annotated[list[IndexData], Rule(max_length=MAX_PARTS)],
            },
        )
