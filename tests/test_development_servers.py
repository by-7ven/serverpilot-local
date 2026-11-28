import json
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from serverpilot_local.core import project_analyzer
from serverpilot_local.core.manager import ServerManager, ServerStartError
from serverpilot_local.core.models import LaunchMode, LaunchProfile, ServerRecord, utc_now
from serverpilot_local.core.process_supervisor import BoundedLog
from serverpilot_local.core.project_analyzer import analyze_project
from serverpilot_local.core.store import AppStore


def write_package(project: Path, manager: str, scripts: dict[str, str]) -> None:
    (project / "package.json").write_text(
        json.dumps(
            {
                "packageManager": f"{manager}@1.0.0",
                "scripts": scripts,
                "devDependencies": {"vite": "1"},
            }
        ),
        encoding="utf-8",
    )


@pytest.mark.parametrize(
    ("manager", "expected_prefix"),
    [
        ("npm", ("/outils/npm", "run", "dev")),
        ("pnpm", ("/outils/pnpm", "run", "dev")),
        ("yarn", ("/outils/yarn", "dev")),
        ("bun", ("/outils/bun", "run", "dev")),
    ],
)
def test_analyzer_builds_fixed_profiles_without_executing_script_text(
    tmp_path: Path,
    monkeypatch,
    manager: str,
    expected_prefix: tuple[str, ...],
) -> None:
    write_package(
        tmp_path,
        manager,
        {
            "dev": "texte arbitraire du projet; ne jamais exécuter",
            "start": "autre texte ignoré",
            "preview": "encore ignoré",
        },
    )
    (tmp_path / "node_modules").mkdir()
    monkeypatch.setattr(project_analyzer, "_resolve_executable", lambda name: f"/outils/{name}")

    analysis = analyze_project(tmp_path)

    assert [profile.mode for profile in analysis.launch_profiles] == [
        LaunchMode.DEVELOPMENT,
        LaunchMode.START,
        LaunchMode.PREVIEW,
    ]
    assert analysis.launch_profiles[0].command[: len(expected_prefix)] == expected_prefix
    assert "{port}" in analysis.launch_profiles[0].command
    assert all("texte" not in argument for profile in analysis.launch_profiles for argument in profile.command)


def test_unknown_static_framework_can_still_expose_next_profile(
    tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    (tmp_path / "package.json").write_text(
        json.dumps(
            {
                "scripts": {"dev": "next dev"},
                "dependencies": {"next": "1"},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(project_analyzer, "_resolve_executable", lambda name: "/outils/npm")

    analysis = analyze_project(tmp_path)

    assert analysis.launch_profiles[0].project_type == "Next.js"
    assert analysis.launch_profiles[0].command[-4:] == (
        "-H",
        "127.0.0.1",
        "-p",
        "{port}",
    )


def test_custom_profile_requires_and_materializes_port(tmp_path: Path) -> None:
    profile = LaunchProfile(
        id="custom",
        mode=LaunchMode.CUSTOM,
        label="Commande personnalisée",
        project_path=tmp_path,
        working_directory=tmp_path,
        command=("outil", "--port={port}"),
        custom=True,
    )
    assert profile.materialize_command(43123) == ("outil", "--port=43123")
    with pytest.raises(ValueError, match="marqueur"):
        LaunchProfile(
            id="bad",
            mode=LaunchMode.CUSTOM,
            label="Commande personnalisée",
            project_path=tmp_path,
            working_directory=tmp_path,
            command=("outil", "sans-port"),
            custom=True,
        )


@pytest.mark.parametrize(
    "command",
    [
        ("sh", "-c", "serve --port {port}"),
        ("tool", "--token", "secret", "--port", "{port}"),
        ("tool", "https://user:password@example.test", "--port", "{port}"),
    ],
)
def test_custom_profile_rejects_shells_and_persisted_secrets(
    tmp_path: Path, command: tuple[str, ...]
) -> None:
    with pytest.raises(ValueError):
        LaunchProfile(
            id="unsafe",
            mode=LaunchMode.CUSTOM,
            label="Commande personnalisée",
            project_path=tmp_path,
            working_directory=tmp_path,
            command=command,
            custom=True,
        )


def test_active_record_rejects_a_string_command_argv(tmp_path: Path) -> None:
    payload = ServerRecord(
        id="invalid",
        project_name="site",
        project_path=str(tmp_path),
        serve_path=str(tmp_path),
        port=4174,
        url="http://localhost:4174",
        pid=123,
        started_at=utc_now(),
        log_path="",
        token="serverpilot-invalid",
    ).to_dict()
    payload["command_argv"] = "npm run dev"
    with pytest.raises(ValueError, match="liste d'arguments"):
        ServerRecord.from_dict(payload)


def test_port_owner_must_share_the_supervisor_process_group(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, "8123\n"),
    )
    monkeypatch.setattr(os, "getpgid", lambda pid: 9000)
    assert not ServerManager._port_owned_by_process_group(4174, 8000)
    monkeypatch.setattr(os, "getpgid", lambda pid: 8000)
    assert ServerManager._port_owned_by_process_group(4174, 8000)


def dynamic_profile(project: Path, script: Path, *extra: str) -> LaunchProfile:
    return LaunchProfile(
        id="test-dev",
        mode=LaunchMode.DEVELOPMENT,
        label="Serveur de développement",
        project_path=project.resolve(),
        working_directory=project.resolve(),
        command=(sys.executable, str(script), "{port}", *extra),
        requested_port=44000,
        project_type="Serveur de test",
        custom=True,
    )


def test_dynamic_start_retries_a_confirmed_port_collision(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    script = tmp_path / "unused.py"
    profile = dynamic_profile(project, script)
    manager = ServerManager(AppStore(tmp_path / "data"))
    requested_ports: list[int] = []

    def start_once(profile, preferred_port, **kwargs):
        requested_ports.append(preferred_port)
        if len(requested_ports) == 1:
            raise ServerStartError("EADDRINUSE: address already in use")
        return SimpleNamespace(port=preferred_port)

    monkeypatch.setattr(manager, "_start_profile_claimed", start_once)
    monkeypatch.setattr(manager, "find_available_port", lambda start: start + 1)

    server = manager.start_profile(profile, preferred_port=44000)

    assert server.port == 44002
    assert requested_ports == [44000, 44002]


def write_dynamic_server(project: Path) -> Path:
    script = project / "dev_server.py"
    script.write_text(
        """from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys

port = int(sys.argv[1])
if len(sys.argv) > 2:
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
    Path(sys.argv[2]).write_text(str(child.pid), encoding='utf-8')

class Handler(BaseHTTPRequestHandler):
    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'ok')
    def log_message(self, *args):
        pass

ThreadingHTTPServer(('127.0.0.1', port), Handler).serve_forever()
""",
        encoding="utf-8",
    )
    return script


def process_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_dynamic_server_uses_free_port_restores_and_stops_process_group(
    tmp_path: Path,
) -> None:
    project = tmp_path / "dynamic"
    project.mkdir()
    child_pid_path = project / "child.pid"
    script = write_dynamic_server(project)
    store = AppStore(tmp_path / "data")
    manager = ServerManager(store)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    occupied = int(listener.getsockname()[1])
    profile = dynamic_profile(project, script, str(child_pid_path))

    try:
        server = manager.start_profile(profile, preferred_port=occupied, readiness_timeout=5)
        assert server.port != occupied
        assert server.url == f"http://localhost:{server.port}"
        assert server.status == "running"
        persisted_profile = store.load_launch_profile(project)
        assert persisted_profile is not None
        assert persisted_profile.command == profile.command
        assert persisted_profile.requested_port == occupied
        assert persisted_profile.label == profile.label
        deadline = time.monotonic() + 2
        while not child_pid_path.is_file() and time.monotonic() < deadline:
            time.sleep(0.02)
        child_pid = int(child_pid_path.read_text(encoding="utf-8"))

        restored = ServerManager(store)
        assert [record.id for record in restored.active_servers] == [server.id]
        assert restored.active_servers[0].status == "running"
        assert restored.stop(server.id)
        deadline = time.monotonic() + 2
        while process_exists(child_pid) and time.monotonic() < deadline:
            time.sleep(0.03)
        assert not process_exists(child_pid)
    finally:
        listener.close()
        manager.reconcile()
        manager.stop_all()


def test_failed_dynamic_command_persists_neither_server_nor_profile(tmp_path: Path) -> None:
    project = tmp_path / "failure"
    project.mkdir()
    script = project / "fail.py"
    script.write_text("raise SystemExit(7)\n", encoding="utf-8")
    store = AppStore(tmp_path / "data")
    manager = ServerManager(store)

    with pytest.raises(ServerStartError, match="code 7"):
        manager.start_profile(dynamic_profile(project, script), readiness_timeout=2)

    assert manager.active_servers == []
    assert store.load_active() == []
    assert store.load_launch_profile(project) is None
    assert store.history == []


def test_cancelled_dynamic_start_is_stopped_and_not_persisted(tmp_path: Path) -> None:
    project = tmp_path / "cancelled"
    project.mkdir()
    script = project / "slow.py"
    script.write_text("import time; time.sleep(60)\n", encoding="utf-8")
    store = AppStore(tmp_path / "data")
    manager = ServerManager(store)
    cancelled = threading.Event()
    cancelled.set()
    logs: list[str] = []

    with pytest.raises(ServerStartError, match="annulé"):
        manager.start_profile(
            dynamic_profile(project, script),
            readiness_timeout=2,
            cancel_event=cancelled,
            progress_callback=logs.append,
        )

    assert logs and Path(logs[0]).parent.name == "logs"
    assert manager.active_servers == []
    assert store.load_launch_profile(project) is None


def test_http_service_from_another_process_group_cannot_fake_readiness(
    tmp_path: Path,
) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_HEAD(self):
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_args):
            pass

    impostor = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = int(impostor.server_address[1])
    thread = threading.Thread(target=impostor.serve_forever, daemon=True)
    thread.start()
    project = tmp_path / "impostor"
    project.mkdir()
    script = project / "slow.py"
    script.write_text("import time; time.sleep(60)\n", encoding="utf-8")
    manager = ServerManager(AppStore(tmp_path / "data"))
    manager.find_available_port = lambda start: port
    try:
        with pytest.raises(ServerStartError, match="n'a pas répondu"):
            manager.start_profile(
                dynamic_profile(project, script),
                preferred_port=port,
                readiness_timeout=0.5,
            )
        assert manager.active_servers == []
    finally:
        impostor.shutdown()
        impostor.server_close()
        thread.join(timeout=2)


def test_reconcile_rejects_token_without_matching_supervisor_identity(
    tmp_path: Path, monkeypatch
) -> None:
    store = AppStore(tmp_path / "data")
    manager = ServerManager(store)
    record = ServerRecord(
        id="fake",
        project_name="fake",
        project_path=str(tmp_path),
        serve_path=str(tmp_path),
        port=44123,
        url="http://localhost:44123",
        pid=12345,
        started_at=utc_now(),
        log_path=str(tmp_path / "fake.log"),
        token="serverpilot-fake",
        server_type="development-server",
        launch_mode="dev",
        command_argv=("outil", "{port}"),
    )
    monkeypatch.setattr(manager, "_pid_exists", lambda pid: True)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], 0, "python --supervise --supervisor-port 9999 --server-id serverpilot-fake"
        ),
    )
    assert not manager._pid_matches_token(record)


def test_bounded_log_rotates_and_limits_each_file(tmp_path: Path) -> None:
    path = tmp_path / "server.log"
    with BoundedLog(path, maximum_bytes=1024) as log:
        log.write(b"a" * 800)
        log.write(b"b" * 800)
        log.write(b"c" * 1800)

    assert path.stat().st_size <= 1024
    assert path.with_suffix(".log.1").stat().st_size <= 1024


def test_dynamic_health_accepts_a_real_http_404_but_static_health_does_not() -> None:
    class Response:
        status = 404

        def getheader(self, name: str, default: str = "") -> str:
            return "" if name == "X-ServerPilot-Token" else default

        def read(self, limit: int = -1) -> bytes:
            return b""

    class Connection:
        def request(self, method: str, path: str) -> None:
            assert method in {"HEAD", "GET"}
            assert path == "/"

        def getresponse(self) -> Response:
            return Response()

        def close(self) -> None:
            pass

    original = __import__("http.client").client.HTTPConnection
    try:
        __import__("http.client").client.HTTPConnection = lambda *args, **kwargs: Connection()
        assert ServerManager._http_responds(4174, accept_client_errors=True)
        assert not ServerManager._http_responds(4174)
    finally:
        __import__("http.client").client.HTTPConnection = original
