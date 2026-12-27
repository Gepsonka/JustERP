"""The files of finished prints in the S3 storage, single or batch.

A key follows from the id of the print alone, so the file of a print that
failed can be deleted without anything in the database pointing to it.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import PurePosixPath
from typing import Final
from uuid import UUID

from erp_core.storage import (
    S3Settings,
    attachment_disposition,
    attachment_key,
    get_s3_client,
    presigned_get_url,
)

from erp_printing.pdf import PdfUnavailableError

__all__ = [
    "LINK_SECONDS",
    "SILENCE_SECONDS",
    "batch_pdf_key",
    "batch_zip_key",
    "delete_files",
    "download_url",
    "pdf_key",
    "store_file",
]

#: How long a download link works: it is a file without a question of rights.
LINK_SECONDS: Final = 300
#: A storage that stays silent for this long fails the call, which also frees its
#: thread. Not repeated: a print has its own attempts.
SILENCE_SECONDS: Final = 30.0
#: S3 deletes at most this many objects at once.
_DELETE_AT_ONCE: Final = 1000
_CONTENT_TYPES: Final = {".pdf": "application/pdf", ".zip": "application/zip"}


def _key(tenant_id: UUID, print_id: UUID, filename: str) -> str:
    return attachment_key(str(tenant_id), "printing", str(print_id), filename)


def pdf_key(tenant_id: UUID, job_id: UUID) -> str:
    """Where the PDF of a single print is stored."""
    return _key(tenant_id, job_id, "document.pdf")


def batch_pdf_key(tenant_id: UUID, batch_id: UUID) -> str:
    """Where the one PDF of a batch or list is stored."""
    return _key(tenant_id, batch_id, "batch.document.pdf")


def batch_zip_key(tenant_id: UUID, batch_id: UUID) -> str:
    """Where the ZIP of a batch is stored."""
    return _key(tenant_id, batch_id, "batch.documents.zip")


def store_file(settings: S3Settings, key: str, data: bytes, *, filename: str) -> None:
    """Upload a finished file; :class:`PdfUnavailableError` without a storage.

    ``filename`` is what a browser saves it as. It is kept with the file, not in
    the database: a record's name may be personal data, and goes with the file.
    """
    if not settings.endpoint_url or not settings.bucket:
        raise PdfUnavailableError(
            "PDF storage is not configured (S3_ENDPOINT_URL/S3_BUCKET are empty):"
            " the print cannot be stored."
        )
    get_s3_client(settings, timeout_seconds=SILENCE_SECONDS).put_object(
        Bucket=settings.bucket,
        Key=key,
        Body=data,
        ContentType=_CONTENT_TYPES[PurePosixPath(filename).suffix],
        ContentDisposition=attachment_disposition(filename),
    )


def delete_files(settings: S3Settings, keys: Sequence[str]) -> None:
    """Delete the files that exist; a key without one is no error."""
    client = get_s3_client(settings, timeout_seconds=SILENCE_SECONDS)
    for start in range(0, len(keys), _DELETE_AT_ONCE):
        chunk = keys[start : start + _DELETE_AT_ONCE]
        answer = client.delete_objects(
            Bucket=settings.bucket,
            Delete={"Objects": [{"Key": key} for key in chunk], "Quiet": True},
        )
        if refused := answer.get("Errors"):
            raise OSError(f"the storage kept {len(refused)} of {len(chunk)} files")


def download_url(settings: S3Settings, key: str) -> str:
    """A link to a finished file (the API returns it, never bytes)."""
    return presigned_get_url(
        get_s3_client(settings),
        settings.bucket,
        key,
        expires_in=LINK_SECONDS,
        stored_disposition=True,
    )
