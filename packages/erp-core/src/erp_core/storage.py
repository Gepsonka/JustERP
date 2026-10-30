"""S3 file backend (RustFS): namespaced keys, presigned URLs, bucket bootstrap.

Browsers upload/download bytes directly against presigned URLs; the engine never
proxies file bytes. All keys are tenant-namespaced: ``t/{tenant}/{entity}/{doc}/{file}``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Protocol

_SEGMENT = re.compile(r"^[A-Za-z0-9_.-]+$")


class PresigningClient(Protocol):
    """Structural type for the boto3 S3 client surface we use (stubbed in tests)."""

    # ast-grep-ignore: no-ellipsis-body -- Protocol member; ... is the full definition.
    def generate_presigned_url(
        self, operation: str, Params: dict[str, Any], ExpiresIn: int
    ) -> str: ...

    # ast-grep-ignore: no-ellipsis-body -- Protocol member; ... is the full definition.
    def head_bucket(self, Bucket: str) -> dict[str, Any]: ...

    # ast-grep-ignore: no-ellipsis-body -- Protocol member; ... is the full definition.
    def create_bucket(self, Bucket: str) -> dict[str, Any]: ...


@dataclass(frozen=True)
class S3Settings:
    endpoint_url: str
    access_key: str
    secret_key: str
    bucket: str
    region: str = "us-east-1"


def get_s3_client(settings: S3Settings) -> Any:
    """Build a boto3 S3 client pinned to our endpoint/credentials (import is lazy)."""
    import boto3

    session = boto3.session.Session(
        aws_access_key_id=settings.access_key,
        aws_secret_access_key=settings.secret_key,
        region_name=settings.region,
    )
    return session.client("s3", endpoint_url=settings.endpoint_url)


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
    client: PresigningClient, bucket: str, key: str, *, expires_in: int = 3600
) -> str:
    """URL the browser GETs bytes from (short-lived, permission-checked first)."""
    return client.generate_presigned_url(
        "get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=expires_in
    )


def ensure_bucket(client: PresigningClient, bucket: str) -> None:
    """Create the bucket if missing (idempotent; run once at startup/deploy)."""
    from botocore.exceptions import ClientError

    try:
        client.head_bucket(Bucket=bucket)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "404":
            raise
        client.create_bucket(Bucket=bucket)
