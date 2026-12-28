"""Views written in Python and as data (ADR 0015, issue #562)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from erp_core.definitions.errors import DefinitionError
from erp_core.definitions.loader import DefinitionFolders, Definitions, load_definitions
from erp_core.definitions.views import STANDARD_COLUMNS, ViewDefinition
from erp_core.testing import memory

LINE = """from erp_core.definitions import Data, Entity, Quantity


class OrderLine(Entity):
    table = "shop.order_line"
    is_child = True

    item = Data()
    qty = Quantity()
"""

ORDER = """from erp_core.definitions import (
    Board,
    Calendar,
    CalendarView,
    Columns,
    Data,
    Date,
    Entity,
    FormView,
    Grid,
    KanbanView,
    ListView,
    Place,
    Rows,
    Section,
    Select,
    Tab,
    descending,
)

from .order_line import OrderLine


class Order(Entity):
    table = "shop.order"

    customer = Data()
    description_ = Data()
    day = Date()
    status = Select("Draft", "Done")
    lines = Rows("shop.OrderLine")


class OrderCalendar(CalendarView):
    entity = Order

    cal_orders = Calendar(date_field=Order.day, title_field=Order.customer, color_by=Order.status)


class OrderForm(FormView):
    \"\"\"What the clerk fills in.\"\"\"

    entity = Order

    sec_top = Section(Order.status)
    tab_details = Tab("Details")
    sec_main = Section(
        Order.customer, Place(Order.description_, id="f_note", label="Note"), columns=2
    )
    sec_lines = Section(
        Grid(Order.lines, OrderLine.item, Place(OrderLine.qty, width=80), prefix="line"),
        label="Lines",
    )
    tab_more = Tab("More")
    sec_dates = Section(Order.day, "created_at")


class OrderKanban(KanbanView):
    entity = Order

    kb_orders = Board(
        group_by=Order.status,
        title_field="name",
        card_fields=[Order.customer, Order.day],
        badge_fields=[Order.status],
        column_order=["Draft", "Done"],
        show_empty=False,
        card_limit=5,
    )


class OrderList(ListView):
    entity = Order

    tbl_orders = Columns(Order.customer, "name", sort=descending(Order.day))
"""


def _shown(kind: str, name: str, **options: Any) -> dict[str, Any]:
    return {kind: {"id": f"{kind[0]}_{name}", "field": name, **options}}


FORM: list[dict[str, Any]] = [
    {"section": {"id": "sec_top"}, "children": [_shown("field", "status")]},
    {
        "tab": {"id": "tab_details", "label": "Details"},
        "children": [
            {
                "section": {"id": "sec_main", "columns": 2},
                "children": [
                    _shown("field", "customer"),
                    {"field": {"id": "f_note", "field": "description", "label": "Note"}},
                ],
            },
            {
                "section": {"id": "sec_lines", "label": "Lines"},
                "children": [
                    {
                        **_shown("field", "lines"),
                        "children": [
                            {"column": {"id": "c_line_item", "field": "item"}},
                            {"column": {"id": "c_line_qty", "field": "qty", "width": 80}},
                        ],
                    }
                ],
            },
        ],
    },
    {
        "tab": {"id": "tab_more", "label": "More"},
        "children": [
            {
                "section": {"id": "sec_dates"},
                "children": [_shown("field", "day"), _shown("field", "created_at")],
            }
        ],
    },
]
LAYOUTS: dict[str, list[dict[str, Any]]] = {
    "calendar": [
        {
            "calendar": {
                "id": "cal_orders",
                "date_field": "day",
                "title_field": "customer",
                "color_by": "status",
            }
        }
    ],
    "form": FORM,
    "kanban": [
        {
            "kanban": {
                "id": "kb_orders",
                "group_by": "status",
                "title_field": "name",
                "card_fields": ["customer", "day"],
                "badge_fields": ["status"],
                "column_order": ["Draft", "Done"],
                "show_empty": False,
                "card_limit": 5,
            }
        }
    ],
    "list": [
        {
            "table": {
                "id": "tbl_orders",
                "default_sort_field": "day",
                "default_sort_direction": "desc",
            },
            "children": [_shown("column", "customer"), _shown("column", "name")],
        }
    ],
}


def _data(view_type: str, layout: Any) -> dict[str, Any]:
    return {
        "view": f"Order.{view_type}",
        "entity": "shop.Order",
        "type": view_type,
        "layout": layout,
    }


def _load(tmp_path: Path, order: str = ORDER, line: str = LINE) -> Definitions:
    folders = DefinitionFolders("shop", tmp_path / "definitions", tmp_path / "metadata")
    folders.code.mkdir(exist_ok=True)
    (folders.code / "order.py").write_text(order, encoding="utf-8")
    (folders.code / "order_line.py").write_text(line, encoding="utf-8")
    return load_definitions(folders)


def test_the_classes_become_the_data(tmp_path: Path) -> None:
    found = {item.definition.key: item for item in _load(tmp_path).views}
    assert {key: item.definition.to_json() for key, item in found.items()} == {
        f"shop.Order.{view_type}": _data(view_type, layout) for view_type, layout in LAYOUTS.items()
    }
    line = ORDER.splitlines().index("class OrderForm(FormView):") + 1
    assert found["shop.Order.form"].source == f"{tmp_path}/definitions/order.py:{line}"


def test_the_same_data_from_elsewhere_is_equal(tmp_path: Path) -> None:
    shipped = {item.definition for item in _load(tmp_path).views}
    made = {ViewDefinition.from_json(_data(kind, layout)) for kind, layout in LAYOUTS.items()}
    assert made == shipped


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("Section(Order.status)", "Section(Order.state)", "Order has no field 'state', did you me"),
        (
            "Section(Order.status)",
            "Section(OrderLine.qty)",
            "OrderForm.sec_top: Order has no field",
        ),
        ("Section(Order.status)", 'Section("sttaus")', "no field 'sttaus', did you mean 'status'"),
        ("Section(Order.status)", "Section(Order)", "name a field of the entity, .* not type"),
        ("Section(Order.status)", "Section(Data())", "a field that no entity has"),
        ("Section(Order.status)", "Section(Order.origin)", "Order has no field 'origin'"),
        ("Section(Order.status)", "Section(Order.table)", "Order has no field 'table'"),
        ("Order.status)\n    tab", "Order.status.origin)\n    tab", "only 'column' and entities"),
        ("OrderLine.item,", "OrderLine.itme,", "OrderLine has no field 'itme', did you mean"),
        ("columns=2", "colums=2", "OrderForm.sec_main: colums: unknown option, did you mean"),
        ("columns=2", "columns=0", "OrderForm.sec_main: columns: must be greater than"),
        ("width=80", "width=-1", "OrderForm.sec_lines: .*width: must be greater than 0"),
        ('Tab("Details")', 'Tab(" ")', "OrderForm.tab_details: label: must match"),
        (
            'id="f_note"',
            'id="f_customer"',
            "OrderForm.sec_main: 1: the id 'f_customer' is",
        ),
        ("class OrderForm", "class Form", "Form: the form of Order is called OrderForm"),
        ("    entity = Order\n\n    sec_top", "    sec_top", "OrderForm.entity: name the class"),
        (
            "    entity = Order\n\n    sec_top",
            '    entity = "shop.Order"\n\n    sec_top',
            "OrderForm.entity: name the class",
        ),
        ("sec_top = Section(", "sec_top = Columns(", "OrderForm.sec_top: must be a tab or section"),
        ("sec_top = Section(Order.status)", "sec_top = Order.status", "must be a tab or section"),
        ("sort=descending(Order.day)", 'sort="dya"', "OrderList.tbl_orders: Order has no field"),
        ("group_by=Order.status,\n", "", "group_by"),
        ("card_limit=5", "card_limit=0", "OrderKanban.kb_orders: card_limit: must be"),
        (
            '    tbl_orders = Columns(Order.customer, "name", sort=descending(Order.day))\n',
            "",
            "OrderList: has no Columns",
        ),
    ],
)
def test_a_mistake_names_file_line_and_element(
    tmp_path: Path, old: str, new: str, message: str
) -> None:
    text = ORDER.replace(old, new, 1)
    assert text != ORDER
    with pytest.raises(DefinitionError, match=message) as caught:
        _load(tmp_path, order=text)
    assert "order.py:" in str(caught.value)


def test_only_an_entity_of_a_neighbour_has_fields(tmp_path: Path) -> None:
    """A field that has no entity would give its attributes away, such as a path."""
    line = f"{LINE}\n\nNOTE = Data()\n"
    order = ORDER.replace("import OrderLine", "import NOTE, OrderLine")
    with pytest.raises(DefinitionError, match=r"order\.py:.*only entities have fields: 'origin'"):
        _load(tmp_path, line=line, order=order.replace("Order.status)", "NOTE.origin)", 1))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"layout": []}, "layout: needs at least 1"),
        ({"layout": [{"panel": {"id": "a"}}]}, "layout/0: is no element of a layout"),
        ({"layout": ["a"]}, "layout/0: is no element of a layout"),
        ({"layout": LAYOUTS["list"]}, "layout/0: is not possible in the type 'form'"),
        ({"view": "Other.form"}, "view: must be 'Order.form'"),
        ({"type": "report", "view": "Order.report"}, "type: must be 'form'"),
        (
            {"type": "list", "view": "Order.list", "layout": LAYOUTS["list"] * 2},
            "needs one element",
        ),
        (
            {"layout": [{"section": {"id": "a", "colums": 2}}]},
            "layout/0/section/colums: unknown opt",
        ),
        ({"layout": [{"section": {}}]}, "layout/0/section/id: is missing"),
        # The web app looks for fields beside the section only, so these were never shown.
        ({"layout": [{"section": {"id": "a", "children": []}}]}, "section/children: is not poss"),
        ({"layout": [{"section": {"id": "a"}, "children": [{"tab": {"id": "b"}}]}]}, "children/0"),
        ({"layout": [{"section": {"id": "a"}}, {"section": {"id": "a"}}]}, "layout/1: the id 'a'"),
        ({"module": "shop"}, "module: "),
    ],
)
def test_a_mistake_in_data_names_its_place(change: dict[str, Any], message: str) -> None:
    with pytest.raises(DefinitionError, match=message):
        ViewDefinition.from_json({**_data("form", FORM), **change}, source="app")


def test_yaml_views_beside_python_are_refused(tmp_path: Path) -> None:
    """Otherwise a view that somebody adds in YAML would be missing without a word."""
    left = tmp_path / "metadata" / "views" / "order.form.yaml"
    left.parent.mkdir(parents=True)
    left.write_text("view: Order.form\n", encoding="utf-8")
    with pytest.raises(
        DefinitionError, match=r"order\.form\.yaml: .* convert this file or delete it"
    ):
        _load(tmp_path)


def test_yaml_views_are_read_until_the_module_has_one_in_python(tmp_path: Path) -> None:
    """The entities and the views of a module can be converted one after the other."""
    left = tmp_path / "metadata" / "views" / "order.list.yaml"
    left.parent.mkdir(parents=True)
    left.write_text(json.dumps(_data("list", LAYOUTS["list"])), encoding="utf-8")
    entity = ORDER[: ORDER.index("class OrderCalendar")]
    [view] = _load(tmp_path, order=entity).views
    assert view.definition.key == "shop.Order.list"


def test_two_views_of_one_type_are_refused(tmp_path: Path) -> None:
    _load(tmp_path)
    (tmp_path / "definitions" / "other.py").write_text(
        "from erp_core.definitions import Columns, ListView\n"
        "from .order import Order\n\n\n"
        "class OrderList(ListView):\n    entity = Order\n    tbl = Columns(Order.day)\n"
    )
    with pytest.raises(DefinitionError, match=r"'shop\.Order\.list' is declared twice"):
        _load(tmp_path)


def test_the_standard_columns_are_those_of_the_records() -> None:
    assert set(STANDARD_COLUMNS) < memory.STANDARD_COLUMNS
