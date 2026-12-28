"""``Idempotency-Key`` support for writes (issues #104 and #421).

Covered endpoints: under ``/api/v1/resource/...`` single create, change,
bulk, lifecycle actions and comment create; a change of settings; and the
module routes that declare ``erp_core.sdk.http.repeat_safe``. The client sends
``Idempotency-Key: <unique-per-operation>``; the API stores the request
fingerprint (``sha256`` of method, path and raw body) with the success
response in ``core.idempotency_key`` (tenant- and user-scoped, kept for at
least 7 days and then deleted by the worker, ``erp_worker.stored_answers``).

Contract:

* no header → the request runs normally (headers are opt-in, never required);
* fresh key → the request runs and the 2xx response is stored;
* same key + same fingerprint → the stored status/body returns with
  ``Idempotent-Replay: true`` and no side effects;
  — after the checks of a read: an answer whose record the caller may no longer
  read is a ``403`` or ``404`` (:mod:`erp_api.resource.replays`), and the stored
  answer stays;
* same key + different fingerprint → ``422`` (the key already ran a
  different operation);
* an answer that is no longer kept, because a record in it was anonymized or its
  comment was changed → ``410`` with the records it held; the request is not
  carried out again (:mod:`erp_core.kernel.stored_answers`);
* concurrent duplicate → the second request blocks on the claim row until
  the first commits, then replays it; a visibly in-flight claim answers
  ``409`` so the client retries instead of double-applying.

Only success is stored: a 4xx/5xx rolls the claim back with the request
transaction, so the client can fix the body and retry the same key.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from erp_core import errors
from erp_core.data import update, upsert
from erp_core.deps import RequestContext
from erp_core.kernel.erasures import erasures_so_far
from erp_core.kernel.stored_answers import may_keep_answer
from erp_core.tables import IDEMPOTENCY_KEY
from fastapi import Request
from fastapi.responses import JSONResponse

#: Request header carrying the client-chosen operation key.
IDEMPOTENCY_KEY_HEADER = "Idempotency-Key"

#: Response header marking a replayed (not re-executed) response.
IDEMPOTENT_REPLAY_HEADER = "Idempotent-Replay"

#: Longest accepted key; longer keys are a 400 (never silently truncated).
MAX_KEY_LENGTH = 128


#: OpenAPI entry of every route that takes an ``Idempotency-Key``.
ANSWER_GONE_RESPONSE: dict[str, Any] = {
    "description": "A repeated request went through before, and its answer is no longer kept"
}


@dataclass(frozen=True, slots=True)
class StoredReplay:
    """A previous success to return instead of re-executing the request.

    ``records`` names what the answer holds. Without ``kept`` only that is left.
    """

    status_code: int
    body: Any
    records: tuple[str, ...] = ()
    kept: bool = True


def fingerprint_for(method: str, path: str, body: bytes) -> str:
    """Fingerprint one idempotent request (pure: unit-testable)."""
    digest = hashlib.sha256()
    digest.update(method.upper().encode())
    digest.update(b"\n")
    digest.update(path.encode())
    digest.update(b"\n")
    digest.update(body)
    return digest.hexdigest()


def idempotency_key_from(request: Request) -> str | None:
    """The validated key, or ``None`` when the request carries none.

    A blank header counts as absent. An overlong key is a 400 so clients
    notice instead of colliding on a truncated value.
    """
    raw = request.headers.get(IDEMPOTENCY_KEY_HEADER)
    if raw is None or not raw.strip():
        return None
    key = raw.strip()
    if len(key) > MAX_KEY_LENGTH:
        raise errors.ValidationError(
            f"Idempotency-Key is too long (max {MAX_KEY_LENGTH} characters)",
            field_errors=[
                {"field": IDEMPOTENCY_KEY_HEADER, "message": "key is too long"},
            ],
        )
    return key


def _in_progress(key: str) -> errors.ConflictError:
    busy = errors.ConflictError(
        f"Idempotency-Key {key!r} is already being processed; retry shortly"
    )
    busy.details = {"retryable": True}
    return busy


async def claim_idempotency_key(
    connection: Any,
    *,
    tenant_id: UUID,
    user_id: UUID,
    key: str,
    fingerprint: str,
) -> StoredReplay | None:
    """Claim ``key`` for this fingerprint, or return the stored replay.

    Returns ``None`` when the key is freshly claimed (the caller runs the
    request and then calls :func:`complete_idempotency_key`). Raises
    :class:`~erp_core.errors.UnprocessableError` (422) when the key already
    ran a different body, and :class:`~erp_core.errors.ConflictError` (409)
    when a first request is visibly still in flight.
    """
    # Before the request reads any record: an anonymization after this is noticed.
    erasures = await erasures_so_far(connection, tenant_id=tenant_id)
    claim = {
        "user_id": user_id,
        "key": key,
        "fingerprint": fingerprint,
        "erasures_before": erasures,
    }
    row = None
    while row is None:
        # Again if the worker deleted the expired key between the two statements.
        inserted = await upsert(
            connection, IDEMPOTENCY_KEY, claim, conflict=["user_id", "key"], tenant_id=tenant_id
        )
        if inserted is not None:
            return None
        row = await connection.fetchrow(
            "SELECT fingerprint, status_code, response_body, records"
            " FROM core.idempotency_key"
            " WHERE tenant_id = $1 AND user_id = $2 AND key = $3",
            tenant_id,
            user_id,
            key,
        )
    if row["status_code"] is not None and row["fingerprint"] is None:
        # Forgotten, so nobody can tell whether this is the same request.
        return StoredReplay(
            int(row["status_code"]), None, records=tuple(row["records"]), kept=False
        )
    if row["fingerprint"] != fingerprint:
        raise errors.UnprocessableError(
            f"Idempotency-Key {key!r} was already used with a different request body",
            field_errors=[
                {"field": IDEMPOTENCY_KEY_HEADER, "message": "key was already used"},
            ],
        )
    if row["status_code"] is None:
        raise _in_progress(key)
    return StoredReplay(
        int(row["status_code"]), json.loads(row["response_body"]), records=tuple(row["records"])
    )


async def complete_idempotency_key(
    connection: Any,
    *,
    tenant_id: UUID,
    user_id: UUID,
    key: str,
    status_code: int,
    body: Any,
    records: Sequence[str],
) -> None:
    """Store the success response for ``key`` (same transaction).

    If a record may have been anonymized since the request began, only that it
    went through is stored.
    """
    kept = await may_keep_answer(connection, tenant_id=tenant_id, user_id=user_id, key=key)
    changes = {"status_code": status_code, "records": list(records)}
    if kept:
        changes["response_body"] = json.dumps(body, default=str)
    else:
        changes["fingerprint"] = None
    await update(connection, IDEMPOTENCY_KEY, (user_id, key), changes, tenant_id=tenant_id)


def replay_response(replay: StoredReplay) -> JSONResponse:
    """Render a stored replay with the ``Idempotent-Replay`` marker."""
    return JSONResponse(
        status_code=replay.status_code,
        content=replay.body,
        headers={IDEMPOTENT_REPLAY_HEADER: "true"},
    )


async def claim_for_request(
    request: Request,
    ctx: RequestContext,
    tx: Any,
    body: bytes,
) -> tuple[str | None, StoredReplay | None]:
    """Claim the request's key; ``(None, None)`` when it carries none.

    ``tx`` is the request transaction (claim + completion commit with the
    business write; failures roll the claim back). ``user_id`` values that
    are not UUIDs (stubbed contexts in no-database tests) skip the store
    and run normally — real tenants always carry UUID subjects.
    """
    key = idempotency_key_from(request)
    if key is None:
        return None, None
    try:
        user_uuid = UUID(ctx.user_id)
        tenant_uuid = UUID(ctx.tenant_id)
    except ValueError:
        return None, None
    fingerprint = fingerprint_for(request.method, request.url.path, body)
    replay = await claim_idempotency_key(
        tx.connection,
        tenant_id=tenant_uuid,
        user_id=user_uuid,
        key=key,
        fingerprint=fingerprint,
    )
    return key, replay


async def complete_for_request(
    tx: Any,
    ctx: RequestContext,
    key: str,
    *,
    status_code: int,
    body: Any,
    records: Sequence[str],
) -> None:
    """Store the success response; no-op for non-UUID stub contexts.

    ``records`` names every record the answer holds
    (:func:`~erp_api.resource.replays.records_in`), so that an anonymization
    finds it. Pass none only for an answer that can hold no personal data.
    """
    try:
        user_uuid = UUID(ctx.user_id)
        tenant_uuid = UUID(ctx.tenant_id)
    except ValueError:
        return
    await complete_idempotency_key(
        tx.connection,
        tenant_id=tenant_uuid,
        user_id=user_uuid,
        key=key,
        status_code=status_code,
        body=body,
        records=records,
    )
