"""Document tools: find, read, create, change, submit and cancel business documents.

Plain functions over :class:`~erp_mcp.api.ErpApi`; ``server.py`` registers them
as MCP tools. Results are shaped for an agent: compact, bounded in size, and
always carrying the ``version`` the next change needs.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from erp_mcp.api import ApiReply, ErpApi, api_path
from erp_mcp.errors import ErpApiError

#: Largest result, in characters of JSON as the MCP library prints it.
MAX_RESULT_CHARS: Final = 40_000

#: Longest text value shown in a list; ``get_document`` returns it whole.
MAX_LIST_TEXT_CHARS: Final = 200

DEFAULT_LIST_LIMIT: Final = 20
MAX_LIST_LIMIT: Final = 50

#: Never left out of a large document: identity, state and the next version.
_ALWAYS_KEPT: Final = frozenset({"id", "name", "version", "docstatus", "workflow_state"})

#: Attributes of a field definition an agent needs, copied when they are set.
_FIELD_ATTRIBUTES: Final = (
    "required",
    "needs_value",
    "read_only",
    "unique",
    "allow_on_submit",
    "server_default",
    "depends_on",
)

#: Engine columns of a table row. An agent needs the row's ``id`` and ``idx``.
_ROW_SYSTEM_COLUMNS: Final = frozenset(
    {
        "tenant_id",
        "name",
        "docstatus",
        "workflow_state",
        "owner_id",
        "created_at",
        "created_by",
        "modified_at",
        "modified_by",
        "version",
        "parent_id",
        "parent_field",
    }
)

#: Columns that every table row has together, unlike an entry of a JSON value.
_ROW_MARKS: Final = frozenset({"parent_id", "parent_field", "idx", "tenant_id"})

#: Not workflow actions: they have tools of their own (amend has none), which a
#: client allows or refuses separately.
_LIFECYCLE_ACTIONS: Final = frozenset({"submit", "cancel", "amend"})

#: The ``docstatus`` of a cancelled document, and of the workflow states for it.
_CANCELLED: Final = 2

#: Menu entries of documents; settings and module pages have deeper paths.
_ENTITY_PATH: Final = re.compile(r"/app/([a-z][a-z0-9_]*\.[A-Za-z][A-Za-z0-9_]*)")


async def list_entities(api: ErpApi) -> dict[str, Any]:
    """The entities the user may read, from the tenant's own menu."""
    menu = await api.get(api_path("meta", "navigation"))
    return {
        "entities": [
            {"entity": match[1], "label": entry["label"], "section": entry["section"]}
            for entry in menu["navigation"]
            if (match := _ENTITY_PATH.fullmatch(entry["path"]))
        ]
    }


async def describe_entity(api: ErpApi, entity: str) -> dict[str, Any]:
    """What an agent must know to fill in ``entity`` and act on it."""
    meta = await _metadata(api, entity)
    described: dict[str, Any] = {
        "entity": meta["key"],
        "label": meta["label"],
        "title_field": meta.get("title_field"),
        "search_fields": meta.get("search_fields", []),
        # The API describes an entity only to those who may read it.
        "your_rights": [
            "read",
            *sorted(right for right, held in (meta.get("caller_rights") or {}).items() if held),
        ],
        "submittable": bool(meta.get("is_submittable")),
        "fields": [_describe_field(item) for item in meta["fields"]],
    }
    workflow = meta.get("workflow")
    if workflow:
        described["workflow"] = _describe_workflow(workflow)
    if meta.get("workflow_problem"):
        described["workflow_problem"] = (
            "The workflow is invalid, so no document can be submitted, cancelled or moved until an"
            f" administrator fixes it: {meta['workflow_problem']}"
        )
    return described


def _describe_field(item: Mapping[str, Any]) -> dict[str, Any]:
    described = {"name": item["name"], "type": item["type"], "label": item["label"]}
    described |= {name: item[name] for name in _FIELD_ATTRIBUTES if item.get(name)}
    if item.get("default") is not None:
        described["default"] = item["default"]
    options = item.get("options") or {}
    if options.get("choices"):
        described["choices"] = options["choices"]
    if item["type"] == "table":
        described["row_entity"] = item.get("target")
        described["row_fields"] = [_describe_field(row) for row in options.get("fields", [])]
    elif item.get("target"):
        described["links_to"] = item["target"]
    return described


def _describe_workflow(workflow: Mapping[str, Any]) -> dict[str, Any]:
    shown = ("name", "from", "to", "roles", "condition", "require_comment")
    return {
        "initial_state": workflow.get("initial_state"),
        "actions": [
            {name: transition[name] for name in shown if transition.get(name)}
            for transition in workflow.get("transitions", [])
        ],
    }


async def list_documents(
    api: ErpApi,
    entity: str,
    *,
    search: str | None = None,
    filters: Mapping[str, Any] | None = None,
    fields: Sequence[str] | None = None,
    order_by: str | None = None,
    limit: int = DEFAULT_LIST_LIMIT,
    cursor: str | None = None,
) -> dict[str, Any]:
    """One page of documents, or the matches of a text search."""
    params: dict[str, str | int] = {"limit": limit}
    if filters:
        params["filters"] = json.dumps(filters)
    if search is not None:
        if fields or order_by or cursor:
            raise ErpApiError(
                "search cannot be combined with fields, order_by or cursor. Use filters for a full"
                " list. Nothing was sent."
            )
        found = await api.get(api_path("resource", entity, "search"), params | {"q": search})
        page = _page(found["items"], None)
        if len(page["items"]) == limit:
            page["note"] = "There may be more matches: search for something more specific."
        return page
    chosen = list(fields) if fields else await _list_fields(api, entity)
    params["fields"] = ",".join(dict.fromkeys([*chosen, "version"]))
    if order_by:
        params["order_by"] = order_by
    if cursor:
        params["cursor"] = cursor
    found = await api.get(api_path("resource", entity), params)
    return _page(found["items"], found.get("next_cursor"))


async def _list_fields(api: ErpApi, entity: str) -> list[str]:
    """The columns the entity's own list shows, plus its state; a table row in full."""
    meta = await _metadata(api, entity)
    if meta.get("is_child"):
        return ["idx", *(item["name"] for item in meta["fields"])]
    names = ["name"]
    if meta.get("title_field"):
        names.append(meta["title_field"])
    names += [
        item["name"]
        for item in meta["fields"]
        if item.get("in_list_view") and item["type"] != "table"
    ]
    if meta.get("is_submittable"):
        names.append("docstatus")
    if meta.get("workflow"):
        names.append("workflow_state")
    return names


def _page(items: list[dict[str, Any]], next_cursor: str | None) -> dict[str, Any]:
    page = {
        "items": [{name: _shown(value) for name, value in item.items()} for item in items],
        "next_cursor": next_cursor,
    }
    if _size(page) > MAX_RESULT_CHARS:
        raise ErpApiError(
            f"These {len(items)} documents are too large to return at once. Ask for fewer fields"
            " or a smaller limit."
        )
    return page


def _shown(value: Any) -> Any:
    if isinstance(value, str) and len(value) > MAX_LIST_TEXT_CHARS:
        return f"{value[:MAX_LIST_TEXT_CHARS]}… [cut from {len(value)} characters; use doc_get]"
    return value


async def get_document(
    api: ErpApi, entity: str, document_id: UUID, *, fields: Sequence[str] | None = None
) -> dict[str, Any]:
    """One document, or the named fields of it."""
    params = {"fields": ",".join(fields)} if fields else None
    return _document(await api.get(api_path("resource", entity, str(document_id)), params))


async def create_document(
    api: ErpApi, entity: str, values: Mapping[str, Any], *, idempotency_key: str
) -> dict[str, Any]:
    """Create a draft; the same key and values never create a second one."""
    reply = await api.write(
        "POST",
        api_path("resource", entity),
        values,
        idempotency_key=idempotency_key,
        if_unknown="Repeat the call with the same idempotency_key and the same values: that"
        " cannot create a second document.",
    )
    return _written(reply)


async def update_document(
    api: ErpApi, entity: str, document_id: UUID, *, version: int, values: Mapping[str, Any]
) -> dict[str, Any]:
    """Change the given fields of the document at ``version``."""
    path = api_path("resource", entity, str(document_id))
    body = {**values, "version": version}
    reply = await api.write(
        "PATCH",
        path,
        body,
        idempotency_key=_key_of(path, body),
        if_unknown="Read the document with doc_get to see whether your change is there before"
        " you repeat it.",
    )
    return _written(reply)


async def run_workflow_action(
    api: ErpApi,
    entity: str,
    document_id: UUID,
    action: str,
    *,
    version: int,
    comment: str | None = None,
) -> dict[str, Any]:
    """Run one workflow transition by name."""
    if action in _LIFECYCLE_ACTIONS:
        raise ErpApiError(
            f"{action!r} is not a workflow action. Use doc_submit or doc_cancel; amending is not"
            " available here. Nothing was sent."
        )
    return await run_action(api, entity, document_id, action, version=version, comment=comment)


async def submit_or_cancel(
    api: ErpApi, entity: str, document_id: UUID, action: str, *, version: int
) -> dict[str, Any]:
    """Submit or cancel a document, unless the entity's workflow takes that step.

    A workflow always submits, and cancels if it has a cancelled state: the API
    refuses the plain action then. Refusing first names the actions to use.
    """
    meta = await _metadata(api, entity)
    if "workflow" not in meta:
        raise ErpApiError(
            f"The API does not say whether {entity} has a workflow, so {action} is refused."
            " Nothing was changed. Tell the user."
        )
    workflow = meta["workflow"]
    if workflow and (action == "submit" or _may_cancel(workflow)):
        steps = ", ".join(
            f"{step['name']!r} (from {step['from']!r})" for step in workflow.get("transitions", [])
        )
        raise ErpApiError(
            f"{entity} has a workflow that takes this step, so {action} is not available for"
            " it. Nothing was changed."
            f" Use doc_workflow_action if the user asked for one of its actions: {steps}."
        )
    return await run_action(api, entity, document_id, action, version=version)


def _may_cancel(workflow: Mapping[str, Any]) -> bool:
    """Whether the workflow cancels by itself (so assumed when it lists no states)."""
    states = workflow.get("states")
    return not states or any(state.get("docstatus") == _CANCELLED for state in states)


async def run_action(
    api: ErpApi,
    entity: str,
    document_id: UUID,
    action: str,
    *,
    version: int,
    comment: str | None = None,
) -> dict[str, Any]:
    """Run a document action on the document at ``version``."""
    path = api_path("resource", entity, str(document_id), "actions", action)
    body: dict[str, Any] = {"version": version}
    if comment is not None:
        body["comment"] = comment
    reply = await api.write(
        "POST",
        path,
        body,
        idempotency_key=_key_of(path, body),
        if_unknown="Repeat exactly the same call: the action cannot run twice.",
    )
    return _written(reply)


def _key_of(path: str, body: Mapping[str, Any]) -> str:
    """The ``Idempotency-Key`` of a change to a document at the version in ``body``.

    A change moves the version, so it can succeed only once per version: a key
    made from the request is right for every repeat of it.
    """
    request = f"{path}\n{json.dumps(body, sort_keys=True)}"
    return f"mcp-{hashlib.sha256(request.encode()).hexdigest()}"


async def _metadata(api: ErpApi, entity: str) -> dict[str, Any]:
    return await api.get(api_path("meta", entity))


def _written(reply: ApiReply) -> dict[str, Any]:
    result = _document(reply.body)
    if reply.replayed:
        result["already_done"] = (
            "An earlier identical call already did this, and nothing was done now. The document"
            " is shown as it was then; read it with doc_get for its present version."
        )
    return result


def _document(document: dict[str, Any]) -> dict[str, Any]:
    """The document, without its largest fields when it is too big to return."""
    document = {
        name: _without_system_columns(value)
        for name, value in document.items()
        if name != "tenant_id"
    }
    kept = dict(document)
    left_out: dict[str, str] = {}
    by_size = sorted(document, key=lambda name: _size(document[name]), reverse=True)
    for name in by_size:
        if _size(kept) <= MAX_RESULT_CHARS:
            break
        if name in _ALWAYS_KEPT:
            continue
        value = kept.pop(name)
        rows = f"{len(value)} rows, " if isinstance(value, list) else ""
        left_out[name] = f"{rows}{_size(value)} characters"
    result: dict[str, Any] = {"document": kept}
    if left_out:
        rows_filter = {"field": "parent_id", "op": "=", "value": document.get("id")}
        result["left_out"] = left_out
        result["left_out_note"] = (
            "These fields have values but are too large to return together. Ask doc_get for one"
            f" of them by name; it returns fields up to {MAX_RESULT_CHARS} characters. Read a"
            " longer table page by page: doc_list with the table's row_entity from doc_describe,"
            f' order_by "idx" and filters {json.dumps(rows_filter)}, adding'
            ' {"field": "parent_field", "op": "=", "value": the table\'s name} if the type has'
            " several tables of that row_entity. Never write a table back without having read"
            " all of it: rows you leave out are deleted."
        )
    return result


def _without_system_columns(value: Any) -> Any:
    """A table's rows without their engine columns; any other value as it is."""
    if not isinstance(value, list):
        return value
    return [
        {name: cell for name, cell in row.items() if name not in _ROW_SYSTEM_COLUMNS}
        if isinstance(row, dict) and row.keys() >= _ROW_MARKS
        else row
        for row in value
    ]


def _size(value: Any) -> int:
    return len(json.dumps(value, indent=2, ensure_ascii=False))
