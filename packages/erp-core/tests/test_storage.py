"""Tests for the S3 storage helper (stubbed client, no network)."""

from __future__ import annotations

from typing import Any

import pytest
from botocore.exceptions import ClientError
from erp_core import storage


class StubClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any], int]] = []
        self.head_error: ClientError | None = None
        self.created: list[str] = []

    def generate_presigned_url(self, operation: str, Params: dict[str, Any], ExpiresIn: int) -> str:
        self.calls.append((operation, Params, ExpiresIn))
        return f"https://s3.test/{operation}?key={Params['Key']}"

    def head_bucket(self, Bucket: str) -> dict[str, Any]:
        if self.head_error is not None:
            raise self.head_error
        return {}

    def create_bucket(self, Bucket: str) -> dict[str, Any]:
        self.created.append(Bucket)
        return {}

    def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        raise _client_error("404")

    def get_object(self, Bucket: str, Key: str, Range: str | None = None) -> dict[str, Any]:
        raise _client_error("NoSuchKey")

    def delete_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        return {}


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "test"}}, "HeadBucket")


def test_attachment_key_namespaces_tenant() -> None:
    key = storage.attachment_key("tenant-1", "SalesOrder", "doc-9", "invoice.pdf")
    assert key == "t/tenant-1/SalesOrder/doc-9/invoice.pdf"


def test_attachment_key_strips_traversal() -> None:
    key = storage.attachment_key("t1", "E", "d1", "../../etc/passwd")
    assert key == "t/t1/E/d1/passwd"


def test_attachment_key_rejects_bad_segments() -> None:
    with pytest.raises(ValueError):
        storage.attachment_key("../evil", "E", "d1", "f.pdf")
    with pytest.raises(ValueError):
        storage.attachment_key("t1", "E", "d1", "..")


def test_presigned_urls_use_bucket_and_key() -> None:
    client = StubClient()
    put = storage.presigned_put_url(
        client, "justerp", "t/t1/E/d1/f.pdf", content_type="application/pdf"
    )
    get = storage.presigned_get_url(client, "justerp", "t/t1/E/d1/f.pdf")
    assert "put_object" in put
    assert "get_object" in get
    assert client.calls[0][1] == {
        "Bucket": "justerp",
        "Key": "t/t1/E/d1/f.pdf",
        "ContentType": "application/pdf",
    }


def test_ensure_bucket_creates_only_on_404() -> None:
    client = StubClient()
    storage.ensure_bucket(client, "justerp")
    assert client.created == []

    client.head_error = _client_error("404")
    storage.ensure_bucket(client, "justerp")
    assert client.created == ["justerp"]

    client.head_error = _client_error("403")
    with pytest.raises(ClientError):
        storage.ensure_bucket(client, "justerp")
