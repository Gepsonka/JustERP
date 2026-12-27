"""Files of records that leave the system: who may take which records, and when.

For modules that write the caller's records into a file (list exports, report
files). A file is a copy no access rule reaches any more, so it needs the
``export`` right (:func:`export_scope`), is judged again when it is fetched
(:func:`still_sees`), and an anonymization has to find it: whoever writes one
calls :func:`hold_off_erasure` before reading the records, and whoever erases
them calls :func:`wait_for_files` before deleting the files.
Part of the module SDK (:mod:`erp_core.sdk`, since 1.14.0).

Since 1.17.0 a module also offers its finished files to their owners on the
page "My files" through a :class:`FileSource` (:mod:`erp_core.finished_files`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, Any, Final, Literal

import asyncpg

from erp_core import errors
from erp_core.finished_files import (
    MY_FILES_PAGE,
    FileContent,
    FileLink,
    FilePosition,
    FileSource,
    FileState,
    FinishedFile,
)
from erp_core.permissions import can, forbidden
from erp_core.sdk.backend import engine_backend

if TYPE_CHECKING:
    from uuid import UUID

    from erp_core.engine import EngineHandle
    from erp_core.permissions import PermissionBundle

__all__ = [
    "MY_FILES_PAGE",
    "ExportScope",
    "FileContent",
    "FileLink",
    "FilePosition",
    "FileSource",
    "FileState",
    "FinishedFile",
    "export_scope",
    "hold_off_erasure",
    "linked_types",
    "plain_cell",
    "read_at_once",
    "row_rule",
    "safe_cell",
    "searched_fields",
    "still_sees",
    "wait_for_files",
]

#: ``all`` the records the caller reads may leave, or only the ``own`` ones.
type ExportScope = Literal["all", "own"]


async def export_scope(engine: EngineHandle, entity_key: str) -> ExportScope:
    """Which of the records they read the caller may take away (403 for none).

    Rows of a child type follow their documents: they may leave as far as the
    documents may. Rows carry no owner to pick them by, so ``own`` on them or
    on their documents is only answered when the caller reads no other
    documents anyway; who reads more than they may export is refused.
    """
    bundle = await engine_backend().permission_bundle(engine, entity_key)
    await engine_backend().ensure_any_grant(
        bundle, engine=engine, entity_key=entity_key, right="export"
    )
    own = not _on_all(engine, bundle, "export")
    if bundle.is_child:
        own = await _own_documents_only(engine, bundle, own=own, seen=frozenset({entity_key}))
    return "own" if own else "all"


async def _own_documents_only(
    engine: EngineHandle, rows: PermissionBundle, *, own: bool, seen: frozenset[str]
) -> bool:
    """Whether the caller's rows may only leave with their own documents.

    ``own`` says so already for the rows themselves. Refuses (403) where the
    documents they read are not only their own, or may not leave at all.
    """
    narrowed = own
    for parent_key in rows.parents:
        if parent_key in seen:
            continue
        grants = await engine_backend().permission_bundle(engine, parent_key)
        shared = await _reads_shared(engine, parent_key)
        if not shared and not _by_role(engine, grants, "read"):
            continue  # None of its rows are in the caller's lists.
        only_own = own or not _on_all(engine, grants, "export")
        if only_own and not _by_role(engine, grants, "export"):
            raise forbidden(rows.entity_key, "export")
        if grants.is_child:
            only_own = await _own_documents_only(
                engine, grants, own=only_own, seen=seen | {parent_key}
            )
        elif only_own and (shared or _on_all(engine, grants, "read")):
            raise forbidden(rows.entity_key, "export")
        narrowed = narrowed or only_own
    return narrowed


async def read_at_once(
    engine: EngineHandle,
    entity_key: str,
    *,
    filters: str | None,
    fields: Iterable[str],
    order_by: str | None,
    limit: int,
) -> tuple[list[dict[str, Any]], bool]:
    """The first ``limit`` records of a list for a file, and whether there are more.

    All as they are at one moment, because one statement reads them. In pages
    (:func:`erp_core.sdk.list_documents`) a record that is edited in between can
    change its place and be missed. The caller sets the ``limit``, which has to
    fit into memory.
    """
    return await engine_backend().list_at_once(
        engine,
        entity_key,
        filters=filters,
        fields=",".join(fields),
        order_by=order_by,
        limit=limit,
    )


async def row_rule(engine: EngineHandle, entity_key: str) -> dict[str, Any]:
    """By which rules and shares the caller sees records of this type, to keep with a file.

    :func:`still_sees` compares it later, for records that cannot be asked one
    by one.
    """
    rule: dict[str, Any] = json.loads(
        json.dumps(await engine_backend().access_rule(engine, entity_key), default=str)
    )
    return rule


async def still_sees(engine: EngineHandle, entity_key: str, before: Mapping[str, Any]) -> bool:
    """Whether the caller sees at least the records they saw by the rule ``before``.

    ``before`` is an earlier :func:`row_rule`. More shares, a rule less or a
    longer list of allowed values are fine. ``False`` when that cannot be told
    from the rules. A record that has changed and left an unchanged rule is not
    noticed.
    """
    return _covers(await row_rule(engine, entity_key), before)


def _covers(now: Mapping[str, Any], before: Mapping[str, Any]) -> bool:
    """Whether the rule ``now`` opens every record that the rule ``before`` did."""
    if ("parents" in now) != ("parents" in before):
        return False  # The type became one of rows, or the other way round.
    if "parents" in now:
        return _covers_rows(now, before)
    if now["granted"] and now["rule"] is None:
        return True
    if not set(before["shared"]) <= set(now["shared"]):
        return False
    return not before["granted"] or (now["granted"] and _implies(before["rule"], now["rule"]))


def _covers_rows(now: Mapping[str, Any], before: Mapping[str, Any]) -> bool:
    shares_kept = True
    for parent_key, old in before["parents"].items():
        new = now["parents"].get(parent_key)
        if new is None or not _covers(new["documents"], old["documents"]):
            return False
        kept = set(old["shared"]) <= set(new["shared"])
        by_share = new["shared_fields"] if kept else []
        if not set(old["fields"]) <= set(new["fields"]):
            return False
        if not set(old["shared_fields"]) <= {*new["fields"], *by_share}:
            return False
        shares_kept = shares_kept and kept
    # A share opens the rows of its document whatever their own rule says.
    return now["own"] is None or (shares_kept and _implies(before["own"], now["own"]))


def _implies(given: Any, wanted: Any) -> bool:
    """Whether every record that passes the filter ``given`` passes ``wanted`` too.

    ``None`` lets everything pass. Answers ``False`` when it cannot tell.
    """
    if wanted is None or given == wanted:
        return True
    if given is None:
        return False
    if parts := _parts(wanted, "and"):
        return all(_implies(given, part) for part in parts)
    if parts := _parts(given, "or"):
        return all(_implies(part, wanted) for part in parts)
    return (
        any(_implies(part, wanted) for part in _parts(given, "and"))
        or any(_implies(given, part) for part in _parts(wanted, "or"))
        or _allows_more(given, wanted)
    )


def _allows_more(given: Mapping[str, Any], wanted: Mapping[str, Any]) -> bool:
    """Whether both list the values allowed in one field, and ``wanted`` has them all."""
    values, still_allowed = _allowed_values(given), _allowed_values(wanted)
    if values is None or still_allowed is None or given["field"] != wanted["field"]:
        return False
    return all(value in still_allowed for value in values)


def _parts(node: Any, group: str) -> list[Any]:
    """The conditions in a group; none for anything else, an empty group included."""
    parts = node.get(group) if isinstance(node, dict) and len(node) == 1 else None
    return list(parts) if isinstance(parts, list) else []


def _allowed_values(node: Any) -> list[Any] | None:
    """The values a condition such as ``field in [...]`` lets pass, else ``None``."""
    if not isinstance(node, dict) or set(node) != {"field", "op", "value"}:
        return None
    if node["op"] == "in" and isinstance(node["value"], list):
        return node["value"]
    return [node["value"]] if node["op"] == "=" and node["value"] is not None else None


def searched_fields(filters: Any, order_by: str | None) -> list[str]:
    """The fields that a list filter and a sort name, linked ones as paths.

    Which records are in a file, and in which order, tells something about these
    fields too, whether the file shows them or not.
    """
    names = [*_filtered_fields(filters), (order_by or "").strip().removeprefix("-")]
    return list(dict.fromkeys(name for name in names if name))


def _filtered_fields(node: Any) -> Iterator[str]:
    if not isinstance(node, dict):
        return
    for group in ("and", "or"):
        if isinstance(node.get(group), list):
            for child in node[group]:
                yield from _filtered_fields(child)
    if isinstance(node.get("field"), str):
        yield node["field"]


async def linked_types(engine: EngineHandle, entity_key: str, paths: Iterable[str]) -> list[str]:
    """The record types that paths such as ``link.field`` go through, in their order.

    A name without a link leads nowhere, and so does one the engine would refuse.
    """
    found: dict[str, None] = {}
    for path in paths:
        current = entity_key
        for link in path.split(".")[:-1]:
            read, _ = await engine_backend().read_spec(engine.tx, engine.tenant_id, current)
            target = next(
                (field.target for field in read.entity.fields if field.name == link), None
            )
            if target is None:
                break
            found[target] = None
            current = target
    return list(found)


def _on_all(engine: EngineHandle, grants: PermissionBundle, right: str) -> bool:
    """Whether the right holds on every record, not only on the caller's own."""
    return can(
        grants,
        roles=engine.roles,
        user_id=str(engine.user_id),
        entity_key=grants.entity_key,
        right=right,
    )


def _by_role(engine: EngineHandle, grants: PermissionBundle, right: str) -> bool:
    return any(right in row.rights for row in grants.for_roles(engine.roles))


async def _reads_shared(engine: EngineHandle, entity_key: str) -> bool:
    """Whether documents of others are open to the caller through a share."""
    shares = await engine.permissions.for_document_shares(
        engine.tx.connection,
        tenant_id=engine.tenant_id,
        user_id=engine.user_id,
        entity_key=entity_key,
    )
    return bool(shares)


#: What makes a spreadsheet read a cell as a formula, also behind blanks.
_FORMULA_STARTS: Final = ("=", "+", "-", "@")
_BLANKS: Final = " \t\r\n"
_NEGATIVE_NUMBER: Final = re.compile(r"-[0-9]+(\.[0-9]+)?(E[+-]?[0-9]+)?")


def safe_cell(text: str) -> str:
    """``text`` for a spreadsheet cell: a quote in front of what would run as a formula.

    Negative numbers stay numbers, so that a column of amounts can be added up.
    A text that has quotes before a formula gets one more, for :func:`plain_cell`.
    """
    return f"'{text}" if _needs_quote(text.lstrip("'")) else text


def plain_cell(text: str) -> str:
    """What :func:`safe_cell` made ``text`` from (since SDK 1.24.0)."""
    return text[1:] if text.startswith("'") and _needs_quote(text.lstrip("'")) else text


def _needs_quote(text: str) -> bool:
    if text.lstrip(_BLANKS).startswith(_FORMULA_STARTS) and not _NEGATIVE_NUMBER.fullmatch(text):
        return True
    # A tab or line break in front moves the text into another cell in some programs.
    return text.startswith(("\t", "\r"))


#: Files and erasure lock the row that says the tenant has the module. It is
#: there for whoever uses it, and nobody else waits for it but a change of the
#: module itself.
_GATE_SQL: Final = "SELECT 1 FROM meta.tenant_module WHERE tenant_id = $1 AND module = $2"


async def hold_off_erasure(
    connection: Any, *, tenant_id: UUID, module: str, wait: str = "2s"
) -> None:
    """Call in the transaction that writes a file, before it reads the records.

    Either the file is stored before an erasure looks for files, and goes with
    them, or this waits for the erasure and reads the new values. An erasure
    that takes longer than ``wait`` answers 409. Files do not wait for each other.
    """
    before = await connection.fetchval("SELECT current_setting('lock_timeout')")
    set_wait = "SELECT set_config('lock_timeout', $1, true)"
    await connection.execute(set_wait, wait)
    try:
        await connection.execute(f"{_GATE_SQL} FOR SHARE", tenant_id, module)
    except asyncpg.LockNotAvailableError as exc:
        # The transaction is over with this, and the setting with it.
        busy = errors.ConflictError("Personal data is being anonymized. Try again shortly.")
        # For the client, which has the words in the person's language.
        busy.details = {"reason": "anonymizing", "retryable": True}
        raise busy from exc
    await connection.execute(set_wait, before)


async def wait_for_files(connection: Any, *, tenant_id: UUID, module: str) -> None:
    """Wait for the files being written; new ones wait until this transaction ends."""
    await connection.execute(f"{_GATE_SQL} FOR NO KEY UPDATE", tenant_id, module)
