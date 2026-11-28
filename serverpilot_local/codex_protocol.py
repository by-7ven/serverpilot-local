"""Stable local automation contract used by Codex and the macOS app."""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable
import uuid

from .core.manager import PortExhaustedError, ServerManager, ServerStartError
from .core.import_planner import select_launch_profile
from .core.models import LaunchMode, LaunchProfile, ProjectState, ServerRecord
from .core.project_analyzer import analyze_project
from .core.store import AppStore
from . import __version__


SCHEMA_VERSION = "1.0"
MAX_REQUEST_ID = 128
MAX_LOG_LINES = 500
MAX_LOG_CHARACTERS = 64_000
MAX_CACHED_RESPONSES = 128
MAX_SEEN_REQUESTS = 4096
MAX_LIST_ITEMS = 50

EXIT_USAGE = 2
EXIT_NOT_FOUND = 3
EXIT_CONFLICT = 4
EXIT_CONSENT = 5
EXIT_SECURITY = 6
EXIT_OPERATION = 7
EXIT_INTERNAL = 70


class CodexProtocolError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        exit_code: int,
        *,
        details: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = int(exit_code)
        self.details = details or {}


def response_envelope(
    command: str,
    request_id: str,
    *,
    data: dict[str, Any] | list[Any] | None = None,
    warnings: list[str] | None = None,
    error: CodexProtocolError | None = None,
) -> dict[str, Any]:
    return {
        "schemaVersion": SCHEMA_VERSION,
        "requestId": request_id,
        "command": command,
        "ok": error is None,
        "data": data if error is None else None,
        "warnings": list(warnings or []),
        "error": (
            None
            if error is None
            else {
                "code": error.code,
                "message": error.message,
                "details": error.details,
                "exitCode": error.exit_code,
            }
        ),
    }


def error_response(
    command: str,
    request_id: str,
    code: str,
    message: str,
    exit_code: int,
    *,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return response_envelope(
        command,
        request_id,
        error=CodexProtocolError(code, message, exit_code, details=details),
    )


class CodexService:
    """Execute validated automation requests against the app-owned manager."""

    COMMANDS = {
        "ping",
        "inspect",
        "add",
        "start",
        "open",
        "status",
        "list",
        "stop",
        "restart",
        "logs",
    }

    def __init__(
        self,
        manager: ServerManager,
        store: AppStore,
        *,
        open_url: Callable[[str], None] | None = None,
    ):
        self.manager = manager
        self.store = store
        self._open_url = open_url or self._default_open_url
        self._request_lock = threading.RLock()
        self._shutting_down = False
        self._response_cache: OrderedDict[
            str, tuple[str, dict[str, Any]]
        ] = OrderedDict()
        self._seen_requests: OrderedDict[str, str] = OrderedDict()

    def begin_shutdown(self) -> None:
        """Wait for the current mutation, then reject every new one."""
        with self._request_lock:
            self._shutting_down = True

    def execute(self, request: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(request, dict):
            return error_response(
                "",
                uuid.uuid4().hex,
                "INVALID_REQUEST",
                "La requête doit être un objet JSON.",
                EXIT_USAGE,
            )
        command = str(request.get("command") or "").strip().casefold()
        raw_request_id = str(request.get("requestId") or "").strip()
        if len(raw_request_id) > MAX_REQUEST_ID:
            return error_response(
                command,
                raw_request_id[:MAX_REQUEST_ID],
                "INVALID_REQUEST_ID",
                "L'identifiant de requête dépasse la taille autorisée.",
                EXIT_USAGE,
            )
        request_id = raw_request_id or uuid.uuid4().hex
        if command not in self.COMMANDS:
            return error_response(
                command,
                request_id,
                "UNKNOWN_COMMAND",
                "Commande Codex inconnue.",
                EXIT_USAGE,
                details={"allowedCommands": sorted(self.COMMANDS)},
            )
        if command == "ping":
            return response_envelope(
                command,
                request_id,
                data=self._command_ping(request),
            )
        fingerprint = hashlib.sha256(
            json.dumps(
                request,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        with self._request_lock:
            if self._shutting_down:
                return error_response(
                    command,
                    request_id,
                    "SHUTTING_DOWN",
                    "ServerPilot est en cours de fermeture. Relancez la commande après sa réouverture.",
                    EXIT_OPERATION,
                )
            cached = self._response_cache.get(request_id)
            if cached is not None:
                cached_fingerprint, cached_response = cached
                if cached_fingerprint != fingerprint:
                    return error_response(
                        command,
                        request_id,
                        "REQUEST_ID_CONFLICT",
                        "Cet identifiant de requête a déjà été utilisé avec d'autres paramètres.",
                        EXIT_CONFLICT,
                    )
                self._response_cache.move_to_end(request_id)
                return cached_response
            if request_id in self._seen_requests:
                return error_response(
                    command,
                    request_id,
                    "REQUEST_REPLAY_EXPIRED",
                    "Cette requête a déjà été traitée et sa réponse n'est plus disponible.",
                    EXIT_CONFLICT,
                )
            try:
                handler = getattr(self, f"_command_{command}")
                data = handler(request)
                response = response_envelope(command, request_id, data=data)
            except CodexProtocolError as exc:
                response = response_envelope(command, request_id, error=exc)
            except PortExhaustedError as exc:
                response = error_response(
                    command,
                    request_id,
                    "PORT_EXHAUSTED",
                    _safe_summary(str(exc), "Aucun port local n'est disponible."),
                    EXIT_OPERATION,
                )
            except ServerStartError as exc:
                message = _safe_summary(str(exc), "Le lancement du site a échoué.")
                response = error_response(
                    command,
                    request_id,
                    "START_FAILED",
                    message,
                    EXIT_OPERATION,
                )
            except (OSError, ValueError) as exc:
                response = error_response(
                    command,
                    request_id,
                    "OPERATION_FAILED",
                    _safe_summary(str(exc), "L'opération ServerPilot a échoué."),
                    EXIT_OPERATION,
                )
            except Exception:
                response = error_response(
                    command,
                    request_id,
                    "INTERNAL_ERROR",
                    "ServerPilot a rencontré une erreur interne.",
                    EXIT_INTERNAL,
                )
            self._response_cache[request_id] = (fingerprint, response)
            self._seen_requests[request_id] = fingerprint
            self._response_cache.move_to_end(request_id)
            self._seen_requests.move_to_end(request_id)
            while len(self._response_cache) > MAX_CACHED_RESPONSES:
                self._response_cache.popitem(last=False)
            while len(self._seen_requests) > MAX_SEEN_REQUESTS:
                self._seen_requests.popitem(last=False)
            return response

    def _command_ping(self, request: dict[str, Any]) -> dict[str, Any]:
        return {"service": "ServerPilot Local", "ready": True, "version": __version__}

    def _command_inspect(self, request: dict[str, Any]) -> dict[str, Any]:
        project = self._project_path(request)
        return {"project": analyze_project(project).to_public_dict()}

    def _command_add(self, request: dict[str, Any]) -> dict[str, Any]:
        project = self._project_path(request)
        existing = self._library_project(project)
        analysis = analyze_project(project)
        entry = self.store.add_project(project)
        return {
            "added": existing is None,
            "project": self._public_library_entry(entry),
            "analysis": analysis.to_public_dict(),
        }

    def _command_start(self, request: dict[str, Any]) -> dict[str, Any]:
        return self._start_project(request, open_browser=False)

    def _command_open(self, request: dict[str, Any]) -> dict[str, Any]:
        return self._start_project(request, open_browser=True)

    def _command_status(self, request: dict[str, Any]) -> dict[str, Any]:
        self.manager.reconcile()
        server = self._server_reference(request)
        return {"server": self._public_server(server)}

    def _command_list(self, request: dict[str, Any]) -> dict[str, Any]:
        self.manager.reconcile()
        cursor = _bounded_integer(request.get("cursor"), default=0, minimum=0)
        limit = _bounded_integer(
            request.get("limit"), default=MAX_LIST_ITEMS, minimum=1, maximum=MAX_LIST_ITEMS
        )
        projects = list(self.store.library)
        page = projects[cursor : cursor + limit]
        servers = self.manager.active_servers[:MAX_LIST_ITEMS]
        next_cursor = cursor + len(page) if cursor + len(page) < len(projects) else None
        return {
            "projects": [self._public_library_entry(entry) for entry in page],
            "servers": [
                self._public_server(server) for server in servers
            ],
            "pagination": {
                "cursor": cursor,
                "limit": limit,
                "nextCursor": next_cursor,
                "totalProjects": len(projects),
            },
        }

    def _command_stop(self, request: dict[str, Any]) -> dict[str, Any]:
        server = self._server_reference(request)
        public = self._public_server(server)
        if not self.manager.stop(server.id):
            raise CodexProtocolError(
                "STOP_FAILED",
                "Le serveur n'a pas pu être arrêté complètement.",
                EXIT_OPERATION,
            )
        return {"stopped": True, "server": public}

    def _command_restart(self, request: dict[str, Any]) -> dict[str, Any]:
        server = self._server_reference(request)
        if server.custom_command:
            raise CodexProtocolError(
                "CONSENT_REQUIRED",
                "La relance d'une commande personnalisée doit être confirmée dans ServerPilot.",
                EXIT_CONSENT,
                details={"action": "custom_command", "projectPath": server.project_path},
            )
        restart_request = {
            "project": server.project_path,
            "port": server.requested_port or server.port,
            "mode": server.launch_mode,
        }
        self._preflight_start(restart_request)
        previous = self._public_server(server)
        if not self.manager.stop(server.id):
            raise CodexProtocolError(
                "RESTART_FAILED",
                "Le serveur actuel n'a pas pu être arrêté; la relance est annulée.",
                EXIT_OPERATION,
            )
        try:
            restarted = self._start_project(restart_request, open_browser=False)
        except Exception as exc:
            if isinstance(exc, CodexProtocolError):
                raise
            raise CodexProtocolError(
                "RESTART_FAILED",
                "Le serveur a été arrêté mais sa relance a échoué.",
                EXIT_OPERATION,
            ) from exc
        restarted["previousServer"] = previous
        restarted["restarted"] = True
        return restarted

    def _command_logs(self, request: dict[str, Any]) -> dict[str, Any]:
        server = self._server_reference(request)
        try:
            raw_tail = request.get("tail")
            requested_lines = 120 if raw_tail is None else int(raw_tail)
        except (TypeError, ValueError) as exc:
            raise CodexProtocolError(
                "INVALID_ARGUMENT",
                "Le nombre de lignes demandé est invalide.",
                EXIT_USAGE,
            ) from exc
        if requested_lines < 1:
            raise CodexProtocolError(
                "INVALID_ARGUMENT",
                "Le nombre de lignes doit être au moins égal à 1.",
                EXIT_USAGE,
            )
        lines = min(requested_lines, MAX_LOG_LINES)
        project = Path(server.project_path).expanduser().resolve()
        metadata = project / ".serverpilot"
        allowed_root = metadata / "logs"
        path = Path(server.log_path).expanduser()
        if metadata.is_symlink() or allowed_root.is_symlink() or path.is_symlink():
            raise CodexProtocolError(
                "LOG_UNAVAILABLE",
                "Le chemin du journal n'est pas autorisé.",
                EXIT_SECURITY,
            )
        lexical_path = Path(os.path.abspath(path))
        try:
            lexical_path.relative_to(allowed_root)
        except ValueError as exc:
            raise CodexProtocolError(
                "LOG_UNAVAILABLE",
                "Le journal enregistré ne se trouve pas dans le projet.",
                EXIT_SECURITY,
            ) from exc
        try:
            excerpt = _read_log_tail(lexical_path, lines)
        except OSError as exc:
            raise CodexProtocolError(
                "LOG_UNAVAILABLE",
                "Le journal de ce serveur n'est pas disponible.",
                EXIT_NOT_FOUND,
            ) from exc
        return {
            "server": self._public_server(server),
            "tail": lines,
            "text": _redact_text(excerpt),
        }

    def _start_project(
        self,
        request: dict[str, Any],
        *,
        open_browser: bool,
    ) -> dict[str, Any]:
        project = self._project_path(request)
        self.manager.reconcile()
        requested_mode = str(request.get("mode") or "auto").strip().casefold()
        allowed_modes = {
            "auto",
            "saved",
            LaunchMode.STATIC.value,
            LaunchMode.DEVELOPMENT.value,
            LaunchMode.START.value,
            LaunchMode.PREVIEW.value,
        }
        if requested_mode not in allowed_modes:
            raise CodexProtocolError(
                "INVALID_MODE",
                "Le mode demandé n'est pas pris en charge par Codex.",
                EXIT_USAGE,
                details={"allowedModes": sorted(allowed_modes)},
            )
        active = self._active_for_project(project)
        if active is not None:
            if not self.manager._record_http_responds(active):
                raise CodexProtocolError(
                    "START_FAILED",
                    "Le serveur est actif mais son site HTTP ne répond plus.",
                    EXIT_OPERATION,
                )
            if requested_mode not in {"auto", "saved", active.launch_mode}:
                raise CodexProtocolError(
                    "CONSENT_REQUIRED",
                    "Le remplacement du serveur actif doit être confirmé dans ServerPilot.",
                    EXIT_CONSENT,
                    details={
                        "action": "replace_active",
                        "projectPath": str(project),
                        "activeMode": active.launch_mode,
                        "requestedMode": requested_mode,
                    },
                )
            data = {
                "server": self._public_server(active),
                "alreadyRunning": True,
            }
            if open_browser:
                self._open_url(active.url)
                data["browserOpenRequested"] = True
            return data

        analysis = analyze_project(project)
        self.store.add_project(project, {"projectType": analysis.framework})
        preferred_port = self._preferred_port(request)

        saved = self.store.load_launch_profile(project)
        if saved is not None and saved.custom and requested_mode in {"auto", "saved"}:
            raise CodexProtocolError(
                "CONSENT_REQUIRED",
                "La commande personnalisée doit être lancée depuis ServerPilot.",
                EXIT_CONSENT,
                details={"action": "custom_command", "projectPath": str(project)},
            )

        profile = self._select_profile(analysis.launch_profiles, saved, requested_mode)
        if profile is not None:
            if not profile.dependencies_present:
                self._raise_action_required(
                    "dependencies",
                    "Les dépendances doivent être installées avec votre accord.",
                    project,
                    analysis.install_command,
                )
            server = self.manager.start_profile(profile, preferred_port=preferred_port)
        elif requested_mode == LaunchMode.STATIC.value or not analysis.launch_profiles:
            if analysis.state == ProjectState.READY:
                server = self.manager.start_target(
                    analysis.to_target(),
                    preferred_port=preferred_port,
                )
            elif analysis.state == ProjectState.DEPENDENCIES_MISSING:
                self._raise_action_required(
                    "dependencies",
                    "Les dépendances doivent être installées avec votre accord.",
                    project,
                    analysis.install_command,
                )
            elif analysis.state == ProjectState.BUILD_REQUIRED:
                self._raise_action_required(
                    "build",
                    "Le projet doit être construit avec votre accord.",
                    project,
                    analysis.build_command,
                )
            else:
                raise CodexProtocolError(
                    "PROJECT_INVALID",
                    analysis.diagnostic or "Ce projet ne peut pas encore être lancé.",
                    EXIT_OPERATION,
                )
        else:
            raise CodexProtocolError(
                "PROFILE_NOT_FOUND",
                "Aucun profil compatible ne correspond au mode demandé.",
                EXIT_NOT_FOUND,
            )

        data = {"server": self._public_server(server), "alreadyRunning": False}
        if open_browser:
            self._open_url(server.url)
            data["browserOpenRequested"] = True
        return data

    def _preflight_start(self, request: dict[str, Any]) -> None:
        project = self._project_path(request)
        requested_mode = str(request.get("mode") or "auto").strip().casefold()
        analysis = analyze_project(project)
        saved = self.store.load_launch_profile(project)
        if saved is not None and saved.custom and requested_mode in {"auto", "saved"}:
            raise CodexProtocolError(
                "CONSENT_REQUIRED",
                "La commande personnalisée doit être lancée depuis ServerPilot.",
                EXIT_CONSENT,
                details={"action": "custom_command", "projectPath": str(project)},
            )
        profile = self._select_profile(analysis.launch_profiles, saved, requested_mode)
        if profile is not None:
            if not profile.dependencies_present:
                self._raise_action_required(
                    "dependencies",
                    "Les dépendances doivent être installées avec votre accord.",
                    project,
                    analysis.install_command,
                )
            return
        if requested_mode == LaunchMode.STATIC.value or not analysis.launch_profiles:
            if analysis.state == ProjectState.READY:
                return
            if analysis.state == ProjectState.DEPENDENCIES_MISSING:
                self._raise_action_required(
                    "dependencies",
                    "Les dépendances doivent être installées avec votre accord.",
                    project,
                    analysis.install_command,
                )
            if analysis.state == ProjectState.BUILD_REQUIRED:
                self._raise_action_required(
                    "build",
                    "Le projet doit être construit avec votre accord.",
                    project,
                    analysis.build_command,
                )
            raise CodexProtocolError(
                "PROJECT_INVALID",
                analysis.diagnostic or "Ce projet ne peut pas encore être lancé.",
                EXIT_OPERATION,
            )
        raise CodexProtocolError(
            "PROFILE_NOT_FOUND",
            "Aucun profil compatible ne correspond au mode demandé.",
            EXIT_NOT_FOUND,
        )

    @staticmethod
    def _select_profile(
        profiles: tuple[LaunchProfile, ...],
        saved: LaunchProfile | None,
        requested_mode: str,
    ) -> LaunchProfile | None:
        return select_launch_profile(profiles, saved, requested_mode)

    def _server_reference(self, request: dict[str, Any]) -> ServerRecord:
        server_id = str(request.get("server") or "").strip()
        raw_project = str(request.get("project") or "")
        project = (
            Path(raw_project).expanduser().resolve(strict=False)
            if raw_project
            else None
        )
        for server in self.manager.active_servers:
            if server_id and server.id == server_id:
                return server
            if project is not None and Path(server.project_path).resolve(strict=False) == project:
                return server
        if project is not None and self.manager.is_project_starting(project):
            raise CodexProtocolError(
                "START_IN_PROGRESS",
                "Le lancement de ce projet est encore en cours.",
                EXIT_CONFLICT,
            )
        raise CodexProtocolError(
            "SERVER_NOT_FOUND",
            "Aucun serveur actif ne correspond à cette référence.",
            EXIT_NOT_FOUND,
        )

    def _active_for_project(self, project: Path) -> ServerRecord | None:
        canonical = project.resolve(strict=False)
        for server in self.manager.active_servers:
            if Path(server.project_path).resolve(strict=False) == canonical:
                return server
        return None

    def _project_path(self, request: dict[str, Any]) -> Path:
        raw = str(request.get("project") or "")
        if not raw:
            raise CodexProtocolError(
                "PROJECT_REQUIRED",
                "Le chemin du projet est obligatoire.",
                EXIT_USAGE,
            )
        project = Path(raw).expanduser()
        from .core.launch_diagnostics import diagnose_project_path

        issue = diagnose_project_path(project)
        if issue is not None:
            raise CodexProtocolError(
                issue.code, issue.message,
                EXIT_NOT_FOUND if issue.code in {"PROJECT_NOT_FOUND", "VOLUME_UNAVAILABLE"} else EXIT_SECURITY if issue.code == "PROJECT_ACCESS_DENIED" else EXIT_USAGE,
                details={"action": issue.action, "actionLabel": issue.action_label},
            )
        return project.resolve()

    @staticmethod
    def _preferred_port(request: dict[str, Any]) -> int | None:
        raw = request.get("port")
        if raw in (None, ""):
            return None
        try:
            port = int(raw)
        except (TypeError, ValueError) as exc:
            raise CodexProtocolError(
                "INVALID_PORT",
                "Le port demandé est invalide.",
                EXIT_USAGE,
            ) from exc
        if not 1024 <= port <= 65535:
            raise CodexProtocolError(
                "INVALID_PORT",
                "Le port doit être compris entre 1024 et 65535.",
                EXIT_USAGE,
            )
        return port

    def _public_server(self, server: ServerRecord) -> dict[str, Any]:
        available = self.manager._record_http_responds(server)
        data = server.to_public_dict(http_available=available)
        try:
            started = datetime.fromisoformat(server.started_at.replace("Z", "+00:00"))
            data["uptimeSeconds"] = max(
                0,
                int((datetime.now(timezone.utc) - started.astimezone(timezone.utc)).total_seconds()),
            )
        except (ValueError, TypeError):
            data["uptimeSeconds"] = 0
        return data

    def _library_project(self, project: Path) -> dict[str, Any] | None:
        canonical = str(project.resolve())
        return next(
            (
                entry
                for entry in self.store.library
                if str(Path(str(entry.get("projectPath") or "")).resolve(strict=False))
                == canonical
            ),
            None,
        )

    @staticmethod
    def _public_library_entry(entry: dict[str, Any]) -> dict[str, Any]:
        return {
            "projectName": str(entry.get("projectName") or "Projet local"),
            "displayName": str(entry.get("displayName") or "") or None,
            "projectPath": str(entry.get("projectPath") or ""),
            "projectType": str(entry.get("projectType") or "Projet web"),
            "favorite": bool(entry.get("favorite", False)),
            "lastUrl": str(entry.get("lastUrl") or "") or None,
            "lastPort": _optional_port(entry.get("lastPort")),
            "lastStartedAt": str(entry.get("lastStartedAt") or "") or None,
        }

    @staticmethod
    def _raise_action_required(
        action: str,
        message: str,
        project: Path,
        command: tuple[str, ...] | None,
    ) -> None:
        details: dict[str, Any] = {
            "action": action,
            "projectPath": str(project),
        }
        if command:
            details["command"] = list(command)
        raise CodexProtocolError(
            "CONSENT_REQUIRED",
            message,
            EXIT_CONSENT,
            details=details,
        )

    @staticmethod
    def _default_open_url(url: str) -> None:
        subprocess.Popen(
            ["open", url],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            close_fds=True,
        )


_SECRET_PATTERN = re.compile(
    r"(?im)\b([A-Z0-9_.-]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API[_-]?KEY|AUTHORIZATION)[A-Z0-9_.-]*)"
    r"(\s*[:=]\s*)([^\r\n]+)"
)
_JSON_SECRET_PATTERN = re.compile(
    r'(?i)(["\'](?:[^"\']*(?:token|secret|password|passwd|api[_-]?key|authorization)[^"\']*)["\']\s*:\s*)'
    r'(["\'])(.*?)(\2)'
)
_CREDENTIAL_URL_PATTERN = re.compile(
    r"([a-z][a-z0-9+.-]*://)([^/@\s:]+):([^/@\s]+)@",
    re.IGNORECASE,
)


def _redact_text(value: str) -> str:
    redacted = _JSON_SECRET_PATTERN.sub(r"\1\2<masqué>\4", str(value))
    redacted = _SECRET_PATTERN.sub(r"\1\2<masqué>", redacted)
    return _CREDENTIAL_URL_PATTERN.sub(r"\1<masqué>@", redacted)


def _read_log_tail(path: Path, lines: int) -> str:
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    try:
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            handle.seek(0, os.SEEK_END)
            position = handle.tell()
            chunks: list[bytes] = []
            budget = MAX_LOG_CHARACTERS * 4
            newline_count = 0
            while position > 0 and sum(map(len, chunks)) < budget and newline_count <= lines:
                size = min(8192, position, budget - sum(map(len, chunks)))
                position -= size
                handle.seek(position)
                chunk = handle.read(size)
                chunks.append(chunk)
                newline_count += chunk.count(b"\n")
            content = b"".join(reversed(chunks)).decode("utf-8", "replace")
    finally:
        os.close(descriptor)
    return "\n".join(content.splitlines()[-lines:])[-MAX_LOG_CHARACTERS:]


def _bounded_integer(
    value: Any,
    *,
    default: int,
    minimum: int,
    maximum: int | None = None,
) -> int:
    if value in (None, ""):
        result = default
    else:
        try:
            result = int(value)
        except (TypeError, ValueError) as exc:
            raise CodexProtocolError(
                "INVALID_ARGUMENT", "Un nombre demandé est invalide.", EXIT_USAGE
            ) from exc
    if result < minimum or (maximum is not None and result > maximum):
        raise CodexProtocolError(
            "INVALID_ARGUMENT", "Un nombre demandé est hors limites.", EXIT_USAGE
        )
    return result


def _optional_port(value: Any) -> int | None:
    try:
        port = int(value or 0)
    except (TypeError, ValueError):
        return None
    return port if 1024 <= port <= 65535 else None


def _safe_summary(value: str, fallback: str) -> str:
    first_line = next((line.strip() for line in str(value).splitlines() if line.strip()), "")
    return _redact_text(first_line[:600]) or fallback
