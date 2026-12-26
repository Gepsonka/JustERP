"""Default print formats shipped as sales module data (issue #48).

The printing module owns the ``printing.print_format`` table and the
preview API; sales only contributes rows for its own entities through
the ``printing.formats`` service (``ARCHITECTURE.md`` §9.11: sales never
imports the printing package or writes its tables).
:func:`ensure_default_sales_formats` is idempotent: it inserts the
module formats a tenant does not already have (matched by their ``key``,
which never changes) and never touches tenant rows — new titles, edits
and disables survive upgrades. It runs only where the printing module
is installed and enabled for the tenant; elsewhere sales simply
has no print formats (``printing.formats`` is a ``skip`` feature
dependency). Tests call this helper explicitly after enabling both
modules, mirroring the printing suite.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from erp_core.services import get_service_registry

__all__ = ["DEFAULT_FORMATS", "ensure_default_sales_formats"]

#: Printing's format seeding service (and feature).
FORMATS_SERVICE: Final = "printing.formats"

_HEADER: Final[str] = "<p>{{ tenant.name }} &mdash; {{ format.title }}</p>"
_FOOTER: Final[str] = "<p>Page generated {{ now()|format_datetime }} &middot; {{ doc.name }}</p>"

_LINES_TABLE: Final[str] = """<h2>Lines</h2>
<table>
  <tr><th>Item</th><th>Qty</th><th>Rate</th><th>Amount</th></tr>
  {% for line in doc.lines|default([]) %}
  <tr><td>{{ line.item }}</td><td>{{ line.qty }}</td>
      <td>{{ line.rate|default('') }}</td><td>{{ line.amount|default('') }}</td></tr>
  {% endfor %}
</table>"""

_TOTALS_TABLE: Final[str] = """<table>
  <tr><th>Field</th><th>Value</th></tr>
  <tr><td>Subtotal</td><td>{{ doc.subtotal|default('') }}</td></tr>
  <tr><td>Discount</td><td>{{ doc.discount_total|default('') }}</td></tr>
  <tr><td>Tax</td><td>{{ doc.tax_total|default('') }}</td></tr>
  <tr><td>Grand total {{ doc.currency_code|default('') }}</td><td>{{ doc.grand_total }}</td></tr>
</table>"""

QUOTATION_TEMPLATE: Final[str] = (
    """<h1>{{ tenant.name }}</h1>
<p>Quotation {{ doc.name }} &mdash; valid until {{ doc.valid_until }}</p>
<table>
  <tr><th>Field</th><th>Value</th></tr>
  <tr><td>Status</td><td>{{ doc.status }}</td></tr>
  <tr><td>Currency</td><td>{{ doc.currency_code|default('') }}</td></tr>
</table>
"""
    + _LINES_TABLE
    + "\n"
    + _TOTALS_TABLE
    + """
{% if doc.notes|default('') %}<h2>Notes</h2><p>{{ doc.notes }}</p>{% endif %}
"""
)

ORDER_TEMPLATE: Final[str] = (
    """<h1>{{ tenant.name }}</h1>
<p>Sales Order {{ doc.name }} &mdash; ordered {{ doc.order_date }}</p>
<table>
  <tr><th>Field</th><th>Value</th></tr>
  <tr><td>Status</td><td>{{ doc.status }}</td></tr>
  <tr><td>Delivery date</td><td>{{ doc.delivery_date|default('') }}</td></tr>
  <tr><td>Currency</td><td>{{ doc.currency_code|default('') }}</td></tr>
</table>
"""
    + _LINES_TABLE
    + "\n"
    + _TOTALS_TABLE
    + """
{% if doc.notes|default('') %}<h2>Notes</h2><p>{{ doc.notes }}</p>{% endif %}
"""
)

DELIVERY_TEMPLATE: Final[str] = (
    """<h1>{{ tenant.name }}</h1>
<p>Delivery Note {{ doc.name }} &mdash; posted {{ doc.posting_date }}</p>
<table>
  <tr><th>Field</th><th>Value</th></tr>
  <tr><td>Sales order</td><td>{{ doc.sales_order }}</td></tr>
  <tr><td>Currency</td><td>{{ doc.currency_code|default('') }}</td></tr>
</table>
"""
    + _LINES_TABLE
    + "\n"
    + _TOTALS_TABLE
    + """
{% if doc.notes|default('') %}<h2>Notes</h2><p>{{ doc.notes }}</p>{% endif %}
"""
)

#: The shipped formats, as Printing's service takes them.
DEFAULT_FORMATS: Final[tuple[dict[str, str], ...]] = (
    {
        "key": "sales.quotation.standard",
        "entity_key": "sales.Quotation",
        "title": "Standard Quotation",
        "template": QUOTATION_TEMPLATE,
        "header_html": _HEADER,
        "footer_html": _FOOTER,
    },
    {
        "key": "sales.sales_order.standard",
        "entity_key": "sales.SalesOrder",
        "title": "Standard Sales Order",
        "template": ORDER_TEMPLATE,
        "header_html": _HEADER,
        "footer_html": _FOOTER,
    },
    {
        "key": "sales.delivery_note.standard",
        "entity_key": "sales.DeliveryNote",
        "title": "Standard Delivery Note",
        "template": DELIVERY_TEMPLATE,
        "header_html": _HEADER,
        "footer_html": _FOOTER,
    },
)


async def ensure_default_sales_formats(connection: Any, *, tenant_id: UUID) -> list[str]:
    """Insert missing sales defaults for entities the tenant has.

    Returns the titles that were inserted (empty when everything already
    exists, printing is not installed, or printing is not enabled for
    the tenant). Rows are marked ``is_system``: the API refuses to
    delete them (disable or copy).
    """
    enabled = await connection.fetchval(
        "SELECT state FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'printing'",
        tenant_id,
    )
    if enabled != "enabled":
        return []
    service = get_service_registry().optional(FORMATS_SERVICE)
    if service is None:
        return []
    inserted: list[str] = await service.ensure_defaults(
        connection, tenant_id=tenant_id, formats=DEFAULT_FORMATS
    )
    return inserted
