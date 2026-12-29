---
title: Custom fields
sidebar_position: 1
---

Tenant Admins can add fields to any customizable record type without a
deploy. A custom field appears in the record form, in list columns (when
list visibility is on), in the filter bar, and in API responses — all at
once, for your tenant only. Other tenants never see it.

A field can also belong to the rows of a table, such as the lines of a sales
order. It is then a column of the table: see [Fields of rows](#fields-of-rows).

## Opening Customize

On any list, choose the **Customize** button (visible to Tenant Admins
only). The dialog has four tabs:

- **Add field** — the create form (or the edit form when you are editing
  an existing field).
- **Fields (N)** — your tenant's custom fields for this record type, with
  edit and deactivate actions.
- **Layout** — rearrange the current form (see
  [Customizing forms](customizing-forms.md)).
- **Overrides** — property overrides on standard fields and orphaned
  customizations (see [Customizing forms](customizing-forms.md)).

## Adding a field

Fill in the form:

- **Label** — the display name, up to 120 characters (for example
  `Loyalty tier`). The internal **name** follows it (lowercase letters, digits,
  underscores) until you type one yourself, for example where the label has
  accents. The name can never be changed after creation.
- **Type** — one of `data` (short text), `text` (long text), `int`
  (whole number), `decimal`, `check` (yes/no), `date`, or `select` (a
  fixed list of options). The type can never be changed after creation.
  Links to other records can be added [through the API](../api/own-entities.md#links).
- **Options** — for `select` only: one option per line, unique, at most 50.
- **Default value** — optional; new records start with it (see
  [Default values](#default-values)).
- **Required** — when on, every record must have a value.
- **Show in list** — when on (the default), the field becomes a list
  column.
- **Contains personal data** — turn it on for names, phone numbers and the
  like. [Anonymizing](compliance.md#anonymization) a record then removes the
  value, or replaces it if the field is required.
- **Help text** — up to 500 characters of plain text, shown under the field on
  the form.

Choose save to create it. The list, form, and filters pick it up
immediately — no reload needed.

## Default values

A default is what a new record holds until somebody enters something else: in
the form, through the API, in bulk actions and in imports. It has to fit the
type, so a number field takes a number and a select field one of its options.

- Existing records do not change.
- A new form and a new row of a table show the default from the start. A record
  saved with the field left empty on purpose stays empty.
- Amending a cancelled document copies it: a field that was empty on the
  original stays empty, and a read-only field keeps its value.
- A link default (from a configuration file) whose record has been deleted is
  left out.
- Changing the options of a select field so that the default is no longer one of
  them is refused: change or clear the default in the same save.

## Fields of rows

On a record type with a table, the dialog has a **Fields of** list: the record
type itself, or **Rows of** a table. A field of rows:

- is a column at the end of the table, and a field in the row sheet on a phone,
  with its label, help text, default and required mark;
- appears in every document that has rows of this kind;
- takes no **Show in list** setting, and the Layout and Overrides tabs belong to
  the record type, not to its rows;
- cannot be named `idx`, `parent`, `parent_id`, `parent_field`, `parentfield` or
  `parenttype`: rows use these names themselves;
- cannot be deactivated while a saved layout names its column. Remove it from the
  layout first.

Making one document from another, such as an order from a quotation or an
invoice from an order, does not carry your own fields over yet. The new document
and its rows start with their defaults, or empty.

A row field that is **required** and has **no default** also blocks the documents
the application makes itself, such as an order made from a quotation or the stock
entry of a delivery. Give it a default.

Tables that the application fills itself, such as ledger entries, are not
offered. A print layout prints the columns it names, so a new column does not
appear on it by itself.

## Editing and deactivating

From the **Fields** tab you can edit a field's label, options, default, required
flag, list visibility, personal data flag, and help text. Only what you change is
saved: settings that came from a [configuration file](../modules/config-as-code.md)
and are not on the form stay as they are. Deactivating makes the field
disappear from forms, lists, and filters. The values on your records are
kept, and the dialog tells you how many records have one.

## Fields from a configuration file

A [configuration file](../modules/config-as-code.md) writes the help text as
`description`, and the default as `default`. A file with a default that does not
fit the field's type is refused. It can also add a link to another record type (`type: link` with
a `target`), which the dialog does not offer. Such a field follows
[User Permissions](permissions.md#user-permissions-record-scoping) unless the
file sets `ignore_user_permissions: true`.

## Using a name again

When you add a field with the name of a deactivated one, the form tells you
what it found:

- **Same type:** the old values come back with the field. This is how you undo
  a deactivation. In a select field some old values may not be among the new
  options: those records keep their old value until somebody chooses another one.
  If the deactivated field held personal data, **Contains personal data** is on
  again for the new one, and the form says why. You can turn it off.
- **Another type:** you cannot add the field while records still have an old
  value, cancelled documents included. Choose the old type, another name, or
  **Clear the old values**.

**Clear the old values** removes them from all records for good, submitted and
cancelled documents included. You confirm the field and the number of records
first, and the change is in each record's history. (To take the old values out of
the history too, [anonymize](compliance.md#anonymization) the records.) With many records it goes on
in the background; you can add the field when it is done. If it stands still, the
form offers the button again, and it also goes on by itself during the night.

Clearing gives each record a new version. If somebody has such a record open at
that moment, saving it says that the record has changed: they reload it and
save again.

## Limits

- Ledgers, such as G/L entries and stock ledger entries, cannot have custom
  fields: their entries come from postings and never change.
- A field name must start with a letter, use only lowercase letters,
  digits, and underscores, and must not clash with a standard field or a
  reserved name.
- Values are validated on save (type, required, select membership);
  unknown values are rejected with a field error.
- A stored value that does not fit the field's type, for example from an import
  outside the app, is shown as empty.
- Reads need the record type's read grant; creating, editing, and
  deactivating need the Tenant Admin role — anything else gets a 403.
