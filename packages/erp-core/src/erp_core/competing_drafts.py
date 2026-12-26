"""Which drafts take up a quantity, said to somebody who wants it (issue #456).

An order line is delivered and billed in parts, and a draft already counts.
Whoever finds nothing left must hear why, or they look at an order that seems
open. A draft's name is only for those who may read the draft; everybody else
learns that other documents take up the quantity, and no more.
"""

from __future__ import annotations

import json
from collections.abc import Collection
from typing import Final
from uuid import UUID

from erp_core import errors
from erp_core.engine import EngineHandle
from erp_core.filters import MAX_IN_VALUES

__all__ = ["NO_DRAFTS", "competing_drafts"]

#: More names than this do not help anybody.
_NAMED: Final = 5

#: Message parameters when no draft takes anything.
NO_DRAFTS: Final = {"taken_by": "none", "drafts": ""}


async def competing_drafts(
    engine: EngineHandle, entity_key: str, draft_ids: Collection[UUID]
) -> dict[str, str]:
    """Parameters for a message about the ``entity_key`` drafts ``draft_ids``.

    ``taken_by`` selects the wording: ``none``; ``drafts``, all named in
    ``drafts``; ``some``, when there are more than those named; ``others``,
    when the caller may read none of them.
    """
    # The SDK hands out the engine this module belongs to.
    from erp_core.sdk import list_documents

    if not draft_ids:
        return dict(NO_DRAFTS)
    ids = sorted({str(value) for value in draft_ids})
    try:
        page = await list_documents(
            engine,
            entity_key,
            filters=json.dumps({"field": "id", "op": "in", "value": ids[:MAX_IN_VALUES]}),
            fields="name",
            order_by="name",
            limit=_NAMED,
        )
    except errors.PermissionDenied:
        return {"taken_by": "others", "drafts": ""}
    names = [str(item["name"]) for item in page["items"]]
    if not names:
        return {"taken_by": "others", "drafts": ""}
    return {
        "taken_by": "drafts" if len(names) == len(ids) else "some",
        "drafts": ", ".join(names),
    }
