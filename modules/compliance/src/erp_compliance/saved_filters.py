"""Saved list filters that lead to an anonymized person (issue #568).

People save filters under a name of their own ("Kovács Anna", ``email = ...``), and
such a filter is a copy of the value. An anonymization deletes it, whoever saved it.

:func:`filters_about` asks the database before the values go. A condition leads to the
person when it finds a record in scope, compared as a list compares it (but upper and
lower case are the same here), and no record outside: "city = Budapest" says nothing
about one person, and a colleague may need it. A value that a condition only leaves out
or takes as a limit counts like one that it looks for.

A condition that finds nobody can still show the person: with a former name, a part of
the name, or a phone number written in another way. So the texts in conditions and the
name of the filter are also compared with all values that the person has or had
(:mod:`erp_compliance.known_values`). They lead to the person when they have words of these
values, and no record outside has the same words there.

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
from erp_compliance.known_values import (
    LAST_DIGITS,
    KnownValues,
    folded,
    phone_numbers,
    plain_number,
    read_history,
    words,
    words_sql,
)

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
    #: The pattern of a "like", to compare with former values.
    pattern: str | None = None


@dataclass(slots=True)
class _Scope:
    """The records of one type that lose their values."""

    connection: Any
    tenant_id: UUID
    table: str
    ids: Collection[UUID]
    #: The personal fields that are erased, as a list filters by them.
    fields: Mapping[str, FilterField]
    known: KnownValues

    async def leads_there(self, conditions: list[_Condition]) -> bool:
        """Whether a record in scope meets all ``conditions``, and none outside does."""
        return await self._meets(conditions, "id = ANY($2::uuid[])") and not await self.others(
            conditions
        )

    async def others(self, conditions: list[_Condition]) -> bool:
        """Whether a record outside the scope meets all ``conditions``."""
        return await self._meets(conditions, "deleted_at IS NULL AND id <> ALL($2::uuid[])")

    async def _meets(self, conditions: list[_Condition], which: str) -> bool:
        parts: list[str] = []
        values: list[Any] = []
        for condition in conditions:
            parts.append(_shifted(condition.sql, len(values)))
            values += condition.values
        found = await self.connection.fetchval(
            f"SELECT 1 FROM {self.table}"  # noqa: S608 quoted identifiers
            f" WHERE tenant_id = $1 AND {which} AND {' AND '.join(parts)} LIMIT 1",
            self.tenant_id,
            list(self.ids),
            *values,
        )
        return found is not None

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
            if not await _names_somebody(scope, str(item.get("name", "")))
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
    fields = {name: declared[name] for name in sorted(erased) if name in declared}
    table = f"{common.qi(bundle.schema)}.{common.qi(bundle.table)}"
    scope = _Scope(engine.tx.connection, engine.tenant_id, table, ids, fields, KnownValues([]))
    former = await read_history(engine.tx.connection, engine.tenant_id, ids, fields)
    scope.known = KnownValues([*former, *await _present(scope)])
    return scope


async def _present(scope: _Scope) -> list[tuple[UUID, str, str]]:
    """The values that the records in scope have now."""
    if not scope.fields:
        return []
    columns = ", ".join(f"{scope.text(name)} AS v{at}" for at, name in enumerate(scope.fields))
    rows = await scope.connection.fetch(
        f"SELECT id, {columns} FROM {scope.table}"  # noqa: S608 quoted identifiers
        " WHERE tenant_id = $1 AND id = ANY($2::uuid[])",
        scope.tenant_id,
        list(scope.ids),
    )
    return [
        (row["id"], name, row[f"v{at}"])
        for row in rows
        for at, name in enumerate(scope.fields)
        if row[f"v{at}"]
    ]


# ---------------------------------------------------------------------------
# Conditions
# ---------------------------------------------------------------------------
async def _looks_for(scope: _Scope, node: Any) -> bool:
    """Whether a condition of a filter, or several that go together, lead to the scope."""
    if not isinstance(node, dict):
        return False
    if "field" in node:
        return await _any_leads_there(scope, node)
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
    if len(together) > 1 and await scope.leads_there(together):
        return True
    shown = [text for child in children if "and" in node for text in _texts(scope, child)]
    return len(shown) > 1 and await _shares_words(scope, words(" ".join(shown)))


async def _any_leads_there(scope: _Scope, node: Any) -> bool:
    """Whether one condition leads to the scope by what it finds, found, or shows."""
    for condition in _conditions(scope, node):
        if await scope.leads_there([condition]):
            return True
        if condition.pattern is not None:
            former = scope.known.texts[_field_of(node)]
            if await _any_like(scope, former, condition.pattern) and not await scope.others(
                [condition]
            ):
                return True
    for text in _texts(scope, node):
        if await _names_somebody(scope, text):
            return True
    return False


def _field_of(node: Any) -> str:
    return str(node["field"]).removeprefix("custom.")


def _texts(scope: _Scope, node: Any) -> list[str]:
    """The values that a condition on an erased field shows, without the signs of a pattern."""
    if not _conditions(scope, node):
        return []
    value = node["value"]
    shown = [str(one) for one in (value if isinstance(value, list) else [value])]
    if node.get("op") == "like":
        return [re.sub(r"[%_\\]", " ", one) for one in shown]
    return [plain_number(one) for one in shown]


async def _any_like(scope: _Scope, texts: Collection[str], pattern: str) -> bool:
    """Whether one of the :func:`folded` ``texts`` is like ``pattern``.

    Postgres compares: as a regular expression of Python, a pattern with many "%" would
    keep the whole process busy for hours.
    """
    like = folded(pattern)
    if (len(like) - len(like.rstrip("\\"))) % 2:
        like += "\\"  # a wide backslash became one that escapes nothing
    found = await scope.connection.fetchval(
        "SELECT EXISTS (SELECT 1 FROM unnest($1::text[]) AS known WHERE known LIKE $2)",
        list(texts),
        like,
    )
    return bool(found)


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
        return [_Condition(f"lower({text}) LIKE lower($3::text)", [str(value)], str(value))]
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
# Texts: names of filters, and the values in conditions
# ---------------------------------------------------------------------------
async def _names_somebody(scope: _Scope, text: str) -> bool:
    """Whether ``text`` leads to the scope by the words or the phone number in it."""
    wanted = words(text)
    if not wanted:
        return False
    for field in scope.fields:
        for name in scope.known.named_in(field, wanted):
            if not await scope.others([_named(scope, field, name)]):
                return True
    for digits in phone_numbers(text):
        for field in scope.fields:
            if scope.known.has_number(field, digits) and not await scope.others(
                [_numbered(scope, field, digits)]
            ):
                return True
    return await _shares_words(scope, wanted)


def _named(scope: _Scope, field: str, name: str) -> _Condition:
    """The words ``name`` in the value of a field."""
    return _Condition(f"strpos({words_sql(scope.text(field))}, $3::text) > 0", [name])


def _numbered(scope: _Scope, field: str, digits: str) -> _Condition:
    value = f"regexp_replace({scope.text(field)}, '[^0-9]', '', 'g')"
    return _Condition(
        f"(strpos({value}, $3::text) > 0 OR right({value}, {LAST_DIGITS}) = $4::text)",
        [digits, digits[-LAST_DIGITS:]],
    )


async def _shares_words(scope: _Scope, wanted: str) -> bool:
    """Whether some record in scope is the only one with the words of ``wanted`` that it has."""
    asked = [word for word in dict.fromkeys(wanted.split()) if _WORD.match(word)]
    for shared in scope.known.shared_words(asked):
        conditions = [
            _Condition(
                f"strpos({words_sql(scope.text(field), local=True)}, $3::text) > 0", [f" {word} "]
            )
            for field, word in sorted(shared)
            if scope.fields[field].fieldtype == "text"
        ]
        if conditions and not await scope.others(conditions):
            return True
    return False
