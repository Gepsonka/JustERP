"""Default print formats shipped as sales module data (issue #48).

The printing module owns the ``printing.print_format`` table and the
preview API; sales only contributes rows for its own entities through
that mechanism (``ARCHITECTURE.md`` §9.11: sales never imports the
printing package). :func:`ensure_default_sales_formats` is idempotent:
it inserts the module formats a tenant does not already have (matched
by ``(entity_key, title)``) and never touches tenant rows — edited
copies and disables survive upgrades. It runs only where the printing
module is installed and enabled for the tenant; elsewhere sales simply
has no print formats (``printing.render`` is a ``skip`` feature
dependency). Tests call this helper explicitly after enabling both
modules, mirroring the printing suite.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

import asyncpg

__all__ = ["DEFAULT_FORMATS", "ensure_default_sales_formats"]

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

#: ``(entity_key, title, template, header, footer)`` module defaults.
DEFAULT_FORMATS: Final[tuple[tuple[str, str, str, str, str], ...]] = (
    ("sales.Quotation", "Standard Quotation", QUOTATION_TEMPLATE, _HEADER, _FOOTER),
    ("sales.SalesOrder", "Standard Sales Order", ORDER_TEMPLATE, _HEADER, _FOOTER),
    ("sales.DeliveryNote", "Standard Delivery Note", DELIVERY_TEMPLATE, _HEADER, _FOOTER),
)


async def ensure_default_sales_formats(connection: Any, *, tenant_id: UUID) -> list[str]:
    """Insert missing sales defaults for entities the tenant has.

    Returns the titles that were inserted (empty when everything already
    exists, printing is not installed, or printing is not enabled for
    the tenant). Rows are marked ``is_system``: the API refuses to
    delete them (disable or copy).
    """
    try:
        enabled = await connection.fetchval(
            "SELECT state FROM meta.tenant_module WHERE tenant_id = $1 AND module = 'printing'",
            tenant_id,
        )
    except asyncpg.UndefinedTableError:
        return []
    if enabled != "enabled":
        return []
    try:
        existing = await connection.fetch(
            "SELECT entity_key, title FROM printing.print_format"
            " WHERE tenant_id = $1 AND deleted_at IS NULL",
            tenant_id,
        )
    except asyncpg.UndefinedTableError:
        return []
    have = {(row["entity_key"], row["title"]) for row in existing}
    inserted: list[str] = []
    for entity_key, title, template, header, footer in DEFAULT_FORMATS:
        if (entity_key, title) in have:
            continue
        await connection.execute(
            "INSERT INTO printing.print_format"
            " (tenant_id, name, entity_key, title, template, header_html, footer_html,"
            "  paper_size, orientation, is_default, disabled, is_system, template_version)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, 'A4', 'portrait', true, false, true, 1)",
            tenant_id,
            f"SYS-{entity_key}-{title}",
            entity_key,
            title,
            template,
            header,
            footer,
        )
        inserted.append(title)
    return inserted
