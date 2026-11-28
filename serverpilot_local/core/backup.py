"""Portable backups for user-managed ServerPilot Local data."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any


BACKUP_FORMAT = "serverpilot-local-backup"
BACKUP_SCHEMA_VERSION = 1
MAX_BACKUP_BYTES = 10 * 1024 * 1024


class BackupError(ValueError):
    """Raised when a backup cannot be read or safely restored."""


class BackupService:
    def __init__(self, store: Any, app_version: str):
        self.store = store
        self.app_version = str(app_version)

    def export_to(self, destination: str | Path) -> Path:
        target = Path(destination).expanduser()
        payload = {
            "format": BACKUP_FORMAT,
            "schemaVersion": BACKUP_SCHEMA_VERSION,
            "createdAt": datetime.now(timezone.utc).isoformat(),
            "appVersion": self.app_version,
            "data": self._snapshot(),
        }
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write = getattr(self.store, "_atomic_write", None)
        if callable(atomic_write):
            atomic_write(target, payload)
        else:
            target.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        return target

    def restore_from(self, source: str | Path) -> dict[str, int]:
        path = Path(source).expanduser()
        try:
            if path.stat().st_size > MAX_BACKUP_BYTES:
                raise BackupError("Cette sauvegarde est trop volumineuse.")
            payload = json.loads(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise BackupError(f"Impossible de lire la sauvegarde : {exc}") from exc
        except json.JSONDecodeError as exc:
            raise BackupError("Le fichier de sauvegarde est invalide.") from exc

        snapshot = self._validate(payload)
        history_path = Path(self.store.history_path)
        settings_path = Path(self.store.settings_path)
        workspaces_path = Path(self.store.workspaces_path)
        paths = (history_path, settings_path, workspaces_path)
        originals = {
            path: path.read_bytes() if path.is_file() else None for path in paths
        }

        lock = getattr(self.store, "_lock", None)
        if lock is None:
            raise BackupError("Le stockage ne permet pas une restauration sécurisée.")
        try:
            with lock:
                self.store._atomic_write(history_path, snapshot["projects"])
                self.store._atomic_write(settings_path, snapshot["settings"])
                self.store._atomic_write(workspaces_path, snapshot["workspaces"])
        except Exception as exc:
            self._rollback(originals)
            raise BackupError(
                "La restauration a échoué. Les données précédentes ont été conservées."
            ) from exc

        return {
            "projects": len(snapshot["projects"]),
            "workspaces": len(snapshot["workspaces"]),
        }

    def _snapshot(self) -> dict[str, Any]:
        workspaces = []
        for workspace in self.store.list_workspaces():
            serializer = getattr(workspace, "to_dict", None)
            workspaces.append(serializer() if callable(serializer) else dict(workspace))
        return {
            "projects": self.store.history,
            "settings": self.store.settings,
            "workspaces": workspaces,
        }

    @staticmethod
    def _validate(payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict) or payload.get("format") != BACKUP_FORMAT:
            raise BackupError("Ce fichier n'est pas une sauvegarde ServerPilot Local.")
        if payload.get("schemaVersion") != BACKUP_SCHEMA_VERSION:
            raise BackupError("Cette version de sauvegarde n'est pas compatible.")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise BackupError("La sauvegarde ne contient aucune donnée restaurable.")
        projects = data.get("projects")
        settings = data.get("settings")
        workspaces = data.get("workspaces")
        if not isinstance(projects, list) or not all(
            isinstance(item, dict) for item in projects
        ):
            raise BackupError("La liste des projets est invalide.")
        if not isinstance(settings, dict):
            raise BackupError("Les réglages de la sauvegarde sont invalides.")
        if not isinstance(workspaces, list) or not all(
            isinstance(item, dict) for item in workspaces
        ):
            raise BackupError("La liste des espaces est invalide.")
        return {
            "projects": projects,
            "settings": settings,
            "workspaces": workspaces,
        }

    def _rollback(self, originals: dict[Path, bytes | None]) -> None:
        for path, content in originals.items():
            try:
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(content)
            except OSError:
                pass
