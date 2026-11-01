"""Default print formats shipped as purchasing module data (issue #49).

``ensure_default_formats`` is idempotent: it inserts the module formats
a tenant does not already have (matched by ``(entity_key, title)``) and
never touches tenant rows — edited copies and disables survive
upgrades. It follows the printing module's mechanism
(``erp_printing.fixtures``): rows are marked ``is_system`` and named
``SYS-<entity>-<title>`` the same way, so the print editor treats them
like any shipped default. A missing printing table (module not
installed) reads as skip — purchasing degrades through ``uses`` with
``printing.render``, never as a failure.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

import asyncpg

__all__ = ["DEFAULT_FORMATS", "ensure_default_formats"]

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

#: ``(entity_key, title, template, header, footer)`` module defaults.
DEFAULT_FORMATS: Final[tuple[tuple[str, str, str, str, str], ...]] = (
    (
        "purchasing.PurchaseOrder",
        "Standard Purchase Order",
        DEFAULT_ORDER_TEMPLATE,
        DEFAULT_ORDER_HEADER,
        DEFAULT_ORDER_FOOTER,
    ),
    (
        "purchasing.PurchaseReceipt",
        "Standard Purchase Receipt",
        DEFAULT_RECEIPT_TEMPLATE,
        DEFAULT_RECEIPT_HEADER,
        DEFAULT_RECEIPT_FOOTER,
    ),
)


async def ensure_default_formats(connection: Any, *, tenant_id: UUID) -> list[str]:
    """Insert missing purchasing defaults for entities the tenant has.

    Returns the titles that were inserted (empty when everything already
    exists, no supported entity is enabled, or the printing module is
    not installed). Rows are marked ``is_system``: the API refuses to
    delete them (disable or copy).
    """
    try:
        existing = await connection.fetch(
            "SELECT entity_key, title FROM printing.print_format"
            " WHERE tenant_id = $1 AND deleted_at IS NULL",
            tenant_id,
        )
    except asyncpg.UndefinedTableError:
        return []
    have = {(row["entity_key"], row["title"]) for row in existing}
    entity_rows = await connection.fetch(
        "SELECT key FROM meta.entity WHERE is_active AND table_name IS NOT NULL"
    )
    available = {row["key"] for row in entity_rows}
    inserted: list[str] = []
    for entity_key, title, template, header, footer in DEFAULT_FORMATS:
        if entity_key not in available or (entity_key, title) in have:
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
