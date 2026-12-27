"""The page "My files": what a module offers there (part of the module SDK since 1.17.0).

A module that makes files for people (list exports, report files, prints)
offers them through one :class:`FileSource`, handed over in
``Module.register`` with ``ctx.files.provide(source)``. The kernel puts the
sources of the tenant's modules together on one page and knows none of them;
without such a module the page is empty. Modules import the names from
:mod:`erp_core.sdk.files`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Final, Literal, Protocol, runtime_checkable
from uuid import UUID

if TYPE_CHECKING:
    from erp_core.engine import EngineHandle

__all__ = [
    "MY_FILES_PAGE",
    "FileContent",
    "FileLink",
    "FilePosition",
    "FileSource",
    "FileState",
    "FinishedFile",
]

#: Where the web app shows the page; what a notice about a finished file links to.
MY_FILES_PAGE: Final = "/app/files"

#: ``waiting`` until it is made; ``ready`` to be fetched; ``failed``; ``expired``
#: once the file is deleted.
type FileState = Literal["waiting", "ready", "failed", "expired"]

#: The place of a file in the list, which has the newest first: ``(made_at, id)``.
type FilePosition = tuple[datetime, UUID]


@dataclass(frozen=True, slots=True)
class FinishedFile:
    """One line of the page. The texts are in the person's language."""

    id: UUID
    #: When the person asked for it.
    made_at: datetime
    #: What it is, for example "List export".
    kind: str
    state: FileState
    #: The record type it shows; the page adds the type's name.
    entity_key: str | None = None
    #: The one record it shows, if the person may read it. A failed file that
    #: can't be repeated leads there, or to the list of ``entity_key``.
    document_id: UUID | None = None
    #: What tells it from the others, for example the name of the report.
    name: str | None = None
    #: The ending of the file, for example ``csv``.
    format: str | None = None
    #: When it is deleted; ``None`` for a file that stays.
    available_until: datetime | None = None
    #: Why it failed.
    problem: str | None = None
    #: What to know about a finished one, for example that it was cut off.
    note: str | None = None
    #: Whether :meth:`FileSource.repeat` can make it anew.
    repeatable: bool = False


@dataclass(frozen=True, slots=True)
class FileContent:
    """A file the module keeps itself."""

    name: str
    media_type: str
    data: bytes


@dataclass(frozen=True, slots=True)
class FileLink:
    """A file in the storage: a link that works for a few minutes."""

    url: str


@runtime_checkable
class FileSource(Protocol):
    """The files of one module. ``engine`` acts for the person who asks.

    Everybody gets their own files here, administrators too.
    """

    async def recent(
        self, engine: EngineHandle, *, language: str, before: FilePosition | None, limit: int
    ) -> Sequence[FinishedFile]:
        """The person's own files, the newest first, at most ``limit``.

        ``before`` continues a list: only files whose ``(made_at, id)`` is
        smaller. Only read: what this writes or sets is undone, and an answer
        that takes seconds is not waited for.
        """
        ...

    async def fetch(self, engine: EngineHandle, file_id: UUID) -> FileContent | FileLink:
        """The file, after the same checks as every other way to it.

        ``NotFound`` when somebody else asked for it, when it isn't there, or
        shows something they may not see any more.
        """
        ...

    async def repeat(self, engine: EngineHandle, file_id: UUID, *, language: str) -> None:
        """Make it anew from the records of now, with the rights of now.

        Only called for what :attr:`FinishedFile.repeatable` offers, but the
        file may have expired since: ``NotFound`` then, and for somebody else's.
        """
        ...
