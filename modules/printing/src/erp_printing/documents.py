"""Reading the documents of one print together (issue #535).

One by one, 200 invoices took nine queries each. They are read a page at a
time, so what does not fit is refused before all of it is in memory.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.sdk import EngineHandle, read_documents

from erp_printing.service import too_large_together

__all__ = ["PAGE", "read_in_pages"]

#: How many documents one query reads; also the most a list query returns.
PAGE: Final = 200
#: The most table rows of one page. What may be printed together
#: (``MAX_REQUEST_BYTES``) has fewer: the ids and dates of a row alone take
#: more than 400 bytes.
MAX_ROWS: Final = 250_000


async def read_in_pages(
    engine: EngineHandle, entity_key: str, document_ids: Sequence[UUID]
) -> AsyncIterator[list[dict[str, Any]]]:
    """The documents as the caller may read them, in this order.

    Raises what reading the first one they may not read alone would.
    """
    for start in range(0, len(document_ids), PAGE):
        page = document_ids[start : start + PAGE]
        try:
            yield await read_documents(engine, entity_key, page, max_rows=MAX_ROWS)
        except errors.ValidationError as exc:
            if exc.code == "too_many_rows":
                raise too_large_together() from exc
            raise
