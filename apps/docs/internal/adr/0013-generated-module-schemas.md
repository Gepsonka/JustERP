# ADR-0013: schemas generated from entity metadata and definitions

- Date: 2026-12-25
- Status: accepted
- Deciders: maintainer (issue #365); the runner and file format, implementation
- Supersedes: none
- Superseded by: [0015](0015-definitions-in-python.md) for the file format: where this says YAML, a
  definition is now a Python class

## Context

Each module described its data twice: in the entity YAML
([§7.3](/root/ARCHITECTURE#73-entity-definition-python)), which the engine reads,
and in hand-written SQL migrations that called the database function
`core.create_entity_table`. Nothing compared the two. A new option in a
`select` needed a CHECK edited by hand, links had no foreign keys, and epic
#364 (Postgres is plain storage) leaves no room for database functions that
create tables.

## Decision

1. **The entity YAML is the only source of a module's schema.**
   `erp_core.schema.compiler` turns it into SQLAlchemy Core tables
   (`MetaData(schema="<module>")`): the standard columns, keys and indexes,
   one column per stored field, NOT NULL and defaults, a CHECK per
   `options.choices`, a unique index per `unique` flag, composite foreign
   keys for links and child rows. There are no ORM classes. The compiler is
   pure and deterministic; names longer than 63 bytes are shortened with a
   hash.
2. **What fields cannot say is declared next to them.** An entity may list
   `checks` and `indexes` (partial, unique, descending, on an expression), and
   a field may carry a `column` block (`default`, `nullable`, `type: uuid`)
   where the database differs from the form. `type: uuid` is for the id of a
   record that `link` cannot name; `line_of` next to it says which document's
   line it is, and every save checks that. A column users may see is a
   field, `read_only` when only the server fills it; one they may not see is
   listed under the entity's `internal_columns`. A table that is no entity (a
   job record, a log, a secret) is declared in `metadata/tables/<name>.yaml`,
   with the same column grammar. There is no other way to get a column or a
   table. An expression may use only the row's own
   columns and built-in functions. Anything the metadata cannot express
   needs a new metadata key first, because the drift check refuses what the
   metadata does not know (decision 4). Control characters in options, defaults
   and expressions are refused: nobody would see them in a review.
3. **Alembic generates, the existing runner applies.** `erp db revision
<module>` builds a scratch database from the committed migrations, lets
   Alembic's autogenerate compare its tables and columns with the compiled
   ones, and renders the operations as SQL into the module's next
   `migrations/NNNN_<what>.sql`. A person reviews and commits the file.
   `erp modules install` applies it with the runner that already exists:
   checksummed, forward-only, one transaction per file, recorded per module
   in `meta.module_migrations`. That ledger is the module's version table;
   there is no `alembic_version`.
4. **Constraints and indexes are compared by Postgres.** Autogenerate does not
   see CHECK changes and is unreliable on partial and expression indexes. So
   both sides, the migrated schema and the compiled one, are built on the
   same server and read back from the catalogue
   (`erp_core.schema.snapshot`), and any textual difference counts. `erp db
revision` takes its constraint and index steps from that difference, and
   `erp db check`, a CI step, fails on it. The check also refuses
   what is never generated: functions, triggers, views, sequences, types,
   policies, row-level security, rules and extended statistics, each by
   its full definition. It reads the
   whole database after each module, so a module that changes another module's
   schema, the kernel, `public` or a schema of its own invention is named too.
   Not compared: comments, storage options, owners and grants.
5. **Foreign keys follow the dependency type.** A link to the module itself,
   the kernel or a module in `depends` is a foreign key
   `(tenant_id, <field>)` to `(tenant_id, id)`, with `on_delete: restrict`
   unless the field says `cascade` or `set_null`. A link to a module behind a
   `uses` feature stays a plain `uuid` that the engine validates, because the
   table may not exist. A link to any other module fails `erp build`, `erp
modules check`, `erp db revision` and `erp db check`. A link to a
   child table fails too: the engine reaches child rows only through their
   parent. A link may name a table
   without an entity only from another declared column of the same module. A child table
   references its parent with `ON DELETE CASCADE`
   ([ADR 0004](0004-separate-child-tables.md)); its parent must be in the same
   module. Every foreign key has an index, whatever the field's
   list, filter and search flags say, so those flags never need a migration: a
   declared index or key that starts with the link, or else
   `(tenant_id, <link>, id)`. A
   singleton needs none: it has one row per tenant.
6. **Field indexes stay with the index manager.** The `(tenant_id, <field>,
id)` indexes of list and filter fields and the custom-field indexes
   ([ADR 0006](0006-index-management.md)) are created by the metadata sync and
   the worker and registered in `core.managed_index`. They follow flags that
   need no migration, and the scratch databases, which never run the sync, do
   not have them. The sync creates none where the migrations already have an
   index with the same keys, so the foreign key's index also serves filtering by
   the link and paging. A link has one index, unless a declared index or key
   starts with it (`(warehouse, item)` on the stock ledger): then the sync still
   adds `(tenant_id, <link>, id)` for a list or filter field, because the other
   one cannot page. The same holds
   for the parent link of a tree.
7. **A `ledger` block implies its storage.** The compiler adds the posting
   links to the entry table and generates the balance cache `<table>_balance`
   from the dimensions and amounts (`erp_core.schema.ledgers`), the same
   metadata `erp_core.ledger` posts with. An entity on the cache table only
   shows it: one that names another column or type is refused.
8. **No number is NaN or infinite.** Every `numeric` column gets the check
   `ck_<table>_<column>_finite`. Postgres accepts NaN and the infinities in
   `numeric`, `rate > 0` lets two of them pass, and one of them spoils every
   sum. A rule that each author has to remember had already been missed twice.
9. **The database sets no time.** A `now()` default is refused in declared
   columns; Python sets the value. The standard columns keep theirs until issue
   #363.
10. **The kernel is generated too, from two sources.** Its entities are YAML and
    go through the module compiler. Its other tables (tenants, grants, the
    metadata catalogue, queues, the outbox, the audit log) are SQLAlchemy Core
    tables in `erp_core.kernel.schema`. They are not YAML because they need what
    module metadata deliberately lacks: tables without a tenant, keys of any
    shape, partitioning, identity columns. `erp db revision core` writes
    `db/migrations`, `erp db check` compares all five kernel schemas, and the
    platform ledger, its checksums and one transaction per file stay as they
    were. What a definition cannot express is in files marked `HAND-WRITTEN`:
    extension and id function, partitions, seed rows, privileges. The write
    layer's `Table` objects are derived from the same definitions.
11. **A patch column is compiled like any other.** The columns a module adds to
    another module's table come out of the same compiler, so they get the same
    checks, finite numbers, foreign keys (by the patching module's
    dependencies) and indexes. They stay a step of the patching module's
    migration: `erp db revision` prints the statements, and `erp db check` builds
    the owner's table plus the compiled columns and compares exactly. The
    patched module must be in `depends`, or its table may not exist. The column
    must be nullable or have a default, because the owner inserts rows without
    it. The one thing a migration may add by hand is a non-unique index that
    reads only patch columns, judged by the columns Postgres says it reads; it
    can refuse no row.

## Alternatives considered

- **Alembic's own runner and Python migration files.** Rejected. It needs a
  synchronous driver or an async bridge around the asyncpg connection whose
  transaction also writes the ledger, a second history next to
  `meta.module_migrations`, and Alembic in the API process for runtime installs.
  The checksum would cover Python that calls a library, not the statements
  that ran: an Alembic or SQLAlchemy upgrade could change the DDL of an
  already reviewed file. SQL files keep one runner for old and new
  migrations.
- **Comparing metadata and database inside Alembic only,** with custom
  comparators for CHECK constraints. Rejected: every construct Alembic
  normalises differently from Postgres needs its own comparator, and a missing
  one is a silent gap.
- **Generating the schema at install time, without files.** Rejected: nobody
  would review the DDL, and a rename would drop a column.
- **SQLAlchemy ORM models as the source.** Rejected by the maintainer: the
  metadata would no longer be the single source.

## Consequences

- Changing a field, an option list, a default or a flag that has a column means
  running `erp db revision` in the same change; CI fails otherwise.
- Autogenerate cannot tell a rename from a drop and an add, cannot fill new
  NOT NULL columns and cannot convert data. Existing rows may also break a
  narrower option list or a new unique index, check or foreign key. The
  generated file says so in a `REVIEW` comment, the author finishes those steps
  by hand, and `erp db check` fails until the comment is gone.
- A record that others link to can no longer be deleted: the API answers 409.
  Before, the links were left dangling.
- `erp-cli` depends on Alembic (MIT) and, through it, Mako (MIT). The API and
  the worker import neither. No new database driver: Alembic runs through
  SQLAlchemy's asyncpg dialect.
- Both commands need a server on which the role may create a database.
- Deleting is stricter in every module: a supplier with orders, an account with
  postings or an item with stock entries answers 409. Guards that checked only
  this were removed; those that also cover soft deletes stay.
- The primary key of a table without an entity is `(tenant_id, id)`, which is
  also what a composite foreign key references: one index instead of two.
- **No database function creates tables.** `core.create_entity_table`,
  `apply_entity_standards`, `apply_ledger_standards`, `make_singleton` and the
  tree functions are gone. Tests get the standard table from
  `erp_core.testing.schema.create_entity_table`. The one function left is
  `core.uuid_v7()`, which issue #363 removes with the `now()` defaults.
- The comments on kernel columns moved from the database to the definitions,
  because the drift check does not compare comments.
- An index name must repeat its table's (`ix_<table>_...`): names are unique
  per schema, and a conflict report then says where to look.
