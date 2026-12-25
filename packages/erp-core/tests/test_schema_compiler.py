"""Entity metadata to tables: every field type, constraint and index (issue #365).

Database-free. Each test compiles scratch entities and reads the statements
the compiled tables produce, so it checks the DDL itself and not
SQLAlchemy's objects.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from erp_core.metadata.indexes import MAX_IDENTIFIER_BYTES
from erp_core.metadata.patches import FIELD_TYPES
from erp_core.modules.manifest import FeatureUse, ModuleManifest
from erp_core.schema import SchemaError, check_module_links, compile_module_schema, schema_ddl
from erp_core.schema.fields import COLUMN_TYPES, UNSTORED_TYPES
from erp_core.store import _VIRTUAL_TYPES


def _manifest(*, depends: tuple[str, ...] = (), uses: tuple[str, ...] = ()) -> ModuleManifest:
    return ModuleManifest(
        name="shop",
        version="1.0.0",
        depends=depends,
        uses=tuple(FeatureUse(feature=feature, fallback="skip") for feature in uses),
    )


def _entity(name: str, *fields: dict[str, Any], **extra: Any) -> dict[str, Any]:
    module, entity = name.split(".")
    table = f"{module}.{entity.lower()}"
    return {
        "entity": entity,
        "module": module,
        "table": table,
        "label": entity,
        "fields": list(fields),
        **extra,
    }


def _ddl(*entities: dict[str, Any], manifest: ModuleManifest | None = None) -> list[str]:
    catalog = {f"{e['module']}.{e['entity']}": e for e in entities}
    return schema_ddl(compile_module_schema(manifest or _manifest(), catalog))


def _doc(*fields: dict[str, Any], **extra: Any) -> list[str]:
    return _ddl(_entity("shop.Doc", *fields, **extra))


def _columns(statements: list[str], table: str = "shop.doc") -> dict[str, str]:
    """``{column or constraint: definition}`` of one CREATE TABLE."""
    create = next(s for s in statements if s.startswith(f"CREATE TABLE {table} ("))
    lines = [line.strip().rstrip(",") for line in create.splitlines()[1:]]
    return {
        name: rest
        for line in lines
        if " " in line
        for name, rest in [line.removeprefix("CONSTRAINT ").split(" ", 1)]
    }


def _fails(match: str, *fields: dict[str, Any], **extra: Any) -> None:
    with pytest.raises(SchemaError, match=match):
        _doc(*fields, **extra)


# ---------------------------------------------------------------------------
# Standard shape
# ---------------------------------------------------------------------------
STANDARD_COLUMNS = {
    "id": "UUID DEFAULT core.uuid_v7() NOT NULL",
    "tenant_id": "UUID NOT NULL",
    "docstatus": "SMALLINT DEFAULT 0 NOT NULL",
    "workflow_state": "TEXT",
    "owner_id": "UUID",
    "created_at": "TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL",
    "created_by": "UUID",
    "modified_at": "TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL",
    "modified_by": "UUID",
    "version": "INTEGER DEFAULT 1 NOT NULL",
    "custom": "JSONB DEFAULT '{}' NOT NULL",
    "deleted_at": "TIMESTAMP WITH TIME ZONE",
    "doc_pkey": "PRIMARY KEY (id)",
    "doc_docstatus_check": "CHECK (docstatus IN (0, 1, 2))",
    "doc_custom_check": "CHECK (jsonb_typeof(custom) = 'object')",
}


def test_every_entity_gets_the_standard_columns_keys_and_indexes() -> None:
    statements = _doc()
    assert _columns(statements) == {
        **STANDARD_COLUMNS,
        "name": "TEXT NOT NULL",
        "doc_tenant_id_name_key": "UNIQUE (tenant_id, name)",
    }
    assert sorted(s for s in statements if "INDEX" in s) == [
        "CREATE INDEX ix_doc_tenant_id ON shop.doc (tenant_id)",
        "CREATE INDEX ix_doc_tenant_id_modified ON shop.doc (tenant_id, modified_at DESC, id)",
        "CREATE UNIQUE INDEX ix_doc_tenant_id_id ON shop.doc (tenant_id, id)",
    ]


def test_child_rows_link_to_their_parent_and_go_with_it() -> None:
    statements = _ddl(
        _entity("shop.Doc", {"name": "lines", "type": "table", "target": "shop.Line"}),
        _entity("shop.Line", is_child=True),
    )
    line = _columns(statements, "shop.line")
    assert line["name"] == "TEXT"
    assert "line_tenant_id_name_key" not in line
    assert line["parent_id"] == "UUID NOT NULL"
    assert line["parent_field"] == "TEXT NOT NULL"
    assert line["idx"] == "INTEGER DEFAULT 0 NOT NULL"
    assert "CREATE INDEX ix_line_parent ON shop.line (parent_id, parent_field, idx)" in statements
    assert statements[-1] == (
        "ALTER TABLE shop.line ADD CONSTRAINT fk_line_parent_id"
        " FOREIGN KEY(tenant_id, parent_id) REFERENCES shop.doc (tenant_id, id)"
        " ON DELETE CASCADE"
    )
    assert "lines" not in _columns(statements)


def test_a_child_of_two_entities_has_no_parent_foreign_key() -> None:
    rows = {"name": "lines", "type": "table", "target": "shop.Line"}
    statements = _ddl(
        _entity("shop.Doc", rows), _entity("shop.Note", rows), _entity("shop.Line", is_child=True)
    )
    assert not [s for s in statements if "FOREIGN KEY" in s]


def test_child_rows_of_another_module_are_refused() -> None:
    order = _entity("shop.Doc", {"name": "notes", "type": "table", "target": "books.Note"})
    note = _entity("books.Note", is_child=True)
    manifest = _manifest(depends=("books >=1.0",))
    with pytest.raises(SchemaError, match=r"shop\.Doc\.notes.*belong to another module"):
        _ddl(order, note, manifest=manifest)
    # `erp build` and `erp modules check` refuse it without compiling.
    with pytest.raises(SchemaError, match=r"shop\.Doc\.notes.*belong to another module"):
        check_module_links(manifest, {"shop.Doc": order, "books.Note": note})


def test_a_singleton_has_one_row_per_tenant() -> None:
    assert "CREATE UNIQUE INDEX ux_doc_singleton_tenant ON shop.doc (tenant_id)" in _doc(
        singleton=True
    )


def test_ledgers_are_refused_until_they_are_generated() -> None:
    _fails(
        "by hand and add 'shop' to HAND_WRITTEN_MODULES",
        ledger={"dimensions": ["a"], "amounts": ["b"]},
    )


# ---------------------------------------------------------------------------
# Fields
# ---------------------------------------------------------------------------
def test_every_field_type_is_either_a_column_or_known_to_have_none() -> None:
    assert set(COLUMN_TYPES) | UNSTORED_TYPES >= FIELD_TYPES
    # What the store never reads or writes as a column has none.
    assert not _VIRTUAL_TYPES & set(COLUMN_TYPES)


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("data", "TEXT"),
        ("text", "TEXT"),
        ("long_text", "TEXT"),
        ("rich_text", "TEXT"),
        ("select", "TEXT"),
        ("multi_select", "TEXT[]"),
        ("int", "BIGINT"),
        ("decimal", "NUMERIC"),
        ("currency", "NUMERIC"),
        ("percent", "NUMERIC"),
        ("quantity", "NUMERIC"),
        ("check", "BOOLEAN DEFAULT FALSE NOT NULL"),
        ("date", "DATE"),
        ("datetime", "TIMESTAMP WITH TIME ZONE"),
        ("time", "TIME WITHOUT TIME ZONE"),
        ("dynamic_link", "UUID"),
        ("json", "JSONB"),
    ],
)
def test_field_types(kind: str, expected: str) -> None:
    assert _columns(_doc({"name": "f", "type": kind}))["f"] == expected


@pytest.mark.parametrize("kind", sorted(UNSTORED_TYPES - {"table"}))
def test_fields_without_a_column(kind: str) -> None:
    assert "f" not in _columns(_doc({"name": "f", "type": kind}))


def test_custom_and_virtual_storage_have_no_column() -> None:
    columns = _columns(
        _doc(
            {"name": "a", "type": "data", "storage": "custom"},
            {"name": "b", "type": "data", "storage": "virtual"},
        )
    )
    assert not {"a", "b"} & set(columns)


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        ({"type": "data", "required": True}, "TEXT NOT NULL"),
        ({"type": "data", "default": "it's"}, "TEXT DEFAULT 'it''s' NOT NULL"),
        ({"type": "data", "default": ""}, "TEXT DEFAULT '' NOT NULL"),
        ({"type": "data", "default": "a:b %s"}, "TEXT DEFAULT 'a:b %s' NOT NULL"),
        ({"type": "check", "default": True}, "BOOLEAN DEFAULT TRUE NOT NULL"),
        ({"type": "int", "default": 15}, "BIGINT DEFAULT 15 NOT NULL"),
        ({"type": "decimal", "default": 0.00001}, "NUMERIC DEFAULT 0.00001 NOT NULL"),
        ({"type": "json", "default": {"b": [], "a": 1}},
         """JSONB DEFAULT '{"a": 1, "b": []}' NOT NULL"""),
        ({"type": "multi_select", "default": ["x"]},
         "TEXT[] DEFAULT ARRAY['x']::text[] NOT NULL"),
        # The engine resolves these when it writes the row.
        ({"type": "date", "default": "today"}, "DATE"),
        # The `column` block says where the database differs from the field.
        ({"type": "data", "default": "USD", "column": {"default": None}}, "TEXT"),
        ({"type": "currency", "column": {"default": 0}}, "NUMERIC DEFAULT 0 NOT NULL"),
        ({"type": "data", "required": True, "column": {"nullable": True}}, "TEXT"),
        ({"type": "data", "column": {"nullable": False}}, "TEXT NOT NULL"),
    ],
)  # fmt: skip
def test_required_and_defaults(field: dict[str, Any], expected: str) -> None:
    assert _columns(_doc({"name": "f", **field}))["f"] == expected


def test_choices_become_a_check() -> None:
    columns = _columns(
        _doc(
            {"name": "a", "type": "select", "default": "x", "options": {"choices": ["x", "o'y"]}},
            {"name": "b", "type": "select", "options": {"choices": ["x"]}},
            {"name": "c", "type": "multi_select", "required": True, "options": {"choices": ["x"]}},
        )
    )
    assert columns["ck_doc_a"] == "CHECK (a IN ('x', 'o''y'))"
    assert columns["ck_doc_b"] == "CHECK (b IS NULL OR b IN ('x'))"
    assert columns["ck_doc_c"] == "CHECK (c <@ ARRAY['x']::text[])"


@pytest.mark.parametrize("text", ["100%", "50% :off", r"\:d", "a:b", r"c\\d", "it's", "a  b "])
def test_literals_reach_the_database_unchanged(text: str) -> None:
    columns = _columns(
        _doc(
            {"name": "a", "type": "select", "required": True, "options": {"choices": [text]}},
            {"name": "b", "type": "data", "default": text},
            {"name": "c", "type": "json", "default": {"k": text}},
            checks=[{"name": "ck_doc_like", "expression": f"b <> {_quoted(text)}"}],
        )
    )
    assert columns["ck_doc_a"] == f"CHECK (a IN ({_quoted(text)}))"
    assert columns["b"] == f"TEXT DEFAULT {_quoted(text)} NOT NULL"
    assert columns["c"] == f"JSONB DEFAULT {_quoted(json.dumps({'k': text}))} NOT NULL"
    assert columns["ck_doc_like"] == f"CHECK (b <> {_quoted(text)})"


def _quoted(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


@pytest.mark.parametrize("character", ["\t", "\n", "\r", "\x85", "\u2028"])
def test_control_characters_are_refused(character: str) -> None:
    text = f"a{character}b"
    _fails("control character", {"name": "f", "type": "select", "options": {"choices": [text]}})
    _fails("control character", {"name": "f", "type": "data", "default": text})
    _fails("control character", checks=[{"name": "ck_doc_x", "expression": f"name <> '{text}'"}])


def test_a_check_may_span_lines() -> None:
    [check] = [
        statement
        for statement in _doc(
            checks=[{"name": "ck_doc_x", "expression": "version > 0\n  AND version < 9"}]
        )
        if "ck_doc_x" in statement
    ]
    assert "CHECK (version > 0\n  AND version < 9)" in check


def test_reserved_words_are_quoted() -> None:
    entity = _entity(
        "shop.Doc",
        {"name": "order", "type": "select", "options": {"choices": ["x"]}},
        {**_link("shop.Doc", on_delete="set_null"), "name": "user"},
    )
    statements = _ddl({**entity, "table": "shop.check"})
    assert _columns(statements, 'shop."check"')["ck_check_order"] == (
        """CHECK ("order" IS NULL OR "order" IN ('x'))"""
    )
    assert statements[-1].endswith('ON DELETE SET NULL ("user")')


def test_unique_is_per_tenant_and_ignores_deleted_rows() -> None:
    assert (
        "CREATE UNIQUE INDEX uq_doc_tenant_id_code ON shop.doc (tenant_id, code)"
        " WHERE deleted_at IS NULL"
    ) in _doc({"name": "code", "type": "data", "unique": True})


@pytest.mark.parametrize(
    ("field", "match"),
    [
        ({"name": "f", "type": "money"}, "unknown field type"),
        ({"name": "Bad", "type": "data"}, "snake_case"),
        ({"name": "tenant_id", "type": "data"}, "already exists"),
        ({"name": "f", "type": "int", "default": "x"}, "does not fit"),
        ({"name": "f", "type": "check", "default": "yes"}, "does not fit"),
        ({"name": "f", "type": "select", "default": "z", "options": {"choices": ["x"]}},
         "not one of its choices"),
        ({"name": "f", "type": "date", "column": {"default": "today"}}, "no database default"),
    ],
)  # fmt: skip
def test_bad_fields_are_refused(field: dict[str, Any], match: str) -> None:
    _fails(match, field)


# ---------------------------------------------------------------------------
# Entity-level checks and indexes
# ---------------------------------------------------------------------------
def test_checks_are_written_as_given() -> None:
    columns = _columns(
        _doc(
            {"name": "a", "type": "int"},
            checks=[{"name": "ck_doc_a_positive", "expression": "a IS NULL OR a > 0"}],
        )
    )
    assert columns["ck_doc_a_positive"] == "CHECK (a IS NULL OR a > 0)"


@pytest.mark.parametrize(
    ("expression", "match"),
    [
        ("missing > 0", "unknown column"),
        ("other.a > 0", "unknown column"),
        ("shop.is_finite(a)", "database\\s+function"),
        ("a IN (SELECT 1)", "one expression"),
        ("a >", "cannot parse"),
    ],
)
def test_bad_expressions_are_refused(expression: str, match: str) -> None:
    _fails(
        match,
        {"name": "a", "type": "int"},
        checks=[{"name": "ck_doc_a", "expression": expression}],
    )


def test_a_check_name_is_used_once() -> None:
    check = {"name": "ck_doc_x", "expression": "version > 0"}
    _fails("'ck_doc_x' is defined twice", checks=[check, check])


def test_indexes_lead_with_the_tenant() -> None:
    statements = _doc(
        {"name": "code", "type": "data"},
        {"name": "day", "type": "date"},
        indexes=[
            {"name": "ix_doc_day", "columns": ["code", {"column": "day", "descending": True}]},
            {
                "name": "uq_doc_code",
                "columns": [{"expression": "lower(code)"}],
                "unique": True,
                "where": "code IS NOT NULL",
            },
        ],
    )
    assert "CREATE INDEX ix_doc_day ON shop.doc (tenant_id, code, day DESC)" in statements
    assert (
        "CREATE UNIQUE INDEX uq_doc_code ON shop.doc (tenant_id, (lower(code)))"
        " WHERE code IS NOT NULL"
    ) in statements


@pytest.mark.parametrize(
    ("index", "match"),
    [
        ({"name": "ix_doc_x", "columns": ["nope"]}, "unknown column"),
        ({"name": "ix_doc_x", "columns": ["tenant_id", "a"]}, "leave it out"),
        ({"name": "ix_doc_x", "columns": [{"column": "a", "expression": "a"}]}, "either"),
        ({"name": "ix_doc_x", "columns": ["a"], "unique": True}, "starting with uq_"),
        ({"name": "uq_doc_x", "columns": ["a"]}, "starting with ix_"),
        ({"name": "ix_" + "x" * 61, "columns": ["a"]}, "at most 63 bytes"),
        ({"name": "ix_doc_tenant_id", "columns": ["a"]}, "already exists"),
        # The metadata sync creates this one for list and filter fields.
        ({"name": "ix_doc_tenant_id_a", "columns": ["a"]}, "reserved"),
    ],
)
def test_bad_indexes_are_refused(index: dict[str, Any], match: str) -> None:
    _fails(match, {"name": "a", "type": "int"}, indexes=[index])


def test_index_names_are_unique_in_the_schema() -> None:
    index = {"name": "ix_shared", "columns": ["name"]}
    with pytest.raises(SchemaError, match=r"ix_shared.*used by both"):
        _ddl(_entity("shop.Doc", indexes=[index]), _entity("shop.Note", indexes=[index]))


# ---------------------------------------------------------------------------
# Foreign keys follow the dependency
# ---------------------------------------------------------------------------
ACCOUNT = _entity("books.Account")
COMPANY = _entity("core.Company")


def _link(target: str, **extra: Any) -> dict[str, Any]:
    return {"name": "ref", "type": "link", "target": target, **extra}


def _foreign_keys(statements: list[str]) -> list[str]:
    return [s.partition(" ADD CONSTRAINT ")[2] for s in statements if "FOREIGN KEY" in s]


@pytest.mark.parametrize(
    ("target", "table", "manifest"),
    [
        ("shop.Doc", "shop.doc", _manifest()),
        ("core.Company", "core.company", _manifest()),
        ("books.Account", "books.account", _manifest(depends=("books >=1.0",))),
    ],
)
def test_links_to_present_modules_get_a_composite_foreign_key(
    target: str, table: str, manifest: ModuleManifest
) -> None:
    statements = _ddl(_entity("shop.Doc", _link(target)), ACCOUNT, COMPANY, manifest=manifest)
    key = "fk_doc_ref FOREIGN KEY(tenant_id, ref)"
    assert _foreign_keys(statements) == [
        f"{key} REFERENCES {table} (tenant_id, id) ON DELETE RESTRICT"
    ]
    assert "CREATE INDEX ix_doc_ref_fk ON shop.doc (tenant_id, ref)" in statements
    # The other module's table is referenced, never created.
    assert not [s for s in statements if s.startswith("CREATE TABLE") and "shop." not in s]


def test_links_to_optional_modules_stay_plain_columns() -> None:
    # Not in the catalog either: a build without the module compiles.
    statements = _ddl(
        _entity("shop.Doc", _link("books.Account")), manifest=_manifest(uses=("books.accounts",))
    )
    assert _columns(statements)["ref"] == "UUID"
    assert _foreign_keys(statements) == []


def test_links_to_undeclared_modules_fail() -> None:
    with pytest.raises(SchemaError, match=r"shop\.Doc\.ref.*neither depends on 'books' nor uses"):
        _ddl(_entity("shop.Doc", _link("books.Account")), ACCOUNT)


def test_links_to_unknown_entities_fail() -> None:
    _fails("unknown target entity", _link("shop.Nope"))
    _fails("must be '<module>.<Entity>'", _link("Nope"))


@pytest.mark.parametrize(
    ("action", "clause"),
    [("restrict", "RESTRICT"), ("cascade", "CASCADE"), ("set_null", "SET NULL (ref)")],
)
def test_on_delete_is_explicit(action: str, clause: str) -> None:
    [key] = _foreign_keys(_doc(_link("shop.Doc", on_delete=action)))
    assert key.endswith(f" ON DELETE {clause}")


def test_bad_on_delete_is_refused() -> None:
    _fails("'on_delete' must be one of", _link("shop.Doc", on_delete="ignore"))
    _fails("nullable column", _link("shop.Doc", on_delete="set_null", required=True))
    with pytest.raises(SchemaError, match="needs a foreign key"):
        _ddl(
            _entity("shop.Doc", _link("books.Account", on_delete="cascade")),
            manifest=_manifest(uses=("books.accounts",)),
        )


@pytest.mark.parametrize("flags", [{}, {"in_filter": True}, {"in_list_view": True}])
@pytest.mark.parametrize("search", [[], ["ref"]])
def test_list_and_filter_flags_never_change_the_schema(
    flags: dict[str, Any], search: list[str]
) -> None:
    statements = _doc(_link("shop.Doc", **flags), search_fields=search)
    assert statements == _doc(_link("shop.Doc"))
    assert "CREATE INDEX ix_doc_ref_fk ON shop.doc (tenant_id, ref)" in statements


def test_a_singletons_foreign_key_needs_no_index() -> None:
    statements = _doc(_link("shop.Doc"), singleton=True)
    assert len(_foreign_keys(statements)) == 1
    assert not [s for s in statements if "ix_doc_ref_fk" in s]


def test_a_foreign_key_reuses_a_declared_index_that_covers_every_row() -> None:
    full = {"name": "ix_doc_ref", "columns": ["ref", "name"]}
    partial = {**full, "where": "deleted_at IS NULL"}
    assert not [s for s in _doc(_link("shop.Doc"), indexes=[full]) if "ix_doc_ref_fk" in s]
    assert [s for s in _doc(_link("shop.Doc"), indexes=[partial]) if "ix_doc_ref_fk" in s]


# ---------------------------------------------------------------------------
# Determinism and names
# ---------------------------------------------------------------------------
def test_the_same_metadata_gives_the_same_statements() -> None:
    line = _entity("shop.Line", _link("shop.Doc"), is_child=True)
    doc = _entity(
        "shop.Doc",
        _link("shop.Note"),
        {"name": "lines", "type": "table", "target": "shop.Line"},
        {"name": "s", "type": "select", "options": {"choices": ["a", "b"]}},
        checks=[{"name": "ck_doc_z", "expression": "version > 0"}],
    )
    note = _entity("shop.Note", _link("shop.Doc"))  # a cycle with Doc
    assert _ddl(doc, line, note) == _ddl(note, line, doc)


def test_long_names_are_shortened_deterministically() -> None:
    name = "a_rather_long_column_name_that_keeps_going_and_going"
    entity = _entity(
        "shop.AnEntityWithARatherLongNameOfItsOwn", {**_link("shop.Doc"), "name": name}
    )
    statements = _ddl(entity, _entity("shop.Doc"))
    [key] = _foreign_keys(statements)
    constraint = key.split(" ")[0]
    assert len(constraint) <= MAX_IDENTIFIER_BYTES
    assert constraint.startswith("fk_anentitywitharatherlongnameofitsown_a_rather")
    # Names that share their first 63 bytes stay different.
    twin = _entity(
        "shop.AnEntityWithARatherLongNameOfItsOwn",
        {**_link("shop.Doc"), "name": name},
        {**_link("shop.Doc"), "name": f"{name}_too"},
    )
    names = [k.split(" ")[0] for k in _foreign_keys(_ddl(twin, _entity("shop.Doc")))]
    assert len(set(names)) == 2
    assert constraint in names
    assert all(len(shortened) <= MAX_IDENTIFIER_BYTES for shortened in names)


def test_a_table_name_must_fit_postgres() -> None:
    with pytest.raises(SchemaError, match="is longer than 63 characters"):
        _ddl({**_entity("shop.Doc"), "table": "shop." + "t" * 64})


def test_the_table_lives_in_the_modules_schema() -> None:
    with pytest.raises(SchemaError, match=r"'table' must be 'shop\."):
        _ddl({**_entity("shop.Doc"), "table": "other.doc"})
