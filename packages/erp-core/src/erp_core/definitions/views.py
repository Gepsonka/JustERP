"""Views: how the records of an entity are shown (ARCHITECTURE.md section 7.4).

They stand below their entity, in the same file. An attribute of a view is an
element of its layout and its name is the id of the element. Other modules and
companies change a view by these ids, so a released id stays as it is.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from functools import cache
from typing import (
    Annotated,
    Any,
    ClassVar,
    Final,
    Literal,
    Required,
    Union,
    Unpack,
    get_args,
    override,
)

from pydantic import Discriminator, Tag
from pydantic import Field as Rule

from erp_core.definitions.classes import Body, Declared, read_class
from erp_core.definitions.entity import Entity
from erp_core.definitions.errors import DefinitionError
from erp_core.definitions.fields import Field
from erp_core.definitions.model import Definition, Path, Problem, closed, suggestion
from erp_core.definitions.options import (
    MAX_PARTS,
    BoardArgs,
    BoardElement,
    CalendarElement,
    IndexPart,
    PlaceArgs,
    SectionArgs,
    SectionElement,
    StandardColumn,
    TabElement,
    TableElement,
    Target,
)
from erp_core.definitions.parts import Part

__all__ = [
    "STANDARD_COLUMNS",
    "Board",
    "Calendar",
    "CalendarView",
    "Columns",
    "FormView",
    "Grid",
    "KanbanView",
    "ListView",
    "Place",
    "Section",
    "Shown",
    "Tab",
    "View",
    "ViewDefinition",
]

#: The columns that every entity has and a view can show.
STANDARD_COLUMNS: Final[tuple[str, ...]] = get_args(StandardColumn.__value__)


#: A field of the entity of the view.
type Named = Field | StandardColumn


class Place:
    """A field of a view with more to say than that it is there.

    ``Place(PrintFormat.margin_top_mm, id="f_margin_top")``
    """

    __slots__ = ("_name", "_options")

    def __init__(self, field: Named, /, **options: Unpack[PlaceArgs]) -> None:
        self._name = _name_of(field)
        self._options = options

    def element(self, kind: str, prefix: str) -> dict[str, Any]:
        """Its element in the layout, with the id ``<prefix>_<field>`` unless it says another."""
        return {kind: {"id": f"{prefix}_{self._name}", "field": self._name, **self._options}}


type Shown = Named | Place


class Grid(Place):
    """A field with rows, and which columns its grid shows.

    ``Grid(DeliveryNote.lines, DeliveryNoteLine.item, DeliveryNoteLine.qty, prefix="line")``
    The id of a column is ``c_<prefix>_<field>``. Without a ``Grid`` the child
    entity says which columns are there (``in_grid``).
    """

    __slots__ = ("_columns",)

    def __init__(self, field: Field, /, *columns: Shown, prefix: str) -> None:
        super().__init__(field)
        self._columns = [_element(column, "column", f"c_{prefix}") for column in columns]

    @override
    def element(self, kind: str, prefix: str) -> dict[str, Any]:
        return {**super().element(kind, prefix), "children": self._columns}


# -- Elements: the attributes of a view ----------------------------------------
class Element(Part):
    """An element of a layout, with the name of the attribute as its id."""

    #: What the data calls it.
    kind: ClassVar[str]

    def __init__(
        self, options: Mapping[str, Any], children: Iterable[Mapping[str, Any]] | None = None
    ) -> None:
        below = {} if children is None else {"children": list(children)}
        super().__init__({self.kind: dict(options), **below})

    @override
    def _named_data(self, name: str) -> dict[str, Any]:
        data = self.data
        return {**data, self.kind: {"id": name, **data[self.kind]}}


class Tab(Element):
    """A tab of a form. The sections below it are in it, up to the next tab."""

    kind = "tab"

    def __init__(self, label: str) -> None:
        super().__init__({"label": label}, [])


class Section(Element):
    """Fields of a form that belong together, side by side in ``columns``."""

    kind = "section"

    def __init__(self, *fields: Shown, **options: Unpack[SectionArgs]) -> None:
        super().__init__(options, [_element(field, "field", "f") for field in fields])


class Columns(Element):
    """The columns of a list, and how it is sorted when it opens."""

    kind = "table"

    def __init__(self, *columns: Shown, sort: Named | IndexPart | None = None) -> None:
        order: dict[str, str] = {}
        if sort is not None:
            part: IndexPart = sort if isinstance(sort, dict) else {"column": _name_of(sort)}
            order = {
                "default_sort_field": part.get("column", ""),
                "default_sort_direction": "desc" if part.get("descending") else "asc",
            }
        super().__init__(order, [_element(column, "column", "c") for column in columns])


class Board(Element):
    """The cards of a kanban view, one column for each value of ``group_by``."""

    kind = "kanban"

    def __init__(
        self,
        *,
        group_by: Named,
        title_field: Named | None = None,
        card_fields: Sequence[Named] = (),
        badge_fields: Sequence[Named] = (),
        **options: Unpack[BoardArgs],
    ) -> None:
        several = {"card_fields": card_fields, "badge_fields": badge_fields}
        super().__init__(
            {
                **_names(group_by=group_by, title_field=title_field),
                **{
                    key: [_name_of(field) for field in fields]
                    for key, fields in several.items()
                    if fields
                },
                **options,
            }
        )


class Calendar(Element):
    """The records of a calendar view, each on its day."""

    kind = "calendar"

    def __init__(
        self,
        *,
        date_field: Named,
        end_field: Named | None = None,
        title_field: Named | None = None,
        color_by: Named | None = None,
    ) -> None:
        super().__init__(
            _names(
                date_field=date_field,
                end_field=end_field,
                title_field=title_field,
                color_by=color_by,
            )
        )


def _names(**fields: Named | None) -> dict[str, str]:
    """The names of the fields that are given."""
    return {key: _name_of(field) for key, field in fields.items() if field is not None}


def _name_of(field: object) -> str:
    """The name of a field, which is what a layout holds. The loader adds the line."""
    if isinstance(field, Field) and field.name:
        return field.name
    if isinstance(field, str):
        return field
    what = "a field that no entity has" if isinstance(field, Field) else type(field).__name__
    raise TypeError(f"name a field of the entity, like SalesOrder.customer, not {what}")


def _element(shown: Shown, kind: str, prefix: str) -> dict[str, Any]:
    place = shown if isinstance(shown, Place) else Place(shown)
    return place.element(kind, prefix)


# -- Views ---------------------------------------------------------------------
class View:
    """What the views have in common; a definition file uses one of the classes below."""

    entity: ClassVar[type[Entity]]

    _declared: ClassVar[Declared[ViewDefinition]]
    _type: ClassVar[str]
    _accepts: ClassVar[tuple[type[Element], ...]]

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        if View in cls.__bases__:
            return  # one of the four kinds of views
        body = read_class(cls, cls.__bases__[0], *cls._accepts)
        entity = _entity_of(body)
        name = f"{entity.__name__}{cls._type.capitalize()}"
        if cls.__name__ != name:
            raise DefinitionError(
                f"{body.origin}: {cls.__name__}: the {cls._type} of {entity.__name__} is"
                f" called {name}"
            )
        if not body.parts:
            kinds = " or ".join(element.__name__ for element in cls._accepts)
            raise DefinitionError(f"{body.origin}: {name}: has no {kinds}")
        elements = dict(_layout(body))
        data = {
            "view": f"{entity.__name__}.{cls._type}",
            "entity": _key_of(entity),
            "type": cls._type,
            "layout": _nested(elements),
        }
        cls._declared = Declared(
            ViewDefinition, data, body.origin, lambda problem: _locate(body, elements, problem)
        )
        _check_fields(body, entity)


class FormView(View):
    """The form of an entity, defined by its subclass.

    ::

        class SalesOrderForm(FormView):
            entity = SalesOrder

            tab_details = Tab("Details")
            sec_main = Section(SalesOrder.customer, SalesOrder.order_date, columns=2)
            sec_lines = Section(SalesOrder.lines, label="Lines")
    """

    _type = "form"
    _accepts = (Tab, Section)


class ListView(View):
    """The list of an entity, defined by its subclass.

    ::

        class SalesOrderList(ListView):
            entity = SalesOrder

            tbl_sales_orders = Columns(
                SalesOrder.customer, SalesOrder.status, sort=descending("modified_at")
            )
    """

    _type = "list"
    _accepts = (Columns,)


class KanbanView(View):
    """The board of an entity, defined by its subclass.

    ::

        class SalesOrderKanban(KanbanView):
            entity = SalesOrder

            kb_sales_orders = Board(group_by=SalesOrder.status, card_fields=[SalesOrder.customer])
    """

    _type = "kanban"
    _accepts = (Board,)


class CalendarView(View):
    """The calendar of an entity, defined by its subclass.

    ::

        class TaskCalendar(CalendarView):
            entity = Task

            cal_tasks = Calendar(date_field=Task.due_date, title_field=Task.title)
    """

    _type = "calendar"
    _accepts = (Calendar,)


def _entity_of(body: Body) -> type[Entity]:
    entity = body.options.get("entity")
    if isinstance(entity, type) and issubclass(entity, Entity) and entity is not Entity:
        return entity
    raise DefinitionError(
        f"{body.line_of('entity')}: {body.owner.__name__}.entity: name the class of the entity"
    )


def _key_of(entity: type[Entity]) -> str:
    data = entity._declared.data  # noqa: SLF001 one package
    return f"{data.get('module')}.{data['entity']}"


def _layout(body: Body) -> Iterator[tuple[Path, Part]]:
    """The elements with their place in the layout: sections are in the tab above them."""
    top = below = -1
    tab = False
    for part in body.parts:
        if tab and isinstance(part, Section):
            below += 1
            yield ("layout", top, "children", below), part
            continue
        top += 1
        below = -1
        tab = isinstance(part, Tab)
        yield ("layout", top), part


def _nested(elements: Mapping[Path, Part]) -> list[dict[str, Any]]:
    layout: list[dict[str, Any]] = []
    for path, part in elements.items():
        siblings = layout if len(path) == len(("layout", 0)) else layout[-1]["children"]
        siblings.append(part.data)
    return layout


def _locate(body: Body, elements: Mapping[Path, Part], problem: Problem) -> str:
    """Where a problem is written: the innermost element that holds it."""
    owner = body.owner.__name__
    for path in sorted(elements, key=len, reverse=True):
        if problem.path[: len(path)] == path:
            part = elements[path]
            # What comes next is the kind of the element or `children`.
            rest = ".".join(str(step) for step in problem.path[len(path) + 1 :])
            return f"{part.origin}: {owner}.{part.name}" + (f": {rest}" if rest else "")
    return f"{body.origin}: {owner}"


def _check_fields(body: Body, entity: type[Entity]) -> None:
    """Every field that the view names is one of its entity.

    The columns below a field with rows belong to another entity: the sync
    looks at those.
    """
    own = [part.name for part in vars(entity).values() if isinstance(part, Field)]
    known = {*STANDARD_COLUMNS, *own}
    problems = [
        f"{part.origin}: {body.owner.__name__}.{part.name}: {entity.__name__} has no field"
        f" {name!r}{suggestion(name, known)}"
        for part in body.parts
        for name in named_fields(part.data)
        if name not in known
    ]
    if problems:
        raise DefinitionError("\n".join(problems))


#: The options that name a field, and those that name several.
_NAMES_ONE: Final = (
    *("field", "default_sort_field"),
    *("group_by", "title_field", "date_field", "end_field", "color_by"),
)
_NAMES_SEVERAL: Final = ("card_fields", "badge_fields")


def named_fields(element: Mapping[str, Any]) -> Iterator[str]:
    """The fields that an element names, without the columns of a grid."""
    for kind, options in element.items():
        if kind != "children":
            yield from (options[key] for key in _NAMES_ONE if key in options)
            for key in _NAMES_SEVERAL:
                yield from options.get(key, ())
        elif "field" not in element:
            for child in options:
                yield from named_fields(child)


# -- Data ----------------------------------------------------------------------
_ELEMENTS: Final[Mapping[str, Any]] = {
    "tab": TabElement,
    "section": SectionElement,
    "table": TableElement,
    "kanban": BoardElement,
    "calendar": CalendarElement,
}
#: The elements at the top of each type of view.
_TOP: Final[Mapping[str, tuple[str, ...]]] = {
    view._type: tuple(element.kind for element in view._accepts)  # noqa: SLF001 one module
    for view in (FormView, ListView, KanbanView, CalendarView)
}


def _tag_of(element: object) -> str | None:
    """Which element it is. The tag is no key of the data, so messages leave it out."""
    kinds = [kind for kind in _ELEMENTS if isinstance(element, dict) and kind in element]
    return f"a {kinds[0]}" if kinds else None


class ViewDefinition(Definition):
    """A view as data."""

    __slots__ = ()
    kind: ClassVar[str] = "view"

    @property
    @override
    def key(self) -> str:
        data = self.to_json()
        return f"{data['entity'].partition('.')[0]}.{data['view']}"

    @classmethod
    @override
    def contradictions(cls, data: Mapping[str, Any]) -> list[Problem]:
        entity, view_type, layout = data["entity"].partition(".")[2], data["type"], data["layout"]
        name = f"{entity}.{view_type}"
        problems = [Problem(("view",), f"must be {name!r}")] if data["view"] != name else []
        problems += [
            Problem(("layout", index), f"is not possible in the type {view_type!r}")
            for index, element in enumerate(layout)
            if not set(_TOP[view_type]) & set(element)
        ]
        if view_type != "form" and len(layout) != 1:
            problems.append(Problem(("layout",), f"needs one element, has {len(layout)}"))
        return problems or _repeated_ids(layout)

    @classmethod
    @override
    @cache
    def schema(cls) -> type:
        elements: Any = Union[  # noqa: UP007 put together here
            tuple(Annotated[element, Tag(f"a {kind}")] for kind, element in _ELEMENTS.items())
        ]
        return closed(
            "ViewDefinition",
            {
                "view": Required[Annotated[str, Rule(min_length=1)]],
                "entity": Required[Target],
                "type": Required[Literal[tuple(_TOP)]],
                "layout": Required[
                    Annotated[
                        list[Annotated[elements, Discriminator(_tag_of)]],
                        Rule(min_length=1, max_length=MAX_PARTS),
                    ]
                ],
            },
        )


def _repeated_ids(layout: list[Any]) -> list[Problem]:
    """Elements with an id that another one has: a patch would change the wrong one."""
    seen: set[str] = set()
    problems = []
    waiting: list[tuple[Path, Any]] = [
        (("layout", place), node) for place, node in enumerate(layout)
    ]
    for path, element in waiting:
        for kind, options in element.items():
            if kind == "children":
                waiting += [((*path, kind, place), child) for place, child in enumerate(options)]
            elif options["id"] in seen:
                problems.append(Problem(path, f"the id {options['id']!r} is there twice"))
            else:
                seen.add(options["id"])
    return problems
