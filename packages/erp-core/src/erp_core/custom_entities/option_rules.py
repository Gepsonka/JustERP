"""What changing each option of a definition in use means (ADR 0016).

Every option a definition can have is listed here once, with two answers:

- **Does it change who sees what?** Then only an administrator may change it.
- **Do the records that are there still fit?** Otherwise it cannot change while
  there are any.

An option that is not listed counts as the strictest, and a test asks for it.
Options that an entity made in the app cannot have are in :data:`REFUSED` and
:data:`REFUSED_IN_FIELDS`, with the reason.
"""

from __future__ import annotations

import enum
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final

__all__ = [
    "ENTITY_RULES",
    "FIELD_RULES",
    "REFUSED",
    "REFUSED_IN_FIELDS",
    "Access",
    "OptionRule",
    "changed_options",
    "decided_options",
    "is_off",
    "rule_of",
]


class Access(enum.Enum):
    """Whether an option decides who sees what."""

    #: It does not.
    NO = enum.auto()
    #: Every change of it is for administrators.
    DECIDES = enum.auto()
    #: Everybody who sees a record sees the values of the fields it names, so
    #: naming one with a permission level is for administrators.
    SHOWS_FIELDS = enum.auto()


@dataclass(frozen=True, slots=True)
class OptionRule:
    """What a change of one option means."""

    access: Access
    #: Whether every record that fits the old value (first) fits the new one.
    fits: Callable[[Any, Any], bool]


def _always(_old: Any, _new: Any) -> bool:
    return True


def _never(_old: Any, _new: Any) -> bool:
    return False


def _is_dropped(_old: Any, new: Any) -> bool:
    return not new


def _keeps_choices(old: Any, new: Any) -> bool:
    return new is None or (old is not None and set(old) <= set(new))


def _is_as_long(old: Any, new: Any) -> bool:
    return bool((math.inf if new is None else new) >= (math.inf if old is None else old))


_FREE: Final = OptionRule(Access.NO, _always)
_FIXED: Final = OptionRule(Access.NO, _never)
_ADMIN: Final = OptionRule(Access.DECIDES, _always)
#: For an option nobody has thought about.
_STRICTEST: Final = OptionRule(Access.DECIDES, _never)

ENTITY_RULES: Final[Mapping[str, OptionRule]] = {
    "entity": _FIXED,
    "label": _FREE,
    "description": _FREE,
    "submittable": _FIXED,
    "is_child": _FIXED,
    "people_only": _ADMIN,
    "attachments": _FREE,
    "track_changes": _FREE,
    "naming": OptionRule(Access.SHOWS_FIELDS, _always),
    # Whoever may not see the field does not see it as a title and finds nothing by it.
    "title_field": _FREE,
    "search_fields": _FREE,
    "tree": _FIXED,
}

FIELD_RULES: Final[Mapping[str, OptionRule]] = {
    "type": _FIXED,
    "target": _FIXED,
    "label": _FREE,
    "description": _FREE,
    "required": OptionRule(Access.NO, _is_dropped),
    "read_only": _FREE,
    "unique": _FIXED,
    "in_list_view": _FREE,
    "in_filter": _FREE,
    "permlevel": _ADMIN,
    "allow_on_submit": _FREE,
    "depends_on": _FREE,
    # Without it a person sees only the records whose link names what they may see.
    "ignore_user_permissions": _ADMIN,
    "personal_data": _FREE,
    "default": _FREE,
    "options.help": _FREE,
    "options.in_grid": _FREE,
    "options.width": _FREE,
    "options.unit_price": _FREE,
    "options.max_length": OptionRule(Access.NO, _is_as_long),
    "options.choices": OptionRule(Access.NO, _keeps_choices),
    # The next three say what the stored ids and amounts mean.
    "options.entity_field": _FIXED,
    "options.currency_field": _FIXED,
    "options.company_currency": _FIXED,
}

_OF_A_MODULE: Final = "is only possible in a module"

#: Options of an entity that administrators cannot use, with the reason.
REFUSED: Final[Mapping[str, str]] = {
    "module": "cannot be chosen: entities made in the app have a namespace of their own",
    "table": "cannot be chosen: entities made in the app share one table",
    "checks": f"{_OF_A_MODULE}: it is SQL",
    "indexes": "is not needed: the system keeps what lists filter and sort by fast",
    "internal_columns": _OF_A_MODULE,
    "ledger": f"{_OF_A_MODULE}: its code has to post the entries",
    "singleton": "is not possible yet for entities made in the app",
}

#: The same for the options of a field.
REFUSED_IN_FIELDS: Final[Mapping[str, str]] = {
    "storage": "cannot be chosen: the system stores the values",
    "column": "cannot be chosen: the system stores the values",
    "server_default": f"{_OF_A_MODULE}: its code has to give the value",
    "on_delete": f"{_OF_A_MODULE}: records that are linked to cannot be deleted",
    "line_of": _OF_A_MODULE,
}


def rule_of(rules: Mapping[str, OptionRule], option: str) -> OptionRule:
    """The rule of an option; one that is not listed changes nothing without an administrator."""
    return rules.get(option, _STRICTEST)


def is_off(option: str, value: Any) -> bool:
    """Whether a value says the same as leaving the option out."""
    return value is None or value is False or (option == "permlevel" and value == 0)


def decided_options(field: Mapping[str, Any]) -> list[str]:
    """The options of a field that are set and that only an administrator may change."""
    return [name for name in _flat(field) if rule_of(FIELD_RULES, name).access is Access.DECIDES]


def changed_options(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    """The options that are different, as ``name: (old, new)``; ``options.help`` for a nested one.

    An option that is off and one that is left out are the same.
    """
    old, new = _flat(before), _flat(after)
    return {
        name: (old.get(name), new.get(name))
        for name in sorted({*old, *new})
        if old.get(name) != new.get(name)
    }


def _flat(item: Mapping[str, Any]) -> dict[str, Any]:
    nested = {f"options.{name}": value for name, value in item.get("options", {}).items()}
    own = {name: value for name, value in item.items() if name not in ("name", "options", "fields")}
    return {name: value for name, value in {**own, **nested}.items() if not is_off(name, value)}
