"""Entities, tables and patches written in Python (ADR 0015).

This is all that a definition file may import::

    from erp_core.definitions import Entity, Link, Select, Text


    class Address(Entity):
        \"\"\"Where a customer lives or wants the goods.\"\"\"

        table = "crm.address"
        title_field = "address_line1"

        customer = Link("crm.Customer", in_filter=True)
        kind = Select("Billing", "Shipping", "Other", default="Billing")
        address_line1 = Text(required=True, personal_data=True)

A definition only describes: the loader (:mod:`erp_core.definitions.loader`)
refuses files that do anything else (:mod:`erp_core.definitions.purity`). It
becomes plain JSON (:mod:`erp_core.definitions.model`), the form that
``meta.*`` stores and that definitions made in the app arrive in, and
:mod:`erp_core.definitions.source` turns that back into Python.
"""

from erp_core.definitions import column
from erp_core.definitions.entity import Entity
from erp_core.definitions.fields import (
    Attachment,
    Check,
    Computed,
    Currency,
    Data,
    Date,
    DateTime,
    Decimal,
    DynamicLink,
    Image,
    Int,
    Json,
    Link,
    LongText,
    MultiSelect,
    Percent,
    Quantity,
    RichText,
    Rows,
    Select,
    Text,
    Time,
)
from erp_core.definitions.index import Index, descending, expression
from erp_core.definitions.options import IndexPart, Ledger, LineOf, Naming, Stored, Tree
from erp_core.definitions.patch import Change, EntityPatch
from erp_core.definitions.table import Table
from erp_core.definitions.views import (
    Board,
    Calendar,
    CalendarView,
    Columns,
    FormView,
    Grid,
    KanbanView,
    ListView,
    Place,
    Section,
    Tab,
)

__all__ = [
    "Attachment",
    "Board",
    "Calendar",
    "CalendarView",
    "Change",
    "Check",
    "Columns",
    "Computed",
    "Currency",
    "Data",
    "Date",
    "DateTime",
    "Decimal",
    "DynamicLink",
    "Entity",
    "EntityPatch",
    "FormView",
    "Grid",
    "Image",
    "Index",
    "IndexPart",
    "Int",
    "Json",
    "KanbanView",
    "Ledger",
    "LineOf",
    "Link",
    "ListView",
    "LongText",
    "MultiSelect",
    "Naming",
    "Percent",
    "Place",
    "Quantity",
    "RichText",
    "Rows",
    "Section",
    "Select",
    "Stored",
    "Tab",
    "Table",
    "Text",
    "Time",
    "Tree",
    "column",
    "descending",
    "expression",
]
