---
title: Access management API (roles, profiles, permissions)
sidebar_position: 10
---

# Access management API (roles, profiles, permissions)

The admin UI in `apps/web/src/access/` is served by the tenant-admin
endpoints in `apps/api/src/erp_api/access.py` (issue #92, slice 2),
next to the share routes (`apps/api/src/erp_api/shares.py`) and the
permission inspector (`apps/api/src/erp_api/inspector.py`, slice 1).
Every route needs one of the admin roles (`Tenant Admin` legacy, or the
#92 `Administrator` / `System Manager` standards — anything else gets a
403), is tenant-scoped by the engine (every query binds the caller's
`tenant_id`), and is audited
through the existing `audit.change_log` triggers on each table (§19).
Writes take effect on the next request: role and profile rows are read
per-request by `PermissionStore`, and permission-rule saves invalidate
the compiled-metadata cache like any other customization.

The route guardrails answer 400 before writing: standard roles
(`Administrator`, `System Manager`, `All`, `Guest`, plus legacy
`Tenant Admin`) cannot be renamed or deleted, and the last `Administrator`
grant cannot go (checked before unassigning a profile member or deleting
the role). Kernel write hooks (`erp_core.kernel.access_guards`, issue #360)
back them on every write path and under concurrency: the `Administrator`
role cannot be removed or renamed, the last grant of an admin role cannot
go, roles and profiles are bundled and assigned within their own tenant
only, every tenant is created with `Administrator` and `System Manager`,
and a changed bundle or assignment resyncs the profile-derived grants
(`granted_via_profile_id`), never touching direct grants.

## Routes

| Method   | Path                                                    | Notes                                                         |
| -------- | ------------------------------------------------------- | ------------------------------------------------------------- |
| `GET`    | `/api/v1/access/users`                                  | Tenant members with roles (`q`, `limit`; pickers)             |
| `GET`    | `/api/v1/access/roles`                                  | Roles with member counts, standard marking                    |
| `POST`   | `/api/v1/access/roles`                                  | Create a custom role (`name`, `description?`, `desk_access?`) |
| `PATCH`  | `/api/v1/access/roles/{id}`                             | Rename (custom only), blurb, desk access                      |
| `DELETE` | `/api/v1/access/roles/{id}`                             | Custom roles only; last-admin guard                           |
| `GET`    | `/api/v1/access/role-profiles`                          | Bundles with roles and member counts                          |
| `POST`   | `/api/v1/access/role-profiles`                          | Create (`name`, `description?`, `roles?` by name/id)          |
| `GET`    | `/api/v1/access/role-profiles/{id}`                     | Bundle with roles and assigned members                        |
| `PATCH`  | `/api/v1/access/role-profiles/{id}`                     | Rename, blurb, or replace the bundle (re-syncs)               |
| `DELETE` | `/api/v1/access/role-profiles/{id}`                     | Synced grants go, direct grants stay                          |
| `POST`   | `/api/v1/access/role-profiles/{id}/members`             | Assign one member (`user_id`; the sync hook grants)           |
| `DELETE` | `/api/v1/access/role-profiles/{id}/members/{user_id}`   | Unassign (profile-derived grants go)                          |
| `GET`    | `/api/v1/access/module-profiles`                        | Blocked-module bundles with member counts                     |
| `POST`   | `/api/v1/access/module-profiles`                        | Create (`name`, `description?`, `blocked_modules?`)           |
| `GET`    | `/api/v1/access/module-profiles/{id}`                   | Bundle with blocked modules and members                       |
| `PATCH`  | `/api/v1/access/module-profiles/{id}`                   | Rename, blurb, or replace the blocked list                    |
| `DELETE` | `/api/v1/access/module-profiles/{id}`                   | Blocks lift on the next request                               |
| `POST`   | `/api/v1/access/module-profiles/{id}/members`           | Assign one member                                             |
| `DELETE` | `/api/v1/access/module-profiles/{id}/members/{user_id}` | Unassign one member                                           |
| `GET`    | `/api/v1/access/user-permissions`                       | Restrictions (`?user_id=` filters to one member)              |
| `POST`   | `/api/v1/access/user-permissions`                       | Restrict one user to one record                               |
| `POST`   | `/api/v1/access/user-permissions/bulk`                  | One restriction for up to 100 users                           |
| `DELETE` | `/api/v1/access/user-permissions/{id}`                  | Lift one restriction                                          |
| `GET`    | `/api/v1/access/matrix?entity=`                         | Rights matrix: module default vs tenant override              |
| `PUT`    | `/api/v1/access/matrix/cells`                           | Save one cell as a tenant `permission_rule`                   |
| `DELETE` | `/api/v1/access/matrix/cells`                           | Reset one cell to the module default                          |

`GET user-permissions` with a foreign `user_id` is a 400 (never a
cross-tenant read); role and profile detail routes 404 outside the
tenant.

## The rights matrix

`GET matrix` returns one entity's tenant roles plus one cell per
`(role, permlevel, if_owner)` combo: `module` is the module grant
(`null` when the module grants no row), `tenant` is the stored
`permission_rule` override (`null` while the tenant follows the
default), and `effective` is the intersection the engine enforces.

`PUT matrix/cells` takes the full 12-right grant for one cell and runs
it through the §8 ceiling (`check_permission_ceiling`): rights the
module never granted are a 400 naming each right. Saving exactly the
module grant deletes the override row (a reset); `DELETE matrix/cells`
resets explicitly and 404s when no override exists.

## User Permissions

`entity_key` and every `entities` entry must resolve to a known entity
(unknown names are 400/404, never stored). `entities` must be empty when
`apply_to_all` is true and non-empty otherwise (the same check
constraint the table enforces). Setting `is_default` clears the member's
other defaults for that entity, so one rule per record type stays the
default. `POST bulk` upserts the same restriction for many users and
reports `{created, updated}`.

## Which documents a user reaches

Four things decide: the **role grant** for the right (none, all documents,
or own documents only), **record rules**, **User Permissions** and
**shares**. The rule in one sentence: _a role grant opens documents, record
rules and User Permissions narrow it, and a share opens its one document
besides._ So nothing but a grant or a share ever opens a document, and a
share never takes one away. A module profile that blocks the entity's module
refuses everything first.

Reading (`_record_clause` in `erp_api/resource/compiled.py`, appended to every
query):

| Role grant for `read`       | Nothing narrows it     | Record rules and/or User Permissions apply    |
| --------------------------- | ---------------------- | --------------------------------------------- |
| None, nothing shared        | nothing (`403`)        | nothing (`403`)                               |
| None, some documents shared | the shared documents   | the shared documents                          |
| All documents               | every document         | documents that match **all** of them          |
| All, some shared            | every document         | matching documents **or** shared ones         |
| Own documents only          | own documents          | own documents that match all of them          |
| Own only, some shared       | own **or** shared ones | own and matching documents **or** shared ones |

These rules can have any size: somebody can have thousands of documents shared with
them, or be limited to as many. The limits on filters (100 conditions, 500 values,
8 levels) are for those that people send. All values of one condition of a rule are
one parameter of the statement, since Postgres accepts 32,767 of those. With 20,000 shared
customers among 400,000, a page of the list takes about 0.1 to 0.2 seconds, most of it to
load the shares (issue #602).

A record rule without roles applies to everybody, but like any rule it only
narrows a grant. A document outside the result is a `404`.

Every other right is judged on a document the user can read, so a hidden one
stays a `404`. The check is `action_allowed`; edits, submit, cancel, amend,
delete, workflow transitions, uploads and removals of files, shares and the
SDK's `ensure_document_right` all call it:

| The user sees the document through | They may use the right when                                                            |
| ---------------------------------- | -------------------------------------------------------------------------------------- |
| their role                         | a role grants the right (for `write`, record rules set for `write` must match as well) |
| a share only                       | the share carries it: `write`, `submit` or `share`                                     |
| both                               | either of the two holds                                                                |

- A share cannot carry `cancel`, `delete` or `amend`. Those need the role, on
  a document the role itself lets the user read.
- Otherwise the answer is a `403`. A read share therefore never turns into an
  edit or a submit, whatever the user may do with other documents.
- **Sharing.** Listing, adding and revoking shares needs `share` on that
  document. Nobody passes on more than they hold on it: each of `write`,
  `submit` and `share` is checked against the document, not only against the
  role. A share also opens every field of permission level 0, in the document
  and its rows. So the sharer needs `read` at level 0 on the document type and
  on the type of the rows in each level-0 table, and for a write share the
  same with `write` (tables that are read-only do not count). A share the
  sharer has with that right is enough by itself. The `403` names the missing
  right and the type. Only a System Manager is exempt from these checks.
- **Ids of files and shares** of a document the user cannot read answer the
  same `404` as ids that do not exist.
- **Printing, exporting and commenting** show or add to what the user reads
  already. Printing and exporting need their own right on the type; a comment
  needs `read`, and only its author changes it.
- **Bulk files** check `export` where they are made and again where they are
  fetched (#492): `erp_import_export/access.py` for lists,
  `erp_reporting/access.py` for reports (on every type shown). Both store with
  the file what it shows (`shown`: types, fields, the caller's rule) and compare
  with that, not with a report that may have been edited since. Linked types and
  fields that a filter or sort uses are stored and checked as well, without
  asking for `export` on them: which rows are in the file tells about them. An
  owner-only export right on a child type follows its documents
  (`erp_core.sdk.files.export_scope`): whoever reads documents of others gets no
  file of rows, and report files refuse it always. Deleted
  records do not close a file, hidden ones do. More access does not close one
  either: `still_sees` compares the rules then and now (a share more, a rule less, a
  longer list of allowed values), and closes the file when it cannot tell. Only
  the records of a list export are looked at one by one. A record behind a report file, or
  a linked one a list was filtered or sorted by, that changes and so leaves an
  unchanged rule is not noticed. The statement
  downloads of accounting on `accounting.GLEntry`. A list request, a report on
  screen and the MCP tools need `read` only. The entity meta says in
  `caller_rights.export` whether to offer a button (`import`: may create, and has
  a field to fill). A new route that hands out
  many records as a file asks for `export` too.
- **Erasure takes the files.** Compliance calls `import_export.forget_files` and
  `reporting.forget_files` before it changes a record. They wait for files being
  written, through the module's row in `meta.tenant_module`, and new ones wait
  for them; a person gets a 409 with `details.reason` = `anonymizing`. Printing
  has its own version of this ([Printing](printing.md)). Expired files are
  deleted by `import_export.delete_expired_files` and
  `reporting.delete_expired_files`. A module that is off is not called: the
  preview and the result of the run name it (`files_left`), and both modules
  delete all files when they are switched on again. A file the storage refuses
  to delete is tried again after the others.
- **Owner-only grants** are judged by uploads and removals of files, shares,
  the flow actions (`make-order`, `make-delivery`, `make-invoice`, ...) and
  hooks of some modules. The generic `PATCH`, submit, delete and the other
  document actions take them owner-blind: who may read a document and holds an
  owner-only grant for the right can use it on that document (#433).

**Rows of a child table** follow their document in all of this, and need a
visible `table` field; see `ARCHITECTURE.md` §15.3. Who may edit the document
through a share may edit its rows as well: their fields of permission level 0.
For a role, the grant on the child type decides that: without `write` on it at
level 0, the rows cannot be edited, added, removed or reordered. Leave the
`table` field out when saving, or send only the ids of the rows in their order:
rows sent with their values are refused, even unchanged ones (#452). `null`
counts as a value: emptying a field or a cell needs the same right as changing
it.

Rules set for the child type itself never show a row. They hide more of them
wherever rows are read under their own type: in lists, searches, totals,
exports and by id. Opening the document still shows **all** its rows.

**What a share shows:** the document as a role with the basic right would see
it, that is all fields of permission level 0, in its rows too. Higher levels
stay hidden.

The permission inspector gives the same verdicts, except on owner-only grants:
it counts them for own documents only, also for the operations that take them
owner-blind today (#433). `record_rules` and
`user_permissions` say `deny` when they exclude the document in question,
`shares` says `allow` when a share carries the right, and that outweighs them.
For a row these are the shares of its document.

`apps/api/tests/access_world.py` states these tables as a small model.
`test_access_model.py` checks the model without a database;
`test_access_table.py` and `test_access_sharing.py` build every combination and
compare documents, rows, shares and the inspector with it.

## Tests and contract

`apps/api/tests/test_access.py` covers CRUD, the ceiling, the
last-Administrator guard, the admin gate (403), tenant isolation (404
across tenants, 400 for foreign users), and audit rows. The routes are
part of the OpenAPI snapshot (`apps/api/openapi/openapi.v1.json`) and
the generated API reference like every other endpoint.
