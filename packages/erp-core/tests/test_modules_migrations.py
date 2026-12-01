"""Unit tests for the checksummed migration runner (issue #19, no database).

Covers the pure surface: digest stability, raw-bytes hashing (line endings
count as edits), filename ordering, and the tamper error's message.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from erp_core.modules.migrations import (
    MIGRATION_LOCK_KEY,
    MigrationChecksumError,
    MigrationResult,
    migration_files,
    sha256_bytes,
    sha256_file,
)


def test_sha256_matches_hashlib_vector() -> None:
    assert (
        sha256_bytes(b"abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )


def test_line_ending_change_counts_as_edit() -> None:
    assert sha256_bytes(b"select 1;\n") != sha256_bytes(b"select 1;\r\n")
    assert sha256_bytes(b"select 1;\n") != sha256_bytes(b"select 1; \n")


def test_sha256_file_hashes_raw_bytes(tmp_path: Path) -> None:
    target = tmp_path / "0001_init.sql"
    target.write_bytes(b"select 1;\n")
    assert sha256_file(target) == sha256_bytes(b"select 1;\n")


def test_migration_files_sorted_by_filename(tmp_path: Path) -> None:
    for name in ("0002_b.sql", "0001_a.sql", "notes.txt", "0003_c.sql"):
        (tmp_path / name).write_text("select 1;")
    assert [p.name for p in migration_files(tmp_path)] == [
        "0001_a.sql",
        "0002_b.sql",
        "0003_c.sql",
    ]


def test_migration_files_missing_dir_is_empty(tmp_path: Path) -> None:
    assert migration_files(tmp_path / "no-such-dir") == []


def test_checksum_error_names_module_file_and_both_hashes() -> None:
    recorded = "a" * 64
    current = "b" * 64
    with pytest.raises(MigrationChecksumError) as excinfo:
        raise MigrationChecksumError(
            module="test", filename="0002_add.sql", recorded=recorded, current=current
        )
    message = str(excinfo.value)
    assert "'test'" in message
    assert "'0002_add.sql'" in message
    assert recorded in message
    assert current in message
    assert excinfo.value.module == "test"
    assert excinfo.value.filename == "0002_add.sql"
    assert excinfo.value.recorded_checksum == recorded
    assert excinfo.value.current_checksum == current


def test_lock_key_is_a_stable_bigint_distinct_from_scheduler() -> None:
    assert isinstance(MIGRATION_LOCK_KEY, int)
    assert -(2**63) <= MIGRATION_LOCK_KEY < 2**63
    assert MIGRATION_LOCK_KEY != 939472  # worker SCHEDULER_LOCK_KEY


def test_result_is_immutable_value() -> None:
    result = MigrationResult(module="test", applied=("0001.sql",), warnings=(), total_files=1)
    assert result.applied == ("0001.sql",)
    with pytest.raises(AttributeError):
        result.applied = ()  # type: ignore[misc]
