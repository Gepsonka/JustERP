"""Shared scratch module for platform API tests (issue #177).

Platform suites must not require any business module. This fixture builds
``t99.Widget`` — a neutral entity with the same field set the platform
tests used to borrow from ``crm.Customer`` (required name, email with a
per-tenant unique index, phone, status select with a default, notes) plus
a ``WDG-.#####`` naming series — directly in the ``meta.*`` catalog, the
way ``test_timeline.py`` builds its ``t28`` entities. Each suite calls
:func:`ensure_widget` in its own fixture and :func:`drop_widget` in
teardown, so no business module (and no cross-file shared state) is ever
needed.
"""

from __future__ import annotations

import json

import asyncpg
from erp_core.testing.schema import create_entity_table

SCHEMA = "t99"
ENTITY = "t99.Widget"
TABLE = "t99.widget"
MODULE = "t99"


_COLUMNS = """ALTER TABLE t99.widget
  ADD COLUMN widget_name text NOT NULL,
  ADD COLUMN email text,
  ADD COLUMN phone text,
  ADD COLUMN status text NOT NULL DEFAULT 'Lead'
    CONSTRAINT ck_widget_status CHECK (status IN ('Lead', 'Active', 'Inactive')),
  ADD COLUMN notes text"""

_UNIQUE_INDEX = """CREATE UNIQUE INDEX IF NOT EXISTS uq_widget_tenant_id_email
  ON t99.widget (tenant_id, lower(email))
  WHERE email IS NOT NULL AND deleted_at IS NULL"""

_ENTITY_ROW = """INSERT INTO meta.entity
  (key, module, table_name, label, is_submittable, naming_rule, title_field,
   search_fields, definition)
  VALUES ('t99.Widget', 't99', 't99.widget', 'Widget', FALSE,
    $1::jsonb, 'widget_name', ARRAY['name', 'widget_name', 'email'], $2::jsonb)"""

_NAMING_RULE = json.dumps({"series": "WDG-.#####"})
_DEFINITION = json.dumps(
    {
        "entity": "Widget",
        "fields": [
            {"name": "widget_name", "type": "data", "required": True},
            {"name": "email", "type": "data"},
            {"name": "phone", "type": "data"},
            {
                "name": "status",
                "type": "select",
                "options": {"choices": ["Lead", "Active", "Inactive"]},
                "default": "Lead",
            },
            {"name": "notes", "type": "text"},
        ],
    }
)

_FIELD_ROWS = """INSERT INTO meta.field
  (entity_key, fieldname, module, fieldtype, label, storage,
   options, required, default_val, in_list_view, in_filter)
  VALUES
    ('t99.Widget', 'widget_name', 't99', 'data', 'Widget name', 'column',
     NULL, TRUE, NULL, TRUE, TRUE),
    ('t99.Widget', 'email', 't99', 'data', 'Email', 'column',
     NULL, FALSE, NULL, TRUE, FALSE),
    ('t99.Widget', 'phone', 't99', 'data', 'Phone', 'column',
     NULL, FALSE, NULL, FALSE, FALSE),
    ('t99.Widget', 'status', 't99', 'select', 'Status', 'column',
     $1::jsonb, FALSE, $2::jsonb, TRUE, TRUE),
    ('t99.Widget', 'notes', 't99', 'text', 'Notes', 'column',
     NULL, FALSE, NULL, FALSE, FALSE)"""

_STATUS_OPTIONS = json.dumps({"choices": ["Lead", "Active", "Inactive"]})
_STATUS_DEFAULT = json.dumps("Lead")

_PERMISSION_ROWS = """INSERT INTO meta.permission
  (entity_key, role, permlevel, module,
   can_read, can_write, can_create, can_delete, can_submit, can_cancel, can_export)
  VALUES
    ('t99.Widget', 'Tenant Admin', 0, 't99',
     TRUE, TRUE, TRUE, TRUE, TRUE, TRUE, TRUE),
    ('t99.Widget', 'Sales User', 0, 't99',
     TRUE, TRUE, TRUE, FALSE, FALSE, FALSE, FALSE),
    ('t99.Widget', 'Sales Manager', 0, 't99',
     TRUE, TRUE, TRUE, TRUE, FALSE, FALSE, TRUE)"""


async def ensure_widget(admin: asyncpg.Connection) -> None:
    """Create the ``t99.Widget`` catalog rows, table, and grants."""
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t99")
    await create_entity_table(admin, "t99", "widget")
    await admin.execute(_COLUMNS)
    await admin.execute(_UNIQUE_INDEX)
    await admin.execute(_ENTITY_ROW, _NAMING_RULE, _DEFINITION)
    await admin.execute(_FIELD_ROWS, _STATUS_OPTIONS, _STATUS_DEFAULT)
    await admin.execute(_PERMISSION_ROWS)


async def drop_widget(admin: asyncpg.Connection) -> None:
    """Remove every ``t99.Widget`` catalog row and table."""
    await admin.execute("DELETE FROM meta.permission WHERE entity_key = $1", ENTITY)
    await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", ENTITY)
    await admin.execute("DELETE FROM meta.entity WHERE key = $1", ENTITY)
    await admin.execute("DROP TABLE IF EXISTS t99.widget")


async def delete_widget_rows(admin: asyncpg.Connection, tenant_id: object) -> None:
    """Delete one tenant's widget rows (per-test teardown)."""
    await admin.execute("DELETE FROM t99.widget WHERE tenant_id = $1", tenant_id)


async def enable_modules(admin: asyncpg.Connection, tenant_id: object) -> None:
    """Flag ``t99`` as enabled for the tenant (the kernel needs none).

    Resource routes are unguarded, but navigation, tenant OpenAPI, and the
    module routers only expose enabled modules — without this row the
    scratch entity is invisible there, exactly like a non-enabled module.
    The kernel (``core.Company``) renders regardless (§9.11).
    """
    await admin.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, 't99', 'enabled')",
        tenant_id,
    )


async def disable_modules(admin: asyncpg.Connection, tenant_id: object) -> None:
    """Remove the tenant's module flags (per-test teardown)."""
    await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)


NODE = "t99.Node"
NODE_TABLE = "t99.node"
NODE_MODULE = "t99"


_NODE_COLUMNS = """ALTER TABLE t99.node
  ADD COLUMN title text,
  ADD COLUMN parent uuid"""

_NODE_DEFINITION = json.dumps(
    {
        "entity": "Node",
        "module": "t99",
        "table": "t99.node",
        "label": "Node",
        "tree": {"parent": "parent"},
        "fields": [
            {"name": "title", "type": "data"},
            {"name": "parent", "type": "link", "target": "t99.Node"},
        ],
    }
)

_NODE_FIELD_ROWS = """INSERT INTO meta.field
  (entity_key, fieldname, module, fieldtype, label, storage,
   required, read_only, in_list_view, in_filter)
  VALUES
    ('t99.Node', 'title', 't99', 'data', 'Title', 'column',
     FALSE, FALSE, TRUE, TRUE),
    ('t99.Node', 'parent', 't99', 'link', 'Parent', 'column',
     FALSE, FALSE, FALSE, FALSE)"""

_NODE_PERMISSION_ROWS = """INSERT INTO meta.permission
  (entity_key, role, permlevel, module,
   can_read, can_write, can_create, can_delete, can_submit, can_cancel,
   can_export)
  VALUES
    ('t99.Node', 'Tenant Admin', 0, 't99',
     TRUE, TRUE, TRUE, TRUE, TRUE, TRUE, TRUE),
    ('t99.Node', 'Node Viewer', 0, 't99',
     TRUE, FALSE, FALSE, FALSE, FALSE, FALSE, FALSE)"""


async def ensure_node(admin: asyncpg.Connection) -> None:
    """Create the scratch ``t99.Node`` tree catalog rows, table, and guard.

    A neutral hierarchy (title plus a self-link parent) with the index a
    generated migration gives the parent link.
    """
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t99")
    await create_entity_table(admin, "t99", "node")
    await admin.execute(_NODE_COLUMNS)
    await admin.execute(
        "CREATE INDEX IF NOT EXISTS ix_node_parent ON t99.node (tenant_id, parent, id)"
    )
    await admin.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_submittable, definition)"
        " VALUES ('t99.Node', 't99', 't99.node', 'Node', FALSE, $1::jsonb)",
        _NODE_DEFINITION,
    )
    await admin.execute(_NODE_FIELD_ROWS)
    await admin.execute(_NODE_PERMISSION_ROWS)


async def make_node(admin: asyncpg.Connection, tenant_id: object, title: str) -> str:
    """Insert one node (the type has no naming series) and return its id."""
    return str(
        await admin.fetchval(
            "INSERT INTO t99.node (tenant_id, name, title) VALUES ($1, $2, $2) RETURNING id",
            tenant_id,
            title,
        )
    )


async def drop_node(admin: asyncpg.Connection) -> None:
    """Remove every ``t99.Node`` catalog row and table."""
    await admin.execute("DELETE FROM meta.permission WHERE entity_key = $1", NODE)
    await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", NODE)
    await admin.execute("DELETE FROM meta.entity WHERE key = $1", NODE)
    await admin.execute("DROP TABLE IF EXISTS t99.node")


async def delete_node_rows(admin: asyncpg.Connection, tenant_id: object) -> None:
    """Delete one tenant's node rows (per-test teardown)."""
    await admin.execute("DELETE FROM t99.node WHERE tenant_id = $1", tenant_id)


GAUGE = "t99.Gauge"
GAUGE_LINE = "t99.GaugeLine"


_GAUGE_COLUMNS = """ALTER TABLE t99.gauge
  ADD COLUMN title text,
  ADD COLUMN balance numeric,
  ADD COLUMN secret numeric,
  ADD COLUMN note text,
  ADD COLUMN kind text"""


_GAUGE_LINE_COLUMNS = """ALTER TABLE t99.gauge_line
  ADD COLUMN label text,
  ADD COLUMN weight integer"""

_GAUGE_DEFINITION = json.dumps(
    {
        "entity": "Gauge",
        "fields": [
            {"name": "title", "type": "data"},
            {"name": "balance", "type": "decimal", "read_only": True},
            {"name": "secret", "type": "decimal", "read_only": True, "permlevel": 1},
            {"name": "note", "type": "data", "permlevel": 1},
            {
                "name": "kind",
                "type": "select",
                "read_only": True,
                "options": {"choices": ["k", "z"]},
            },
            {"name": "calc", "type": "computed", "read_only": True},
            {"name": "lines", "type": "table", "target": GAUGE_LINE},
            {
                "name": "locked_lines",
                "type": "table",
                "target": GAUGE_LINE,
                "read_only": True,
            },
            {"name": "photo", "type": "image", "read_only": True},
        ],
    }
)

_GAUGE_LINE_DEFINITION = json.dumps(
    {
        "entity": "GaugeLine",
        "fields": [
            {"name": "label", "type": "data"},
            {"name": "weight", "type": "int", "read_only": True},
        ],
    }
)

_GAUGE_FIELD_ROWS = """INSERT INTO meta.field
  (entity_key, fieldname, module, fieldtype, label, storage,
   read_only, permlevel, in_list_view)
  VALUES
    ('t99.Gauge', 'title', 't99', 'data', 'title', 'column',
     FALSE, 0, TRUE),
    ('t99.Gauge', 'balance', 't99', 'decimal', 'balance', 'column',
     TRUE, 0, TRUE),
    ('t99.Gauge', 'secret', 't99', 'decimal', 'secret', 'column',
     TRUE, 1, FALSE),
    ('t99.Gauge', 'note', 't99', 'data', 'note', 'column',
     FALSE, 1, FALSE),
    ('t99.Gauge', 'kind', 't99', 'select', 'kind', 'column',
     TRUE, 0, FALSE),
    ('t99.Gauge', 'calc', 't99', 'computed', 'calc', 'virtual',
     TRUE, 0, FALSE),
    ('t99.Gauge', 'lines', 't99', 'table', 'lines', 'virtual',
     FALSE, 0, FALSE),
    ('t99.Gauge', 'locked_lines', 't99', 'table', 'locked_lines', 'virtual',
     TRUE, 0, FALSE),
    ('t99.Gauge', 'photo', 't99', 'image', 'photo', 'virtual',
     TRUE, 0, FALSE)"""

_GAUGE_LINE_FIELD_ROWS = """INSERT INTO meta.field
  (entity_key, fieldname, module, fieldtype, label, storage, read_only)
  VALUES
    ('t99.GaugeLine', 'label', 't99', 'data', 'label', 'column', FALSE),
    ('t99.GaugeLine', 'weight', 't99', 'int', 'weight', 'column', TRUE)"""

_GAUGE_PERMISSION_ROWS = """INSERT INTO meta.permission
  (entity_key, role, permlevel, module, can_read, can_write,
   can_create, can_delete, can_submit, can_cancel, can_share)
  VALUES
    ('t99.Gauge', 'Tenant Admin', 0, 't99',
     TRUE, TRUE, TRUE, TRUE, TRUE, TRUE, TRUE),
    ('t99.Gauge', 'Tenant Admin', 1, 't99',
     TRUE, TRUE, FALSE, FALSE, FALSE, FALSE, FALSE),
    ('t99.Gauge', 'Sales User', 0, 't99',
     TRUE, TRUE, TRUE, FALSE, FALSE, FALSE, FALSE),
    ('t99.GaugeLine', 'Tenant Admin', 0, 't99',
     TRUE, TRUE, TRUE, FALSE, FALSE, FALSE, FALSE),
    ('t99.GaugeLine', 'Sales User', 0, 't99',
     TRUE, TRUE, TRUE, FALSE, FALSE, FALSE, FALSE)"""


async def ensure_gauge(admin: asyncpg.Connection) -> None:
    """Create the scratch ``t99.Gauge`` parent/child catalog rows and tables.

    A neutral vehicle for read-only and permlevel rules (issue #274): a
    read-only level-0 scalar (``balance``), a read-only level-1 scalar
    (``secret``), a writable level-1 scalar (``note``), a read-only select
    (``kind``), a computed field (``calc``), a writable table (``lines``),
    a read-only table (``locked_lines``), a read-only image (``photo``),
    and a read-only column on the child (``weight``).
    """
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t99")
    await create_entity_table(admin, "t99", "gauge")
    await admin.execute(_GAUGE_COLUMNS)
    await create_entity_table(admin, "t99", "gauge_line", parent="gauge")
    await admin.execute(_GAUGE_LINE_COLUMNS)
    await admin.execute(
        "INSERT INTO meta.entity (key, module, table_name, label, is_submittable,"
        " naming_rule, title_field, search_fields, definition)"
        " VALUES ('t99.Gauge', 't99', 't99.gauge', 'Gauge', FALSE,"
        " $1::jsonb, 'title', ARRAY['title'], $2::jsonb)",
        json.dumps({"series": "T99G-.#####"}),
        _GAUGE_DEFINITION,
    )
    await admin.execute(
        "INSERT INTO meta.entity (key, module, table_name, label, is_child, definition)"
        " VALUES ('t99.GaugeLine', 't99', 't99.gauge_line', 'Gauge Line', TRUE, $1::jsonb)",
        _GAUGE_LINE_DEFINITION,
    )
    await admin.execute(_GAUGE_FIELD_ROWS)
    await admin.execute(
        "UPDATE meta.field SET options = $1::jsonb"
        " WHERE entity_key = 't99.Gauge' AND fieldname = 'kind'",
        json.dumps({"choices": ["k", "z"]}),
    )
    await admin.execute(_GAUGE_LINE_FIELD_ROWS)
    await admin.execute(_GAUGE_PERMISSION_ROWS)


async def drop_gauge(admin: asyncpg.Connection) -> None:
    """Remove every ``t99.Gauge`` catalog row and table."""
    await admin.execute(
        "DELETE FROM meta.permission WHERE entity_key IN ('t99.Gauge', 't99.GaugeLine')"
    )
    await admin.execute("DELETE FROM meta.field WHERE entity_key IN ('t99.Gauge', 't99.GaugeLine')")
    await admin.execute("DELETE FROM meta.entity WHERE key IN ('t99.Gauge', 't99.GaugeLine')")
    await admin.execute("DROP TABLE IF EXISTS t99.gauge_line")
    await admin.execute("DROP TABLE IF EXISTS t99.gauge")


async def delete_gauge_rows(admin: asyncpg.Connection, tenant_id: object) -> None:
    """Delete one tenant's gauge rows (per-test teardown)."""
    await admin.execute("DELETE FROM t99.gauge_line WHERE tenant_id = $1", tenant_id)
    await admin.execute("DELETE FROM t99.gauge WHERE tenant_id = $1", tenant_id)


async def link_widgets(admin: asyncpg.Connection, tenant_id: object) -> None:
    """``t99.Widget`` -> ``node`` -> ``gauge``, by two custom fields of the tenant.

    The types come from :func:`ensure_widget`, :func:`ensure_node` and
    :func:`ensure_gauge`. Undo with :func:`unlink_widgets`.
    """
    for entity_key, name, target in ((ENTITY, "node", NODE), (NODE, "gauge", GAUGE)):
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'custom_field', $3::jsonb)",
            tenant_id,
            entity_key,
            json.dumps({"name": name, "label": name, "type": "link", "target": target}),
        )


async def unlink_widgets(admin: asyncpg.Connection, tenant_id: object) -> None:
    await admin.execute("DELETE FROM meta.customization WHERE tenant_id = $1", tenant_id)
