"""Tests for the S3 storage helper (stubbed client, no network)."""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from erp_core import errors, storage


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


def test_a_download_has_the_name_asked_for_or_the_stored_one() -> None:
    client = StubClient()
    storage.presigned_get_url(client, "b", "k", download_filename="Számla 1.pdf")
    storage.presigned_get_url(client, "b", "k")
    storage.presigned_get_url(client, "b", "k", stored_disposition=True)
    assert [call[1].get("ResponseContentDisposition") for call in client.calls] == [
        "attachment; filename*=UTF-8''Sz%C3%A1mla%201.pdf",
        "attachment",
        None,
    ]
    assert storage.attachment_disposition('a"\r\nb.pdf') == (
        "attachment; filename*=UTF-8''a%22%0D%0Ab.pdf"
    )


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


_SETTINGS = storage.S3Settings(
    endpoint_url="http://s3.test:9000",
    access_key="the-access-key",
    secret_key="the-secret-key",
    bucket="justerp",
)


@pytest.fixture
def no_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(storage, "_clients", {})


@pytest.mark.usefixtures("no_clients")
def test_s3_client_is_built_once_per_configuration() -> None:
    client = storage.get_s3_client(_SETTINGS)
    assert storage.get_s3_client(replace(_SETTINGS)) is client
    for changed in (
        replace(_SETTINGS, endpoint_url="http://other.test:9000"),
        replace(_SETTINGS, access_key="another"),
        replace(_SETTINGS, secret_key="another"),
        replace(_SETTINGS, region="eu-central-1"),
        replace(_SETTINGS, public_url="https://files.test"),
    ):
        other = storage.get_s3_client(changed)
        assert other is not client
        assert other.meta.endpoint_url == changed.endpoint_url
        assert other.meta.region_name == changed.region


@pytest.mark.usefixtures("no_clients")
def test_links_have_the_address_that_browsers_reach(monkeypatch: pytest.MonkeyPatch) -> None:
    """Issue #608: in Compose they named ``rustfs``, which only containers can look up."""
    monkeypatch.setenv("S3_ENDPOINT_URL", "http://rustfs:9000")
    monkeypatch.setenv("S3_ACCESS_KEY", "the-access-key")
    monkeypatch.setenv("S3_SECRET_KEY", "the-secret-key")
    for public, base in (("", "http://rustfs:9000"), ("https://files.test", "https://files.test")):
        monkeypatch.setenv("S3_PUBLIC_URL", public)
        client = storage.get_s3_client(storage.s3_settings_from_env())
        assert client.meta.endpoint_url == "http://rustfs:9000"  # the server's own calls
        for link in (storage.presigned_get_url, storage.presigned_put_url):
            assert link(client, "justerp", "t/t1/E/d1/f.pdf").startswith(
                f"{base}/justerp/t/t1/E/d1/f.pdf?"
            )


@pytest.mark.usefixtures("no_clients")
def test_each_timeout_has_its_own_client() -> None:
    plain = storage.get_s3_client(_SETTINGS)
    impatient = storage.get_s3_client(_SETTINGS, timeout_seconds=7)
    assert storage.get_s3_client(_SETTINGS) is plain
    assert storage.get_s3_client(_SETTINGS, timeout_seconds=7) is impatient
    other = storage.get_s3_client(_SETTINGS, timeout_seconds=8)
    assert [c.meta.config.read_timeout for c in (plain, impatient, other)] == [60, 7, 8]
    assert impatient.meta.config.connect_timeout == 7
    assert impatient.meta.config.retries["total_max_attempts"] == 1
    assert impatient.meta.config.max_pool_connections == plain.meta.config.max_pool_connections


@pytest.mark.usefixtures("no_clients")
def test_threads_that_ask_first_get_one_client(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[object] = []
    start = threading.Barrier(8)

    def build(settings: storage.S3Settings, timeout: float | None) -> tuple[object, bool]:
        time.sleep(0.05)
        built.append(object())
        return built[-1], True

    def ask() -> object:
        start.wait(timeout=5)
        return storage.get_s3_client(_SETTINGS)

    monkeypatch.setattr(storage, "_new_s3_client", build)
    with ThreadPoolExecutor(max_workers=8) as pool:
        clients = [future.result() for future in [pool.submit(ask) for _ in range(8)]]
    assert len(built) == 1
    assert all(client is built[0] for client in clients)


@pytest.mark.usefixtures("no_clients")
def test_s3_client_keeps_a_connection_for_every_thread_that_uses_it() -> None:
    # The most asyncio's default executor (``to_thread``) has, whatever this
    # machine's CPU count, plus the event loop's thread.
    assert storage.get_s3_client(_SETTINGS).meta.config.max_pool_connections >= 32 + 1


@pytest.mark.usefixtures("no_clients")
def test_credentials_stay_out_of_reprs() -> None:
    storage.get_s3_client(_SETTINGS)
    storage.get_s3_client(_SETTINGS, timeout_seconds=7)
    for text in (repr(_SETTINGS), repr(storage._clients)):
        assert "http://s3.test:9000" in text
        assert "the-access-key" not in text
        assert "the-secret-key" not in text


@pytest.mark.usefixtures("no_clients")
def test_a_client_without_credentials_is_not_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    # No keys in the settings leaves boto3 its own chain; empty it.
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    for name in ("AWS_SHARED_CREDENTIALS_FILE", "AWS_CONFIG_FILE", "BOTO_CONFIG"):
        monkeypatch.setenv(name, os.devnull)
    for name in ("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "AWS_CONTAINER_CREDENTIALS_FULL_URI"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    settings = replace(_SETTINGS, access_key="", secret_key="")

    without = storage.get_s3_client(settings)
    assert storage._clients == {}
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "appeared-later")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "appeared-later")
    client = storage.get_s3_client(settings)
    assert client is not without
    assert "appeared-later" in storage.presigned_get_url(client, "justerp", "t/t1/E/d1/f.pdf")
    assert storage.get_s3_client(settings) is client


@pytest.mark.parametrize(
    ("problem", "told"),
    [
        (_client_error("404"), errors.NotFound),
        (_client_error("403"), errors.ServiceUnavailable),
        (EndpointConnectionError(endpoint_url="http://10.0.0.7"), errors.ServiceUnavailable),
        (None, None),
    ],
)
async def test_a_file_is_looked_for_before_a_link_is_given(
    monkeypatch: pytest.MonkeyPatch, problem: Exception | None, told: type[Exception] | None
) -> None:
    """The browser leaves the app for a link and would show the storage's own error."""

    class Bucket(StubClient):
        def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:
            if problem is not None:
                raise problem
            return {"ContentLength": 1}

    asked: list[float] = []

    def _client(_settings: Any, *, timeout_seconds: float) -> Bucket:
        asked.append(timeout_seconds)
        return Bucket()

    monkeypatch.setattr(storage, "get_s3_client", _client)
    settings = storage.S3Settings("http://10.0.0.7", "x", "b", "k", "s")
    if told is None:
        await storage.require_stored(settings, "a/b.pdf")
    else:
        with pytest.raises(told) as raised:
            await storage.require_stored(settings, "a/b.pdf")
        if isinstance(raised.value, errors.NotFound):
            assert raised.value.details == {"reason": "file_missing"}
    assert asked == [5.0]  # Nobody waits longer for the answer.
