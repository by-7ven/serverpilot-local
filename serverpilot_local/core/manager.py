"""Own and reconcile the local HTTP server processes."""

from __future__ import annotations

import http.client
import os
import signal
import shlex
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Callable
from .detector import detect_static_target
from .models import LaunchProfile, ProjectTarget, RecoveryIssue, ServerRecord, utc_now
from .networking import localhost_url, slugify_localhost_alias
from .process_supervisor import SupervisorError, supervisor_wrapper_command
from .store import AppStore


# Un serveur Node peut préparer des fichiers avant d'écouter (15 à 20 s
# pour certains outils de montage). L'attente s'arrête tout de suite si le
# processus meurt ; la limite reste sous les 40 s du pont Codex.
DYNAMIC_READINESS_TIMEOUT = 35.0


class ServerStartError(RuntimeError):
    pass


class PortExhaustedError(ServerStartError):
    pass


class ServerManager:
    def __init__(self, store: AppStore):
        self.store = store
        self._state_lock = threading.RLock()
        self._reconcile_lock = threading.Lock()
        self._starting_projects: set[str] = set()
        self._stopping_servers: set[str] = set()
        self._processes: dict[str, subprocess.Popen] = {}
        self._http_failures: dict[str, int] = {}
        self._last_health_check_at = ""
        active_path = getattr(store, "active_path", None)
        active_registry_present = bool(
            active_path is not None and Path(active_path).is_file()
        )
        loader = getattr(store, "load_active_with_diagnostics", None)
        if callable(loader):
            active_records, storage_issues = loader()
        else:
            active_records, storage_issues = store.load_active(), []
        self._active: dict[str, ServerRecord] = {
            record.id: record for record in active_records
        }
        recovery_loader = getattr(store, "load_recovery_issues", None)
        persisted_issues = recovery_loader() if callable(recovery_loader) else []
        self._recovery_issues: dict[str, RecoveryIssue] = {
            issue.id: issue for issue in [*persisted_issues, *storage_issues]
        }
        self._orphan_discovery_pending = active_registry_present
        self._upgrade_active_aliases()
        self._persist_recovery()

    @property
    def active_servers(self) -> list[ServerRecord]:
        with self._state_lock:
            records = list(self._active.values())
        return sorted(records, key=lambda item: item.started_at, reverse=True)

    def server_is_shareable(self, record: ServerRecord) -> bool:
        """Confirm that a remote share still targets a live, owned server."""

        server_id = str(getattr(record, "id", "") or "")
        port = int(getattr(record, "port", 0) or 0)
        with self._state_lock:
            current = self._active.get(server_id)
        if (
            current is None
            or current.port != port
            or current.status != "running"
        ):
            return False
        return self._record_is_live(current)

    @property
    def recovery_issues(self) -> list[RecoveryIssue]:
        priority = {"error": 0, "warning": 1, "info": 2}
        with self._state_lock:
            issues = list(self._recovery_issues.values())
        return sorted(
            issues,
            key=lambda item: (
                priority.get(item.severity, 3),
                item.detected_at,
                item.title.casefold(),
            ),
        )

    def dismiss_recovery_issue(self, issue_id: str) -> bool:
        with self._state_lock:
            removed = self._recovery_issues.pop(str(issue_id), None) is not None
            if removed:
                self._persist_recovery()
            return removed

    def health_summary(self) -> dict[str, int | str]:
        with self._state_lock:
            servers = list(self._active.values())
            issues = list(self._recovery_issues.values())
        return {
            "healthy": sum(record.status == "running" for record in servers),
            "attention": sum(
                issue.severity in {"warning", "error"}
                for issue in issues
            ),
            "repaired": sum(issue.resolved_automatically for issue in issues),
            "checkedAt": self._last_health_check_at,
        }

    def find_available_port(self, start: int = 4174, attempts: int = 500) -> int:
        start = max(1024, min(int(start), 65535))
        checked = 0
        for port_range in (range(start, 65536), range(1024, start)):
            for port in port_range:
                if checked >= attempts:
                    break
                checked += 1
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as candidate:
                    candidate.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    try:
                        candidate.bind(("127.0.0.1", port))
                    except OSError:
                        continue
                    return port
            if checked >= attempts:
                break
        raise PortExhaustedError(
            f"Aucun port libre n'a été trouvé après {attempts} tentatives."
        )

    def is_project_starting(self, project_path: str | Path) -> bool:
        project_key = str(Path(project_path).expanduser().resolve())
        with self._state_lock:
            return project_key in self._starting_projects

    def start(
        self,
        project_path: str | Path,
        preferred_port: int | None = None,
    ) -> ServerRecord:
        target = detect_static_target(project_path)
        return self.start_target(target, preferred_port)

    def start_target(
        self,
        target: ProjectTarget,
        preferred_port: int | None = None,
        *,
        cancel_event: threading.Event | None = None,
        allow_parallel_project: bool = False,
    ) -> ServerRecord:
        """Start a target that was already inspected and approved by the UI."""
        project_key = str(target.project_path.expanduser().resolve())
        with self._state_lock:
            if project_key in self._starting_projects:
                raise ServerStartError("Un lancement est déjà en cours pour ce projet.")
            self._starting_projects.add(project_key)
        try:
            if cancel_event is None and not allow_parallel_project:
                return self._start_target_claimed(target, preferred_port)
            return self._start_target_claimed(
                target,
                preferred_port,
                cancel_event=cancel_event,
                allow_parallel_project=allow_parallel_project,
            )
        finally:
            with self._state_lock:
                self._starting_projects.discard(project_key)

    def _start_target_claimed(
        self,
        target: ProjectTarget,
        preferred_port: int | None = None,
        *,
        cancel_event: threading.Event | None = None,
        allow_parallel_project: bool = False,
    ) -> ServerRecord:
        selected = target.project_path.expanduser().resolve()
        with self._state_lock:
            active = list(self._active.values())
        for server in active:
            if (
                Path(server.project_path).expanduser().resolve() == selected
                and self._record_process_alive(server)
                and not allow_parallel_project
            ):
                return server

        server_id = uuid.uuid4().hex
        token = f"serverpilot-{server_id}"
        next_port = int(preferred_port or 4174)
        last_detail = ""
        record: ServerRecord | None = None
        process: subprocess.Popen | None = None
        for _ in range(20):
            if cancel_event is not None and cancel_event.is_set():
                raise ServerStartError("Démarrage annulé.")
            port = self.find_available_port(next_port)
            log_path = self.store.prepare_project(target, server_id, port)
            self._rotate_log(log_path)
            command = self._server_command(
                target.serve_path,
                port,
                token,
                bool(getattr(target, "spa_fallback", False)),
            )
            try:
                with log_path.open("a", encoding="utf-8") as log_handle:
                    process = subprocess.Popen(
                        command,
                        cwd=str(target.serve_path),
                        stdout=log_handle,
                        stderr=subprocess.STDOUT,
                        stdin=subprocess.DEVNULL,
                        start_new_session=True,
                        close_fds=True,
                        env=self._child_environment(),
                    )
            except OSError as exc:
                raise ServerStartError(f"Impossible de lancer le serveur : {exc}") from exc

            alias_slug = self._project_alias(target.project_path)
            loopback_url = f"http://127.0.0.1:{port}"
            record = ServerRecord(
                id=server_id,
                project_name=target.project_path.name,
                project_path=str(target.project_path),
                serve_path=str(target.serve_path),
                port=port,
                url=localhost_url(alias_slug, port),
                pid=process.pid,
                started_at=utc_now(),
                log_path=str(log_path),
                token=token,
                note=target.note,
                project_type=target.project_type,
                spa_fallback=bool(getattr(target, "spa_fallback", False)),
                alias_slug=alias_slug,
                loopback_url=loopback_url,
                process_start_marker=self._process_start_marker(process.pid),
            )
            if self._wait_until_ready(
                record,
                process,
                cancel_event=cancel_event,
            ):
                break
            self._signal_record(record, process, signal.SIGTERM)
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self._signal_record(record, process, signal.SIGKILL)
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
            last_detail = self._tail(log_path)
            record = None
            process = None
            if cancel_event is not None and cancel_event.is_set():
                raise ServerStartError("Démarrage annulé.")
            next_port = port + 1

        if record is None or process is None:
            raise ServerStartError(
                "Le serveur a démarré mais ne répond pas."
                + (f"\n\n{last_detail}" if last_detail else "")
            )
        with self._state_lock:
            self._processes[record.id] = process
            self._active[record.id] = record
            self._clear_recovery_for_project(record.project_path)
            try:
                self._persist()
                self.store.record_launch(record)
            except Exception as exc:
                self.stop(record.id)
                raise ServerStartError(
                    f"Le serveur a été arrêté car ses données n'ont pas pu être enregistrées : {exc}"
                ) from exc
        return record

    def start_profile(
        self,
        profile: LaunchProfile,
        preferred_port: int | None = None,
        *,
        readiness_timeout: float = DYNAMIC_READINESS_TIMEOUT,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[str], None] | None = None,
        allow_parallel_project: bool = False,
    ) -> ServerRecord:
        project_key = str(profile.project_path.expanduser().resolve())
        with self._state_lock:
            if project_key in self._starting_projects:
                raise ServerStartError("Un lancement est déjà en cours pour ce projet.")
            self._starting_projects.add(project_key)
        try:
            next_port = int(preferred_port or profile.requested_port)
            last_error: ServerStartError | None = None
            for _attempt in range(3):
                try:
                    return self._start_profile_claimed(
                        profile,
                        next_port,
                        readiness_timeout=readiness_timeout,
                        cancel_event=cancel_event,
                        progress_callback=progress_callback,
                        allow_parallel_project=allow_parallel_project,
                    )
                except ServerStartError as exc:
                    last_error = exc
                    if (
                        cancel_event is not None
                        and cancel_event.is_set()
                    ) or not self._is_port_collision_error(str(exc)):
                        raise
                    next_port = self.find_available_port(next_port + 1)
            raise last_error or ServerStartError(
                "Le serveur n'a pas pu réserver un port disponible."
            )
        finally:
            with self._state_lock:
                self._starting_projects.discard(project_key)

    @staticmethod
    def _is_port_collision_error(message: str) -> bool:
        normalized = " ".join(str(message).casefold().split())
        return any(
            marker in normalized
            for marker in (
                "address already in use",
                "eaddrinuse",
                "adresse déjà utilisée",
                "port is already in use",
            )
        )

    def _start_profile_claimed(
        self,
        profile: LaunchProfile,
        preferred_port: int | None = None,
        *,
        readiness_timeout: float = DYNAMIC_READINESS_TIMEOUT,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[str], None] | None = None,
        allow_parallel_project: bool = False,
    ) -> ServerRecord:
        """Start a reviewed dynamic profile through the identifiable wrapper."""
        project = profile.project_path.expanduser().resolve()
        working_directory = profile.working_directory.expanduser().resolve()
        if not project.is_dir():
            raise ServerStartError(f"Dossier du projet introuvable : {project}")
        if not working_directory.is_dir():
            raise ServerStartError(
                f"Dossier d'exécution introuvable : {working_directory}"
            )
        try:
            working_directory.relative_to(project)
        except ValueError as exc:
            raise ServerStartError(
                "Le dossier d'exécution doit rester dans le projet sélectionné."
            ) from exc
        with self._state_lock:
            active = list(self._active.values())
        for server in active:
            if (
                Path(server.project_path).expanduser().resolve() == project
                and self._record_process_alive(server)
            ):
                if allow_parallel_project:
                    continue
                if server.profile_id != profile.id:
                    raise ServerStartError(
                        "Un autre mode de lancement est déjà actif pour ce projet."
                    )
                if not self._record_http_responds(server):
                    raise ServerStartError(
                        "Le serveur existant est vivant mais son site ne répond plus."
                    )
                return server

        requested_port = int(preferred_port or profile.requested_port)
        port = self.find_available_port(requested_port)
        try:
            command = profile.materialize_command(port)
        except ValueError as exc:
            raise ServerStartError(str(exc)) from exc
        server_id = uuid.uuid4().hex
        token = f"serverpilot-{server_id}"
        log_path = self.store.prepare_runtime_log(project, server_id)
        self._rotate_log(log_path)
        if progress_callback is not None:
            try:
                progress_callback(str(log_path))
            except Exception:
                pass
        try:
            wrapper_command = supervisor_wrapper_command(
                command,
                working_directory=working_directory,
                log_path=log_path,
                port=port,
                token=token,
            )
            process = subprocess.Popen(
                wrapper_command,
                cwd=str(working_directory),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
                env=self._child_environment(port=port),
            )
        except (OSError, SupervisorError) as exc:
            raise ServerStartError(f"Impossible de lancer le serveur : {exc}") from exc

        record = ServerRecord(
            id=server_id,
            project_name=project.name,
            project_path=str(project),
            serve_path=str(working_directory),
            port=port,
            url=f"http://localhost:{port}",
            pid=process.pid,
            started_at=utc_now(),
            log_path=str(log_path),
            token=token,
            status="starting",
            note=f"{profile.label} via {profile.package_manager or 'commande personnalisée'}.",
            server_type="development-server",
            project_type=profile.project_type,
            launch_mode=profile.mode.value,
            command_argv=profile.command,
            working_directory=str(working_directory),
            requested_port=requested_port,
            profile_id=profile.id,
            script_name=profile.script_name or "",
            custom_command=profile.custom,
            package_manager=profile.package_manager or "",
            profile_label=profile.label,
            alias_slug=self._project_alias(project),
            loopback_url=f"http://127.0.0.1:{port}",
            process_start_marker=self._process_start_marker(process.pid),
        )
        if not self._wait_until_ready(
            record,
            process,
            timeout=readiness_timeout,
            cancel_event=cancel_event,
            require_port_owner=True,
        ):
            cancelled = cancel_event is not None and cancel_event.is_set()
            exit_code = process.poll()
            self._signal_record(record, process, signal.SIGTERM)
            try:
                process.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                self._signal_record(record, process, signal.SIGKILL)
                try:
                    process.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass
            detail = self._tail(log_path, lines=30)
            summary = "Démarrage annulé." if cancelled else (
                f"Le serveur s'est arrêté avec le code {exit_code}."
                if exit_code is not None
                else "Le serveur est resté actif mais son site HTTP n'a pas répondu à temps."
            )
            raise ServerStartError(summary + (f"\n\n{detail}" if detail else ""))

        record.status = "running"
        with self._state_lock:
            self._processes[record.id] = process
            self._active[record.id] = record
            self._clear_recovery_for_project(record.project_path)
            try:
                self._persist()
                self.store.record_launch(record)
            except Exception as exc:
                self.stop(record.id)
                raise ServerStartError(
                    f"Le serveur a été arrêté car ses données n'ont pas pu être enregistrées : {exc}"
                ) from exc
        return record

    def stop(self, server_id: str) -> bool:
        with self._state_lock:
            record = self._active.get(str(server_id))
            if record is None:
                return True
            if record.id in self._stopping_servers:
                return False
            self._stopping_servers.add(record.id)
            process = self._processes.get(record.id)
        try:
            with self._reconcile_lock:
                identity = self._record_process_state(record)
                if identity == "missing":
                    self._forget_server(record.id)
                    return True
                if identity == "foreign":
                    self._remember_identity_issue(record, foreign=True)
                    self._forget_server(record.id)
                    return True
                if identity == "unknown":
                    self._remember_identity_issue(record, foreign=False)
                    return False

                self._signal_record(record, process, signal.SIGTERM)
                stopped = self._wait_for_process(record, timeout=2.5)
                if not stopped:
                    self._signal_record(record, process, signal.SIGKILL)
                    stopped = self._wait_for_process(record, timeout=1.5)
                final_identity = self._record_process_state(record)
                if stopped or final_identity in {"missing", "foreign"}:
                    self._forget_server(record.id)
                    return True
                return False
        finally:
            with self._state_lock:
                self._stopping_servers.discard(record.id)

    def stop_all(self) -> list[str]:
        failures: list[str] = []
        for record in list(self.active_servers):
            if not self.stop(record.id):
                failures.append(record.project_name)
        return failures

    def reconcile(
        self,
        cancel_event: threading.Event | None = None,
    ) -> list[ServerRecord]:
        with self._reconcile_lock:
            self._discover_and_attach_owned_processes(cancel_event)
            survivors: dict[str, ServerRecord] = {}
            with self._state_lock:
                snapshot = dict(self._active)
                previous_statuses = {
                    server_id: record.status for server_id, record in snapshot.items()
                }
                previous_markers = {
                    server_id: record.process_start_marker
                    for server_id, record in snapshot.items()
                }
            for record in snapshot.values():
                if cancel_event is not None and cancel_event.is_set():
                    return self.active_servers
                identity = self._record_process_state(record)
                with self._state_lock:
                    if self._active.get(record.id) is not record:
                        continue
                if identity == "unknown":
                    record.status = "identity_unknown"
                    self._remember_identity_issue(record, foreign=False)
                    survivors[record.id] = record
                    continue
                if identity != "owned":
                    if identity == "foreign":
                        self._remember_identity_issue(record, foreign=True)
                    else:
                        self._remember_stale_record(record)
                    continue
                if not Path(record.project_path).expanduser().is_dir():
                    record.status = "project_missing"
                    self._remember_recovery_issue(
                        RecoveryIssue(
                            id=f"project-missing:{record.id}",
                            code="project_missing",
                            severity="error",
                            title=f"Dossier introuvable pour {record.project_name}",
                            message=(
                                "Le processus existe encore, mais son dossier projet n'est plus "
                                "accessible. Rebranchez le volume ou arrêtez ce serveur."
                            ),
                            action="stop_server",
                            action_label="Arrêter",
                            server_id=record.id,
                            project_name=record.project_name,
                            project_path=record.project_path,
                            port=record.port,
                        )
                    )
                elif (
                    record.server_type == "development-server"
                    and not self._port_owned_by_process_group(record.port, record.pid)
                ):
                    record.status = "unresponsive"
                    self._remember_recovery_issue(
                        RecoveryIssue(
                            id=f"port-ownership-lost:{record.id}",
                            code="port_ownership_lost",
                            severity="error",
                            title=f"Le port de {record.project_name} a changé de propriétaire",
                            message=(
                                f"Le superviseur existe encore, mais le port {record.port} "
                                "appartient à un autre processus. ServerPilot n'arrêtera jamais "
                                "ce processus inconnu."
                            ),
                            action="restart_server",
                            action_label="Relancer ailleurs",
                            server_id=record.id,
                            project_name=record.project_name,
                            project_path=record.project_path,
                            port=record.port,
                        )
                    )
                elif not self._record_http_responds(record):
                    failures = self._http_failures.get(record.id, 0) + 1
                    self._http_failures[record.id] = failures
                    if failures < 2:
                        record.status = "checking"
                        self._clear_current_server_issues(record.id)
                    else:
                        record.status = "unresponsive"
                        self._remember_recovery_issue(
                            RecoveryIssue(
                                id=f"unresponsive:{record.id}",
                                code="unresponsive",
                                severity="warning",
                                title=f"{record.project_name} ne répond plus",
                                message=(
                                    f"Le processus est toujours présent sur le port {record.port}, "
                                    "mais le site n'a pas répondu à deux vérifications HTTP."
                                ),
                                action="restart_server",
                                action_label="Relancer",
                                server_id=record.id,
                                project_name=record.project_name,
                                project_path=record.project_path,
                                port=record.port,
                            )
                        )
                else:
                    self._http_failures.pop(record.id, None)
                    record.status = "running"
                    self._clear_current_server_issues(record.id)
                survivors[record.id] = record
            with self._state_lock:
                changed = False
                for server_id, original in snapshot.items():
                    if self._active.get(server_id) is not original:
                        continue
                    survivor = survivors.get(server_id)
                    if survivor is None:
                        self._active.pop(server_id, None)
                        self._processes.pop(server_id, None)
                        self._http_failures.pop(server_id, None)
                        changed = True
                    else:
                        self._active[server_id] = survivor
                        changed = (
                            previous_statuses.get(server_id) != survivor.status
                            or previous_markers.get(server_id)
                            != survivor.process_start_marker
                            or changed
                        )
                self._last_health_check_at = utc_now()
                if changed:
                    self._persist()
            return self.active_servers

    def _forget_server(self, server_id: str) -> None:
        with self._state_lock:
            self._processes.pop(server_id, None)
            self._active.pop(server_id, None)
            self._clear_current_server_issues(server_id)
            self._persist()

    def _remember_recovery_issue(self, issue: RecoveryIssue) -> None:
        with self._state_lock:
            if issue.id in self._recovery_issues:
                return
            self._recovery_issues[issue.id] = issue
            self._persist_recovery()

    def _remember_stale_record(self, record: ServerRecord) -> None:
        port_reused = self._port_is_listening(record.port)
        self._remember_recovery_issue(
            RecoveryIssue(
                id=(
                    f"port-reused:{record.id}"
                    if port_reused
                    else f"stale-registration:{record.id}"
                ),
                code="port_reused" if port_reused else "stale_registration",
                severity="warning" if port_reused else "info",
                title=(
                    f"Port {record.port} utilisé par une autre application"
                    if port_reused
                    else f"{record.project_name} n'était plus actif"
                ),
                message=(
                    "L'ancien processus ServerPilot a disparu, mais son port répond "
                    "encore. L'enregistrement a été retiré sans arrêter le processus "
                    "inconnu. Un nouveau lancement choisira un autre port."
                    if port_reused
                    else (
                        "L'ancien processus n'existe plus. Son enregistrement a été "
                        "retiré automatiquement de la liste des sites actifs."
                    )
                ),
                action="restart_project" if port_reused else "dismiss",
                action_label="Relancer ailleurs" if port_reused else "Masquer",
                server_id=record.id,
                project_name=record.project_name,
                project_path=record.project_path,
                port=record.port,
                resolved_automatically=True,
            )
        )

    def _remember_identity_issue(
        self,
        record: ServerRecord,
        *,
        foreign: bool,
    ) -> None:
        self._remember_recovery_issue(
            RecoveryIssue(
                id=(
                    f"identity-mismatch:{record.id}"
                    if foreign
                    else f"identity-unverified:{record.id}"
                ),
                code="identity_mismatch" if foreign else "identity_unverified",
                severity="error" if foreign else "warning",
                title=(
                    f"Le processus de {record.project_name} a changé"
                    if foreign
                    else f"Identité de {record.project_name} à revérifier"
                ),
                message=(
                    "Le PID enregistré appartient maintenant à un autre processus. "
                    "ServerPilot a retiré l'enregistrement sans envoyer de signal."
                    if foreign
                    else (
                        "macOS n'a pas permis de vérifier temporairement l'identité du "
                        "processus. Le serveur reste enregistré et aucun signal n'a été envoyé."
                    )
                ),
                action="restart_project" if foreign else "dismiss",
                action_label="Relancer ailleurs" if foreign else "Masquer",
                server_id=record.id,
                project_name=record.project_name,
                project_path=record.project_path,
                port=record.port,
                resolved_automatically=foreign,
            )
        )

    def _clear_current_server_issues(self, server_id: str) -> None:
        active_codes = {
            "unresponsive",
            "project_missing",
            "port_ownership_lost",
            "identity_unverified",
        }
        with self._state_lock:
            changed = False
            for issue_id, issue in list(self._recovery_issues.items()):
                if issue.server_id == server_id and issue.code in active_codes:
                    self._recovery_issues.pop(issue_id, None)
                    changed = True
            if changed:
                self._persist_recovery()

    def _clear_recovery_for_project(self, project_path: str | Path) -> None:
        selected = str(Path(project_path).expanduser().resolve())
        with self._state_lock:
            changed = False
            for issue_id, issue in list(self._recovery_issues.items()):
                if not issue.project_path:
                    continue
                try:
                    issue_path = str(Path(issue.project_path).expanduser().resolve())
                except OSError:
                    issue_path = str(Path(issue.project_path).expanduser())
                if issue_path == selected:
                    self._recovery_issues.pop(issue_id, None)
                    changed = True
            if changed:
                self._persist_recovery()

    def _persist_recovery(self) -> None:
        saver = getattr(self.store, "save_recovery_issues", None)
        if not callable(saver):
            return
        try:
            saver(list(self._recovery_issues.values()))
        except OSError:
            return

    def _signal_record(
        self,
        record: ServerRecord,
        process: subprocess.Popen | None,
        signal_number: int,
    ) -> None:
        if process is not None:
            if process.poll() is not None or process.pid != record.pid:
                return
        if self._pid_identity_state(record) != "owned":
            return
        pid = record.pid
        try:
            os.killpg(pid, signal_number)
        except (ProcessLookupError, PermissionError):
            return

    def _server_command(
        self,
        serve_path: Path,
        port: int,
        token: str,
        spa_fallback: bool = False,
    ) -> list[str]:
        if getattr(sys, "frozen", False):
            command = [
                sys.executable,
                "--serve",
                str(serve_path),
                str(port),
                "--server-id",
                token,
            ]
        else:
            command = [
                sys.executable,
                "-m",
                "serverpilot_local.app",
                "--serve",
                str(serve_path),
                str(port),
                "--server-id",
                token,
            ]
        if spa_fallback:
            command.append("--spa-fallback")
        return command

    @staticmethod
    def _child_environment(port: int | None = None) -> dict[str, str]:
        environment = os.environ.copy()
        # Lancée depuis le Finder, l'app hérite d'un PATH minimal : « npm run »
        # ne trouverait pas « node ». On ajoute les emplacements Homebrew usuels.
        path_parts = [part for part in environment.get("PATH", "").split(os.pathsep) if part]
        for extra in ("/opt/homebrew/bin", "/usr/local/bin"):
            if extra not in path_parts:
                path_parts.append(extra)
        environment["PATH"] = os.pathsep.join(path_parts or ["/usr/bin", "/bin"])
        if port is not None:
            # Beaucoup de serveurs Node lisent le port dans PORT
            # (« listen(process.env.PORT || 4173) ») plutôt qu'en argument.
            environment["PORT"] = str(int(port))
            environment.setdefault("HOST", "127.0.0.1")
        if not getattr(sys, "frozen", False):
            project_root = str(Path(__file__).resolve().parents[2])
            existing = environment.get("PYTHONPATH", "")
            environment["PYTHONPATH"] = (
                project_root if not existing else project_root + os.pathsep + existing
            )
        return environment

    def _persist(self) -> None:
        self.store.save_active(self.active_servers)

    def _project_alias(self, project_path: str | Path) -> str:
        selected = str(Path(project_path).expanduser().resolve())
        try:
            entries = self.store.list_projects()
        except Exception:
            entries = []
        for entry in entries:
            raw_path = str(entry.get("projectPath") or entry.get("project_path") or "")
            if raw_path and str(Path(raw_path).expanduser().resolve()) == selected:
                alias = str(entry.get("localAlias") or entry.get("local_alias") or "")
                if alias:
                    return slugify_localhost_alias(alias)
        return slugify_localhost_alias(Path(selected).name)

    def _discover_owned_processes(self) -> list[ServerRecord]:
        """Recover identifiable ServerPilot children that are absent from the registry."""
        try:
            result = subprocess.run(
                ["ps", "-ax", "-o", "pid=,uid=,pgid=,command="],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return []
        if result.returncode != 0:
            return []
        try:
            history = list(self.store.list_projects())
        except Exception:
            history = []
        records: list[ServerRecord] = []
        for line in result.stdout.splitlines():
            fields = line.strip().split(None, 3)
            if len(fields) != 4:
                continue
            try:
                pid, uid, process_group = (int(fields[index]) for index in range(3))
            except ValueError:
                continue
            if uid != os.getuid() or pid <= 0 or process_group != pid:
                continue
            try:
                arguments = shlex.split(fields[3])
            except ValueError:
                continue
            record = self._record_from_process_arguments(
                pid,
                arguments,
                history,
            )
            if record is not None:
                records.append(record)
        return records

    def _discover_and_attach_owned_processes(
        self,
        cancel_event: threading.Event | None,
    ) -> None:
        with self._state_lock:
            if not self._orphan_discovery_pending:
                return
            if cancel_event is not None and cancel_event.is_set():
                return
            self._orphan_discovery_pending = False
        discovered = self._discover_owned_processes()
        if cancel_event is not None and cancel_event.is_set():
            with self._state_lock:
                self._orphan_discovery_pending = True
            return
        attached = False
        with self._state_lock:
            for record in discovered:
                if record.id in self._active or any(
                    current.pid == record.pid for current in self._active.values()
                ):
                    continue
                self._active[record.id] = record
                issue = RecoveryIssue(
                    id=f"server-reattached:{record.id}",
                    code="server_reattached",
                    severity="info",
                    title=f"{record.project_name} a été retrouvé",
                    message=(
                        "Un processus ServerPilot valide tournait encore sur ce Mac. "
                        "Il a été rattaché automatiquement à la liste des sites actifs."
                    ),
                    action="dismiss",
                    action_label="Masquer",
                    server_id=record.id,
                    project_name=record.project_name,
                    project_path=record.project_path,
                    port=record.port,
                    resolved_automatically=True,
                )
                self._recovery_issues.setdefault(issue.id, issue)
                attached = True
        if attached:
            self._persist()
            self._persist_recovery()

    def _record_from_process_arguments(
        self,
        pid: int,
        arguments: list[str],
        history: list[dict],
    ) -> ServerRecord | None:
        if not arguments:
            return None
        try:
            if Path(arguments[0]).expanduser().resolve() != Path(sys.executable).resolve():
                return None
        except OSError:
            return None
        try:
            token = self._argument_value(arguments, "--server-id")
        except ValueError:
            return None
        if not token.startswith("serverpilot-"):
            return None
        server_id = token.removeprefix("serverpilot-")
        if not server_id or token != f"serverpilot-{server_id}":
            return None
        is_dynamic = "--supervise" in arguments
        is_static = "--serve" in arguments
        if is_dynamic == is_static:
            return None
        try:
            if is_dynamic:
                working_directory = Path(
                    self._argument_value(arguments, "--supervisor-cwd")
                ).expanduser().resolve()
                log_path = Path(
                    self._argument_value(arguments, "--supervisor-log")
                ).expanduser().resolve()
                port = int(self._argument_value(arguments, "--supervisor-port"))
                serve_path = working_directory
            else:
                serve_index = arguments.index("--serve")
                serve_path = Path(arguments[serve_index + 1]).expanduser().resolve()
                port = int(arguments[serve_index + 2])
                working_directory = serve_path
                log_path = Path()
        except (IndexError, OSError, ValueError):
            return None
        if not 1024 <= port <= 65535:
            return None
        entry = next(
            (
                item
                for item in history
                if self._history_matches_process(item, serve_path, port)
            ),
            {},
        )
        project_path = Path(
            str(entry.get("projectPath") or entry.get("project_path") or "")
        ).expanduser()
        if not str(project_path) or str(project_path) == ".":
            if is_dynamic and log_path.name:
                try:
                    project_path = log_path.parents[2]
                except IndexError:
                    project_path = working_directory
            elif serve_path.name in {"dist", "build", "public", "out"}:
                project_path = serve_path.parent
            else:
                project_path = serve_path
        project_path = project_path.resolve()
        if not log_path.name:
            log_path = (
                project_path / ".serverpilot" / "logs" / f"{server_id}.log"
            )
        alias_slug = str(entry.get("localAlias") or "") or self._project_alias(
            project_path
        )
        profile = None
        if is_dynamic:
            try:
                profile = self.store.load_launch_profile(project_path)
            except Exception:
                profile = None
        return ServerRecord(
            id=server_id,
            project_name=str(
                entry.get("displayName")
                or entry.get("projectName")
                or project_path.name
                or "Projet retrouvé"
            ),
            project_path=str(project_path),
            serve_path=str(serve_path),
            port=port,
            url=(
                f"http://localhost:{port}"
                if is_dynamic
                else localhost_url(alias_slug, port)
            ),
            pid=pid,
            started_at=utc_now(),
            log_path=str(log_path),
            token=token,
            status="checking",
            server_type=(
                "development-server" if is_dynamic else "python-http-server"
            ),
            project_type=str(entry.get("projectType") or "Site statique"),
            spa_fallback="--spa-fallback" in arguments,
            launch_mode=(
                profile.mode.value
                if profile is not None
                else ("unknown" if is_dynamic else "static")
            ),
            command_argv=profile.command if profile is not None else (),
            working_directory=str(working_directory),
            requested_port=(
                profile.requested_port if profile is not None else port
            ),
            profile_id=profile.id if profile is not None else "",
            script_name=profile.script_name if profile is not None else "",
            custom_command=profile.custom if profile is not None else False,
            package_manager=profile.package_manager or "" if profile is not None else "",
            profile_label=profile.label if profile is not None else "",
            alias_slug=alias_slug,
            loopback_url=f"http://127.0.0.1:{port}",
            process_start_marker=self._process_start_marker(pid),
        )

    @staticmethod
    def _argument_value(arguments: list[str], name: str) -> str:
        index = arguments.index(name) + 1
        if index >= len(arguments):
            raise ValueError(f"Argument incomplet : {name}")
        return arguments[index]

    @staticmethod
    def _history_matches_process(
        entry: dict,
        serve_path: Path,
        port: int,
    ) -> bool:
        raw_serve_path = str(entry.get("servePath") or "")
        if raw_serve_path:
            try:
                return Path(raw_serve_path).expanduser().resolve() == serve_path
            except OSError:
                return False
        try:
            return int(entry.get("lastPort") or 0) == port
        except (TypeError, ValueError):
            return False

    def _upgrade_active_aliases(self) -> None:
        changed = False
        for record in self._active.values():
            if not record.loopback_url:
                record.loopback_url = f"http://127.0.0.1:{record.port}"
                changed = True
            if not record.alias_slug:
                record.alias_slug = self._project_alias(record.project_path)
                changed = True
            if record.server_type != "development-server":
                alias_url = localhost_url(record.alias_slug, record.port)
                if record.url != alias_url:
                    record.url = alias_url
                    changed = True
        if changed:
            try:
                self._persist()
            except OSError:
                # Retry the alias migration on a later writable launch.
                pass

    def _wait_until_ready(
        self,
        record: ServerRecord,
        process: subprocess.Popen,
        timeout: float = 4.0,
        cancel_event: threading.Event | None = None,
        require_port_owner: bool = False,
    ) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if process.poll() is not None:
                return False
            if cancel_event is not None and cancel_event.is_set():
                return False
            if self._record_http_responds(record) and (
                not require_port_owner
                or self._port_owned_by_process_group(record.port, process.pid)
            ):
                return True
            time.sleep(0.08)
        return False

    def _record_is_live(self, record: ServerRecord) -> bool:
        return self._record_process_alive(record) and self._record_http_responds(record)

    def _record_http_responds(self, record: ServerRecord) -> bool:
        dynamic = record.server_type == "development-server"
        if dynamic:
            return self._http_responds(
                record.port,
                "",
                accept_client_errors=True,
            )
        return self._http_responds(record.port, record.token)

    def _record_process_alive(self, record: ServerRecord) -> bool:
        return self._record_process_state(record) == "owned"

    def _record_process_state(self, record: ServerRecord) -> str:
        process = self._processes.get(record.id)
        if process is not None and process.poll() is not None:
            return "missing"
        return self._pid_identity_state(record)

    def _pid_matches_token(self, record: ServerRecord) -> bool:
        return self._pid_identity_state(record) == "owned"

    def _pid_identity_state(self, record: ServerRecord) -> str:
        if record.pid <= 0 or record.token != f"serverpilot-{record.id}":
            return "foreign"
        if not self._pid_exists(record.pid):
            return "missing"
        try:
            if os.getpgid(record.pid) != record.pid:
                return "foreign"
        except ProcessLookupError:
            return "missing"
        except (OSError, PermissionError):
            return "unknown"
        try:
            owner = subprocess.run(
                ["ps", "-p", str(record.pid), "-o", "uid="],
                capture_output=True,
                text=True,
                timeout=1,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return "unknown"
        if owner.returncode != 0:
            return "unknown" if self._pid_exists(record.pid) else "missing"
        try:
            if int(owner.stdout.strip()) != os.getuid():
                return "foreign"
        except ValueError:
            return "unknown"
        marker = self._process_start_marker(record.pid)
        if not marker:
            return "unknown" if self._pid_exists(record.pid) else "missing"
        if record.process_start_marker and record.process_start_marker != marker:
            return "foreign"
        if not record.process_start_marker:
            record.process_start_marker = marker
        try:
            result = subprocess.run(
                ["ps", "-p", str(record.pid), "-o", "command="],
                capture_output=True,
                text=True,
                timeout=1,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return "unknown"
        if result.returncode != 0:
            return "unknown" if self._pid_exists(record.pid) else "missing"
        try:
            arguments = shlex.split(result.stdout)
        except ValueError:
            return "unknown"
        if record.token not in arguments:
            return "foreign"
        expected_mode = (
            "--supervise"
            if record.server_type == "development-server"
            else "--serve"
        )
        if expected_mode not in arguments:
            return "foreign"
        if expected_mode == "--supervise":
            try:
                port_index = arguments.index("--supervisor-port") + 1
            except ValueError:
                return "foreign"
            if port_index >= len(arguments) or arguments[port_index] != str(record.port):
                return "foreign"
        return "owned"

    @staticmethod
    def _process_start_marker(pid: int) -> str:
        try:
            result = subprocess.run(
                ["ps", "-p", str(int(pid)), "-o", "lstart="],
                capture_output=True,
                text=True,
                timeout=1,
                check=False,
            )
        except (OSError, subprocess.SubprocessError, ValueError):
            return ""
        return " ".join(result.stdout.split()) if result.returncode == 0 else ""

    @staticmethod
    def _pid_exists(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    @staticmethod
    def _http_responds(
        port: int,
        expected_token: str = "",
        *,
        accept_client_errors: bool = False,
    ) -> bool:
        if not 1024 <= int(port) <= 65535:
            return False
        upper_bound = 500 if accept_client_errors else 400
        methods = ("HEAD", "GET")
        for method in methods:
            connection = http.client.HTTPConnection(
                "127.0.0.1", int(port), timeout=0.45
            )
            try:
                connection.request(method, "/")
                response = connection.getresponse()
                token = response.getheader("X-ServerPilot-Token", "")
                status = int(response.status)
                if method == "GET":
                    response.read(4096)
                if expected_token and token != expected_token:
                    return False
                if 200 <= status < upper_bound:
                    return True
                if method == "GET":
                    return False
            except (OSError, http.client.HTTPException):
                if method == "GET":
                    return False
            finally:
                connection.close()
        return False

    @staticmethod
    def _port_is_listening(port: int) -> bool:
        if not 1024 <= int(port) <= 65535:
            return False
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.25)
            return probe.connect_ex(("127.0.0.1", int(port))) == 0

    @staticmethod
    def _port_owned_by_process_group(port: int, process_group: int) -> bool:
        lsof = "/usr/sbin/lsof" if Path("/usr/sbin/lsof").is_file() else "lsof"
        try:
            result = subprocess.run(
                [lsof, "-nP", f"-iTCP:{int(port)}", "-sTCP:LISTEN", "-t"],
                capture_output=True,
                text=True,
                timeout=1,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        for raw_pid in result.stdout.splitlines():
            try:
                if os.getpgid(int(raw_pid.strip())) == int(process_group):
                    return True
            except (OSError, ValueError):
                continue
        return False

    def _wait_for_process(self, record: ServerRecord, timeout: float) -> bool:
        process = self._processes.get(record.id)
        if process is not None:
            try:
                process.wait(timeout=timeout)
                return True
            except subprocess.TimeoutExpired:
                return False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            identity = self._pid_identity_state(record)
            if identity in {"missing", "foreign"}:
                return True
            time.sleep(0.05)
        return self._pid_identity_state(record) in {"missing", "foreign"}

    @staticmethod
    def _tail(path: Path, lines: int = 12) -> str:
        try:
            return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
        except OSError:
            return ""

    @staticmethod
    def _rotate_log(path: Path, maximum_bytes: int = 5 * 1024 * 1024) -> None:
        try:
            if path.is_file() and path.stat().st_size >= maximum_bytes:
                path.replace(path.with_suffix(path.suffix + ".1"))
        except OSError:
            return
