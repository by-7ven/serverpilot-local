from __future__ import annotations

import json
from pathlib import Path
import threading

import pytest

from serverpilot_local.codex_protocol import CodexService
from serverpilot_local.core import project_analyzer
from serverpilot_local.core.manager import (
    PortExhaustedError,
    ServerManager,
    ServerStartError,
)
from serverpilot_local.core.models import (
    LaunchMode,
    LaunchProfile,
    ProjectTarget,
    ServerRecord,
    utc_now,
)
from serverpilot_local.core.store import AppStore


class FakeManager:
    def __init__(self, servers: list[ServerRecord] | None = None):
        self.active_servers = list(servers or [])
        self.started_profiles: list[LaunchProfile] = []
        self.stop_calls: list[str] = []

    def reconcile(self):
        return self.active_servers

    def _record_http_responds(self, server):
        return True

    def is_project_starting(self, project):
        return False

    def start_profile(self, profile, preferred_port=None):
        self.started_profiles.append(profile)
        raise AssertionError("Le lancement ne devait pas être exécuté.")

    def stop(self, server_id):
        self.stop_calls.append(server_id)
        self.active_servers = [
            server for server in self.active_servers if server.id != server_id
        ]
        return True


def record_for(project: Path, log_path: Path) -> ServerRecord:
    return ServerRecord(
        id="server-1",
        project_name=project.name,
        project_path=str(project),
        serve_path=str(project),
        port=4190,
        url="http://localhost:4190",
        pid=1234,
        started_at=utc_now(),
        log_path=str(log_path),
        token="serverpilot-secret-token",
    )


def test_unknown_command_uses_the_versioned_error_contract(tmp_path: Path) -> None:
    service = CodexService(FakeManager(), AppStore(tmp_path / "data"))

    response = service.execute({"command": "destroy", "requestId": "request-1"})

    assert response["schemaVersion"] == "1.0"
    assert response["requestId"] == "request-1"
    assert response["ok"] is False
    assert response["error"]["code"] == "UNKNOWN_COMMAND"
    assert response["error"]["exitCode"] == 2


def test_shutdown_rejects_new_mutating_commands(tmp_path: Path) -> None:
    service = CodexService(FakeManager(), AppStore(tmp_path / "data"))

    service.begin_shutdown()
    response = service.execute({"command": "list", "requestId": "after-shutdown"})

    assert response["ok"] is False
    assert response["error"]["code"] == "SHUTTING_DOWN"
    assert service.execute({"command": "ping", "requestId": "probe"})["ok"] is True


def test_retried_side_effect_uses_the_cached_response(tmp_path: Path) -> None:
    project = tmp_path / "site"
    project.mkdir()
    logs = project / ".serverpilot" / "logs"
    logs.mkdir(parents=True)
    manager = FakeManager([record_for(project, logs / "server.log")])
    service = CodexService(manager, AppStore(tmp_path / "data"))
    request = {
        "command": "stop",
        "server": "server-1",
        "requestId": "same-request",
    }

    first = service.execute(request)
    second = service.execute(request)
    conflict = service.execute(
        {"command": "list", "requestId": "same-request"}
    )

    assert first == second
    assert first["ok"] is True
    assert manager.active_servers == []
    assert conflict["error"]["code"] == "REQUEST_ID_CONFLICT"


def test_same_request_id_and_command_cannot_change_target(tmp_path: Path) -> None:
    first_project = tmp_path / "first"
    second_project = tmp_path / "second"
    first_project.mkdir()
    second_project.mkdir()
    manager = FakeManager(
        [
            record_for(first_project, first_project / "server.log"),
            ServerRecord(
                **{
                    **record_for(second_project, second_project / "server.log").__dict__,
                    "id": "server-2",
                }
            ),
        ]
    )
    service = CodexService(manager, AppStore(tmp_path / "data"))

    first = service.execute(
        {"command": "stop", "server": "server-1", "requestId": "same-stop"}
    )
    conflict = service.execute(
        {"command": "stop", "server": "server-2", "requestId": "same-stop"}
    )

    assert first["ok"] is True
    assert conflict["error"]["code"] == "REQUEST_ID_CONFLICT"
    assert [server.id for server in manager.active_servers] == ["server-2"]


def test_request_id_too_long_is_rejected_without_replacement(tmp_path: Path) -> None:
    response = CodexService(FakeManager(), AppStore(tmp_path / "data")).execute(
        {"command": "list", "requestId": "x" * 129}
    )

    assert response["error"]["code"] == "INVALID_REQUEST_ID"
    assert response["requestId"] == "x" * 128


def test_add_is_idempotent_and_inspect_returns_public_analysis(tmp_path: Path) -> None:
    project = tmp_path / "mon site"
    project.mkdir()
    (project / "index.html").write_text("<h1>Bonjour</h1>", encoding="utf-8")
    store = AppStore(tmp_path / "data")
    service = CodexService(FakeManager(), store)

    first = service.execute({"command": "add", "project": str(project)})
    second = service.execute({"command": "add", "project": str(project)})
    inspected = service.execute({"command": "inspect", "project": str(project)})

    assert first["data"]["added"] is True
    assert second["data"]["added"] is False
    assert len(store.library) == 1
    assert inspected["data"]["project"]["state"] == "ready"
    assert inspected["data"]["project"]["projectPath"] == str(project.resolve())


def test_missing_dependencies_require_consent_without_starting(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project = tmp_path / "vite-app"
    project.mkdir()
    (project / "package.json").write_text(
        json.dumps(
            {
                "scripts": {"dev": "vite --dangerous-text"},
                "devDependencies": {"vite": "latest"},
            }
        ),
        encoding="utf-8",
    )
    (project / "package-lock.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        project_analyzer,
        "_resolve_executable",
        lambda name: f"/usr/local/bin/{name}",
    )
    manager = FakeManager()
    service = CodexService(manager, AppStore(tmp_path / "data"))

    response = service.execute({"command": "start", "project": str(project)})

    assert response["ok"] is False
    assert response["error"]["code"] == "CONSENT_REQUIRED"
    assert response["error"]["exitCode"] == 5
    assert response["error"]["details"]["action"] == "dependencies"
    assert manager.started_profiles == []
    assert "--dangerous-text" not in json.dumps(response)


def test_public_models_and_logs_never_expose_internal_identity(
    tmp_path: Path,
) -> None:
    project = tmp_path / "site"
    logs = project / ".serverpilot" / "logs"
    logs.mkdir(parents=True)
    log_path = logs / "server.log"
    log_path.write_text(
        "serveur prêt\nAPI_KEY=very-secret\n"
        "Authorization: Bearer still-secret\n"
        "https://user:pass@example.test/path\n"
        "AWS_SECRET_ACCESS_KEY=cloud-secret\n"
        '{"token":"json-secret"}\n'
        "postgres://database:password@localhost/app\n",
        encoding="utf-8",
    )
    server = record_for(project, log_path)
    service = CodexService(FakeManager([server]), AppStore(tmp_path / "data"))

    status = service.execute({"command": "status", "server": server.id})
    log_response = service.execute(
        {"command": "logs", "server": server.id, "tail": 20}
    )

    serialized_status = json.dumps(status)
    assert "serverpilot-secret-token" not in serialized_status
    assert '"pid"' not in serialized_status
    assert '"log_path"' not in serialized_status
    assert "very-secret" not in log_response["data"]["text"]
    assert "still-secret" not in log_response["data"]["text"]
    assert "user:pass" not in log_response["data"]["text"]
    assert "cloud-secret" not in log_response["data"]["text"]
    assert "json-secret" not in log_response["data"]["text"]
    assert "database:password" not in log_response["data"]["text"]
    assert "<masqué>" in log_response["data"]["text"]


def test_changing_the_mode_of_an_active_project_requires_consent(
    tmp_path: Path,
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    logs = project / ".serverpilot" / "logs"
    logs.mkdir(parents=True)
    server = record_for(project, logs / "server.log")
    service = CodexService(FakeManager([server]), AppStore(tmp_path / "data"))

    response = service.execute(
        {"command": "start", "project": str(project), "mode": "dev"}
    )

    assert response["ok"] is False
    assert response["error"]["code"] == "CONSENT_REQUIRED"
    assert response["error"]["details"]["action"] == "replace_active"


def test_all_profiles_hide_argv_from_public_serialization(tmp_path: Path) -> None:
    profile = LaunchProfile(
        id="custom",
        mode=LaunchMode.CUSTOM,
        label="Commande personnalisée",
        project_path=tmp_path,
        working_directory=tmp_path,
        command=("node", "server.js", "--port", "{port}"),
        custom=True,
    )

    public = profile.to_public_dict()

    assert public["custom"] is True
    assert "command" not in public

    generated = LaunchProfile(
        id="generated",
        mode=LaunchMode.DEVELOPMENT,
        label="Développement",
        project_path=tmp_path,
        working_directory=tmp_path,
        command=("npm", "run", "dev", "--", "--port", "{port}"),
        custom=False,
    )
    assert "command" not in generated.to_public_dict()


def test_log_directory_symlink_is_rejected(tmp_path: Path) -> None:
    project = tmp_path / "site"
    project.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    log_path = external / "server.log"
    log_path.write_text("PRIVATE_TOKEN=do-not-read", encoding="utf-8")
    (project / ".serverpilot").mkdir()
    (project / ".serverpilot" / "logs").symlink_to(external, target_is_directory=True)
    service = CodexService(
        FakeManager([record_for(project, log_path)]), AppStore(tmp_path / "data")
    )

    response = service.execute({"command": "logs", "server": "server-1"})

    assert response["error"]["code"] == "LOG_UNAVAILABLE"
    assert response["error"]["exitCode"] == 6


def test_restart_checks_dependencies_before_stopping(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "vite-app"
    project.mkdir()
    (project / "package.json").write_text(
        json.dumps({"scripts": {"dev": "vite"}, "devDependencies": {"vite": "latest"}}),
        encoding="utf-8",
    )
    (project / "package-lock.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(project_analyzer, "_resolve_executable", lambda name: name)
    server = record_for(project, project / ".serverpilot" / "logs" / "server.log")
    server.launch_mode = "dev"
    manager = FakeManager([server])
    service = CodexService(manager, AppStore(tmp_path / "data"))

    response = service.execute({"command": "restart", "server": server.id})

    assert response["error"]["code"] == "CONSENT_REQUIRED"
    assert manager.stop_calls == []
    assert manager.active_servers == [server]


def test_list_is_paginated_and_tolerates_old_invalid_ports(tmp_path: Path) -> None:
    store = AppStore(tmp_path / "data")
    for index in range(55):
        project = tmp_path / f"project-{index}"
        project.mkdir()
        store.add_project(project)
    entries = store.library
    entries[0]["lastPort"] = "corrompu"
    store._atomic_write(store.history_path, entries)
    service = CodexService(FakeManager(), store)

    first = service.execute({"command": "list", "limit": 50})
    second = service.execute({"command": "list", "limit": 50, "cursor": 50})

    assert len(first["data"]["projects"]) == 50
    assert first["data"]["pagination"]["nextCursor"] == 50
    assert len(second["data"]["projects"]) == 5
    assert first["data"]["projects"][0]["lastPort"] is None


def test_port_exhaustion_has_a_stable_error_code(tmp_path: Path) -> None:
    project = tmp_path / "site"
    project.mkdir()
    (project / "index.html").write_text("ok", encoding="utf-8")

    class ExhaustedManager(FakeManager):
        def start_target(self, target, preferred_port=None):
            raise PortExhaustedError("aucun port")

    response = CodexService(
        ExhaustedManager(), AppStore(tmp_path / "data")
    ).execute({"command": "start", "project": str(project)})

    assert response["error"]["code"] == "PORT_EXHAUSTED"


def test_static_site_full_codex_lifecycle(tmp_path: Path) -> None:
    project = tmp_path / "site statique"
    project.mkdir()
    (project / "index.html").write_text("<h1>Codex</h1>", encoding="utf-8")
    store = AppStore(tmp_path / "data")
    manager = ServerManager(store)
    service = CodexService(manager, store)

    started = service.execute(
        {"command": "start", "project": str(project), "port": 43150}
    )
    try:
        assert started["ok"] is True
        assert started["data"]["server"]["httpAvailable"] is True
        assert started["data"]["server"]["url"].startswith("http://127.0.0.1:")
        assert started["data"]["server"]["browserUrl"].startswith(
            "http://site-statique.localhost:"
        )
        assert started["data"]["server"]["loopbackUrl"].startswith(
            "http://127.0.0.1:"
        )
        status = service.execute({"command": "status", "project": str(project)})
        assert status["ok"] is True
        assert status["data"]["server"]["serverId"] == started["data"]["server"]["serverId"]
    finally:
        stopped = service.execute({"command": "stop", "project": str(project)})
        assert stopped["ok"] is True
        assert manager.active_servers == []


def test_static_and_dynamic_launches_share_the_same_project_reservation(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    target = ProjectTarget(project, project, "Test")
    manager = ServerManager(AppStore(tmp_path / "data"))
    entered = threading.Event()
    release = threading.Event()

    def slow_start(_target, _port=None):
        entered.set()
        release.wait(2)
        raise ServerStartError("arrêt du test")

    monkeypatch.setattr(manager, "_start_target_claimed", slow_start)
    worker = threading.Thread(target=lambda: _ignore_start_error(manager, target))
    worker.start()
    assert entered.wait(1)
    try:
        with pytest.raises(ServerStartError, match="déjà en cours"):
            manager.start_target(target)
    finally:
        release.set()
        worker.join(timeout=2)


def _ignore_start_error(manager: ServerManager, target: ProjectTarget) -> None:
    try:
        manager.start_target(target)
    except ServerStartError:
        pass
