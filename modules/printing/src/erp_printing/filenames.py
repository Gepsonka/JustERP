"""What a finished print is saved as (issue #526): ``Sales Invoice INV-2026-00012.pdf``.

The names have no ending here. The words are in the language of the document.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any, Final

from erp_core.i18n import DEFAULT_LANGUAGE, module_translate
from erp_core.i18n.metadata_labels import label_catalogs, label_path_for_entity, resolve_label

__all__ = ["batch_file_name", "document_file_name", "list_file_name", "without_doubles"]

#: What Windows, macOS or Linux refuses in a name, and what is invisible in it.
_UNSAFE: Final = re.compile(
    r'[\\/:*?"<>|\s\x00-\x1f\x7f-\x9f\xad\u061c\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]+'
)
#: Bytes; file systems take 255, and the ending and a number come on top.
_LONGEST: Final = 235


def document_file_name(
    entity: Mapping[str, Any], document: Mapping[str, Any], language: str | None
) -> str:
    """The type and the name of one record. ``entity`` has ``entity_key`` and ``entity_label``."""
    return _safe(f"{_type_name(entity, language)} {document.get('name') or ''}")


def batch_file_name(
    entity: Mapping[str, Any], documents: Sequence[Mapping[str, Any]], language: str | None
) -> str:
    """The type and the number of the records; the name of the record when there is one."""
    if len(documents) == 1:
        return document_file_name(entity, documents[0], language)
    return _named("printing.file.documents", entity, language, count=len(documents))


def list_file_name(entity: Mapping[str, Any], language: str | None) -> str:
    """The name of a printed list."""
    return _named("printing.file.list", entity, language)


def without_doubles(names: Sequence[str]) -> list[str]:
    """``names`` with a number after every one that is taken, also in other capitals."""
    taken: set[str] = set()
    unique = []
    for name in names:
        candidate, number = name, 2
        while candidate.casefold() in taken:
            candidate, number = f"{name} ({number})", number + 1
        taken.add(candidate.casefold())
        unique.append(candidate)
    return unique


def _type_name(entity: Mapping[str, Any], language: str | None) -> str:
    key, spoken = str(entity["entity_key"]), language or DEFAULT_LANGUAGE
    own = str(entity.get("entity_label") or key.rpartition(".")[2])
    catalogs = label_catalogs(key, spoken)
    return resolve_label(label_path_for_entity(key), own, language=spoken, catalogs=catalogs)


def _named(text: str, entity: Mapping[str, Any], language: str | None, **more: Any) -> str:
    args = {"type": _type_name(entity, language), **more}
    return _safe(
        module_translate("printing", text, language=language or DEFAULT_LANGUAGE, args=args)
    )


def _safe(name: str) -> str:
    """``name`` as every system takes it."""
    plain = _UNSAFE.sub(" ", unicodedata.normalize("NFC", name))
    short = plain.encode()[:_LONGEST].decode(errors="ignore")
    # Windows drops a dot at the end; one at the start hides a file elsewhere.
    return short.strip(" .") or "print"
