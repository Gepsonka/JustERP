"""Scratch singleton module for settings tests (issue #37).

Never a business module (``ARCHITECTURE.md`` §9.11): a ``t37`` namespace
with a singleton ``t37.Settings`` and a regular ``t37.Ticket`` shared by
the settings API tests and the isolation scenarios. Helpers are
idempotent; callers delete the seeded rows and ``meta.*`` records
afterwards.
"""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from pathlib import Path
from uuid import UUID

import asyncpg
from erp_core.metadata.sync import load_module_metadata, sync_module_metadata

SETTINGS = "t37.Settings"
TICKET = "t37.Ticket"
MODULE = "t37"


def _link_dir(link: Path, target: Path) -> None:
    """Symlink ``target`` at ``link``, or copy it where symlinks need privileges (Windows)."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        shutil.copytree(target, link)


def write_module(root: Path) -> None:
    """Write a ``modules/t37`` fixture tree under ``root`` (real schemas linked)."""
    _link_dir(root / "schemas", Path(__file__).resolve().parents[3] / "schemas")
    module_dir = root / "modules" / MODULE
    entities_dir = module_dir / "metadata" / "entities"
    entities_dir.mkdir(parents=True)
    (module_dir / "module.yaml").write_text(
        "name: t37\ntitle: Scratch settings fixtures\nversion: 0.0.1\n"
    )
    (entities_dir / "settings.yaml").write_text(
        "entity: Settings\n"
        "module: t37\n"
        "table: t37.settings\n"
        "label: T37 Settings\n"
        "singleton: true\n"
        "naming:\n"
        "  series: T37-SETTINGS\n"
        "fields:\n"
        "  - name: mode\n"
        "    type: text\n"
        "    label: Mode\n"
        "    default: auto\n"
        "  - name: max_open\n"
        "    type: int\n"
        "    label: Max open\n"
        "    default: 5\n"
        "  - name: note\n"
        "    type: text\n"
        "    label: Note\n"
    )
    (entities_dir / "ticket.yaml").write_text(
        "entity: Ticket\n"
        "module: t37\n"
        "table: t37.ticket\n"
        "label: T37 Ticket\n"
        "naming:\n"
        "  series: TKT-.#####\n"
        "fields:\n"
        "  - name: title\n"
        "    type: text\n"
        "    label: Title\n"
        "    required: true\n"
    )
    (module_dir / "metadata" / "permissions.yaml").write_text(
        "permissions:\n"
        "  - entity: t37.Settings\n"
        "    role: Tenant Admin\n"
        "    permlevel: 0\n"
        "    read: true\n"
        "    write: true\n"
        "    create: true\n"
        "    delete: true\n"
        "    submit: false\n"
        "    cancel: false\n"
        "    export: false\n"
        "    print: false\n"
        "  - entity: t37.Ticket\n"
        "    role: Tenant Admin\n"
        "    permlevel: 0\n"
        "    read: true\n"
        "    write: true\n"
        "    create: true\n"
        "    delete: true\n"
        "    submit: false\n"
        "    cancel: false\n"
        "    export: false\n"
        "    print: false\n"
    )


async def create_tables(admin: asyncpg.Connection) -> None:
    """Create the scratch tables and the singleton uniqueness index."""
    await admin.execute("CREATE SCHEMA IF NOT EXISTS t37")
    await admin.execute("SELECT core.create_entity_table('t37', 'settings', false)")
    await admin.execute(
        "ALTER TABLE t37.settings ADD COLUMN IF NOT EXISTS mode text,"
        " ADD COLUMN IF NOT EXISTS max_open integer,"
        " ADD COLUMN IF NOT EXISTS note text"
    )
    await admin.execute("SELECT core.make_singleton('t37', 'settings')")
    await admin.execute("SELECT core.create_entity_table('t37', 'ticket', false)")
    await admin.execute("ALTER TABLE t37.ticket ADD COLUMN IF NOT EXISTS title text")


async def sync_metadata(admin: asyncpg.Connection, root: Path) -> None:
    """Sync the scratch module; asserts the singleton flag round-trips."""
    metadata = load_module_metadata(MODULE, repo_root=root)
    assert {entity.key for entity in metadata.entities} == {SETTINGS, TICKET}
    settings = next(entity for entity in metadata.entities if entity.key == SETTINGS)
    assert settings.is_singleton is True
    await sync_module_metadata(MODULE, conn=admin, repo_root=root)


async def delete_rows(admin: asyncpg.Connection, tenants: Sequence[UUID]) -> None:
    """Delete scratch business rows plus engine side effects, tenant-scoped."""
    for table in (
        "t37.ticket",
        "t37.settings",
        "core.naming_counter",
        "events.outbox",
        "audit.change_log",
    ):
        for tenant_id in tenants:
            await admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tenant_id)


async def delete_metadata(admin: asyncpg.Connection) -> None:
    """Delete the scratch module's ``meta.*`` records."""
    await admin.execute("DELETE FROM meta.customization WHERE target = $1", SETTINGS)
    await admin.execute("DELETE FROM meta.customization WHERE target = $1", TICKET)
    await admin.execute("DELETE FROM meta.record_rule WHERE module = 't37'")
    await admin.execute("DELETE FROM meta.permission WHERE module = 't37'")
    await admin.execute("DELETE FROM meta.field WHERE module = 't37'")
    await admin.execute("DELETE FROM meta.entity WHERE module = 't37'")
    await admin.execute("DELETE FROM meta.installed_module WHERE name = 't37'")
