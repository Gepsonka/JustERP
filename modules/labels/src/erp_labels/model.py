"""Label stock and label templates: the shapes everything else works on.

All lengths are millimetres, font sizes are points. A template places its
elements relative to the edges or the centre of the label, so one template
fits several label sizes; ``sizes`` holds what still has to differ for one
size.

A tenant never edits a template a module ships. Its changes are kept as a
**layer** (:func:`diff_layer`) that holds only the differences, keyed by
element id, and :func:`apply_layer` puts them on top of whatever the
module ships today. An update of the module therefore reaches the tenant,
except where the tenant changed the same property.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from typing import Annotated, Any, Final, Literal

from erp_core import errors
from erp_core.expressions import ExpressionError, parse
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

__all__ = [
    "MAX_ELEMENTS",
    "PAGE_SIZES",
    "BarcodeElement",
    "BoxElement",
    "Definition",
    "Element",
    "FieldElement",
    "Layer",
    "LineElement",
    "LocalText",
    "Stock",
    "TextElement",
    "apply_layer",
    "definition_for_size",
    "diff_layer",
    "localize",
    "parse_definition",
    "parse_layer",
    "parse_stock",
    "size_key",
]

MAX_ELEMENTS: Final = 60
MAX_SIZES: Final = 20
MAX_TEXT: Final = 500
MAX_ROLL_MM: Final = 300

#: Sheet sizes in mm (portrait; label sheets are always fed portrait).
PAGE_SIZES: Final[dict[str, tuple[float, float]]] = {
    "A4": (210.0, 297.0),
    "Letter": (215.9, 279.4),
}

#: Rounding slack when millimetres typed by hand are compared.
EPSILON: Final = 0.01

_ID = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_SIZE_KEY = re.compile(r"^\d{1,3}(\.\d{1,2})?x\d{1,3}(\.\d{1,2})?$")
_LANGUAGE = re.compile(r"^[a-z]{2}(-[A-Z]{2})?$")


def _check_local_text(value: str | dict[str, str]) -> str | dict[str, str]:
    if isinstance(value, str):
        if len(value) > MAX_TEXT:
            raise ValueError(f"at most {MAX_TEXT} characters")
        return value
    if not value:
        raise ValueError("needs a text for at least one language")
    for language, text in value.items():
        if not _LANGUAGE.match(language):
            raise ValueError(f"{language!r} is not a language code")
        if len(text) > MAX_TEXT:
            raise ValueError(f"at most {MAX_TEXT} characters")
    return value


#: One text for every language, or a map from language code to text.
LocalText = Annotated[str | dict[str, str], AfterValidator(_check_local_text)]


def _check_expression(value: str) -> str:
    try:
        parse(value)
    except ExpressionError as exc:
        raise ValueError(f"invalid expression: {exc}") from exc
    return value


Expression = Annotated[
    str, Field(min_length=1, max_length=MAX_TEXT), AfterValidator(_check_expression)
]
Millimetres = Annotated[float, Field(ge=-500, le=500, allow_inf_nan=False)]
Length = Annotated[float, Field(ge=0, le=500, allow_inf_nan=False)]
Points = Annotated[float, Field(ge=3, le=200, allow_inf_nan=False)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Placed(_Strict):
    """Position and size of an element.

    ``x``/``y`` are the distance from the edge named by the anchor (inwards),
    or from the centre (right and down are positive). With ``stretch`` the
    element spans the label: ``x``/``y`` is the margin at the left/top and
    ``margin_end_x``/``margin_end_y`` the one at the right/bottom.
    """

    id: str
    anchor_x: Literal["left", "center", "right", "stretch"] = "left"
    anchor_y: Literal["top", "middle", "bottom", "stretch"] = "top"
    x: Millimetres = 0
    y: Millimetres = 0
    width: Length = 0
    height: Length = 0
    margin_end_x: Millimetres = 0
    margin_end_y: Millimetres = 0
    hidden: bool = False

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not _ID.match(value):
            raise ValueError("lower-case letters, digits and _ only, starting with a letter")
        return value


class _TextStyle(_Placed):
    font_size: Points = 10
    bold: bool = False
    align: Literal["left", "center", "right"] = "left"
    valign: Literal["top", "middle", "bottom"] = "top"
    #: Break long text into lines; otherwise it stays on one line.
    wrap: bool = False
    #: Fewer lines than the box could hold (only with ``wrap``).
    max_lines: Annotated[int, Field(ge=1, le=50)] | None = None
    #: Smallest size the text may shrink to; without it the size is fixed.
    min_font_size: Points | None = None

    @model_validator(mode="after")
    def _shrink_range(self) -> _TextStyle:
        if self.min_font_size is not None and self.min_font_size > self.font_size:
            raise ValueError("min_font_size must not be larger than font_size")
        return self


class TextElement(_TextStyle):
    """The same text on every label."""

    type: Literal["text"]
    text: LocalText


class FieldElement(_TextStyle):
    """The value of an expression, with optional text around it."""

    type: Literal["field"]
    value: Expression
    prefix: LocalText = ""
    suffix: LocalText = ""


class BarcodeElement(_Placed):
    """A barcode of the value of an expression."""

    type: Literal["barcode"]
    symbology: Literal["code128", "ean13", "qr", "datamatrix"]
    value: Expression
    #: Print the encoded text below a one-dimensional code.
    show_text: bool = True
    align: Literal["left", "center", "right"] = "center"


class LineElement(_Placed):
    """A straight line: the longer side of the box is its direction."""

    type: Literal["line"]
    thickness: Annotated[float, Field(ge=0.1, le=10)] = 0.3


class BoxElement(_Placed):
    """A rectangle outline."""

    type: Literal["box"]
    thickness: Annotated[float, Field(ge=0.1, le=10)] = 0.3


Element = Annotated[
    TextElement | FieldElement | BarcodeElement | LineElement | BoxElement,
    Field(discriminator="type"),
]


class Definition(_Strict):
    """What one label looks like and how many labels a document gives."""

    #: Child table field: one label per row, ``doc`` is the row and
    #: ``doc.parent`` the document. Without it a document gives one label.
    rows: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,62}$")] | None = None
    #: Suggested number of labels per row (rounded up, at least 1).
    quantity: Expression | None = None
    elements: Annotated[list[Element], Field(min_length=1, max_length=MAX_ELEMENTS)]
    #: ``"50x30"`` -> element id -> properties that differ on that label size.
    sizes: Annotated[dict[str, dict[str, dict[str, Any]]], Field(max_length=MAX_SIZES)] = Field(
        default_factory=dict
    )

    @model_validator(mode="after")
    def _consistent(self) -> Definition:
        ids = [element.id for element in self.elements]
        doubled = sorted({item for item in ids if ids.count(item) > 1})
        if doubled:
            raise ValueError(f"element id used twice: {', '.join(doubled)}")
        for key, overrides in self.sizes.items():
            if not _SIZE_KEY.match(key):
                raise ValueError(f"size {key!r} must look like 50x30")
            for element_id, changes in overrides.items():
                if element_id not in ids:
                    raise ValueError(f"size {key}: no element {element_id!r}")
                if {"id", "type"} & changes.keys():
                    raise ValueError(f"size {key}: id and type of {element_id!r} are fixed")
        return self


class Layer(_Strict):
    """A tenant's changes to a template a module ships."""

    rows: str | None = None
    quantity: str | None = None
    #: Changed properties of shipped elements, by element id.
    elements: dict[str, dict[str, Any]] = Field(default_factory=dict)
    #: Elements the tenant added.
    add: list[dict[str, Any]] = Field(default_factory=list, max_length=MAX_ELEMENTS)
    #: Changed or added size overrides; ``null`` drops a shipped one.
    sizes: dict[str, dict[str, dict[str, Any] | None]] = Field(
        default_factory=dict, max_length=MAX_SIZES
    )


def _misfit(code: str, field: str, message: str, **params: float) -> PydanticCustomError:
    """Measures that contradict each other, reported at the ``field`` to correct."""
    rounded = {name: round(value, 2) for name, value in params.items()}
    return PydanticCustomError(f"labels.error.{code}", message, {"field": field, **rounded})


class Stock(_Strict):
    """The physical label: a roll of labels or a sheet with a grid."""

    kind: Literal["roll", "sheet"] = "roll"
    width_mm: Annotated[float, Field(ge=5, le=300, allow_inf_nan=False)]
    height_mm: Annotated[float, Field(ge=5, le=300, allow_inf_nan=False)]
    #: Roll: space between labels, used between the columns of a roll with
    #: several labels side by side.
    gap_mm: Annotated[float, Field(ge=0, le=50)] = 3
    columns: Annotated[int, Field(ge=1, le=20)] = 1
    #: ``landscape`` prints the label turned by 90 degrees.
    orientation: Literal["portrait", "landscape"] = "portrait"
    page_size: Literal["A4", "Letter"] = "A4"
    rows: Annotated[int, Field(ge=1, le=60)] = 1
    margin_left_mm: Annotated[float, Field(ge=0, le=200)] = 0
    margin_top_mm: Annotated[float, Field(ge=0, le=200)] = 0
    #: Distance between the left (top) edges of neighbouring labels.
    pitch_x_mm: Annotated[float, Field(ge=0, le=300)] = 0
    pitch_y_mm: Annotated[float, Field(ge=0, le=300)] = 0

    @model_validator(mode="after")
    def _fits(self) -> Stock:
        if self.kind == "roll":
            if self.roll_width > MAX_ROLL_MM:
                raise _misfit(
                    "stock_roll_width",
                    "columns",
                    f"the labels need {self.roll_width:g} mm, a roll can be at most"
                    f" {MAX_ROLL_MM} mm wide",
                    needed=self.roll_width,
                    limit=MAX_ROLL_MM,
                )
            return self
        page_width, page_height = PAGE_SIZES[self.page_size]
        if self.columns > 1 and self.pitch_x_mm < self.width_mm - EPSILON:
            raise _misfit(
                "stock_pitch_x",
                "pitch_x_mm",
                "the horizontal pitch must be at least the label width",
                width=self.width_mm,
            )
        if self.rows > 1 and self.pitch_y_mm < self.height_mm - EPSILON:
            raise _misfit(
                "stock_pitch_y",
                "pitch_y_mm",
                "the vertical pitch must be at least the label height",
                height=self.height_mm,
            )
        right = self.margin_left_mm + (self.columns - 1) * self.pitch_x_mm + self.width_mm
        bottom = self.margin_top_mm + (self.rows - 1) * self.pitch_y_mm + self.height_mm
        if right > page_width + EPSILON:
            raise _misfit(
                "stock_sheet_width",
                "columns" if self.columns > 1 else "width_mm",
                f"the labels need {right:g} mm, the sheet is {page_width:g} mm wide",
                needed=right,
                available=page_width,
            )
        if bottom > page_height + EPSILON:
            raise _misfit(
                "stock_sheet_height",
                "rows" if self.rows > 1 else "height_mm",
                f"the labels need {bottom:g} mm, the sheet is {page_height:g} mm high",
                needed=bottom,
                available=page_height,
            )
        return self

    @property
    def roll_width(self) -> float:
        """Width of a whole roll, all columns included."""
        return self.columns * self.width_mm + (self.columns - 1) * self.gap_mm

    @property
    def canvas(self) -> tuple[float, float]:
        """Width and height of the label as a person reads it."""
        if self.orientation == "landscape":
            return self.height_mm, self.width_mm
        return self.width_mm, self.height_mm

    @property
    def per_sheet(self) -> int:
        """Labels on one full sheet."""
        return self.rows * self.columns


#: Range errors of pydantic: the limit in their context, and our text for them.
_RANGES: Final = {
    "greater_than_equal": ("ge", "labels.error.at_least"),
    "less_than_equal": ("le", "labels.error.at_most"),
}


def _raise(exc: ValidationError, what: str) -> errors.ValidationError:
    problems = []
    code, params = None, {}
    for item in exc.errors(include_url=False, include_input=False):
        # pydantic names the union member too ("elements.0.text.width").
        path = ".".join(str(part) for part in item["loc"])
        problem = {"field": path or what, "message": item["msg"]}
        context = item.get("ctx", {})
        if item["type"].startswith("labels."):
            # The check of the whole stock: always the only problem.
            code = item["type"]
            params = {name: value for name, value in context.items() if name != "field"}
            problem.update(field=context["field"], code=code)
        elif item["type"] in _RANGES:
            limit, problem["code"] = _RANGES[item["type"]]
            problem["limit"] = f"{context[limit]:g}"
        problems.append(problem)
    first = problems[0]
    return errors.ValidationError(
        f"invalid {what}: {first['field']}: {first['message']}",
        code=code,
        params=params,
        field_errors=problems,
    )


def parse_definition(raw: Any) -> Definition:
    """Validate a template definition, every size override included."""
    try:
        definition = Definition.model_validate(raw)
        for key in definition.sizes:
            _with_overrides(definition, key)
    except ValidationError as exc:
        raise _raise(exc, "label template") from exc
    return definition


def parse_layer(raw: Any) -> Layer:
    """Validate the shape of a layer (its effect: :func:`apply_layer`)."""
    try:
        return Layer.model_validate(raw)
    except ValidationError as exc:
        raise _raise(exc, "label template changes") from exc


def parse_stock(raw: Mapping[str, Any]) -> Stock:
    """Validate a label stock."""
    try:
        return Stock.model_validate(dict(raw))
    except ValidationError as exc:
        raise _raise(exc, "label stock") from exc


def size_key(width: float, height: float) -> str:
    """The ``sizes`` key of a label size: ``50x30``, ``63.5x38.1``."""
    return f"{round(width, 2):g}x{round(height, 2):g}"


def _with_overrides(definition: Definition, key: str) -> list[Any]:
    overrides = definition.sizes[key]
    raw = [
        {**element.model_dump(), **overrides.get(element.id, {})} for element in definition.elements
    ]
    return list(Definition.model_validate({"elements": raw}).elements)


def definition_for_size(definition: Definition, width: float, height: float) -> list[Any]:
    """The elements for one label size, hidden ones left out."""
    key = size_key(width, height)
    elements = _with_overrides(definition, key) if key in definition.sizes else definition.elements
    return [element for element in elements if not element.hidden]


def localize(text: str | Mapping[str, str], language: str) -> str:
    """The text for ``language``, else English, else the first one there is."""
    if isinstance(text, str):
        return text
    for candidate in (language, language.partition("-")[0], "en"):
        if candidate in text:
            return text[candidate]
    return next(iter(text.values()), "")


def _plain(definition: Definition) -> dict[str, Any]:
    """The definition as JSON without the properties left at their default."""
    raw = definition.model_dump(mode="json")
    raw["elements"] = [
        {"id": e.id, "type": e.type, **e.model_dump(mode="json", exclude_defaults=True)}
        for e in definition.elements
    ]
    return raw


def _apply_sizes(raw: dict[str, Any], layer: Layer) -> list[str]:
    """Merge the size overrides of a layer; returns the elements that are gone."""
    ids = {str(element.get("id")) for element in raw["elements"]}
    orphans = []
    for key, overrides in layer.sizes.items():
        target = raw["sizes"].setdefault(key, {})
        for element_id, override in overrides.items():
            if element_id not in ids:
                orphans.append(element_id)
            elif override is None:
                target.pop(element_id, None)
            else:
                target[element_id] = copy.deepcopy(override)
    raw["sizes"] = {key: value for key, value in raw["sizes"].items() if value}
    return orphans


def apply_layer(base: Definition, layer: Layer) -> tuple[Definition, list[str]]:
    """The shipped template with the tenant's changes.

    The second result names the element ids the changes refer to but the
    module no longer ships: those changes have no effect.
    """
    raw = _plain(base)
    if layer.rows is not None:
        raw["rows"] = layer.rows or None
    if layer.quantity is not None:
        raw["quantity"] = layer.quantity or None
    known = {element["id"]: element for element in raw["elements"]}
    orphans = [key for key in layer.elements if key not in known]
    for element_id, changes in layer.elements.items():
        if element_id in known:
            known[element_id].update(
                {k: copy.deepcopy(v) for k, v in changes.items() if k not in ("id", "type")}
            )
    # An element the module added later under the same id wins over the
    # tenant's: the tenant's gets out of the way instead of breaking the template.
    for element in layer.add:
        if element.get("id") in known:
            orphans.append(str(element.get("id")))
        else:
            raw["elements"].append(copy.deepcopy(element))
    orphans.extend(_apply_sizes(raw, layer))
    return parse_definition(raw), sorted(set(orphans))


def _diff_sizes(
    base: Definition, edited: Definition
) -> dict[str, dict[str, dict[str, Any] | None]]:
    sizes = {}
    for key in sorted(base.sizes.keys() | edited.sizes.keys()):
        old, new = base.sizes.get(key, {}), edited.sizes.get(key, {})
        changed = {
            element_id: new.get(element_id)
            for element_id in sorted(old.keys() | new.keys())
            if old.get(element_id) != new.get(element_id)
        }
        if changed:
            sizes[key] = changed
    return sizes


def diff_layer(base: Definition, edited: Definition) -> Layer:
    """The changes that turn ``base`` into ``edited``.

    A shipped element that is missing from ``edited`` becomes hidden: a
    layer never deletes, so a reset always finds everything again.
    """
    layer = Layer()
    if edited.rows != base.rows:
        layer.rows = edited.rows or ""
    if edited.quantity != base.quantity:
        layer.quantity = edited.quantity or ""
    after = {element.id: element.model_dump(mode="json") for element in edited.elements}
    before = {element.id: element.model_dump(mode="json") for element in base.elements}
    for element_id, old in before.items():
        new = after.get(element_id)
        if new is None or new["type"] != old["type"]:
            layer.elements[element_id] = {"hidden": True}
            continue
        changes = {key: value for key, value in new.items() if value != old.get(key)}
        if changes:
            layer.elements[element_id] = changes
    for element in edited.elements:
        if element.id not in before:
            layer.add.append(
                {
                    "id": element.id,
                    "type": element.type,
                    **element.model_dump(mode="json", exclude_defaults=True),
                }
            )
        elif element.type != before[element.id]["type"]:
            raise errors.ValidationError(
                f"the type of the shipped element {element.id!r} cannot change:"
                " hide it and add a new one"
            )
    layer.sizes = _diff_sizes(base, edited)
    return layer
