"""What fields and declared columns have in common."""

from __future__ import annotations

import inspect
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache
from types import FrameType
from typing import (
    Annotated,
    Any,
    ClassVar,
    Literal,
    Required,
    Self,
    Union,
    get_origin,
    get_type_hints,
    override,
)

from pydantic import Discriminator

from erp_core.definitions.errors import DefinitionError
from erp_core.definitions.model import closed
from erp_core.definitions.options import Name

__all__ = ["Origin", "Part", "frozen_text", "list_of", "origin_of", "thawed"]


@dataclass(frozen=True, slots=True)
class Origin:
    """Where something is written."""

    file: str
    line: int

    @override
    def __str__(self) -> str:
        return f"{self.file}:{self.line}"


@dataclass(frozen=True, slots=True, init=False, repr=False)
class Part:
    """A field or column of a definition. Immutable, so several classes may share one.

    Its name is the one of the class attribute that it is assigned to.
    """

    #: The data as JSON text, which nobody can change.
    text: str
    #: Empty until a class has it.
    name: str
    origin: Origin

    #: The type as it is called in the data; empty for a part without one.
    type_name: ClassVar[str] = ""
    #: The keyword arguments, as a typed dict.
    args: ClassVar[type]
    #: Those that the data holds under ``options``.
    nested: ClassVar[type | None] = None
    #: What is given by position.
    positional: ClassVar[type | None] = None

    def __init__(self, data: Mapping[str, Any]) -> None:
        origin = _caller()
        if taken := {"name", "type"} & set(data):
            raise DefinitionError(
                f"{origin}: {', '.join(sorted(taken))}: not an option, the class attribute"
                " names the field and its class is the type"
            )
        nested = _hints(self.nested)
        options = {key: value for key, value in data.items() if key in nested}
        own = {key: value for key, value in data.items() if key not in nested}
        self._set("", {**own, **({"options": options} if options else {})}, origin)

    @override
    def __repr__(self) -> str:
        # Without the origin: that is a path on this machine.
        return f"{type(self).__name__}({self.text})"

    def _set(self, name: str, data: Mapping[str, Any], origin: Origin) -> None:
        object.__setattr__(self, "text", frozen_text(data, origin))
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "origin", origin)

    def named(self, name: str) -> Self:
        """The same part under the name of the attribute that holds it."""
        copy = object.__new__(type(self))
        copy._set(name, self._named_data(name), self.origin)
        return copy

    def _named_data(self, name: str) -> dict[str, Any]:
        kind = {"type": self.type_name} if self.type_name else {}
        return {"name": name, **kind, **self.data}

    @property
    def data(self) -> dict[str, Any]:
        """What the definition holds about it."""
        return thawed(self.text)

    @classmethod
    def schema(cls) -> type:
        """The typed dict of its data."""
        return closed(cls.__name__, cls._keys())

    @classmethod
    def _keys(cls) -> dict[str, Any]:
        """The annotation of each key of its data."""
        nested = _hints(cls.nested)
        keys: dict[str, Any] = {"name": Required[Name]}
        if cls.type_name:
            keys["type"] = Required[Literal[cls.type_name]]
        keys |= {key: hint for key, hint in _hints(cls.args).items() if key not in nested}
        keys |= _hints(cls.positional)
        if nested:
            block = closed(f"{cls.__name__}Options", nested)
            keys["options"] = Required[block] if any(map(_is_required, nested.values())) else block
        return keys


def list_of(parts: Iterable[type[Part]]) -> Any:
    """The annotation of a list of ``parts``, which their ``type`` tells apart."""
    variants: Any = Union[tuple(part.schema() for part in parts)]  # noqa: UP007 put together here
    return list[Annotated[variants, Discriminator("type")]]


@cache
def _hints(declared: type | None) -> dict[str, Any]:
    """The annotations of a typed dict, with ``Required`` around each required key."""
    if declared is None:
        return {}
    # Required keys of a dict with `total=False` only show in the annotation:
    # `__required_keys__` cannot see through `from __future__ import annotations`.
    required: frozenset[str] = getattr(declared, "__required_keys__", frozenset())
    hints = get_type_hints(declared, include_extras=True)
    return {
        key: Required[hint] if key in required and not _is_required(hint) else hint
        for key, hint in hints.items()
    }


def _is_required(hint: Any) -> bool:
    return get_origin(hint) is Required


def frozen_text(data: Mapping[str, Any], origin: Origin | None = None) -> str:
    """The data as text, so that a list passed in cannot be changed later."""
    try:
        return json.dumps(data, ensure_ascii=False)
    except (TypeError, ValueError, RecursionError) as error:
        where = origin or _caller()
        raise DefinitionError(f"{where}: only plain values are possible: {error}") from error


def thawed(text: str) -> dict[str, Any]:
    """The data of :func:`frozen_text`, for the caller to keep."""
    data: dict[str, Any] = json.loads(text)
    return data


def _caller() -> Origin:
    """The line that called the constructor, below the constructors of the subclasses."""
    frame = inspect.currentframe()
    while frame is not None and frame.f_code.co_name in {"_caller", "frozen_text", "__init__"}:
        frame = frame.f_back
    return origin_of(frame)


def origin_of(frame: FrameType | None) -> Origin:
    """The line that ``frame`` is at."""
    if frame is None:  # an interpreter without frames
        return Origin("<unknown>", 0)
    return Origin(frame.f_code.co_filename, frame.f_lineno)
