"""Unit tests for runtime frontend bundle validation (issue #67).

Pure manifest, hashing, platform-range, shared-range and signature
checks: no database, no network.
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from erp_core.frontend import (
    BundleError,
    check_shared_ranges,
    install_bundle_from_dir,
    manifest_to_dict,
    parse_bundle_manifest,
    sha384_sri,
    sign_entry_bytes,
    verify_bundle_dir,
)


def _manifest(**overrides: object) -> dict[str, Any]:
    entry = b"export default {name: 't99'};"
    base: dict[str, Any] = {
        "name": "t99",
        "version": "0.1.0",
        "entry": "index.js",
        "files": [
            {"path": "index.js", "sha384": sha384_sri(entry), "size": len(entry)},
        ],
        "depends": [],
        "platform": ">=0.1,<99.0",
        "shared": {"react": "19.0.0", "react-dom": "19.0.0"},
        "navigation": [{"section": "Extras", "label": "T99", "path": "/t99"}],
    }
    base.update(overrides)
    return base


def _write_bundle(
    tmp_path: Path, manifest: dict[str, Any], entry: bytes, name: str = "bundle"
) -> Path:
    bundle_dir = tmp_path / name
    bundle_dir.mkdir()
    (bundle_dir / "bundle.json").write_text(json.dumps(manifest), encoding="utf-8")
    (bundle_dir / "index.js").write_bytes(entry)
    return bundle_dir


def _keypair() -> tuple[str, str]:
    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("utf-8")
    public_pem = (
        private.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode("utf-8")
    )
    return private_pem, public_pem


def test_parse_accepts_minimal_manifest() -> None:
    manifest = parse_bundle_manifest(_manifest())
    assert manifest.name == "t99"
    assert manifest.entry == "index.js"
    assert manifest.entry_integrity == _manifest()["files"][0]["sha384"]
    assert manifest.signature is None


def test_parse_rejects_bad_manifest() -> None:
    with pytest.raises(BundleError, match="non-empty string"):
        parse_bundle_manifest({})
    with pytest.raises(BundleError, match="invalid module name"):
        parse_bundle_manifest(_manifest(name="Bad Name"))
    with pytest.raises(BundleError, match="invalid version"):
        parse_bundle_manifest(_manifest(version="not-a-version"))
    with pytest.raises(BundleError, match="not listed in 'files'"):
        parse_bundle_manifest(_manifest(entry="missing.js"))


def test_parse_rejects_path_traversal() -> None:
    manifest = _manifest()
    manifest["files"] = [{"path": "../evil.js", "sha384": sha384_sri(b"x"), "size": 1}]
    with pytest.raises(BundleError, match="unsafe file path"):
        parse_bundle_manifest(manifest)


def test_parse_keeps_the_route_paths() -> None:
    parsed = parse_bundle_manifest(_manifest(routes=["/t99", "/app/t99/board/:id"]))
    assert parsed.routes == ("/t99", "/app/t99/board/:id")
    assert manifest_to_dict(parsed)["routes"] == ["/t99", "/app/t99/board/:id"]
    assert parse_bundle_manifest(_manifest()).routes == ()
    for wrong in ("/t99", [1], ["t99"]):
        with pytest.raises(BundleError, match="'routes'"):
            parse_bundle_manifest(_manifest(routes=wrong))


def test_parse_rejects_unknown_shared_dep() -> None:
    with pytest.raises(BundleError, match="unknown shared dependency"):
        parse_bundle_manifest(_manifest(shared={"left-pad": "1.0.0"}))


def test_verify_accepts_good_bundle(tmp_path: Path) -> None:
    entry = b"export default {name: 't99'};"
    bundle_dir = _write_bundle(tmp_path, _manifest(), entry)
    manifest = verify_bundle_dir(bundle_dir, module="t99", platform_version="0.1.0")
    assert manifest.version == "0.1.0"


def test_verify_rejects_wrong_module_and_platform(tmp_path: Path) -> None:
    entry = b"export default {name: 't99'};"
    bundle_dir = _write_bundle(tmp_path, _manifest(), entry)
    with pytest.raises(BundleError, match="not 'other'"):
        verify_bundle_dir(bundle_dir, module="other", platform_version="0.1.0")
    with pytest.raises(BundleError, match="requires platform"):
        verify_bundle_dir(bundle_dir, module="t99", platform_version="99.0.0")


def test_verify_rejects_tampered_file(tmp_path: Path) -> None:
    entry = b"export default {name: 't99'};"
    bundle_dir = _write_bundle(tmp_path, _manifest(), entry)
    (bundle_dir / "index.js").write_bytes(b"export default {name: 't98'};")
    with pytest.raises(BundleError, match="hash mismatch"):
        verify_bundle_dir(bundle_dir, module="t99", platform_version="0.1.0")


def test_verify_rejects_size_mismatch(tmp_path: Path) -> None:
    entry = b"export default {name: 't99'};"
    manifest = _manifest()
    manifest["files"][0]["size"] += 1
    bundle_dir = _write_bundle(tmp_path, manifest, entry)
    with pytest.raises(BundleError, match="manifest says"):
        verify_bundle_dir(bundle_dir, module="t99", platform_version="0.1.0")


def test_verify_rejects_oversize_bundle(tmp_path: Path) -> None:
    entry = b"x" * 64
    manifest = _manifest()
    manifest["files"] = [manifest["files"][0]] + [
        {"path": f"chunk-{index}.js", "sha384": sha384_sri(entry), "size": len(entry)}
        for index in range(400_000)
    ]
    # Listing alone exceeds the bundle limit without writing any files.
    with pytest.raises(BundleError, match="exceeds the bundle limit"):
        parse_bundle_manifest(manifest)


def test_signature_round_trip(tmp_path: Path) -> None:
    entry = b"export default {name: 't99'};"
    private_pem, public_pem = _keypair()
    manifest = _manifest()
    manifest["signature"] = {
        "keyId": "2026-11",
        "value": sign_entry_bytes(entry, private_pem),
    }
    bundle_dir = _write_bundle(tmp_path, manifest, entry)
    parsed = verify_bundle_dir(
        bundle_dir, module="t99", platform_version="0.1.0", public_key_pem=public_pem
    )
    assert parsed.signature is not None
    assert parsed.signature.key_id == "2026-11"
    # Tampering the entry breaks the signature even when the hash list
    # was rebuilt around the tampered bytes.
    tampered = b"tampered!"
    manifest["files"][0]["sha384"] = sha384_sri(tampered)
    manifest["files"][0]["size"] = len(tampered)
    bundle_dir = _write_bundle(tmp_path, manifest, tampered, name="bundle-tampered")
    with pytest.raises(BundleError, match="signature verification failed"):
        verify_bundle_dir(
            bundle_dir, module="t99", platform_version="0.1.0", public_key_pem=public_pem
        )


def test_signature_required_and_rotation(tmp_path: Path) -> None:
    entry = b"export default {name: 't99'};"
    bundle_dir = _write_bundle(tmp_path, _manifest(), entry)
    with pytest.raises(BundleError, match="signatures are required"):
        verify_bundle_dir(
            bundle_dir, module="t99", platform_version="0.1.0", require_signature=True
        )
    # Rotation grace: a bundle signed with the previous key still verifies.
    old_private, old_public = _keypair()
    _, new_public = _keypair()
    manifest = _manifest()
    manifest["signature"] = {"keyId": "2026-10", "value": sign_entry_bytes(entry, old_private)}
    bundle_dir = _write_bundle(tmp_path, manifest, entry, name="bundle-rotated")
    parsed = verify_bundle_dir(
        bundle_dir,
        module="t99",
        platform_version="0.1.0",
        public_key_pem=new_public,
        previous_public_key_pem=old_public,
    )
    assert parsed.signature is not None


def test_sha384_sri_matches_hashlib() -> None:
    data = b"hello bundle"
    expected = "sha384-" + base64.b64encode(hashlib.sha384(data).digest()).decode("ascii")
    assert sha384_sri(data) == expected


def test_check_shared_ranges() -> None:
    assert check_shared_ranges({"react": "19.1.0"}, {"react": "19.0.0"}) == []
    problems = check_shared_ranges({"react": "19.0.0"}, {"react": "18.3.0"})
    assert len(problems) == 1
    assert "react" in problems[0]
    assert "18.3.0" in problems[0]
    missing = check_shared_ranges({"react": "19.0.0"}, {})
    assert missing
    assert "not provided" in missing[0]


def test_install_bundle_from_dir_publishes_files(tmp_path: Path) -> None:
    entry = b"export default {name: 't99'};"
    bundle_dir = _write_bundle(tmp_path, _manifest(), entry)
    root = tmp_path / "store"
    manifest = install_bundle_from_dir(
        bundle_dir, module="t99", platform_version="0.1.0", root=root
    )
    stored = root / "t99" / "0.1.0" / "index.js"
    assert stored.read_bytes() == entry
    assert manifest.entry_integrity == sha384_sri(entry)
