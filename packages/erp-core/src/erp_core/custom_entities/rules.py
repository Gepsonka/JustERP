"""What an entity made in the app can be, beyond the rules every definition has.

The model (:class:`~erp_core.definitions.EntityDefinition`) says what a
definition is. Here is what administrators cannot use because it needs a module,
what has to fit the rest of the system, and what a later version may change.
Nothing here reads the database: :mod:`erp_core.custom_entities.drafts` brings
the :class:`Surroundings`.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from erp_core import errors
from erp_core.custom_entities.copies import Wanted, choose_copies, wanted_copies
from erp_core.custom_entities.names import ENTITY_NAME, NAMESPACE, key_of
from erp_core.custom_entities.source import HIDDEN_COLUMNS
from erp_core.definitions.entity import EntityDefinition
from erp_core.definitions.model import Problem, limited
from erp_core.definitions.plain import readable
from erp_core.kernel.schema import KERNEL_METADATA
from erp_core.kernel.schema.records import COPY_COLUMNS, RECORD_TABLE, ROW_TABLE
from erp_core.metadata.currency_fields import currency_field_problems
from erp_core.naming import parse_series

__all__ = ["Change", "Surroundings", "Target", "changes", "completed", "find_problems", "remarks"]


@dataclass(frozen=True, slots=True)
class Target:
    """An entity that a field can name."""

    is_child: bool
    made_in_app: bool


@dataclass(frozen=True, slots=True)
class Surroundings:
    """What a definition has to fit."""

    #: Every entity the company has, by key.
    targets: Mapping[str, Target]
    roles: frozenset[str]
    #: The definition in use, if there is one.
    applied: Mapping[str, Any] | None = None
    applied_permissions: Sequence[Mapping[str, Any]] = ()
    #: How many records there are, trash included.
    records: int = 0
    #: Whether whoever applies administers the company.
    by_admin: bool = True
    #: The column of every copy in use, with its field.
    copies: Mapping[str, str] = field(default_factory=dict)
    #: The entities with rows of this one, by key.
    parents: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Change:
    """One thing that applying does."""

    #: ``entity_added``, ``field_added``, ``field_removed``, ``field_changed``,
    #: ``entity_changed`` or ``permissions_changed``.
    kind: str
    #: The field, for changes of one.
    field: str | None = None
    #: The options that are different, for changes of something that was there.
    options: tuple[str, ...] = ()


def completed(draft: Mapping[str, Any]) -> dict[str, Any]:
    """A draft with what the engine decides.

    That is the namespace, the shared table, and the numbers of documents that
    have no series (``VEHICLE-00001``).
    """
    if draft.get("is_child") is True:
        return {**draft, "module": NAMESPACE, "table": ROW_TABLE}
    series = {"series": f"{str(draft.get('entity')).upper()}-.#####"}
    return {"naming": series, **draft, "module": NAMESPACE, "table": RECORD_TABLE}


# ---------------------------------------------------------------------------
# Problems
# ---------------------------------------------------------------------------
def find_problems(
    draft: Mapping[str, Any], permissions: Sequence[Any], around: Surroundings
) -> list[Problem]:
    """What keeps a draft from being applied, with where it is.

    Paths start with ``definition`` or ``permissions``.
    """
    refused = [_under("definition", problem) for problem in limited(_refused(draft))]
    if refused:
        return refused
    data = completed(draft)
    broken = [_under("definition", problem) for problem in EntityDefinition.problems(data)]
    return broken or limited(_misfits(data, permissions, around))


def _under(root: str, problem: Problem) -> Problem:
    return Problem((root, *problem.path), problem.message)


def _misfits(
    data: Mapping[str, Any], permissions: Sequence[Any], around: Surroundings
) -> Iterator[Problem]:
    for check in (_names, _rows, _tree, _series, _links, _uses, _currencies):
        yield from (_under("definition", problem) for problem in check(data, around))
    if around.applied is not None:
        impossible = _impossible_changes(data, around.applied, around)
        yield from (_under("definition", problem) for problem in impossible)
        if not around.by_admin and list(permissions) != list(around.applied_permissions):
            yield Problem(("permissions",), "only an administrator can change who sees the records")
    yield from (_under("permissions", problem) for problem in _roles(data, permissions, around))


_OF_A_MODULE: Final = "is only possible in a module"
_ENTITY_REFUSALS: Final = {
    "module": "cannot be chosen: entities made in the app have a namespace of their own",
    "table": "cannot be chosen: entities made in the app share one table",
    "checks": f"{_OF_A_MODULE}: it is SQL",
    "indexes": "is not needed: the system keeps what lists filter and sort by fast",
    "internal_columns": _OF_A_MODULE,
    "ledger": f"{_OF_A_MODULE}: its code has to post the entries",
    "singleton": "is not possible yet for entities made in the app",
}
_FIELD_REFUSALS: Final = {
    "storage": "cannot be chosen: the system stores the values",
    "column": "cannot be chosen: the system stores the values",
    "server_default": f"{_OF_A_MODULE}: its code has to give the value",
    "on_delete": f"{_OF_A_MODULE}: records that are linked to cannot be deleted",
    "line_of": _OF_A_MODULE,
}
_TYPE_REFUSALS: Final = {"computed": f"{_OF_A_MODULE}: its code computes the value"}


def _refused(draft: Mapping[str, Any]) -> Iterator[Problem]:
    """Options of the model that need a module, before its rules would confuse the reader."""
    for option, reason in _ENTITY_REFUSALS.items():
        if draft.get(option) not in (None, False):
            yield Problem((option,), reason)
    fields = draft.get("fields")
    for index, item in enumerate(fields if isinstance(fields, list) else []):
        if not isinstance(item, dict):
            continue
        for option, reason in _FIELD_REFUSALS.items():
            if item.get(option) not in (None, False):
                yield Problem(("fields", index, option), reason)
        kind = item.get("type")
        if isinstance(kind, str) and kind in _TYPE_REFUSALS:
            yield Problem(("fields", index, "type"), _TYPE_REFUSALS[kind])


#: Names that a record has anyway, or that a copy has in the shared tables.
_TAKEN: Final = HIDDEN_COLUMNS | {
    column.name
    for table in (RECORD_TABLE, ROW_TABLE)
    for column in KERNEL_METADATA.tables[table].columns
}


def _names(data: Mapping[str, Any], _around: Surroundings) -> Iterator[Problem]:
    if ENTITY_NAME.fullmatch(data["entity"]) is None:
        yield Problem(
            ("entity",), "must start with a capital letter and have only letters and digits"
        )
    for index, item in enumerate(data["fields"]):
        if item["name"] in _TAKEN:
            yield Problem(
                ("fields", index, "name"), f"{item['name']!r} is a name that the system uses"
            )


_FILES: Final = frozenset({"attachment", "image"})


def _rows(data: Mapping[str, Any], _around: Surroundings) -> Iterator[Problem]:
    if not data.get("is_child"):
        return
    for option in ("submittable", "tree", "naming", "people_only"):
        if data.get(option):
            yield Problem((option,), "is not possible for rows: they belong to a document")
    for index, item in enumerate(data["fields"]):
        if item["type"] in _FILES:
            yield Problem(("fields", index, "type"), "files belong to a document, not to a row")
        elif item["type"] == "table":
            yield Problem(("fields", index, "type"), "rows cannot have rows of their own")


def _tree(data: Mapping[str, Any], _around: Surroundings) -> Iterator[Problem]:
    if tree := data.get("tree"):
        fields = {item["name"]: item for item in data["fields"]}
        parent = fields.get(tree["parent"], {})
        if parent.get("type") != "link" or parent.get("target") != key_of(data["entity"]):
            yield Problem(("tree", "parent"), "must be a link field to the entity itself")


def _series(data: Mapping[str, Any], _around: Surroundings) -> Iterator[Problem]:
    if not (naming := data.get("naming")):
        return
    try:
        pattern = parse_series(naming["series"])
    except errors.ValidationError as error:
        yield Problem(("naming", "series"), str(error))
        return
    known = {item["name"] for item in data["fields"]}
    for name in dict.fromkeys(pattern.field_names):
        if name not in known:
            yield Problem(("naming", "series"), f"there is no field {name!r}")


def _links(data: Mapping[str, Any], around: Surroundings) -> Iterator[Problem]:
    own_key = key_of(data["entity"])
    own = Target(is_child=bool(data.get("is_child")), made_in_app=True)
    targets = {**around.targets, own_key: own}
    names = {item["name"] for item in data["fields"]}
    for index, item in enumerate(data["fields"]):
        if item["type"] == "dynamic_link":
            named = item.get("options", {}).get("entity_field")
            if named not in names:
                yield Problem(
                    ("fields", index, "options", "entity_field"),
                    "must be the field that holds the entity of the link",
                )
        if item["type"] not in ("link", "table"):
            continue
        path = ("fields", index, "target")
        target = targets.get(item["target"])
        if target is None:
            yield Problem(path, f"there is no entity {readable(item['target'])}")
        elif item["type"] == "link" and target.is_child:
            yield Problem(
                path, f"{item['target']} has rows of documents, which cannot be linked to"
            )
        elif item["type"] == "table" and not (target.is_child and target.made_in_app):
            yield Problem(path, "must be an entity for rows that was made in the app")


#: What a search inside texts can read.
_TEXTS: Final = frozenset({"data", "text", "long_text", "rich_text", "select"})
#: Types that no unique column can hold.
_KIND_NAMES: Final = {
    "text": "texts and choices",
    "number": "numbers",
    "date": "days",
    "moment": "moments",
    "link": "links",
}


def _uses(data: Mapping[str, Any], around: Surroundings) -> Iterator[Problem]:
    """Titles, searches and unique values."""
    types = {item["name"]: item["type"] for item in data["fields"]}
    for index, name in enumerate(data.get("search_fields", [])):
        if name != "name" and types[name] not in _TEXTS:
            yield Problem(("search_fields", index), f"{name!r} is no text")
    title = data.get("title_field", "name")
    if title != "name" and types[title] not in _TEXTS:
        yield Problem(("title_field",), f"{title!r} is no text")
    wanted = wanted_copies(data)
    has_unique = {wish.field for wish in wanted if wish.kind == "unique"}
    without = {wish.field for wish in _without_copy(wanted, data, around) if wish.kind == "unique"}
    for index, item in enumerate(data["fields"]):
        if not item.get("unique"):
            continue
        if item["name"] not in has_unique:
            yield Problem(("fields", index, "unique"), f"is not possible for {item['type']!r}")
        elif item["name"] in without:
            most = len(COPY_COLUMNS["unique"])
            yield Problem(("fields", index, "unique"), f"at most {most} fields can be unique")


def _without_copy(
    wanted: Sequence[Wanted], data: Mapping[str, Any], around: Surroundings
) -> list[Wanted]:
    names = {item["name"] for item in data["fields"]}
    taken = {column: name for column, name in around.copies.items() if name in names}
    return choose_copies(wanted, taken)[1]


def _currencies(data: Mapping[str, Any], around: Surroundings) -> Iterator[Problem]:
    definitions = {**around.parents, key_of(data["entity"]): data}
    return (Problem((), message) for message in currency_field_problems(definitions))


# -- Roles ---------------------------------------------------------------------
_GRANT_KEYS: Final = frozenset({"role", "permlevel", "rights", "if_owner"})
_MAX_LEVEL: Final = 9


def _roles(
    data: Mapping[str, Any], permissions: Sequence[Any], around: Surroundings
) -> Iterator[Problem]:
    from erp_core.permissions import RIGHTS

    if data.get("is_child") and permissions:
        yield Problem((), "rows have the roles of their document")
        return
    seen: set[tuple[Any, ...]] = set()
    for index, grant in enumerate(permissions):
        if not isinstance(grant, dict) or not {"role", "rights"} <= grant.keys() <= _GRANT_KEYS:
            yield Problem((index,), "must have 'role' and 'rights'")
            continue
        role, level, owner = grant["role"], grant.get("permlevel", 0), grant.get("if_owner", False)
        if not isinstance(role, str) or role not in around.roles:
            yield Problem((index, "role"), f"there is no role {readable(role)}")
            continue
        if type(level) is not int or not 0 <= level <= _MAX_LEVEL:
            yield Problem((index, "permlevel"), f"must be a whole number from 0 to {_MAX_LEVEL}")
            continue
        if type(owner) is not bool:
            yield Problem((index, "if_owner"), "must be true or false")
            continue
        rights = grant["rights"]
        if not isinstance(rights, list) or not rights or not all(r in RIGHTS for r in rights):
            yield Problem((index, "rights"), f"must be a list of {', '.join(RIGHTS)}")
        if (role, level, owner) in seen:
            yield Problem((index, "role"), f"{role!r} is there twice")
        seen.add((role, level, owner))


# ---------------------------------------------------------------------------
# From one version to the next
# ---------------------------------------------------------------------------
def changes(
    data: Mapping[str, Any], permissions: Sequence[Mapping[str, Any]], around: Surroundings
) -> list[Change]:
    """What applying ``data`` does to the definition in use."""
    if around.applied is None:
        return [Change("entity_added")]
    before = {item["name"]: item for item in around.applied["fields"]}
    after = {item["name"]: item for item in data["fields"]}
    found = [Change("field_removed", name) for name in before if name not in after]
    for name, item in after.items():
        if name not in before:
            found.append(Change("field_added", name))
        elif different := _different(before[name], item):
            found.append(Change("field_changed", name, different))
    own = _different(
        {key: value for key, value in around.applied.items() if key != "fields"},
        {key: value for key, value in data.items() if key != "fields"},
    )
    kept = [name for name in before if name in after]
    if kept != [name for name in after if name in before]:
        own = (*own, "order")
    if own:
        found.append(Change("entity_changed", None, own))
    if list(permissions) != list(around.applied_permissions):
        found.append(Change("permissions_changed"))
    return found


def _different(before: Mapping[str, Any], after: Mapping[str, Any]) -> tuple[str, ...]:
    keys = sorted({*before, *after})
    return tuple(key for key in keys if before.get(key) != after.get(key))


_NOT_YET: Final = "cannot be changed yet while there are records"


def _impossible_changes(
    data: Mapping[str, Any], applied: Mapping[str, Any], around: Surroundings
) -> Iterator[Problem]:
    """What the entity's records would not survive, and what only administrators may open."""
    if bool(data.get("is_child")) != bool(applied.get("is_child")):
        yield Problem(("is_child",), "cannot be changed: documents and rows are different things")
    before = {item["name"]: item for item in applied["fields"]}
    if not around.by_admin:
        yield from _changed_levels(data, before)
    if around.records:
        for option in ("submittable", "tree"):
            if (data.get(option) or None) != (applied.get(option) or None):
                yield Problem((option,), _NOT_YET)
        yield from _unfit_for_records(data, before)


def _changed_levels(
    data: Mapping[str, Any], before: Mapping[str, Mapping[str, Any]]
) -> Iterator[Problem]:
    for index, item in enumerate(data["fields"]):
        old = before.get(item["name"])
        if old is not None and item.get("permlevel", 0) != old.get("permlevel", 0):
            path = ("fields", index, "permlevel")
            yield Problem(path, "only an administrator can change who sees a field")


def _unfit_for_records(
    data: Mapping[str, Any], before: Mapping[str, Mapping[str, Any]]
) -> Iterator[Problem]:
    names = {item["name"] for item in data["fields"]}
    for name in before:
        if name not in names:
            yield Problem(("fields",), f"{name!r} cannot be removed yet while there are records")
    for index, item in enumerate(data["fields"]):
        old = before.get(item["name"])
        if old is not None:
            for option in _breaking(old, item):
                yield Problem(("fields", index, option), _NOT_YET)
        elif item.get("required"):
            message = "is not possible yet for a new field: the records there have no value"
            yield Problem(("fields", index, "required"), message)


def _breaking(before: Mapping[str, Any], after: Mapping[str, Any]) -> Iterator[str]:
    """The options of a field that existing values may not fit."""
    for option in ("type", "target", "unique"):
        if (before.get(option) or None) != (after.get(option) or None):
            yield option
    if after.get("required") and not before.get("required"):
        yield "required"
    old, new = before.get("options", {}), after.get("options", {})
    if _is_narrower(old, new):
        yield "options"


def _is_narrower(old: Mapping[str, Any], new: Mapping[str, Any]) -> bool:
    if "choices" in new and not set(old.get("choices", [None])) <= set(new["choices"]):
        return True
    return bool(new.get("max_length", math.inf) < old.get("max_length", math.inf))


# ---------------------------------------------------------------------------
# Good to know
# ---------------------------------------------------------------------------
def remarks(data: Mapping[str, Any], around: Surroundings) -> list[Problem]:
    """What does not stop a draft but is worth knowing before it is applied."""
    positions = {item["name"]: index for index, item in enumerate(data["fields"])}
    return [
        Problem(
            ("definition", "fields", positions[wish.field]),
            f"lists will filter and sort slowly by {wish.field!r}: the first"
            f" {len(COPY_COLUMNS[wish.kind])} fields with {_KIND_NAMES[wish.kind]} are fast",
        )
        for wish in _without_copy(wanted_copies(data), data, around)
        if wish.kind in _KIND_NAMES
    ]
