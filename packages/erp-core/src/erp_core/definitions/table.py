"""Tables without an entity: job records, logs and secrets (ADR 0013)."""

from __future__ import annotations

from collections.abc import Mapping
from functools import cache
from typing import Annotated, Any, ClassVar, Required, override

from pydantic import Field as Rule

from erp_core.definitions.classes import Declared, class_options, read_class
from erp_core.definitions.column import COLUMN_TYPES, Column
from erp_core.definitions.contradictions import repeated_names, unfit_defaults
from erp_core.definitions.entity import constraints
from erp_core.definitions.index import Index
from erp_core.definitions.model import Definition, Problem, closed
from erp_core.definitions.options import MAX_PARTS, CheckData, IndexData, TableName
from erp_core.definitions.parts import list_of

__all__ = ["Table", "TableDefinition"]


class Table:
    """A table that only the module's own code reads, defined by its subclass.

    ::

        class WebhookSecret(Table):
            \"\"\"Encrypted signing secrets, apart from the subscription.\"\"\"

            table = "webhooks.webhook_secret"

            secret_cipher = Text(required=True)
            created_at = DateTime(required=True)

    The first paragraph of the docstring is its description. The column types
    are those of :mod:`erp_core.definitions.column`.
    """

    table: ClassVar[TableName]
    description: ClassVar[
        Annotated[
            str,
            Rule(
                min_length=1,
                description="What the table holds and why it is not an entity; the first"
                " paragraph of the docstring when left out",
            ),
        ]
    ]
    document: ClassVar[
        Annotated[
            bool,
            Rule(
                description="Give it the standard columns, keys and indexes of an entity table"
                " (name, docstatus, version, ...)"
            ),
        ]
    ]
    primary_key: ClassVar[
        Annotated[
            list[str],
            Rule(
                min_length=1,
                description="Key columns after tenant_id, instead of a generated 'id'",
            ),
        ]
    ]
    checks: ClassVar[dict[str, str]]
    indexes: ClassVar[list[Index]]

    _declared: ClassVar[Declared[TableDefinition]]

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        body = read_class(cls, Table, Column)
        summary = body.summary()
        data = {
            **({"description": summary} if summary else {}),
            **body.options,
            **constraints(body.options),
            "columns": [part.data for part in body.parts],
        }
        cls._declared = Declared(
            TableDefinition,
            data,
            body.origin,
            lambda problem: body.locate(problem, {"columns": body.parts}),
        )


class TableDefinition(Definition):
    """A table without an entity as data."""

    __slots__ = ()
    kind: ClassVar[str] = "table"

    @property
    @override
    def key(self) -> str:
        return str(self.to_json()["table"])

    @classmethod
    @override
    def contradictions(cls, data: Mapping[str, Any]) -> list[Problem]:
        return [
            *repeated_names(data, "columns"),
            *repeated_names(data, "checks"),
            *repeated_names(data, "indexes"),
            *unfit_defaults(data, "columns"),
        ]

    @classmethod
    @override
    @cache
    def schema(cls) -> type:
        options = class_options(Table)
        return closed(
            "TableDefinition",
            {
                **{key: Required[options[key]] for key in ("table", "description")},
                "document": options["document"],
                "primary_key": options["primary_key"],
                "columns": Required[
                    Annotated[
                        list_of(COLUMN_TYPES.values()), Rule(min_length=1, max_length=MAX_PARTS)
                    ]
                ],
                "checks": Annotated[list[CheckData], Rule(max_length=MAX_PARTS)],
                "indexes": Annotated[list[IndexData], Rule(max_length=MAX_PARTS)],
            },
        )
