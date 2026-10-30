import hashlib
import hmac
import time

from erp_remote_sdk.security import verify_signature


def test_verify_signature_roundtrip() -> None:
    secret = "s"
    body = b"{}"
    ts = str(int(time.time()))
    sig = hmac.new(secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    assert verify_signature(secret, body, sig, ts) is True
    assert verify_signature(secret, body, "bad", ts) is False
