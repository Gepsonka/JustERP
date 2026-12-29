"""Where the records of entities made in the app are stored (issue #564, ADR 0016).

Compares layouts on one scratch database, with the same records in each: one
entity with 200,000 records, and 5,000 with 100 each (500 companies, 10 each).

- ``json``: one table for all companies, the values in ``custom``.
- ``partial``: the same with a partial expression index per company and field,
  as the custom fields of shipped entities have them (ADR 0006).
- ``slots``: the same with typed copies of the fields a company filters and
  sorts by, in columns that every entity uses for its own fields.
- ``partitioned``: ``slots`` in 32 partitions by company, and the main index
  without deleted records, so that a count reads only the index.
- ``values``: ``json`` with those copies as rows of a second table.
- ``own``: a real table per company and entity, like a module's.

Run ``python -m erp_bench.record_storage <step> ...`` with ``DATABASE_URL`` set
to an empty scratch database. Nothing here is part of the application.
"""

# ruff: noqa: S608, E501  the SQL is made of the constants below

from __future__ import annotations

import asyncio
import json
import os
import random
import statistics
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, Final

import asyncpg
from erp_core.custom_entities.source import filled_first
from erp_core.data.pages import EVERYTHING, Reached, page_sql

RECORDS: Final = int(
    os.environ.get("BENCH_RECORDS", "700000")
)  # two of seven belong to the big entity
ENTITIES: Final = 5_000
COMPANIES: Final = 500
RUNS: Final = 9
RESULTS: Final = Path(__file__).resolve().parents[2] / "results" / "record-storage-issue564.json"

BIG: Final = "00000000-0000-4000-8000-0000000fffff"
BIG_COMPANY: Final = "00000000-0000-4000-9000-000000000000"
SMALL: Final = "00000000-0000-4000-8000-000000000abc"
SMALL_COMPANY: Final = f"00000000-0000-4000-9000-{0xABC % COMPANIES:012x}"
OWNER: Final = "00000000-0000-4000-a000-000000000007"

_STANDARD: Final = """
  id uuid PRIMARY KEY, tenant_id uuid NOT NULL, {entity} name text NOT NULL,
  docstatus smallint NOT NULL DEFAULT 0, workflow_state text, owner_id uuid,
  created_at timestamptz NOT NULL DEFAULT now(), created_by uuid,
  modified_at timestamptz NOT NULL DEFAULT now(), modified_by uuid,
  version integer NOT NULL DEFAULT 1, custom jsonb NOT NULL DEFAULT '{{}}', deleted_at timestamptz
"""
_FILLERS: Final = [f"note_{n}" for n in range(15)]
_OWN_COLUMNS: Final = (
    "title text, plate text, status text, price numeric, bought date, holder uuid, seats bigint, "
    + ", ".join(f"{name} text" for name in _FILLERS)
)

#: One record per number; big and small entities take turns, as in real use.
_SOURCE: Final = f"""
  SELECT n,
    (lpad(to_hex(1780000000000 + n), 12, '0') || '70008000' || lpad(to_hex(n), 12, '0'))::uuid id,
    CASE WHEN n % 7 < 2 THEN '{BIG_COMPANY}'::uuid ELSE
      ('00000000-0000-4000-9000-' || lpad(to_hex(n / 7 * 5 % {ENTITIES} % {COMPANIES} + n % 7 - 2),
      12, '0'))::uuid END tenant_id,
    CASE WHEN n % 7 < 2 THEN '{BIG}'::uuid ELSE
      ('00000000-0000-4000-8000-' || lpad(to_hex(n / 7 * 5 % {ENTITIES} + n % 7 - 2),
      12, '0'))::uuid END entity_id,
    'V-' || n AS name, timestamptz '2026-01-01' + n * interval '20 s' AS modified_at,
    'Vehicle ' || md5(n::text) AS title, 'P-' || n AS plate,
    (ARRAY['new','used','sold','leased','repair','scrapped'])[1 + n * 31 % 6] AS status,
    (n::bigint * 7919 % 10000000) / 100.0 AS price, date '2015-01-01' + n * 13 % 4000 AS bought,
    ('00000000-0000-4000-a000-' || lpad(to_hex(n / 7 % 5000), 12, '0'))::uuid AS holder,
    2 + n % 7 AS seats, {", ".join(f"left(md5((n + {i})::text), 24) {f}" for i, f in enumerate(_FILLERS))}
  FROM generate_series({{first}}, {{last}}) n
"""
_FIELDS: Final = ["title", "plate", "status", "price", "bought", "holder", "seats", *_FILLERS]
_CUSTOM: Final = "jsonb_build_object(" + ", ".join(f"'{f}', {f}" for f in _FIELDS) + ")"
_SLOTS: Final = {
    "title": "text_1", "plate": "text_2", "status": "text_3",
    "price": "number_1", "bought": "time_1", "holder": "link_1",
}  # fmt: skip
_SLOT_TYPES: Final = {"text": ("text", 6), "number": ("numeric", 5), "time": ("timestamp", 4),
                      "link": ("uuid", 5)}  # fmt: skip
ALL_SLOTS: Final = [f"{kind}_{n}" for kind, (_, count) in _SLOT_TYPES.items()
                    for n in range(1, count + 1)]  # fmt: skip

#: Layouts with typed copies in the record itself, and every layout's table.
SLOT_LAYOUTS: Final = ("slots", "partitioned", "projected")
TABLES: Final = {
    "own": "own.big", "slots": "slot_record", "partitioned": "part_record",
    "projected": "part_record",
}  # fmt: skip

type Connection = asyncpg.Connection


async def _connect() -> Connection:
    return await asyncpg.connect(os.environ["DATABASE_URL"], command_timeout=1800)


def _standard_indexes(table: str, scope: str) -> list[str]:
    return [
        f"CREATE UNIQUE INDEX ON {table} ({scope}, name)",
        f"CREATE UNIQUE INDEX ON {table} (tenant_id, id)",
        f"CREATE INDEX ON {table} ({scope}, modified_at DESC, id)",
    ]


def _own_table(name: str) -> list[str]:
    """What the schema compiler gives an entity with these fields."""
    return [
        f"CREATE TABLE {name} ({_STANDARD.format(entity='')}, {_OWN_COLUMNS})",
        *_standard_indexes(name, "tenant_id"),
        f"CREATE UNIQUE INDEX ON {name} (tenant_id, plate) WHERE deleted_at IS NULL",
        *(f"CREATE INDEX ON {name} (tenant_id, {column}, id)"
          for column in ("title", "status", "price", "bought", "holder")),
    ]  # fmt: skip


async def load(db: Connection) -> dict[str, Any]:
    """The same records in every layout; ``own`` has a table for the big entity here."""
    shared = _STANDARD.format(entity="entity_id uuid NOT NULL,")
    slots = ", ".join(f"{kind}_{n} {sql}" for kind, (sql, count) in _SLOT_TYPES.items()
                      for n in range(1, count + 1))  # fmt: skip
    await db.execute("CREATE SCHEMA own")
    await db.execute(f"CREATE TABLE json_record ({shared})")
    await db.execute(f"CREATE TABLE slot_record ({shared}, {slots})")
    await db.execute(
        "CREATE TABLE record_value (tenant_id uuid NOT NULL, entity_id uuid NOT NULL,"
        " field text NOT NULL, record_id uuid NOT NULL, text_value text, number_value numeric,"
        " time_value timestamp, link_value uuid, PRIMARY KEY (record_id, field))"
    )
    for statement in _own_table("own.big")[:1]:
        await db.execute(statement)
    base = "id, tenant_id, entity_id, name, modified_at, custom"
    step = min(100_000, RECORDS)
    for first in range(0, RECORDS, step):
        await db.execute(
            "CREATE TEMP TABLE source AS " + _SOURCE.format(first=first, last=first + step - 1)
        )
        values = f"id, tenant_id, entity_id, name, modified_at, {_CUSTOM}"
        await db.execute(f"INSERT INTO json_record ({base}) SELECT {values} FROM source ORDER BY n")
        await db.execute(
            f"INSERT INTO slot_record ({base}, {', '.join(_SLOTS.values())})"
            f" SELECT {values}, {', '.join(_SLOTS)} FROM source ORDER BY n"
        )
        for field, slot in _SLOTS.items():
            await db.execute(
                f"INSERT INTO record_value (tenant_id, entity_id, field, record_id,"
                f" {slot.split('_')[0]}_value)"
                f" SELECT tenant_id, entity_id, '{field}', id, {field} FROM source ORDER BY n"
            )
        columns = "id, tenant_id, name, modified_at, " + ", ".join(_FIELDS)
        await db.execute(
            f"INSERT INTO own.big ({columns}) SELECT {columns} FROM source"
            f" WHERE entity_id = '{BIG}' ORDER BY n"
        )
        await db.execute("DROP TABLE source")
    scope = "tenant_id, entity_id"
    statements = [
        *_standard_indexes("json_record", scope),
        *_standard_indexes("slot_record", scope),
        *(f"CREATE INDEX ON slot_record ({scope}, {slot}, id) WHERE {slot} IS NOT NULL"
          for slot in ALL_SLOTS),
        *(f"CREATE INDEX ON record_value ({scope}, field, {kind}_value, record_id)"
          f" WHERE {kind}_value IS NOT NULL" for kind in _SLOT_TYPES),
        *_own_table("own.big")[1:],
    ]  # fmt: skip
    for statement in statements:
        await db.execute(statement)
    for table in ("json_record", "slot_record", "record_value", "own.big"):
        await db.execute(f"VACUUM (ANALYZE) {table}")
    sizes = await db.fetch(
        "SELECT c.oid::regclass::text AS name, pg_table_size(c.oid) AS data,"
        " pg_indexes_size(c.oid) AS indexes FROM pg_class c JOIN pg_namespace n"
        " ON n.oid = c.relnamespace WHERE c.relkind = 'r' AND n.nspname IN ('public', 'own')"
    )
    return {row["name"]: {"data_mb": row["data"] >> 20, "index_mb": row["indexes"] >> 20}
            for row in sizes}  # fmt: skip


#: How each layout reads a field, for one company's entity.
def _reader(layout: str, company: str) -> Callable[[str], str]:
    def from_json(field: str) -> str:
        if field in ("price", "seats"):
            return (f"(CASE WHEN tenant_id = '{company}' THEN JSON_VALUE(custom,"
                    f" 'strict $.\"{field}\".number() ? (@.abs() < 1e300)' RETURNING numeric) END)")  # fmt: skip
        if field == "holder":
            return (f"(CASE WHEN tenant_id = '{company}' THEN JSON_VALUE(custom,"
                    f" 'strict $.\"{field}\"' RETURNING uuid) END)")  # fmt: skip
        return f"(custom ->> '{field}')"  # ISO dates sort as text

    if layout in ("own", "projected"):
        return lambda field: field
    if layout in SLOT_LAYOUTS:
        return lambda field: _SLOTS.get(field, from_json(field))
    return from_json


def queries(layout: str, *, big: bool = True) -> dict[str, str]:
    """What people do every day, as the layout's SQL."""
    company, entity = (BIG_COMPANY, BIG) if big else (SMALL_COMPANY, SMALL)
    f = _reader(layout, company)
    table = TABLES.get(layout, "json_record")
    if layout == "own" and not big:
        table = "own.t_2748"
    scope = f"tenant_id = '{company}' AND deleted_at IS NULL"
    if layout == "projected":
        stored = _reader("slots", company)
        fields = ", ".join(f"{stored(field)} AS {field}" for field in _FIELDS)
        table = (f"(SELECT id, tenant_id, name, docstatus, created_at, modified_at, version,"
                 f" deleted_at, {fields} FROM part_record WHERE entity_id = '{entity}') AS record")  # fmt: skip
    elif layout != "own":
        scope = f"entity_id = '{entity}' AND {scope}"
    day = "date '{}'" if layout == "own" else "'{}'"
    newest = "ORDER BY modified_at DESC, id LIMIT 51"
    page = f"SELECT * FROM {table} WHERE {scope}"

    def ordered(field: str, direction: str = "asc") -> str:
        order = f"{f(field)} {direction} NULLS LAST, id ASC"
        if layout in ("own", "json"):
            return f"{page} ORDER BY {order} LIMIT 51"
        # As the application asks: its index has no empty values, so those are a part of their own.
        return page_sql(
            columns=f"*, {f(field)} AS sort_value",
            source=table,
            name="record",
            where=[scope],
            reached=Reached(EVERYTHING),
            parts=filled_first(f(field), direction, "id"),
            order_sql=f"sort_value {direction} NULLS LAST, id ASC",
            limit="51",
        )

    found = {
        "open one record": f"{page} AND id = (SELECT id FROM {table} WHERE {scope} LIMIT 1)",
        "list, newest first": f"{page} {newest}",
        "list, a page in the middle": f"{page} AND modified_at < '2026-03-20' {newest}",
        "filter by a choice": f"{page} AND {f('status')} = 'sold' {newest}",
        "filter by a unique text": f"{page} AND {f('plate')} = 'P-{350000 if big else 3848}' {newest}",
        "filter by price and date": f"{page} AND {f('price')} BETWEEN 5000 AND 6000"
        f" AND {f('bought')} >= {day.format('2024-01-01')} {newest}",
        "sort by a text": ordered("title"),
        "sort by a number, highest first": ordered("price", "desc"),
        "sort by a date": ordered("bought"),
        "search in two texts": f"{page} AND ({f('title')} ILIKE '%abcde%'"
        f" OR {f('plate')} ILIKE '%abcde%') {newest}",
        "records that link to one": f"{page} AND {f('holder')} = '{OWNER}' {newest}",
        "count": f"SELECT count(*) FROM {table} WHERE {scope}",
        "report: totals per choice": f"SELECT {f('status')}, count(*), sum({f('price')})"
        f" FROM {table} WHERE {scope} GROUP BY 1",
        "report: field without a copy": f"SELECT {f('seats')}, sum({f('price')})"
        f" FROM {table} WHERE {scope} GROUP BY 1",
    }  # fmt: skip
    if layout == "values":
        found = {name: sql for name, sql in found.items() if name.startswith(("sort", "filter", "records"))}  # fmt: skip
        found.update(_value_queries(company, entity, newest, 350000 if big else 3848))
    return found


def _value_queries(company: str, entity: str, newest: str, plate: int) -> dict[str, str]:
    scope = f"tenant_id = '{company}' AND entity_id = '{entity}'"

    def having(field: str, condition: str) -> str:
        return (f"id IN (SELECT record_id FROM record_value WHERE {scope}"
                f" AND field = '{field}' AND {condition})")  # fmt: skip

    def ordered(field: str, kind: str, direction: str = "") -> str:
        return (f"SELECT r.* FROM record_value v JOIN json_record r ON r.id = v.record_id"
                f" AND r.tenant_id = v.tenant_id WHERE v.tenant_id = '{company}'"
                f" AND v.entity_id = '{entity}' AND v.field = '{field}' AND r.deleted_at IS NULL"
                f" AND v.{kind}_value IS NOT NULL"
                f" ORDER BY v.{kind}_value {direction}, v.record_id {direction} LIMIT 51")  # fmt: skip

    page = f"SELECT * FROM json_record WHERE {scope} AND deleted_at IS NULL"
    return {
        "filter by a choice": f"{page} AND {having('status', 'text_value = ' + repr('sold'))} {newest}",
        "filter by a unique text": f"{page} AND {having('plate', f'text_value = {f"P-{plate}"!r}')} {newest}",
        "filter by price and date": f"{page} AND"
        f" {having('price', 'number_value BETWEEN 5000 AND 6000')} AND"
        f" {having('bought', 'time_value >= ' + repr('2024-01-01'))} {newest}",
        "sort by a text": ordered("title", "text"),
        "sort by a number, highest first": ordered("price", "number", "DESC"),
        "sort by a date": ordered("bought", "time"),
        "records that link to one": f"{page} AND {having('holder', f'link_value = {OWNER!r}')} {newest}",
    }  # fmt: skip


async def _explain(db: Connection, sql: str, *, runs: int = RUNS) -> dict[str, Any]:
    """Median time and the pages touched; the first run is reported apart."""
    plans = []
    for _ in range(runs + 1):
        text = await db.fetchval(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}")
        plans.append(json.loads(text)[0])
    first, rest = plans[0], plans[1:]
    top = rest[-1]["Plan"]
    node = top
    while node.get("Plans") and node["Node Type"] in ("Limit", "Gather", "Gather Merge", "Sort",
                                                      "Incremental Sort", "Result"):  # fmt: skip
        node = node["Plans"][-1]
    total = [plan["Execution Time"] + plan["Planning Time"] for plan in rest]
    return {
        "ms": round(statistics.median(total), 2),
        "best_ms": round(min(total), 2),
        "first_ms": round(first["Execution Time"] + first["Planning Time"], 2),
        "planning_ms": round(statistics.median(plan["Planning Time"] for plan in rest), 2),
        "buffers": top["Shared Hit Blocks"] + top["Shared Read Blocks"],
        "rows": top["Actual Rows"],
        "plan": f"{node['Node Type']} {node.get('Index Name', '')}".strip(),
    }


async def read(db: Connection, layout: str) -> dict[str, Any]:
    """Every query, for the entity with 200,000 records and for one with 100."""
    result: dict[str, Any] = {}
    for size in ("big", "small"):
        result[size] = {name: await _explain(db, sql)
                        for name, sql in queries(layout, big=size == "big").items()}  # fmt: skip
    return result


async def partitioned(db: Connection) -> dict[str, Any]:
    """The ``slots`` records in partitions by company."""
    await db.execute(
        "CREATE TABLE part_record (LIKE slot_record INCLUDING DEFAULTS) PARTITION BY HASH (tenant_id)"
    )
    for number in range(32):
        await db.execute(
            f"CREATE TABLE part_record_{number} PARTITION OF part_record"
            f" FOR VALUES WITH (MODULUS 32, REMAINDER {number})"
        )
    await db.execute("INSERT INTO part_record SELECT * FROM slot_record ORDER BY id")
    scope = "tenant_id, entity_id"
    statements = [
        "ALTER TABLE part_record ADD PRIMARY KEY (tenant_id, id)",
        f"CREATE UNIQUE INDEX ON part_record ({scope}, name)",
        f"CREATE INDEX ON part_record ({scope}, modified_at DESC, id) WHERE deleted_at IS NULL",
        *(f"CREATE INDEX ON part_record ({scope}, {slot}, id) WHERE {slot} IS NOT NULL"
          for slot in ALL_SLOTS),
        "VACUUM (ANALYZE) part_record",
    ]  # fmt: skip
    for statement in statements:
        await db.execute(statement)
    pages = await db.fetchval(
        "SELECT pg_table_size(tableoid) >> 20 FROM part_record WHERE tenant_id = $1 LIMIT 1",
        BIG_COMPANY,
    )
    return {"partition_of_the_big_company_mb": pages}


async def partial_indexes(db: Connection) -> dict[str, Any]:
    """The indexes of ADR 0006 for the big company's fields, and what building one costs."""
    f = _reader("partial", BIG_COMPANY)
    took = {}
    for field in _SLOTS:
        started = time.perf_counter()
        await db.execute(
            f"CREATE INDEX big_{field} ON json_record ({f(field)}, id)"
            f" WHERE tenant_id = '{BIG_COMPANY}' AND entity_id = '{BIG}' AND {f(field)} IS NOT NULL"
        )
        took[field] = round(time.perf_counter() - started, 2)
    await db.execute("ANALYZE json_record")
    return {"seconds_per_index": took}


async def _new_records(db: Connection, layout: str, table: str, first: int) -> dict[str, Any]:
    """1,000 records in one transaction, then each changed once, both rolled back."""
    source = _SOURCE.format(first=first, last=first + 999)
    base = "id, tenant_id, entity_id, name, modified_at, custom"
    values = f"id, '{BIG_COMPANY}', '{BIG}', name, modified_at, {_CUSTOM}"
    extra, extra_values = "", ""
    change = 'custom = custom || \'{"status": "sold"}\', version = version + 1, modified_at = now()'
    if layout in SLOT_LAYOUTS:
        extra, extra_values = ", " + ", ".join(_SLOTS.values()), ", " + ", ".join(_SLOTS)
        change += ", text_3 = 'sold'"
    insert = f"INSERT INTO {table} ({base}{extra}) SELECT {values}{extra_values} FROM ({source}) s"
    if layout == "own":
        columns = ", ".join(_FIELDS)
        insert = (f"INSERT INTO {table} (id, tenant_id, name, modified_at, {columns})"
                  f" SELECT id, '{BIG_COMPANY}', name, modified_at, {columns} FROM ({source}) s")  # fmt: skip
        change = "status = 'sold', version = version + 1, modified_at = now()"
    ids = f"id IN (SELECT id FROM ({source}) s)"
    statements = {
        "insert": [insert],
        "update": [f"UPDATE {table} SET {change} WHERE tenant_id = '{BIG_COMPANY}' AND {ids}"],
    }
    if layout == "values":
        statements["insert"] += [
            f"INSERT INTO record_value (tenant_id, entity_id, field, record_id, {kind}_value)"
            f" SELECT '{BIG_COMPANY}', '{BIG}', '{field}', id, {field} FROM ({source}) s"
            for field, kind in ((field, slot.split("_")[0]) for field, slot in _SLOTS.items())
        ]
        statements["update"].append(
            f"UPDATE record_value SET text_value = 'sold' WHERE field = 'status' AND record_{ids}"
        )
    runs: dict[str, list[tuple[float, int, int]]] = {"insert": [], "update": []}
    for _ in range(5):
        transaction = db.transaction()
        await transaction.start()
        for name, parts in statements.items():
            ms, buffers, wal = 0.0, 0, 0
            for sql in parts:
                plan = json.loads(
                    await db.fetchval(f"EXPLAIN (ANALYZE, BUFFERS, WAL, FORMAT JSON) {sql}")
                )[0]
                top = plan["Plan"]
                ms += plan["Execution Time"] + plan["Planning Time"]
                buffers += top["Shared Hit Blocks"] + top["Shared Read Blocks"]
                wal += top["WAL Bytes"]
            runs[name].append((ms, buffers, wal))
        await transaction.rollback()
    return {name: {"ms": round(statistics.median(run[0] for run in found), 1),
                   "buffers": round(statistics.median(run[1] for run in found)),
                   "wal_kb": round(statistics.median(run[2] for run in found) / 1024)}
            for name, found in runs.items()}  # fmt: skip


async def generic_plans(db: Connection, layout: str) -> dict[str, Any]:
    """The same with one plan for every company, as a prepared statement may get it."""
    table = TABLES[layout]
    entity = "" if layout == "own" else f" AND entity_id = '{BIG}'"
    page = f"SELECT * FROM {table} WHERE tenant_id = $1{entity} AND deleted_at IS NULL"
    title = "title" if layout == "own" else _SLOTS["title"]
    found = {
        "list, newest first": f"{page} ORDER BY modified_at DESC, id LIMIT 51",
        "sort by a text": f"{page} AND {title} IS NOT NULL ORDER BY {title}, id LIMIT 51",
    }
    result: dict[str, Any] = {}
    async with db.transaction():
        await db.execute("SET LOCAL plan_cache_mode = force_generic_plan")
        for name, sql in found.items():
            await db.execute(f"PREPARE generic (uuid) AS {sql}")
            result[name] = await _explain(db, f"EXECUTE generic ('{BIG_COMPANY}')")
            await db.execute("DEALLOCATE generic")
    return result


async def mix(layout: str) -> dict[str, Any]:
    """Eight people at work for ten seconds: mostly lists, some changes, a few reports."""
    weights = {
        "open one record": 30, "list, newest first": 25, "filter by a choice": 10,
        "filter by price and date": 5, "sort by a text": 5, "sort by a number, highest first": 5,
        "records that link to one": 10, "search in two texts": 4, "count": 3,
        "report: totals per choice": 3,
    }  # fmt: skip
    found = [queries(layout, big=big) for big in (True, False)]
    times: dict[str, list[float]] = {name: [] for name in weights}
    until = time.perf_counter() + 10

    async def person(seed: int) -> None:
        chance = random.Random(seed)  # noqa: S311 the same mix in every run
        db = await _connect()
        while time.perf_counter() < until:
            name = chance.choices(list(weights), list(weights.values()))[0]
            sql = chance.choice(found)[name]
            started = time.perf_counter()
            await db.fetch(sql)
            times[name].append((time.perf_counter() - started) * 1000)
        await db.close()

    await asyncio.gather(*(person(seed) for seed in range(8)))
    slow = {name: round(sorted(values)[int(len(values) * 0.95)], 1)
            for name, values in times.items() if values}  # fmt: skip
    return {"requests": sum(map(len, times.values())), "p95_ms": slow}


async def write(db: Connection, layout: str) -> dict[str, Any]:
    """What 1,000 records cost to add and to change."""
    table = TABLES.get(layout, "json_record")
    return await _new_records(db, layout, table, 2_000_000)


async def many_partial(db: Connection) -> dict[str, Any]:
    """Every query plans with, and every write checks, all companies' partial indexes."""
    await db.execute("DROP TABLE IF EXISTS crowded")
    await db.execute("CREATE TABLE crowded (LIKE json_record INCLUDING ALL)")
    await db.execute("INSERT INTO crowded SELECT * FROM json_record LIMIT 1000")
    await db.execute("ANALYZE crowded")
    result: dict[str, Any] = {}
    made = 0
    for wanted in (0, 100, 500, 1000, 2000):
        while made < wanted:
            async with db.transaction():
                for _ in range(50):
                    owner = f"00000000-0000-4000-9000-{made // 20 + 1000:012x}"
                    value = _reader("partial", owner)("price" if made % 2 else "title")
                    await db.execute(
                        f"CREATE INDEX crowded_{made} ON crowded ({value}, id)"
                        f" WHERE tenant_id = '{owner}' AND {value} IS NOT NULL"
                    )
                    made += 1
        opened = await _explain(
            db, f"SELECT * FROM crowded WHERE tenant_id = '{BIG_COMPANY}' AND id = '{BIG}'"
        )
        result[str(wanted)] = {
            "open_ms": opened["ms"],
            "planning_ms": opened["planning_ms"],
            "write": await _new_records(db, "json", "crowded", 3_000_000),
        }
    await db.execute("DROP TABLE crowded")
    return result


async def many_tables(db: Connection) -> dict[str, Any]:
    """5,000 tables: what they cost to make, to keep and to change."""
    catalog = ("SELECT sum(pg_total_relation_size(oid))::bigint >> 20 FROM pg_class"
               " WHERE relnamespace = 'pg_catalog'::regnamespace AND relkind = 'r'")  # fmt: skip
    before = await db.fetchval(catalog)
    started = time.perf_counter()
    for first in range(0, ENTITIES, 25):
        async with db.transaction():
            for number in range(first, first + 25):
                await db.execute(";".join(_own_table(f"own.t_{number}")))
    made = time.perf_counter() - started
    columns = "id, tenant_id, name, modified_at, " + ", ".join(_FIELDS)
    source = _SOURCE.format(first=0, last=RECORDS - 1)
    await db.execute(f"INSERT INTO own.t_2748 ({columns}) SELECT {columns} FROM ({source}) s"
                     f" WHERE entity_id = '{SMALL}'")  # fmt: skip
    await db.execute("VACUUM (ANALYZE) own.t_2748")
    started = time.perf_counter()
    for first in range(0, 500, 25):
        async with db.transaction():
            for number in range(first, first + 25):
                await db.execute(f"ALTER TABLE own.t_{number} ADD COLUMN added text")
    altered = time.perf_counter() - started
    other = await _connect()
    memory = "SELECT sum(total_bytes)::bigint >> 10 FROM pg_backend_memory_contexts"
    fresh = await other.fetchval(memory)
    for number in range(1000):
        await other.fetch(f"SELECT * FROM own.t_{number} WHERE tenant_id = '{BIG}' LIMIT 1")
    touched = await other.fetchval(memory)
    await other.close()
    return {
        "seconds_to_create": round(made, 1),
        "relations": await db.fetchval("SELECT count(*) FROM pg_class"),
        "catalog_mb": {"before": before, "after": await db.fetchval(catalog)},
        "seconds_to_add_a_column_to_500": round(altered, 1),
        "connection_memory_kb": {"fresh": fresh, "after 1,000 tables": touched},
    }


async def _meanwhile(work: Callable[[Connection], Awaitable[None]], layout: str) -> dict[str, Any]:
    """The slowest single write to the big entity while ``work`` runs."""
    writer, worker = await _connect(), await _connect()
    table = TABLES.get(layout, "json_record")
    entity = "" if layout == "own" else f", entity_id = '{BIG}'"
    ids = await writer.fetch(f"SELECT id FROM {table} WHERE tenant_id = '{BIG_COMPANY}' LIMIT 500")
    waits: list[float] = []
    stop = asyncio.Event()

    async def keep_writing() -> None:
        number = 0
        while not stop.is_set():
            row = ids[number % len(ids)]["id"]
            started = time.perf_counter()
            await writer.execute(
                f"UPDATE {table} SET version = version + 1{entity} WHERE tenant_id = $1 AND id = $2",
                BIG_COMPANY, row,
            )  # fmt: skip
            waits.append((time.perf_counter() - started) * 1000)
            number += 1
            await asyncio.sleep(0.005)

    task = asyncio.create_task(keep_writing())
    await asyncio.sleep(2)
    quiet = list(waits)
    waits.clear()
    started = time.perf_counter()
    await work(worker)
    took = time.perf_counter() - started
    await asyncio.sleep(0.2)
    stop.set()
    await task
    await writer.close()
    await worker.close()
    return {"seconds": round(took, 2), "writes_meanwhile": len(waits),
            "slowest_write_ms": round(max(waits), 1),
            "median_write_ms": round(statistics.median(waits), 1),
            "slowest_write_before_ms": round(max(quiet), 1)}  # fmt: skip


async def change(db: Connection) -> dict[str, Any]:
    """Applying a changed definition while others write to the entity."""
    f = _reader("partial", BIG_COMPANY)
    await db.execute("CREATE TABLE IF NOT EXISTS applied (id int PRIMARY KEY, definition jsonb)")

    async def definition_only(worker: Connection) -> None:
        await worker.execute(
            "INSERT INTO applied VALUES (1, '{}') ON CONFLICT (id) DO UPDATE SET definition = '{}'"
        )

    async def partial(worker: Connection) -> None:
        await worker.execute(
            f"CREATE INDEX changed ON json_record ({f('note_1')}, id)"
            f" WHERE tenant_id = '{BIG_COMPANY}' AND entity_id = '{BIG}'"
        )

    async def fill_slot(worker: Connection) -> None:
        last = "00000000-0000-0000-0000-000000000000"
        while True:
            row = await worker.fetchrow(
                "WITH part AS (SELECT id FROM slot_record WHERE tenant_id = $1 AND entity_id = $2"
                " AND id > $3 ORDER BY id LIMIT 1000), done AS (UPDATE slot_record r"
                " SET text_4 = r.custom ->> 'note_1' FROM part WHERE r.tenant_id = $1"
                " AND r.id = part.id) SELECT max(id::text) AS last FROM part",
                BIG_COMPANY, BIG, last,
            )  # fmt: skip
            if row is None or row["last"] is None:
                return
            last = row["last"]

    async def new_column(worker: Connection) -> None:
        await worker.execute("ALTER TABLE own.big ADD COLUMN IF NOT EXISTS added text")

    async def new_column_behind_a_report(worker: Connection) -> None:
        reader = await _connect()
        transaction = reader.transaction()
        await transaction.start()
        await reader.fetchval("SELECT count(*) FROM own.big")

        async def finish() -> None:
            await asyncio.sleep(3)
            await transaction.rollback()
            await reader.close()

        ending = asyncio.create_task(finish())
        await worker.execute("ALTER TABLE own.big ADD COLUMN IF NOT EXISTS added_later text")
        await ending

    async def own_index(worker: Connection) -> None:
        await worker.execute("CREATE INDEX changed_own ON own.big (tenant_id, note_1, id)")

    result = {
        "shared: any change of the definition": await _meanwhile(definition_only, "json"),
        "partial: index a field": await _meanwhile(partial, "json"),
        "slots: copy a field (200,000 records)": await _meanwhile(fill_slot, "slots"),
        "own: new column": await _meanwhile(new_column, "own"),
        "own: new column while a 3 s report runs": await _meanwhile(
            new_column_behind_a_report, "own"
        ),
        "own: index a field": await _meanwhile(own_index, "own"),
    }
    with suppress(asyncpg.PostgresError):
        await db.execute("DROP INDEX changed, own.changed_own")
    return result


async def main(steps: list[str]) -> None:
    """Run the steps in order and keep their results."""
    db = await _connect()
    results = json.loads(RESULTS.read_text()) if RESULTS.exists() else {}
    for step in steps:
        load_before = [round(value, 1) for value in os.getloadavg()]
        name, _, layout = step.partition(":")
        work: dict[str, Callable[[], Awaitable[dict[str, Any]]]] = {
            "load": lambda: load(db),
            "partial": lambda: partial_indexes(db),
            "partitioned": lambda: partitioned(db),
            "read": lambda layout=layout: read(db, layout),  # type: ignore[misc]
            "write": lambda layout=layout: write(db, layout),  # type: ignore[misc]
            "generic": lambda layout=layout: generic_plans(db, layout),  # type: ignore[misc]
            "mix": lambda layout=layout: mix(layout),  # type: ignore[misc]
            "many-partial": lambda: many_partial(db),
            "many-tables": lambda: many_tables(db),
            "change": lambda: change(db),
        }
        started = time.perf_counter()
        results[step] = await work[name]()
        results[step]["_load"] = load_before
        RESULTS.write_text(json.dumps(results, indent=1) + "\n")
        print(step, round(time.perf_counter() - started, 1), "s, load", load_before, flush=True)  # noqa: T201 progress
    await db.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
