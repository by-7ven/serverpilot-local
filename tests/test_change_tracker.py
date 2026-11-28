import os
from pathlib import Path

import pytest

from serverpilot_local.core.change_tracker import (
    fingerprint_project,
    fingerprints_differ,
)


def test_fingerprint_detects_a_relevant_file_change(tmp_path: Path) -> None:
    source = tmp_path / "src"
    source.mkdir()
    file_path = source / "app.js"
    file_path.write_text("const value = 1;", encoding="utf-8")
    previous = fingerprint_project(tmp_path)

    file_path.write_text("const value = 2;", encoding="utf-8")
    os.utime(file_path, ns=(file_path.stat().st_atime_ns, file_path.stat().st_mtime_ns + 1))
    current = fingerprint_project(tmp_path)

    assert fingerprints_differ(previous, current)
    assert current.file_count == 1


def test_fingerprint_ignores_heavy_hidden_and_sensitive_paths(tmp_path: Path) -> None:
    ignored_paths = [
        tmp_path / ".git" / "index",
        tmp_path / "node_modules" / "package" / "index.js",
        tmp_path / "dist" / "index.html",
        tmp_path / "build" / "bundle.js",
        tmp_path / ".serverpilot" / "state.json",
        tmp_path / ".hidden.txt",
        tmp_path / ".env",
        tmp_path / "credentials.json",
        tmp_path / "private.key",
    ]
    for path in ignored_paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("first", encoding="utf-8")
    (tmp_path / "index.html").write_text("stable", encoding="utf-8")
    previous = fingerprint_project(tmp_path)

    for path in ignored_paths:
        path.write_text("second", encoding="utf-8")
    current = fingerprint_project(tmp_path)

    assert current.file_count == 1
    assert not fingerprints_differ(previous, current)


def test_fingerprint_does_not_follow_symbolic_links(tmp_path: Path) -> None:
    external = tmp_path.parent / f"{tmp_path.name}-external"
    external.mkdir()
    (external / "secret.txt").write_text("outside", encoding="utf-8")
    (tmp_path / "linked").symlink_to(external, target_is_directory=True)
    (tmp_path / "linked-file.txt").symlink_to(external / "secret.txt")

    result = fingerprint_project(tmp_path)

    assert result.file_count == 0


def test_fingerprint_respects_file_and_byte_limits(tmp_path: Path) -> None:
    for index in range(4):
        (tmp_path / f"file-{index}.txt").write_bytes(b"abcdefghij")

    result = fingerprint_project(tmp_path, max_files=2, max_bytes=7)

    assert result.file_count == 2
    assert result.byte_count == 7
    assert result.truncated


def test_fingerprint_is_deterministic_for_unchanged_files(tmp_path: Path) -> None:
    (tmp_path / "b.txt").write_text("b", encoding="utf-8")
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")

    first = fingerprint_project(tmp_path)
    second = fingerprint_project(tmp_path)

    assert first == second
    assert not fingerprints_differ(first, second)


def test_fingerprint_validates_root_and_limits(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="introuvable"):
        fingerprint_project(tmp_path / "missing")
    with pytest.raises(ValueError, match="max_files"):
        fingerprint_project(tmp_path, max_files=0)
    with pytest.raises(ValueError, match="max_bytes"):
        fingerprint_project(tmp_path, max_bytes=-1)


def test_fingerprint_comparison_rejects_different_projects(tmp_path: Path) -> None:
    first_root = tmp_path / "first"
    second_root = tmp_path / "second"
    first_root.mkdir()
    second_root.mkdir()

    with pytest.raises(ValueError, match="même projet"):
        fingerprints_differ(
            fingerprint_project(first_root),
            fingerprint_project(second_root),
        )


def test_fingerprint_can_be_cancelled(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("content", encoding="utf-8")

    with pytest.raises(InterruptedError, match="interrompue"):
        fingerprint_project(tmp_path, cancel_requested=lambda: True)
