"""Reading the documents of one print together (issue #535).

One by one, 200 invoices took nine queries each. The engine reads them in
pages cut by the number of their rows, so what does not fit is refused before
all of it is in memory, and other requests get their turn in between.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.sdk import EngineHandle, read_documents

from erp_printing.service import MAX_REQUEST_BYTES, too_large_together

__all__ = ["read_in_pages"]

#: The least a table row weighs in ``check_size``: its ids, dates and state.
_ROW_BYTES: Final = 400
#: More table rows than this cannot fit into a request, whatever they say.
MAX_ROWS: Final = MAX_REQUEST_BYTES // _ROW_BYTES


async def read_in_pages(
    engine: EngineHandle,
    entity_key: str,
    document_ids: Sequence[UUID],
    *,
    max_rows: int = MAX_ROWS,
) -> AsyncIterator[list[dict[str, Any]]]:
    """The documents as the caller may read them, in this order.

    More than ``max_rows`` table rows together are refused before they are read.
    Raises what reading the first one they may not read alone would.
    """
    try:
        async for page in read_documents(engine, entity_key, document_ids, max_rows=max_rows):
            yield page
    except errors.ValidationError as exc:
        if exc.code == "too_many_rows":
            raise too_large_together() from exc
        raise
