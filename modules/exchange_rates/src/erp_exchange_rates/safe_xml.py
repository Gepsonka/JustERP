"""XML from the network: no document types, no entities, bounded depth.

The parser refuses a document as soon as it meets a ``<!DOCTYPE``, which
is the only place entities can be declared, so neither an external entity
nor an expansion bomb is ever read.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final
from xml.parsers import expat

__all__ = ["UnsafeXmlError", "XmlElement", "parse_xml"]

_MAX_DEPTH: Final = 32


class UnsafeXmlError(ValueError):
    """The document is not XML, or uses features no rate file needs."""


#: An element in document order: local name without its namespace, attributes.
type XmlElement = tuple[str, Mapping[str, str]]


def parse_xml(body: bytes) -> list[XmlElement]:
    """Every element of ``body`` in document order."""
    elements: list[XmlElement] = []
    depth = 0

    def start(name: str, attributes: dict[str, str]) -> None:
        nonlocal depth
        depth += 1
        if depth > _MAX_DEPTH:
            raise UnsafeXmlError("the document is nested too deeply")
        elements.append((name.rpartition(" ")[2], attributes))

    def end(_name: str) -> None:
        nonlocal depth
        depth -= 1

    def refuse_doctype(*_declaration: object) -> None:
        raise UnsafeXmlError("the document declares a document type")

    parser = expat.ParserCreate(namespace_separator=" ")
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.StartDoctypeDeclHandler = refuse_doctype
    try:
        parser.Parse(body, True)  # noqa: FBT003 positional-only "is final"
    except expat.ExpatError as exc:
        raise UnsafeXmlError(f"the document is not well-formed XML: {exc}") from exc
    return elements
