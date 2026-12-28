"""Saved list filters that lead to an anonymized person (issue #568).

People save filters under a name of their own ("Kovács Anna", ``email = ...``), and
such a filter is a copy of the value. An anonymization deletes it, whoever saved it.

:func:`filters_about` asks the database before the values go. A condition leads to the
person when it finds a record in scope, compared as a list compares it (but upper and
lower case are the same here), and no record outside: "city = Budapest" says nothing
about one person, and a colleague may need it. A value that a condition only leaves out
or takes as a limit counts like one that it looks for. The name of a filter leads to a
person when it has words of their values, and no other record has the same words there.

When in doubt, a filter goes; the result of the run says how many did.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from erp_core.custom_values import custom_value_sql
from erp_core.data import NOW, update
from erp_core.filters import FieldType, FilterError, FilterField, coerce_value
from erp_core.sdk.query import filter_fields, read_spec
from erp_core.tables import USER_VIEW_SETTINGS

from erp_compliance import common

__all__ = ["SavedFilters", "delete_filters", "filters_about"]

_RANGES: Final = frozenset({"<", "<=", ">", ">="})

#: ``$1`` is the tenant and ``$2`` the records in scope.
_FIRST_VALUE: Final = 3

#: Shorter words, and digits alone, are in too many names: "Top 5", "Orders 2026".
_WORD: Final = re.compile(r"(?=.*[^\d])\w{3,}")


@dataclass(frozen=True, slots=True)
class SavedFilters:
    """The filters of one person's list that stay, and how many go."""

    id: UUID
    settings: dict[str, Any]
    gone: int


@dataclass(frozen=True, slots=True)
class _Condition:
    """SQL about one record with its values, numbered from ``$3``."""

    sql: str
    values: list[Any]


@dataclass(slots=True)
class _Scope:
    """The records of one type that lose their values."""

    connection: Any
    tenant_id: UUID
    table: str
    ids: Collection[UUID]
    #: The personal fields that are erased, as a list filters by them.
    fields: Mapping[str, FilterField]

    async def leads_there(self, conditions: list[_Condition]) -> bool:
        """Whether a record in scope meets all ``conditions``, and none outside does."""
        parts: list[str] = []
        values: list[Any] = []
        for condition in conditions:
            parts.append(_shifted(condition.sql, len(values)))
            values += condition.values
        sql = (
            f"SELECT 1 FROM {self.table}"  # noqa: S608 quoted identifiers
            f" WHERE tenant_id = $1 AND {' AND '.join(parts)}"
        )
        arguments = [self.tenant_id, list(self.ids), *values]
        if not await self.connection.fetchval(
            f"{sql} AND id = ANY($2::uuid[]) LIMIT 1", *arguments
        ):
            return False
        return not await self.connection.fetchval(
            f"{sql} AND deleted_at IS NULL AND id <> ALL($2::uuid[]) LIMIT 1", *arguments
        )

    def text(self, name: str) -> str:
        """The value of a field as text."""
        declared = self.fields[name]
        if declared.fieldtype == "decimal":  # 1250 and 1250.00 are the same
            return f"trim_scale({self.value(name)}::numeric)::text"
        if declared.custom_key is not None:
            return f"(custom ->> '{declared.custom_key}')"
        return f"{common.qi(declared.column)}::text"

    def value(self, name: str) -> str:
        """The value of a field as its type compares it."""
        declared = self.fields[name]
        if declared.fieldtype == "text":
            return f"lower({self.text(name)})"
        if declared.custom_key is not None:
            return custom_value_sql(declared.custom_key, declared.fieldtype, tenant="$1")
        return common.qi(declared.column)


async def filters_about(
    engine: common.EngineHandle,
    records: Mapping[str, Collection[UUID]],
    erased: Mapping[str, Collection[str]],
) -> list[SavedFilters]:
    """The saved filters that lead to ``records`` by one of the fields ``erased`` (by type).

    Call it while the records have their old values; :func:`delete_filters` does the
    rest. Until the end of the transaction nobody can change the settings it read.
    """
    rows = await engine.tx.connection.fetch(
        "SELECT id, entity_key, settings FROM core.user_view_settings"
        " WHERE tenant_id = $1 AND entity_key = ANY($2::text[]) ORDER BY id FOR UPDATE",
        engine.tenant_id,
        [entity for entity in records if erased.get(entity)],
    )
    scopes: dict[str, _Scope] = {}
    found = []
    for row in rows:
        settings = json.loads(row["settings"])
        saved = settings.get("saved_filters") or []
        if not saved:
            continue
        entity = str(row["entity_key"])
        if entity not in scopes:
            scopes[entity] = await _scope(engine, entity, records[entity], erased[entity])
        scope = scopes[entity]
        kept = [
            item
            for item in saved
            if not await _named_after(scope, str(item.get("name", "")))
            and not await _looks_for(scope, item.get("filter"))
        ]
        if len(kept) < len(saved):
            found.append(
                SavedFilters(row["id"], {**settings, "saved_filters": kept}, len(saved) - len(kept))
            )
    return found


async def delete_filters(connection: Any, *, tenant_id: UUID, found: list[SavedFilters]) -> int:
    """Delete what :func:`filters_about` found; the number of filters."""
    for one in found:
        await update(
            connection,
            USER_VIEW_SETTINGS,
            one.id,
            {"settings": json.dumps(one.settings), "modified_at": NOW},
            tenant_id=tenant_id,
        )
    return sum(one.gone for one in found)


async def _scope(
    engine: common.EngineHandle, entity: str, ids: Collection[UUID], erased: Collection[str]
) -> _Scope:
    bundle, _ = await read_spec(engine.tx, engine.tenant_id, entity)
    declared = filter_fields(bundle.spec)
    return _Scope(
        engine.tx.connection,
        engine.tenant_id,
        f"{common.qi(bundle.schema)}.{common.qi(bundle.table)}",
        ids,
        {name: declared[name] for name in sorted(erased) if name in declared},
    )


# ---------------------------------------------------------------------------
# Conditions
# ---------------------------------------------------------------------------
async def _looks_for(scope: _Scope, node: Any) -> bool:
    """Whether a condition of a filter, or several that go together, lead to the scope."""
    if not isinstance(node, dict):
        return False
    if "field" in node:
        return await _any_leads_there(scope, _conditions(scope, node))
    children = node.get("and") or node.get("or") or []
    for child in children:
        if await _looks_for(scope, child):
            return True
    # "first name = Anna" and "last name = Kovács" each fit others as well.
    together = [
        _one_of(conditions)
        for child in children
        if "and" in node and (conditions := _conditions(scope, child))
    ]
    return len(together) > 1 and await scope.leads_there(together)


async def _any_leads_there(scope: _Scope, conditions: list[_Condition]) -> bool:
    for condition in conditions:
        if await scope.leads_there([condition]):
            return True
    return False


def _conditions(scope: _Scope, node: Any) -> list[_Condition]:
    """What one condition on an erased field says about a record, value by value."""
    if not isinstance(node, dict) or not isinstance(node.get("field"), str):
        return []
    name, op, value = node["field"].removeprefix("custom."), node.get("op"), node.get("value")
    if name not in scope.fields or value is None or op == "is_null":
        return []
    target, text, fieldtype = scope.value(name), scope.text(name), scope.fields[name].fieldtype
    operands = value if isinstance(value, list) else [value]
    if op == "like":
        return [_Condition(f"lower({text}) LIKE lower($3::text)", [str(value)])]
    try:
        bound = [_operand(operand, fieldtype, name) for operand in operands]
    except FilterError:
        # The list refuses it, but it can still show the value.
        return [_Condition(f"lower({text}) = lower($3::text)", [str(one)]) for one in operands]
    parameter = "lower($3::text)" if fieldtype == "text" else "$3"
    found = [_Condition(f"{target} = {parameter}", [one]) for one in bound]
    if op in _RANGES:
        found.append(_Condition(f"{target} {op} {parameter}", bound))
    if op == "between":
        upper = parameter.replace("$3", "$4")
        found.append(_Condition(f"{target} BETWEEN {parameter} AND {upper}", bound))
    return found


def _operand(value: Any, fieldtype: FieldType, name: str) -> Any:
    # The settings keep a number for a custom text field as it was typed.
    return coerce_value(str(value) if fieldtype == "text" else value, fieldtype, name=name)


def _one_of(conditions: list[_Condition]) -> _Condition:
    parts: list[str] = []
    values: list[Any] = []
    for condition in conditions:
        parts.append(_shifted(condition.sql, len(values)))
        values += condition.values
    return _Condition(f"({' OR '.join(parts)})", values)


def _shifted(sql: str, by: int) -> str:
    """``sql`` with its own values (from ``$3``) numbered ``by`` further."""
    return re.sub(
        r"\$(\d+)",
        lambda match: f"${int(match[1]) + (by if int(match[1]) >= _FIRST_VALUE else 0)}",
        sql,
    )


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------
async def _named_after(scope: _Scope, title: str) -> bool:
    """Whether the name of a filter leads to the scope."""
    words = re.findall(r"[^\W_]+", title.lower())
    if not words or not scope.fields:
        return False
    whole = f" {' '.join(words)} "
    # A value in full, or a name that is nothing but a part of one.
    for name in scope.fields:
        value = _words_of(scope.text(name))
        in_full = _Condition(
            f"(length({value}) > 4 AND strpos($3::text, {value}) > 0"
            f" OR strpos({value}, $3::text) > 0)",
            [whole],
        )
        if await scope.leads_there([in_full]):
            return True
    return await _shares_words(scope, [word for word in dict.fromkeys(words) if _WORD.match(word)])


async def _shares_words(scope: _Scope, words: list[str]) -> bool:
    """Whether some record in scope is the only one with the ``words`` that it has."""
    has = [
        _Condition(
            f"coalesce(strpos({_words_of(scope.text(name), local=True)}, $3::text) > 0, false)",
            [f" {word} "],
        )
        for name, declared in scope.fields.items()
        if declared.fieldtype == "text"
        for word in words
    ]
    if not has:
        return False
    flags = ", ".join(_shifted(one.sql, index) for index, one in enumerate(has))
    rows = await scope.connection.fetch(
        f"SELECT DISTINCT ARRAY[{flags}] AS has FROM {scope.table}"  # noqa: S608 quoted identifiers
        " WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
        scope.tenant_id,
        list(scope.ids),
        *(value for one in has for value in one.values),
    )
    for row in rows:
        shared = [one for one, there in zip(has, row["has"], strict=True) if there]
        if shared and await scope.leads_there(shared):
            return True
    return False


def _words_of(text: str, *, local: bool = False) -> str:
    """SQL for the words of ``text``, each between spaces; ``local`` without email domains."""
    if local:
        text = f"regexp_replace({text}, '@[^[:space:]]*', ' ', 'g')"
    return f"(' ' || trim(regexp_replace(lower({text}), '[^[:alnum:]]+', ' ', 'g')) || ' ')"
