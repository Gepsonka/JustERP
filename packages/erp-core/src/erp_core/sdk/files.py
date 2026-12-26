"""Files of records that leave the system: who may take which records, and when.

For modules that write the caller's records into a file (list exports, report
files). A file is a copy no access rule reaches any more, so it needs the
``export`` right (:func:`export_scope`), is judged again when it is fetched
(:func:`row_rule`), and an anonymization has to find it: whoever writes one
calls :func:`hold_off_erasure` before reading the records, and whoever erases
them calls :func:`wait_for_files` before deleting the files.
Part of the module SDK (:mod:`erp_core.sdk`, since 1.12.0).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING, Any, Final, Literal

import asyncpg

from erp_core import errors
from erp_core.permissions import can, forbidden
from erp_core.sdk.backend import engine_backend

if TYPE_CHECKING:
    from uuid import UUID

    from erp_core.engine import EngineHandle
    from erp_core.permissions import PermissionBundle

__all__ = [
    "ExportScope",
    "export_scope",
    "hold_off_erasure",
    "linked_types",
    "row_rule",
    "safe_cell",
    "searched_fields",
    "wait_for_files",
]

#: ``all`` the records the caller reads may leave, or only the ``own`` ones.
type ExportScope = Literal["all", "own"]


async def export_scope(engine: EngineHandle, entity_key: str) -> ExportScope:
    """Which of the records they read the caller may take away (403 for none).

    Rows of a child type follow their documents: they may leave as far as the
    documents may. Rows carry no owner to pick them by, so ``own`` is only
    answered for them when the caller reads no other documents anyway; who
    reads more than they may export is refused.
    """
    bundle = await engine_backend().permission_bundle(engine, entity_key)
    await engine_backend().ensure_any_grant(
        bundle, engine=engine, entity_key=entity_key, right="export"
    )
    scope: ExportScope = "all" if _on_all(engine, bundle, "export") else "own"
    if not bundle.is_child:
        return scope
    if scope == "own" and _on_all(engine, bundle, "read"):
        raise forbidden(entity_key, "export")
    parents = await _parents_scope(engine, entity_key, bundle.parents, seen=frozenset({entity_key}))
    return "own" if "own" in (scope, parents) else "all"


async def _parents_scope(
    engine: EngineHandle, entity_key: str, parents: Iterable[str], *, seen: frozenset[str]
) -> ExportScope:
    """The narrowest answer among the parent types whose documents the caller reads."""
    scope: ExportScope = "all"
    for parent_key in parents:
        if parent_key in seen:
            continue
        grants = await engine_backend().permission_bundle(engine, parent_key)
        shared = await _reads_shared(engine, parent_key)
        if not shared and not _by_role(engine, grants, "read"):
            continue  # None of its rows are in the caller's lists.
        if not _on_all(engine, grants, "export"):
            if not _by_role(engine, grants, "export") or shared or _on_all(engine, grants, "read"):
                raise forbidden(entity_key, "export")
            scope = "own"
        if (
            grants.is_child
            and await _parents_scope(engine, entity_key, grants.parents, seen=seen | {parent_key})
            == "own"
        ):
            scope = "own"
    return scope


async def row_rule(engine: EngineHandle, entity_key: str) -> str:
    """The rule by which the caller sees records of this type, as text to compare.

    Kept with a file, it tells afterwards whether the caller still sees what
    they saw then, for records that cannot be asked one by one.
    """
    read, _ = await engine_backend().read_spec(engine.tx, engine.tenant_id, entity_key)
    clause, values = await engine_backend().record_clause(
        engine,
        await engine_backend().permission_bundle(engine, entity_key),
        read.spec,
        entity_key,
        "read",
        offset=0,
    )
    return json.dumps([clause, values], default=str)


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
    """
    if text.lstrip(_BLANKS).startswith(_FORMULA_STARTS) and not _NEGATIVE_NUMBER.fullmatch(text):
        return f"'{text}"
    # A tab or line break in front moves the text into another cell in some programs.
    return f"'{text}" if text.startswith(("\t", "\r")) else text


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
