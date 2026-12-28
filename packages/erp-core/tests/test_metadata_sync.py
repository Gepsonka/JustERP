"""YAML metadata sync tests (ARCHITECTURE.md §9.5, issue #7).

Pure loader tests run everywhere; tests that touch meta.* need a live local
database and are marked @pytest.mark.db.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import asyncpg
import pytest
from erp_core.metadata.sync import (
    MetadataValidationError,
    load_module_metadata,
    sync_module_metadata,
)
from erp_core.testing import record_published
from erp_core.testing.schema import create_entity_table

REPO_ROOT = Path(__file__).resolve().parents[3]


def _link_dir(link: Path, target: Path) -> None:
    """Symlink ``target`` at ``link``, or copy it where symlinks need privileges (Windows)."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        shutil.copytree(target, link)


def _database_url() -> str:
    return os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")


async def _connect() -> asyncpg.Connection:
    try:
        return await asyncpg.connect(_database_url())
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"no live database: {exc}")


def test_load_kernel_company() -> None:
    from erp_core.kernel.sync import load_kernel_metadata

    metadata = load_kernel_metadata()
    assert metadata.module == "core"
    assert metadata.version == "0.1.0"
    assert [entity.key for entity in metadata.entities] == [
        "core.Comment",
        "core.Company",
        "core.TaxSettings",
        "core.UserViewSettings",
    ]
    entity = metadata.entities[1]
    assert entity.table_name == "core.company"
    assert entity.label == "Company"
    assert {item.fieldname for item in metadata.fields} == {
        "company_name",
        "country",
        "language",
        "currency",
        "time_zone",
        "address_line1",
        "address_line2",
        "postal_code",
        "city",
        "tax_id",
        "vat_id",
        "registration_number",
        "email",
        "phone",
        "website",
        "reference_entity",
        "reference_id",
        "body",
        "mentions",
        "edited_at",
        "entity_key",
        "user_id",
        "view_type",
        "provider",
        "settings",
    }
    assert [view.key for view in metadata.views] == ["core.Company.form", "core.TaxSettings.form"]


def test_every_field_of_the_company_is_on_its_form() -> None:
    from erp_core.kernel.sync import load_kernel_metadata

    metadata = load_kernel_metadata()
    (form,) = [view for view in metadata.views if view.key == "core.Company.form"]
    on_form = {
        child["field"]["field"] for node in json.loads(form.layout) for child in node["children"]
    }
    company = {field.fieldname for field in metadata.fields if field.entity_key == "core.Company"}
    assert on_form == company


def _make_module(tmp_path: Path, name: str) -> Path:
    """Create modules/<name>/ under tmp_path with the real schemas linked in."""
    module_dir = tmp_path / "modules" / name
    (module_dir / "metadata" / "entities").mkdir(parents=True)
    _link_dir(tmp_path / "schemas", REPO_ROOT / "schemas")
    (module_dir / "module.yaml").write_text(f"name: {name}\nversion: 0.1.0\n")
    return module_dir


def test_load_rejects_unknown_module(tmp_path: Path) -> None:
    with pytest.raises(Exception, match="no such module"):
        load_module_metadata("nope", tmp_path)


def test_load_rejects_mismatched_entity_module(tmp_path: Path) -> None:
    module_dir = _make_module(tmp_path, "testmod")
    (module_dir / "metadata" / "entities" / "thing.yaml").write_text(
        "entity: Thing\nmodule: other\ntable: testmod.thing\nlabel: Thing\nfields: []\n"
    )
    with pytest.raises(MetadataValidationError, match=r"must be 'testmod\.<name>'"):
        load_module_metadata("testmod", tmp_path)


@pytest.mark.parametrize(
    ("line", "roles", "accepted"),
    [
        ("", ["Tenant Admin", "System Manager"], False),
        ("people_only: true\n", ["Tenant Admin"], True),
        ("people_only: false\n", ["Tenant Admin"], True),
        ("", ["Tenant Admin", "Sales User"], True),
        ("singleton: true\n", ["Tenant Admin"], True),
        ("is_child: true\n", ["Tenant Admin"], True),
        ("", [], True),
    ],
)
def test_types_only_administrators_write_say_who_may_use_them(
    tmp_path: Path, line: str, roles: list[str], accepted: bool
) -> None:
    """Such a type may configure the system, so nobody forgets service accounts."""
    module_dir = _make_module(tmp_path, "testmod")
    (module_dir / "metadata" / "entities" / "thing.yaml").write_text(
        f"entity: Thing\nmodule: testmod\ntable: testmod.thing\nlabel: Thing\nfields: []\n{line}"
    )
    grants = [{"entity": "testmod.Thing", "role": role, "write": True} for role in roles]
    # Whoever only reads changes nothing about the question.
    grants.append({"entity": "testmod.Thing", "role": "All", "read": True})
    (module_dir / "metadata" / "permissions.yaml").write_text(json.dumps({"permissions": grants}))
    if accepted:
        assert load_module_metadata("testmod", tmp_path).entities
        return
    with pytest.raises(MetadataValidationError, match=r"testmod\.Thing.*people_only"):
        load_module_metadata("testmod", tmp_path)


def test_load_rejects_view_for_unknown_entity(tmp_path: Path) -> None:
    module_dir = _make_module(tmp_path, "testmod")
    (module_dir / "metadata" / "views").mkdir(parents=True)
    (module_dir / "metadata" / "entities" / "thing.yaml").write_text(
        "entity: Thing\nmodule: testmod\ntable: testmod.thing\nlabel: Thing\nfields: []\n"
    )
    (module_dir / "metadata" / "views" / "thing.form.yaml").write_text(
        "view: Thing.form\nentity: testmod.Missing\ntype: form\nlayout: []\n"
    )
    with pytest.raises(MetadataValidationError, match="unknown entity"):
        load_module_metadata("testmod", tmp_path)


@pytest.mark.db
async def test_sync_kernel_populates_company() -> None:
    from erp_core.kernel.sync import sync_kernel_metadata

    conn = await _connect()
    try:
        result = await sync_kernel_metadata(conn=conn, repo_root=REPO_ROOT)
        assert result.entities == 4
        assert result.fields == 25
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
        assert names == {
            *("company_name", "country", "language", "currency", "time_zone"),
            *("address_line1", "address_line2", "postal_code", "city"),
            *("tax_id", "vat_id", "registration_number", "email", "phone", "website"),
        }
        installed = await conn.fetchrow(
            "select version, state from meta.installed_module where name = $1", "core"
        )
        assert installed is None  # the kernel never writes installed_module.
    finally:
        await conn.close()


@pytest.mark.db
async def test_sync_is_idempotent() -> None:
    from erp_core.kernel.sync import sync_kernel_metadata

    conn = await _connect()
    try:
        first = await sync_kernel_metadata(conn=conn, repo_root=REPO_ROOT)
        second = await sync_kernel_metadata(conn=conn, repo_root=REPO_ROOT)
        assert second.changed is False
        assert second.version == first.version
        count = await conn.fetchval("select count(*) from meta.entity where module = $1", "core")
        assert count is not None
        assert int(count) == 4
    finally:
        await conn.close()


@pytest.mark.db
async def test_sync_flags_removed_fields(tmp_path: Path) -> None:
    module_dir = _make_module(tmp_path, "testmod")
    entity_yaml = module_dir / "metadata" / "entities" / "thing.yaml"
    entity_yaml.write_text(
        "entity: Thing\nmodule: testmod\ntable: testmod.thing\nlabel: Thing\nfields: []\n"
        "fields:\n  - name: keep_me\n    type: text\n  - name: drop_me\n    type: text\n"
    )
    conn = await _connect()
    try:
        async with record_published(_database_url(), "meta_changed") as published:
            first = await sync_module_metadata("testmod", conn=conn, repo_root=tmp_path)
            # One message for the whole sync, after its commit: the catalogue
            # rows and the module merge into "evict everything" (issue #361).
            evict_all = {"tenant_id": None, "entity_key": None, "module": None}
            await published.wait_for(lambda message: message.json() == evict_all)
            assert len(await published.settle()) == 1
        assert first.changed is True
        entity_yaml.write_text(
            "entity: Thing\nmodule: testmod\ntable: testmod.thing\nlabel: Thing\nfields: []\n"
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


def test_load_refuses_a_record_rule_for_a_right_no_rule_filters(tmp_path: Path) -> None:
    """``apply_to: [export]`` would be stored and never applied (issue #512)."""
    module_dir = _make_module(tmp_path, "testmod")
    (module_dir / "metadata" / "entities" / "thing.yaml").write_text(
        "entity: Thing\nmodule: testmod\ntable: testmod.thing\nlabel: Thing\nfields: []\n"
    )
    rules = module_dir / "metadata" / "record_rules.yaml"
    rule = (
        "record_rules:\n  - entity: testmod.Thing\n    roles: [Keeper]\n"
        "    apply_to: [%s]\n    filter: {owner_id: {eq: 1}}\n"
    )
    rules.write_text(rule % "read, export")
    with pytest.raises(MetadataValidationError, match="apply_to"):
        load_module_metadata("testmod", tmp_path)
    rules.write_text(rule % "read, write")
    assert load_module_metadata("testmod", tmp_path).record_rules[0].apply_to == ("read", "write")


@pytest.mark.db
async def test_sync_deactivates_removed_permissions_and_record_rules(tmp_path: Path) -> None:
    """Removing a permission or record rule from YAML deactivates its row (issue #169)."""
    module = "sync169mod"
    module_dir = _make_module(tmp_path, module)
    (module_dir / "metadata" / "entities" / "widget.yaml").write_text(
        f"entity: Widget\nmodule: {module}\ntable: {module}.widget\nlabel: Widget\n"
        "fields:\n  - name: title\n    type: data\n"
    )
    keeper_perm = (
        f"  - entity: {module}.Widget\n    role: Keeper\n    read: true\n    write: true\n"
    )
    watcher_perm = f"  - entity: {module}.Widget\n    role: Watcher\n    read: true\n"
    keeper_rule = (
        f"  - entity: {module}.Widget\n    roles: [Keeper]\n    apply_to: [read]\n"
        "    filter: {country: {eq: DE}}\n"
    )
    watcher_rule = (
        f"  - entity: {module}.Widget\n    roles: [Watcher]\n    apply_to: [read]\n"
        "    filter: {country: {eq: FR}}\n"
    )
    perms_yaml = module_dir / "metadata" / "permissions.yaml"
    rules_yaml = module_dir / "metadata" / "record_rules.yaml"
    perms_yaml.write_text("permissions:\n" + keeper_perm + watcher_perm)
    rules_yaml.write_text("record_rules:\n" + keeper_rule + watcher_rule)
    conn = await _connect()
    try:
        first = await sync_module_metadata(module, conn=conn, repo_root=tmp_path)
        assert (first.permissions, first.record_rules) == (2, 2)
        assert first.deactivated_permissions == 0
        assert first.deactivated_record_rules == 0

        perms_yaml.write_text("permissions:\n" + keeper_perm)
        rules_yaml.write_text("record_rules:\n" + keeper_rule)
        second = await sync_module_metadata(module, conn=conn, repo_root=tmp_path)
        assert second.changed is True
        assert (second.permissions, second.record_rules) == (1, 1)
        assert second.deactivated_permissions == 1
        assert second.deactivated_record_rules == 1
        perm_state = {
            record["role"]: bool(record["is_active"])
            for record in await conn.fetch(
                "select role, is_active from meta.permission where module = $1", module
            )
        }
        assert perm_state == {"Keeper": True, "Watcher": False}
        active_filters = {
            json.dumps(json.loads(record["filter"]), sort_keys=True)
            for record in await conn.fetch(
                "select filter from meta.record_rule where module = $1 and is_active", module
            )
        }
        assert active_filters == {json.dumps({"country": {"eq": "DE"}}, sort_keys=True)}
        inactive_filter = await conn.fetchval(
            "select filter::text from meta.record_rule where module = $1 and not is_active",
            module,
        )
        assert json.loads(str(inactive_filter)) == {"country": {"eq": "FR"}}

        third = await sync_module_metadata(module, conn=conn, repo_root=tmp_path)
        assert third.changed is False
        assert third.deactivated_permissions == 0
        assert third.deactivated_record_rules == 0

        # Re-adding a removed permission re-activates its row instead of inserting.
        perms_yaml.write_text("permissions:\n" + keeper_perm + watcher_perm)
        fourth = await sync_module_metadata(module, conn=conn, repo_root=tmp_path)
        assert fourth.changed is True
        assert fourth.permissions == 2
        assert fourth.deactivated_permissions == 0
        assert (
            await conn.fetchval(
                "select count(*) from meta.permission where module = $1 and is_active",
                module,
            )
            == 2
        )
    finally:
        await conn.execute("delete from meta.permission where module = 'sync169mod'")
        await conn.execute("delete from meta.record_rule where module = 'sync169mod'")
        await conn.execute("delete from meta.field where module = 'sync169mod'")
        await conn.execute("delete from meta.entity where module = 'sync169mod'")
        await conn.execute("delete from meta.installed_module where name = 'sync169mod'")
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


@pytest.mark.parametrize(
    ("table", "column", "message"),
    [
        ("lines", "{ id: c, field: item_code, width: 220 }", None),
        ("lines", "{ id: c, field: item_cod }", "'item_cod' below 'lines': 'testmod.Line' has no"),
        ("lines", "{ id: c }", "None below 'lines': 'testmod.Line' has no such field"),
        ("lines", "{ id: c, field: item_code, width: '220' }", "'width' must be .* not '220'"),
        ("lines", "{ id: c, field: item_code, width: 0 }", "'width' must be .* not 0"),
        ("lines", "{ id: c, field: item_code, width: true }", "'width' must be .* not True"),
        ("title", "{ id: c, field: item_code }", "'title' is no table field of 'testmod.Order'"),
        ("line", "{ id: c, field: item_code }", "'line' is no table field of 'testmod.Order'"),
    ],
)
def test_load_checks_the_columns_a_form_chooses(
    tmp_path: Path, table: str, column: str, message: str | None
) -> None:
    module_dir = _make_module(tmp_path, "testmod")
    (module_dir / "metadata" / "views").mkdir(parents=True)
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
    (module_dir / "metadata" / "views" / "order.form.yaml").write_text(
        "view: Order.form\nentity: Order\ntype: form\nlayout:\n"
        "  - section: { id: s }\n    children:\n"
        f"      - field: {{ id: f, field: {table} }}\n"
        f"        children: [{{ column: {column} }}]\n"
    )
    if message is None:
        assert len(load_module_metadata("testmod", tmp_path).views) == 1
        return
    with pytest.raises(MetadataValidationError, match=message):
        load_module_metadata("testmod", tmp_path)


UUID_FIELD = "type: data, column: { type: uuid }"
LINE_OF = "line_of: { document: source, entity: other.Line }"


@pytest.mark.parametrize(
    ("line", "header", "message"),
    [
        (f"{UUID_FIELD}, {LINE_OF}", "type: link, target: other.Doc", None),
        (
            f"{UUID_FIELD}, {LINE_OF}",
            "type: data, column: { type: uuid }",
            None,
        ),
        (f"type: data, {LINE_OF}", "type: link, target: other.Doc", "needs a 'data' field with"),
        (
            f"type: link, target: other.Line, {LINE_OF}",
            "type: data",
            "not possible for the type 'link'",
        ),
        (f"{UUID_FIELD}, {LINE_OF}", "type: data", "names 'source'"),
    ],
)
def test_load_checks_the_line_of_another_document(
    tmp_path: Path, line: str, header: str, message: str | None
) -> None:
    module_dir = _make_module(tmp_path, "testmod")
    (module_dir / "metadata" / "entities" / "line.yaml").write_text(
        "entity: Line\nmodule: testmod\ntable: testmod.line\nlabel: Line\n"
        "is_child: true\nfields:\n"
        f"    - {{ name: source_line, {line} }}\n"
    )
    _write_order_module(
        module_dir,
        f"{{ name: source, {header} }}",
        "{ name: lines, type: table, target: testmod.Line, storage: virtual }",
    )
    if message is None:
        assert len(load_module_metadata("testmod", tmp_path).entities) == 2
        return
    with pytest.raises(MetadataValidationError, match=message):
        load_module_metadata("testmod", tmp_path)


def test_load_rejects_the_line_of_another_document_outside_rows(tmp_path: Path) -> None:
    module_dir = _make_module(tmp_path, "testmod")
    _write_order_module(module_dir, f"{{ name: source_line, {UUID_FIELD}, {LINE_OF} }}")
    with pytest.raises(MetadataValidationError, match="'line_of' is for child entities"):
        load_module_metadata("testmod", tmp_path)


@pytest.mark.parametrize(
    ("amount", "code", "message"),
    [
        ("type: currency, options: { currency_field: code }", "type: data", None),
        (
            "type: decimal, options: { currency_field: code }",
            "type: select, options: { choices: [EUR] }",
            None,
        ),
        ("type: currency, options: { company_currency: true }", "type: data", None),
        ("type: currency", "type: data", None),
        (
            "type: currency, options: { currency_field: kode }",
            "type: data",
            "names 'kode', which is no text field of testmod",
        ),
        (
            "type: currency, options: { currency_field: code }",
            "type: link, target: other.Doc",
            "names 'code', which is no text field of testmod",
        ),
        (
            "type: int, options: { currency_field: code }",
            "type: data",
            "not possible for the type 'int'",
        ),
        ("type: currency, options: { currency_field: [code] }", "type: data", "currency_field"),
        (
            "type: currency, options: { currency_field: code, company_currency: true }",
            "type: data",
            "exclude each other",
        ),
        (
            "type: currency, options: { currency_field: parent.code }",
            "type: data",
            "is for child entities",
        ),
    ],
)
def test_load_checks_the_currency_of_an_amount(
    tmp_path: Path, amount: str, code: str, message: str | None
) -> None:
    module_dir = _make_module(tmp_path, "testmod")
    _write_order_module(module_dir, f"{{ name: total, {amount} }}", f"{{ name: code, {code} }}")
    if message is None:
        assert len(load_module_metadata("testmod", tmp_path).entities) == 1
        return
    with pytest.raises(MetadataValidationError, match=message):
        load_module_metadata("testmod", tmp_path)


@pytest.mark.parametrize(("code", "loads"), [("code", True), ("other", False)])
def test_load_checks_the_currency_of_a_row_on_its_document(
    tmp_path: Path, code: str, *, loads: bool
) -> None:
    module_dir = _make_module(tmp_path, "testmod")
    (module_dir / "metadata" / "entities" / "line.yaml").write_text(
        "entity: Line\nmodule: testmod\ntable: testmod.line\nlabel: Line\n"
        "is_child: true\nfields:\n"
        "    - { name: price, type: currency, options: { currency_field: parent.code } }\n"
    )
    _write_order_module(
        module_dir,
        f"{{ name: {code}, type: data }}",
        "{ name: lines, type: table, target: testmod.Line, storage: virtual }",
    )
    if loads:
        assert len(load_module_metadata("testmod", tmp_path).entities) == 2
        return
    with pytest.raises(MetadataValidationError, match="names 'code', which is no text field"):
        load_module_metadata("testmod", tmp_path)


def test_load_rejects_table_field_without_target(tmp_path: Path) -> None:
    module_dir = _make_module(tmp_path, "testmod")
    _write_order_module(module_dir, "{ name: lines, type: table, storage: virtual }")
    with pytest.raises(MetadataValidationError, match=r"\(lines\)/target: is missing"):
        load_module_metadata("testmod", tmp_path)


def test_load_rejects_table_field_with_column_storage(tmp_path: Path) -> None:
    module_dir = _make_module(tmp_path, "testmod")
    _write_order_module(
        module_dir, "{ name: lines, type: table, target: testmod.Line, storage: column }"
    )
    with pytest.raises(MetadataValidationError, match="'storage' must be 'virtual'"):
        load_module_metadata("testmod", tmp_path)


def test_load_rejects_singleton_child(tmp_path: Path) -> None:
    module_dir = _make_module(tmp_path, "testmod")
    (module_dir / "metadata" / "entities" / "thing.yaml").write_text(
        "entity: Thing\nmodule: testmod\ntable: testmod.thing\nlabel: Thing\nfields: []\n"
        "singleton: true\nis_child: true\n"
    )
    with pytest.raises(MetadataValidationError, match="cannot be child"):
        load_module_metadata("testmod", tmp_path)


@pytest.mark.parametrize("field_type", ["attachment", "image"])
def test_load_rejects_files_in_rows(tmp_path: Path, field_type: str) -> None:
    module_dir = _make_module(tmp_path, "testmod")
    (module_dir / "metadata" / "entities" / "line.yaml").write_text(
        "entity: Line\nmodule: testmod\ntable: testmod.line\nlabel: Line\nis_child: true\n"
        f"fields:\n  - {{ name: scan, type: {field_type}, label: Scan }}\n"
    )
    with pytest.raises(MetadataValidationError, match=r"\(scan\).*belong to a document"):
        load_module_metadata("testmod", tmp_path)


def test_load_rejects_singleton_counter_series(tmp_path: Path) -> None:
    module_dir = _make_module(tmp_path, "testmod")
    (module_dir / "metadata" / "entities" / "thing.yaml").write_text(
        "entity: Thing\nmodule: testmod\ntable: testmod.thing\nlabel: Thing\nfields: []\n"
        "singleton: true\nnaming:\n  series: THG-.#####\n"
    )
    with pytest.raises(MetadataValidationError, match="fixed naming series"):
        load_module_metadata("testmod", tmp_path)


@pytest.mark.db
async def test_sync_persists_singleton_flag(tmp_path: Path) -> None:
    """The ``singleton`` flag survives a metadata sync (issue #37)."""
    module = "sync37mod"
    module_dir = _make_module(tmp_path, module)
    (module_dir / "metadata" / "entities" / "settings.yaml").write_text(
        f"entity: Settings\nmodule: {module}\ntable: {module}.settings\nlabel: Settings\n"
        "singleton: true\nnaming:\n  series: SYNC37-SETTINGS\n"
        "fields:\n  - name: mode\n    type: text\n    default: auto\n"
    )
    conn = await _connect()
    try:
        first = await sync_module_metadata(module, conn=conn, repo_root=tmp_path)
        assert first.changed is True
        assert (
            await conn.fetchval(
                "select is_singleton from meta.entity where key = $1", f"{module}.Settings"
            )
            is True
        )
        second = await sync_module_metadata(module, conn=conn, repo_root=tmp_path)
        assert second.changed is False
    finally:
        await conn.execute("delete from meta.field where module = $1", module)
        await conn.execute("delete from meta.entity where module = $1", module)
        await conn.execute("delete from meta.installed_module where name = $1", module)
        await conn.close()


@pytest.mark.db
async def test_sync_gives_the_lists_of_a_status_and_an_owner_an_index(tmp_path: Path) -> None:
    """They come with the filter and with the "only own" grant, and go with them (issue #499)."""
    module = "sync499mod"
    module_dir = _make_module(tmp_path, module)
    entity_yaml = module_dir / "metadata" / "entities" / "ticket.yaml"
    perms_yaml = module_dir / "metadata" / "permissions.yaml"

    def declare(*, in_filter: bool, if_owner: bool) -> None:
        entity_yaml.write_text(
            f"entity: Ticket\nmodule: {module}\ntable: {module}.ticket\nlabel: Ticket\n"
            "fields:\n  - name: status\n    type: select\n    options: {choices: [Open, Closed]}\n"
            f"    in_filter: {str(in_filter).lower()}\n"
            # A choice that is not the status has no list index of its own.
            "  - name: colour\n    type: select\n    options: {choices: [Red, Blue]}\n"
            "    in_filter: true\n"
        )
        perms_yaml.write_text(
            f"permissions:\n  - entity: {module}.Ticket\n    role: Helper\n    read: true\n"
            f"    if_owner: {str(if_owner).lower()}\n"
        )

    async def list_indexes() -> set[str]:
        rows = await conn.fetch(
            "select indexname from pg_indexes where schemaname = $1 and indexname like '%\\_list'",
            module,
        )
        return {row["indexname"] for row in rows}

    conn = await _connect()
    try:
        await conn.execute(f"create schema {module}")
        await create_entity_table(conn, module, "ticket")
        await conn.execute(f"alter table {module}.ticket add status text, add colour text")
        declare(in_filter=True, if_owner=True)
        await sync_module_metadata(module, conn=conn, repo_root=tmp_path)
        assert await list_indexes() == {"ix_ticket_status_list", "ix_ticket_owner_id_list"}
        declare(in_filter=True, if_owner=False)
        await sync_module_metadata(module, conn=conn, repo_root=tmp_path)
        assert await list_indexes() == {"ix_ticket_status_list"}
        declare(in_filter=False, if_owner=True)
        await sync_module_metadata(module, conn=conn, repo_root=tmp_path)
        assert await list_indexes() == {"ix_ticket_owner_id_list"}
    finally:
        await conn.execute(f"drop schema if exists {module} cascade")
        await conn.execute("delete from core.managed_index where schema_name = $1", module)
        for table in ("permission", "field", "entity"):
            await conn.execute(f"delete from meta.{table} where module = $1", module)  # noqa: S608
        await conn.execute("delete from meta.installed_module where name = $1", module)
        await conn.close()


@pytest.mark.db
async def test_sync_is_idempotent_with_an_explicit_empty_search_fields(tmp_path: Path) -> None:
    """``search_fields: []`` is stored and compared as an empty list, not unset (found in #50)."""
    module = "sync50mod"
    module_dir = _make_module(tmp_path, module)
    (module_dir / "metadata" / "entities" / "bin.yaml").write_text(
        f"entity: Bin\nmodule: {module}\ntable: {module}.bin\nlabel: Bin\nsearch_fields: []\n"
        "fields:\n  - name: qty\n    type: quantity\n"
    )
    conn = await _connect()
    try:
        first = await sync_module_metadata(module, conn=conn, repo_root=tmp_path)
        assert first.changed is True
        second = await sync_module_metadata(module, conn=conn, repo_root=tmp_path)
        assert second.changed is False
    finally:
        await conn.execute("delete from meta.field where module = $1", module)
        await conn.execute("delete from meta.entity where module = $1", module)
        await conn.execute("delete from meta.installed_module where name = $1", module)
        await conn.close()


def test_load_carries_personal_data_flag(tmp_path: Path) -> None:
    """`personal_data: true` in entity YAML reaches the normalized field row (#71)."""
    module_dir = _make_module(tmp_path, "testmod")
    (module_dir / "metadata" / "entities" / "contact.yaml").write_text(
        "entity: Contact\nmodule: testmod\ntable: testmod.contact\nlabel: Contact\n"
        "fields:\n"
        "    - { name: full_name, type: data }\n"
        "    - { name: email, type: data, personal_data: true }\n"
        "    - { name: phone, type: data, personal_data: true }\n"
    )
    metadata = load_module_metadata("testmod", tmp_path)
    by_name = {item.fieldname: item for item in metadata.fields}
    assert by_name["email"].personal_data is True
    assert by_name["phone"].personal_data is True
    assert by_name["full_name"].personal_data is False


def test_load_rejects_personal_data_on_ledger_entity(tmp_path: Path) -> None:
    """Ledger fields can never be anonymized: flagging one fails the load (#71)."""
    module_dir = _make_module(tmp_path, "testmod")
    (module_dir / "metadata" / "entities" / "entry.yaml").write_text(
        "entity: Entry\nmodule: testmod\ntable: testmod.entry\nlabel: Entry\n"
        "ledger:\n  dimensions: [book]\n  amounts: [amount]\n"
        "fields:\n"
        "    - { name: book, type: data }\n"
        "    - { name: amount, type: decimal, personal_data: true }\n"
    )
    with pytest.raises(MetadataValidationError, match="personal_data"):
        load_module_metadata("testmod", tmp_path)


@pytest.mark.db
async def test_sync_persists_personal_data_flag(tmp_path: Path) -> None:
    """`personal_data: true` syncs to meta.field and change-tracks (#71)."""
    module_dir = _make_module(tmp_path, "testmod")
    entity_yaml = module_dir / "metadata" / "entities" / "thing.yaml"
    entity_yaml.write_text(
        "entity: Thing\nmodule: testmod\ntable: testmod.thing\nlabel: Thing\nfields: []\n"
        "fields:\n  - { name: email, type: data, personal_data: true }\n"
        "  - { name: notes, type: text }\n"
    )
    conn = await _connect()
    try:
        first = await sync_module_metadata("testmod", conn=conn, repo_root=tmp_path)
        assert first.changed is True
        assert (
            await conn.fetchval(
                "select personal_data from meta.field"
                " where entity_key = 'testmod.Thing' and fieldname = 'email'"
            )
            is True
        )
        assert (
            await conn.fetchval(
                "select personal_data from meta.field"
                " where entity_key = 'testmod.Thing' and fieldname = 'notes'"
            )
            is False
        )
        entity_yaml.write_text(
            "entity: Thing\nmodule: testmod\ntable: testmod.thing\nlabel: Thing\nfields: []\n"
            "fields:\n  - { name: email, type: data, personal_data: false }\n"
            "  - { name: notes, type: text }\n"
        )
        second = await sync_module_metadata("testmod", conn=conn, repo_root=tmp_path)
        assert second.changed is True
        assert (
            await conn.fetchval(
                "select personal_data from meta.field"
                " where entity_key = 'testmod.Thing' and fieldname = 'email'"
            )
            is False
        )
    finally:
        await conn.execute("delete from meta.field where module = 'testmod'")
        await conn.execute("delete from meta.entity where module = 'testmod'")
        await conn.execute("delete from meta.installed_module where name = 'testmod'")
        await conn.close()
