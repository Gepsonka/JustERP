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

SCHEMA = "t99"
ENTITY = "t99.Widget"
TABLE = "t99.widget"
MODULE = "t99"

_CREATE_TABLE = "SELECT core.create_entity_table('t99', 'widget', false)"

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
   can_read, can_write, can_create, can_delete, can_submit, can_cancel)
  VALUES
    ('t99.Widget', 'Tenant Admin', 0, 't99',
     TRUE, TRUE, TRUE, TRUE, TRUE, TRUE),
    ('t99.Widget', 'Sales User', 0, 't99',
     TRUE, TRUE, TRUE, FALSE, FALSE, FALSE),
    ('t99.Widget', 'Sales Manager', 0, 't99',
     TRUE, TRUE, TRUE, TRUE, FALSE, FALSE)"""


async def ensure_widget(admin: asyncpg.Connection) -> None:
    """Create the ``t99.Widget`` catalog rows, table, and grants."""
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t99")
    await admin.execute(_CREATE_TABLE)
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

_CREATE_NODE_TABLE = "SELECT core.create_entity_table('t99', 'node', false)"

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
   can_read, can_write, can_create, can_delete, can_submit, can_cancel)
  VALUES
    ('t99.Node', 'Tenant Admin', 0, 't99',
     TRUE, TRUE, TRUE, TRUE, TRUE, TRUE),
    ('t99.Node', 'Node Viewer', 0, 't99',
     TRUE, FALSE, FALSE, FALSE, FALSE, FALSE)"""


async def ensure_node(admin: asyncpg.Connection) -> None:
    """Create the scratch ``t99.Node`` tree catalog rows, table, and guard.

    A neutral hierarchy (title plus a self-link parent) wired with
    ``core.apply_tree_standards`` the way a module migration wires a
    tree table; the sync DDL path is covered by the erp-core suite.
    """
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t99")
    await admin.execute(_CREATE_NODE_TABLE)
    await admin.execute(_NODE_COLUMNS)
    await admin.execute("SELECT core.apply_tree_standards('t99', 'node', 'parent', 32)")
    await admin.execute(
        "INSERT INTO meta.entity"
        " (key, module, table_name, label, is_submittable, definition)"
        " VALUES ('t99.Node', 't99', 't99.node', 'Node', FALSE, $1::jsonb)",
        _NODE_DEFINITION,
    )
    await admin.execute(_NODE_FIELD_ROWS)
    await admin.execute(_NODE_PERMISSION_ROWS)


async def drop_node(admin: asyncpg.Connection) -> None:
    """Remove every ``t99.Node`` catalog row and table."""
    await admin.execute("DELETE FROM meta.permission WHERE entity_key = $1", NODE)
    await admin.execute("DELETE FROM meta.field WHERE entity_key = $1", NODE)
    await admin.execute("DELETE FROM meta.entity WHERE key = $1", NODE)
    await admin.execute("DROP TABLE IF EXISTS t99.node")


async def delete_node_rows(admin: asyncpg.Connection, tenant_id: object) -> None:
    """Delete one tenant's node rows (per-test teardown)."""
    await admin.execute("DELETE FROM t99.node WHERE tenant_id = $1", tenant_id)
