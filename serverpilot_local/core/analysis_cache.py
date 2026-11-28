"""Persistent, bounded cache for project analyses."""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import shutil
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Callable

from .models import ProjectAnalysis, utc_now


CACHE_VERSION = 3
MAX_SIGNATURE_FILES = 5_000
EXCLUDED_DIRECTORIES = frozenset(
    {
        ".git",
        ".serverpilot",
        ".tox",
        ".venv",
        "coverage",
        "node_modules",
        "target",
        "vendor",
        "venv",
    }
)
DECISION_FILENAMES = frozenset(
    {
        "angular.json",
        "astro.config.js",
        "astro.config.mjs",
        "astro.config.ts",
        "bun.lockb",
        "index.html",
        "next.config.js",
        "next.config.mjs",
        "next.config.ts",
        "package-lock.json",
        "package.json",
        "pnpm-lock.yaml",
        "pyproject.toml",
        "requirements.txt",
        "vite.config.js",
        "vite.config.mjs",
        "vite.config.ts",
        "yarn.lock",
    }
)


def project_analysis_signature(
    path: str | Path,
    *,
    cancel_requested: Callable[[], bool] | None = None,
    max_files: int = MAX_SIGNATURE_FILES,
) -> str:
    """Hash project metadata plus small files that decide how it is launched."""
    signature, _truncated = _project_analysis_signature(
        path,
        cancel_requested=cancel_requested,
        max_files=max_files,
    )
    return signature


def _project_analysis_signature(
    path: str | Path,
    *,
    cancel_requested: Callable[[], bool] | None = None,
    max_files: int = MAX_SIGNATURE_FILES,
) -> tuple[str, bool]:
    root = Path(path).expanduser().resolve()
    if not root.is_dir():
        raise ValueError("Le dossier du projet est introuvable.")
    digest = hashlib.sha256()
    seen = 0
    truncated = False
    walk_failed = False

    def update(value: str) -> None:
        encoded = value.encode("utf-8", "surrogateescape")
        digest.update(len(encoded).to_bytes(4, "big"))
        digest.update(encoded)

    update(str(root))

    def walk_error(_error: OSError) -> None:
        nonlocal walk_failed
        walk_failed = True

    for current_root, directory_names, file_names in os.walk(
        root,
        topdown=True,
        followlinks=False,
        onerror=walk_error,
    ):
        if cancel_requested is not None and cancel_requested():
            raise InterruptedError("Analyse interrompue.")
        current = Path(current_root)
        directory_names[:] = sorted(
            name
            for name in directory_names
            if name not in EXCLUDED_DIRECTORIES
            # Dossiers cachés (.cache, .models, .claude…) : jamais utiles pour
            # décider du lancement, et parfois énormes (copies, modèles).
            and not name.startswith(".")
            and not (current / name).is_symlink()
        )
        for name in sorted(file_names):
            if seen >= max_files:
                truncated = True
                break
            if cancel_requested is not None and cancel_requested():
                raise InterruptedError("Analyse interrompue.")
            candidate = current / name
            if candidate.is_symlink() or name.startswith(".env"):
                continue
            try:
                metadata = candidate.stat()
            except OSError:
                continue
            update(candidate.relative_to(root).as_posix())
            update(str(metadata.st_size))
            update(str(metadata.st_mtime_ns))
            if name in DECISION_FILENAMES and metadata.st_size <= 1024 * 1024:
                try:
                    digest.update(candidate.read_bytes())
                except OSError:
                    truncated = True
            seen += 1
        if truncated:
            break

    for directory in ("node_modules", "dist", "build", "out", ".next"):
        candidate = root / directory
        try:
            metadata = candidate.stat()
        except OSError:
            update(f"{directory}:missing")
        else:
            update(f"{directory}:{metadata.st_mtime_ns}")
    for executable in ("bun", "npm", "pnpm", "yarn"):
        update(f"executable:{executable}:{shutil.which(executable) or 'missing'}")
    truncated = truncated or walk_failed
    update(f"truncated:{int(truncated)}")
    return digest.hexdigest(), truncated


class ProjectAnalysisCache:
    """Thread-safe JSON cache shared by background analysis workers."""

    def __init__(
        self,
        path: Path,
        *,
        max_entries: int = 250,
        max_signature_files: int = MAX_SIGNATURE_FILES,
    ):
        self.path = Path(path)
        self.max_entries = max(1, int(max_entries))
        self.max_signature_files = max(1, int(max_signature_files))
        self._lock = threading.RLock()
        self._loaded = False
        self._entries: dict[str, dict[str, object]] = {}

    def analyze(
        self,
        project_path: str | Path,
        *,
        force_build: bool = False,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> ProjectAnalysis:
        started = time.perf_counter()
        canonical = str(Path(project_path).expanduser().resolve())
        signature, truncated = _project_analysis_signature(
            canonical,
            cancel_requested=cancel_requested,
            max_files=self.max_signature_files,
        )
        if not force_build and not truncated:
            cached = self._get(canonical, signature)
            if cached is not None:
                duration_ms = max(1, round((time.perf_counter() - started) * 1000))
                return replace(
                    cached,
                    analysis_duration_ms=duration_ms,
                    from_cache=True,
                    analyzed_at=utc_now(),
                )

        from . import project_analyzer

        parameters = inspect.signature(project_analyzer.analyze_project).parameters
        kwargs: dict[str, object] = {}
        if "force_build" in parameters:
            kwargs["force_build"] = force_build
        if "cancel_requested" in parameters:
            kwargs["cancel_requested"] = cancel_requested
        analysis = project_analyzer.analyze_project(canonical, **kwargs)
        duration_ms = max(1, round((time.perf_counter() - started) * 1000))
        measured = replace(
            analysis,
            analysis_duration_ms=duration_ms,
            from_cache=False,
            analyzed_at=utc_now(),
        )
        if not force_build and not truncated:
            self._put(canonical, signature, measured)
        return measured

    def invalidate(self, project_path: str | Path) -> None:
        canonical = str(Path(project_path).expanduser().resolve())
        with self._lock:
            self._load()
            if self._entries.pop(canonical, None) is not None:
                self._save()

    def clear(self) -> None:
        with self._lock:
            self._entries = {}
            self._loaded = True
            self._save()

    def _get(self, canonical: str, signature: str) -> ProjectAnalysis | None:
        with self._lock:
            self._load()
            entry = self._entries.get(canonical)
            if (
                not isinstance(entry, dict)
                or entry.get("signature") != signature
                or not isinstance(entry.get("analysis"), dict)
            ):
                return None
            try:
                return ProjectAnalysis.from_cache_dict(entry["analysis"])
            except (TypeError, ValueError, OSError):
                self._entries.pop(canonical, None)
                return None

    def _put(
        self,
        canonical: str,
        signature: str,
        analysis: ProjectAnalysis,
    ) -> None:
        with self._lock:
            self._load()
            self._entries[canonical] = {
                "signature": signature,
                "savedAt": utc_now(),
                "analysis": analysis.to_cache_dict(),
            }
            if len(self._entries) > self.max_entries:
                ordered = sorted(
                    self._entries.items(),
                    key=lambda item: str(item[1].get("savedAt") or ""),
                )
                for key, _entry in ordered[: len(self._entries) - self.max_entries]:
                    self._entries.pop(key, None)
            self._save()

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(payload, dict) or payload.get("version") != CACHE_VERSION:
            return
        entries = payload.get("entries")
        if isinstance(entries, dict):
            self._entries = {
                str(key): value
                for key, value in entries.items()
                if isinstance(value, dict)
            }

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(f"{self.path.suffix}.tmp")
        payload = {
            "version": CACHE_VERSION,
            "entries": self._entries,
        }
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temporary, self.path)
