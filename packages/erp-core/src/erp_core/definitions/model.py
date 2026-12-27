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
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from functools import cache
from itertools import islice
from typing import Any, ClassVar, Final, Self, TypedDict

from pydantic import ConfigDict, TypeAdapter, ValidationError
from pydantic_core import ErrorDetails

from erp_core.definitions import options
from erp_core.definitions.errors import DefinitionError
from erp_core.definitions.plain import implausible, readable

__all__ = ["MAX_PROBLEMS", "STRICT", "Definition", "Problem", "closed", "limited", "suggestion"]

#: Unknown keys are mistakes, and nothing is converted: ``"yes"`` is no boolean.
STRICT: Final = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

type Path = tuple[str | int, ...]

_NOTHING: Final = object()
#: Postgres cuts longer names.
_LONGEST_NAME: Final = 63
#: The most problems that are listed. Whoever has more of them fixes these first.
MAX_PROBLEMS: Final = 50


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
        """The rules that ``data`` breaks, at most :data:`MAX_PROBLEMS` of them."""
        return limited(cls._problems(data))

    @classmethod
    def _problems(cls, data: object) -> Iterable[Problem]:
        if found := implausible(data):
            return [Problem(path, message) for path, message in found]
        try:
            _adapter(cls).validate_python(data)
        except ValidationError as error:
            known = {*cls.schema().__annotations__, *_option_names()}
            return _problems_of(error.errors(include_url=False), data, known)
        return cls.contradictions(data) if isinstance(data, dict) else []

    @classmethod
    @abstractmethod
    def contradictions(cls, data: Mapping[str, Any]) -> Iterable[Problem]:
        """What does not fit together, in ``data`` whose parts are all well-formed."""

    @classmethod
    def json_schema(cls) -> dict[str, Any]:
        """The rules as JSON Schema, for editors and forms."""
        return _adapter(cls).json_schema()


@cache
def _adapter(kind: type[Definition]) -> TypeAdapter[Any]:
    return TypeAdapter(kind.schema())


# -- Messages ------------------------------------------------------------------
def limited(problems: Iterable[Problem]) -> list[Problem]:
    """The first :data:`MAX_PROBLEMS`, with a last line when there are more."""
    found = list(islice(problems, MAX_PROBLEMS + 1))
    if len(found) <= MAX_PROBLEMS:
        return found
    return [
        *found[:MAX_PROBLEMS],
        Problem((), f"only the first {MAX_PROBLEMS} problems are listed"),
    ]


def _problems_of(
    errors: Iterable[ErrorDetails], data: object, known: Collection[str]
) -> Iterator[Problem]:
    return (Problem(_path(error, data), _message(error, known)) for error in errors)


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


_FIXED_MESSAGES: Final = {"missing": "is missing", "union_tag_not_found": "'type' is missing"}


def _message(error: ErrorDetails, known: Collection[str]) -> str:
    kind, value, context = error["type"], error["input"], error.get("ctx", {})
    if kind in _FIXED_MESSAGES:
        return _FIXED_MESSAGES[kind]
    if kind == "extra_forbidden":
        return _refused_option(error, known)
    if kind == "union_tag_invalid":
        return f"unknown type {readable(context['tag'])}, must be one of {context['expected_tags']}"
    if kind == "too_short":
        return f"needs at least {context['min_length']}"
    if kind == "too_long":
        return f"has more than {context['max_length']} entries"
    text = error["msg"].replace("Input should be", "must be").replace("String should", "must")
    return f"{text}, got {readable(value)}"


def _refused_option(error: ErrorDetails, known: Collection[str]) -> str:
    option = str(error["loc"][-1])
    if option not in known:
        return f"unknown option{suggestion(option[:_LONGEST_NAME], known)}"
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


def _data_location(path: Path, data: object) -> str:
    """``fields/3 (total)/width``: positions, with the name of what is there."""
    parts: list[str] = []
    node = data
    for part in path:
        node = _child(node, part)
        name = node.get("name") if isinstance(part, int) and isinstance(node, dict) else None
        # Only what looks like a name: the data can hold anything there.
        is_name = isinstance(name, str) and name.isidentifier() and len(name) <= _LONGEST_NAME
        parts.append(f"{part} ({name})" if is_name else readable(str(part))[1:-1])
    return "/".join(parts) or "<root>"


def _child(node: object, part: str | int) -> object:
    if isinstance(node, dict) and part in node:
        return node[part]
    if isinstance(node, list) and isinstance(part, int):
        return node[part]
    return _NOTHING
