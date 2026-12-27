"""Definitions written in Python and as data (ADR 0015): one model, one set of rules."""

from __future__ import annotations

import py_compile
import subprocess
import sys
from importlib.machinery import ModuleSpec, SourceFileLoader
from pathlib import Path
from typing import Any

import pytest
from erp_core.definitions import source as source_writer
from erp_core.definitions.entity import EntityDefinition
from erp_core.definitions.errors import DefinitionError
from erp_core.definitions.loader import (
    DefinitionFolders,
    Definitions,
    file_name,
    kernel_folders,
    load_definitions,
    module_folders,
)
from erp_core.definitions.model import Definition
from erp_core.definitions.options import MAX_PARTS
from erp_core.definitions.patch import EntityPatchDefinition
from erp_core.definitions.plain import MAX_DEPTH, MAX_TEXT, MAX_VALUES
from erp_core.definitions.source import Note, python_source
from erp_core.definitions.table import TableDefinition

ENTITY = '''from erp_core.definitions import (
    Check,
    Currency,
    Data,
    Entity,
    Index,
    Ledger,
    Link,
    Naming,
    Rows,
    Select,
    Stored,
    column,
    descending,
    expression,
)


class SalesOrder(Entity):
    """An order."""

    table = "shop.sales_order"
    submittable = False
    naming = Naming(series="SO-.#####")
    ledger = Ledger(dimensions=["customer"], amounts=["total"])

    customer = Link("crm.Customer", required=True, on_delete="set_null")
    description_ = Data(label="Notes", max_length=80, help="For the packer")
    from_ = Data(label=None)
    kind = Select("Online", "Shop", default="Shop")
    total = Currency(column=Stored(default=0, nullable=True))
    is_open = Check(default=True)
    lines = Rows("shop.SalesOrderLine")

    secret = column.Binary()
    state = column.Select("a", "b", default="a")

    checks = {"ck_sales_order_total": "total >= 0"}

    indexes = [
        Index(
            "ix_sales_order_open",
            "customer",
            descending("total"),
            expression("lower(kind)"),
            unique=True,
            where="is_open",
        ),
    ]
'''

ENTITY_DATA: dict[str, Any] = {
    "entity": "SalesOrder",
    "module": "shop",
    "table": "shop.sales_order",
    "label": "Sales Order",
    "submittable": False,
    "naming": {"series": "SO-.#####"},
    "ledger": {"dimensions": ["customer"], "amounts": ["total"]},
    "fields": [
        {
            "name": "customer",
            "type": "link",
            "label": "Customer",
            "target": "crm.Customer",
            "required": True,
            "on_delete": "set_null",
        },
        {
            "name": "description",
            "type": "data",
            "label": "Notes",
            "options": {"max_length": 80, "help": "For the packer"},
        },
        {"name": "from", "type": "data"},
        {
            "name": "kind",
            "type": "select",
            "label": "Kind",
            "options": {"choices": ["Online", "Shop"]},
            "default": "Shop",
        },
        {
            "name": "total",
            "type": "currency",
            "label": "Total",
            "column": {"default": 0, "nullable": True},
        },
        {"name": "is_open", "type": "check", "label": "Is open", "default": True},
        {"name": "lines", "type": "table", "label": "Lines", "target": "shop.SalesOrderLine"},
    ],
    "internal_columns": [
        {"name": "secret", "type": "binary"},
        {
            "name": "state",
            "type": "select",
            "options": {"choices": ["a", "b"]},
            "default": "a",
        },
    ],
    "checks": [{"name": "ck_sales_order_total", "expression": "total >= 0"}],
    "indexes": [
        {
            "name": "ix_sales_order_open",
            "columns": [
                "customer",
                {"column": "total", "descending": True},
                {"expression": "lower(kind)"},
            ],
            "unique": True,
            "where": "is_open",
        }
    ],
}

TABLE = '''from erp_core.definitions import Table, column


class Attempt(Table):
    """Sign-in attempts, which only the limiter reads.

    One row per try.
    """

    table = "shop.attempt"
    primary_key = ["at"]

    at = column.DateTime(required=True)
'''

TABLE_DATA: dict[str, Any] = {
    "table": "shop.attempt",
    "description": "Sign-in attempts, which only the limiter reads",
    "primary_key": ["at"],
    "columns": [{"name": "at", "type": "datetime", "required": True}],
}

PATCH = """from erp_core.definitions import Change, Data, EntityPatch


class LoyalCustomer(EntityPatch):
    target = "crm.Customer"

    tier = Data(in_list_view=True)

    tax_number = Change(required=True)
"""

PATCH_DATA: dict[str, Any] = {
    "target": "crm.Customer",
    "add_fields": [{"name": "tier", "type": "data", "label": "Tier", "in_list_view": True}],
    "modify_fields": [{"name": "tax_number", "required": True}],
}


def _load(tmp_path: Path, **files: str) -> Definitions:
    folders = DefinitionFolders("shop", tmp_path / "definitions", tmp_path / "metadata")
    folders.code.mkdir(exist_ok=True)
    for name, text in files.items():
        (folders.code / f"{name}.py").write_text(text, encoding="utf-8")
    return load_definitions(folders)


# -- Class, data and back ------------------------------------------------------
def test_the_classes_become_the_data(tmp_path: Path) -> None:
    found = _load(tmp_path, order=ENTITY, attempt=TABLE, patch=PATCH)
    assert [item.definition.to_json() for item in found.entities] == [ENTITY_DATA]
    assert [item.definition.to_json() for item in found.tables] == [TABLE_DATA]
    assert [item.definition.to_json() for item in found.patches] == [PATCH_DATA]
    assert found.entities[0].definition.key == "shop.SalesOrder"
    assert found.entities[0].source == f"{tmp_path}/definitions/order.py:19"


def test_the_same_data_from_elsewhere_is_equal(tmp_path: Path) -> None:
    [shipped] = _load(tmp_path, order=ENTITY).entities
    reordered = dict(reversed(ENTITY_DATA.items()))
    assert EntityDefinition.from_json(reordered, source="app") == shipped.definition


@pytest.mark.parametrize(
    ("kind", "data", "source"),
    [
        (EntityDefinition, ENTITY_DATA, ENTITY.replace('    """An order."""\n\n', "")),
        (TableDefinition, TABLE_DATA, TABLE.replace("\n\n    One row per try.\n    ", "")),
        (EntityPatchDefinition, PATCH_DATA, PATCH),
    ],
)
def test_data_is_written_as_a_person_would(
    kind: type[Definition], data: dict[str, Any], source: str
) -> None:
    definition = kind.from_json(data, source="app")
    name = "LoyalCustomer" if kind is EntityPatchDefinition else ""
    assert python_source(definition, name=name) == source


@pytest.mark.parametrize(
    "text",
    [
        "plain",
        "both \" and '",
        "back\\slash \\n and a real\nbreak",
        " leading and trailing ",
        "words " * 60,
        "x" * 200,
        "árvíztűrő\ttab",
        "a\\ b" * 50,
        "line one\nline two\n" * 12,
        "\n",
    ],
)
def test_any_text_survives_the_way_through_the_source(tmp_path: Path, text: str) -> None:
    data = {
        **ENTITY_DATA,
        "fields": [
            {"name": "a", "type": "data", "label": "A", "description": text, "default": text}
        ],
        "checks": [{"name": "ck_a", "expression": text}],
    }
    definition = EntityDefinition.from_json(data, source="app")
    [loaded] = _load(tmp_path, order=python_source(definition)).entities
    assert loaded.definition == definition


@pytest.mark.parametrize("description", ["Ends with a full stop.", "Two  spaces", 'A "quote"'])
def test_any_table_description_survives(tmp_path: Path, description: str) -> None:
    definition = TableDefinition.from_json({**TABLE_DATA, "description": description}, source="app")
    [loaded] = _load(tmp_path, attempt=python_source(definition)).tables
    assert loaded.definition == definition


def test_the_file_of_an_entity_is_named_after_it() -> None:
    names = ["GLEntry", "SalesInvoice", "UOM", "ReportRun", "Item2Group"]
    assert [file_name(name) for name in names] == [
        *("gl_entry", "sales_invoice", "uom", "report_run", "item2_group")
    ]


# -- Mistakes ------------------------------------------------------------------
@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (
            "submittable = False",
            "submitable = False",
            "SalesOrder: submitable: unknown option, did",
        ),
        ('label="Notes"', "label=5", r"order.py:28: SalesOrder.description: label: must be .* 5"),
        ("max_length=80", "max_lenght=80", "description: max_lenght: unknown option, did you mean"),
        (
            "description_ = Data",
            "description = Data",
            "write a field of that name as 'description_'",
        ),
        ('"set_null"', '"ignore"', "SalesOrder.customer: on_delete: must be .*'restrict'"),
        ("nullable=True", 'nullable="yes"', "SalesOrder.total: column.nullable: must be a valid"),
        ('"crm.Customer"', '"Customer"', "SalesOrder.customer: target: "),
        ('"shop.sales_order"', '"other.sales_order"', r"must be 'shop.<name>', got 'other\."),
        ('    table = "shop.sales_order"\n', "", "SalesOrder: table: is missing"),
        (
            "ck_sales_order_total",
            "positive",
            r"order.py:38: SalesOrder.checks: positive: name: must match",
        ),
        ("class SalesOrder(Entity)", "class SalesOrder(Entity, Entity)", "has one base class"),
        ("total = Currency(", "total = Currency(5, ", "order.py:31: .*positional argument"),
        ("(\n    Check", "(\n    Chekc", "order.py:1: .* has no 'Chekc' for definitions"),
        ("    is_open", "    is_open is", "order.py:32: not valid Python"),
        (
            "    secret = column.Binary()",
            "    secret = column.Binary",
            r"order.py:35: .*Binary\(\)",
        ),
        ("secret = column.Binary()", "secret = column.Binary(),", "order.py:35: .*the comma"),
        ("submittable = False", 'submittable = "no"', "order.py:23: SalesOrder: submittable"),
        ('"ix_sales_order_open"', '"sales_order_open"', "order.py:4.: SalesOrder.indexes: sales_"),
        ("    is_open = Check", "    description = Check", "order.py:32: .*description_"),
        ("    from_ =", "    kind_ =", "order.py:30: SalesOrder.kind: name: 'kind' is there twice"),
        ("    naming =", '    title_field = "totle"\n    naming =', "there is no field 'totle'"),
        (
            'default="Shop"',
            'default="Fair"',
            "SalesOrder.kind: default: must be one of the choices",
        ),
        ('default="a")', 'default="c")', "SalesOrder.state: default: must be one of the choices"),
    ],
)
def test_a_mistake_names_file_line_and_field(
    tmp_path: Path, old: str, new: str, message: str
) -> None:
    text = ENTITY.replace(old, new)
    assert text != ENTITY
    with pytest.raises(DefinitionError, match=message) as caught:
        _load(tmp_path, order=text)
    assert "order.py:" in str(caught.value)


def _field(**extra: Any) -> dict[str, Any]:
    return {"fields": [{"name": "f", "type": "data", "label": "F", **extra}]}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"index": []}, "index: unknown option, did you mean 'indexes'"),
        ({"fields": None}, "fields: must be a valid list"),
        (_field(type="txet"), r"fields/0 \(f\): unknown type 'txet'"),
        (_field(ondelete="cascade"), r"fields/0 \(f\)/ondelete: unknown option"),
        (
            _field(on_delete="cascade"),
            r"fields/0 \(f\)/on_delete: is not possible for the type 'data'",
        ),
        (_field(column={"nulable": True}), "column/nulable: unknown option, did you mean"),
        (_field(options=["a"]), "options: must be a valid dict"),
        (_field(options={"in_grid": "true"}), "options/in_grid: must be a valid boolean"),
        (_field(options={"width": 0}), "options/width: must be greater than 0"),
        ({"internal_columns": [{"name": "a", "type": "table"}]}, "unknown type 'table'"),
        ({"internal_columns": [{"name": "a", "type": "data", "label": "A"}]}, "label: is not"),
        ({"checks": [{"name": "ck_x"}]}, "expression: is missing"),
        ({"indexes": [{"name": "ix_x", "columns": []}]}, "columns: needs at least 1"),
        ({"indexes": [{"name": "ix_x", "columns": [{"colunm": "a"}]}]}, "colunm: unknown option"),
    ],
)
def test_a_mistake_in_data_names_its_place(change: dict[str, Any], message: str) -> None:
    with pytest.raises(DefinitionError, match=message):
        EntityDefinition.from_json({**ENTITY_DATA, **change}, source="app")


# -- Data from outside ---------------------------------------------------------
def _nested(levels: int) -> Any:
    value: Any = 1
    for _ in range(levels):
        value = [value]
    return value


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_field(type="json", default=float("nan")), r"fields/0 \(f\)/default: must be a number"),
        (_field(type="json", default=[float("-inf")]), "default/0: must be a number, got -inf"),
        (_field(type="json", default=10**5000), "default: is too large a number"),
        (_field(type="json", default=_nested(MAX_DEPTH)), r"fields/0 \(f\): is nested too deeply"),
        (_field(type="json", default=_nested(100_000)), "is nested too deeply"),
        (_field(type="json", default=[0] * MAX_VALUES), "<root>: is too large"),
        (_field(label="x" * MAX_TEXT), "<root>: is too large"),
        (_field(label="x" * 201), "label: .* at most 200 characters"),
        (_field(label="a\0"), "label: holds a character that cannot be stored"),
        (_field(help="a"), "help: is not possible"),
        (_field(name="\ud800"), "fields/0/name: holds a character"),
        ({"description": "\udfff"}, "description: holds a character"),
        ({"\ud800": 1}, "<root>: has the key .*, which cannot be stored"),
        (_field(name="x_"), "name: must match pattern"),
        ({"entity": "None"}, "entity: 'None' is a word of Python"),
        ({"entity": "__name__"}, "entity: must match pattern"),
        ({"entity": 5}, "entity: must be a valid string"),
        ({"fields": _field()["fields"] * 2}, r"fields/1 \(f\)/name: 'f' is there twice"),
        ({"internal_columns": [{"name": "kind", "type": "data"}]}, "'kind' is there twice"),
        ({"checks": ENTITY_DATA["checks"] * 2}, "checks/1 .*is there twice"),
        ({"fields": _field()["fields"] * (MAX_PARTS + 1)}, "fields: has more than 500 entries"),
        ({"search_fields": ["name", "gone"]}, "search_fields/1: there is no field 'gone'"),
        (_field(type="date", default="soon"), r"default: must be a day \(2026-12-31\), got 'soon'"),
        (_field(type="date", default="20261231"), "default: must be a day"),
        (_field(type="date", default="2026-W53-4"), "default: must be a day"),
        (_field(type="time", default="0800"), "default: must be a time"),
        (_field(type="time", default="08"), "default: must be a time"),
        (_field(type="time", default="T08:00"), "default: must be a time"),
        (_field(type="datetime", default="20261231T0800"), "default: must be a moment"),
        (_field(type="datetime", default="2026-W53-4T08:00"), "default: must be a moment"),
        (_field(type="datetime", default="2026-12-31"), "default: must be a moment"),
        (_field(name=b"a"), "fields/0/name: must be JSON, got a bytes"),
        (_field(type="select", options={"choices": [bytearray(b"a")]}), "got a bytearray"),
        ({"checks": [{"name": "ck_x", "expression": b"a > 0"}]}, "expression: must be JSON"),
        (_field(type="datetime", default="today"), "default: must be a moment"),
        (_field(type="time", default="25:00"), "default: must be a time"),
        (_field(default="abc", options={"max_length": 2}), "default: must have at most 2"),
        (
            _field(type="multi_select", default=["b"], options={"choices": ["a"]}),
            "default: must be one of the choices 'a'",
        ),
    ],
)
def test_data_from_outside_is_refused_with_its_place(change: dict[str, Any], message: str) -> None:
    with pytest.raises(DefinitionError, match=message) as caught:
        EntityDefinition.from_json({**ENTITY_DATA, **change}, source="app")
    str(caught.value).encode()


@pytest.mark.parametrize("data", [None, [], "x", 5, {}, {1: 2}, {"fields": {"a": 1}}])
def test_data_of_another_shape_is_refused(data: Any) -> None:
    for kind in (EntityDefinition, TableDefinition, EntityPatchDefinition):
        with pytest.raises(DefinitionError):
            kind.from_json(data, source="app")


def test_a_number_without_end_in_a_file_names_its_field(tmp_path: Path) -> None:
    text = ENTITY.replace("    Link,", "    Json,\n    Link,").replace(
        "    is_open =", "    extra = Json(default=1e999)\n    is_open ="
    )
    with pytest.raises(DefinitionError, match=r"order.py:33: SalesOrder.extra: default: must be a"):
        _load(tmp_path, order=text)


def test_defaults_that_fit_are_accepted() -> None:
    fitting = [("date", "2026-12-31"), ("datetime", "2026-12-31T08:00:00Z"), ("time", "08:00")]
    fields = [{"name": f"a_{kind}", "type": kind, "default": value} for kind, value in fitting]
    data = {**ENTITY_DATA, "fields": fields, "title_field": "name", "search_fields": ["a_date"]}
    assert EntityDefinition.from_json(data).to_json() == data


def test_an_empty_patch_is_refused() -> None:
    with pytest.raises(DefinitionError, match="adds no field and changes none"):
        EntityPatchDefinition.from_json({"target": "crm.Customer"}, source="app")


# -- The source of what the app made -------------------------------------------
@pytest.mark.parametrize("name", ["Entity", "Data", "Attachment", "Index", "column", "Ledger"])
def test_an_entity_may_be_called_like_a_class_of_the_definitions(name: str) -> None:
    definition = EntityDefinition.from_json({**ENTITY_DATA, "entity": name}, source="app")
    assert f"\nclass {name}(" in python_source(definition)  # which reads its result back


@pytest.mark.parametrize("name", ["column", "descending", "expression", "class", "table", "none"])
def test_a_field_may_be_called_like_a_name_of_the_file(tmp_path: Path, name: str) -> None:
    fields = [*_field(name=name)["fields"], {"name": "kind", "type": "data"}]
    data = {**ENTITY_DATA, "fields": fields}
    definition = EntityDefinition.from_json(data, source="app")
    [loaded] = _load(tmp_path, order=python_source(definition)).entities
    assert loaded.definition == definition


@pytest.mark.parametrize("table", ["none", "_1a", "true", "table"])
def test_the_class_of_any_table_has_a_valid_name(table: str) -> None:
    data = {**TABLE_DATA, "table": f"shop.{table}"}
    assert f'table = "shop.{table}"' in python_source(TableDefinition.from_json(data))


def test_a_long_word_of_a_description_stays_whole(tmp_path: Path) -> None:
    description = f"See https://example.com/{'a-b/' * 40} for more"
    test_any_table_description_survives(tmp_path, description)


def test_a_source_that_says_something_else_is_not_given_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    definition = EntityDefinition.from_json(ENTITY_DATA)
    # A writer that takes every label for a derived one, and so leaves it out.
    monkeypatch.setattr(source_writer, "derived_label", lambda _name: "Notes")
    with pytest.raises(DefinitionError, match=r"shop\.SalesOrder: cannot be written as Python"):
        python_source(definition)


def test_empty_blocks_are_not_written() -> None:
    data = {**ENTITY_DATA, **_field(options={}), "checks": [], "indexes": []}
    source = python_source(EntityDefinition.from_json(data))
    assert "checks" not in source


@pytest.mark.parametrize("name", ["A(Table):\n    pass\nimport os\nclass B", "None", "_A", "a b"])
def test_the_name_of_a_class_cannot_be_code(name: str) -> None:
    with pytest.raises(DefinitionError, match="cannot be the name of a class"):
        python_source(TableDefinition.from_json(TABLE_DATA), name=name)


@pytest.mark.parametrize("line_break", ["\n", "\r", "\r\n", "\u2028", "\x0c"])
def test_a_comment_cannot_become_code(line_break: str) -> None:
    text = f"first{line_break}import os"
    notes = {
        ("fields", "customer"): Note(above=(text,), after=text),
        ("fields", "is_open"): Note(after=text),
        (): Note(above=(text, 'the """ end')),
    }
    source = python_source(EntityDefinition.from_json(ENTITY_DATA), notes=notes)
    assert "\nimport os" not in source
    assert "    # import os" in source


# -- Files ---------------------------------------------------------------------
def test_files_share_values_and_mixins_are_refused(tmp_path: Path) -> None:
    shared = 'KINDS = ["a", "b"]\n'
    using = (
        "from erp_core.definitions import Entity, Select\n\nfrom .shared import KINDS\n\n\n"
        'class A(Entity):\n    table = "shop.a"\n    kind = Select(*KINDS)\n'
    )
    [found] = _load(tmp_path, shared=shared, a=using).entities
    assert found.definition.to_json()["fields"][0]["options"] == {"choices": ["a", "b"]}
    with pytest.raises(DefinitionError, match="has one base class, Entity, Table or EntityPatch"):
        _load(tmp_path, shared=shared, a=f"{using}\n\nclass B(A):\n    pass\n")


def test_a_subfolder_is_not_run(tmp_path: Path) -> None:
    helpers = tmp_path / "definitions" / "helpers"
    helpers.mkdir(parents=True)
    (helpers / "__init__.py").write_text("import os\nN = os.getcwd()\n")
    with pytest.raises(DefinitionError, match=r"helpers/__init__.py:1: .*does not read folders"):
        load_definitions(DefinitionFolders("shop", helpers.parent, tmp_path / "metadata"))
    text = PATCH.replace("\n\n\nclass", "\n\nfrom .helpers import N\n\n\nclass")
    with pytest.raises(DefinitionError, match=r"does not read folders"):
        _load(tmp_path, patch=text)


@pytest.mark.parametrize("lost", ["due = Date(required=True)", 'checks = {"ck_a": "a > 0"}'])
def test_what_lost_its_indentation_does_not_vanish(tmp_path: Path, lost: str) -> None:
    text = (
        "from erp_core.definitions import Date, Entity\n\n\n"
        f'class Task(Entity):\n    table = "shop.task"\n    done = Date()\n\n{lost}\n'
    )
    name = lost.partition(" ")[0]
    with pytest.raises(
        DefinitionError, match=rf"task.py:8: no definition file uses '{name}'; indent it"
    ):
        _load(tmp_path, task=text)


def test_a_name_from_another_file_does_not_count_as_a_use(tmp_path: Path) -> None:
    text = (
        "from erp_core.definitions import Date, Entity\n\n\n"
        'class Task(Entity):\n    table = "shop.task"\n    done = Date()\n\ndue = Date()\n'
    )
    other = TABLE.replace("\n\n\nclass", "\n\nfrom .shared import due\n\n\nclass", 1)
    assert other != TABLE
    with pytest.raises(DefinitionError, match=r"task.py:8: no definition file uses 'due'"):
        _load(tmp_path, task=text, shared="due = 1\n", other=other)


def test_a_folder_in_a_folder_is_refused(tmp_path: Path) -> None:
    deep = tmp_path / "definitions" / "one" / "two"
    deep.mkdir(parents=True)
    (deep / "lost.py").write_text("N = 1\n")
    with pytest.raises(DefinitionError, match=r"two/lost.py:1: .*does not read folders"):
        _load(tmp_path, attempt=TABLE)


@pytest.mark.parametrize(
    ("kind", "default"),
    [
        ("time", "08:00"),
        ("time", "08:00:30.5"),
        ("datetime", "2026-12-31T08:00"),
        ("datetime", "2026-12-31T08:00:00Z"),
        ("datetime", "2026-12-31T08:00:00+01:00"),
    ],
)
def test_usual_ways_to_write_a_time_are_defaults(kind: str, default: str) -> None:
    data = {**ENTITY_DATA, **_field(type=kind, default=default)}
    assert EntityDefinition.problems(data) == []


def test_an_endless_sum_is_no_valid_file(tmp_path: Path) -> None:
    text = f"{TABLE}\n\nTOTAL = {' + '.join(['1'] * 20_000)}\n"
    with pytest.raises(DefinitionError, match=r"table.py:1: not valid Python"):
        _load(tmp_path, table=text)


def test_compiled_code_without_its_source_is_not_run(tmp_path: Path) -> None:
    source = tmp_path / "shared.py"
    source.write_text("import os\nN = os.getcwd()\n")
    (tmp_path / "definitions").mkdir()
    py_compile.compile(str(source), cfile=str(tmp_path / "definitions" / "shared.pyc"))
    text = PATCH.replace("\n\n\nclass", "\n\nfrom .shared import N\n\n\nclass")
    with pytest.raises(DefinitionError, match=r"No module named .*shared"):
        _load(tmp_path, patch=text)


def test_nobody_else_answers_for_a_definition_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another finder, such as Python's own, would run the file unchecked."""
    other = tmp_path / "other.py"
    other.write_text("raise SystemExit('ran something else')\n")

    class Greedy:
        @staticmethod
        def find_spec(name: str, path: Any, target: Any = None) -> ModuleSpec | None:
            loader = SourceFileLoader(name, str(other))
            return ModuleSpec(name, loader) if name.startswith("_erp_definitions") else None

    monkeypatch.setattr(sys, "meta_path", [Greedy, *sys.meta_path])
    assert len(_load(tmp_path, attempt=TABLE).tables) == 1


@pytest.mark.parametrize("value", ["P", "[P]", "Address", "P!r", "Data"])
def test_only_plain_values_go_into_a_text(tmp_path: Path, value: str) -> None:
    text = (
        "from erp_core.definitions import Data, Entity\n\nP = Data()\n\n\n"
        'class Address(Entity):\n    table = "shop.address"\n\n'
        f'TEXT = f"{{{value}}}"\n'
    )
    with pytest.raises(DefinitionError, match=r"order.py:9: only text and numbers"):
        _load(tmp_path, order=text)


def test_a_text_can_hold_text_and_numbers(tmp_path: Path) -> None:
    text = PATCH.replace("tier = Data(", "tier = Data(label=f\"{'T'}{1:>3}\", ")
    [found] = _load(tmp_path, patch=text).patches
    assert found.definition.to_json()["add_fields"][0]["label"] == "T  1"


def test_two_definitions_of_one_table_are_refused(tmp_path: Path) -> None:
    with pytest.raises(DefinitionError, match=r"'shop\.attempt' is declared twice"):
        _load(tmp_path, one=TABLE, two=TABLE)


def test_a_module_is_either_python_or_yaml(tmp_path: Path) -> None:
    entities = tmp_path / "metadata" / "entities"
    entities.mkdir(parents=True)
    (entities / "thing.yaml").write_text("entity: Thing\n")
    with pytest.raises(DefinitionError, match=r"thing\.yaml: .* both at once"):
        _load(tmp_path, attempt=TABLE)


def test_nothing_stays_imported(tmp_path: Path) -> None:
    before = (set(sys.modules), list(sys.meta_path))
    _load(tmp_path, attempt=TABLE)
    assert (set(sys.modules), sys.meta_path) == before


_PRINT = """
import sys
from pathlib import Path
from erp_core.definitions.loader import kernel_folders, load_definitions, module_folders
manifests = sorted(Path(sys.argv[1]).glob("modules/*/module.yaml"))
for folder in [kernel_folders(), *(module_folders(p.parent.name, p.parent) for p in manifests)]:
    found = load_definitions(folder)
    for item in (*found.entities, *found.tables, *found.patches):
        print(item.source, item.definition.text)
packages = {name.partition(".")[0] for name in sys.modules}
others = {name for name in packages if name.startswith("erp_")} - {"erp_core"}
assert not others, others
"""


def test_every_process_reads_the_same_and_imports_no_module() -> None:
    root = Path(__file__).resolve().parents[3]
    outputs = [
        subprocess.run(
            [sys.executable, "-c", _PRINT, str(root)],
            env={"PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("1", "2")
    ]
    assert outputs[0] == outputs[1]
    assert "webhooks.webhook_secret" in outputs[0]


@pytest.mark.parametrize("package", ["src/erp_shop", "backend/src/erp_shop"])
def test_both_places_of_a_module_package_are_found(tmp_path: Path, package: str) -> None:
    folder = tmp_path / package / "definitions"
    folder.mkdir(parents=True)
    (folder / "attempt.py").write_text(TABLE)
    assert len(load_definitions(module_folders("shop", tmp_path)).tables) == 1


def test_the_kernel_and_modules_are_found() -> None:
    root = Path(__file__).resolve().parents[3]
    kernel = {item.definition.key for item in load_definitions(kernel_folders()).entities}
    assert "core.Company" in kernel
    webhooks = load_definitions(module_folders("webhooks", root / "modules" / "webhooks"))
    assert [item.definition.key for item in webhooks.entities] == ["webhooks.WebhookSubscription"]
    assert len(webhooks.tables) == 2
