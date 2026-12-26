"""Default print formats shipped as purchasing module data (issue #49).

``ensure_default_formats`` is idempotent: it inserts the module formats
a tenant does not already have (matched by their ``key``, which never
changes) and never touches tenant rows — new titles, edits and disables
survive upgrades. The rows are written by the printing module's
``printing.formats`` service and marked ``is_system``, so the print editor
treats them like any shipped default. Without the service, or with its table missing (module
not installed), seeding reads as skip — purchasing degrades through
``uses``, never as a failure.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core.services import get_service_registry

__all__ = ["DEFAULT_FORMATS", "ensure_default_formats"]

#: Printing's format seeding service (and feature).
FORMATS_SERVICE: Final = "printing.formats"

DEFAULT_ORDER_TEMPLATE: Final[str] = """<h1>{{ tenant.name }}</h1>
<p>Purchase Order {{ doc.name }} &mdash; {{ doc.status }}</p>
<p>Printed {{ now()|format_datetime }}</p>
<table>
  <tr><th>Field</th><th>Value</th></tr>
  <tr><td>Order date</td><td>{{ doc.order_date }}</td></tr>
  <tr><td>Required by</td><td>{{ doc.required_by_date|default('') }}</td></tr>
  <tr><td>Currency</td><td>{{ doc.currency_code|default('') }}</td></tr>
  <tr><td>Grand total</td><td>{{ doc.grand_total }}</td></tr>
</table>
{% if doc.lines|default([]) %}<h2>Lines</h2>
<table>
  <tr><th>Item</th><th>Qty</th><th>Rate</th><th>Amount</th></tr>
  {% for line in doc.lines %}<tr><td>{{ line.item }}</td><td>{{ line.qty }}</td>
  <td>{{ line.rate }}</td><td>{{ line.amount }}</td></tr>
  {% endfor %}
</table>{% endif %}
"""

DEFAULT_ORDER_HEADER: Final[str] = """<p>{{ tenant.name }} &mdash; {{ format.title }}</p>"""

DEFAULT_ORDER_FOOTER: Final[str] = (
    """<p>Page generated {{ now()|format_datetime }} &middot; {{ doc.name }}</p>"""
)

DEFAULT_RECEIPT_TEMPLATE: Final[str] = """<h1>{{ tenant.name }}</h1>
<p>Purchase Receipt {{ doc.name }} &mdash; printed {{ now()|format_datetime }}</p>
<table>
  <tr><th>Field</th><th>Value</th></tr>
  <tr><td>Purchase order</td><td>{{ doc.purchase_order }}</td></tr>
  <tr><td>Posting date</td><td>{{ doc.posting_date }}</td></tr>
  <tr><td>Warehouse</td><td>{{ doc.warehouse }}</td></tr>
</table>
{% if doc.lines|default([]) %}<h2>Lines</h2>
<table>
  <tr><th>Item</th><th>Qty</th></tr>
  {% for line in doc.lines %}<tr><td>{{ line.item }}</td><td>{{ line.qty }}</td></tr>
  {% endfor %}
</table>{% endif %}
"""

DEFAULT_RECEIPT_HEADER: Final[str] = """<p>{{ tenant.name }} &mdash; {{ format.title }}</p>"""

DEFAULT_RECEIPT_FOOTER: Final[str] = (
    """<p>Page generated {{ now()|format_datetime }} &middot; {{ doc.name }}</p>"""
)

#: The shipped formats, as Printing's service takes them.
DEFAULT_FORMATS: Final[tuple[dict[str, str], ...]] = (
    {
        "key": "purchasing.purchase_order.standard",
        "entity_key": "purchasing.PurchaseOrder",
        "title": "Standard Purchase Order",
        "template": DEFAULT_ORDER_TEMPLATE,
        "header_html": DEFAULT_ORDER_HEADER,
        "footer_html": DEFAULT_ORDER_FOOTER,
    },
    {
        "key": "purchasing.purchase_receipt.standard",
        "entity_key": "purchasing.PurchaseReceipt",
        "title": "Standard Purchase Receipt",
        "template": DEFAULT_RECEIPT_TEMPLATE,
        "header_html": DEFAULT_RECEIPT_HEADER,
        "footer_html": DEFAULT_RECEIPT_FOOTER,
    },
)


async def ensure_default_formats(connection: Any, *, tenant_id: UUID) -> list[str]:
    """Insert missing purchasing defaults for entities the tenant has.

    Returns the titles that were inserted (empty when everything already
    exists, no supported entity is enabled, or the printing module is
    not installed). Rows are marked ``is_system``: the API refuses to
    delete them (disable or copy).
    """
    service = get_service_registry().optional(FORMATS_SERVICE)
    if service is None:
        return []
    try:
        # A savepoint: this runs inside the enable transaction.
        async with connection.transaction():
            inserted: list[str] = await service.ensure_defaults(
                connection, tenant_id=tenant_id, formats=DEFAULT_FORMATS
            )
    except asyncpg.UndefinedTableError:
        return []
    return inserted
