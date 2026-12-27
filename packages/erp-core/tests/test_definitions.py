"""Definitions written in Python and as data (ADR 0015): one model, one set of rules."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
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
from erp_core.definitions.patch import EntityPatchDefinition
from erp_core.definitions.source import python_source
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
        ("ck_sales_order_total", "positive", "SalesOrder: checks.0.name: must match pattern"),
        ("class SalesOrder(Entity)", "class SalesOrder(Entity, Entity)", "duplicate base class"),
        ("total = Currency(", "total = Currency(5, ", "order.py:31: .*positional argument"),
        ("(\n    Check", "(\n    Chekc", "order.py:1: .* has no 'Chekc' for definitions"),
        ("    is_open", "    is_open is", "order.py:32: not valid Python"),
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


def test_an_empty_patch_is_refused() -> None:
    with pytest.raises(DefinitionError, match="adds no field and changes none"):
        EntityPatchDefinition.from_json({"target": "crm.Customer"}, source="app")


# -- Files ---------------------------------------------------------------------
def test_files_share_values_and_mixins_are_refused(tmp_path: Path) -> None:
    shared = 'KINDS = ["a", "b"]\n'
    using = (
        "from erp_core.definitions import Entity, Select\n\nfrom .shared import KINDS\n\n\n"
        'class A(Entity):\n    table = "shop.a"\n    kind = Select(*KINDS)\n'
    )
    [found] = _load(tmp_path, shared=shared, a=using).entities
    assert found.definition.to_json()["fields"][0]["options"] == {"choices": ["a", "b"]}
    with pytest.raises(DefinitionError, match="base class must come from the definitions"):
        _load(tmp_path, shared=shared, a=f"{using}\n\nclass B(A):\n    pass\n")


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
