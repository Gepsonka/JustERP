"""Configuration-kind interface tests (issue #224, ``ARCHITECTURE.md`` §9.11).

The kernel owns the kind contract and the registry; the engine lives in
the optional ``config_as_code`` module. These tests pin the interface
itself — registration, ordering, identification, secret references and
the safety/canonical primitives — with scratch kinds only, never the
engine and never a module's contribution.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from erp_core import errors
from erp_core.config_kinds import (
    SECRET_REF_PREFIX,
    ConfigFileError,
    ConfigKind,
    canonicalize,
    config_kind_names,
    ensure_config_kind_contributions,
    get_config_kind,
    hash_canonical,
    identify,
    iter_config_kinds,
    load_yaml_document,
    read_kind_dir,
    register_config_kind,
    register_kernel_kinds,
    resolve_secret,
    unregister_config_kind,
)
from erp_core.config_kinds.model import ApplyContext
from erp_core.db import EngineConnection
from erp_core.modules.errors import ModuleRegistrationError

#: Kernel-owned kinds in engine (apply) order: modules first (enablement
#: reshapes compilation), roles before the profiles that bundle them,
#: customizations before settings. Contributions sort after these, by name.
KERNEL_SIX = (
    "modules",
    "roles",
    "role_profiles",
    "module_profiles",
    "customizations",
    "settings",
)


def _scratch_kind(name: str = "scratch_alpha", file: str = "scratch_alpha.yaml") -> ConfigKind:
    """A minimal kind for registry tests (pure functions, no database)."""

    async def _export(connection: EngineConnection, tenant_id: UUID) -> list[dict[str, Any]]:
        del connection, tenant_id
        return []

    async def _apply(ctx: ApplyContext, data: Mapping[str, Any], action: str) -> str:
        del ctx, data, action
        return "skipped: scratch"

    return ConfigKind(
        name=name,
        file=file,
        export=_export,
        identifier=lambda data: str(data.get("name")),
        fingerprint=lambda data: hash_canonical({"name": data.get("name")}),
        apply_item=_apply,
    )


@pytest.fixture
def scratch_kind() -> Iterator[ConfigKind]:
    """A scratch kind removed after the test (the registry is process-global)."""
    kind = _scratch_kind()
    register_config_kind(kind, module="scratch")
    try:
        yield kind
    finally:
        unregister_config_kind(kind.name, module="scratch")


def test_kernel_kinds_register_in_apply_order() -> None:
    """Importing the interface leaves the six kernel kinds first, in order."""
    names = config_kind_names()
    assert names[:6] == KERNEL_SIX
    assert [name for name, _ in iter_config_kinds()][:6] == list(KERNEL_SIX)


def test_register_kernel_kinds_is_idempotent() -> None:
    """Re-registering the kernel kinds (double import, reload) is a no-op."""
    register_kernel_kinds()
    assert config_kind_names()[:6] == KERNEL_SIX


def test_register_and_unregister_scratch_kind(scratch_kind: ConfigKind) -> None:
    """A contribution registers under its module and unregisters cleanly."""
    assert get_config_kind(scratch_kind.name) is scratch_kind
    assert scratch_kind.name in config_kind_names()
    unregister_config_kind(scratch_kind.name, module="scratch")
    with pytest.raises(KeyError):
        get_config_kind(scratch_kind.name)
    # Re-register so the fixture teardown (which unregisters) stays valid.
    register_config_kind(scratch_kind, module="scratch")


def test_register_same_object_is_noop(scratch_kind: ConfigKind) -> None:
    """Same-object re-registration (startup + engine resolution) never fails."""
    register_config_kind(scratch_kind, module="scratch")
    assert get_config_kind(scratch_kind.name) is scratch_kind


def test_register_name_collision_fails() -> None:
    """A different object under a taken name fails fast, naming the owner."""
    first = _scratch_kind(name="scratch_clash")
    register_config_kind(first, module="scratch")
    try:
        with pytest.raises(ModuleRegistrationError, match="scratch_clash"):
            register_config_kind(_scratch_kind(name="scratch_clash"), module="other")
    finally:
        unregister_config_kind("scratch_clash", module="scratch")


def test_register_rejects_bad_shapes() -> None:
    """Empty names, bad characters, missing files and non-kinds fail fast."""
    with pytest.raises(ModuleRegistrationError):
        register_config_kind(_scratch_kind(name=""), module="scratch")
    with pytest.raises(ModuleRegistrationError):
        register_config_kind(_scratch_kind(name="Not Lower"), module="scratch")
    with pytest.raises(ModuleRegistrationError):
        register_config_kind(_scratch_kind(name="scratch_nofile", file=""), module="scratch")
    with pytest.raises(ModuleRegistrationError):
        register_config_kind(object(), module="scratch")  # type: ignore[arg-type]


def test_unregister_refuses_kernel_and_strangers() -> None:
    """Kernel kinds stay; strangers cannot remove another module's kind."""
    with pytest.raises(ModuleRegistrationError):
        unregister_config_kind("roles", module="scratch")
    with pytest.raises(ModuleRegistrationError):
        unregister_config_kind("no_such_kind", module="scratch")
    kind = _scratch_kind(name="scratch_guard")
    register_config_kind(kind, module="scratch")
    try:
        with pytest.raises(ModuleRegistrationError):
            unregister_config_kind("scratch_guard", module="other")
    finally:
        unregister_config_kind("scratch_guard", module="scratch")


def test_ensure_contributions_is_idempotent() -> None:
    """Resolving installed contributions twice never fails (same objects)."""
    ensure_config_kind_contributions()
    before = config_kind_names()
    ensure_config_kind_contributions()
    assert config_kind_names() == before


async def test_register_modules_rejects_duplicate_kind() -> None:
    """Two modules claiming one kind name fail fast at startup (issue #224)."""
    from erp_core.modules.manifest import ModuleManifest
    from erp_core.modules.registration import (
        Module,
        ModuleEntry,
        register_modules,
    )

    class _Clashing(Module):
        name = "scratch_clash_mod"
        config_kinds = (_scratch_kind(name="scratch_clash_kind"),)

    other = _scratch_kind(name="scratch_clash_kind")
    register_config_kind(other, module="scratch_other")
    try:
        entries = {
            "scratch_clash_mod": ModuleEntry(
                manifest=ModuleManifest(name="scratch_clash_mod", version="0"),
                module=_Clashing(),
            )
        }
        with pytest.raises(ModuleRegistrationError, match="scratch_clash_kind"):
            await register_modules(entries)
    finally:
        unregister_config_kind("scratch_clash_kind", module="scratch_other")


def test_identify_disambiguates_duplicate_keys() -> None:
    """Two rows sharing the natural key gain a fingerprint suffix (roles kind)."""
    items = [{"name": "Support"}, {"name": "Support"}]
    first, second = identify("roles", items)
    assert first == "Support"
    assert second.startswith("Support#")
    assert second != first


def test_resolve_secret_prefers_explicit_over_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit values win; the environment is the fallback; missing is None."""
    assert SECRET_REF_PREFIX == "env:"
    monkeypatch.setenv("WEBHOOK_SECRET_CONFIG_KINDS_TEST_VAR", "from-env")
    assert resolve_secret("env:WEBHOOK_SECRET_CONFIG_KINDS_TEST_VAR", None) == "from-env"
    assert (
        resolve_secret(
            "env:WEBHOOK_SECRET_CONFIG_KINDS_TEST_VAR",
            {"WEBHOOK_SECRET_CONFIG_KINDS_TEST_VAR": "explicit"},
        )
        == "explicit"
    )
    monkeypatch.delenv("WEBHOOK_SECRET_CONFIG_KINDS_TEST_VAR")
    assert resolve_secret("env:WEBHOOK_SECRET_CONFIG_KINDS_TEST_VAR", None) is None
    assert (
        resolve_secret(
            "env:WEBHOOK_SECRET_CONFIG_KINDS_TEST_VAR", {"WEBHOOK_SECRET_CONFIG_KINDS_TEST_VAR": ""}
        )
        is None
    )


def test_resolve_secret_rejects_bad_format() -> None:
    """Malformed references fail with a validation error (never a 500)."""
    with pytest.raises(errors.ValidationError):
        resolve_secret("WEBHOOK_SECRET_X", None)
    with pytest.raises(errors.ValidationError):
        resolve_secret("env:not-valid!", None)


def test_yaml_safety_rejects_anchors_oversize_and_depth(tmp_path: Path) -> None:
    anchored = tmp_path / "anchored.yaml"
    anchored.write_text("a: &x [1, 2]\nb: *x\n")
    with pytest.raises(ConfigFileError):
        load_yaml_document(anchored)
    big = tmp_path / "big.yaml"
    big.write_bytes(b"x: " + b"y" * 2_000_000)
    with pytest.raises(ConfigFileError):
        load_yaml_document(big)
    import yaml as _yaml

    nested: Any = "leaf"
    for _ in range(60):
        nested = [nested]
    deep = tmp_path / "deep.yaml"
    deep.write_text(_yaml.safe_dump(nested))
    with pytest.raises(ConfigFileError):
        load_yaml_document(deep)


def test_read_kind_dir_ignores_escape_symlinks(tmp_path: Path) -> None:
    outside = tmp_path / "outside.yaml"
    outside.write_text("kinds: {roles: []}")
    link = tmp_path / "export" / "roles.yaml"
    link.parent.mkdir(parents=True)
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")
    assert read_kind_dir(link.parent, allowed=frozenset({"roles.yaml"})) == {}


def test_canonical_hash_is_stable() -> None:
    document = {"b": 1, "a": [3, 2], "id": "volatile", "created_at": "whenever"}
    assert hash_canonical(document) == hash_canonical({"a": [3, 2], "b": 1})
    assert canonicalize({"a": 1, "id": "x"}) == {"a": 1}


@pytest.mark.parametrize(
    "variable",
    [
        "DATABASE_URL",
        "SUPABASE_SERVICE_ROLE_KEY",
        "JUSTERP_WEBHOOK_SECRET_KEY",
        "PATH",
        "HOME",
        "S3_SECRET_KEY",
        "SECRET_WEBHOOK_X",
        "NOT_WEBHOOK_SECRET_X",
    ],
)
def test_secret_reference_cannot_name_a_platform_variable(
    variable: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A config apply must never read an arbitrary variable of the API process."""
    monkeypatch.setenv(variable, "platform-secret-value")
    with pytest.raises(errors.ValidationError, match="not allowed"):
        resolve_secret(f"env:{variable}", None)
    # An explicit value for such a name does not make it acceptable: the name is the contract.
    with pytest.raises(errors.ValidationError, match="not allowed"):
        resolve_secret(f"env:{variable}", {variable: "explicit"})


def test_secret_reference_prefix_is_overridable_per_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAILER_SECRET_SMTP", "smtp-secret")
    assert resolve_secret("env:MAILER_SECRET_SMTP", None, env_prefixes=("MAILER_SECRET_",)) == (
        "smtp-secret"
    )
    with pytest.raises(errors.ValidationError, match="not allowed"):
        resolve_secret("env:MAILER_SECRET_SMTP", None)
