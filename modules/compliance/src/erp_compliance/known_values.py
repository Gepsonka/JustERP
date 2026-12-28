"""The personal values of the records in a run's scope, now and before (issue #568).

A saved filter can show a value that no record has any more: a former name, or a phone
number written in another way. :class:`KnownValues` has all values of the scope, from
the records and from their history, and answers whether a text names one of them.

Texts are compared by whole words, without upper case and accents, and phone numbers by
their digits. :func:`words_sql` and :func:`folded_sql` say the same in SQL, for the records
outside the scope.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID

from erp_compliance import limits

__all__ = [
    "LAST_DIGITS",
    "KnownValues",
    "folded",
    "folded_sql",
    "phone_numbers",
    "plain_number",
    "read_history",
    "words",
    "words_sql",
]

#: Fewer digits are no phone number but a year, an amount or an extension.
_PHONE_DIGITS: Final = 7
#: "+36 30 555 0199" and "06 30 555 0199" are the same: the last digits decide.
LAST_DIGITS: Final = 8
_PHONE: Final = re.compile(r"\+?\d[\d\s()./-]*\d")
_ACCENTS: Final = re.compile("[\u0300-\u036f]")
#: Letters whose stroke or form is no accent for Unicode, and what people type instead.
_LETTERS: Final = {"ł": "l", "ø": "o", "đ": "d", "ð": "d", "ħ": "h", "ŧ": "t", "\u0131": "i"}
_LIGATURES: Final = {"æ": "ae", "œ": "oe", "ß": "ss", "þ": "th"}
_TYPED: Final = str.maketrans(_LETTERS | _LIGATURES)
#: No name has more words. A longer value is still found by some of its words.
_LONGEST: Final = 20
#: Stands in the tree of known values where one ends. No word looks like it.
_END: Final = " "
_PLACEHOLDER: Final = re.compile(r"\[[a-z ]+\]")


def folded(text: str) -> str:
    """``text`` in lower case without accents."""
    return _ACCENTS.sub("", unicodedata.normalize("NFKD", text.lower())).translate(_TYPED)


def folded_sql(text: str) -> str:
    """:func:`folded` in SQL."""
    sql = f"regexp_replace(normalize(lower({text}), NFKD), '[\\u0300-\\u036f]', '', 'g')"
    sql = f"translate({sql}, '{''.join(_LETTERS)}', '{''.join(_LETTERS.values())}')"
    for letter, typed in _LIGATURES.items():
        sql = f"replace({sql}, '{letter}', '{typed}')"
    return sql


def words(text: str, *, local: bool = False) -> str:
    """The words of ``text``, each between spaces; ``local`` without email domains."""
    if local:
        text = re.sub(r"@\S*", " ", text)
    found = re.findall(r"[^\W_]+", folded(text))
    return f" {' '.join(found)} " if found else ""


def words_sql(text: str, *, local: bool = False) -> str:
    """:func:`words` in SQL."""
    if local:
        text = f"regexp_replace({text}, '@[^[:space:]]*', ' ', 'g')"
    return f"(' ' || trim(regexp_replace({folded_sql(text)}, '[^[:alnum:]]+', ' ', 'g')) || ' ')"


def phone_numbers(text: str) -> list[str]:
    """The digits of what looks like a phone number in ``text``, without leading zeros."""
    found = (re.sub(r"\D", "", match).lstrip("0") for match in _PHONE.findall(text))
    return [digits for digits in found if len(digits) >= _PHONE_DIGITS]


class KnownValues:
    """The values of the records in scope by field, prepared for many questions."""

    def __init__(self, texts: Iterable[tuple[UUID, str, str]]) -> None:
        #: Folded texts by field, for patterns.
        self.texts: dict[str, set[str]] = defaultdict(set)
        self._words: dict[str, set[str]] = defaultdict(set)
        self._records: dict[str, set[tuple[UUID, str]]] = defaultdict(set)
        self._numbers: dict[str, set[str]] = defaultdict(set)
        for record_id, field, text in texts:
            self.texts[field].add(folded(text))
            self._words[field].add(words(text))
            for word in words(text, local=True).split():
                self._records[word].add((record_id, field))
            self._numbers[field].update(phone_numbers(text))
        self._trees = {field: _tree(known) for field, known in self._words.items()}
        self._joined = {field: "\n".join(known) for field, known in self._words.items()}
        self._digits = {field: "\n".join(known) for field, known in self._numbers.items()}

    def named_in(self, field: str, wanted: str) -> list[str]:
        """The names in ``wanted`` (:func:`words`): all of it as a part of a value, or whole values.

        A text can be long and full of short words, so each word is looked at
        :data:`_LONGEST` times at most.
        """
        if wanted in self._joined.get(field, ""):
            return [wanted]
        tree = self._trees.get(field, {})
        asked = wanted.split()
        found: set[str] = set()
        for start in range(len(asked)):
            node = tree
            for word in asked[start : start + _LONGEST]:
                if word not in node:
                    break
                node = node[word]
                if _END in node:
                    found.add(node[_END])
        return sorted(found, key=len, reverse=True)

    def has_number(self, field: str, digits: str) -> bool:
        """Whether a value is this phone number, or a part of it is."""
        if digits in self._digits.get(field, ""):
            return True
        return any(known[-LAST_DIGITS:] == digits[-LAST_DIGITS:] for known in self._numbers[field])

    def shared_words(self, wanted: Iterable[str]) -> set[frozenset[tuple[str, str]]]:
        """For each record with some of the words ``wanted``: which, and in which field."""
        found: dict[UUID, set[tuple[str, str]]] = defaultdict(set)
        for word in wanted:
            for record_id, field in self._records.get(word, ()):
                found[record_id].add((field, word))
        return {frozenset(one) for one in found.values()}


def _tree(known: Iterable[str]) -> dict[str, Any]:
    """The values word by word, to find them in a text in one pass.

    One or two digits are no name but a number in "Top 5".
    """
    tree: dict[str, Any] = {}
    for value in known:
        parts = value.split()
        if not 0 < len(parts) <= _LONGEST or re.fullmatch(r" \d\d? ", value):
            continue
        node = tree
        for word in parts:
            node = node.setdefault(word, {})
        node[_END] = value
    return tree


async def read_history(
    connection: Any, tenant_id: UUID, ids: Collection[UUID], fields: Collection[str]
) -> list[tuple[UUID, str, str]]:
    """The values that ``fields`` of the records ``ids`` had, from their history."""
    found: set[tuple[UUID, str, str]] = set()
    wanted = list(ids)
    for start in range(0, len(wanted), limits.SCOPE_PAGE_ROWS):
        rows = await connection.fetch(
            "SELECT document_id, action, diff FROM audit.change_log"
            " WHERE tenant_id = $1 AND document_id = ANY($2::uuid[])",
            tenant_id,
            wanted[start : start + limits.SCOPE_PAGE_ROWS],
        )
        for row in rows:
            diff = json.loads(row["diff"]) if isinstance(row["diff"], str) else row["diff"]
            for state in _states(str(row["action"]), diff):
                for field in fields:
                    if (text := _text(state.get(field))) is not None:
                        found.add((row["document_id"], field, plain_number(text)))
    return sorted(found)


def _states(action: str, diff: Any) -> list[Mapping[str, Any]]:
    """The values in one entry of the history, custom fields among the others."""
    if not isinstance(diff, dict):
        return []
    if action != "update":
        states = [diff]
    else:
        states = [
            {name: change.get(side) for name, change in diff.items() if isinstance(change, dict)}
            for side in ("old", "new")
        ]
    return [
        {**(state["custom"] if isinstance(state.get("custom"), dict) else {}), **state}
        for state in states
    ]


def _text(value: Any) -> str | None:
    """A value of the history as the list shows it; ``None`` for what is no value."""
    if isinstance(value, bool | dict | list) or value is None:
        return None
    text = str(value).strip()
    if not text or _PLACEHOLDER.fullmatch(text):
        return None
    return text


def plain_number(text: str) -> str:
    """1250.00 as 1250; any other text as it is."""
    if re.fullmatch(r"-?\d+\.\d+", text) is None:
        return text
    try:
        return format(Decimal(text).normalize(), "f")
    except InvalidOperation:
        return text
