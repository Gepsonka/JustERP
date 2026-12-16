"""Default print formats shipped as module data (issue #51, §1 of scope).

``ensure_default_formats`` is idempotent: it inserts the module formats
a tenant does not already have (matched by ``(entity_key, title)``) and
never touches tenant rows — edited copies and disables survive
upgrades. It only seeds formats for entities that exist for the tenant
(``meta.entity``): printing never depends on another business module, so
the CRM default appears only where CRM is enabled. Enabling CRM later
does not retro-seed; the administrator copies the documented template
(or calls this function) instead.

Other modules ship their own defaults (Sales, Purchasing) and seed them
through the ``printing.formats`` service (:class:`PrintFormatsService`),
so the format and version tables stay Printing's own (issue #348).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Final
from uuid import UUID

__all__ = [
    "DEFAULT_FORMATS",
    "FORMATS_SERVICE",
    "PrintFormatsService",
    "ensure_default_formats",
    "seed_formats",
]

#: Service (and feature) other modules seed their default formats through.
FORMATS_SERVICE: Final = "printing.formats"

#: ``(entity_key, title, template, header, footer)``: one shipped default format.
type DefaultFormat = tuple[str, str, str, str, str]

DEFAULT_CUSTOMER_TEMPLATE: Final[str] = """<h1>{{ tenant.name }}</h1>
<p>Customer record {{ doc.name }} &mdash; printed {{ now()|format_datetime }}</p>
<table>
  <tr><th>Field</th><th>Value</th></tr>
  <tr><td>Name</td><td>{{ doc.customer_name }}</td></tr>
  <tr><td>Email</td><td>{{ doc.email|default('') }}</td></tr>
  <tr><td>Phone</td><td>{{ doc.phone|default('') }}</td></tr>
  <tr><td>Status</td><td>{{ doc.status }}</td></tr>
</table>
{% if doc.notes|default('') %}<h2>Notes</h2><p>{{ doc.notes }}</p>{% endif %}
"""

DEFAULT_CUSTOMER_HEADER: Final[str] = """<p>{{ tenant.name }} &mdash; {{ format.title }}</p>"""

DEFAULT_CUSTOMER_FOOTER: Final[str] = (
    """<p>Page generated {{ now()|format_datetime }} &middot; {{ doc.name }}</p>"""
)

#: ``(entity_key, title, template, header, footer)`` module defaults.
DEFAULT_FORMATS: Final[tuple[tuple[str, str, str, str, str], ...]] = (
    (
        "crm.Customer",
        "Standard Customer",
        DEFAULT_CUSTOMER_TEMPLATE,
        DEFAULT_CUSTOMER_HEADER,
        DEFAULT_CUSTOMER_FOOTER,
    ),
)


async def ensure_default_formats(connection: Any, *, tenant_id: UUID) -> list[str]:
    """Insert this module's missing defaults (see :func:`seed_formats`)."""
    return await seed_formats(connection, tenant_id=tenant_id, formats=DEFAULT_FORMATS)


async def seed_formats(
    connection: Any, *, tenant_id: UUID, formats: Iterable[DefaultFormat]
) -> list[str]:
    """Insert the missing ``formats`` for entities that exist (idempotent).

    Returns the titles that were inserted (empty when everything already
    exists or no listed entity is active). Rows are marked ``is_system``:
    the API refuses to delete them (disable or copy). Each new format
    gets its version 1 row, like a tenant save.
    """
    existing = await connection.fetch(
        "SELECT entity_key, title FROM printing.print_format"
        " WHERE tenant_id = $1 AND deleted_at IS NULL",
        tenant_id,
    )
    have = {(row["entity_key"], row["title"]) for row in existing}
    entity_rows = await connection.fetch(
        "SELECT key FROM meta.entity WHERE is_active AND table_name IS NOT NULL"
    )
    available = {row["key"] for row in entity_rows}
    inserted: list[str] = []
    for entity_key, title, template, header, footer in formats:
        if entity_key not in available or (entity_key, title) in have:
            continue
        row = await connection.fetchrow(
            "INSERT INTO printing.print_format"
            " (tenant_id, name, entity_key, title, template, header_html, footer_html,"
            "  paper_size, orientation, is_default, disabled, is_system, template_version)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, 'A4', 'portrait', true, false, true, 1)"
            " RETURNING id, entity_key, title, template, header_html, footer_html,"
            " paper_size, orientation, template_version",
            tenant_id,
            f"SYS-{entity_key}-{title}",
            entity_key,
            title,
            template,
            header,
            footer,
        )
        assert row is not None
        # Pin version 1 so upgrades and renders share the same history shape
        # as tenant formats (slice 1: every save is a version).
        await connection.execute(
            "INSERT INTO printing.print_format_version"
            " (tenant_id, name, format_id, version_number, entity_key, title,"
            "  template, header_html, footer_html, paper_size, orientation)"
            " VALUES ($1, $2, $3, 1, $4, $5, $6, $7, $8, $9, $10)"
            " ON CONFLICT DO NOTHING",
            tenant_id,
            f"SYSVER-{entity_key}-{title}",
            row["id"],
            entity_key,
            title,
            template,
            header,
            footer,
            "A4",
            "portrait",
        )
        inserted.append(title)
    return inserted


class PrintFormatsService:
    """Registry service behind ``printing.formats``: seed another module's defaults.

    An internal write service for ``on_install``/``on_upgrade`` hooks: it
    inserts system formats for the calling tenant and returns no records.
    """

    async def ensure_defaults(
        self, connection: Any, *, tenant_id: UUID, formats: Iterable[DefaultFormat]
    ) -> list[str]:
        """Insert the missing ``formats`` (see :func:`seed_formats`); returns inserted titles."""
        return await seed_formats(connection, tenant_id=tenant_id, formats=formats)
