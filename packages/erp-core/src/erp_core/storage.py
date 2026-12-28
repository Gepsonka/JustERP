"""S3 file backend (RustFS): namespaced keys, presigned URLs, bucket bootstrap.

Browsers upload/download bytes directly against presigned URLs; the engine never
proxies file bytes. All keys are tenant-namespaced: ``t/{tenant}/{entity}/{doc}/{file}``.
"""

from __future__ import annotations

import asyncio
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Final, Protocol

from erp_core import errors

_SEGMENT = re.compile(r"^[A-Za-z0-9_.-]+$")

#: Connections a client keeps open: one for each thread of asyncio's default
#: executor (at most 32) and one for the event loop. More threads still work;
#: their connections are closed after use instead of kept.
_MAX_POOL_CONNECTIONS = 33

#: How long a person waits for the storage to say whether it has a file.
_ASK_SECONDS: Final = 5.0


class PresigningClient(Protocol):
    """Structural type for the boto3 S3 client surface we use (stubbed in tests)."""

    # ast-grep-ignore: no-ellipsis-body -- Protocol member; ... is the full definition.
    def generate_presigned_url(self, operation: str, Params: dict[str, Any], ExpiresIn: int) -> str:
        """S3 ``generate_presigned_url`` (boto3 signature)."""

    # ast-grep-ignore: no-ellipsis-body -- Protocol member; ... is the full definition.
    def head_bucket(self, Bucket: str) -> dict[str, Any]:
        """S3 ``head_bucket`` (boto3 signature)."""

    # ast-grep-ignore: no-ellipsis-body -- Protocol member; ... is the full definition.
    def create_bucket(self, Bucket: str) -> dict[str, Any]:
        """S3 ``create_bucket`` (boto3 signature)."""

    # ast-grep-ignore: no-ellipsis-body -- Protocol member; ... is the full definition.
    def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        """S3 ``head_object`` (boto3 signature)."""

    # ast-grep-ignore: no-ellipsis-body -- Protocol member; ... is the full definition.
    def get_object(self, Bucket: str, Key: str, Range: str | None = None) -> dict[str, Any]:
        """S3 ``get_object`` (boto3 signature)."""

    # ast-grep-ignore: no-ellipsis-body -- Protocol member; ... is the full definition.
    def delete_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        """S3 ``delete_object`` (boto3 signature)."""


@dataclass(frozen=True)
class S3Settings:
    """Connection settings for the S3-compatible attachment store."""

    endpoint_url: str
    # Out of the repr: the settings are a cache key and must be safe to log.
    access_key: str = field(repr=False)
    secret_key: str = field(repr=False)
    bucket: str
    region: str = "us-east-1"
    #: Where browsers reach the store, when that is not ``endpoint_url``.
    public_url: str = ""


def s3_settings_from_env() -> S3Settings:
    """Build S3 settings from the environment (``S3_*`` vars, §20)."""
    return S3Settings(
        endpoint_url=os.environ.get("S3_ENDPOINT_URL", "").strip(),
        access_key=os.environ.get("S3_ACCESS_KEY", "").strip(),
        secret_key=os.environ.get("S3_SECRET_KEY", "").strip(),
        bucket=os.environ.get("S3_BUCKET", "").strip(),
        region=os.environ.get("S3_REGION", "us-east-1").strip() or "us-east-1",
        public_url=os.environ.get("S3_PUBLIC_URL", "").strip(),
    )


#: One client per configuration and timeout, which is fixed when it is made.
_clients: dict[tuple[S3Settings, float | None], Any] = {}
_clients_lock = threading.Lock()


def get_s3_client(settings: S3Settings, *, timeout_seconds: float | None = None) -> Any:
    """The process's boto3 S3 client for ``settings``, built on first use.

    With ``timeout_seconds`` a call that gets no answer for that long fails and
    is not repeated: for a caller that has its own retries. boto3 would
    otherwise try for minutes.

    It signs links for ``settings.public_url``: a browser can't look up the
    name that the server's network has for the storage, and the signature
    covers the address, so it can't be exchanged afterwards.

    boto3 clients are safe to share between threads; sessions and the making
    of a client are not, hence the lock.

    A client that found no credentials is not kept: botocore looks them up
    once, so a later request has to build another.
    """
    key = (settings, timeout_seconds)
    client = _clients.get(key)
    if client is None:
        with _clients_lock:
            client = _clients.get(key)
            if client is None:
                client, has_credentials = _new_s3_client(settings, timeout_seconds)
                if has_credentials:
                    _clients[key] = client
    return client


def _new_s3_client(settings: S3Settings, timeout_seconds: float | None) -> tuple[Any, bool]:
    """A client pinned to our endpoint/credentials, and whether it has any (import is lazy)."""
    import boto3
    from botocore.config import Config

    session = boto3.session.Session(
        aws_access_key_id=settings.access_key,
        aws_secret_access_key=settings.secret_key,
        region_name=settings.region,
    )
    # Asked before the client is made, which then uses the same answer.
    has_credentials = session.get_credentials() is not None
    config = Config(max_pool_connections=_MAX_POOL_CONNECTIONS)
    if timeout_seconds is not None:
        config = config.merge(
            Config(
                connect_timeout=timeout_seconds,
                read_timeout=timeout_seconds,
                retries={"total_max_attempts": 1},
            )
        )
    client = session.client("s3", endpoint_url=settings.endpoint_url, config=config)
    if settings.public_url:
        links = session.client("s3", endpoint_url=settings.public_url, config=config)
        client.generate_presigned_url = links.generate_presigned_url
    return client, has_credentials


def _check_segment(name: str, value: str) -> str:
    if not _SEGMENT.match(value):
        raise ValueError(f"invalid {name}: {value!r}")
    return value


def attachment_key(tenant_id: str, entity: str, doc_id: str, filename: str) -> str:
    """Build a tenant-namespaced object key; strips any directory traversal."""
    safe = PurePosixPath(filename).name
    if safe in ("", ".", "..") or not _SEGMENT.match(safe):
        raise ValueError(f"invalid filename: {filename!r}")
    return (
        f"t/{_check_segment('tenant_id', tenant_id)}"
        f"/{_check_segment('entity', entity)}"
        f"/{_check_segment('doc_id', doc_id)}/{safe}"
    )


def presigned_put_url(
    client: PresigningClient,
    bucket: str,
    key: str,
    *,
    expires_in: int = 3600,
    content_type: str | None = None,
) -> str:
    """URL the browser PUTs bytes to (direct to RustFS, no engine proxying)."""
    params: dict[str, Any] = {"Bucket": bucket, "Key": key}
    if content_type is not None:
        params["ContentType"] = content_type
    return client.generate_presigned_url("put_object", Params=params, ExpiresIn=expires_in)


def presigned_get_url(
    client: PresigningClient,
    bucket: str,
    key: str,
    *,
    expires_in: int = 3600,
    content_type: str | None = None,
    download_filename: str | None = None,
    stored_disposition: bool = False,
) -> str:
    """URL the browser GETs bytes from (short-lived, permission-checked first).

    Files always download as attachments (never inline): the disposition
    forces a download and the stored bytes come from the storage origin,
    never the app origin, so HTML/SVG uploads cannot run as our pages.

    ``stored_disposition`` leaves the name to the one the file was stored with.
    Only for a file the server itself stored with :func:`attachment_disposition`.
    """
    params: dict[str, Any] = {"Bucket": bucket, "Key": key}
    if content_type is not None:
        params["ResponseContentType"] = content_type
    if stored_disposition:
        pass
    elif download_filename is not None:
        params["ResponseContentDisposition"] = attachment_disposition(download_filename)
    else:
        params["ResponseContentDisposition"] = "attachment"
    return client.generate_presigned_url("get_object", Params=params, ExpiresIn=expires_in)


def attachment_disposition(filename: str) -> str:
    """``Content-Disposition`` of a download that is saved as ``filename``."""
    return "attachment; filename*=UTF-8''" + _quote_filename(filename)


def _quote_filename(filename: str) -> str:
    """RFC 5987-encode a filename for Content-Disposition (ASCII-safe)."""
    from urllib.parse import quote

    return quote(filename, safe="")


def head_object_info(client: PresigningClient, bucket: str, key: str) -> dict[str, Any]:
    """Metadata of a stored object (size, etag); raises when missing."""
    return client.head_object(Bucket=bucket, Key=key)


async def require_stored(settings: S3Settings, key: str) -> None:
    """Raise unless the storage has a file under ``key``; call it before handing out a link.

    The browser leaves the app for a link, so a storage without the file would
    show the person its own error page.
    """
    from botocore.exceptions import BotoCoreError, ClientError

    client = get_s3_client(settings, timeout_seconds=_ASK_SECONDS)
    try:
        await asyncio.to_thread(head_object_info, client, settings.bucket, key)
    except ClientError as exc:
        if str(exc.response.get("Error", {}).get("Code")) not in {"404", "NoSuchKey", "NotFound"}:
            raise _no_answer() from exc
        missing = errors.NotFound(f"The storage has no file {key}", code="file_missing")
        missing.details = {"reason": "file_missing"}
        raise missing from exc
    except BotoCoreError as exc:
        raise _no_answer() from exc


def _no_answer() -> errors.ServiceUnavailable:
    return errors.ServiceUnavailable(
        "The file storage does not answer", retry_after=30, code="storage_unavailable"
    )


def get_object_bytes(client: PresigningClient, bucket: str, key: str, *, max_bytes: int) -> bytes:
    """Read one object's bytes, bounded by ``max_bytes`` (finalize/checksum)."""
    response = client.get_object(Bucket=bucket, Key=key)
    body = response["Body"]
    chunks: list[bytes] = []
    remaining = max_bytes + 1
    while remaining > 0:
        chunk = body.read(min(65536, remaining))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    data = b"".join(chunks)
    if len(data) > max_bytes:
        raise ValueError(f"object {key!r} exceeds {max_bytes} bytes")
    return data


def get_object_head(client: PresigningClient, bucket: str, key: str, *, size: int) -> bytes:
    """First ``size`` bytes of an object (magic-byte sniffing)."""
    response = client.get_object(Bucket=bucket, Key=key, Range=f"bytes=0-{size - 1}")
    return bytes(response["Body"].read())


def delete_object(client: PresigningClient, bucket: str, key: str) -> None:
    """Delete one object; idempotent (missing keys are not an error)."""
    client.delete_object(Bucket=bucket, Key=key)


def ensure_bucket(client: PresigningClient, bucket: str) -> None:
    """Create the bucket if missing (idempotent; run once at startup/deploy)."""
    from botocore.exceptions import ClientError

    try:
        client.head_bucket(Bucket=bucket)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "404":
            raise
        client.create_bucket(Bucket=bucket)
