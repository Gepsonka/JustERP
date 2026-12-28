---
title: "Views in Python"
sidebar_position: 2.5
---

# Views in Python

A view says how the records of an entity are shown: its form, its list, its board
or its calendar. Views are classes below their entity, in the same file. A new field and its place
on the form are one change in one file, and the web app needs no code of its own.

An entity without a form or a list gets one with all its fields. There is a board or a
calendar only when you write one.

```python
# modules/sales/src/erp_sales/definitions/sales_order.py (shortened)
from erp_core.definitions import (
    Board,
    Columns,
    Currency,
    Entity,
    FormView,
    KanbanView,
    Link,
    ListView,
    Rows,
    Section,
    Select,
    Tab,
    descending,
)


class SalesOrder(Entity):
    table = "sales.sales_order"

    customer = Link("crm.Customer", required=True)
    status = Select("Draft", "To Deliver", "Completed", "Cancelled", default="Draft")
    lines = Rows("sales.SalesOrderLine")
    grand_total = Currency()


class SalesOrderForm(FormView):
    entity = SalesOrder

    tab_details = Tab("Details")
    sec_main = Section(SalesOrder.customer, SalesOrder.status, columns=2)
    sec_lines = Section(SalesOrder.lines, label="Lines")
    sec_totals = Section(SalesOrder.grand_total, label="Totals")


class SalesOrderKanban(KanbanView):
    entity = SalesOrder

    kb_sales_orders = Board(
        group_by=SalesOrder.status,
        title_field="name",
        card_fields=[SalesOrder.customer, SalesOrder.grand_total],
        column_order=["Draft", "To Deliver", "Completed", "Cancelled"],
    )


class SalesOrderList(ListView):
    entity = SalesOrder

    tbl_sales_orders = Columns(
        SalesOrder.customer,
        SalesOrder.status,
        SalesOrder.grand_total,
        sort=descending("modified_at"),
    )
```

- **The class is called after its entity:** `SalesOrderForm`, `SalesOrderList`,
  `SalesOrderKanban`, `SalesOrderCalendar`. An entity has at most one view of each type.
- **Every attribute is an element, and its name is the id of the element.** Other modules and
  companies change a view by these ids. Never rename one that was released, and don't use one
  again for something else.
- **Fields are named through the entity:** `SalesOrder.customer`. A misspelled or removed field is
  an error in the editor, in mypy and when the module is loaded. A field whose name got an
  underscore keeps it here: `Address.description_`.
- **The columns that every entity has** are named by text: `"name"`, `"docstatus"`,
  `"workflow_state"`, `"owner_id"`, `"created_at"`, `"created_by"`, `"modified_at"`,
  `"modified_by"`.

## Forms

A `Tab` holds the sections below it, up to the next tab. Without tabs the sections are below each
other on one page. A `Section` takes the fields, and as options a `label` and the number of
`columns`.

The id of a field is `f_<field>`. Use `Place` where it should have another one, or another label
than the field has:

```python
sec_margins = Section(
    Place(PrintFormat.margin_top_mm, id="f_margin_top", label="Top"),
    PrintFormat.show_watermark,
)
```

For a field with rows, `Grid` chooses the columns of the grid. The ids of the columns are
`c_<prefix>_<field>`; `Place(..., width=120)` sets a width in pixels. Without a `Grid`
the child entity says which columns there are, see [child tables](../frontend/child-tables.md).

```python
from .delivery_note_line import DeliveryNoteLine

sec_lines = Section(
    Grid(DeliveryNote.lines, DeliveryNoteLine.item, DeliveryNoteLine.qty, prefix="line"),
    label="Lines",
)
```

## Lists

One `Columns` with the fields. The id of a column is `c_<field>`. `sort` is the order in which the
list opens: `sort=Account.account_code`, or `sort=descending("modified_at")` for the newest first.

## Boards and calendars

A kanban view has one `Board`:

| Option         | What it does                                                                       |
| -------------- | ---------------------------------------------------------------------------------- |
| `group_by`     | The select or workflow state whose value is the column. Dragging a card changes it |
| `title_field`  | The title of a card. Without it the title field of the entity                      |
| `card_fields`  | Further lines of the card                                                          |
| `badge_fields` | Fields shown as badges                                                             |
| `column_order` | The values from left to right; those left out come last                            |
| `show_empty`   | Also show columns without a card, so that cards can be dropped there (`True`)      |
| `card_limit`   | How many cards each column loads before "Load more" (20)                           |

A calendar view has one `Calendar`:

```python
class TaskCalendar(CalendarView):
    entity = Task

    cal_tasks = Calendar(date_field=Task.due_date, title_field=Task.title, color_by=Task.priority)
```

`end_field` is the last day of a record that lasts longer, and `color_by` a select that
colors its dot.

## What the loader checks

The [rules of definition files](entities.md) hold for views too: they only describe. A mistake names
the file, the line and the element:

```text
definitions/sales_order.py:61: SalesOrderForm.sec_main: colums: unknown option, did you mean 'columns'?
definitions/sales_order.py:61: SalesOrder has no field 'custmer', did you mean 'customer'?
```

In the app a view is the same thing as data: `ViewDefinition` in `erp_core.definitions.views` holds
the JSON of `meta.view`.
