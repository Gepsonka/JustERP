---
title: Entities made in the app
---

# Entities made in the app

Why they are stored as they are is in
[ADR 0016](adr/0016-entities-made-in-the-app.md), how to use them in _Making your own
entities_ (`api/own-entities` in the public docs). This page is for people who change
the code around them.

## The pieces (`erp_core.custom_entities`)

| Module         | What it does                                                                  |
| -------------- | ----------------------------------------------------------------------------- |
| `names`        | The namespace `custom`, which no module can take, and the key `custom.<Name>` |
| `rules`        | Pure: what is wrong with a draft, what a change does, what will be slow       |
| `option_rules` | For every option: does it decide who sees what, and which changes fit records |
| `limits`       | How much a company can define                                                 |
| `drafts`       | Save, check, apply, older versions. Apply is one transaction                  |
| `applied`      | Reads the entities in use, always for one company                             |
| `copies`       | Which fields get a typed column, and their values                             |
| `source`       | The query that stands for the table of an entity                              |
| `links`        | Whether something without a foreign key links to a record                     |
| `upkeep`       | Fills copies, finds and repairs differences                                   |

The definitions are in `meta.custom_entity`, `meta.custom_entity_version` and
`meta.custom_entity_copy`, not in `meta.entity`. The records are in `core.record`, the
rows of their documents in `core.record_row`.

## Rules

- **The key alone finds nothing.** Two companies can both have `custom.Vehicle`. Every
  cache, message and stored answer with an entity key needs the company too, and
  `applied_entity` asks for it.
- **A list of all entities** from `meta.entity` misses these. Add
  `applied_entities(connection, tenant_id=…)`, or decide that the place does
  not offer them yet. `test_custom_entities_places.py` has a line for each place.
- **Read from `CompiledEntity.from_sql()`**, not from `entity.table`. The tenant guard
  refuses a statement on the shared tables that does not say which entity it
  means, even where it only warns about others. In a module that is
  `erp_core.sdk.query.qualified(spec)`; name columns by an alias, never by the table.
- **`custom` is the truth.** Forms, prints and exports show it. The typed columns are for
  conditions and sorting, and only once they are complete. The write layer sets them
  with every write and refuses a value for one of them by hand.
- **A new option of a definition gets a line in `option_rules`.** Until then only administrators
  can change it, only without records, and a test fails.
- **A list by a copy is read in parts.** `RecordSource.index_lacks_empty` says when, and
  `filled_first` makes the parts for `page_sql`: the filled values by their index, then the empty
  ones. A plain `ORDER BY … NULLS LAST` reads the whole entity. These parts are only an order: who may see
  what is in `Reached`, which `page_sql` adds to each of them. `list_parts` never divides a list of
  these entities, because the shared tables have no index by owner or by status.
- **A write names the version its values were checked against** (`SharedEntity.revision`). If another
  one is applied by the time it has the lock, it is refused (409).
- **A moment is stored in UTC with its offset**, also when the sender left the offset out.
- **Links have no foreign key**, neither these nor custom fields of the type
  `link`. Deleting asks `linking_entity`. A link that is written at the same moment as
  its target is deleted can be left over, as with the links a module only `uses`.

## Copies

When a field in use starts to need a copy, applying reserves a column and queues
`core.fill_record_copies`. It works in portions of 1,000 records with a transaction
each. New writes fill the column from the start, and lists read `custom` until
`finish_fill` finds the column complete.

Every night `core.check_record_copies` compares the copies with the records. It logs
each difference as an error, because only a write past the write layer can cause one,
and has it repaired. By hand:

```bash
erp records check --tenant acme
erp records check --repair
```

A value in a column that no field has is found and emptied too. Two records with the
same value of a unique field cannot be repaired: the command names one of them, goes on with
the rest and exits with 1. Lists read that field from `custom` until somebody has
corrected a record and the next repair has filled the column.

## Tests

`apps/api/tests/made_entities.py` makes entities for tests.
`test_custom_entities_isolation.py` attacks every generic route with the records of a
second company that uses the same name, and with those of another entity of the
same company, which are in the same table. A new generic route belongs into its list.
