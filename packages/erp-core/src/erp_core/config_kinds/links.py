"""Links that a configuration file sets, held to the rule of a saved form (#571).

The record must exist in this company, not be deleted, and be one the person
applying may read. As a form, an apply judges only what it changes: a file may
send back a link to a record that was deleted since.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.config_kinds.model import ApplyContext
from erp_core.db import EngineTransaction
from erp_core.engine import EngineHandle
from erp_core.metadata.compiler import CompiledEntity, CompiledField

__all__ = ["changed_values", "check_links", "new_link_field"]


def _comparable(value: Any) -> str | None:
    """A stored value and one from a file, in one form (ids ignore case)."""
    if value is None:
        return None
    try:
        return str(UUID(str(value)))
    except ValueError:
        return str(value)


def changed_values(sent: Mapping[str, Any], stored: Mapping[str, Any]) -> dict[str, Any]:
    """The values of ``sent`` that differ from what is stored."""
    return {
        name: value
        for name, value in sent.items()
        if _comparable(value) != _comparable(stored.get(name))
    }


def new_link_field(definition: Mapping[str, Any]) -> CompiledField:
    """A link field as the file defines it, for one the entity does not have yet."""
    target = definition.get("target")
    options = definition.get("options")
    return CompiledField(
        name=str(definition.get("name")),
        type=str(definition.get("type")),
        label=str(definition.get("label") or definition.get("name")),
        storage="custom",
        module="tenant",
        target=target if isinstance(target, str) else None,
        options=dict(options) if isinstance(options, Mapping) else None,
        ignore_user_permissions=definition.get("ignore_user_permissions") is True,
    )


async def check_links(
    ctx: ApplyContext,
    compiled: CompiledEntity,
    values: Mapping[str, Any],
    *,
    source: str,
    existing: Mapping[str, Any] | None = None,
) -> None:
    """Refuse the file if a link in ``values`` may not be stored.

    ``values`` are what the file changes; ``None`` empties a link. Every refusal
    is a ``ValidationError``, so that the plan lists it.
    """
    from erp_core.controllers import ControllerRegistry
    from erp_core.hooks import HookRegistry
    from erp_core.registries import EngineRegistries
    from erp_core.sdk.backend import engine_backend

    # A file may define a link field that says nothing about what it links to.
    for item in compiled.fields:
        needs = None
        if item.type == "link" and not item.target:
            needs = "a target entity"
        elif item.type == "dynamic_link" and not (
            (item.options or {}).keys() & {"entity_field", "doctype_field"}
        ):
            needs = "an 'entity_field' option"
        if needs and values.get(item.name) is not None:
            message = f"link {item.name!r} needs {needs}"
            raise errors.ValidationError(
                f"{source}: {message}", field_errors=[{"field": item.name, "message": message}]
            )
    # Without a caller this is the operator's command line: nobody's rights apply.
    engine = ctx.caller or EngineHandle(
        tx=EngineTransaction(ctx.connection),
        registries=EngineRegistries(controllers=ControllerRegistry(), hooks=HookRegistry()),
        tenant_id=ctx.tenant_id,
        user_id=ctx.actor or UUID(int=0),
    )
    # One value at a time, so that every bad one is named and not only the first.
    # A link whose kind is another value finds it in ``after``.
    after = {**(existing or {}), **values}
    refused: list[str] = []
    field_errors: list[dict[str, str]] = []
    for name, value in values.items():
        try:
            await engine_backend().check_links(
                engine,
                compiled,
                {name: value},
                existing=after,
                emptied=frozenset((name,)) if value is None else frozenset(),
                person=ctx.caller is not None,
            )
        except (errors.ValidationError, errors.PermissionDenied) as exc:
            if str(exc) not in refused:
                refused.append(str(exc))
                field_errors.extend(getattr(exc, "field_errors", None) or [])
    if refused:
        raise errors.ValidationError(f"{source}: {'; '.join(refused)}", field_errors=field_errors)
