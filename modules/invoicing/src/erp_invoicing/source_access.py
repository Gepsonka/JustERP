"""Which orders, deliveries and receipts somebody may name on an invoice (#529)."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from itertools import batched
from typing import Any, Final

from erp_core import errors
from erp_core.engine import EngineHandle
from erp_core.sdk import list_documents

from erp_invoicing.kinds import InvoiceKind
from erp_invoicing.sources import document_source, parse_id

__all__ = ["check_named_sources", "readable"]

#: Documents asked for at once; a longer page is refused.
_PAGE: Final = 200

_UNKNOWN: Final = "invoicing.error.source_not_found"


async def readable(engine: EngineHandle, entity_key: str, ids: Collection[str]) -> set[str]:
    """Which of the documents or lines ``ids`` the caller may read.

    None of them when the module that owns them is not installed or enabled.
    """
    found: set[str] = set()
    for some in batched(sorted(ids), _PAGE):
        try:
            page = await list_documents(
                engine,
                entity_key,
                filters=json.dumps({"field": "id", "op": "in", "value": some}),
                fields="id",
                order_by="id",
                limit=_PAGE,
            )
        except (errors.PermissionDenied, errors.NotFound):
            return set()
        found.update(str(item["id"]) for item in page["items"])
    return found


async def check_named_sources(
    engine: EngineHandle,
    kind: InvoiceKind,
    doc: Mapping[str, Any],
    *,
    stored: Mapping[str, Any],
) -> None:
    """Refuse an invoice that names an order, delivery or receipt the caller may not read.

    The answer is the same for one that does not exist. What ``stored`` names
    already is not asked again, so somebody who may not read the order can still
    edit the draft.
    """
    spec = document_source(kind)
    entities = {spec.order_header_field: spec.order_key}
    if spec.document is not None:
        entities[spec.document.header_field] = spec.source_key
    wrong = []
    for field, entity in entities.items():
        named = parse_id(doc.get(field) or None, field=field)
        if named is None or named == parse_id(stored.get(field), field=field):
            continue
        if not await readable(engine, entity, {str(named)}):
            wrong.append(field)
    if wrong:
        message = "there is no such document, or you may not see it"
        raise errors.ValidationError(
            f"Invalid {kind.entity} document: {', '.join(wrong)}: {message}",
            field_errors=[
                {"field": field, "code": _UNKNOWN, "message": message} for field in wrong
            ],
            code=_UNKNOWN,
        )
