"""Workflow definitions: validation, ceiling, and transition helpers (§16).

Module YAML under ``modules/<name>/metadata/workflows/*.yaml`` (schema:
``schemas/workflow.schema.json``) declares one approval flow per file:
states (name, docstatus, style, edit roles, read-only fields, optional
SLA) and transitions (name, from, to, allowed roles, an optional condition
in the safe expression language over ``doc``/``user``/``today``,
``require_comment``, optional ``on_success`` event name).

Validation runs at sync time (unknown states, duplicate names,
unreachable states, and docstatus moves that submit/cancel semantics
forbid) and again for tenant ``workflow`` customizations. The compiled
entity carries the effective workflow so the API and the UI read it from
one place; transitions run through ``POST .../actions/{action}``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any, Final

from erp_core import errors

__all__ = [
    "ALLOWED_DOCSTATUS_MOVES",
    "check_workflow_ceiling",
    "evaluate_transition_condition",
    "find_available_transitions",
    "normalize_workflow",
    "validate_workflow",
]

#: Docstatus moves a workflow transition may make. Submit is 0 -> 1 and
#: cancel is 1 -> 2; anything else (0 -> 2, backwards, out of cancelled)
#: would bypass the submit/cancel code path the hooks rely on.
ALLOWED_DOCSTATUS_MOVES: Final = frozenset({(0, 0), (0, 1), (1, 1), (1, 2)})

_STYLE_TOKENS: Final = frozenset({"neutral", "info", "success", "warning", "danger"})


def _fail(source: str, detail: str, *, field_name: str = "workflow") -> errors.ValidationError:
    return errors.ValidationError(
        f"{source}: {detail}",
        field_errors=[{"field": field_name, "message": detail}],
    )


def _ensure_list_of_str(
    value: Any, *, source: str, field_name: str, allow_empty: bool
) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise _fail(source, f"{field_name!r} must be a list of strings", field_name=field_name)
    if not allow_empty and not value:
        raise _fail(source, f"{field_name!r} must not be empty", field_name=field_name)
    seen: set[str] = set()
    for item in value:
        assert isinstance(item, str)
        if not item.strip():
            raise _fail(
                source, f"{field_name!r} must not contain blank strings", field_name=field_name
            )
        if item in seen:
            raise _fail(
                source, f"{field_name!r} must not list {item!r} twice", field_name=field_name
            )
        seen.add(item)
    return list(value)


def normalize_workflow(payload: Mapping[str, Any], *, source: str) -> dict[str, Any]:
    """Validate one workflow mapping and return its normalized form.

    Raises :class:`ValidationError` naming the offending property, so
    sync and the customization endpoints fail fast instead of at
    compile time.
    """
    if not isinstance(payload, Mapping):
        raise _fail(source, "workflow must be a mapping")
    data = dict(payload)
    name = data.get("workflow", data.get("name"))
    if not isinstance(name, str) or not name.strip():
        raise _fail(source, "workflow needs a non-empty 'workflow' name")
    entity = data.get("entity")
    if entity is not None and (not isinstance(entity, str) or not entity.strip()):
        raise _fail(source, "workflow 'entity' must be a non-empty string", field_name="entity")
    state_field = data.get("state_field", "workflow_state")
    if not isinstance(state_field, str) or not state_field.strip():
        raise _fail(
            source, "workflow 'state_field' must be a non-empty string", field_name="state_field"
        )
    if state_field != "workflow_state":
        raise _fail(
            source,
            "workflow 'state_field' must be 'workflow_state' in v0",
            field_name="state_field",
        )
    raw_states = data.get("states")
    if not isinstance(raw_states, list) or not raw_states:
        raise _fail(source, "workflow needs a non-empty 'states' list", field_name="states")
    states: list[dict[str, Any]] = []
    seen_states: set[str] = set()
    for index, raw in enumerate(raw_states):
        if not isinstance(raw, Mapping):
            raise _fail(source, f"states[{index}] must be a mapping", field_name="states")
        state_name = raw.get("name")
        if not isinstance(state_name, str) or not state_name.strip():
            raise _fail(source, f"states[{index}] needs a non-empty 'name'", field_name="states")
        if state_name in seen_states:
            raise _fail(source, f"duplicate state {state_name!r}", field_name="states")
        seen_states.add(state_name)
        docstatus = raw.get("docstatus", 0)
        if (
            isinstance(docstatus, bool)
            or not isinstance(docstatus, int)
            or docstatus not in (0, 1, 2)
        ):
            raise _fail(
                source, f"state {state_name!r} 'docstatus' must be 0, 1 or 2", field_name="states"
            )
        style = raw.get("style", "neutral")
        if not isinstance(style, str) or style not in _STYLE_TOKENS:
            raise _fail(
                source,
                f"state {state_name!r} 'style' must be one of {sorted(_STYLE_TOKENS)}",
                field_name="states",
            )
        edit_roles: list[str] | None = None
        if "edit_roles" in raw:
            if raw["edit_roles"] is None:
                edit_roles = None
            else:
                edit_roles = _ensure_list_of_str(
                    raw["edit_roles"], source=source, field_name="states", allow_empty=True
                )
        read_only: list[str] = []
        if "read_only" in raw and raw["read_only"] is not None:
            read_only = _ensure_list_of_str(
                raw["read_only"], source=source, field_name="states", allow_empty=True
            )
        sla_hours: float | None = None
        raw_sla = raw.get("sla_hours", raw.get("sla"))
        if raw_sla is not None:
            if (
                isinstance(raw_sla, bool)
                or not isinstance(raw_sla, (int, float))
                or float(raw_sla) <= 0
            ):
                raise _fail(
                    source,
                    f"state {state_name!r} 'sla_hours' must be a positive number",
                    field_name="states",
                )
            sla_hours = float(raw_sla)
        notify_roles: list[str] = []
        if "notify_roles" in raw and raw["notify_roles"] is not None:
            if "notify" in raw:
                raise _fail(
                    source,
                    f"state {state_name!r} uses 'notify_roles', not 'notify'",
                    field_name="states",
                )
            notify_roles = _ensure_list_of_str(
                raw["notify_roles"], source=source, field_name="states", allow_empty=True
            )
        elif "notify" in raw and raw["notify"] is not None:
            notify_roles = _ensure_list_of_str(
                raw["notify"], source=source, field_name="states", allow_empty=True
            )
        states.append(
            {
                "name": state_name,
                "docstatus": docstatus,
                "style": style,
                "edit_roles": edit_roles,
                "read_only": read_only,
                "sla_hours": sla_hours,
                "notify_roles": notify_roles,
            }
        )
    if states[0]["docstatus"] != 0:
        raise _fail(
            source,
            f"initial state {states[0]['name']!r} must be a draft (docstatus 0): "
            "new documents start there",
            field_name="states",
        )
    raw_transitions = data.get("transitions")
    if not isinstance(raw_transitions, list) or not raw_transitions:
        raise _fail(
            source, "workflow needs a non-empty 'transitions' list", field_name="transitions"
        )
    by_name = {state["name"] for state in states}
    by_docstatus = {state["name"]: state["docstatus"] for state in states}
    transitions: list[dict[str, Any]] = []
    seen_from_name: set[tuple[str, str]] = set()
    for index, raw in enumerate(raw_transitions):
        if not isinstance(raw, Mapping):
            raise _fail(source, f"transitions[{index}] must be a mapping", field_name="transitions")
        action = raw.get("name", raw.get("action"))
        if not isinstance(action, str) or not action.strip():
            raise _fail(
                source, f"transitions[{index}] needs a non-empty 'name'", field_name="transitions"
            )
        from_state = raw.get("from")
        to_state = raw.get("to")
        if not isinstance(from_state, str) or from_state not in by_name:
            raise _fail(
                source,
                f"transition {action!r} has unknown 'from' state {from_state!r}",
                field_name="transitions",
            )
        if not isinstance(to_state, str) or to_state not in by_name:
            raise _fail(
                source,
                f"transition {action!r} has unknown 'to' state {to_state!r}",
                field_name="transitions",
            )
        key = (from_state, action)
        if key in seen_from_name:
            raise _fail(
                source,
                f"duplicate transition {action!r} from {from_state!r}",
                field_name="transitions",
            )
        seen_from_name.add(key)
        roles = raw.get("roles")
        if (
            not isinstance(roles, list)
            or not roles
            or not all(isinstance(item, str) and item.strip() for item in roles)
        ):
            raise _fail(
                source,
                f"transition {action!r} needs a non-empty 'roles' list",
                field_name="transitions",
            )
        move = (by_docstatus[from_state], by_docstatus[to_state])
        if move not in ALLOWED_DOCSTATUS_MOVES:
            raise _fail(
                source,
                f"transition {action!r} moves docstatus {move[0]} -> {move[1]}, "
                "which submit/cancel semantics forbid "
                "(allowed: draft-to-draft, draft-to-submitted, submitted-to-cancelled)",
                field_name="transitions",
            )
        condition = raw.get("condition")
        if condition is not None:
            if not isinstance(condition, str) or not condition.strip():
                raise _fail(
                    source,
                    f"transition {action!r} 'condition' must be a non-empty string",
                    field_name="transitions",
                )
            _check_condition(condition, source=source, action=action)
        require_comment = bool(raw.get("require_comment", False))
        if "require_comment" in raw and not isinstance(raw["require_comment"], bool):
            raise _fail(
                source,
                f"transition {action!r} 'require_comment' must be true or false",
                field_name="transitions",
            )
        on_success = raw.get("on_success")
        if on_success is not None and (not isinstance(on_success, str) or not on_success.strip()):
            raise _fail(
                source,
                f"transition {action!r} 'on_success' must be a non-empty string",
                field_name="transitions",
            )
        transitions.append(
            {
                "name": action,
                "from": from_state,
                "to": to_state,
                "roles": list(roles),
                "condition": condition,
                "require_comment": require_comment,
                "on_success": on_success,
            }
        )
    reachable: set[str] = {states[0]["name"]}
    frontier = [states[0]["name"]]
    edges: dict[str, list[str]] = {}
    for transition in transitions:
        edges.setdefault(transition["from"], []).append(transition["to"])
    while frontier:
        current = frontier.pop()
        for target in edges.get(current, []):
            if target not in reachable:
                reachable.add(target)
                frontier.append(target)
    unreachable = sorted(by_name - reachable)
    if unreachable:
        raise _fail(
            source,
            f"unreachable state(s): {', '.join(unreachable)} "
            f"(no transition path from initial state {states[0]['name']!r})",
            field_name="states",
        )
    normalized: dict[str, Any] = {
        "workflow": name,
        "entity": entity,
        "state_field": "workflow_state",
        "states": states,
        "transitions": transitions,
        "initial_state": states[0]["name"],
    }
    return normalized


def validate_workflow(payload: Mapping[str, Any], *, source: str) -> dict[str, Any]:
    """Alias of :func:`normalize_workflow` for call-site readability."""
    return normalize_workflow(payload, source=source)


def _check_condition(expression: str, *, source: str, action: str) -> None:
    """Parse-check a transition condition in the safe expression language."""
    from erp_core.expressions import ExpressionSyntaxError, parse

    if len(expression) > 2000:
        raise _fail(
            source,
            f"transition {action!r} 'condition' is too long (max 2000 chars)",
            field_name="transitions",
        )
    try:
        parse(expression)
    except ExpressionSyntaxError as exc:
        raise _fail(
            source,
            f"transition {action!r} has an invalid condition: {exc}",
            field_name="transitions",
        ) from exc


def evaluate_transition_condition(
    condition: str | None,
    *,
    doc: Mapping[str, Any],
    user: Mapping[str, Any] | None = None,
    today: date | str | None = None,
) -> bool:
    """Evaluate a transition condition; ``None`` means no condition."""
    if condition is None:
        return True
    from erp_core.expressions import evaluate, is_truthy

    context: dict[str, Any] = {"doc": dict(doc), "user": dict(user or {})}
    context["today"] = (
        today.isoformat() if isinstance(today, date) else (today or date.today().isoformat())
    )
    try:
        return bool(is_truthy(evaluate(condition, context)))
    except Exception:
        return False


def find_available_transitions(
    workflow: Mapping[str, Any],
    current_state: str | None,
    *,
    doc: Mapping[str, Any],
    roles: Sequence[str],
    user: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """List the transitions the caller may take from ``current_state`` now."""
    transitions = workflow.get("transitions")
    if not isinstance(transitions, list):
        return []
    role_set = set(roles)
    available: list[dict[str, Any]] = []
    for transition in transitions:
        if not isinstance(transition, Mapping):
            continue
        if transition.get("from") != current_state:
            continue
        allowed = transition.get("roles") or []
        if role_set.isdisjoint(set(allowed)):
            continue
        condition = transition.get("condition")
        if (
            isinstance(condition, str)
            and condition.strip()
            and not evaluate_transition_condition(condition, doc=doc, user=user)
        ):
            continue
        available.append(dict(transition))
    return available


def check_workflow_ceiling(
    base: Mapping[str, Any], tenant: Mapping[str, Any], *, source: str
) -> None:
    """Enforce the tenant permission ceiling over a module workflow (§8).

    A tenant may add states and transitions and tighten transitions, but
    may never remove a module transition, drop a module state, change a
    module state's docstatus, narrow a transition's roles, drop a
    ``require_comment``, or remove a condition.
    """
    base_transitions = base.get("transitions")
    tenant_transitions = tenant.get("transitions")
    assert isinstance(base_transitions, list) and isinstance(tenant_transitions, list)
    base_states = {
        state["name"]: state for state in base.get("states", []) if isinstance(state, Mapping)
    }
    tenant_states = {
        state["name"]: state for state in tenant.get("states", []) if isinstance(state, Mapping)
    }
    for missing in sorted(set(base_states) - set(tenant_states)):
        raise _fail(source, f"tenant workflow may not remove module state {missing!r}")
    for state_name, base_state in base_states.items():
        tenant_state = tenant_states[state_name]
        assert isinstance(base_state, Mapping) and isinstance(tenant_state, Mapping)
        if tenant_state.get("docstatus", 0) != base_state.get("docstatus", 0):
            raise _fail(
                source,
                f"tenant workflow may not change docstatus of module state {state_name!r}",
            )
    base_by_key = {
        (item["from"], item["name"]): item for item in base_transitions if isinstance(item, Mapping)
    }
    tenant_by_key = {
        (item["from"], item["name"]): item
        for item in tenant_transitions
        if isinstance(item, Mapping)
    }
    for key, base_item in sorted(base_by_key.items()):
        assert isinstance(base_item, Mapping)
        tenant_item = tenant_by_key.get(key)
        if tenant_item is None:
            action_name = base_item["name"]
            from_name = base_item["from"]
            raise _fail(
                source,
                f"tenant workflow may not remove module transition {action_name!r} "
                f"from {from_name!r}",
            )
        assert isinstance(tenant_item, Mapping)
        if tenant_item.get("to") != base_item.get("to"):
            action_name = base_item["name"]
            raise _fail(
                source,
                f"tenant workflow may not retarget module transition {action_name!r}",
            )
        base_roles = set(base_item.get("roles") or [])
        tenant_roles = set(tenant_item.get("roles") or [])
        if not base_roles.issubset(tenant_roles):
            action_name = base_item["name"]
            raise _fail(
                source,
                f"tenant workflow may not narrow roles of module transition"
                f" {action_name!r} (may only add roles)",
            )
        if base_item.get("require_comment") and not tenant_item.get("require_comment"):
            action_name = base_item["name"]
            raise _fail(
                source,
                f"tenant workflow may not drop require_comment of transition {action_name!r}",
            )
        if base_item.get("condition") and not tenant_item.get("condition"):
            action_name = base_item["name"]
            raise _fail(
                source,
                f"tenant workflow may not remove the condition of transition {action_name!r}",
            )
