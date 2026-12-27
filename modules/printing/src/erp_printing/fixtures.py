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

Other modules ship their own defaults and seed them through the
``printing.formats`` service (:class:`PrintFormatsService`), so the format and
version tables stay Printing's own (issue #348). Whichever is enabled first,
the tenant gets them: the module calls the service when it is enabled, and
printing asks the modules when it is (:data:`SHIPPED_PREFIX`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Final
from uuid import UUID

import asyncpg
from erp_core.sdk import insert_many
from erp_core.services import get_service_registry

from erp_printing.formats import new_format_name
from erp_printing.layout import document_template
from erp_printing.service import PRINT_FORMAT

__all__ = [
    "DEFAULT_FORMATS",
    "FORMATS_SERVICE",
    "SHIPPED_PREFIX",
    "PrintFormatsService",
    "ensure_default_formats",
    "seed_formats",
]

#: Service (and feature) other modules seed their default formats through.
FORMATS_SERVICE: Final = "printing.formats"

#: A module offers its formats as the service ``print_formats.<module>``, so
#: that a tenant that enables printing later gets them too.
SHIPPED_PREFIX: Final = "print_formats."

#: One shipped format: ``key``, ``entity_key``, ``title`` and either ``layout``
#: (:class:`~erp_printing.layout.Layout`) or ``template``, ``header_html`` and
#: ``footer_html``. The key, ``<module>.<document>.<name>``, is for ever: change
#: it, and every tenant gets the format once more.
type DefaultFormat = Mapping[str, Any]

#: Under every page of a :class:`~erp_printing.layout.Layout` format. The page
#: number and the number of the document stand beside it.
DOCUMENT_FOOTER: Final = (
    '<p class="print-printed-at">{{ texts.printed_at }}: {{ now()|format_datetime }} UTC</p>'
)

DEFAULT_CUSTOMER_TEMPLATE: Final[str] = """<h1>{{ tenant.name }}</h1>
<p>Customer record {{ doc.name }} &mdash; printed {{ now()|format_datetime }}</p>
<table>
  <tr><th>Field</th><th>Value</th></tr>
  <tr><td>Name</td><td>{{ doc.customer_name|default('') }}</td></tr>
  <tr><td>Email</td><td>{{ doc.email|default('') }}</td></tr>
  <tr><td>Phone</td><td>{{ doc.phone|default('') }}</td></tr>
  <tr><td>Status</td><td>{{ doc.status|default('') }}</td></tr>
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
    """Insert the missing defaults of this module and of the tenant's other modules."""
    formats = [*DEFAULT_FORMATS]
    services = get_service_registry()
    offered = services.names(prefix=SHIPPED_PREFIX)
    enabled = await connection.fetch(
        "SELECT module FROM meta.tenant_module WHERE tenant_id = $1 AND state = 'enabled'",
        tenant_id,
    )
    for row in enabled:
        if (name := f"{SHIPPED_PREFIX}{row['module']}") in offered:
            formats += services.optional(name) or ()
    return await seed_formats(connection, tenant_id=tenant_id, formats=formats)


def _texts(item: DefaultFormat) -> dict[str, str]:
    """The template, header and footer of a shipped format."""
    if "layout" not in item:
        return {name: item[name] for name in ("template", "header_html", "footer_html")}
    template = document_template(item["layout"])
    return {"template": template, "header_html": "", "footer_html": DOCUMENT_FOOTER}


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
                **_texts(item),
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
        """Insert the missing ``formats`` (see :func:`seed_formats`); returns inserted titles.

        None where the printing tables are missing: the package is there, but
        the module is not installed.
        """
        try:
            # A savepoint: callers run inside the enable transaction.
            async with connection.transaction():
                return await seed_formats(connection, tenant_id=tenant_id, formats=formats)
        except asyncpg.UndefinedTableError:
            return []
