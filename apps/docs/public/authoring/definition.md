---
title: "Module definition reference"
sidebar_position: 3
---

# Module definition reference

Every file a module can ship, the schema that validates it, and the exact
vocabularies the platform enforces. The [authoring guide](index.md) shows
these files assembled; this page is the lookup table.

Schemas live in `schemas/` at the repository root: `module.schema.json`,
`permissions.schema.json`, `record_rules.schema.json`. The rules of entities and
tables are in `erp_core.definitions`. The metadata compiler (`packages/erp-core/src/erp_core/metadata/sync.py`)
is authoritative when this page and the code disagree — file a ticket in
that case.

## Manifest (`module.yaml`)

Validated by `schemas/module.schema.json`. Only `name` and `version` are
required; everything else unlocks a capability:

| Field                      | Type                       | What it does                                                                                                                                                                                                                                                                                                       |
| -------------------------- | -------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `name`                     | string `^[a-z][a-z0-9_]*$` | Module identity: directory, entry point, table schema, URL prefix                                                                                                                                                                                                                                                  |
| `version`                  | string                     | Shipped version; bump on every change (forward-only upgrades)                                                                                                                                                                                                                                                      |
| `title`                    | string                     | Human-readable name shown in the UI                                                                                                                                                                                                                                                                                |
| `license`                  | string                     | SPDX identifier, e.g. `Apache-2.0`                                                                                                                                                                                                                                                                                 |
| `python_package`           | string                     | Import package of the backend (entry-point target)                                                                                                                                                                                                                                                                 |
| `frontend_package`         | string                     | npm package name of the frontend in `frontend/`                                                                                                                                                                                                                                                                    |
| `depends`                  | string[]                   | PEP 440 requirements on other modules, e.g. `crm >=0.3`                                                                                                                                                                                                                                                            |
| `optional_depends`         | string[]                   | Soft dependencies: used when present, not required                                                                                                                                                                                                                                                                 |
| `application` / `category` | string                     | Grouping in module lists                                                                                                                                                                                                                                                                                           |
| `summary` / `description`  | string                     | Short / long description                                                                                                                                                                                                                                                                                           |
| `icon`                     | string                     | Lucide component name for navigation entries                                                                                                                                                                                                                                                                       |
| `author` / `website`       | string                     | Provenance                                                                                                                                                                                                                                                                                                         |
| `auto_install`             | boolean                    | Installed alongside its dependencies automatically                                                                                                                                                                                                                                                                 |
| `demo`                     | boolean                    | Whether `demo/*.yaml` rows load with `--with-sample-data`                                                                                                                                                                                                                                                          |
| `provides`                 | string[]                   | Capabilities this module satisfies                                                                                                                                                                                                                                                                                 |
| `provides.entities`        | string[]                   | The module's entities, with or without the module's name (`Item`, `inventory.Item`). Building and installing stop when one is not defined, so an incomplete package is noticed                                                                                                                                     |
| `provides.features`        | string[]                   | Feature ids offered (`<owner>.<capability>`), one provider each                                                                                                                                                                                                                                                    |
| `uses`                     | object[]                   | Feature dependencies: `{feature, fallback: skip\|log\|error, reason?}`                                                                                                                                                                                                                                             |
| `available_when`           | object[]                   | Gates for provided features: `{config: NAME}` (env var set), `{setting: NAME}` (truthy tenant setting), `{python_import: MODULE}` (real import succeeds; generic reason, the module's probe adds the hint), `{system_library: LIB}` (resolves via the loader)                                                      |
| `system_dependencies`      | object                     | System libraries: `{debian: [...]}` apt packages installed by `erp build` for selected modules only; runtime installs validate and refuse when missing (system libraries need a rebuild)                                                                                                                           |
| `settings`                 | object[]                   | Environment variables the module reads and an operator can set: `{name, description?}`. `erp build` passes them on to the `api`, `worker` and `migrate` containers in the Compose file, for selected modules only; a `description` stands at the top of that file, for what has to be known before the first start |
| `trust`                    | `first_party` \| `remote`  | First-party code vs. remote module                                                                                                                                                                                                                                                                                 |
| `navigation`               | object[]                   | `{section, label, path, icon?}` entries merged into the app nav                                                                                                                                                                                                                                                    |
| `platform`                 | string                     | Platform version range this module supports                                                                                                                                                                                                                                                                        |

## Entities

Written as Python classes in `src/<package>/definitions/`; [Entities and tables in
Python](entities.md) shows how. The tables below use the names in the data (`GET
/api/v1/meta/{entity}` and the modules that still have `metadata/entities/*.yaml`).
In Python an option has the same name; `name`, `type`, `target` and `choices`
become the attribute, its class and its first arguments, and what is under `options` in the data
is a keyword like any other. Unknown keys are refused. The entity key is always
`Module.Entity` (`quality.QualityCheck`).

| Field              | Type     | What it does                                                                                                                                                                                                                                                                                                                              |
| ------------------ | -------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `entity`           | string   | Document type name (PascalCase by convention)                                                                                                                                                                                                                                                                                             |
| `module`           | string   | Owning module (must match the manifest)                                                                                                                                                                                                                                                                                                   |
| `table`            | string   | Physical table as `schema.table` (schema ≈ module name)                                                                                                                                                                                                                                                                                   |
| `label`            | string   | Human-readable label                                                                                                                                                                                                                                                                                                                      |
| `submittable`      | boolean  | Enables draft → submitted lifecycle (`submit`/`cancel`)                                                                                                                                                                                                                                                                                   |
| `singleton`        | boolean  | At most one row; edited via the settings endpoints                                                                                                                                                                                                                                                                                        |
| `people_only`      | boolean  | Closes the type to [service accounts](../administration/service-accounts.md): no scope can open it. Set it on records that configure the system, run with other rights than the caller's, or belong to one person. Settings (`singleton`) are closed without it. Required, `true` or `false`, when only administrators may write the type |
| `attachments`      | boolean  | Show the plain **Attachments** section on the document form (§20); files live in `core.attachment`, never on the document row                                                                                                                                                                                                             |
| `ledger`           | object   | Append-only ledger declaration (see [Ledgers](ledgers.md)): `{dimensions, amounts, allow_negative?}`; the table holds entries, never balances                                                                                                                                                                                             |
| `tree`             | object   | Hierarchical declaration (see [Tree entities](trees.md)): `{parent, max_depth?}`; the table is a guarded tree, queried with `descendant_of` / `ancestor_of`                                                                                                                                                                               |
| `naming`           | object   | `{series, gap_free?}`: series with exactly one `#...#` counter run, optional `.YYYY.` / `.MM.` date tokens, `{field}` interpolation                                                                                                                                                                                                       |
| `title_field`      | string   | Field shown as the document title                                                                                                                                                                                                                                                                                                         |
| `search_fields`    | string[] | Fields the search endpoint matches                                                                                                                                                                                                                                                                                                        |
| `fields`           | object[] | Field definitions (below)                                                                                                                                                                                                                                                                                                                 |
| `checks`           | object[] | `{name, expression}`: conditions over the row's own columns (see [Database schema](#database-schema))                                                                                                                                                                                                                                     |
| `internal_columns` | object[] | Columns no user sees (see [Columns and tables without a field](#columns-and-tables-without-a-field))                                                                                                                                                                                                                                      |
| `indexes`          | object[] | `{name, columns, unique?, where?}`: extra indexes (see [Database schema](#database-schema))                                                                                                                                                                                                                                               |

Field flags:

| Flag                         | Type    | Default    | Meaning                                                                                                     |
| ---------------------------- | ------- | ---------- | ----------------------------------------------------------------------------------------------------------- |
| `name` / `type` / `label`    | string  | —          | Identity, platform type, display label                                                                      |
| `target`                     | string  | —          | For `link`/`table`: the referenced entity                                                                   |
| `options`                    | mapping | —          | `{ choices: [...] }` for `select` / `multi_select`; the [currency of an amount](#the-currency-of-an-amount) |
| `storage`                    | string  | `column`   | `column` storage; anything else is virtual                                                                  |
| `required` / `read_only`     | boolean | `false`    | Validation / editability (`read_only` still reads: below)                                                   |
| `unique`                     | boolean | `false`    | Unique constraint                                                                                           |
| `default`                    | any     | —          | Default value for new documents                                                                             |
| `depends_on`                 | string  | —          | Expression gating field visibility; a form section without a visible field is hidden                        |
| `permlevel`                  | integer | `0`        | Permission level                                                                                            |
| `allow_on_submit`            | boolean | `false`    | Editable after submission                                                                                   |
| `personal_data`              | boolean | `false`    | GDPR personal data: replaced by the compliance anonymization job (§19, issue #71)                           |
| `in_list_view` / `in_filter` | boolean | `false`    | Shown in lists / offered as a filter                                                                        |
| `ignore_user_permissions`    | boolean | `false`    | _(link)_ exempt from User Permission scoping                                                                |
| `on_delete`                  | string  | `restrict` | _(link)_ `restrict`, `cascade` or `set_null` when the linked record is deleted                              |
| `column`                     | mapping | —          | `{default, nullable, type}` where the database column differs from the field                                |
| `line_of`                    | mapping | —          | _(data)_ the id of a line of another document: [below](#line-of-another-document)                           |

`options.help` is a field's help text: plain text shown under the field on the
form and, for a column of a child table's grid, behind the column's heading.

Field types: `data`, `text`, `long_text`, `rich_text`, `int`, `decimal`,
`currency`, `percent`, `quantity`, `check`, `date`, `datetime`, `time`,
`select`, `multi_select`, `link`, `dynamic_link`, `table`, `attachment`,
`image`, `json`, `computed`. `computed` is reserved — nothing reads it
yet; compute derived values in a `before_validate` hook instead.

`read_only` never hides a field from reads (issue #274): a stored
`read_only` field (for example a balance cache such as `inventory.Bin.qty`)
is returned by gets and lists, and accepts `?fields`, filters, sorts and
aggregates exactly like a writable field, subject to the caller's field
permissions. To hide a field from reads, raise its `permlevel` and grant
only the roles that may see it — never use `read_only` for visibility.

### The currency of an amount

An amount says in its `options` which field holds its currency. Reports, charts and
the aggregate endpoint then keep the currencies apart; without it they add up what
they find and say that the currency is not known. It works
for the types `currency` and `decimal`. Forms, lists and the history also show a
`currency` amount with the currency it names; for the company's currency they need a
field `base_currency` on the document:

```python
grand_total = Currency(currency_field="currency_code")  # a field of the same document
base_amount = Currency(company_currency=True)  # always in the company's currency

# In a child entity: a field of the document that holds the row.
amount = Currency(currency_field="parent.currency_code")
```

The field with the currency has the type `data` or `select` and holds an ISO 4217
code. Every document that holds the rows needs a field with the name after
`parent.`. The metadata check refuses a name that does not exist. Give the currency
field the same `permlevel` as the amount: who may not read it can't add the amounts
up.

`attachment` holds many files, `image` holds one picture. Both are
virtual: no column is created and the form reads/writes attachment ids
(a list for `attachment`, one id or null for `image`) while the files
themselves live in `core.attachment` on RustFS/S3 (see the [storage and
security notes](/internal/api/attachments)). Pictures are
verified as real PNG/JPEG/GIF/WebP images at upload — anything else,
including SVG, is refused for `image` fields. A child entity cannot have
either: files belong to a document, not to one of its rows, so loading such
metadata fails.

### Personal data (`personal_data: true`)

Fields that hold personal data — names, emails, phones, addresses where
they are personal — carry `personal_data: true` (default `false`). The
sync persists the flag to `meta.field.personal_data`, the compiler
serves it on the compiled field (`GET /api/v1/meta/{entity}` shows it),
and the optional compliance module's anonymization job replaces exactly
those values with type-aware, non-reversible placeholders, scrubbing
the same values from the audit diffs. Module patches may add or modify
the flag; tenant custom fields may declare it in their payload; tenants
cannot loosen it through `property_override` (it is not an overridable
property). Never flag business keys, amounts, or ledger dimensions —
the anonymization trigger exception only opens `personal_data` columns,
so a flagged ledger amount could never be anonymized without
corrupting the ledger.

Free-text bodies (comments, notes, rendered templates) are not
flagged: anonymization replaces whole field values, it does not redact
inside prose — see [Data exports and
anonymization](../administration/compliance.md) for what the job does
and does not touch.

### Importability

Import (`POST /api/v1/import_export/import/{entity}`, issue #223) accepts any field the write
path accepts, with the file value coerced from text: numbers, `check`,
dates and times parse from their usual written forms, `select` values
must be one of the field's `choices`, `link` values look up the target by
its title field. A field is importable when it is writable —
`read_only` fields and fields above the caller's permission level are
rejected like any other write. `unique` fields are the natural
`key_field` for update-mode imports.

## Views (`metadata/views/*.yaml`)

View types: `form`, `list`, `kanban`, `calendar`, `report`. A view names
its entity (`Module.Entity` or short `Entity` for the owning module) and
carries a `layout` list of elements with stable `id`s — never rename an
element id in place; views are synced authoritatively like entities.

## Permissions (`metadata/permissions.yaml`)

```yaml
permissions:
  - entity: quality.QualityCheck
    role: Quality Manager
    permlevel: 0
    create: true
    read: true
```

Rights vocabulary: `create`, `read`, `write`, `delete`, `submit`,
`cancel`, `amend`, `email`, `export`, `print`,
`share`, `set_user_permissions` (plus `if_owner` to scope row rights to
owned rows). Omitted rights are denied. Grants are
enforced on every generic and module-router request and gate the
per-tenant OpenAPI document.

## Record rules (`metadata/record_rules.yaml`, optional)

Row-level visibility, validated by `schemas/record_rules.schema.json`:

```yaml
record_rules:
  - entity: quality.QualityCheck
    roles: [Quality Inspector]
    apply_to: [read, write]
    filter:
      owner: { me: true }
```

`apply_to` lists `read`, `write` or both (the default); any other right is
refused. Exporting, printing and deleting go by `read`: a hidden record is in
no file either. `filter` is a filters-DSL expression (see the
[API guide](../api/index.md)).

## Workflows (`metadata/workflows/*.yaml`, optional)

An approval flow for one entity, validated by
`schemas/workflow.schema.json` and compiled into the entity metadata.
The example below is the reference purchase-order approval (there is no
purchasing module yet, so run it on a scratch entity in tests):

```yaml
# metadata/workflows/purchase_order_approval.yaml
workflow: PurchaseOrderApproval
entity: purchasing.PurchaseOrder
states:
  - { name: Draft, docstatus: 0, edit_roles: [Purchase User] }
  - { name: Pending Approval, docstatus: 0, edit_roles: [], sla_hours: 4 }
  - { name: Approved, docstatus: 1, style: success }
  - { name: Rejected, docstatus: 0, edit_roles: [Purchase User] }
  - { name: Cancelled, docstatus: 2, style: danger }
transitions:
  - { from: Draft, name: Submit for Approval, to: Pending Approval, roles: [Purchase User] }
  - from: Pending Approval
    name: Approve
    to: Approved
    roles: [Purchase Manager]
    condition: "doc.grand_total <= 100000"
  - from: Pending Approval
    name: Reject
    to: Rejected
    roles: [Purchase Manager, Director]
    require_comment: true
  - { from: Approved, name: Cancel, to: Cancelled, roles: [Purchase Manager] }
```

Rules: state names are unique and every state is reachable from the
first (new documents start there, as drafts); transitions name a known
`from`/`to` pair, list non-empty `roles`, and may only move docstatus
forward the way submit/cancel do (draft to draft, draft to submitted,
submitted to cancelled). `submit`, `cancel` and `amend` are not allowed as
transition names, because they are the document actions. Conditions use the safe expression language
over `doc`, `user` and `today`. Steps run through
`POST /api/v1/resource/{entity}/{id}/actions/{name}`: the caller needs
the `write` grant plus a listed role, and docstatus moves run the normal
submit/cancel hooks and emit `workflow.{state}` and
`workflow.transition` events. `workflow_state` never writes through
create, PATCH or import — only transitions move it — and per-state edit
rights apply on the write path, not only in the UI.

While an entity has a workflow, its transitions are the only way to submit
it. They are the only way to cancel it too if the workflow has a cancelled
state; without one, the plain Cancel stays with the `cancel` right. An
amended document starts in the first state. Give the workflow a submitted
state, or its documents can never be submitted.

## Database schema

The definitions are the only place a module describes its tables. `erp db
revision` turns it into migrations ([below](#migrations-migrationssql)).

Every table gets the platform columns (`id`, `tenant_id`, `name`, `docstatus`,
`version`, `custom`, timestamps, ...), a unique `(tenant_id, id)` key and the
default indexes; a child table (`is_child: true`) adds its parent linkage and
is deleted with its parent. A field becomes:

| In the definition                                      | In the database                                                               |
| ------------------------------------------------------ | ----------------------------------------------------------------------------- |
| `data`, `text`, `long_text`, `rich_text`, `select`     | `text`                                                                        |
| `multi_select`                                         | `text[]`                                                                      |
| `int`                                                  | `bigint`                                                                      |
| `decimal`, `currency`, `percent`, `quantity`           | `numeric`                                                                     |
| `check`                                                | `boolean not null`, `false` unless `default` says otherwise                   |
| `date`, `datetime`, `time`                             | `date`, `timestamptz`, `time`                                                 |
| `link`, `dynamic_link`                                 | `uuid`                                                                        |
| `json`                                                 | `jsonb`                                                                       |
| `table`, `attachment`, `image`, `computed`             | no column                                                                     |
| `required: true`                                       | `NOT NULL`                                                                    |
| `default` (not for dates, times and links)             | `DEFAULT ... NOT NULL`                                                        |
| `options.choices`                                      | a `CHECK`                                                                     |
| `decimal`, `currency`, `percent`, `quantity`           | also a `CHECK` that refuses NaN and Infinity                                  |
| `unique: true`                                         | a unique index per tenant that ignores deleted rows                           |
| `link` to this module, the kernel, or one in `depends` | a foreign key that includes the tenant, with an index `(tenant_id, link, id)` |
| `link` to a module behind a `uses` feature             | no foreign key: the module may be absent, so only the engine checks the link  |

A link to any other module fails the build, and so does a link to a child table:
store the row's id in a `data` field with `column=Stored(type="uuid")` instead, and
say with `line_of` which document it comes from. `on_delete` says what deleting
the linked record does: `restrict` (default: refused with a 409), `cascade` or
`set_null`.

A `data` field with a uuid column takes an id with capitals, braces, spaces
around it or without dashes, and stores and returns one form. As with a link,
`null` empties the field, and anything else is refused at the field, also a
blank text. Lists filter the
field like a link: the quick filter starts once the whole id is typed. Compare such ids as `uuid`, never as text.

### Line of another document

An invoice line bills a line of an order; a receipt line receives one. Give the
field that holds the line's id a `line_of`:

```python
# A child entity, the rows of a delivery note. Its document has the field
# `sales_order`, which names the order; the line is one of that order.
sales_order_line = Data(
    column=Stored(type="uuid"),
    line_of=LineOf(document="sales_order", entity="sales.SalesOrderLine"),
)
```

Every save checks it, drafts included and on every route (API, import, MCP,
mapped documents):

- The line must belong to the document that `document` names. While that field
  is empty, any line the user may read is accepted.
- The user must be able to read the line, which means the document it belongs to.
- An update checks what it links anew. A line that the row already names stays,
  also for a user who may not read it. When the update names another document,
  all rows are checked, also those that were not sent.

Every line that fails gets the same answer (`not_a_linked_line`, at the field of
the row), so nobody learns whether a document exists that they may not see. The
same goes for lines of a module that is not installed, so `entity` may name a
module behind a `uses` feature.

The check does not lock anything. A hook that counts what is billed or received
still locks the lines first (see
[Invoicing](./invoicing.md)).

Where the column should differ from what the form shows, a field takes a
`column` block; rules over several fields and extra indexes go on the entity:

```yaml
fields:
  - name: customer
    type: link
    target: crm.Customer # crm is in `depends`
    required: true
    on_delete: restrict
  - name: grand_total
    type: currency
    read_only: true
    column: { default: 0 } # NOT NULL DEFAULT 0, not a form default
  - name: tax_status
    type: select
    options: { choices: [Business, Consumer] }
    default: Business
    column: { default: null } # the form suggests it, the column may stay empty

  - name: source_id
    type: data
    column: { type: uuid } # holds the id of a record that `link` cannot name

checks:
  - name: ck_order_due_date
    expression: due_date IS NULL OR due_date >= order_date

indexes:
  - name: ix_order_order_date # tenant_id always comes first, do not list it
    columns: [{ column: order_date, descending: true }]
  - name: uq_order_reference
    columns: [{ expression: lower(reference) }]
    unique: true
    where: reference IS NOT NULL AND deleted_at IS NULL
```

Names are `ck_<table>_<what>`, `ix_<table>_<what>` and `uq_<table>_<what>`, with at
most 63 characters.
Expressions may use the entity's own columns and Postgres's built-in
functions. Write SQL keywords in upper case (`IS NOT NULL`, `AND`): the text is
copied into the migration, which the SQL linter checks. Options, defaults and expressions may not contain tabs, line breaks
or other control characters inside a text. A `table` field needs a child entity
of the same module. The single-field indexes behind lists and filters are not listed
here: the platform creates them for `in_list_view`, `in_filter` and
`search_fields`. A link with a foreign key needs none of its own either way: the
index of the foreign key serves the filter too.

A list shows the documents changed last first. If a filter finds only documents
that nobody has touched for years, such a list has to read past all newer ones.
The platform prevents that for a choice field called `status` with `in_filter`,
and for the owner if a role has a right to its own documents only (`if_owner`).
For another field that people often filter by, declare the index yourself. The
order of its columns matters:

```yaml
indexes:
  - name: ix_order_stage_newest
    columns: [stage, { column: modified_at, descending: true }, id]
```

It makes each save write a little more, so add it only for fields whose rare
values are often old.

A column that must be set but is not `required` in the form says
`column=Stored(nullable=False)`. A time the server sets, such as `imported_at`,
takes no database default: set it in Python (`NOW`, or a before-write hook for a `read_only` field).

### Columns and tables without a field

Make a column a field whenever a user may see it; one that only the server
fills is a `read_only` field. What no user may see is declared for the
database alone, in one of two places.

**A column of an entity's table** is a `column` in its class (`internal_columns`
in the data). The engine never shows, filters, exports or writes it; the module's
own code does:

```python
format_id = column.Link("printing.PrintFormat", required=True)
shown_fields = column.Json(default=[])
requested_by = column.Uuid()
```

The change history records internal columns like any other column of the row,
and keeps them for ever. A copy of a document's values does not belong there:
put it in a table of its own that is not audited, and delete it when the work is
done (`printing.print_input` is an example).

**A table that is no entity** (a job record, a log, a secret) gets a class of
its own, a [`Table`](entities.md#columns-no-user-sees), in the same folder. Its
options:

| Key                 | What it does                                                                                                 |
| ------------------- | ------------------------------------------------------------------------------------------------------------ |
| `table`             | `schema.table`; the schema is the module                                                                     |
| `description`       | What it holds and why it is not an entity                                                                    |
| `columns`           | The columns, as under `internal_columns`                                                                     |
| `primary_key`       | Key columns after `tenant_id`; without it the table gets a generated `id`                                    |
| `document`          | `true` gives the standard columns, keys and indexes of an entity table (`name`, `docstatus`, `version`, ...) |
| `checks`, `indexes` | As on an entity                                                                                              |

A column takes `required`, `default` and `description`; a select also its choices,
and a link its target and `on_delete`. `default` is the database's default, and
makes the column `NOT NULL`. Besides the field types with a column there are
`uuid` (an id without a foreign key), `uuid_list` and `binary`. Say in a comment
why such an id is no `link`; the id of a user needs none, because no link can
name a user. `date`, `datetime`, `time`, `link` and `uuid` columns take no
`default`: set them in Python. A key that means nothing for the type is refused:
`target` and `on_delete` belong to `link`, `options` to selects, and a `select`
needs `options.choices`. A `link` may name an entity, or a table the same module declares
(`target: notifications.notification`). A plain table has `tenant_id` and its key,
nothing else: its key is `(tenant_id, id)`, or `(tenant_id, <primary_key>)`.

## Migrations (`migrations/*.sql`)

Forward-only, numbered (`0001_init.sql`, `0002_*.sql`, …) and generated from
the metadata:

```bash
uv run erp db revision quality                        # the first one: 0001_init.sql
uv run erp db revision quality -m add_inspector       # after a change: 0002_add_inspector.sql
uv run erp db revision quality -m fill_scores --empty # an empty file for a data migration
uv run erp db check quality                           # fails when metadata and migrations differ
```

The commands compare the two on a temporary database on the server
`DATABASE_URL` names. Review the file before you commit it: the generator
cannot tell a renamed field from a dropped and an added one, nor fill a new
required column, and marks such steps with a `REVIEW` comment. Finish them by hand, remove the comment and run `erp db check` again. Migrations hold plain DDL and data
statements: tables, constraints and indexes, no functions or triggers. A module
without tables has no `migrations/` directory.

Do not drop or rename a table that another module links to in one step: on a new
installation your migrations run before the other module's, whose first one
still names the old table. Add the new table, let the other module move its link
in a release that depends on yours, and drop the old one after that. `erp db
check` fails when the order is wrong.

The platform verifies every migration's checksum before applying any of them
and records each application in the module-migration ledger. Expand/contract
discipline: add the new shape first, migrate data, remove the old shape in a
later migration.

### Columns on another module's table

A module's migrations may change its own schema only. The one exception is a
column that a [patch](entities.md#fields-for-another-modules-entity) adds to another
module's table:

```python
# modules/loyalty/src/erp_loyalty/definitions/customer.py
class LoyalCustomer(EntityPatch):
    target = "crm.Customer"

    loyalty_points = Decimal()
```

You write that step, but you need not work it out: while the column is missing,
`erp db revision` and `erp db check` print the statements. Put them in a file from
`erp db revision <module> -m <what> --empty`.

```text
module loyalty: its patch declares crm.customer.loyalty_points, but no migration adds it. Put this in a new file from `erp db revision loyalty -m <what> --empty`:
  ALTER TABLE crm.customer ADD COLUMN loyalty_points NUMERIC;
  ALTER TABLE crm.customer ADD CONSTRAINT ck_customer_loyalty_points_finite CHECK (loyalty_points > '-Infinity' AND loyalty_points < 'Infinity');
```

A patch column follows the rules of a field, and four more. `erp modules check`,
`erp build` and `erp modules install` refuse a module that breaks one:

- The patched module must be in `depends`. If it is only used, its table may not
  exist.
- The column must be nullable or have a default, because the other module inserts
  rows without it. For a field the form requires, say
  `column=Stored(nullable=True)`.
- Only one module can add a column of that name to the table.
- `erp db check` compares the column with the patch: type, `NOT NULL`, default,
  options, foreign key and unique index. The only thing you may add yourself is an
  index that is not unique and reads your patch columns only.

### Reading the result of `erp db check`

Each line is one difference. `-` is what the migrations made, `+` what the metadata
asks for; a changed column shows both:

```text
module quality: migrations ('-') and metadata ('+') disagree:
  - column inspection.score: bigint
  + column inspection.score: numeric
  run `erp db revision quality -m <what_changed>`
```

| You see                                        | It means                                                                                                 |
| ---------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| `migrations ('-') and metadata ('+') disagree` | A definition changed without a migration, or a migration did more than the definition says               |
| `its migrations change what belongs to others` | A migration touched another module, the kernel or `public`, or a patch column is not what the patch says |
| `- object ...`                                 | A function, trigger, view or type: take it out of the migration, it is never generated                   |
| `do what its REVIEW comment says`              | A generated step needs a decision; make it, then delete the comment                                      |
| `module core: ...`                             | The platform itself; not your module                                                                     |

## Demo data (`demo/*.yaml`, optional)

Sample rows loaded once per tenant when installing with
`erp tenant create --with-sample-data` (see the CRM module's
`demo/customers.yaml` for the format). A link names its record by title
(`supplier: Acme Steel Supply`). The record must be loaded before: files load in
name order (`01_suppliers.yaml`, `02_orders.yaml`), modules in dependency order.
Child rows cannot be given.

## Backend package (`backend/`)

An installable Python package with an `erp.modules` entry point whose
name equals the module name:

```toml
[project.entry-points."erp.modules"]
quality = "erp_quality:module"
```

The target is a `Module` instance: a `name` attribute and a
`register(ctx)` method receiving a `RegistrationContext` with `controllers`,
`hooks`, `routers`, `services` and `jobs` facades. The platform discovers
backends through entry points only — it never imports module packages by
path. Backend tests live in the module's own `tests/` directory and run
with the same pytest setup as the platform suites.
