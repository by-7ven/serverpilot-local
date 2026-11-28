"""Durable, backwards-compatible local application storage."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
from typing import Any, Iterable
from uuid import NAMESPACE_URL, UUID, uuid5

from .models import (
    BatchImportRejection,
    BatchImportResult,
    ImportCandidate,
    ImportStatus,
    LaunchProfile,
    ProjectTarget,
    RecoveryIssue,
    ServerRecord,
    WorkspaceRecord,
    utc_now,
)
from .networking import slugify_localhost_alias, unique_localhost_slug


LOGGER = logging.getLogger(__name__)


class AppStore:
    MAX_BUILD_HISTORY = 20
    MAX_BUILD_DETAILS = 24_000
    DEFAULT_LOG_RETENTION_DAYS = 30
    MIN_LOG_RETENTION_DAYS = 1
    MAX_LOG_RETENTION_DAYS = 3650

    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.history_path = self.data_dir / "servers.json"
        self.settings_path = self.data_dir / "settings.json"
        self.active_path = self.data_dir / "active_servers.json"
        self.recovery_path = self.data_dir / "recovery_issues.json"
        self.workspaces_path = self.data_dir / "workspaces.json"
        self._lock = threading.RLock()
        try:
            self._migrate_history()
        except OSError:
            # The normalized view remains available even when migration cannot be persisted.
            pass
        if not self.workspaces_path.exists():
            try:
                self._atomic_write(self.workspaces_path, [])
            except OSError:
                # A read-only data directory must not prevent the application from starting.
                pass

    @property
    def history(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(entry) for entry in self._load_history()]

    @property
    def library(self) -> list[dict[str, Any]]:
        return self.history

    @property
    def projects(self) -> list[dict[str, Any]]:
        return self.history

    def list_projects(self) -> list[dict[str, Any]]:
        return self.history

    @property
    def settings(self) -> dict[str, Any]:
        with self._lock:
            data = self._read_json(self.settings_path, {})
            return data if isinstance(data, dict) else {}

    def save_settings(self, settings: dict[str, Any]) -> None:
        with self._lock:
            self._atomic_write(self.settings_path, settings)

    @property
    def log_retention_days(self) -> int:
        raw_value = self.settings.get(
            "log_retention_days",
            self.DEFAULT_LOG_RETENTION_DAYS,
        )
        try:
            selected = int(raw_value)
        except (TypeError, ValueError):
            return self.DEFAULT_LOG_RETENTION_DAYS
        if not self.MIN_LOG_RETENTION_DAYS <= selected <= self.MAX_LOG_RETENTION_DAYS:
            return self.DEFAULT_LOG_RETENTION_DAYS
        return selected

    def save_log_retention_days(self, days: int) -> int:
        try:
            selected = int(days)
        except (TypeError, ValueError) as exc:
            raise ValueError("La durée de conservation doit être un nombre de jours.") from exc
        if not self.MIN_LOG_RETENTION_DAYS <= selected <= self.MAX_LOG_RETENTION_DAYS:
            raise ValueError(
                "La durée de conservation doit être comprise entre "
                f"{self.MIN_LOG_RETENTION_DAYS} et {self.MAX_LOG_RETENTION_DAYS} jours."
            )
        with self._lock:
            settings = self.settings
            settings["log_retention_days"] = selected
            self._atomic_write(self.settings_path, settings)
        return selected

    def list_workspaces(self) -> list[WorkspaceRecord]:
        with self._lock:
            data = self._read_json(self.workspaces_path, [])
        if not isinstance(data, list):
            return []
        records: list[WorkspaceRecord] = []
        seen_ids: set[str] = set()
        for item in data:
            if not isinstance(item, dict):
                continue
            try:
                record = self._normalise_workspace(WorkspaceRecord.from_dict(item))
            except (TypeError, ValueError):
                continue
            if record.id in seen_ids:
                continue
            seen_ids.add(record.id)
            records.append(record)
        return records

    def save_workspace(
        self, workspace: WorkspaceRecord | dict[str, Any]
    ) -> WorkspaceRecord:
        candidate = (
            workspace
            if isinstance(workspace, WorkspaceRecord)
            else WorkspaceRecord.from_dict(workspace)
        )
        with self._lock:
            existing = self.list_workspaces()
            previous = next((item for item in existing if item.id == candidate.id), None)
            raw_records = self._read_json(self.workspaces_path, [])
            if not isinstance(raw_records, list):
                raw_records = []
            now = utc_now()
            saved = self._normalise_workspace(
                WorkspaceRecord(
                    id=candidate.id,
                    name=candidate.name,
                    project_paths=candidate.project_paths,
                    created_at=(
                        previous.created_at if previous is not None else candidate.created_at or now
                    ),
                    updated_at=now,
                )
            )
            payload: list[Any] = []
            replaced = False
            for item in raw_records:
                item_id = str(item.get("id", "")).strip() if isinstance(item, dict) else ""
                if item_id == saved.id:
                    if not replaced:
                        payload.append(saved.to_dict())
                        replaced = True
                    continue
                payload.append(item)
            if not replaced:
                payload.append(saved.to_dict())
            self._atomic_write(self.workspaces_path, payload)
            return saved

    def delete_workspace(self, workspace_id: str) -> bool:
        selected_id = str(workspace_id).strip()
        with self._lock:
            raw_records = self._read_json(self.workspaces_path, [])
            if not isinstance(raw_records, list):
                return False
            kept = [
                item
                for item in raw_records
                if not (
                    isinstance(item, dict)
                    and str(item.get("id", "")).strip() == selected_id
                )
            ]
            if len(kept) == len(raw_records):
                return False
            self._atomic_write(self.workspaces_path, kept)
            return True

    def add_project(
        self,
        project_path: str | Path,
        metadata: dict[str, Any] | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        """Add a readable directory to the library without launching it."""
        requested = Path(project_path).expanduser()
        if not requested.exists():
            raise FileNotFoundError(f"Le dossier du projet est introuvable : {requested}")
        if not requested.is_dir():
            raise NotADirectoryError(f"Le projet n'est pas un dossier : {requested}")
        if not os.access(requested, os.R_OK | os.X_OK):
            raise PermissionError(f"Le dossier du projet est illisible : {requested}")

        canonical_path = self._canonical_path(requested)
        supplied = dict(metadata or {})
        supplied.update(fields)
        with self._lock:
            entries = self._load_history()
            current = self._find_entry(entries, canonical_path)
            if current is None:
                updated: dict[str, Any] = {
                    "projectName": requested.name or Path(canonical_path).name,
                    "projectPath": canonical_path,
                    "favorite": False,
                    "addedAt": utc_now(),
                    "launchCount": 0,
                }
                entries.append(updated)
            else:
                updated = dict(current)
                updated.setdefault("addedAt", utc_now())
                updated.setdefault("launchCount", 0)
                updated.setdefault("favorite", False)

            updated.update(supplied)
            updated["projectPath"] = canonical_path
            updated["favorite"] = self._as_bool(updated.get("favorite"))
            self._replace_entry(entries, canonical_path, updated)
            ordered = self._normalise_history(entries)
            self._atomic_write(self.history_path, ordered)
            persisted = self._find_entry(ordered, canonical_path)
            return dict(persisted or updated)

    def add_projects(
        self,
        candidates: Iterable[ImportCandidate],
    ) -> BatchImportResult:
        """Persist a reviewed import batch with one atomic library write."""
        added: list[Path] = []
        updated: list[Path] = []
        unchanged: list[Path] = []
        rejected: list[BatchImportRejection] = []
        seen: set[str] = set()

        with self._lock:
            if self.history_path.is_file():
                try:
                    raw_entries = json.loads(
                        self.history_path.read_text(encoding="utf-8")
                    )
                except (OSError, json.JSONDecodeError) as exc:
                    raise ValueError(
                        "La bibliothèque de projets est illisible. "
                        "L'import a été annulé sans modifier le fichier."
                    ) from exc
                if not isinstance(raw_entries, list):
                    raise ValueError(
                        "La bibliothèque de projets a un format invalide. "
                        "L'import a été annulé sans modifier le fichier."
                    )
                entries = self._normalise_history(raw_entries)
            else:
                entries = []
            for candidate in candidates:
                requested = Path(candidate.requested_path)
                canonical = self._canonical_path(requested)
                reviewed = (
                    str(Path(candidate.canonical_path).expanduser())
                    if candidate.canonical_path is not None
                    else canonical
                )
                if reviewed != canonical:
                    rejected.append(
                        BatchImportRejection(
                            requested,
                            "Le dossier a changé depuis son analyse. "
                            "Relancez l'import pour le vérifier.",
                        )
                    )
                    continue
                if not canonical or canonical in seen:
                    rejected.append(
                        BatchImportRejection(
                            requested,
                            "Ce dossier est dupliqué dans le lot.",
                        )
                    )
                    continue
                seen.add(canonical)

                current = self._find_entry(entries, canonical)
                if current is not None or candidate.status == ImportStatus.EXISTING:
                    unchanged.append(Path(canonical))
                    continue
                if candidate.status in {
                    ImportStatus.INVALID,
                    ImportStatus.DUPLICATE,
                    ImportStatus.CONTAINER,
                }:
                    message = (
                        candidate.issues[0].message
                        if candidate.issues
                        else "Ce dossier ne peut pas être ajouté."
                    )
                    rejected.append(BatchImportRejection(requested, message))
                    continue

                path = Path(canonical)
                if not path.exists():
                    rejected.append(
                        BatchImportRejection(
                            requested,
                            f"Le dossier est introuvable : {requested}",
                        )
                    )
                    continue
                if not path.is_dir():
                    rejected.append(
                        BatchImportRejection(
                            requested,
                            f"L'entrée n'est pas un dossier : {requested}",
                        )
                    )
                    continue
                if not os.access(path, os.R_OK | os.X_OK):
                    rejected.append(
                        BatchImportRejection(
                            requested,
                            f"Le dossier est illisible : {requested}",
                        )
                    )
                    continue

                analysis = candidate.analysis
                entry: dict[str, Any] = {
                    "projectName": path.name,
                    "projectPath": canonical,
                    "favorite": False,
                    "addedAt": utc_now(),
                    "launchCount": 0,
                    "importStatus": candidate.status.value,
                }
                if analysis is not None:
                    entry["projectType"] = analysis.framework
                    entry["analysis"] = {
                        "framework": analysis.framework,
                        "state": analysis.state.value,
                        "diagnostic": analysis.diagnostic,
                        "reasonCode": analysis.reason_code,
                        "evidence": list(analysis.evidence),
                        "issues": [
                            issue.to_dict(include_command=False)
                            for issue in analysis.issues
                        ],
                    }
                entries.append(entry)
                added.append(path)

            if added or updated:
                self._atomic_write(
                    self.history_path,
                    self._normalise_history(entries),
                )

        return BatchImportResult(
            added=tuple(added),
            updated=tuple(updated),
            unchanged=tuple(unchanged),
            rejected=tuple(rejected),
        )

    def relocate_project(
        self,
        old_path: str | Path,
        new_path: str | Path,
    ) -> dict[str, Any]:
        requested = Path(new_path).expanduser()
        if not requested.is_dir():
            raise NotADirectoryError(f"Le projet n'est pas un dossier : {requested}")
        old_canonical = self._canonical_path(old_path)
        new_canonical = self._canonical_path(requested)
        with self._lock:
            entries = self._load_history()
            current = self._find_entry(entries, old_canonical)
            if current is None:
                raise KeyError(f"Projet absent de la bibliothèque : {old_path}")
            destination = self._find_entry(entries, new_canonical)
            updated = dict(destination or {})
            updated.update(current)
            updated["projectPath"] = new_canonical
            updated["projectName"] = requested.name or Path(new_canonical).name
            kept = [
                entry
                for entry in entries
                if self._entry_canonical_path(entry)
                not in {old_canonical, new_canonical}
            ]
            kept.append(updated)
            ordered = self._normalise_history(kept)
            self._atomic_write(self.history_path, ordered)
            try:
                self._relocate_workspace_paths(old_canonical, new_canonical)
            except OSError as exc:
                LOGGER.warning("Espaces non mis a jour apres deplacement : %s", exc)
            persisted = self._find_entry(ordered, new_canonical)
            return dict(persisted or updated)

    def record_launch(self, server: ServerRecord) -> None:
        canonical_path = self._canonical_path(server.project_path)
        with self._lock:
            entries = self._load_history()
            current = self._find_entry(entries, canonical_path)
            updated = dict(current or {})
            now = server.started_at or utc_now()
            launch_count = self._as_int(
                updated.get("launchCount") or updated.get("launch_count")
            ) + 1
            updated.update(
                {
                    "projectName": server.project_name,
                    "projectPath": canonical_path,
                    "lastPort": server.port,
                    "lastUrl": server.url,
                    "serverType": server.server_type,
                    "projectType": server.project_type,
                    "spaFallback": server.spa_fallback,
                    "servePath": self._canonical_path(server.serve_path),
                    "lastStartedAt": now,
                    "launchCount": launch_count,
                }
            )
            profile = server.launch_profile()
            if profile is not None:
                updated["launchProfile"] = profile.to_dict()
            else:
                updated.pop("launchProfile", None)
            updated.setdefault("addedAt", now)
            updated["favorite"] = self._as_bool(updated.get("favorite"))
            self._replace_entry(entries, canonical_path, updated)
            self._atomic_write(self.history_path, self._normalise_history(entries))

    def load_launch_profile(self, project_path: str | Path) -> LaunchProfile | None:
        """Return only a previously successful dynamic launch profile."""
        canonical_path = self._canonical_path(project_path)
        with self._lock:
            entry = self._find_entry(self._load_history(), canonical_path)
        if entry is None or not isinstance(entry.get("launchProfile"), dict):
            return None
        try:
            profile = LaunchProfile.from_dict(entry["launchProfile"])
        except (TypeError, ValueError):
            return None
        if self._canonical_path(profile.project_path) != canonical_path:
            return None
        return profile

    def set_favorite(self, project_path: str | Path, favorite: bool) -> bool:
        canonical_path = self._canonical_path(project_path)
        with self._lock:
            entries = self._load_history()
            current = self._find_entry(entries, canonical_path)
            if current is None:
                return False
            current["favorite"] = bool(favorite)
            self._atomic_write(self.history_path, self._sort_history(entries))
            return True

    def set_project_favorite(self, project_path: str | Path, favorite: bool) -> bool:
        return self.set_favorite(project_path, favorite)

    def update_project_details(
        self,
        project_path: str | Path,
        *,
        display_name: str,
        tags: list[str],
    ) -> dict[str, Any]:
        canonical_path = self._canonical_path(project_path)
        normalized_name = " ".join(str(display_name).split()).strip()[:80]
        normalized_tags = self._normalise_tags(tags)
        with self._lock:
            entries = self._load_history()
            current = self._find_entry(entries, canonical_path)
            if current is None:
                raise KeyError(f"Projet absent de la bibliothèque : {project_path}")
            if normalized_name:
                current["displayName"] = normalized_name
            else:
                current.pop("displayName", None)
            current["tags"] = normalized_tags
            self._atomic_write(self.history_path, self._sort_history(entries))
            return dict(current)

    def record_build(
        self,
        project_path: str | Path,
        *,
        succeeded: bool,
        duration_seconds: float,
        summary: str,
        details: str,
        command: str = "",
    ) -> dict[str, Any]:
        canonical_path = self._canonical_path(project_path)
        record = {
            "finishedAt": utc_now(),
            "succeeded": bool(succeeded),
            "durationSeconds": max(0.0, round(float(duration_seconds or 0.0), 3)),
            "summary": " ".join(str(summary).split())[:600],
            "details": str(details or "")[-self.MAX_BUILD_DETAILS :],
            "command": str(command or "")[:500],
        }
        with self._lock:
            entries = self._load_history()
            current = self._find_entry(entries, canonical_path)
            if current is None:
                raise KeyError(f"Projet absent de la bibliothèque : {project_path}")
            history = self._normalise_build_history(current.get("buildHistory"))
            current["buildHistory"] = [record, *history][: self.MAX_BUILD_HISTORY]
            current["lastBuildAt"] = record["finishedAt"]
            current["lastBuildSucceeded"] = record["succeeded"]
            self._atomic_write(self.history_path, self._sort_history(entries))
        return dict(record)

    def cleanup_build_staging(
        self,
        max_age_seconds: float = 24 * 60 * 60,
        *,
        now: float | None = None,
        protected_paths: list[str | Path] | tuple[str | Path, ...] = (),
    ) -> list[Path]:
        root = self.data_dir / "build-staging"
        if not root.is_dir() or root.is_symlink():
            return []
        threshold = (time.time() if now is None else float(now)) - max(
            60.0, float(max_age_seconds)
        )
        protected: set[Path] = set()
        for path in protected_paths:
            try:
                protected.add(Path(path).expanduser().resolve())
            except (OSError, ValueError) as exc:
                LOGGER.warning("Chemin protégé ignoré pour %s : %s", path, exc)
                continue
        removed: list[Path] = []
        for candidate in root.iterdir():
            if not candidate.name.startswith("build-") or candidate.is_symlink():
                continue
            try:
                resolved = candidate.resolve()
                if (
                    not candidate.is_dir()
                    or candidate.stat().st_mtime >= threshold
                    or resolved in protected
                ):
                    continue
                resolved.relative_to(root.resolve())
                shutil.rmtree(candidate)
                removed.append(candidate)
            except (OSError, ValueError) as exc:
                LOGGER.warning("Nettoyage ignoré pour %s : %s", candidate, exc)
                continue
        return removed

    def cleanup_serverpilot_logs(
        self,
        retention_days: int | None = None,
        *,
        now: float | None = None,
        active_records: Iterable[ServerRecord] | None = None,
        protected_paths: Iterable[str | Path] = (),
    ) -> list[Path]:
        """Remove only old, inactive regular files from known project log folders."""
        selected_days = (
            self.log_retention_days
            if retention_days is None
            else self._validate_log_retention_days(retention_days)
        )
        threshold = (time.time() if now is None else float(now)) - (
            selected_days * 24 * 60 * 60
        )
        active = list(self.load_active() if active_records is None else active_records)
        protected = self._protected_log_paths(active, protected_paths)
        removed: list[Path] = []
        visited_roots: set[Path] = set()

        for entry in self.history:
            raw_project_path = str(entry.get("projectPath") or "").strip()
            if not raw_project_path:
                continue
            try:
                stored_project = Path(raw_project_path).expanduser()
                config_root = stored_project / ".serverpilot"
                logs_root = config_root / "logs"
                if (
                    stored_project.is_symlink()
                    or config_root.is_symlink()
                    or logs_root.is_symlink()
                    or not logs_root.is_dir()
                ):
                    continue
                project_root = stored_project.resolve()
                resolved_root = logs_root.resolve()
                resolved_root.relative_to(project_root)
                if resolved_root in visited_roots:
                    continue
                visited_roots.add(resolved_root)
            except (OSError, ValueError):
                continue

            try:
                candidates = list(logs_root.iterdir())
            except OSError as exc:
                LOGGER.warning("Journaux illisibles dans %s : %s", logs_root, exc)
                continue
            for candidate in candidates:
                if (
                    candidate.is_symlink()
                    or not self._is_serverpilot_log_name(candidate.name)
                ):
                    continue
                try:
                    if (
                        not candidate.is_file()
                        or candidate.parent.resolve() != resolved_root
                        or candidate.resolve() in protected
                        or candidate.stat().st_mtime >= threshold
                    ):
                        continue
                    candidate.unlink()
                    removed.append(candidate)
                except (OSError, ValueError) as exc:
                    LOGGER.warning("Nettoyage ignoré pour %s : %s", candidate, exc)
                    continue
        return removed

    def cleanup_old_logs(
        self,
        retention_days: int | None = None,
        *,
        now: float | None = None,
        active_records: Iterable[ServerRecord] | None = None,
        protected_paths: Iterable[str | Path] = (),
    ) -> list[Path]:
        """Compatibility alias for scheduled maintenance callers."""
        return self.cleanup_serverpilot_logs(
            retention_days,
            now=now,
            active_records=active_records,
            protected_paths=protected_paths,
        )

    def _validate_log_retention_days(self, days: int) -> int:
        try:
            selected = int(days)
        except (TypeError, ValueError) as exc:
            raise ValueError("La durée de conservation doit être un nombre de jours.") from exc
        if not self.MIN_LOG_RETENTION_DAYS <= selected <= self.MAX_LOG_RETENTION_DAYS:
            raise ValueError(
                "La durée de conservation doit être comprise entre "
                f"{self.MIN_LOG_RETENTION_DAYS} et {self.MAX_LOG_RETENTION_DAYS} jours."
            )
        return selected

    @staticmethod
    def _is_serverpilot_log_name(name: str) -> bool:
        return bool(name) and (name.endswith(".log") or name.endswith(".log.1"))

    @staticmethod
    def _protected_log_paths(
        active_records: Iterable[ServerRecord],
        extra_paths: Iterable[str | Path],
    ) -> set[Path]:
        protected: set[Path] = set()
        candidates: list[str | Path] = list(extra_paths)
        for record in active_records:
            if record.log_path:
                log_path = Path(record.log_path).expanduser()
                candidates.extend((log_path, log_path.with_suffix(log_path.suffix + ".1")))
        for path in candidates:
            try:
                protected.add(Path(path).expanduser().resolve())
            except (OSError, ValueError):
                continue
        return protected

    def toggle_favorite(self, project_path: str | Path) -> bool:
        canonical_path = self._canonical_path(project_path)
        with self._lock:
            entries = self._load_history()
            current = self._find_entry(entries, canonical_path)
            if current is None:
                raise KeyError(f"Projet absent de la bibliothèque : {project_path}")
            favorite = not self._as_bool(current.get("favorite"))
            current["favorite"] = favorite
            self._atomic_write(self.history_path, self._sort_history(entries))
            return favorite

    def remove_project(self, project_path: str | Path) -> bool:
        canonical_path = self._canonical_path(project_path)
        with self._lock:
            entries = self._load_history()
            kept = [
                entry
                for entry in entries
                if self._entry_canonical_path(entry) != canonical_path
            ]
            if len(kept) == len(entries):
                return False
            self._atomic_write(self.history_path, self._sort_history(kept))
            return True

    def remove_history(self, project_path: str | Path) -> bool:
        return self.remove_project(project_path)

    def remove_history_entry(self, project_path: str | Path) -> bool:
        return self.remove_project(project_path)

    def load_active(self) -> list[ServerRecord]:
        records, _ = self.load_active_with_diagnostics()
        return records

    def load_active_with_diagnostics(
        self,
    ) -> tuple[list[ServerRecord], list[RecoveryIssue]]:
        """Load the active registry and preserve evidence when it needs repair."""
        if not self.active_path.is_file():
            return [], []
        detected_at = utc_now()
        with self._lock:
            try:
                data = json.loads(self.active_path.read_text(encoding="utf-8"))
            except OSError as exc:
                return [], [
                    RecoveryIssue(
                        id="active-registry-unreadable",
                        code="registry_unreadable",
                        severity="error",
                        title="État des serveurs illisible",
                        message=(
                            "ServerPilot n'a pas pu lire son registre de serveurs actifs. "
                            f"Le fichier a été laissé intact : {exc}"
                        ),
                        action="reveal_data",
                        action_label="Ouvrir les données",
                        detected_at=detected_at,
                    )
                ]
            except json.JSONDecodeError:
                return [], [self._repair_invalid_active_registry(detected_at)]
        if not isinstance(data, list):
            return [], [self._repair_invalid_active_registry(detected_at)]
        records: list[ServerRecord] = []
        rejected = 0
        seen_ids: set[str] = set()
        seen_pids: set[int] = set()
        seen_tokens: set[str] = set()
        seen_ports: set[int] = set()
        for item in data:
            if not isinstance(item, dict):
                rejected += 1
                continue
            try:
                record = ServerRecord.from_dict(item)
            except (TypeError, ValueError):
                rejected += 1
                continue
            if (
                record.id
                and record.pid > 0
                and 1024 <= record.port <= 65535
                and record.token == f"serverpilot-{record.id}"
                and record.id not in seen_ids
                and record.pid not in seen_pids
                and record.token not in seen_tokens
                and record.port not in seen_ports
            ):
                records.append(record)
                seen_ids.add(record.id)
                seen_pids.add(record.pid)
                seen_tokens.add(record.token)
                seen_ports.add(record.port)
            else:
                rejected += 1
        issues: list[RecoveryIssue] = []
        if rejected:
            try:
                self._backup_active_registry(detected_at)
                self.save_active(records)
                repaired = True
            except OSError:
                repaired = False
            issues.append(
                RecoveryIssue(
                    id="active-registry-invalid-records",
                    code="registry_entries_removed",
                    severity="info" if repaired else "warning",
                    title="Registre actif nettoyé" if repaired else "Registre à vérifier",
                    message=(
                        f"{rejected} entrée{'s' if rejected != 1 else ''} invalide"
                        f"{'s ont' if rejected != 1 else ' a'} été retirée"
                        f"{'s' if rejected != 1 else ''}. Les serveurs valides sont conservés."
                        if repaired
                        else (
                            f"{rejected} entrée{'s' if rejected != 1 else ''} invalide"
                            f"{'s ont' if rejected != 1 else ' a'} été ignorée"
                            f"{'s' if rejected != 1 else ''}, mais le registre n'a pas pu être réécrit."
                        )
                    ),
                    action="dismiss" if repaired else "reveal_data",
                    action_label="Masquer" if repaired else "Ouvrir les données",
                    detected_at=detected_at,
                    resolved_automatically=repaired,
                )
            )
        return records, issues

    def load_recovery_issues(self) -> list[RecoveryIssue]:
        detected_at = utc_now()
        with self._lock:
            if not self.recovery_path.is_file():
                return []
            try:
                data = json.loads(self.recovery_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                try:
                    self._backup_recovery_registry(detected_at)
                except OSError:
                    pass
                return [
                    RecoveryIssue(
                        id="recovery-registry-repaired",
                        code="recovery_registry_repaired",
                        severity="warning",
                        title="Historique de santé endommagé",
                        message=(
                            "Le fichier des anciens incidents était illisible. "
                            "Une copie de sauvegarde a été conservée."
                        ),
                        action="reveal_data",
                        action_label="Ouvrir les données",
                        detected_at=detected_at,
                    )
                ]
        if not isinstance(data, list):
            try:
                self._backup_recovery_registry(detected_at)
            except OSError:
                pass
            return [
                RecoveryIssue(
                    id="recovery-registry-invalid",
                    code="recovery_registry_repaired",
                    severity="warning",
                    title="Historique de santé invalide",
                    message=(
                        "Le fichier des anciens incidents n'avait pas le format attendu. "
                        "Une copie de sauvegarde a été conservée."
                    ),
                    action="reveal_data",
                    action_label="Ouvrir les données",
                    detected_at=detected_at,
                )
            ]
        issues: list[RecoveryIssue] = []
        seen: set[str] = set()
        for item in data:
            if not isinstance(item, dict):
                continue
            try:
                issue = RecoveryIssue.from_dict(item)
            except (TypeError, ValueError):
                continue
            if not issue.id or issue.id in seen:
                continue
            seen.add(issue.id)
            issues.append(issue)
        return issues[:50]

    def save_recovery_issues(self, issues: list[RecoveryIssue]) -> None:
        ordered = sorted(
            issues,
            key=lambda issue: issue.detected_at,
            reverse=True,
        )[:50]
        with self._lock:
            self._atomic_write(
                self.recovery_path,
                [issue.to_dict() for issue in ordered],
            )

    def _backup_active_registry(self, detected_at: str) -> Path:
        suffix = detected_at.replace(":", "-").replace("+", "-")
        backup = self.active_path.with_name(
            f"{self.active_path.stem}.corrompu-{suffix}{self.active_path.suffix}"
        )
        shutil.copy2(self.active_path, backup)
        return backup

    def _backup_recovery_registry(self, detected_at: str) -> Path:
        suffix = detected_at.replace(":", "-").replace("+", "-")
        backup = self.recovery_path.with_name(
            f"{self.recovery_path.stem}.corrompu-{suffix}{self.recovery_path.suffix}"
        )
        shutil.copy2(self.recovery_path, backup)
        return backup

    def _repair_invalid_active_registry(self, detected_at: str) -> RecoveryIssue:
        try:
            self._backup_active_registry(detected_at)
            self._atomic_write(self.active_path, [])
        except OSError as exc:
            return RecoveryIssue(
                id="active-registry-corrupt",
                code="registry_corrupt",
                severity="error",
                title="Registre actif endommagé",
                message=(
                    "Le registre n'est pas un fichier JSON valide et n'a pas pu être "
                    f"réparé automatiquement : {exc}"
                ),
                action="reveal_data",
                action_label="Ouvrir les données",
                detected_at=detected_at,
            )
        return RecoveryIssue(
            id="active-registry-repaired",
            code="registry_repaired",
            severity="info",
            title="Registre actif réparé",
            message=(
                "Le registre endommagé a été sauvegardé, puis recréé. "
                "Aucun processus inconnu n'a été arrêté."
            ),
            action="reveal_data",
            action_label="Voir la sauvegarde",
            detected_at=detected_at,
            resolved_automatically=True,
        )

    def save_active(self, records: list[ServerRecord]) -> None:
        with self._lock:
            self._atomic_write(
                self.active_path, [record.to_dict() for record in records]
            )

    def prepare_project(self, target: ProjectTarget, server_id: str, port: int) -> Path:
        config_dir = target.project_path / ".serverpilot"
        logs_dir = config_dir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        config_path = config_dir / "config.json"
        existing = self._read_json(config_path, {})
        config = existing if isinstance(existing, dict) else {}
        created_at = str(config.get("createdAt") or utc_now())
        config.update(
            {
                "projectName": target.project_path.name,
                "projectPath": str(target.project_path),
                "servePath": str(target.serve_path),
                "lastPort": port,
                "serverType": "python-http-server",
                "projectType": target.project_type,
                "spaFallback": target.spa_fallback,
                "lastUrl": f"http://127.0.0.1:{port}",
                "createdAt": created_at,
                "updatedAt": utc_now(),
            }
        )
        with self._lock:
            self._atomic_write(config_path, config)
        markdown = (
            "# ServerPilot Project\n\n"
            f"## Project path\n{target.project_path}\n\n"
            f"## Served path\n{target.serve_path}\n\n"
            f"## Last server URL\nhttp://127.0.0.1:{port}\n\n"
            f"## Last used port\n{port}\n\n"
            "## Server type\nPython HTTP Server\n\n"
            f"## Project type\n{target.project_type}\n\n"
            f"## Detection\n{target.note}\n"
        )
        (config_dir / "serverpilot.md").write_text(markdown, encoding="utf-8")
        return logs_dir / f"{server_id}.log"

    def prepare_runtime_log(self, project_path: str | Path, server_id: str) -> Path:
        """Create only the log location; runtime metadata is committed after readiness."""
        project = Path(project_path).expanduser().resolve()
        logs_dir = project / ".serverpilot" / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        return logs_dir / f"{server_id}.log"

    def _migrate_history(self) -> None:
        with self._lock:
            if not self.history_path.is_file():
                return
            data = self._read_json(self.history_path, None)
            if not isinstance(data, list):
                return
            migrated = self._normalise_history(data)
            if migrated != data:
                self._atomic_write(self.history_path, migrated)

    def _load_history(self) -> list[dict[str, Any]]:
        data = self._read_json(self.history_path, [])
        if not isinstance(data, list):
            return []
        return self._normalise_history(data)

    def _normalise_history(self, data: list[Any]) -> list[dict[str, Any]]:
        entries_by_path: dict[str, dict[str, Any]] = {}
        pathless: list[dict[str, Any]] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            entry = dict(item)
            canonical_path = self._entry_canonical_path(entry)
            entry["favorite"] = self._as_bool(entry.get("favorite"))
            display_name = " ".join(str(entry.get("displayName") or "").split()).strip()[:80]
            if display_name:
                entry["displayName"] = display_name
            else:
                entry.pop("displayName", None)
            entry["tags"] = self._normalise_tags(entry.get("tags"))
            entry["buildHistory"] = self._normalise_build_history(
                entry.get("buildHistory")
            )
            if not canonical_path:
                pathless.append(entry)
                continue
            entry["projectPath"] = canonical_path
            existing = entries_by_path.get(canonical_path)
            entries_by_path[canonical_path] = (
                entry if existing is None else self._merge_entries(existing, entry)
            )
        projects = list(entries_by_path.values())
        self._enrich_project_identities(projects)
        return self._sort_history([*projects, *pathless])

    def _enrich_project_identities(self, entries: list[dict[str, Any]]) -> None:
        ordered = sorted(entries, key=self._entry_canonical_path)
        for entry in ordered:
            canonical_path = self._entry_canonical_path(entry)
            entry["projectId"] = self._normalise_project_id(
                entry.get("projectId") or entry.get("project_id"), canonical_path
            )

        occupied: set[str] = set()
        pending: list[dict[str, Any]] = []
        for entry in ordered:
            raw_alias = str(
                entry.get("localAlias") or entry.get("local_alias") or ""
            ).strip()
            normalized = slugify_localhost_alias(raw_alias) if raw_alias else ""
            if normalized and normalized.casefold() not in occupied:
                entry["localAlias"] = normalized
                occupied.add(normalized.casefold())
            else:
                pending.append(entry)

        for entry in pending:
            canonical_path = self._entry_canonical_path(entry)
            project_name = str(
                entry.get("displayName")
                or entry.get("projectName")
                or Path(canonical_path).name
                or "projet"
            )
            alias = unique_localhost_slug(
                project_name,
                identity=str(entry["projectId"]),
                occupied=occupied,
            )
            entry["localAlias"] = alias
            occupied.add(alias.casefold())

    @staticmethod
    def _normalise_project_id(value: Any, canonical_path: str) -> str:
        try:
            return str(UUID(str(value)))
        except (ValueError, TypeError, AttributeError):
            return str(uuid5(NAMESPACE_URL, f"serverpilot-local:{canonical_path}"))

    def _normalise_workspace(self, workspace: WorkspaceRecord) -> WorkspaceRecord:
        paths: list[str] = []
        seen: set[str] = set()
        for raw_path in workspace.project_paths:
            canonical_path = self._canonical_path(raw_path)
            if not canonical_path or canonical_path in seen:
                continue
            seen.add(canonical_path)
            paths.append(canonical_path)
        return WorkspaceRecord(
            id=workspace.id,
            name=workspace.name,
            project_paths=tuple(paths),
            created_at=workspace.created_at,
            updated_at=workspace.updated_at,
        )

    def _relocate_workspace_paths(self, old_path: str, new_path: str) -> None:
        raw_records = self._read_json(self.workspaces_path, [])
        if not isinstance(raw_records, list):
            return
        changed = False
        payload: list[Any] = []
        for item in raw_records:
            if not isinstance(item, dict):
                payload.append(item)
                continue
            paths = item.get("projectPaths", item.get("project_paths"))
            if not isinstance(paths, list) or old_path not in paths:
                payload.append(item)
                continue
            replaced = dict(item)
            replaced["projectPaths"] = [
                new_path if path == old_path else path for path in paths
            ]
            replaced.pop("project_paths", None)
            replaced["updatedAt"] = utc_now()
            payload.append(replaced)
            changed = True
        if changed:
            self._atomic_write(self.workspaces_path, payload)

    def _merge_entries(
        self, first: dict[str, Any], second: dict[str, Any]
    ) -> dict[str, Any]:
        first_activity = self._activity_timestamp(first)
        second_activity = self._activity_timestamp(second)
        older, newer = (
            (first, second)
            if second_activity >= first_activity
            else (second, first)
        )
        merged = dict(older)
        merged.update(
            {key: value for key, value in newer.items() if value not in (None, "")}
        )
        merged["launchCount"] = self._as_int(
            first.get("launchCount") or first.get("launch_count")
        ) + self._as_int(second.get("launchCount") or second.get("launch_count"))
        merged["favorite"] = self._as_bool(first.get("favorite")) or self._as_bool(
            second.get("favorite")
        )
        merged["tags"] = self._normalise_tags(
            [
                *self._normalise_tags(first.get("tags")),
                *self._normalise_tags(second.get("tags")),
            ]
        )
        histories = [
            *self._normalise_build_history(first.get("buildHistory")),
            *self._normalise_build_history(second.get("buildHistory")),
        ]
        histories.sort(
            key=lambda item: self._timestamp_value(item.get("finishedAt")),
            reverse=True,
        )
        merged["buildHistory"] = histories[: self.MAX_BUILD_HISTORY]
        started_values = [
            str(value)
            for value in (
                first.get("lastStartedAt") or first.get("last_started_at"),
                second.get("lastStartedAt") or second.get("last_started_at"),
            )
            if value
        ]
        if started_values:
            merged["lastStartedAt"] = max(
                started_values, key=self._timestamp_value
            )
        added_values = [
            str(value)
            for value in (
                first.get("addedAt") or first.get("added_at"),
                second.get("addedAt") or second.get("added_at"),
            )
            if value
        ]
        if added_values:
            merged["addedAt"] = min(added_values, key=self._timestamp_value)
        return merged

    def _sort_history(
        self, entries: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        return sorted(
            entries,
            key=lambda entry: (
                0 if self._as_bool(entry.get("favorite")) else 1,
                -self._activity_timestamp(entry),
                str(entry.get("displayName") or entry.get("projectName") or "").casefold(),
                self._entry_canonical_path(entry),
            ),
        )

    def _activity_timestamp(self, entry: dict[str, Any]) -> float:
        value = (
            entry.get("lastStartedAt")
            or entry.get("last_started_at")
            or entry.get("addedAt")
            or entry.get("added_at")
        )
        return self._timestamp_value(value)

    @staticmethod
    def _timestamp_value(value: Any) -> float:
        if not value:
            return 0.0
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.timestamp()
        except (ValueError, OverflowError, OSError):
            return 0.0

    def _find_entry(
        self, entries: list[dict[str, Any]], canonical_path: str
    ) -> dict[str, Any] | None:
        return next(
            (
                entry
                for entry in entries
                if self._entry_canonical_path(entry) == canonical_path
            ),
            None,
        )

    def _replace_entry(
        self,
        entries: list[dict[str, Any]],
        canonical_path: str,
        updated: dict[str, Any],
    ) -> None:
        entries[:] = [
            entry
            for entry in entries
            if self._entry_canonical_path(entry) != canonical_path
        ]
        entries.append(updated)

    def _entry_canonical_path(self, entry: dict[str, Any]) -> str:
        raw_path = entry.get("projectPath") or entry.get("project_path") or ""
        return self._canonical_path(raw_path)

    @staticmethod
    def _canonical_path(project_path: str | Path) -> str:
        raw_path = str(project_path).strip()
        if not raw_path:
            return ""
        return str(Path(raw_path).expanduser().resolve(strict=False))

    @staticmethod
    def _as_int(value: Any) -> int:
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _as_bool(value: Any) -> bool:
        if isinstance(value, str):
            return value.strip().casefold() in {"1", "true", "yes", "on"}
        return bool(value)

    @staticmethod
    def _normalise_tags(raw: Any) -> list[str]:
        if not isinstance(raw, (list, tuple, set)):
            return []
        tags: list[str] = []
        seen: set[str] = set()
        for item in raw:
            tag = " ".join(str(item).split()).strip()[:24]
            key = tag.casefold()
            if not tag or key in seen:
                continue
            seen.add(key)
            tags.append(tag)
            if len(tags) == 8:
                break
        return tags

    def _normalise_build_history(self, raw: Any) -> list[dict[str, Any]]:
        if not isinstance(raw, list):
            return []
        records: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            finished_at = str(
                item.get("finishedAt") or item.get("timestamp") or item.get("createdAt") or ""
            )
            try:
                duration = max(
                    0.0,
                    float(item.get("durationSeconds", item.get("duration_seconds", 0.0)) or 0.0),
                )
            except (TypeError, ValueError):
                duration = 0.0
            records.append(
                {
                    "finishedAt": finished_at or utc_now(),
                    "succeeded": self._as_bool(
                        item.get("succeeded", item.get("success", False))
                    ),
                    "durationSeconds": round(duration, 3),
                    "summary": " ".join(str(item.get("summary") or "").split())[:600],
                    "details": str(item.get("details") or item.get("output") or "")[
                        -self.MAX_BUILD_DETAILS :
                    ],
                    "command": str(item.get("command") or "")[:500],
                }
            )
        records.sort(
            key=lambda item: self._timestamp_value(item.get("finishedAt")),
            reverse=True,
        )
        return records[: self.MAX_BUILD_HISTORY]

    def _read_json(self, path: Path, default: Any) -> Any:
        if not path.is_file():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return default

    def _atomic_write(self, path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        descriptor, temporary_name = tempfile.mkstemp(
            dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            try:
                directory_fd = os.open(path.parent, os.O_RDONLY)
            except OSError:
                return
            try:
                try:
                    os.fsync(directory_fd)
                except OSError:
                    # os.replace already committed the new file; directory fsync is best effort.
                    pass
            finally:
                os.close(directory_fd)
        except BaseException:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
            raise
