"""The one place that lets a document move through its approval workflow (issue #410).

For an entity with an active workflow, ``docstatus`` and ``workflow_state``
change only through the workflow's transitions. The engine's lifecycle code
checks the transition (rights, roles, state, condition) and then declares the
single write that stores it with :func:`workflow_move`. The kernel's document
rules (:mod:`erp_core.kernel.document_guards`) call :func:`check_workflow_moves`
for every write to an entity table, so a write nobody declared is refused on
every path: a module's own ``update``, a raw write, an import, a write hook.

This module is private on purpose: the import guard
(``tools/ci/check_module_imports.py``) refuses private kernel modules in module
code, so a module cannot declare a move. It submits a document past the
workflow only with ``skip_workflow=`` of the SDK, which is audited.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.data.write_hooks import WriteEvent

__all__ = ["WorkflowMove", "WorkflowMoveError", "check_workflow_moves", "workflow_move"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class WorkflowMove:
    """One checked move: which document, and the state it ends in."""

    tenant_id: UUID
    entity: str
    document_id: UUID
    docstatus: int
    state: str | None


class WorkflowMoveError(errors.ValidationError):
    """A write moved a document of a workflow entity outside its workflow."""

    def __init__(self, entity_key: str) -> None:
        message = "docstatus and workflow_state change only through the approval workflow"
        super().__init__(
            f"Invalid {entity_key} write: {message}",
            field_errors=[{"field": "workflow_state", "message": message}],
        )


_declared: ContextVar[WorkflowMove | None] = ContextVar("erp_workflow_move", default=None)


@contextmanager
def workflow_move(move: WorkflowMove) -> Iterator[None]:
    """Declare the one move the write inside the block stores.

    Wrap only the write itself, never code that runs module hooks before it.
    """
    token = _declared.set(move)
    try:
        yield
    finally:
        _declared.reset(token)


def _lifecycle_state(row: Mapping[str, Any]) -> tuple[int, Any]:
    return int(row.get("docstatus") or 0), row.get("workflow_state")


async def check_workflow_moves(
    event: WriteEvent,
    entity_key: str,
    rows: Sequence[tuple[Mapping[str, Any] | None, Mapping[str, Any]]],
) -> None:
    """Refuse rows (``old``, ``written``) that move without a declared move.

    A new row must be a draft in the workflow's initial state; a draft
    without a state counts as in it. Entities without a workflow pass.
    """
    moved = [
        (old, new)
        for old, new in rows
        if _lifecycle_state(new) != ((0, None) if old is None else _lifecycle_state(old))
    ]
    initial: dict[UUID, tuple[bool, str | None]] = {}
    for old, new in moved:
        tenant_id = UUID(str(new.get("tenant_id", event.tenant_id)))
        if tenant_id not in initial:
            initial[tenant_id] = await _initial_state(event, tenant_id, entity_key)
        has_workflow, start = initial[tenant_id]
        if not has_workflow or (old is None and _lifecycle_state(new) == (0, start)):
            continue
        if old is not None:
            docstatus, state = _lifecycle_state(new)
            move = WorkflowMove(tenant_id, entity_key, UUID(str(old["id"])), docstatus, state)
            if _declared.get() == move:
                continue
        logger.warning("Refused a %s write outside its workflow (%s)", entity_key, event.op)
        raise WorkflowMoveError(entity_key)


async def _initial_state(
    event: WriteEvent, tenant_id: UUID, entity_key: str
) -> tuple[bool, str | None]:
    """Whether the tenant has a workflow here, valid or not, and its initial state."""
    from erp_core.db import EngineTransaction
    from erp_core.metadata.compiler import get_compiled_entity

    try:
        compiled, _ = await get_compiled_entity(
            EngineTransaction(event.connection, tenant_id=tenant_id),
            tenant_id=tenant_id,
            entity_key=entity_key,
        )
    except errors.NotFound:
        return False, None  # rules registered for a table whose entity left the catalog
    if not compiled.workflow:
        return False, None
    initial = compiled.workflow.get("initial_state")
    return True, str(initial) if initial else None
