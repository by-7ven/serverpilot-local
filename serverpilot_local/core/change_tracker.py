"""Bounded, on-demand fingerprints for relevant project files."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


DEFAULT_MAX_FILES = 2_000
DEFAULT_MAX_BYTES = 8 * 1024 * 1024
EXCLUDED_DIRECTORIES = frozenset(
    {
        ".git",
        ".next",
        ".serverpilot",
        ".tox",
        ".venv",
        "build",
        "coverage",
        "dist",
        "node_modules",
        "out",
        "target",
        "vendor",
        "venv",
    }
)
SENSITIVE_FILENAMES = frozenset(
    {
        "credentials",
        "credentials.json",
        "credentials.yaml",
        "credentials.yml",
        "id_dsa",
        "id_ed25519",
        "id_ecdsa",
        "id_rsa",
        "secrets",
        "secrets.json",
        "secrets.yaml",
        "secrets.yml",
    }
)
SENSITIVE_SUFFIXES = frozenset(
    {".cer", ".crt", ".der", ".jks", ".key", ".keystore", ".p12", ".pem", ".pfx"}
)


@dataclass(frozen=True)
class ProjectFingerprint:
    """Result of one explicit and bounded project scan."""

    root: Path
    digest: str
    file_count: int
    byte_count: int
    truncated: bool


def fingerprint_project(
    root: Path | str,
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_bytes: int = DEFAULT_MAX_BYTES,
    cancel_requested: Callable[[], bool] | None = None,
) -> ProjectFingerprint:
    """Compute a deterministic fingerprint without starting a file watcher."""
    project_root = Path(root).expanduser().resolve()
    if not project_root.is_dir():
        raise ValueError("Le dossier du projet est introuvable.")
    if max_files < 1:
        raise ValueError("max_files doit être supérieur ou égal à 1.")
    if max_bytes < 0:
        raise ValueError("max_bytes doit être supérieur ou égal à 0.")

    digest = hashlib.sha256()
    file_count = 0
    byte_count = 0
    truncated = False
    limit_reached = False

    for current_root, directory_names, file_names in os.walk(
        project_root, topdown=True, followlinks=False
    ):
        if cancel_requested is not None and cancel_requested():
            raise InterruptedError("Analyse interrompue.")
        current_path = Path(current_root)
        directory_names[:] = sorted(
            name
            for name in directory_names
            if _is_relevant_directory(current_path / name, name)
        )

        for name in sorted(file_names):
            if cancel_requested is not None and cancel_requested():
                raise InterruptedError("Analyse interrompue.")
            path = current_path / name
            if not _is_relevant_file(path, name):
                continue
            if file_count >= max_files:
                truncated = True
                limit_reached = True
                break

            relative_path = path.relative_to(project_root).as_posix()
            try:
                stat_result = path.stat()
            except OSError:
                _update_field(digest, relative_path)
                _update_field(digest, "unreadable")
                file_count += 1
                continue

            _update_field(digest, relative_path)
            _update_field(digest, str(stat_result.st_size))
            _update_field(digest, str(stat_result.st_mtime_ns))
            file_count += 1

            remaining = max_bytes - byte_count
            bytes_to_read = min(max(remaining, 0), stat_result.st_size)
            if bytes_to_read < stat_result.st_size:
                truncated = True
            if bytes_to_read == 0:
                continue

            try:
                with path.open("rb") as source:
                    while bytes_to_read > 0:
                        if cancel_requested is not None and cancel_requested():
                            raise InterruptedError("Analyse interrompue.")
                        chunk = source.read(min(64 * 1024, bytes_to_read))
                        if not chunk:
                            break
                        digest.update(chunk)
                        consumed = len(chunk)
                        byte_count += consumed
                        bytes_to_read -= consumed
            except InterruptedError:
                raise
            except OSError:
                _update_field(digest, "unreadable-content")

        if limit_reached:
            break

    return ProjectFingerprint(
        root=project_root,
        digest=digest.hexdigest(),
        file_count=file_count,
        byte_count=byte_count,
        truncated=truncated,
    )


def fingerprints_differ(
    previous: ProjectFingerprint,
    current: ProjectFingerprint,
) -> bool:
    """Compare two explicit scans of the same project."""
    if previous.root != current.root:
        raise ValueError("Les empreintes ne concernent pas le même projet.")
    return previous.digest != current.digest


def _is_relevant_directory(path: Path, name: str) -> bool:
    lowered = name.casefold()
    return (
        not name.startswith(".")
        and lowered not in EXCLUDED_DIRECTORIES
        and not path.is_symlink()
    )


def _is_relevant_file(path: Path, name: str) -> bool:
    lowered = name.casefold()
    return (
        not name.startswith(".")
        and lowered not in SENSITIVE_FILENAMES
        and Path(lowered).suffix not in SENSITIVE_SUFFIXES
        and not path.is_symlink()
        and path.is_file()
    )


def _update_field(digest: "hashlib._Hash", value: str) -> None:
    encoded = value.encode("utf-8", "surrogateescape")
    digest.update(len(encoded).to_bytes(8, "big"))
    digest.update(encoded)
