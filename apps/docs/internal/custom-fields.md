---
title: "Custom fields"
sidebar_position: 4
---

# Custom fields

Tenant Admins add per-tenant fields to any customizable entity from the
Customize dialog, with no deploy. The field flows everywhere at once: the
record form, the list columns (when _show in list_ is on), the filter bar,
and the API response. This page describes how they are stored, the API
behind the dialog, and the limits.

## Storage

- A custom field is a `meta.customization` row with `kind = 'custom_field'`
  and `target = '<module>.<Entity>'`. Every query on it binds the
  caller's `tenant_id`, so one tenant's fields are invisible to every other
  tenant.
- Values live in the record's `custom` JSONB column, keyed by field name.
  Standard columns never change shape, and no DDL runs when a field is
  added.
- The compiler (`packages/erp-core/src/erp_core/metadata/compiler.py`)
  merges the tenant's custom fields into the compiled entity: each field
  becomes `storage: custom`, `module: tenant`, and joins the synthesized
  form layout, the list layout (when `in_list_view`), and the filter set
  (when `in_filter`). Stored form/list layouts gain the same nodes, so a
  customized layout never hides a tenant field.
- The compiled ETag moves on every customization write (the fingerprint
  covers the tenant's rows), so the web app picks the field up without a
  reload once its metadata queries are invalidated.
- A configuration file can set more on a field than the dialog shows
  (`read_only`, `depends_on`, `target`, `ignore_user_permissions`, other keys in
  `options`, and keys nobody knows). An edit changes the stored definition and
  never writes it anew, so these stay, and a plan after it shows only the edit.
- Deactivating a field deletes the customization row: the field disappears
  from metadata, forms, lists, and filters, but stored values stay in the
  JSONB. The next section says what happens when the name is used again.
- A field's `description` (the dialog's help text) is compiled into
  `options.help`, where a module field has its help text, so forms, grids and
  string overrides treat both the same way. It wins over an `options.help` that
  a file wrote; an edit of the help text removes that one.
- `ignore_user_permissions` of a link field is honoured, as on a module's field.
  Only a Tenant Admin can set it (configuration apply), and a Tenant Admin can
  delete any User Permission and change any service account limit, so refusing
  it would protect nothing.
- A field's `default` is compiled only when it fits the type and the choices
  (`default_problem` in `erp_core.custom_values`). Saving a field or a
  `default` override that does not fit is refused; one stored before that check
  is left out of the metadata. A read-only field's default is set by the write
  path, since no client may send its value (`WriteSpec.fixed_defaults`).
- A field of a row type (`is_child`) is a column of every parent's table: the
  columns are the compiled row type (`_fetch_child_columns`), and the compiler
  appends the tenant's to the form's table nodes that list columns, before and
  after the view patches. The custom field routes take row types; the layout and
  override routes do not. `ROW_COLUMN_NAMES` are refused as field names there.
  Deleting a row field compiles every document with such a table before the
  commit, so a layout that names the column refuses it
  (`documents_with_rows_of`).
- Amending copies the document: no default is applied, and read-only custom
  values are copied by hand. A link default whose record is gone is emptied on
  new documents and rows (`erp_api.resource.gone`).
- Both jobs of a deleted field are sent with `erp_core.queue.enqueue_job`.
- A stored value that does not fit the field's type reads as empty, in every
  query (`custom_value`) and every record (`fitting_values`, both in
  `erp_core.custom_values`), and stays stored. A new value that would not fit
  is refused.

## Using a name again

`erp_core.metadata.custom_fields` holds the rules (issue #482). Every path that
creates, deletes or retypes a field calls `field_deleted` and `check_new_field`:
the routes below, _Discard_ for a customization, and the configuration apply.

- `field_deleted` remembers the type and the `personal_data` flag in
  `meta.deleted_custom_field` and has the worker drop the field's index.
- A field that brings values back is personal data again if the deleted one was.
  Only an explicit `personal_data: false` turns that off, in the API and in a
  configuration file. A file that does not say `personal_data` never changes the
  flag of a field that exists either, and the plan shows no change for it.
- `check_new_field` lets a field of the same type through: its values come back.
  Another type, or values nobody knows the type of, is a 400 with the number of
  records in `details.old_values`. Only values of the tenant count, in any
  record: cancelled documents, child rows and soft-deleted rows too. Empty ones
  do not.
- Clearing takes portions of 500 records, the first in the request, the others in
  the worker job `core.clear_custom_field_values`. Each portion skips records
  that are being saved and comes back for them. The records keep their "modified"
  stamp and get a new version. The audit trail has an entry per record and one
  for the field with the number. The document rules allow it on submitted and
  cancelled documents, for keys in `meta.deleted_custom_field` only.
- `live_custom_fields` (in the module SDK) says which fields own a stored value,
  and since when. The compliance module removes all other values, and older ones
  from the history, when it anonymizes a record. It writes `custom` back, so it
  holds every record of the run before it reads one (`lock_records`): documents
  first, then child rows, like a save. If a save was faster, the preview is
  outdated and the run stops with a 409.
- While a clearing runs, no field of that name can be created. A clearing whose job
  failed too often is sent again at night (`core.restart_custom_field_clearings`),
  and `clear-values` starts it again at any time.
- A portion waits for no record. For child rows it locks the documents first, and
  leaves out the rows of a document somebody is saving: that person has the
  document and may want the same rows next, which would be a deadlock.
- The unique index `uq_customization_custom_field_name` allows one field of a name
  per tenant and entity. `one_field_per_name` turns its violation into the usual 400.
- A column wins over a value of its name in `custom`: the value is from a deleted
  field, before a module brought the column.
- An entity with a `ledger` block takes no custom fields: `post_entries` knows none,
  and entries are never updated, so values could be neither set nor cleared.

## API

All routes live in `apps/api/src/erp_api/customization.py`. Reads need the
entity's read grant; writes need the Tenant Admin role.

| Method   | Path                                                      | Notes                                                                          |
| -------- | --------------------------------------------------------- | ------------------------------------------------------------------------------ |
| `GET`    | `/api/v1/meta/{entity}/custom-fields`                     | The tenant's fields for the entity                                             |
| `POST`   | `/api/v1/meta/{entity}/custom-fields`                     | Create; `name` and `type` are immutable afterwards                             |
| `PATCH`  | `/api/v1/meta/{entity}/custom-fields/{name}`              | Label, options, flags, help text; changes only what the body names             |
| `DELETE` | `/api/v1/meta/{entity}/custom-fields/{name}`              | Deactivate (values are kept)                                                   |
| `GET`    | `/api/v1/meta/{entity}/custom-fields/{name}/values`       | Records with a value, and the deleted field's type; Tenant Admin               |
| `POST`   | `/api/v1/meta/{entity}/custom-fields/{name}/clear-values` | Clear a deleted field's values; `records` must be the current number, else 409 |

Create payload:

```json
{
  "name": "loyalty_tier",
  "type": "select",
  "label": "Loyalty tier",
  "options": ["Bronze", "Silver", "Gold"],
  "required": false,
  "in_list_view": true,
  "help_text": "Shown under the field on the form."
}
```

Every write bumps the metadata version for the ETag, evicts the compiled
cache for the tenant and entity, and is audited like any other metadata
change.

## Validation and limits

- `name` matches `^[a-z][a-z0-9_]{1,40}$` and must not clash with a
  standard field, another custom field, or reserved names (`custom`,
  `id`, `version`, …). The dialog derives it from the label; the API
  enforces it.
- Supported types for this ticket: `data`, `text`, `int`, `decimal`,
  `check`, `date`, `select`. `select` needs a non-empty options list of
  unique strings (max 50).
- Entities that disallow customization reject the write with 400. Child
  entities (`is_child`) take custom fields and nothing else.
- The resource API validates `custom` values against the compiled
  definitions on create and update (type coercion, required, select
  membership); unknown keys are rejected with a field error in the same
  `errors[]` shape as other validation failures. Never trust the client.
- Custom columns are not sortable in the list (no index backs ad-hoc
  JSONB keys) and partial expression indexes stay capped at 20 per
  tenant (`ARCHITECTURE.md` §6.5).
