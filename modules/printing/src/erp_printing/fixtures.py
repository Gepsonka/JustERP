"""Default print formats shipped as module data (issue #51, §1 of scope).

``ensure_default_formats`` is idempotent: it inserts the module formats
a tenant does not already have and never touches the rows it has — new
titles, edits, copies and disables survive upgrades. A shipped format is
known by its ``key``, never by its title or name, which are the tenant's
(issue #454). It only seeds formats for entities that exist for the tenant
(``meta.entity``): printing never depends on another business module, so
the CRM default appears only where CRM is enabled. Enabling CRM later
does not retro-seed; the administrator copies the documented template
(or calls this function) instead.

Other modules ship their own defaults (Sales, Purchasing) and seed them
through the ``printing.formats`` service (:class:`PrintFormatsService`),
so the format and version tables stay Printing's own (issue #348).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Final
from uuid import UUID

from erp_core.sdk import insert_many

from erp_printing.formats import new_format_name
from erp_printing.service import PRINT_FORMAT

__all__ = [
    "DEFAULT_FORMATS",
    "FORMATS_SERVICE",
    "PrintFormatsService",
    "ensure_default_formats",
    "seed_formats",
]

#: Service (and feature) other modules seed their default formats through.
FORMATS_SERVICE: Final = "printing.formats"

#: One shipped format: ``key``, ``entity_key``, ``title``, ``template``,
#: ``header_html`` and ``footer_html``. The key, ``<module>.<document>.<name>``,
#: is for ever: change it, and every tenant gets the format once more.
type DefaultFormat = Mapping[str, str]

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

DEFAULT_FORMATS: Final[tuple[DefaultFormat, ...]] = (
    {
        "key": "printing.customer.standard",
        "entity_key": "crm.Customer",
        "title": "Standard Customer",
        "template": DEFAULT_CUSTOMER_TEMPLATE,
        "header_html": DEFAULT_CUSTOMER_HEADER,
        "footer_html": DEFAULT_CUSTOMER_FOOTER,
    },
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
    they cannot be deleted (disable or copy). A title the tenant already uses
    for the entity gets a number, and a format becomes the default only where
    the tenant has none, so an update changes nothing people print today.
    """
    existing = await connection.fetch(
        "SELECT entity_key, title, shipped_key, is_default FROM printing.print_format"
        " WHERE tenant_id = $1 AND deleted_at IS NULL",
        tenant_id,
    )
    shipped = {row["shipped_key"] for row in existing}
    titles = {(row["entity_key"], row["title"]) for row in existing}
    with_default = {row["entity_key"] for row in existing if row["is_default"]}
    entity_rows = await connection.fetch(
        "SELECT key FROM meta.entity WHERE is_active AND table_name IS NOT NULL"
    )
    available = {row["key"] for row in entity_rows}
    missing: list[dict[str, Any]] = []
    for item in formats:
        entity_key = item["entity_key"]
        if entity_key not in available or item["key"] in shipped:
            continue
        title, number = item["title"], 2
        while (entity_key, title) in titles:
            title, number = f"{item['title']} ({number})", number + 1
        missing.append(
            {
                **{name: item[name] for name in ("template", "header_html", "footer_html")},
                "name": new_format_name(),
                "shipped_key": item["key"],
                "entity_key": entity_key,
                "title": title,
                "is_default": entity_key not in with_default,
                "is_system": True,
            }
        )
        titles.add((entity_key, title))
        with_default.add(entity_key)
    rows = await insert_many(connection, PRINT_FORMAT, missing, tenant_id=tenant_id)
    return [str(row["title"]) for row in rows]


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
