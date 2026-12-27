"""From the body of a class to the data of a definition."""

from __future__ import annotations

import inspect
import keyword
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import cache, cached_property
from typing import Any, Final, get_args, get_type_hints

from erp_core.definitions.errors import DefinitionError
from erp_core.definitions.model import Definition, Problem, suggestion
from erp_core.definitions.parts import Origin, Part, origin_of

__all__ = ["Body", "Declared", "attribute_name", "class_options", "read_class"]

#: Lower-case names of the authoring API that a class body may still need after a field.
_AUTHORING_NAMES: Final = frozenset({"column", "descending", "expression"})


@cache
def class_options(owner: type) -> dict[str, Any]:
    """The options that the body of a definition class may set, with their annotations."""
    hints = get_type_hints(owner, include_extras=True)
    # Every annotation is a `ClassVar[...]`; its content is the rule.
    return {key: get_args(hint)[0] for key, hint in hints.items()}


def attribute_name(name: str, owner: type) -> str:
    """The class attribute for the field ``name`` of an ``owner`` (such as ``Entity``).

    It has one underscore more where the name is taken: by an option of the
    class, a Python keyword or a name that definitions import.
    """
    taken = name in class_options(owner) or keyword.iskeyword(name) or name in _AUTHORING_NAMES
    return f"{name}_" if taken else name


@dataclass(frozen=True)
class Declared[D: Definition]:
    """What a definition class says, checked when somebody asks for the definition.

    Every process imports some of these classes, and building the checks takes
    a tenth of a second.
    """

    kind: type[D]
    data: Mapping[str, Any]
    origin: Origin
    locate: Callable[[Problem], str]

    @cached_property
    def definition(self) -> D:
        """The checked definition; raises :class:`DefinitionError` with every problem."""
        return self.kind(self.data, self.locate)


@dataclass(slots=True)
class Body:
    """What the body of a definition class says."""

    owner: type
    origin: Origin
    options: dict[str, Any] = field(default_factory=dict)
    parts: list[Part] = field(default_factory=list)

    def of(self, kind: type[Part]) -> list[Part]:
        """The parts of one kind, in the order they are written in."""
        return [part for part in self.parts if isinstance(part, kind)]

    def summary(self) -> str | None:
        """The first paragraph of the docstring, without its full stop."""
        text = inspect.cleandoc(self.owner.__doc__ or "")
        return " ".join(text.partition("\n\n")[0].split()).removesuffix(".") or None

    def locate(self, problem: Problem, lists: Mapping[str, list[Part]]) -> str:
        """Where a problem is written; ``lists`` says which parts are under which key."""
        path = [str(step) for step in problem.path]
        if len(path) > 1 and path[0] in lists:
            part = lists[path[0]][int(path[1])]
            start = f"{part.origin}: {self.owner.__name__}.{part.name}"
            path = [step for step in path[2:] if step != "options"]
        else:
            start = f"{self.origin}: {self.owner.__name__}"
        return ": ".join([start, ".".join(path)] if path else [start])


def read_class(owner: type, base: type, *accepts: type[Part]) -> Body:
    """Sort the attributes of ``owner``, a subclass of ``base``; ``accepts`` are its parts.

    Each part gets the name of its attribute, also on the class itself.
    """
    body = Body(owner, _class_statement())
    where = f"{body.origin}: {owner.__name__}"
    if owner.__bases__ != (base,):
        raise DefinitionError(f"{where}: must be a subclass of {base.__name__} and nothing else")
    known = class_options(base)
    problems: list[str] = []
    for attribute, value in list(vars(owner).items()):
        if attribute.startswith("_"):
            continue
        if isinstance(value, Part):
            if problem := _misplaced(attribute, value, known, accepts):
                problems.append(f"{value.origin}: {owner.__name__}.{attribute}: {problem}")
                continue
            part = value.named(attribute.removesuffix("_"))
            body.parts.append(part)
            setattr(owner, attribute, part)
        elif attribute in known:
            body.options[attribute] = value
        else:
            problems.append(f"{where}: {attribute}: unknown option{suggestion(attribute, known)}")
    if problems:
        raise DefinitionError("\n".join(problems))
    return body


def _misplaced(
    attribute: str, part: Part, known: Mapping[str, Any], accepts: tuple[type[Part], ...]
) -> str | None:
    if attribute in known:
        return (
            f"this is an option of the class; write a field of that name as '{attribute}_',"
            f" it is still called {attribute!r}"
        )
    if not isinstance(part, accepts):
        kinds = " or ".join(kind.__name__.lower() for kind in accepts)
        return f"must be a {kinds}, not {type(part).__module__}.{type(part).__name__}"
    return None


def _class_statement() -> Origin:
    """The line of the ``class`` statement: the first frame outside this package."""
    frame = inspect.currentframe()
    while frame is not None and frame.f_globals.get("__package__") == __package__:
        frame = frame.f_back
    return origin_of(frame)
