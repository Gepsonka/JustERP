"""YAML metadata sync tests (ARCHITECTURE.md §9.5, issue #7).

Pure loader tests run everywhere; tests that touch meta.* need a live local
database and are marked @pytest.mark.db.
"""

from __future__ import annotations

import os
from pathlib import Path

import asyncpg
import pytest
from erp_core.metadata.sync import (
    MetadataValidationError,
    load_module_metadata,
    sync_module_metadata,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


def _database_url() -> str:
    return os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres")


async def _connect() -> asyncpg.Connection:
    try:
        return await asyncpg.connect(_database_url())
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"no live database: {exc}")


def test_load_core_company() -> None:
    metadata = load_module_metadata("core", REPO_ROOT)
    assert metadata.module == "core"
    assert metadata.version == "0.1.0"
    assert [entity.key for entity in metadata.entities] == ["core.Comment", "core.Company"]
    entity = metadata.entities[1]
    assert entity.table_name == "core.company"
    assert entity.label == "Company"
    assert {item.fieldname for item in metadata.fields} == {
        "company_name",
        "country",
        "reference_entity",
        "reference_id",
        "body",
        "mentions",
    }
    assert metadata.views == ()


def _make_module(tmp_path: Path, name: str) -> Path:
    """Create modules/<name>/ under tmp_path with the real schemas linked in."""
    module_dir = tmp_path / "modules" / name
    (module_dir / "metadata" / "entities").mkdir(parents=True)
    (tmp_path / "schemas").symlink_to(REPO_ROOT / "schemas", target_is_directory=True)
    (module_dir / "module.yaml").write_text(f"name: {name}\nversion: 0.1.0\n")
    return module_dir


def test_load_rejects_unknown_module(tmp_path: Path) -> None:
    with pytest.raises(Exception, match="no such module"):
        load_module_metadata("nope", tmp_path)


def test_load_rejects_mismatched_entity_module(tmp_path: Path) -> None:
    module_dir = _make_module(tmp_path, "testmod")
    (module_dir / "metadata" / "entities" / "thing.yaml").write_text(
        "entity: Thing\nmodule: other\ntable: testmod.thing\nlabel: Thing\n"
    )
    with pytest.raises(MetadataValidationError, match="does not match"):
        load_module_metadata("testmod", tmp_path)


def test_load_rejects_view_for_unknown_entity(tmp_path: Path) -> None:
    module_dir = _make_module(tmp_path, "testmod")
    (module_dir / "metadata" / "views").mkdir(parents=True)
    (module_dir / "metadata" / "entities" / "thing.yaml").write_text(
        "entity: Thing\nmodule: testmod\ntable: testmod.thing\nlabel: Thing\n"
    )
    (module_dir / "metadata" / "views" / "thing.form.yaml").write_text(
        "view: Thing.form\nentity: testmod.Missing\ntype: form\nlayout: []\n"
    )
    with pytest.raises(MetadataValidationError, match="unknown entity"):
        load_module_metadata("testmod", tmp_path)


@pytest.mark.db
async def test_sync_core_populates_company() -> None:
    conn = await _connect()
    try:
        result = await sync_module_metadata("core", conn=conn, repo_root=REPO_ROOT)
        assert result.entities == 2
        assert result.fields == 6
        row = await conn.fetchrow(
            "select key, table_name, label, is_active from meta.entity where key = $1",
            "core.Company",
        )
        assert row is not None
        assert (row["table_name"], row["label"], row["is_active"]) == (
            "core.company",
            "Company",
            True,
        )
        names = {
            r["fieldname"]
            for r in await conn.fetch(
                "select fieldname from meta.field where entity_key = $1", "core.Company"
            )
        }
        assert names == {"company_name", "country"}
        installed = await conn.fetchrow(
            "select version, state from meta.installed_module where name = $1", "core"
        )
        assert installed is not None and installed["state"] == "installed"
    finally:
        await conn.close()


@pytest.mark.db
async def test_sync_is_idempotent() -> None:
    conn = await _connect()
    try:
        first = await sync_module_metadata("core", conn=conn, repo_root=REPO_ROOT)
        second = await sync_module_metadata("core", conn=conn, repo_root=REPO_ROOT)
        assert second.changed is False
        assert second.version == first.version
        count = await conn.fetchval("select count(*) from meta.entity where module = $1", "core")
        assert count is not None and int(count) == 2
    finally:
        await conn.close()


@pytest.mark.db
async def test_sync_flags_removed_fields(tmp_path: Path) -> None:
    module_dir = _make_module(tmp_path, "testmod")
    entity_yaml = module_dir / "metadata" / "entities" / "thing.yaml"
    entity_yaml.write_text(
        "entity: Thing\nmodule: testmod\ntable: testmod.thing\nlabel: Thing\n"
        "fields:\n  - name: keep_me\n    type: text\n  - name: drop_me\n    type: text\n"
    )
    conn = await _connect()
    try:
        first = await sync_module_metadata("testmod", conn=conn, repo_root=tmp_path)
        assert first.changed is True
        entity_yaml.write_text(
            "entity: Thing\nmodule: testmod\ntable: testmod.thing\nlabel: Thing\n"
            "fields:\n  - name: keep_me\n    type: text\n"
        )
        second = await sync_module_metadata("testmod", conn=conn, repo_root=tmp_path)
        assert second.changed is True
        assert second.deactivated_fields == 1
        assert second.version == first.version + 1
        active = {
            r["fieldname"]
            for r in await conn.fetch(
                "select fieldname from meta.field where entity_key = $1 and is_active",
                "testmod.Thing",
            )
        }
        assert active == {"keep_me"}
        # The dropped row is flagged, never deleted.
        assert (
            await conn.fetchval(
                "select count(*) from meta.field"
                " where entity_key = $1 and fieldname = 'drop_me' and not is_active",
                "testmod.Thing",
            )
            == 1
        )
        third = await sync_module_metadata("testmod", conn=conn, repo_root=tmp_path)
        assert third.changed is False
    finally:
        await conn.execute("delete from meta.field where module = 'testmod'")
        await conn.execute("delete from meta.entity where module = 'testmod'")
        await conn.execute("delete from meta.installed_module where name = 'testmod'")
        await conn.close()


def _write_order_module(module_dir: Path, *fields: str) -> None:
    fields_yaml = "\n".join(f"    - {item}" for item in fields)
    (module_dir / "metadata" / "entities" / "order.yaml").write_text(
        "entity: Order\n"
        "module: testmod\n"
        "table: testmod.order\n"
        "label: Order\n"
        "fields:\n"
        f"{fields_yaml}\n"
    )


def test_load_accepts_table_field_with_target(tmp_path: Path) -> None:
    module_dir = _make_module(tmp_path, "testmod")
    (module_dir / "metadata" / "entities" / "line.yaml").write_text(
        "entity: Line\nmodule: testmod\ntable: testmod.line\nlabel: Line\n"
        "is_child: true\nfields:\n"
        "    - { name: item_code, type: data }\n"
    )
    _write_order_module(
        module_dir,
        "{ name: title, type: data }",
        "{ name: lines, type: table, target: testmod.Line, storage: virtual }",
    )
    metadata = load_module_metadata("testmod", tmp_path)
    assert [entity.key for entity in metadata.entities] == ["testmod.Line", "testmod.Order"]
    line = next(entity for entity in metadata.entities if entity.key == "testmod.Line")
    assert line.is_child is True
    order_fields = [item for item in metadata.fields if item.entity_key == "testmod.Order"]
    assert {item.fieldname: item.storage for item in order_fields} == {
        "title": "column",
        "lines": "virtual",
    }


def test_load_rejects_table_field_without_target(tmp_path: Path) -> None:
    module_dir = _make_module(tmp_path, "testmod")
    _write_order_module(module_dir, "{ name: lines, type: table, storage: virtual }")
    with pytest.raises(MetadataValidationError, match="needs a 'target'"):
        load_module_metadata("testmod", tmp_path)


def test_load_rejects_table_field_with_column_storage(tmp_path: Path) -> None:
    module_dir = _make_module(tmp_path, "testmod")
    _write_order_module(
        module_dir, "{ name: lines, type: table, target: testmod.Line, storage: column }"
    )
    with pytest.raises(MetadataValidationError, match="'storage' must be 'virtual'"):
        load_module_metadata("testmod", tmp_path)
