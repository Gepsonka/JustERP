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

import re
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from datetime import date
from typing import Any, Final, NamedTuple

from erp_core import errors
from erp_core.i18n.catalog import LocalizedText, Message

__all__ = [
    "ALLOWED_DOCSTATUS_MOVES",
    "RESERVED_EVENT_NAMES",
    "RESERVED_TRANSITION_NAMES",
    "InvalidWorkflow",
    "cancels_by_transition",
    "check_skip_reason",
    "check_tenant_workflow",
    "check_workflow_ceiling",
    "evaluate_transition_condition",
    "find_available_transitions",
    "first_state_with",
    "invalid_workflow_refusal",
    "normalize_workflow",
    "offered_steps",
    "place_in_workflow",
    "require_submitted_state",
    "salvage_workflow",
    "step_label",
    "transitions_from",
    "unknown_locked_field",
    "validate_workflow",
    "workflow_needs_a_person",
    "workflow_refusal",
]

#: System event kinds a tenant ``on_success`` name may never reuse: faking
#: one would forge engine events for webhook and automation consumers.
RESERVED_EVENT_NAMES: Final = frozenset({"created", "updated", "submitted", "cancelled", "deleted"})

#: Docstatus moves a workflow transition may make. Submit is 0 -> 1 and
#: cancel is 1 -> 2; anything else (0 -> 2, backwards, out of cancelled)
#: would bypass the submit/cancel code path the hooks rely on.
ALLOWED_DOCSTATUS_MOVES: Final = frozenset({(0, 0), (0, 1), (1, 1), (1, 2)})

#: Document actions that share the transitions' URL
#: (``POST .../actions/{action}``): a transition of that name could never run.
RESERVED_TRANSITION_NAMES: Final = frozenset({"submit", "cancel", "amend"})


class Problem(NamedTuple):
    """One thing that is wrong with a workflow, and the field to mark for it."""

    field: str
    message: Message


class InvalidWorkflow(errors.ValidationError):
    """A workflow refused for ``problems``, which a reader's language can show."""

    def __init__(self, problems: Sequence[Problem], *, source: str) -> None:
        self.problem = LocalizedText(messages=[found.message for found in problems])
        super().__init__(
            f"{source}: {self.problem}",
            field_errors=[
                {"field": found.field, "message": found.message.text()} for found in problems
            ],
        )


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
        if action in RESERVED_TRANSITION_NAMES:
            raise _fail(
                source,
                f"transition name {action!r} is reserved for the document action:"
                f" use another one, such as {action.capitalize()!r}",
                field_name="transitions",
            )
        if "/" in action:
            raise _fail(
                source,
                f"transition name {action!r} must not contain '/': the name is part of a URL",
                field_name="transitions",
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
        if on_success is not None:
            if not isinstance(on_success, str) or not on_success.strip():
                raise _fail(
                    source,
                    f"transition {action!r} 'on_success' must be a non-empty string",
                    field_name="transitions",
                )
            _check_on_success(on_success.strip(), source=source, action=action)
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


def _check_on_success(name: str, *, source: str, action: str) -> None:
    """Validate a transition's ``on_success`` event name (issue #44).

    The name is emitted as ``{entity}.{name}`` through the outbox, where
    webhooks and automation listen — so it must be a lowercase dotted
    path (max 64 chars) and must never collide with the engine's own
    event kinds (``created``, ``updated``, ``submitted``, ``cancelled``,
    ``deleted``, anything under ``workflow.``): a tenant event must not
    be able to fake a system event.
    """
    if len(name) > 64 or re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*", name) is None:
        raise _fail(
            source,
            f"transition {action!r} 'on_success' must be a lowercase dotted name"
            " (a-z, 0-9, _, dots; max 64 chars)",
            field_name="transitions",
        )
    if name in RESERVED_EVENT_NAMES:
        raise _fail(
            source,
            f"transition {action!r} 'on_success' must not reuse the system event {name!r}",
            field_name="transitions",
        )
    if name == "workflow" or name.startswith("workflow."):
        raise _fail(
            source,
            f"transition {action!r} 'on_success' must not live under 'workflow.'"
            " (the engine owns that namespace)",
            field_name="transitions",
        )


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


def place_in_workflow(
    workflow: Mapping[str, Any], *, docstatus: int, stored: str | None
) -> str | None:
    """The workflow state a document is in, or ``None`` when it has none.

    The stored ``workflow_state`` counts only while the workflow has that
    state with the document's own ``docstatus``. Otherwise (the document is
    older than the workflow, or the state was renamed or removed) a draft is
    in the initial state, so its approval starts over; a submitted or
    cancelled document has no place.
    """
    for state in workflow.get("states") or []:
        if state.get("name") == stored and int(state.get("docstatus") or 0) == docstatus:
            return stored
    initial = workflow.get("initial_state")
    return str(initial) if docstatus == 0 and initial else None


def first_state_with(workflow: Mapping[str, Any], docstatus: int) -> str | None:
    """The first listed state with ``docstatus`` (``None``: the workflow has none)."""
    for state in workflow.get("states") or []:
        if int(state.get("docstatus") or 0) == docstatus:
            return str(state["name"])
    return None


def cancels_by_transition(workflow: Mapping[str, Any]) -> bool:
    """Whether the workflow itself cancels documents.

    Every state is reachable, so a cancelled state has a transition into it.
    """
    return first_state_with(workflow, 2) is not None


def transitions_from(
    workflow: Mapping[str, Any], *, docstatus: int, stored: str | None
) -> list[dict[str, Any]]:
    """The transitions a document's place allows, before roles and conditions.

    A submitted document without a place (:func:`place_in_workflow`) may
    take any transition into a cancelled state, whatever its ``from``: it
    could never leave otherwise, and roles and conditions still apply.
    """
    transitions = [dict(item) for item in workflow.get("transitions") or []]
    place = place_in_workflow(workflow, docstatus=docstatus, stored=stored)
    if place is not None:
        return [item for item in transitions if item.get("from") == place]
    if docstatus != 1:
        return []
    cancelled = {
        state["name"] for state in workflow.get("states") or [] if state.get("docstatus") == 2
    }
    return [item for item in transitions if item.get("to") in cancelled]


def find_available_transitions(
    workflow: Mapping[str, Any],
    *,
    doc: Mapping[str, Any],
    roles: Sequence[str],
    user: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """The transitions the caller may take on ``doc`` now (roles and conditions)."""
    role_set = set(roles)
    candidates = transitions_from(
        workflow, docstatus=int(doc.get("docstatus") or 0), stored=doc.get("workflow_state")
    )
    return [
        item
        for item in candidates
        if not role_set.isdisjoint(item.get("roles") or [])
        and evaluate_transition_condition(item.get("condition") or None, doc=doc, user=user)
    ]


def check_skip_reason(reason: str | None) -> None:
    """Refuse a ``skip_workflow`` that names no reason (``None``: not used)."""
    if reason is not None and (not isinstance(reason, str) or not reason.strip()):
        raise errors.ValidationError(
            "skip_workflow needs a non-blank reason: the audit trail records it",
            field_errors=[{"field": "skip_workflow", "message": "a reason is required"}],
        )


def workflow_refusal(
    workflow: Mapping[str, Any],
    *,
    entity_key: str,
    name: str,
    available: Sequence[Mapping[str, Any]],
) -> errors.ValidationError:
    """The refusal of a plain submit or cancel, naming the caller's workflow actions."""
    actions = list(dict.fromkeys(str(item["name"]) for item in available))
    advice = (
        f"use {', '.join(repr(action) for action in actions)}"
        if actions
        else "none of its actions is open to you now"
    )
    refused = errors.ValidationError(
        f"{entity_key} {name} moves only through its approval workflow"
        f" {workflow.get('workflow')!r}: {advice}",
        field_errors=[{"field": "action", "message": "use a workflow action"}],
        code="workflow_action_required" if actions else "workflow_no_action",
        params={
            "entity": entity_key,
            "name": name,
            "workflow": str(workflow.get("workflow")),
            "actions": ", ".join(actions),
        },
    )
    refused.details["workflow_actions"] = actions
    return refused


def workflow_needs_a_person(entity_key: str) -> errors.PermissionDenied:
    """The 403 for a service account at a step or state that asks for a role."""
    return errors.PermissionDenied(
        f"The approval workflow of {entity_key} asks for a role here, and a service account"
        " has none: a person must do this",
        code="workflow_needs_a_person",
        params={"entity": entity_key},
    )


def check_tenant_workflow(
    payload: Any,
    *,
    entity_key: str,
    base: Mapping[str, Any] | None,
    field_names: Collection[str],
    submittable: bool,
    source: str,
) -> dict[str, Any]:
    """A tenant's workflow, normalized; :class:`ValidationError` says what is wrong.

    The one definition of a valid tenant workflow, for the compiler, the
    designer's endpoints and configuration as code: its own rules, the
    ceiling of the module's workflow (``base``), the entity's fields
    (``field_names``, the tenant's custom fields included), and a submitted
    state when the entity is ``submittable``.
    """
    data = {**payload, "entity": entity_key} if isinstance(payload, Mapping) else payload
    workflow = normalize_workflow(data, source=source)
    problems = [] if base is None else list(_ceiling_problems(base, workflow))
    unknown = unknown_locked_field(workflow, field_names)
    if unknown is not None:
        problems.append(Problem("states", unknown))
    _refuse_problems(problems, source=source)
    if submittable:
        require_submitted_state(workflow, source=source)
    return workflow


def require_submitted_state(workflow: Mapping[str, Any], *, source: str) -> None:
    """Refuse a workflow that could never submit a document (#424).

    Its transitions are the only way to submit, so drafts would stay drafts.
    """
    if first_state_with(workflow, 1) is None:
        missing = _problem("workflow.problem.no_submitted_state", field="states")
        raise InvalidWorkflow([missing], source=source)


def _problem(key: str, *, field: str = "workflow", **args: str) -> Problem:
    return Problem(field, Message(key, args))


def unknown_locked_field(
    workflow: Mapping[str, Any], field_names: Collection[str]
) -> Message | None:
    """What to say about the first ``read_only`` entry that is no field of the entity."""
    for state in workflow["states"]:
        for field_name in state["read_only"]:
            if field_name not in field_names:
                return Message(
                    "workflow.problem.unknown_field",
                    {"state": str(state["name"]), "field": str(field_name)},
                )
    return None


def salvage_workflow(payload: Any, *, name: str) -> dict[str, Any]:
    """What can still be read of a workflow that no longer validates.

    The entity's documents cannot move while its workflow is invalid, but
    drafts stay editable, so the states' edit rules must still hold: a draft
    waiting for approval must not open up. A state whose roles or locked fields
    cannot be read is locked: nobody edits. The transitions are kept for the designer only.
    """
    data = payload if isinstance(payload, Mapping) else {}
    states = [
        {
            "name": raw["name"],
            "docstatus": raw.get("docstatus") if raw.get("docstatus") in (1, 2) else 0,
            "style": "neutral",
            "edit_roles": _salvaged_roles(raw),
            "read_only": _strings(raw.get("read_only")),
            "sla_hours": None,
            "notify_roles": [],
        }
        for raw in _mappings(data.get("states"))
        if isinstance(raw.get("name"), str)
    ]
    transitions = [
        {
            "name": str(raw.get("name", raw.get("action", ""))),
            "from": str(raw.get("from", "")),
            "to": str(raw.get("to", "")),
            "roles": _strings(raw.get("roles")),
            "condition": raw["condition"] if isinstance(raw.get("condition"), str) else None,
            "require_comment": raw.get("require_comment") is True,
            "on_success": raw["on_success"] if isinstance(raw.get("on_success"), str) else None,
        }
        for raw in _mappings(data.get("transitions"))
    ]
    salvaged: dict[str, Any] = {
        "workflow": name,
        "entity": None,
        "state_field": "workflow_state",
        "states": states,
        "transitions": transitions,
        "initial_state": None,
    }
    salvaged["initial_state"] = first_state_with(salvaged, 0)
    return salvaged


def _salvaged_roles(state: Mapping[str, Any]) -> list[str] | None:
    """Who may still edit in a state of a workflow that no longer validates."""
    locks, roles = state.get("read_only"), state.get("edit_roles")
    if locks is not None and (not isinstance(locks, list) or len(_strings(locks)) < len(locks)):
        return []
    return None if roles is None else _strings(roles)


def _mappings(value: Any) -> list[Mapping[str, Any]]:
    return [item for item in value if isinstance(item, Mapping)] if isinstance(value, list) else []


def _strings(value: Any) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def invalid_workflow_refusal(entity_key: str, problem: LocalizedText) -> errors.ValidationError:
    """The refusal of every move while the entity's own workflow is invalid (#424)."""
    return errors.ValidationError(
        f"{entity_key} documents cannot be submitted, cancelled or moved: their approval"
        f" workflow is invalid ({problem}). A Tenant Admin can fix or reset it in the"
        " workflow designer.",
        field_errors=[{"field": "action", "message": str(problem)}],
        code="workflow_invalid",
        params={"entity": entity_key, "problem": problem},
    )


def check_workflow_ceiling(
    base: Mapping[str, Any], tenant: Mapping[str, Any], *, source: str
) -> None:
    """Enforce the tenant permission ceiling over a module workflow (§8).

    Customizations tighten, never loosen: a tenant may narrow a module
    transition's roles (never add a role), add ``require_comment`` (never
    drop it), and add a condition where the module has none or tighten an
    existing one by AND-ing an extra clause (``(<module>) and (<extra>)``
    textually — never replace it). New transitions between two module
    states are rejected (a new path bypasses the module's approvals). A
    tenant may add a state only as a SIDE STATE of exactly one module
    state ``S``: every transition into it comes from ``S`` (or from
    another side state of ``S``), every transition out of it goes to
    ``S`` or to another side state of ``S``, and its ``docstatus`` equals
    ``S``'s. A state's edit rights may only narrow: ``edit_roles`` within the
    module's, every module ``read_only`` lock kept, and a side state no wider
    than ``S``. Changing a module state's docstatus, or where documents
    start, is rejected.

    Leaving a module state or transition out makes nothing looser, so it is
    accepted: a module version that adds a step must not stop a tenant whose
    copy lacks it (:func:`offered_steps` names what it could take over). The
    exception is cancelling: without a cancelled state the plain cancel right
    would do, whatever roles the module's own step asks for.

    All problems are named at once, so one correction is enough.
    """
    _refuse_problems(_ceiling_problems(base, tenant), source=source)


def _refuse_problems(problems: Iterable[Problem], *, source: str) -> None:
    """Raise one error for all ``problems``; none passes."""
    found = list(problems)
    if found:
        raise InvalidWorkflow(found, source=source)


def _ceiling_problems(base: Mapping[str, Any], tenant: Mapping[str, Any]) -> Iterator[Problem]:
    """What makes ``tenant`` looser than ``base`` (:func:`check_workflow_ceiling`)."""
    base_transitions = base.get("transitions")
    tenant_transitions = tenant.get("transitions")
    assert isinstance(base_transitions, list)
    assert isinstance(tenant_transitions, list)
    base_states = {
        state["name"]: state for state in base.get("states", []) if isinstance(state, Mapping)
    }
    tenant_states = {
        state["name"]: state for state in tenant.get("states", []) if isinstance(state, Mapping)
    }
    if cancels_by_transition(base) and not cancels_by_transition(tenant):
        yield _problem("workflow.problem.no_cancelled_state")
    start, own_start = _first_state(base), _first_state(tenant)
    if own_start in base_states and own_start != start:
        yield _problem("workflow.problem.start_state", state=start)
    for state_name, base_state in base_states.items():
        if state_name not in tenant_states:
            continue
        tenant_state = tenant_states[state_name]
        assert isinstance(base_state, Mapping)
        assert isinstance(tenant_state, Mapping)
        if tenant_state.get("docstatus", 0) != base_state.get("docstatus", 0):
            yield _problem("workflow.problem.docstatus_changed", state=state_name)
        yield from _edit_rights_problems(base_state, tenant_state)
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
            continue
        assert isinstance(tenant_item, Mapping)
        if tenant_item.get("to") != base_item.get("to"):
            yield _problem("workflow.problem.step_retargeted", step=base_item["name"])
        base_roles = set(base_item.get("roles") or [])
        tenant_roles = set(tenant_item.get("roles") or [])
        if not tenant_roles:
            yield _problem("workflow.problem.step_without_roles", step=base_item["name"])
        if not tenant_roles.issubset(base_roles):
            yield _problem(
                "workflow.problem.roles_added",
                step=base_item["name"],
                roles=", ".join(sorted(tenant_roles - base_roles)),
            )
        if base_item.get("require_comment") and not tenant_item.get("require_comment"):
            yield _problem("workflow.problem.comment_dropped", step=base_item["name"])
        yield from _condition_ceiling_problems(base_item, tenant_item)
    yield from _side_states_problems(base, tenant, base_by_key, tenant_by_key)


def _first_state(workflow: Mapping[str, Any]) -> str:
    """Where documents start: the first state listed."""
    return str(workflow["states"][0]["name"])


def _edit_rights_problems(limit: Mapping[str, Any], state: Mapping[str, Any]) -> Iterator[Problem]:
    """``state`` lets no role edit, and no field change, that ``limit`` does not."""
    allowed, roles = limit.get("edit_roles"), state.get("edit_roles")
    if allowed is not None and (roles is None or not set(roles) <= set(allowed)):
        yield _problem(
            "workflow.problem.edit_roles_added" if allowed else "workflow.problem.edit_opened",
            field="states",
            state=state["name"],
            module_state=limit["name"],
            roles=", ".join(allowed),
        )
    unlocked = sorted(set(limit.get("read_only") or []) - set(state.get("read_only") or []))
    if unlocked:
        yield _problem(
            "workflow.problem.lock_dropped",
            field="states",
            state=state["name"],
            fields=", ".join(unlocked),
        )


def offered_steps(
    base: Mapping[str, Any] | None, tenant: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """The module's transitions a tenant's copy lacks, for administrators to take over."""
    own = {(item["from"], item["name"]) for item in tenant["transitions"]}
    transitions = base["transitions"] if base is not None else []
    return [dict(item) for item in transitions if (item["from"], item["name"]) not in own]


def step_label(step: Mapping[str, Any]) -> str:
    """A transition as administrators read it: ``Revise: Rejected → Draft``."""
    return f"{step['name']}: {step['from']} → {step['to']}"


def _condition_ceiling_problems(
    base_item: Mapping[str, Any], tenant_item: Mapping[str, Any]
) -> Iterator[Problem]:
    """Enforce the condition rule: add where none, AND-tighten where one.

    The tenant condition must equal the module condition, or equal
    ``(<module condition>) and (<extra>)`` textually with a non-empty,
    parseable extra clause. Replacing the module condition (for example
    ``doc.total > 100000`` with ``doc.total > 1``) is a loosening and is
    rejected, as is dropping it.
    """
    from erp_core.expressions import ExpressionSyntaxError, parse

    action_name = base_item["name"]
    base_condition = base_item.get("condition")
    tenant_condition = tenant_item.get("condition")
    if not base_condition:
        return
    base_text = str(base_condition).strip()
    if not isinstance(tenant_condition, str) or not tenant_condition.strip():
        yield _problem("workflow.problem.condition_removed", step=action_name, condition=base_text)
        return
    tenant_text = tenant_condition.strip()
    if tenant_text == base_text:
        return
    prefix = f"({base_text}) and ("
    if tenant_text.startswith(prefix) and tenant_text.endswith(")"):
        extra = tenant_text[len(prefix) : -1].strip()
        if extra:
            try:
                parse(extra)
            except ExpressionSyntaxError as exc:
                yield _problem(
                    "workflow.problem.condition_invalid", step=action_name, detail=str(exc)
                )
            return
    yield _problem("workflow.problem.condition_replaced", step=action_name, condition=base_text)


def _side_states_problems(
    base: Mapping[str, Any],
    tenant: Mapping[str, Any],
    base_by_key: dict[tuple[str, str], Any],
    tenant_by_key: dict[tuple[str, str], Any],
) -> Iterator[Problem]:
    """Enforce the side-state rule for tenant-added states and transitions.

    A new transition between two module states is a shortcut around the
    module's approvals and is rejected. A tenant-added state must attach
    to exactly one module state ``S``: every transition touching it must
    run between it and ``S`` or between two side states of ``S``, and its
    ``docstatus`` must equal ``S``'s — so ``Pending Approval`` → ``On Hold`` →
    ``Pending Approval`` is accepted, while ``Draft`` → ``Approved`` and
    ``Pending Approval`` → ``On Hold`` → ``Approved`` are rejected.
    """
    module_states = {
        str(state["name"]): state for state in base.get("states", []) if isinstance(state, Mapping)
    }
    tenant_states = {
        str(state["name"]): state
        for state in tenant.get("states", [])
        if isinstance(state, Mapping)
    }
    added = set(tenant_states) - set(module_states)
    parent: dict[str, str] = {}

    def find(name: str) -> str:
        root = name
        while parent.get(root, root) != root:
            root = parent[root]
        while parent.get(name, name) != name:
            parent[name], name = root, parent[name]
        return root

    def union(left: str, right: str) -> None:
        parent[find(left)] = find(right)

    for (from_name, _), item in tenant_by_key.items():
        assert isinstance(item, Mapping)
        if (from_name, item["name"]) in base_by_key:
            continue
        to_name = item["to"]
        from_module = from_name in module_states
        to_module = to_name in module_states
        if from_module and to_module:
            yield _problem(
                "workflow.problem.path_added",
                step=item["name"],
                from_state=from_name,
                to_state=to_name,
            )
        if not from_module and not to_module:
            union(from_name, to_name)
    components: dict[str, set[str]] = {}
    for name in added:
        components.setdefault(find(name), set()).add(name)
    for members in components.values():
        incident: set[str] = set()
        for (from_name, _), item in tenant_by_key.items():
            assert isinstance(item, Mapping)
            if (from_name, item["name"]) in base_by_key:
                continue
            to_name = item["to"]
            if from_name in members and to_name in module_states:
                incident.add(to_name)
            if to_name in members and from_name in module_states:
                incident.add(from_name)
        if len(incident) != 1:
            yield _problem(
                "workflow.problem.side_state_hosts",
                states=", ".join(sorted(members)),
                hosts=", ".join(sorted(incident)) or "-",
            )
            continue
        host = next(iter(incident))
        host_docstatus = module_states[host].get("docstatus", 0)
        if _first_state(tenant) in members and host != _first_state(base):
            yield _problem("workflow.problem.start_state", state=_first_state(base))
        for name in sorted(members):
            if tenant_states[name].get("docstatus", 0) != host_docstatus:
                yield _problem(
                    "workflow.problem.side_state_docstatus",
                    state=name,
                    module_state=host,
                    docstatus=str(host_docstatus),
                )
            yield from _edit_rights_problems(module_states[host], tenant_states[name])
