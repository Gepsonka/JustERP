---
title: "Entities and tables in Python"
sidebar_position: 2
---

# Entities and tables in Python

A module describes its entities and tables as Python classes, one per file, in
`src/<package>/definitions/` (`backend/src/<package>/definitions/` in a module that keeps its
backend apart). The forms, lists, API and database tables all come
from them.

```python
# modules/crm/src/erp_crm/definitions/address.py
from erp_core.definitions import Entity, Index, Link, Naming, Select, Text


class Address(Entity):
    """Where a customer lives or wants the goods."""

    table = "crm.address"
    naming = Naming(series="ADDR-.#####")
    title_field = "address_line1"
    search_fields = ["address_line1", "city"]

    customer = Link("crm.Customer", required=True, in_list_view=True, in_filter=True)
    kind = Select("Billing", "Shipping", "Other", default="Billing", in_list_view=True)
    address_line1 = Text(label="Street", required=True, personal_data=True)
    city = Text(in_list_view=True)

    checks = {"ck_address_city": "city IS NULL OR city <> ''"}
    indexes = [Index("ix_address_city", "city", where="city IS NOT NULL")]
```

- **The key** is `<module>.<class name>`: `crm.Address`. The module is the schema
  of `table`.
- **Every field is an attribute**, in the order in which forms and lists show
  them. Its class is the [type](definition.md#entities): `Data`, `Text`, `LongText`, `RichText`,
  `Int`, `Decimal`, `Currency`, `Percent`, `Quantity`, `Check`, `Date`,
  `DateTime`, `Time`, `Select`, `MultiSelect`, `Link`, `DynamicLink`, `Rows` (the
  type `table`: the rows of a child entity), `Attachment`, `Image`, `Json`,
  `Computed`. In the data and the API the types keep their names (`long_text`).
- **Labels** come from the names: `due_date` is "Due date", `SalesInvoice` is
  "Sales Invoice". Write `label=` only where you want another one.
- **Other entities are named by key**, also those of your own module. Never import those of
  another module: it may be missing from the build.
- **The [views](views.md) of the entity** are classes below it, in the same file.
- **A field that is called like an option** of the class (`description`, `label`)
  or a Python keyword (`from`) gets an underscore at the end:
  `description_ = Text()`. It is still called `description` everywhere else.
- **Blocks** have classes too: `Naming`, `Ledger`, `Tree`, `Stored` (where the
  column differs from the field: `column=Stored(default=0)`) and `LineOf`. An index is an
  `Index("ix_…", "status", descending("due_date"), expression("lower(code)"))`.

Your editor completes the options of a field, and mypy finds wrong ones there. It does not
find a misspelt option of the class (`titel_field`), nor a field name in a text that
no field has (`title_field = "adress"`). Loading the definitions finds both, and names the
file, the line and the field. The
[reference](definition.md#entities) explains each option.

## From the class to the table

A new or changed definition needs a migration. Write it, read it and commit it with the
definition:

```bash
uv run erp db revision crm -m address   # writes modules/crm/migrations/0002_address.sql
uv run erp db check                     # definitions and migrations say the same
uv run erp modules upgrade crm
```

`erp db check` also loads every definition, so it is the quickest way to see a mistake.

## Rows and ledgers

The rows of a document are an entity of their own, marked with `is_child`. The document
holds them in a `Rows` field:

```python
# definitions/inspection_reading.py
from erp_core.definitions import Data, Decimal, Entity


class InspectionReading(Entity):
    table = "quality.inspection_reading"
    is_child = True

    parameter = Data(required=True, in_grid=True)
    reading = Decimal(in_grid=True)
```

```python
# definitions/inspection.py
from erp_core.definitions import Date, Entity, Rows


class Inspection(Entity):
    table = "quality.inspection"
    submittable = True

    inspected_on = Date(required=True)
    readings = Rows("quality.InspectionReading", required=True)
```

A [ledger](ledgers.md) is an entity whose entries are never changed. The engine keeps the
balance of each combination of its dimensions:

```python
# definitions/defect_entry.py
from erp_core.definitions import Entity, Int, Ledger, Link


class DefectEntry(Entity):
    table = "quality.defect_entry"
    ledger = Ledger(dimensions=["inspection"], amounts=["defects"])

    inspection = Link("quality.Inspection", required=True)
    defects = Int(required=True)
```

## Columns no user sees

Use `column` for what is only for the module's own code:

```python
from erp_core.definitions import Data, Entity, column


class ReportRun(Entity):
    table = "reporting.report_run"

    entity_key = Data(label="Entity")

    requested_by = column.Uuid()
    shown = column.Json(default={})
```

A table without an entity has only such columns. The first paragraph of the
docstring is its description:

```python
from erp_core.definitions import Table, column


class WebhookSecret(Table):
    """Encrypted signing secrets, apart from the subscription."""

    table = "webhooks.webhook_secret"
    primary_key = ["subscription_id"]

    subscription_id = column.Link(
        "webhooks.WebhookSubscription", required=True, on_delete="cascade"
    )
    secret_cipher = column.Text(required=True)
```

## Fields for another module's entity

```python
from erp_core.definitions import Change, EntityPatch, Select


class LoyalCustomer(EntityPatch):
    target = "crm.Customer"

    loyalty_tier = Select("Bronze", "Silver", "Gold", default="Bronze")
    email = Change(required=True)
```

`Change` tightens a field that is there. The
[rules for columns on another module's table](definition.md#columns-on-another-modules-table)
apply. The column is built and checked; that installing the module also changes the
forms and the API is [not implemented yet](../extensions/index.md#entity-and-view-patches).

## Only descriptions

A definition file may import `erp_core.definitions` and its neighbours
(`from .customer import KINDS`). It holds classes, plain values and comprehensions
over values in the same file. Everything else is refused when the file is loaded, because a
definition must be the same on every machine: conditions, functions, builtins, every other
import, names that are given twice, and anything but text and
numbers in an f-string. Logic belongs in [hooks and controllers](../extensions/index.md).

Two mistakes would otherwise lose something without a word, so they are errors too: a value
outside a class that no file uses, such as a field that lost its indentation, and a Python file
in a subfolder, which nothing reads.

## A module that still has YAML

Entities in `metadata/entities/*.yaml`, tables in `metadata/tables/*.yaml` and entity
patches still work until every module of the platform is converted. A module
uses one format, not both. In the platform's repository this converts a module, with its comments:

```bash
uv run python tools/definitions/convert_definitions.py crm
```

It compares the two before it deletes the YAML, so no migration follows from it. After you have
tidied the files by hand, this shows that all modules still say the same as at another commit, down to
the rows, the tables and the translation keys:

```bash
uv run python tools/definitions/compare_definitions.py origin/master
```
