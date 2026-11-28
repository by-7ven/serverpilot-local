import os
import socket
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from serverpilot_local.core.manager import ServerManager, ServerStartError
from serverpilot_local.core.models import ProjectTarget, ServerRecord, utc_now
from serverpilot_local.core.store import AppStore


def test_find_available_port_skips_listener(tmp_path: Path) -> None:
    manager = ServerManager(AppStore(tmp_path / "data"))
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    occupied = listener.getsockname()[1]
    try:
        assert manager.find_available_port(occupied) > occupied
    finally:
        listener.close()


def test_start_serves_dist_and_stop_releases_process(tmp_path: Path) -> None:
    project = tmp_path / "astro-site"
    dist = project / "dist"
    dist.mkdir(parents=True)
    (project / "astro.config.mjs").write_text("", encoding="utf-8")
    (dist / "index.html").write_text("<h1>Avocat</h1>", encoding="utf-8")
    manager = ServerManager(AppStore(tmp_path / "data"))

    server = manager.start(project, preferred_port=43000)
    try:
        assert Path(server.serve_path) == dist.resolve()
        assert server.url == f"http://astro-site.localhost:{server.port}"
        assert server.loopback_url == f"http://127.0.0.1:{server.port}"
        assert manager._http_responds(server.port)
        assert manager.reconcile()[0].id == server.id
    finally:
        assert manager.stop(server.id)

    assert manager.active_servers == []
    assert not manager._http_responds(server.port)


def test_new_manager_restores_and_stops_registered_server(tmp_path: Path) -> None:
    project = tmp_path / "restored-site"
    project.mkdir()
    (project / "index.html").write_text("<h1>Restored</h1>", encoding="utf-8")
    store = AppStore(tmp_path / "data")
    owner = ServerManager(store)
    server = owner.start(project, preferred_port=43100)
    restored = ServerManager(store)
    try:
        assert [item.id for item in restored.active_servers] == [server.id]
        assert restored.stop(server.id)
    finally:
        owner.reconcile()
        owner.stop_all()


def test_stop_all_closes_two_servers(tmp_path: Path) -> None:
    manager = ServerManager(AppStore(tmp_path / "data"))
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "index.html").write_text("first", encoding="utf-8")
    (second / "index.html").write_text("second", encoding="utf-8")
    server_one = manager.start(first, preferred_port=43200)
    server_two = manager.start(second, preferred_port=43200)

    assert server_two.port != server_one.port
    assert manager.stop_all() == []
    assert manager.active_servers == []


def test_reconcile_keeps_owned_process_when_http_is_temporarily_slow(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "slow-site"
    project.mkdir()
    (project / "index.html").write_text("slow", encoding="utf-8")
    manager = ServerManager(AppStore(tmp_path / "data"))
    server = manager.start(project, preferred_port=43300)
    try:
        monkeypatch.setattr(manager, "_http_responds", lambda port, token="": False)
        records = manager.reconcile()
        assert [item.id for item in records] == [server.id]
        assert records[0].status == "checking"
        records = manager.reconcile()
        assert records[0].status == "unresponsive"
    finally:
        manager.stop(server.id)


def test_sensitive_dot_file_is_not_exposed(tmp_path: Path) -> None:
    project = tmp_path / "private-site"
    project.mkdir()
    (project / "index.html").write_text("public", encoding="utf-8")
    (project / ".env").write_text("SECRET=yes", encoding="utf-8")
    manager = ServerManager(AppStore(tmp_path / "data"))
    server = manager.start(project, preferred_port=43400)
    try:
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(server.loopback_url + "/.env", timeout=2)
        assert error.value.code == 404
    finally:
        manager.stop(server.id)


def test_persistence_failure_stops_new_process(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "persistence-site"
    project.mkdir()
    (project / "index.html").write_text("public", encoding="utf-8")
    store = AppStore(tmp_path / "data")
    manager = ServerManager(store)

    def fail_record(server) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "record_launch", fail_record)
    with pytest.raises(ServerStartError, match="arrêté"):
        manager.start(project, preferred_port=43500)

    assert manager.active_servers == []


def test_spa_target_falls_back_for_routes_but_not_assets(tmp_path: Path) -> None:
    project = tmp_path / "react-site"
    dist = project / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("<h1>Application React</h1>", encoding="utf-8")
    manager = ServerManager(AppStore(tmp_path / "data"))
    target = ProjectTarget(
        project_path=project.resolve(),
        serve_path=dist.resolve(),
        note="Build React prêt.",
        project_type="React + Vite",
        spa_fallback=True,
    )

    server = manager.start_target(target, preferred_port=43600)
    try:
        (dist / "dossier-vide").mkdir()
        for route_path in ("/tableau-de-bord", "/profil.utilisateur", "/dossier-vide"):
            request = urllib.request.Request(
                server.loopback_url + route_path, headers={"Accept": "text/html"}
            )
            route = urllib.request.urlopen(request, timeout=2).read()
            assert b"Application React" in route
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(server.loopback_url + "/assets/introuvable.js", timeout=2)
        assert error.value.code == 404
        api_request = urllib.request.Request(
            server.loopback_url + "/api/introuvable", headers={"Accept": "application/json"}
        )
        with pytest.raises(urllib.error.HTTPError) as api_error:
            urllib.request.urlopen(api_request, timeout=2)
        assert api_error.value.code == 404
    finally:
        assert manager.stop(server.id)


def test_symlink_inside_site_cannot_expose_external_file(tmp_path: Path) -> None:
    project = tmp_path / "safe-site"
    project.mkdir()
    (project / "index.html").write_text("safe", encoding="utf-8")
    secret = tmp_path / "secret.txt"
    secret.write_text("ne pas exposer", encoding="utf-8")
    (project / "secret-link.txt").symlink_to(secret)
    manager = ServerManager(AppStore(tmp_path / "data"))
    server = manager.start(project, preferred_port=43800)
    try:
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(server.loopback_url + "/secret-link.txt", timeout=2)
        assert error.value.code == 404
    finally:
        assert manager.stop(server.id)


def _stored_record(project: Path, server_id: str) -> ServerRecord:
    return ServerRecord(
        id=server_id,
        project_name=project.name,
        project_path=str(project),
        serve_path=str(project),
        port=4190,
        url="http://localhost:4190",
        pid=1234,
        started_at=utc_now(),
        log_path=str(project / ".serverpilot" / "logs" / f"{server_id}.log"),
        token=f"serverpilot-{server_id}",
    )


def test_reconcile_preserves_server_added_after_snapshot(tmp_path: Path, monkeypatch) -> None:
    manager = ServerManager(AppStore(tmp_path / "data"))
    stale = _stored_record(tmp_path / "stale", "stale")
    fresh = _stored_record(tmp_path / "fresh", "fresh")
    manager._active[stale.id] = stale
    entered = threading.Event()
    release = threading.Event()

    def process_alive(record):
        if record.id == stale.id:
            entered.set()
            release.wait(2)
            return False
        return True

    monkeypatch.setattr(
        manager,
        "_record_process_state",
        lambda record: "owned" if process_alive(record) else "missing",
    )
    monkeypatch.setattr(manager, "_record_http_responds", lambda record: True)
    worker = threading.Thread(target=manager.reconcile)
    worker.start()
    assert entered.wait(1)
    with manager._state_lock:
        manager._active[fresh.id] = fresh
    release.set()
    worker.join(timeout=2)

    assert [record.id for record in manager.active_servers] == [fresh.id]


def test_concurrent_stop_only_signals_owned_process_once(tmp_path: Path, monkeypatch) -> None:
    manager = ServerManager(AppStore(tmp_path / "data"))
    record = _stored_record(tmp_path / "site", "server")
    manager._active[record.id] = record
    entered = threading.Event()
    release = threading.Event()
    signals: list[int] = []

    monkeypatch.setattr(manager, "_record_process_state", lambda item: "owned")

    def signal_record(item, process, signal_number):
        signals.append(signal_number)
        entered.set()
        release.wait(2)

    monkeypatch.setattr(manager, "_signal_record", signal_record)
    monkeypatch.setattr(manager, "_wait_for_process", lambda item, timeout: True)
    result: list[bool] = []
    worker = threading.Thread(target=lambda: result.append(manager.stop(record.id)))
    worker.start()
    assert entered.wait(1)

    assert manager.stop(record.id) is False
    release.set()
    worker.join(timeout=2)

    assert result == [True]
    assert len(signals) == 1
    assert manager.active_servers == []


def test_dynamic_server_environment_carries_port_and_node_path(monkeypatch) -> None:
    from serverpilot_local.core.manager import ServerManager

    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    environment = ServerManager._child_environment(port=4321)

    assert environment["PORT"] == "4321"
    assert "/usr/local/bin" in environment["PATH"].split(os.pathsep)
    assert "/opt/homebrew/bin" in environment["PATH"].split(os.pathsep)
    assert "PORT" not in ServerManager._child_environment()
