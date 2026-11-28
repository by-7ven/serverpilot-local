import json
import os
import sys
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from serverpilot_local.core.manager import ServerManager
from serverpilot_local.core.models import RecoveryIssue, ServerRecord, utc_now
from serverpilot_local.core.store import AppStore
from serverpilot_local.ui.main_window import MainWindow


def _record(project: Path, identifier: str = "server", port: int = 4190) -> ServerRecord:
    return ServerRecord(
        id=identifier,
        project_name=project.name,
        project_path=str(project),
        serve_path=str(project),
        port=port,
        url=f"http://localhost:{port}",
        pid=43210,
        started_at=utc_now(),
        log_path=str(project / "server.log"),
        token=f"serverpilot-{identifier}",
    )


def test_corrupt_active_registry_is_backed_up_and_repaired(tmp_path: Path) -> None:
    store = AppStore(tmp_path / "data")
    store.active_path.write_text('{"truncated":', encoding="utf-8")

    records, issues = store.load_active_with_diagnostics()

    assert records == []
    assert [issue.code for issue in issues] == ["registry_repaired"]
    assert issues[0].resolved_automatically
    assert json.loads(store.active_path.read_text(encoding="utf-8")) == []
    assert list(store.data_dir.glob("active_servers.corrompu-*.json"))


def test_invalid_active_identity_is_removed_without_losing_valid_records(
    tmp_path: Path,
) -> None:
    store = AppStore(tmp_path / "data")
    project = tmp_path / "site"
    project.mkdir()
    valid = _record(project, "valid")
    invalid = _record(project, "invalid")
    invalid.token = "serverpilot-someone-else"
    store.active_path.write_text(
        json.dumps([valid.to_dict(), invalid.to_dict()]),
        encoding="utf-8",
    )

    records, issues = store.load_active_with_diagnostics()

    assert [record.id for record in records] == ["valid"]
    assert [issue.code for issue in issues] == ["registry_entries_removed"]
    assert [item["id"] for item in json.loads(store.active_path.read_text())] == [
        "valid"
    ]
    assert list(store.data_dir.glob("active_servers.corrompu-*.json"))


def test_duplicate_active_identity_is_quarantined(tmp_path: Path) -> None:
    store = AppStore(tmp_path / "data")
    project = tmp_path / "site"
    project.mkdir()
    first = _record(project, "first", 4190)
    duplicate_port = _record(project, "second", 4190)
    store.active_path.write_text(
        json.dumps([first.to_dict(), duplicate_port.to_dict()]),
        encoding="utf-8",
    )

    records, issues = store.load_active_with_diagnostics()

    assert [record.id for record in records] == ["first"]
    assert issues[0].code == "registry_entries_removed"


def test_corrupt_recovery_registry_is_backed_up_and_reported(tmp_path: Path) -> None:
    store = AppStore(tmp_path / "data")
    store.recovery_path.write_text('{"truncated":', encoding="utf-8")

    issues = store.load_recovery_issues()

    assert [issue.code for issue in issues] == ["recovery_registry_repaired"]
    assert list(store.data_dir.glob("recovery_issues.corrompu-*.json"))


def test_orphan_discovery_is_deferred_until_reconcile(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store = AppStore(tmp_path / "data")
    store.save_active([])
    calls: list[bool] = []
    monkeypatch.setattr(
        ServerManager,
        "_discover_owned_processes",
        lambda self: calls.append(True) or [],
    )

    manager = ServerManager(store)

    assert calls == []
    manager.reconcile()
    assert calls == [True]


def test_history_path_mismatch_never_falls_back_to_the_same_port(
    tmp_path: Path,
) -> None:
    expected = tmp_path / "expected"
    other = tmp_path / "other"
    expected.mkdir()
    other.mkdir()

    assert not ServerManager._history_matches_process(
        {"servePath": str(other), "lastPort": 4190},
        expected.resolve(),
        4190,
    )


def test_missing_process_becomes_visible_recovery_event(
    tmp_path: Path, monkeypatch
) -> None:
    store = AppStore(tmp_path / "data")
    project = tmp_path / "site"
    project.mkdir()
    store.save_active([_record(project)])
    monkeypatch.setattr(
        ServerManager, "_record_process_state", lambda self, item: "missing"
    )
    monkeypatch.setattr(
        ServerManager, "_port_is_listening", staticmethod(lambda port: False)
    )

    manager = ServerManager(store)
    manager.reconcile()

    assert manager.active_servers == []
    assert [issue.code for issue in manager.recovery_issues] == [
        "stale_registration"
    ]
    assert manager.recovery_issues[0].resolved_automatically


def test_foreign_process_on_old_port_is_never_stopped(
    tmp_path: Path, monkeypatch
) -> None:
    store = AppStore(tmp_path / "data")
    project = tmp_path / "site"
    project.mkdir()
    store.save_active([_record(project)])
    signalled: list[int] = []
    monkeypatch.setattr(
        ServerManager, "_record_process_state", lambda self, item: "missing"
    )
    monkeypatch.setattr(
        ServerManager, "_port_is_listening", staticmethod(lambda port: True)
    )
    monkeypatch.setattr(
        ServerManager,
        "_signal_record",
        lambda self, record, process, signal_number: signalled.append(signal_number),
    )

    manager = ServerManager(store)
    manager.reconcile()

    assert signalled == []
    assert manager.recovery_issues[0].code == "port_reused"
    assert manager.recovery_issues[0].action == "restart_project"


def test_dynamic_port_owned_by_another_process_is_not_reported_healthy(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    manager = ServerManager(AppStore(tmp_path / "data"))
    record = _record(project)
    record.server_type = "development-server"
    manager._active[record.id] = record
    monkeypatch.setattr(manager, "_record_process_state", lambda item: "owned")
    monkeypatch.setattr(
        manager, "_port_owned_by_process_group", lambda port, pid: False
    )

    manager.reconcile()

    assert manager.active_servers[0].status == "unresponsive"
    assert manager.recovery_issues[0].code == "port_ownership_lost"
    assert manager.health_summary()["attention"] == 1


def test_unknown_process_identity_keeps_server_registered(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    manager = ServerManager(AppStore(tmp_path / "data"))
    record = _record(project)
    manager._active[record.id] = record
    monkeypatch.setattr(manager, "_record_process_state", lambda item: "unknown")

    manager.reconcile()

    assert manager.active_servers[0].status == "identity_unknown"
    assert manager.recovery_issues[0].code == "identity_unverified"
    assert manager.stop(record.id) is False
    assert manager.active_servers


def test_recovery_event_survives_manager_restart(
    tmp_path: Path, monkeypatch
) -> None:
    store = AppStore(tmp_path / "data")
    project = tmp_path / "site"
    project.mkdir()
    store.save_active([_record(project)])
    monkeypatch.setattr(
        ServerManager, "_record_process_state", lambda self, item: "missing"
    )
    monkeypatch.setattr(
        ServerManager, "_port_is_listening", staticmethod(lambda port: False)
    )
    first = ServerManager(store)
    first.reconcile()

    second = ServerManager(store)

    assert [issue.code for issue in second.recovery_issues] == [
        "stale_registration"
    ]


def test_http_failure_requires_two_consecutive_checks(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    manager = ServerManager(AppStore(tmp_path / "data"))
    record = _record(project)
    manager._active[record.id] = record
    monkeypatch.setattr(manager, "_record_process_state", lambda item: "owned")
    monkeypatch.setattr(manager, "_record_http_responds", lambda item: False)

    manager.reconcile()
    assert manager.active_servers[0].status == "checking"
    assert manager.recovery_issues == []

    manager.reconcile()
    assert manager.active_servers[0].status == "unresponsive"
    assert manager.recovery_issues[0].code == "unresponsive"
    assert manager.health_summary()["checkedAt"]


def test_cancelled_reconciliation_keeps_the_snapshot(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    manager = ServerManager(AppStore(tmp_path / "data"))
    record = _record(project)
    manager._active[record.id] = record
    cancel = threading.Event()
    cancel.set()
    monkeypatch.setattr(
        manager,
        "_record_process_state",
        lambda item: (_ for _ in ()).throw(AssertionError("probe must not run")),
    )

    manager.reconcile(cancel_event=cancel)

    assert manager.active_servers[0].id == record.id


def test_static_process_can_be_reconstructed_from_owned_arguments(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "site"
    output = project / "dist"
    output.mkdir(parents=True)
    manager = ServerManager(AppStore(tmp_path / "data"))
    monkeypatch.setattr(manager, "_process_start_marker", lambda pid: "marker")
    arguments = [
        sys.executable,
        "-m",
        "serverpilot_local.app",
        "--serve",
        str(output),
        "4190",
        "--server-id",
        "serverpilot-found",
    ]

    record = manager._record_from_process_arguments(
        43210,
        arguments,
        [
            {
                "projectName": "Site retrouvé",
                "projectPath": str(project),
                "servePath": str(output),
                "lastPort": 4190,
            }
        ],
    )

    assert record is not None
    assert record.id == "found"
    assert record.project_path == str(project.resolve())
    assert record.process_start_marker == "marker"


def test_http_get_fallback_reads_only_a_bounded_prefix(monkeypatch) -> None:
    methods: list[str] = []
    read_limits: list[int] = []

    class Response:
        def __init__(self, status: int):
            self.status = status

        def getheader(self, name: str, default: str = "") -> str:
            return default

        def read(self, limit: int) -> bytes:
            read_limits.append(limit)
            return b"ok"

    class Connection:
        def request(self, method: str, path: str) -> None:
            methods.append(method)

        def getresponse(self):
            return Response(501 if methods[-1] == "HEAD" else 200)

        def close(self) -> None:
            pass

    monkeypatch.setattr(
        "serverpilot_local.core.manager.http.client.HTTPConnection",
        lambda *args, **kwargs: Connection(),
    )

    assert ServerManager._http_responds(4190, accept_client_errors=True)
    assert methods == ["HEAD", "GET"]
    assert read_limits == [4096]


def test_http_get_fallback_can_recover_from_a_head_server_error(monkeypatch) -> None:
    methods: list[str] = []

    class Response:
        def __init__(self, status: int):
            self.status = status

        def getheader(self, name: str, default: str = "") -> str:
            return default

        def read(self, limit: int) -> bytes:
            return b"ok"

    class Connection:
        def request(self, method: str, path: str) -> None:
            methods.append(method)

        def getresponse(self):
            return Response(500 if methods[-1] == "HEAD" else 200)

        def close(self) -> None:
            pass

    monkeypatch.setattr(
        "serverpilot_local.core.manager.http.client.HTTPConnection",
        lambda *args, **kwargs: Connection(),
    )

    assert ServerManager._http_responds(4191, accept_client_errors=True)
    assert methods == ["HEAD", "GET"]


class _HealthStore:
    settings = {
        "open_after_start": False,
        "stop_on_quit": False,
    }
    library: list[dict] = []

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir


class _HealthManager:
    active_servers: list[ServerRecord] = []

    def __init__(self, issue: RecoveryIssue):
        self.recovery_issues = [issue]
        self.dismissed: list[str] = []

    def reconcile(self):
        return self.active_servers

    def health_summary(self):
        return {"healthy": 0, "attention": 0, "repaired": 1}

    def dismiss_recovery_issue(self, issue_id: str) -> bool:
        self.dismissed.append(issue_id)
        self.recovery_issues = []
        return True

    def find_available_port(self, start: int) -> int:
        return start


def test_health_page_shows_and_dismisses_recovery_event(tmp_path: Path) -> None:
    issue = RecoveryIssue(
        id="repaired",
        code="stale_registration",
        severity="info",
        title="Ancien serveur nettoyé",
        message="L'enregistrement obsolète a été retiré.",
        resolved_automatically=True,
    )
    manager = _HealthManager(issue)
    app = QApplication.instance() or QApplication([])
    window = MainWindow(manager, _HealthStore(tmp_path / "data"))
    window.uptime_timer.stop()
    window.reconcile_timer.stop()

    window._show_page(3)
    app.processEvents()

    assert window.pages.currentIndex() == 3
    assert window.health_summary_title.text() == "Aucun site n'est actuellement surveillé"
    assert window.recovery_list.count() == 3
    window.show()
    window.resize(960, 680)
    app.processEvents()
    card = window.recovery_list.itemAt(1).widget()
    assert card is not None
    assert card.isVisibleTo(window)

    window._handle_recovery_action("repaired", "dismiss")

    assert manager.dismissed == ["repaired"]
    assert window.recovery_list.count() == 2
    if window.health_worker is not None:
        window.health_worker.request_cancel()
        window.health_worker.wait(1500)
    window.close()


def test_manual_health_check_runs_outside_the_ui_call(tmp_path: Path) -> None:
    issue = RecoveryIssue(
        id="none",
        code="stale_registration",
        severity="info",
        title="Nettoyage",
        message="Terminé.",
    )
    manager = _HealthManager(issue)

    def slow_reconcile():
        time.sleep(0.2)
        return []

    manager.reconcile = slow_reconcile
    app = QApplication.instance() or QApplication([])
    window = MainWindow(manager, _HealthStore(tmp_path / "data"))
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    started = time.monotonic()

    window._run_health_check()

    assert time.monotonic() - started < 0.1
    assert window.health_worker is not None
    assert window.health_worker.wait(1500)
    app.processEvents()


def test_restart_project_recovery_runs_outside_the_ui_call(tmp_path: Path) -> None:
    project = tmp_path / "site"
    project.mkdir()
    issue = RecoveryIssue(
        id="restart",
        code="stale_registration",
        severity="warning",
        title="Projet arrêté",
        message="Le processus précédent n'existe plus.",
        action="restart_project",
        action_label="Relancer",
        project_path=str(project),
    )
    manager = _HealthManager(issue)
    app = QApplication.instance() or QApplication([])
    window = MainWindow(manager, _HealthStore(tmp_path / "data"))
    window.uptime_timer.stop()
    window.reconcile_timer.stop()

    def slow_restart(path: str, cancel_event) -> tuple[bool, str]:
        time.sleep(0.2)
        return True, "Relancé."

    window._restart_project_from_recovery = slow_restart
    started = time.monotonic()
    window._handle_recovery_action("restart", "restart_project")

    assert time.monotonic() - started < 0.1
    assert window.recovery_action_worker is not None
    assert window.recovery_action_worker.wait(1500)
    window.cancel_background_tasks()
    app.processEvents()
