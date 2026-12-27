"""What a module adds to the entity of another module (ARCHITECTURE.md section 10.1)."""

from __future__ import annotations

from collections.abc import Mapping
from functools import cache
from typing import Annotated, Any, ClassVar, Required, Unpack, override

from pydantic import Field as Rule

from erp_core.definitions.classes import Declared, read_class
from erp_core.definitions.contradictions import repeated_names, unfit_defaults
from erp_core.definitions.fields import FIELD_TYPES, Field
from erp_core.definitions.model import Definition, Problem, closed
from erp_core.definitions.options import MAX_PARTS, ChangeArgs, ChangeOptions, Target
from erp_core.definitions.parts import Part, list_of

__all__ = ["Change", "EntityPatch", "EntityPatchDefinition"]


class Change(Part):
    """What changes about a field that the entity already has.

    Rules only get stricter (section 8): a field may become required, never optional.
    """

    args = ChangeArgs
    nested = ChangeOptions

    def __init__(self, **options: Unpack[ChangeArgs]) -> None:
        super().__init__(options)

    @override
    def _named_data(self, name: str) -> dict[str, Any]:
        return {"name": name, **self.data}


class EntityPatch:
    """Fields for an entity of a module in ``depends``, defined by its subclass.

    ::

    class LoyalCustomer(EntityPatch):
        target = "crm.Customer"

        loyalty_tier = Link("loyalty.Tier", in_list_view=True)
        tax_number = Change(required=True)
    """

    target: ClassVar[Target]

    _declared: ClassVar[Declared[EntityPatchDefinition]]

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        body = read_class(cls, EntityPatch, Field, Change)
        lists = {"add_fields": body.of(Field), "modify_fields": body.of(Change)}
        data = {
            **body.options,
            **{key: [part.data for part in parts] for key, parts in lists.items() if parts},
        }
        cls._declared = Declared(
            EntityPatchDefinition, data, body.origin, lambda problem: body.locate(problem, lists)
        )


class EntityPatchDefinition(Definition):
    """An entity patch as data, the payload of a ``meta.patch`` row."""

    __slots__ = ()
    kind: ClassVar[str] = "entity patch"

    @property
    @override
    def key(self) -> str:
        """The entity it changes."""
        return str(self.to_json()["target"])

    @classmethod
    @override
    def contradictions(cls, data: Mapping[str, Any]) -> list[Problem]:
        if not {"add_fields", "modify_fields"} & set(data):
            return [Problem((), "adds no field and changes none")]
        return [
            *repeated_names(data, "add_fields", "modify_fields"),
            *unfit_defaults(data, "add_fields"),
        ]

    @classmethod
    @override
    @cache
    def schema(cls) -> type:
        return closed(
            "EntityPatchDefinition",
            {
                "target": Required[Target],
                "add_fields": Annotated[
                    list_of(FIELD_TYPES.values()), Rule(min_length=1, max_length=MAX_PARTS)
                ],
                "modify_fields": Annotated[
                    list[Change.schema()],  # type: ignore[misc]  # built at runtime
                    Rule(min_length=1, max_length=MAX_PARTS),
                ],
            },
        )
