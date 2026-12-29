---
title: "The module SDK (backend API)"
sidebar_position: 3
---

# The module SDK (backend API)

A module backend talks to the engine through one stable API: the **module
SDK**, `erp_core.sdk`. It covers everything a module needs from the engine
that the public kernel modules (`erp_core.errors`, `erp_core.permissions`,
`erp_core.data`, `erp_core.hooks`, ...) do not already provide: reading and
writing documents through the single write path, the engine handle, the
registries, field validation, errors, the SQL building blocks for custom
aggregates and the HTTP helpers for module routes. The frontend has the same
boundary: module frontends import only `@justerp/engine` and `@justerp/ui`.

## The rules

- **Never import the API app.** Nothing under `modules/` (sources or tests)
  imports `erp_api`. The API app implements the SDK; its internals change
  with every engine refactor.
- **Never import a private kernel name.** `from erp_core.x import _name`
  and `erp_core.x._module` are internal, even when Python lets you.
- **Definitions import only `erp_core.definitions`** (since SDK 1.25.0):
  [Entities and tables in Python](entities.md).
- **Test helpers stay in tests.** `erp_core.testing` (the in-memory double,
  `create_app`) is for `modules/<name>/tests` only, never module sources.
- **Never reach into another module.** A module's sources never import
  another module's package and never query another module's tables
  (schema `<module>`). They use the service or feature that module
  provides, or the document operations below with the caller's
  permissions. See [Data from other modules](#data-from-other-modules).
- **Write through the write layer.** Every `INSERT`, `UPDATE` and
  `DELETE` goes through the SDK's table writes, never hand-written SQL, so
  write hooks see it. See [Writing data](#writing-data).
- **Never provide the backend.** The `erp.sdk` entry-point group belongs
  to the engine (`erp-api`). A module that declares it is refused at
  install and build time, and the API and the worker refuse to start when
  any other distribution declares it.
- **Pin the SDK version.** `erp_core.sdk.SDK_VERSION` follows semantic
  versioning: a minor release only adds names, a breaking change is a new
  major version with a migration note. A module in its own repository can
  rely on everything listed on this page.

CI enforces the import rules: `tools/ci/check_module_imports.py` scans
every Python file under `modules/` and fails the build on an `erp_api`
import (also through `importlib.import_module`, `__import__`,
`pytest.importorskip` and `pkgutil.resolve_name`), a private `erp_core`
name (imported, or as an attribute such as `sdk.backend._x`), or
`erp_core.testing` in module sources, and on an import of another module's
package in module sources (module tests may compose modules).
`tools/ci/check_module_sql.py` fails it on SQL in `modules/<a>/src` that
names a table of another module `<b>`, including a `<b>.<table>` constant
spliced into an f-string. `tools/ci/check_component_tables.py` fails it
on a table module code may not reach: module code runs in engine
transactions (a module's `cli.py` is CLI code), so it may use module schemas and the kernel tables the
engine's declaration lists, but never the index registry, the migration
ledgers, the queue archives or the sign-in service's data (its own
identity database: modules read members' addresses through
`sdk.member_emails` and never import `erp_core.identity`, which also ends
sessions)
(the declaration is `erp_core.data.components`; the same rule is checked
at run time). These are lints for honest code, not a sandbox: in-process
modules are trusted code. Run them locally with:

```bash
uv run python tools/ci/check_module_imports.py
uv run python tools/ci/check_module_sql.py
uv run python tools/ci/check_component_tables.py
```

## Data from other modules

A module's tables are its private layout. Another module that needs the
data asks the owner, in one of two ways:

- **Through a service the owner provides.** The owner declares the id in
  `provides.features`, offers it with `ctx.features.provide(id)` and
  registers an implementation under the same id with
  `ctx.services.provide(id, impl)`. A caller checks the feature first when
  the owner is optional (`uses`), then takes the service from the registry:

  ```python
  if await ctx.features.available("masterdata.currency"):
      currencies = ctx.services.optional("masterdata.currency")
      rules = await currencies.active_currencies(conn, tenant_id=tid, codes=codes)
  ```

  Take the registry from the caller's context (`ctx.services` in a hook,
  `engine.services` in a route). `on_install`/`on_upgrade` hooks have no
  registry in their context; they read the process registry the API, the
  worker and the CLI build before running them
  (`erp_core.services.get_service_registry()`).

  For a hard dependency (`depends`) the caller may skip the feature check;
  a missing provider is then a wiring bug and raises `IntegrationError`.
  A single function can also be the feature's callable, run with
  `ctx.features.call(id, ...)` (compliance runs `config.export` this way).

- **Through the document operations** (`read_document`, `list_documents`)
  with the caller's engine handle, so the owning entity's record rules and
  field permissions apply.

Pick by who sees the result. Data that reaches a user (a screen, an API
response, an export) goes through the document operations. A service is
for **internal** reads that never reach a user as records: validating a
posting account, rounding money, locking and summing source lines, a
display label copied into a document the caller is already allowed to
write. Each service documents which kind it is. Batch: a service takes
many ids and answers in one query, so a caller with fifty invoice lines
makes one call, not fifty.

The services first-party modules provide for each other:

| Service                            | Owner          | Answers                                                                                        | Callers                                |
| ---------------------------------- | -------------- | ---------------------------------------------------------------------------------------------- | -------------------------------------- |
| `masterdata.currency`              | masterdata     | rounding rules of active currency codes, quotes by code, conversion                            | invoicing, sales, purchasing           |
| `masterdata.uom`                   | masterdata     | which unit symbols are active, conversion                                                      | inventory                              |
| `accounting.accounts`              | accounting     | live accounts by id, the first leaf for a role, a voucher's party leg                          | invoicing, payments                    |
| `accounting.posting`               | accounting     | balanced voucher posting, balances, statements                                                 | invoicing, payments                    |
| `inventory.items`                  | inventory      | live items by id (name, UOM)                                                                   | purchasing, invoicing                  |
| `inventory.stock`                  | inventory      | stock balances, a stock entry's state                                                          | sales                                  |
| `crm.customers`                    | crm            | customer display names                                                                         | sales                                  |
| `sales.invoice_sources`            | sales          | orders and delivery notes as invoice sources: headers, lines, row locks, links, customer names | invoicing                              |
| `purchasing.invoice_sources`       | purchasing     | orders and receipts as invoice sources, supplier names                                         | invoicing                              |
| `printing.formats`                 | printing       | seed a module's default print formats                                                          | sales, purchasing, invoicing, payments |
| `config.export` (feature callable) | config_as_code | the tenant's configuration export                                                              | compliance                             |

All of them are internal services; none returns records to a user.

## The engine handle

Every document operation takes an `EngineHandle`: the request transaction,
the frozen registries and the acting user. A module route builds it from the
request context, the transaction and the registries dependency
(`RegistriesContext`), then calls the SDK. A complete router module:

```python
from typing import Annotated, Any
from uuid import UUID

from erp_core.deps import RequestContext, TransactionContext
from erp_core.permissions import require_permission
from erp_core.sdk import EngineHandle, EngineRegistries, get_engine_registries, read_document
from fastapi import APIRouter, Depends

QUALITY_CHECK = "quality.QualityCheck"

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]
router = APIRouter()


def _engine(
    ctx: RequestContext, tx: TransactionContext, registries: EngineRegistries
) -> EngineHandle:
    """The engine handle for one module request: tenant, user and roles from the session."""
    return EngineHandle(
        tx=tx,
        registries=registries,
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        roles=tuple(ctx.roles),
    )


@router.get("/checks/{check_id}", operation_id="quality_check_read")
async def read_check(
    check_id: UUID,
    ctx: Annotated[RequestContext, Depends(require_permission(QUALITY_CHECK, "read"))],
    tx: TransactionContext,
    registries: RegistriesContext,
) -> dict[str, Any]:
    """One quality check, read through the single read path (404 when hidden)."""
    return await read_document(_engine(ctx, tx, registries), QUALITY_CHECK, check_id)
```

The transaction commits when your endpoint returns, before the response
starts: if the commit fails, the client gets an error and never a success.

- Take the transaction only as `TransactionContext`. A plain
  `Depends(get_request_transaction)` opens a second transaction, which
  commits after the response.
- Declare your own `yield` dependencies with
  `Depends(..., scope="function")`, so they finish before the response too.
- Read everything the response needs before you return. A
  `StreamingResponse` body and a FastAPI background task run after the
  transaction has closed, so they cannot use `tx`. Enqueue a job instead of
  a background task.
- When you expect a statement to fail and want to carry on, run it in a
  savepoint: `async with tx.connection.transaction():` inside the `try`.
  Without one the error aborts the whole transaction, and the request
  answers 500 even if you caught it. The same applies to jobs.
- Callbacks registered with `tx.on_commit(...)` run after the commit and
  before the response. An error in one is logged and does not fail the
  request. Keep them short and use a job for anything longer.

`engine.tx.connection` is the tenant-scoped connection
([tenant scoping](./index.md#tenant-scoping-required)), `engine.features`
the [feature view](./features.md) and `engine.services` the service
registry. Worker jobs build the same handle from the job's transaction and
`await build_engine_registries()`.

## Surface

### Documents (`erp_core.sdk`)

Every operation runs as the handle's user in the handle's tenant, through
the same path as the generic resource API: role grants, record rules,
field permissions, hooks and controllers, validation, naming, the audit
trail and the outbox all apply. Documents are JSON-ready dicts (UUIDs,
decimals and dates as strings).

| Function                                                                                             | What it does                                                                                                                                                                                                                                                                         |
| ---------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `read_document(engine, entity, id, *, fields=None)`                                                  | One visible document; `NotFound` when absent, another tenant's or hidden by a record rule                                                                                                                                                                                            |
| `read_documents(engine, entity, ids, *, max_rows=None)`                                              | The same for many: `async for page in read_documents(...)` gives lists of documents in the order of `ids`, each list with a few queries, up to 200 documents and about 20,000 table rows. The first one that cannot be read raises its error; no ids give no page (since SDK 1.21.0) |
| `list_documents(engine, entity, *, filters=None, fields=None, order_by=None, limit=20, cursor=None)` | One keyset page `{"items": [...], "next_cursor": ...}`; `filters` is the JSON filter DSL                                                                                                                                                                                             |
| `create_document(engine, entity, values)`                                                            | Create through the full write lifecycle; returns the stored document                                                                                                                                                                                                                 |
| `lock_new_documents(engine, entity, documents)`                                                      | Before several creates in one request: take all their locks at once (since SDK 1.15.0)                                                                                                                                                                                               |
| `patch_document(engine, entity, id, body)`                                                           | Update; `body["version"]` is the optimistic lock (`ConflictError` when stale)                                                                                                                                                                                                        |
| `submit_document(engine, entity, id, body)` / `cancel_document(...)`                                 | Lifecycle transitions; `body` carries `version`                                                                                                                                                                                                                                      |
| `delete_document(engine, entity, id, body)`                                                          | Delete a draft for good (`None`), or hide a cancelled document; `body` carries `version` (since SDK 1.31.0)                                                                                                                                                                          |

#### Documents under an approval workflow

While an entity has an approval workflow, `submit_document` raises a
`ValidationError` that names the caller's workflow actions, and so does
`cancel_document` if the workflow has a cancelled state. Let that refusal
through when a person asked for the action.

If your module posts a document it derived from one that is already approved,
say so with a literal reason (since SDK 1.6.0):

```python
await sdk.submit_document(
    engine,
    "inventory.StockEntry",
    entry_id,
    {"version": version},
    skip_workflow="stock entry posted by a submitted purchase receipt",
)
```

The document takes the workflow's first submitted (or cancelled) state, and
the audit trail records the reason under the action `workflow_skip`. The
caller still needs the `submit` or `cancel` right. Without a workflow the
option does nothing.

A blank reason is refused, but the engine cannot tell where a reason comes
from. Keeping user input out is up to your module: write the option and its
reason out in the call, and never spread a request into the arguments of
these two functions. JustERP's own CI checks this for the modules in its
repository, not for yours.

### Permissions and validation (`erp_core.sdk`)

| Function                                                                   | What it does                                                                                                                                                          |
| -------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ensure_document_right(engine, entity, right, document)`                   | `PermissionDenied` unless a role that lets the caller see this stored document grants `right` (owner-only grants for own documents), or a share of it carries `right` |
| `validate_document(engine, entity, values)`                                | Create-time validation without writing (types, links, `before_validate`/`validate` hooks)                                                                             |
| `permission_bundle(engine, entity)`                                        | The caller's effective grants, for `erp_core.permissions.can` / `writable_fields`                                                                                     |
| `ensure_any_grant(bundle, *, engine, entity_key, right, document_id=None)` | Raise unless some role grants `right` (`NotFound` for a hidden document)                                                                                              |
| `field_levels(compiled)`                                                   | `(field, permlevel)` pairs for the field-permission helpers                                                                                                           |
| `reject_singleton_resource(engine, entity)`                                | Refuse generic access to a singleton (settings) entity                                                                                                                |

### Registries and errors (`erp_core.sdk`)

`EngineRegistries`, `get_engine_registries` (a FastAPI dependency),
`build_engine_registries`, `HookRegistry`, `HookContext`, `ServiceRegistry`,
`FeaturesView`, `EngineTransaction`, `TenantConnection`, and `errors`
(`erp_core.errors`: raise `ValidationError`, `NotFound`, `ConflictError`,
`PermissionDenied`; the API maps each to its problem response).

`HookContext` declares `provided_fields`, `amended_from`, `features` and
`services` since SDK 1.7.0, and `new_rows` since 1.11.0; see
[Lifecycle hooks](../extensions/lifecycle-hooks.md#defaults-for-new-documents).
Since SDK 1.13.0 it also declares `emptied_fields`; see
[Emptied or not sent](../extensions/lifecycle-hooks.md#emptied-or-not-sent).
SDK 1.15.0 adds the event `lock_sources` and `lock_new_documents`; see
[Locks before a new document](../extensions/lifecycle-hooks.md#locks-before-a-new-document).

### SQL building blocks (`erp_core.sdk.query`)

For aggregates, dashboards and report builders that compose their own
`SELECT` on `tx.connection`. They keep such a query inside the engine's
rules: identifiers come only from compiled metadata, values are bound, and
record rules and field permissions apply. For a child type the clause asks
the parent documents, so always append it: a query without it needs an
entry with a reason in `tools/ci/row_access_allowlist.toml`.

| Function                                                                                                                 | What it does                                                                                                                                                                                                                           |
| ------------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `read_spec(tx, tenant_id, entity, *, alias=None)`                                                                        | Compiled spec (`entity`, `spec`, `schema`, `table`, `alias`) plus the `SELECT` list                                                                                                                                                    |
| `record_clause(engine, bundle, spec, entity, right, *, offset, ...)`                                                     | Record-rule `WHERE` fragment and values (`None` when unrestricted)                                                                                                                                                                     |
| `sees_every_row(engine, entity)`                                                                                         | Whether no rule hides a document from the caller, for SQL that cannot carry the clause (since SDK 1.8.0)                                                                                                                               |
| `compile_list_filter(engine, *, bundle, grants, filters)`                                                                | The filter DSL compiled to SQL                                                                                                                                                                                                         |
| `resolve_sort(engine, *, bundle, grants, order_by)`                                                                      | `order_by` resolved to a sort plan; append its `order_sql` after `ORDER BY` as it is (since SDK 1.10.0)                                                                                                                                |
| `page_sql(*, columns, source, name, where, reached, parts, order_sql, limit)`                                            | The first rows of a list as one statement (since SDK 1.28.0). `parts` are the sort plan's `parts()`. `reached` says who may see what: `Reached(clause)` with the clause of `record_clause`, or `Reached(EVERYTHING)` if that is `None` |
| `resolve_link_column(engine, *, bundle, grants, name)`                                                                   | The value of `link.field` as a column; `NULL` where the linked document is hidden (since SDK 1.12.0)                                                                                                                                   |
| `amount_currency(engine, *, bundle, grants, name)`                                                                       | In which currency the amounts of a field are, as SQL to group by; `None` when it holds none (since SDK 1.20.0)                                                                                                                         |
| `places_sql(lines, *, by_date, measure, split)`                                                                          | Ranks groups that have one line per currency, so that a limit counts groups (since SDK 1.20.0)                                                                                                                                         |
| `filter_fields(spec, *, table_alias=None)`                                                                               | Filterable fields for `erp_core.filters.compile_filter`                                                                                                                                                                                |
| `readable_names(...)` / `strip_unreadable(document, *, readable)`                                                        | Field-permission projection                                                                                                                                                                                                            |
| `readable_standard_fields()`                                                                                             | Standard columns every document carries (`id`, `name`, `version`, ...)                                                                                                                                                                 |
| `split_table`, `qualified`, `check_identifier`, `offset_placeholders`, `row_to_document`                                 | Identifier and placeholder helpers                                                                                                                                                                                                     |
| `aggregate_sql`, `date_groups`, `link_labels`, `resolve_group_field`, `resolve_measure_field`, `text_label`, `OTHER_KEY` | Grouped-aggregate helpers (the reporting module's builder)                                                                                                                                                                             |

`qualified(spec)` gives what comes after `FROM`. For an entity that a company
[made in the app](../api/own-entities.md) this is a query in brackets instead of a
table name (since SDK 1.28.0). So name columns alone or by an alias you put behind
it, never by the table.

A query that renames the entity's table (`FROM … AS "o"`) passes that name
once, as `read_spec(..., alias="o")` (since SDK 1.12.0). Filters, sorts and
link columns made for that spec then use it. `record_clause` takes no read
spec: give it `table_alias=bundle.alias`.

Amounts in two currencies have no sum, no order and no average. A query that
reduces an amount asks `amount_currency` first. With `kind == "field"` it groups by
`sql` (its `$n` start at 1: shift them with `offset_placeholders`, and append
`params`). `company` amounts are all in the company's currency; for `unknown` ones
say that the currency is not known. It answers 400 when the caller may not read the
currency.

### HTTP helpers (`erp_core.sdk.http`)

`json_body(request)` (the body as a JSON object, a 400 otherwise),
`problem_response(status, type, title, ...)` (an RFC 9457 problem body like
the engine's own), `require_rate_limit` (the per-user rate limit, as
`APIRouter(dependencies=[Depends(require_rate_limit)])`) and, since SDK 1.14.0,
`field_labels(request, engine, entity)` (the field labels by name as the
caller's screens show them: their language, the tenant's own names).

A route that creates something should bear being called twice, because an
answer can get lost on the way. Since SDK 1.18.0 `repeat_safe` makes it accept
an `Idempotency-Key`, by the [rules of the generic
API](../api/conventions.md#idempotency):

```python
@router.post("/orders/{order_id}/make-invoice", status_code=201)
@repeat_safe({"invoice": SALES_INVOICE, "order": SALES_ORDER})
async def make_invoice(
    order_id: UUID, body: MakeInvoice, tx: TransactionContext
) -> MadeInvoice: ...
```

The argument names the entity of every record in the answer, by its name there
(or only the entity, if the answer is itself a record). `"{kind}"` stands for the
entity in the path parameter `kind`. A repeated request checks them as a read
does: the caller may have lost a right since. An answer with a record that is not
named is an error. The names also let an anonymization find the answer and empty
it; a repeated request is then a `410` that names the records. Name the record
that the route makes first: the web app opens it.
`erp_core.testing.check_repeated_post` tests all of this.

The route must do its writes in the request's transaction. Its answer is what
the return type says, or a `JSONResponse`. On the web side call it with
`postOnce(path, content)` from `@justerp/engine`: it keeps the key until there
is an answer, also when the dialog was closed in between, and says so when an
earlier attempt had gone through. It works for creating a record
(`/api/v1/resource/...`) as well.

`row_to_document(row, spec)` needs the spec since SDK 1.16.0: a stored custom
value that does not fit its field's type is `None`. A deleted custom field
leaves its values in the `custom` column. A module that works on stored rows asks
`await sdk.live_custom_fields(connection, tenant_id=..., entity_key=...)`
(since SDK 1.16.0), which returns the custom fields there are, each with the time
the tenant added it (`None` for a module's own). A value under another name
belongs to a deleted field, and so does one in the history from before that time.

`await sdk.lock_records(connection, tenant_id=..., records={"crm.Customer": ids})`
(since SDK 1.16.0) holds records until your transaction ends. Call it before you
read values that you write back later, or you overwrite what somebody saves in
between. It locks documents before child rows, as a save does, so the two do not
wait for each other. Lock everything with one call.

`await sdk.documents_of(connection, tenant_id=..., records={"sales.SalesOrderItem": ids})`
(since SDK 1.22.0) returns the documents of child rows, by entity; documents among
`records` stay in. If you change child rows directly, raise the `version` of their
documents too. A form that was opened before saves all its rows, and only the
version stops it from putting the old values back.

### Copies of records (since SDK 1.27.0)

Events, webhook deliveries, notifications and the answers of repeatable requests hold
copies of records. A copy must go when its record is anonymized.

**If your module keeps copies** in a table that is no entity, give the table the
columns `records = column.MultiSelect(default=[])` and `emptied_at = column.DateTime()`.
Say next to its write declaration what stands in place of a copy that is gone:

```python
from erp_core import sdk

NOTICE = sdk.Table("shipping.notice", columns=("id", "text", "records", "emptied_at"))
sdk.keeps_copies(NOTICE, instead={"text": ""})
```

Name the records whenever you write a row: `records=[sdk.record_name("crm.Lead", lead_id)]`.
`sdk.ANY_RECORD` stands for a text that may quote anybody, and an empty list for one that
quotes nobody. An anonymization then empties the copies, and the row stays with
`emptied_at`. Look at `emptied_at` before you use a copy: do not send an empty message.

Events name their document by themselves. An event without a document counts as one that
may quote anybody; pass `records=` to `tx.emit` when you know better, and
`records=()` when the payload holds only ids. In a handler, `event.emptied` says that the
payload is gone. A handler that runs while its record is anonymized is undone and runs
again, so it must not send anything out of the transaction that it cannot repeat.

**If your module erases personal data** from records, call
`await sdk.forget_copies(connection, tenant_id=..., records={"crm.Customer": ids})` in the
same transaction, after your last change to a record. It empties every copy of these
records, those of other modules too.

### Files of records (`erp_core.sdk.files`, since SDK 1.14.0)

For a module that writes records into a file somebody downloads later:

| Function                                                            | What it does                                                                                                                                  |
| ------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| `export_scope(engine, entity)`                                      | `all` or `own`: which of the records they read the caller may export; 403 for none. Child types take it from their documents                  |
| `read_at_once(engine, entity, *, filters, fields, order_by, limit)` | The records of a list as they are at one moment, and whether there are more. Pages of `list_documents` can miss one that is edited in between |
| `row_rule(engine, entity)`                                          | The rules and shares by which the caller sees records, to store with the file                                                                 |
| `still_sees(engine, entity, before)`                                | Whether the caller sees at least what they saw by an earlier `row_rule`; no when it cannot tell                                               |
| `searched_fields(filters, order_by)`                                | The fields a list filter and a sort name                                                                                                      |
| `linked_types(engine, entity, paths)`                               | The record types that paths such as `link.field` go through; store and compare their rules too                                                |
| `safe_cell(text)`                                                   | A quote in front of what a spreadsheet would run as a formula; negative numbers stay numbers                                                  |
| `hold_off_erasure(connection, *, tenant_id, module)`                | Call before reading what the file shows: an anonymization waits for the transaction, or the call answers 409 while one runs                   |
| `wait_for_files(connection, *, tenant_id, module)`                  | For the feature that deletes the files: waits for the ones being written and stops new ones until the transaction ends                        |

Store what the file shows when you write it (types, fields, rule), check it
again at the download, and offer a feature that deletes the files, for the
compliance module to call. Delete them after their time with a scheduled job.

#### The page "My files" (since SDK 1.17.0)

People find their finished files on the page [My files](../my-files.md). The
kernel knows no module that makes files; yours offers its own through one
object, in `Module.register`:

```python
from erp_core.sdk.files import FileContent, FinishedFile


class LetterFiles:
    async def recent(self, engine, *, language, before, limit):
        """The person's own files, the newest first, older than `before`."""
        rows = await my_letters(engine, before=before, limit=limit)
        return [
            FinishedFile(id=row["id"], made_at=row["created_at"], kind="Letter", state="ready")
            for row in rows
        ]

    async def fetch(self, engine, file_id):
        """The same checks as every other way to the file; `NotFound` otherwise."""
        return FileContent("letter.pdf", "application/pdf", await my_letter(engine, file_id))

    async def repeat(self, engine, file_id, *, language):
        """Only called for a file whose `repeatable` is true."""


ctx.files.provide(LetterFiles())
```

- `engine` acts for the person who asks. The page is strictly for one's own files:
  `recent` returns no others, whatever the role, in the order `(made_at, id)`,
  descending, and `fetch` and `repeat` raise `NotFound` for the files of others,
  for a Tenant Admin too. Your own routes may allow more.
- `recent` only reads: what it changes is rolled back. It has five seconds. A list
  that comes later, or has something else in it than `FinishedFile`s with the
  right types and times with a zone, counts as failed.
- `FinishedFile` also takes the record type, the one record it shows, a name, the
  format, the time it is deleted, why it failed, what to know about it (`note`, for
  example that it was cut off), and whether it can be made again. A failed file that
  can't be made again gets a link to its record, or else to the list.
- `fetch` returns the bytes as `FileContent`, or a `FileLink` to the storage that
  works for a few minutes. Call `await erp_core.storage.require_stored(settings, key)`
  before you make a link: the browser leaves the app for it, and without the file it
  would show the storage's own error page.
- In the web app, invalidate the query key `MY_FILES_KEY` of `@justerp/engine` when
  a person orders a file, so that an open page shows it. `saveFile` and `saveLink`
  let the browser save one.
- A notice about a finished file leads to `MY_FILES_PAGE`.
- A module has one source. While it is off, or closed to the person by their
  module profile, its files are left out; when its list fails, the page says that
  some files are missing and shows the others.

### Texts for a person (`erp_core.sdk.language`, since SDK 1.17.0)

For a route or a job that writes a file, a notice or messages somebody reads:

| Function                                                              | What it does                                                                                                 |
| --------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| `reader_language(connection, *, tenant_id, user_id, accept_language)` | The person's choice, else the tenant's, else the browser's. A job leaves `accept_language` out               |
| `choice_labels(engine, entity, *, language)`                          | What the choices of the select fields are called: `{field: {value: label}}`, the tenant's own names included |
| `explain(exc, *, language)`                                           | A refusal as `{"field", "message"}` entries, worded as an API answer; without a `code` it stays English      |

### Numbers and dates from a file (`erp_core.sdk.written`, since SDK 1.24.0)

Never read a number from a file or a free text with `Decimal(text)` after removing
commas: `1234,56` becomes 123456. Ask the person how the file is written, and pass
it on. What does not fit is a `ValueError`; answer it with the row and the value.

```python
from erp_core.sdk.written import csv_delimiter, read_date, read_number

read_number("1 234,56", ",")  # Decimal("1234.56")
read_number("1 234,56", ".")  # ValueError
read_number("1.234", None)  # ValueError: a thousand, or a bit more than one?
read_date("03.04.2026", "dmy")  # 3 April
```

| Function                                                     | What it does                                                                                    |
| ------------------------------------------------------------ | ----------------------------------------------------------------------------------------------- |
| `read_number(text, sign)`                                    | A bare number. `sign` is `","`, `"."`, or `None`: only what cannot be read in another way       |
| `read_amount(text, sign)`                                    | A number that may name its currency, as `(number, currency or None)`                            |
| `read_percent(text, sign)`                                   | `27` for `27` and `27%`                                                                         |
| `read_date(text, order)`, `read_datetime(text, order)`       | `order` is `"ymd"`, `"dmy"`, `"mdy"`, or `None`: only ISO. A time without an offset has no zone |
| `read_time(text)`                                            | `14:30`, `14:30:15`                                                                             |
| `signs_of(text)`, `orders_of(text)`                          | In which ways a text can be read. One way is evidence for a suggestion                          |
| `usual_decimal_sign(language)`, `usual_date_order(language)` | What people of a language expect                                                                |
| `write_number(number)`                                       | A number for a file, so that it can be read in one way only: `1.2340`                           |
| `csv_delimiter(text)`                                        | Comma, semicolon or tab                                                                         |
| `cut_decimals(pairs)`                                        | Where commas between the cells may have cut `1234,56` in two (since SDK 1.31.0). Ask, then      |

`erp_core.sdk.files.plain_cell` (also 1.24.0) takes back the quote that `safe_cell`
puts before a formula.

### Days and times (`erp_core.time_zones`, since SDK 1.26.0)

A point in time is stored in UTC. Which day it is depends on the time zone of the
person, else of their company; the engine sets it before your code runs, in a
request and in a job.

| Function                            | What it does                                                                                                      |
| ----------------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| `today()`                           | The day it is for the person. Use it for a default date, never `date.today()`                                     |
| `earliest_today()`                  | The day it still is somewhere on earth. Use it before you delete or lock something for good after its last day    |
| `clock_change(moment)`              | `skipped` or `repeated` for a `datetime` without an offset that their clocks leave out or have twice, else `None` |
| `local_now()`                       | Now on their clock                                                                                                |
| `read_moment(text)`                 | The moment that a text names; without an offset it is a time of the person                                        |
| `localize(moment)`                  | The same for a `datetime`                                                                                         |
| `iso_text(moment)`                  | For a file: their clock with its offset, so that it is read back as the same moment                               |
| `short_text(moment)`                | For a person: `2026-12-27 10:00`                                                                                  |
| `current_zone()`, `use_time_zone()` | Take the zone along to a job: put `current_zone().key` in its payload and run it in `with use_time_zone(name)`    |

When the clocks change, an hour is missing or comes twice. A time in the missing
hour is moved on by the length of the gap (02:30 becomes 03:30), one in the
doubled hour is the first of the two. In the web, `@justerp/engine` has the same
with `today()`, `dayOf()`, `formatDate`, `formatDateTime` and the date widgets of
`@justerp/ui`. The methods of a `Date` that go by the device, such as `getDate()`
or `toLocaleString()`, are refused by ESLint in frontend code.

## Writing data

Since SDK 1.1.0 every row a module writes outside the document lifecycle
(its own tables, caches, job records, seed data) goes through the engine's
write layer: **never write `INSERT`, `UPDATE` or `DELETE` SQL yourself**.
CI fails on a write statement outside the engine
(`tools/ci/check_raw_writes.py`). The layer builds each statement from a
table you declare, injects your tenant, binds every value, and runs the
table's write hooks, so rules enforced in hooks hold for every write.

```python
from datetime import timedelta

from erp_core import sdk

STOCK_BIN = sdk.Table(
    "inventory.stock_bin",
    columns=("item_id", "warehouse_id", "qty", "reserved", "updated_at"),
)


async def receive(tx, lines):
    # One INSERT ... ON CONFLICT for the whole batch, never one per line.
    await sdk.upsert_many(
        tx.connection,
        STOCK_BIN,
        [{"item_id": line.item, "warehouse_id": line.warehouse, "qty": line.qty} for line in lines],
        conflict=["item_id", "warehouse_id"],
        update={"qty": sdk.AddExcluded(), "updated_at": sdk.NOW},
    )


async def release(tx, item_ids):
    await sdk.update_where(tx.connection, STOCK_BIN, {"reserved": 0}, {"item_id": sdk.In(item_ids)})
```

- **Tables.** Declare each table once, in your module:
  `Table("schema.table", columns=(...), key=("id",))`. `columns` are the
  columns you write; `key` addresses one row (`update`, `delete`) and pairs
  old and new rows for hooks. Leave `tenant_id` out of values and
  predicates: the layer sets it from `tx.connection`. A second, different
  definition of the same table name is refused. Kernel tables (`core.*`,
  `audit.change_log`, `events.outbox`, ...) are already defined in
  `erp_core.tables`; import them.
- **Operations.** `insert`, `insert_many`, `update(conn, table, key,
values, where=...)`, `update_where`, `delete`, `delete_where`, `upsert`,
  `upsert_many(conflict=..., update=..., conflict_where=...,
tenant_in_conflict=...)`. They return the stored rows as dicts
  (`RETURNING *`); bulk calls issue one statement per batch. `update=None`
  is `DO NOTHING` (only inserted rows come back), `conflict=None` skips a
  row on any unique violation, `conflict_where` names a partial unique
  index, and `tenant_in_conflict=False` targets a unique key without
  `tenant_id` (a row of another tenant is never updated).
- **Values.** Plain values are bound. Expressions: `NOW`,
  `NowPlus(timedelta)`, `NowMinus(timedelta)`, `Coalesce(value)`,
  `Increment(n)`, `JsonbMerge({...})`, `Append(text)`, `Column("other")`,
  `Excluded()` and `AddExcluded()` (upserts), `Cast(value, "jsonb")`.
- **Predicates.** A plain value is `=`, `None` is `IS NULL`. `In` and
  `NotIn` take a list of values; `InRows` matches composite keys
  (`{("a", "b"): InRows([(1, 2)])}`); `Ne`, `Lt` and `Like` take a value,
  a `Column(...)` or the database clock (`Lt(NowMinus(timedelta(days=30)))`).
- **Hooks.** `@sdk.before_write("schema.table", module="yourmodule")` /
  `@sdk.after_write(...)` register an `async def hook(event: sdk.WriteEvent)`.
  It runs in the writer's transaction, once per batch, and only for tenants
  that have your module enabled. A `WriteEvent` carries `table`, `op`
  (`insert`, `update`, `delete`, `upsert`), `when` (`before`, `after`),
  `changes` (a list of `RowChange(old, new)`: `old` is `None` for an
  insert, `new` is `None` for a delete), `assignments` (the `SET` of an
  update or upsert; `assigned` lists its columns), `connection` (tenant-scoped for a
  tenant table, the caller's connection for a global table), `tenant_id` and `raw` (a `raw_write`). In a before hook,
  `new` of an update is the old row with the assigned values laid over it
  (expressions shown unevaluated). A before hook may change the values of
  inserted rows in `change.new` and add or change `event.assignments` (for
  example a version bump), which are checked again before the statement
  runs. A write with hooks runs, statement and hooks, in a savepoint: a
  raising hook undoes the write even if the caller catches the error. A
  table without hooks costs nothing extra (no savepoint either). Whether
  your module is enabled is read on the writer's connection, once per
  transaction, and only when one of your hooks watches the written table.
  With `tenant_in_conflict=False` a before hook of an upsert may see
  `RowChange(None, proposed)` for a row that is then neither inserted nor
  updated, because another tenant holds the key.
- **Document rules.** On every entity table the kernel registers its own
  hooks (`erp_core.kernel.document_guards`), and its before hooks run
  before yours (a kernel re-check after yours judges and bumps again what
  your before hook assigned): submitted and cancelled documents change only their
  `allow_on_submit` fields, `workflow_state` and bookkeeping, and only
  drafts are deleted; under an approval workflow your code cannot write
  `docstatus` or `workflow_state` at all; child rows change only under a draft parent of the
  same tenant (the parents are locked `FOR SHARE`); ledger entries are
  append-only; tree parents stay live, same-tenant, acyclic and within
  `max_depth`; and an update or upsert that changes content without
  assigning `version` gets `version + 1` and `modified_at = now()`, so
  ETags and `If-Match` stay truthful. A table you declare for an entity
  table therefore lists `version` and `modified_at` among its `columns`. A
  refusal is a `DocumentRuleError` (a `ValidationError`: a 400 naming the
  entity, "rejected by the database", code `invalid`); its `reason` holds
  the rule's message. Know three consequences:
  - The version bump is one assignment for the whole statement: when any
    row of an `update_where` batch changes content, every row of it is
    bumped, so a client holding the ETag of an unchanged row of that batch
    gets a 412 on its next `If-Match` write. Update rows one by one where
    that matters.
  - Tree writes (a new or moved parent) of one tenant serialise on its
    `core.tenant` row (`FOR NO KEY UPDATE`), across all tree tables of
    the tenant, so two concurrent re-parentings cannot close a cycle.
  - A `raw_write` update shows its new rows only after the statement, so
    the kernel judges it (and bumps its version with a follow-up update)
    in the after phase, after your after hooks; a refusal still undoes it.
- **Document rules on your own tables** (SDK 1.2.0). A module table that
  is no entity but carries the standard document columns can keep the
  kernel's rules: call
  `sdk.register_document_rules(TABLE, lifecycle=True, version=True)` once,
  next to the table's declaration (idempotent). `lifecycle` lets only drafts
  (`docstatus` 0) be deleted; `version` bumps `version` and stamps
  `modified_at` on a content change, so declare both columns. They are
  kernel rules and hold for every tenant, as Printing does for its print
  batch, format version and log tables. An entity table refuses it: the
  catalog holds its rules.
- **Writing outside a request or job.** Engine transactions load the
  kernel's catalog-driven hooks (the document rules above) themselves. A
  module path that writes entity tables on a connection of its own (a CLI
  command, an apply step) awaits `sdk.ensure_catalog_hooks(connection)`
  first; `on_install` runs after the engine did.
- **Escape hatch.** A statement the API cannot express (`INSERT ... SELECT`,
  a purge with a sub-select) runs through `sdk.raw_write(conn, table, sql,
*args, op=..., pre_read=...)`, which returns what the statement returns
  and still fires the table's hooks (it then needs `RETURNING *`). Each use
  needs an entry with a reason in `tools/ci/raw_write_allowlist.toml`;
  prefer the API.

## Audit trail

Every write to a metadata entity table (yours included) leaves one
`audit.change_log` row per changed row, in the writer's transaction: the
kernel audits through an after-write hook, so `insert_many`, `update_where`,
`raw_write` and the document lifecycle are all covered. Nothing to do for
entity tables. Since SDK 1.3.0:

- `sdk.audit_table("schema.table", redact=("big_column",))` audits a module
  table that is not an entity (a history or log table, a
  [`Table`](entities.md#columns-no-user-sees)). Call it at import time, next
  to the table's declaration. `redact` leaves columns out of the diffs; it
  is fixed by the first registration, and a later call asking for another
  redaction is refused.
- `with sdk.audit_scrub(): ...` lets an anonymization rewrite the `diff` of
  old audit rows. Anything else that updates or deletes an audit row is
  refused, also inside the block.

In unit tests, `memory_engine(tables=InMemoryTables())` (from
`erp_core.testing`) gives `tx.connection` an in-memory store that runs the
same write functions, checks and hooks without Postgres;
`tables.rows(STOCK_BIN, tenant_id=...)` shows what was written.

## What a job can rely on

Jobs and event handlers are delivered **at least once**. The worker checks its
claim on a message before each start and renews it while the handler runs, so
a slow job is not started twice in normal operation. It can still run again
from the start when:

- the attempt failed or timed out and has retries left;
- the worker was killed, stopped in the middle of the job, or lost the
  database for longer than the lease (`WORKER_VISIBILITY_TIMEOUT_SECONDS`), or
  the connection broke during the commit. A shorter outage can also end the
  worker, when another of its loops needs the database just then;
- a handler blocked the event loop with synchronous work for longer than the
  lease. Run such work with `asyncio.to_thread`.

So write every handler to be run twice:

- **Database changes of an ordinary job or event handler** commit together or
  not at all. With an `event_id` they are applied once: events always carry
  one, and so do scheduled jobs. For a job you enqueue yourself, pass one (a
  UUID derived from what the job is about), or make the change safe to repeat:
  an upsert on a business key, or a status you check first.
- **A `transaction=False` job** keeps what it committed before it failed, and
  its `event_id` only skips a run that has finished. Make each step safe to
  repeat.
- **Anything outside the database** (a mail, a call to another server) is not
  undone by a rollback. Send an idempotency key, or record that it was sent.

A handler has until its `timeout` to finish. Then it is cancelled and the
attempt has failed, even if the handler catches the cancellation and returns:
nothing it did in its transaction is saved. Use `finally` for a short cleanup,
at most 10 seconds, and let `asyncio.CancelledError` through.

Python cannot kill code that ignores this. A handler that keeps running is
reported in the log and left behind: its database connections are closed, the
queue goes on, and the message is retried, possibly while the old run is still
busy. Every further call on `ctx.connection` or `ctx.transaction()` waits a
second and fails. So:

- Never retry in a loop that catches everything, such as a bare `except:`. Let
  an error of the connection end the handler; the worker retries it.
- Do not keep a cursor or `ctx.engine_pool` past the timeout: they are out of the
  worker's reach. A loop that calls a cursor of the closed connection again and
  again, or that computes without an `await`, stops the whole worker.
- A thread started with `asyncio.to_thread` always runs to its end, unnoticed,
  and holds one of the few threads the worker shares. Give the calls in it
  timeouts of their own.
- For heavy computing that nobody can put a bound on, use a child process:
  `erp_core.child_process.run_child` really stops it at a time or memory limit.
  [Printing](../modules/printing.md#limits) makes its PDFs that way.

### Come back later

When something is in the way for a while, such as a lock that a long run holds,
the attempt has not failed. Say so:

```python
from erp_core.events import TryLaterError

raise TryLaterError(15)  # seconds
```

The transaction is rolled back and the message comes back after that time,
without counting an attempt. That goes on for as long as you raise it, so give
the work an end of its own, such as a time after which it is given up.

### Error texts

The text of a database error can hold a whole row. Never store, log or show
`str(exc)` of one:

```python
from erp_core.error_text import error_message, error_text

run.error = error_text(exc)  # "CheckViolationError (23514): new row for … [left out]"
raise RuntimeError(f"import failed: {error_message(exc)}") from exc
```

An exception passed to a logging call (`logger.warning("…: %s", exc)`,
`logger.exception(...)`) is cleaned for you, and so is what the worker writes
to `events.dead_letters`. The text of another exception is cleaned as well when
it repeats the database error whole, cut at the end or as `repr`, and was raised
`from` it or while handling it.

Values that got into a text in any other way are not recognised: ones you put
into a message yourself, an error text you changed or cut at the start, an
exception raised later without a link to the database error, exceptions inside a
list you log, and errors of other libraries, such as Pydantic's.

## Job queue and after-commit messages

Postgres runs no queue functions and no notification triggers: both live in
the engine. Since SDK 1.4.0:

- `await sdk.enqueue_job(connection, queue="default", handler=MY_JOB, tenant_id=ctx.tenant_id, args=[str(row_id)])`
  (since 1.30.0) has the worker
  call `my_job(ctx, *args, **kwargs)` and returns the message's id; the message
  exists only if the transaction commits, and `while_suspended=True` runs it
  although the company is suspended. It is the one way to send a job:
  `queue_send` refuses a new message with a `handler` whose `payload` holds
  anything but `args` and `kwargs`, or one that carries `attempts`. A job needs
  a tenant, and `args` is a list, not a text.
- `await sdk.queue_send(connection, "default", body, delay_seconds=0)`
  enqueues any other message in the caller's transaction and returns its id.
  For both: the engine connection may send
  only to the queues your module migration grants it (`INSERT` plus
  `SELECT (msg_id)` on `queue.q_<name>`). Reading, archiving and deleting
  messages is the worker's job. An unknown or malformed queue name raises
  `sdk.QueueError`.
- Writes to the metadata tables and outbox events tell the other processes
  themselves (`meta_changed`, `outbox_events`), once the transaction
  commits. A module path that opens its own transaction around such writes
  uses `async with sdk.publishing_transaction(connection):` instead of
  `connection.transaction()`, so those messages go out after the commit.
  A plain transaction still works: the messages then follow it and go out
  when it commits.

## Member addresses

The sign-in service owns users' addresses, in its own database. Since SDK
1.5.0, `await sdk.member_emails(connection, tenant_id, user_ids)` returns
`{user_id: address}` for those of `user_ids` who hold a role in
`tenant_id`, in one lookup however many ids you pass. Another tenant's
member, a user without a role and an id the sign-in service does not know
are left out. A sign-in service that cannot be reached raises
`errors.IntegrationError`, so the caller's transaction rolls back. This is
the only sign-in data the SDK exposes: modules never import
`erp_core.identity`.

## Testing without a database

`erp_core.testing` ships an in-memory implementation of the document
operations, so most module tests need neither Postgres nor the API app.
Write your business logic as a function that takes an `EngineHandle`
(the CRM module's `erp_crm.conversion` is the pattern), then:

```python
from uuid import UUID

import pytest
from erp_core import errors, sdk
from erp_core.testing import InMemoryDocuments, memory_engine


@pytest.fixture
def docs():
    with InMemoryDocuments(name_prefixes={"quality.QualityCheck": "QC"}).install() as backend:
        yield backend


async def test_checks_are_tenant_scoped(docs: InMemoryDocuments) -> None:
    tenant_a, tenant_b = memory_engine(), memory_engine()
    check = await sdk.create_document(tenant_a, "quality.QualityCheck", {"result": "pass"})

    with pytest.raises(errors.NotFound):
        await sdk.read_document(tenant_b, "quality.QualityCheck", UUID(check["id"]))
```

Pass `workflows={entity: definition}` (the shape of the workflow YAML) to
test code that submits under an approval workflow; `workflow_skips` then
lists each `skip_workflow` reason.

The double keeps documents per tenant (another tenant's id is `NotFound`),
assigns `id`, `name`, `version` and `docstatus`, and raises the engine's
errors with the engine's `code` and `params`: standard columns (`id`,
`name`, `docstatus`, `owner_id`, `created_*`, `modified_*`, ...) in a
create or patch body are refused as read-only, a stale `version` is a
`ConflictError` (`stale_version` on patch), a submitted document takes only
the fields you list in `allow_on_submit=`, and rights you switch off with
`docs.deny(entity, right)` are `PermissionDenied`. Documents are copied in
and out of its store, so mutating a returned dict changes nothing. It does **not** run metadata
validation, hooks, record rules, naming series, audit or the outbox, and
any database access (`tx.connection`, `erp_core.sdk.query`) raises
`NoDatabaseError`. Cover those with `db` integration tests, which take the
app from `erp_core.testing.create_app()` (and reset module enablement with
`clear_module_enabled_cache()`) instead of importing it. The module CI job
runs every test not marked `db` on each change, so unit tests on the double
are the fast feedback; run the `db` tests against a live stack
(`pytest -m db`).
