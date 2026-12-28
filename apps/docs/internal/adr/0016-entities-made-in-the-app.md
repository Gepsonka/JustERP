# ADR-0016: records of entities made in the app share one partitioned table

- Date: 2026-12-27
- Status: accepted
- Deciders: maintainer (epic #567: users create entities in the app); storage, implementation (issue #564)
- Supersedes: none
- Superseded by: none

## Context

Administrators will create entities in the app. A module's entity has its own
table, generated from its definition ([§6.3](/root/ARCHITECTURE#63-generated-table-definitions)).
Entities made in the app cannot simply get the same: tenants never change the
DDL, and the hosted service has many companies in one database. Fields that
companies add to shipped entities are values in `custom`, with a partial index
per company and field ([ADR 0006](0006-index-management.md)).

The records should be as fast to work with as a module's: nothing people do
daily may take over a second with 200,000 records in one entity.

## Decision

1. **One table for all companies, `core.record`**, with the standard columns,
   the entity's id and the values in `custom`. The rows of child tables are in a
   second one, `core.record_row`. Creating, changing or deleting an entity never
   changes the DDL.
2. **Partitioned by company:** `PARTITION BY HASH (tenant_id)`, 32 partitions.
   A company's records then lie close together instead of among everybody's.
   The primary key is `(tenant_id, id)`, and every statement names the company.
3. **Typed copies of values** in columns that every entity uses for its own
   fields: `text_1`…, `number_1`…, `date_1`…, `moment_1`…, `link_1`…. The applied
   definition says which field has which column. Each column has one index
   `(tenant_id, entity_id, <column>, id)` without empty values, so the number
   of indexes is fixed, whatever companies create.
   - **`custom` stays the truth.** One place in the write layer fills the copies, in the
     same statement, for every write: forms, imports, anonymization, the clearing
     of removed fields and undo. Only filters, sorts and the unique check use copies;
     a record is always shown from `custom`. A nightly job, and
     `erp records check`, compare the two, report differences and repair them from `custom`.
   - **The engine chooses the fields** that get a copy, by what they are used for:
     unique, link, list, filter, title and search, in this order. Administrators do not see
     columns. When the columns of a kind are used up, the check of a draft says that
     filtering by the further fields is slower.
   - **A filter uses a copy only when it is complete.** Until the background fill has
     ended, the field is read from `custom`, so no list shows wrong records meanwhile.
   - A field gets a free column of its kind when it is first applied. It has no
     values then, so there is nothing to copy. Only a field that gets its column
     later is filled in the background, 1,000 records at a time, and is read
     from `custom` until that is done.
   - A field without a copy can still be filtered, by reading the entity's records.
   - **A list sorted by a copy is read in two parts** of one statement: the records
     that have a value, in the order of the index, and behind them those that
     have none. The second part is only read when the first does not fill the page.
     With `ORDER BY … NULLS LAST` over both, Postgres could not use the index, because it has no
     empty values. An index with them would cost about 56 bytes for
     each of the 28 columns, so 1.5 kB for every record, more than the record
     itself. In exchange, the pages at the very end of a list, those without a value,
     read the records of the entity.
   - Unique fields use columns of their own, `unique_1`…, with a unique index.
   - A B-tree entry has a limit of about 2,700 bytes, so a text with a copy has
     at most 500 characters. Long texts get no copy.
4. **Code reads an entity, not the table.** The compiled definition gives the
   source of its records as a derived table with the fields as columns:

   ```sql
   (SELECT id, tenant_id, name, …, text_1 AS title, number_1 AS price
      FROM core.record WHERE tenant_id = $1 AND entity_id = '…') AS record
   ```

   Postgres gives this the same plan as the table itself (measured below).
   Lists, filters, links and reports then need no second way to build SQL.

5. **The guard demands the entity.** Today a statement on `core.record` with the
   company but without the entity passes the tenant SQL guard, and would open a
   record under another entity's rights. For the two shared tables the guard
   requires `entity_id` as well, in tests, in CI and at run time.
6. **Definitions are not in `meta.entity`**, which has no company and about 45
   places that read it. They have tables of their own, whose rows belong to a
   company. A place that does not know entities made in the app then finds
   nothing, instead of showing them to every company.

## Measurements

One entity with 200,000 records and 5,000 entities with 100 each (500 companies,
10 each), 22 fields, about 1 kB a record. PostgreSQL 17.12 with 128 MB
`shared_buffers`, on a laptop shared with other work (load 13 to 36), so
compare the columns with each other; the pages (8 kB) do not depend on the load.
Medians of nine runs after a first one, planning included.
`tools/bench/src/erp_bench/record_storage.py` repeats them; all results are in
`tools/bench/results/record-storage-issue564.json`.

| 200,000 records                 | `custom` only | Index per company | Copies | **Copies, partitioned** | Own table |
| ------------------------------- | ------------- | ----------------- | ------ | ----------------------- | --------- |
| Open a record                   | 0.1 ms        | 0.1 ms            | 0.2 ms | **0.2 ms**              | 0.1 ms    |
| List, newest first              | 0.1 ms        | 0.3 ms            | 0.1 ms | **0.1 ms**              | 0.2 ms    |
| Filter by a choice              | 0.3 ms        | 126 ms            | 0.3 ms | **0.3 ms**              | 0.2 ms    |
| Filter by price and date        | 301 ms        | 1.8 ms            | 1.6 ms | **1.6 ms**              | 1.3 ms    |
| Look up a unique value          | 383 ms        | 0.1 ms            | 0.1 ms | **0.2 ms**              | 0.1 ms    |
| Sort by a text                  | 517 ms        | 0.1 ms            | 0.2 ms | **0.2 ms**              | 0.1 ms    |
| Records that link to one        | 397 ms        | 0.1 ms            | 0.3 ms | **0.2 ms**              | 0.1 ms    |
| Search inside two texts         | 537 ms        | 543 ms            | 992 ms | **94 ms**               | 90 ms     |
| Count                           | 456 ms        | 425 ms            | 416 ms | **28 ms**               | 22 ms     |
| Report: totals per choice       | 556 ms        | 410 ms            | 451 ms | **47 ms**               | 37 ms     |
| Report: by a field without copy | 412 ms        | 401 ms            | 539 ms | **149 ms**              | 42 ms     |
| Pages read by the count         | 89,119        | 89,385            | 89,119 | **1,876**               | 1,179     |
| Pages read by the totals        | 89,135        | 89,401            | 89,119 | **27,141**              | 14,302    |
| Add 1,000 records               | 34 ms         | 57 ms             | 77 ms  | **66 ms**               | 46 ms     |
| Change 1,000 records            | 17 ms         | 45 ms             | 54 ms  | **97 ms**               | 66 ms     |

- The entities with 100 records took under 2 ms in every layout.
- **Derived table** (decision 4) on the partitioned one: the same pages; 0.3 ms
  for the list, 105 ms for the search, 54 ms for the totals.
- **One plan for all companies**, as a prepared statement can get it: 0.2 ms for
  the list, against 0.1 ms with an own table.
- **Eight people at once** for ten seconds (lists, single records, 10% searches,
  counts and reports): 6,055 requests against 5,302 with own tables. 95% of the
  lists and filters took under 13 ms, of the reports 300 ms, of the searches 633 ms.
  With own tables it was 31, 165 and 362 ms.

**Applying a change while others write to the entity**

| Change                                  | Takes | Slowest write meanwhile |
| --------------------------------------- | ----- | ----------------------- |
| Shared table: the definition            | 0 s   | 9 ms                    |
| Copies: fill a column (200,000 records) | 44 s  | 434 ms                  |
| Index per company: new index            | 0.3 s | 338 ms                  |
| Own table: new column                   | 0 s   | 13 ms                   |
| Own table: new column during a report   | 3.1 s | 3,033 ms                |
| Own table: new index                    | 0.7 s | 726 ms                  |

**What grows with the number of companies**

- _An index per company and field:_ opening one record takes 0.06 ms with none,
  2.6 ms with 500, 7 ms with 1,000 and 21 ms with 2,000 of them, for everybody. 500
  companies that use the cap of ADR 0006 (20) would have 10,000.
- _Own tables:_ 5,000 of them are 66,000 relations and 155 MB of catalogue. A
  connection that touched 1,000 of them kept 78 MB of memory, against 1.3 MB. A
  backup locks every table, and the default Postgres has room for 6,400 locks in all.

Sorts were first measured without the records that have no value. The benchmark now runs
the statement of the application: with 28,571 records in the large entity a page sorted by a
text, number or date takes under 1 ms and reads 54 to 57 pages, against 11 for the newest
records. The table above is measured again with the final columns. A test holds the plan of a sorted page to the rows it shows.

The indexes of the shared tables come with the kernel's migration. The metadata sync, the
worker's nightly builds and its proposals ([ADR 0006](0006-index-management.md)) go by the
shipped entities and by `core.managed_index`, and neither has these tables. That matters:
`CREATE INDEX CONCURRENTLY` does not work on a partitioned table. A later index on them
is made on each partition first and attached then.

## Alternatives considered

- **A table per entity and company:** the fastest for one entity, by little.
  It needs DDL at run time and in every upgrade, a new column waits behind every
  report and holds up all writes meanwhile, and memory, catalogue and backup
  grow with the number of companies.
- **Values in `custom` alone:** half a second for every sort and most filters,
  and up to
  1.7 seconds the first time.
- **An index per company and field**, as for custom fields: fast for the company, slower
  for all others with each index. Good enough for a few fields on shipped entities, not
  as the base of whole entities.
- **Copies as rows of a second table:** any number of fields. A filter by a
  common choice took 159 ms because it joins everything it finds, two filters
  took 11 ms instead of 2, it writes the most, and every query would need another shape.
- **Copies without partitions:** sorts and filters are as fast, but everything
  that reads all records of an entity takes ten times longer, because they lie
  among those of all other companies.

## Consequences

- **A record is checked against one definition and saved under the same.** Every write
  locks the entity's row against an apply and compares the applied version with
  the one its values were checked against. If another was applied meanwhile, the answer is a 409.
- **What a change means is listed for every option** (`option_rules`): whether it decides
  who sees what, which is for administrators, and which changes the existing
  records allow. An option that is not listed is refused to others, and a test fails.
- **A company has limits:** 200 entities, 200,000 characters for one definition and 500
  choices for a field. Operators can change them. The processes keep compiled
  definitions up to a size, not a number, because one can be 300 times as large as another.
- **Service accounts can make entities**, so who did it is stored like the author of a
  record: without a foreign key to the people.
- Making the tables takes about 2,000 locks in one transaction (64 partitions, each with its
  indexes), a third of what the default Postgres has room for.
- The numbers of copies are fixed columns: more of them need a migration, which adds
  empty columns and is quick. The first set: 8 texts, 6 numbers, 4 dates, 2 moments, 8 links
  and 3 unique values per entity. These limits replace the cap on indexes.
- The number of partitions cannot change without rewriting the table. A company with
  millions of records can get a partition of its own that way, by an operator.
- A statement that forgets the company probes all 32 partitions; the guard
  refuses it anyway.
- Whatever is registered by table name (audit, document rules, trees, personal
  data) knows one entity per table today. For the shared tables it has to ask the
  record's `entity_id`.
- The 32 partitions are written by hand, like the audit partitions: the schema
  compiler does not know them, and `erp db check` has to.
- Links from entities made in the app have no foreign key; the engine checks them, as it
  does for modules that are only used (`uses`).

## When to decide again

- **One entity grows past about five million records**, or a company fills most of its
  partition: measure whether its lists and reports still answer in a second.
- **Companies often run out of copies.** More columns are a migration; if most entities
  need more than twice as many, copies as rows of a second table are the next step.
- **The hosted service has fewer than about a hundred companies per database.** Then
  tables of their own cost little.
- **Writes become the bottleneck:** a change writes about three times as much
  to the write-ahead log as with `custom` alone.

### Moving one very large entity to a table of its own

Code reads an entity through the source in its compiled definition (decision 4), so
only that source changes. An operator would:

1. write the entity as a module with
   [`python_source`](0015-definitions-in-python.md) and create its table with
   `erp db revision`;
2. copy the records in batches, with their ids, while people go on working, and copy again
   what has changed since;
3. stop writes to the entity for a moment, copy the rest, and switch the definition
   to the new table in the same transaction.

Ids stay, so links, comments, files and the history stay valid. The key of the
entity changes from `custom.<Name>` to the module's, and the places that store keys
have to follow. None of this is built.

## Open questions

- A search inside texts reads all records of the entity in every layout. A
  trigram index needs the extension `pg_trgm`, which JustERP does not require today.
