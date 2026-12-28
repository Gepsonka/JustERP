"""One page of a list out of several ordered ones (issue #573, ADR 0006).

An index gives the records with *one* value in the order of a list. For several
values, or for "their own or shared with them", no index has the order of the
whole, and Postgres reads a tenant's records from the newest on until the page is
full. :func:`page_sql` instead reads a page of each part, each with an index of
its own, and takes the first rows of them together. It is one statement, so all
parts show the same moment.

Only text is made here. Who asks says which parts there are, that no row is in
two of them, and that together they are the list.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

__all__ = ["EVERYTHING", "PagePart", "Reached", "page_sql", "values_sql"]

#: :attr:`Reached.where` for somebody from whom nothing is hidden.
EVERYTHING: Final = "TRUE"


@dataclass(frozen=True, slots=True)
class PagePart:
    """Rows of a list that no other part has."""

    #: What makes a row one of this part. ``$n`` are the numbers of the whole statement.
    where: str
    #: ``ORDER BY`` in this part, where an index has the order of the list in other words.
    order_sql: str | None = None
    #: The rows all come after those of the parts before. They are read only if
    #: those don't fill the page.
    only_if_room: bool = False
    #: A query for a column ``value``: there is a page for each, and ``where``
    #: compares with ``"each"."value"``. For values nobody can list beforehand.
    each: str | None = None


@dataclass(frozen=True, slots=True)
class Reached:
    """Which rows of a list somebody may see.

    The condition and the parts that hold it instead are one value, and
    :func:`page_sql` always asks for it: nobody can replace the parts, or leave the
    condition out because of them, and show everybody's rows (issue #573).
    """

    #: Holds for every row. ``None``: each of ``parts`` says it, so there must be some.
    #: :data:`EVERYTHING` has to be said.
    where: str | None
    #: How the list divides. ``where`` is added to each of them.
    parts: tuple[PagePart, ...] = ()
    #: Whether ``parts`` also say all that the filter of the list says. Then leave it
    #: out of the statement: Postgres takes two conditions on one column for
    #: independent, expects far too few rows and may read the whole table.
    filtered: bool = False

    def __post_init__(self) -> None:
        if self.where is None and not self.parts:
            raise ValueError("neither a condition nor parts say who may see the list")


def _all_of(conditions: Sequence[str]) -> str:
    """In brackets: an ``OR`` in one of them must not get around the others."""
    return " AND ".join(f"({one})" for one in conditions)


def page_sql(
    *,
    columns: str,
    source: str,
    name: str,
    where: Sequence[str],
    reached: Reached,
    parts: Sequence[PagePart] = (),
    order_sql: str,
    limit: str,
) -> str:
    """The statement for the first ``limit`` rows of a list.

    ``source`` is what follows ``FROM``, and ``name`` what the conditions call it.
    ``columns`` must have those of ``order_sql`` among them. ``limit`` is a
    placeholder; placeholders may repeat, so ``where`` is bound once for all parts.

    ``parts`` divide a list for its order. It can't be divided by ``reached`` as well.
    """
    if parts and reached.parts:
        raise ValueError("a list is divided either by who may see it or by its order")
    parts = reached.parts or parts
    if reached.where is not None:
        where = [*where, reached.where]

    def read(part: PagePart | None, *room: str) -> str:
        conditions = [*where, *([] if part is None else [part.where]), *room]
        order = order_sql if part is None else part.order_sql or order_sql
        page = (
            f"SELECT {columns} FROM {source} WHERE {_all_of(conditions)}"  # noqa: S608 the callers' SQL
            f" ORDER BY {order} LIMIT {limit}"
        )
        if part is None or part.each is None:
            return page
        return (
            f'SELECT "page".* FROM ({part.each}) AS "each"'  # noqa: S608 the callers' SQL
            f' CROSS JOIN LATERAL ({page}) AS "page"'
        )

    def first_of(pages: Sequence[str]) -> str:
        return (
            f'SELECT * FROM (({") UNION ALL (".join(pages)})) AS "{name}"'  # noqa: S608 the callers' SQL
            f" ORDER BY {order_sql} LIMIT {limit}"
        )

    if not parts:
        return read(None)
    if len(parts) == 1 and parts[0].each is None:
        return read(parts[0])
    before: list[str] = []
    pages: list[str] = []
    for part in parts:
        if not part.only_if_room or not pages:
            pages.append(read(part))
            continue
        # Postgres asks once whether there is room, before it starts to read.
        full = f'"before_{len(before)}"'
        before.append(f"{full} AS MATERIALIZED ({first_of(pages)})")
        room = f"(SELECT count(*) FROM {full}) < {limit}"  # noqa: S608 a name from above
        pages = [f"SELECT * FROM {full}", read(part, room)]  # noqa: S608 a name from above
    return (f"WITH {', '.join(before)} " if before else "") + first_of(pages)


def values_sql(*, column: str, source: str, where: str, wanted: str = "TRUE") -> str:
    """The values that ``column`` has in the rows of ``where``, empty ones left out.

    ``wanted`` is a condition on ``"value"``. It belongs here and not in the part:
    there Postgres would read all rows of an unwanted value to find none.

    For :attr:`PagePart.each`. Each value is one step in an index that begins with
    the columns of ``where`` and ``column``; ``SELECT DISTINCT`` would read all rows.
    """
    first = f"SELECT {column} FROM {source} WHERE ({where}) AND {column}"  # noqa: S608 the callers' SQL
    smallest = f"ORDER BY {column} LIMIT 1"
    return (
        f'WITH RECURSIVE "found" ("value") AS (({first} IS NOT NULL {smallest}) UNION ALL'  # noqa: S608 the callers' SQL
        f' SELECT ({first} > "found"."value" {smallest}) FROM "found"'
        ' WHERE "found"."value" IS NOT NULL)'
        f' SELECT "value" FROM "found" WHERE "value" IS NOT NULL AND ({wanted})'
    )
