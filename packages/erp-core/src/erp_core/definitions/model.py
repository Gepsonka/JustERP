"""A definition as data: checked, immutable, and the same in both directions (ADR 0015).

Shipped definitions are written as classes (:mod:`erp_core.definitions.entity`)
and those made in the app arrive as JSON. Both end up as a :class:`Definition`,
which holds nothing but plain JSON, so everything behind it (``meta.*``, the
compiler, exports) sees no difference.
"""

from __future__ import annotations

import difflib
import json
from abc import ABC, abstractmethod
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any, ClassVar, Final, Self, TypedDict

from pydantic import ConfigDict, TypeAdapter, ValidationError
from pydantic_core import ErrorDetails

from erp_core.definitions import options
from erp_core.definitions.errors import DefinitionError

__all__ = ["STRICT", "Definition", "Problem", "closed", "suggestion"]

#: Unknown keys are mistakes, and nothing is converted: ``"yes"`` is no boolean.
STRICT: Final = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

type Path = tuple[str | int, ...]

_NOTHING: Final = object()


@dataclass(frozen=True, slots=True)
class Problem:
    """One broken rule: where in the data, and what is wrong."""

    path: Path
    message: str


def closed(name: str, keys: Mapping[str, Any]) -> type:
    """A strict typed dict that is put together from annotations declared elsewhere."""
    built: type = TypedDict(name, dict(keys), total=False)  # type: ignore[misc]  # from data
    built.__pydantic_config__ = STRICT  # type: ignore[attr-defined]  # read by Pydantic
    return built


@dataclass(frozen=True, slots=True, init=False)
class Definition(ABC):
    """One definition. Two are equal when their data is, whatever the order of the keys."""

    #: The data as JSON text with sorted keys: hashable, and nobody can change it.
    text: str

    #: What messages call it.
    kind: ClassVar[str]

    def __init__(self, data: Mapping[str, Any], locate: Callable[[Problem], str]) -> None:
        """Check ``data``; ``locate`` says where a problem is, as the start of its message."""
        problems = self.problems(data)
        if problems:
            raise DefinitionError(
                "\n".join(f"{locate(problem)}: {problem.message}" for problem in problems)
            )
        text = json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False)
        object.__setattr__(self, "text", text)

    @classmethod
    def from_json(cls, data: Mapping[str, Any], *, source: str = "definition") -> Self:
        """The definition that ``data`` describes; ``source`` names it in messages.

        Raises :class:`DefinitionError` with every problem, one per line.
        """
        return cls(data, lambda problem: f"{source}: {_data_location(problem.path, data)}")

    def to_json(self) -> dict[str, Any]:
        """The data as plain JSON values; the caller may change them."""
        data: dict[str, Any] = json.loads(self.text)
        return data

    @property
    @abstractmethod
    def key(self) -> str:
        """What the rest of the system calls it."""

    @classmethod
    @abstractmethod
    def schema(cls) -> type:
        """The typed dict that describes its data."""

    @classmethod
    def problems(cls, data: object) -> list[Problem]:
        """Every rule that ``data`` breaks."""
        try:
            _adapter(cls).validate_python(data)
        except ValidationError as error:
            known = {*cls.schema().__annotations__, *_option_names()}
            return _readable(error.errors(include_url=False), data, known)
        return []

    @classmethod
    def json_schema(cls) -> dict[str, Any]:
        """The rules as JSON Schema, for editors and forms."""
        return _adapter(cls).json_schema()


@cache
def _adapter(kind: type[Definition]) -> TypeAdapter[Any]:
    return TypeAdapter(kind.schema())


# -- Messages ------------------------------------------------------------------
def _readable(
    errors: Iterable[ErrorDetails], data: object, known: Collection[str]
) -> list[Problem]:
    return [Problem(_path(error, data), _message(error, known)) for error in errors]


def _path(error: ErrorDetails, data: object) -> Path:
    """The place in ``data``; Pydantic also names the variant of a union it tried."""
    path: list[str | int] = []
    node = data
    for part in error["loc"]:
        child = _child(node, part)
        if child is not _NOTHING:
            path.append(part)
            node = child
    if error["type"] == "missing":
        path.append(error["loc"][-1])
    return tuple(path)


def _message(error: ErrorDetails, known: Collection[str]) -> str:
    kind, value, context = error["type"], error["input"], error.get("ctx", {})
    if kind == "missing":
        return "is missing"
    if kind == "extra_forbidden":
        return _refused_option(error, known)
    if kind == "union_tag_not_found":
        return "'type' is missing"
    if kind == "union_tag_invalid":
        return f"unknown type {context['tag']!r}, must be one of {context['expected_tags']}"
    if kind == "too_short":
        return f"needs at least {context['min_length']}"
    text = error["msg"].replace("Input should be", "must be").replace("String should", "must")
    return f"{text}, got {_shortened(value)}"


def _refused_option(error: ErrorDetails, known: Collection[str]) -> str:
    option = str(error["loc"][-1])
    if option not in known:
        return f"unknown option{suggestion(option, known)}"
    # ("fields", 3, "int", "options", "currency_field"): fields have the type in the path.
    match error["loc"]:
        case (_, int(), str() as field_type, _, *_):
            return f"is not possible for the type {field_type!r}"
    return "is not possible here"


def suggestion(option: str, known: Iterable[str]) -> str:
    """The end of a message about an unknown option."""
    close = difflib.get_close_matches(option, sorted(known), n=1)
    return f", did you mean {close[0]!r}?" if close else ""


def _option_names() -> set[str]:
    """Every option that a block, field or column can have."""
    return {
        key
        for declared in vars(options).values()
        if isinstance(declared, type)
        for key in getattr(declared, "__annotations__", {})
    }


def _shortened(value: object, limit: int = 80) -> str:
    text = repr(value)
    return text if len(text) <= limit else f"{text[:limit]}..."


def _data_location(path: Path, data: object) -> str:
    """``fields/3 (total)/width``: positions, with the name of what is there."""
    parts: list[str] = []
    node = data
    for part in path:
        node = _child(node, part)
        named = isinstance(part, int) and isinstance(node, dict) and "name" in node
        parts.append(f"{part} ({node['name']})" if named and isinstance(node, dict) else str(part))
    return "/".join(parts) or "<root>"


def _child(node: object, part: str | int) -> object:
    if isinstance(node, dict) and part in node:
        return node[part]
    if isinstance(node, list) and isinstance(part, int):
        return node[part]
    return _NOTHING
