import os
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QToolButton

from serverpilot_local.core.models import ProjectAnalysis, ProjectState, ServerRecord
from serverpilot_local.ui import main_window as main_window_module
from serverpilot_local.ui.components import (
    LibraryAnalysisThread,
    ProjectRow,
    RemoteShareDialog,
    custom_share_duration_seconds,
    format_share_remaining,
    normalize_search_text,
)
from serverpilot_local.ui.main_window import MainWindow


def test_search_is_case_and_accent_insensitive() -> None:
    assert normalize_search_text("Cabinet Été") == "cabinet ete"
    assert "avocat" in normalize_search_text("SITE-Avocat")


def test_custom_share_duration_and_french_remaining_labels() -> None:
    assert custom_share_duration_seconds(90, 60) == 5400
    assert custom_share_duration_seconds(2, 24 * 60 * 60) == 172800
    assert format_share_remaining(45) == "moins d'une minute"
    assert format_share_remaining(90 * 60) == "1 h 30 min"
    assert format_share_remaining(2 * 24 * 60 * 60) == "2 j"

    with pytest.raises(ValueError, match="minimale"):
        custom_share_duration_seconds(4, 60)
    with pytest.raises(ValueError, match="maximale"):
        custom_share_duration_seconds(8, 24 * 60 * 60)


def test_project_row_exposes_share_action_for_stopped_active_and_shared_projects(
    tmp_path: Path,
) -> None:
    application = QApplication.instance() or QApplication([])
    project = tmp_path / "site"
    project.mkdir()
    entry = SimpleNamespace(projectPath=str(project), projectName="Site")
    analysis = _forced_analysis(project, ProjectState.READY)
    active = _server(project)

    stopped = ProjectRow(entry, analysis)
    running = ProjectRow(entry, analysis, active)
    shared = ProjectRow(entry, analysis, active, internet_shared=True)

    def labels(row):
        button = row.findChild(QToolButton, "MoreButton")
        return [action.text() for action in button.menu().actions()]

    assert "Lancer puis partager" in labels(stopped)
    assert "Partager sur Internet" in labels(running)
    assert "Gérer le partage" in labels(shared)
    for row in (stopped, running, shared):
        row.deleteLater()
    application.processEvents()


def test_library_analysis_starts_without_blocking_the_caller(tmp_path: Path, monkeypatch) -> None:
    from serverpilot_local.core import project_analyzer

    monkeypatch.setattr(project_analyzer, "analyze_project", lambda path: time.sleep(0.2))
    worker = LibraryAnalysisThread([str(tmp_path)], 1)
    started = time.monotonic()
    worker.start()
    elapsed = time.monotonic() - started
    assert elapsed < 0.1
    assert worker.wait(1500)


def test_library_worker_keeps_results_when_queued_signal_is_not_processed(
    tmp_path: Path,
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    (project / "index.html").write_text("<h1>Site</h1>", encoding="utf-8")
    worker = LibraryAnalysisThread([str(project)], 1)

    worker.start()
    assert worker.wait(1500)

    assert str(project) in worker.results
    assert worker.results[str(project)].state == ProjectState.READY


def test_library_analysis_timeout_returns_a_recoverable_error(tmp_path: Path) -> None:
    class SlowCache:
        def analyze(self, path, cancel_requested):
            while not cancel_requested():
                time.sleep(0.01)
            raise InterruptedError("deadline")

    worker = LibraryAnalysisThread(
        [str(tmp_path)],
        1,
        cache=SlowCache(),
        timeout_seconds=0.05,
    )
    worker.start()
    assert worker.wait(1000)

    result = worker.results[str(tmp_path)]
    assert result["state"] == "error"
    assert result["reason_code"] == "analysis_timeout"
    assert "relancer" in result["diagnostic"]


def test_library_analysis_timeout_stops_waiting_for_non_cooperative_code(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from serverpilot_local.core import project_analyzer

    monkeypatch.setattr(
        project_analyzer,
        "analyze_project",
        lambda _path: (time.sleep(0.3), {"state": "ready"})[1],
    )
    worker = LibraryAnalysisThread(
        [str(tmp_path)],
        1,
        timeout_seconds=0.05,
    )
    started = time.monotonic()
    worker.start()
    assert worker.wait(500)

    assert time.monotonic() - started < 0.2
    result = worker.results[str(tmp_path)]
    assert result["reason_code"] == "analysis_timeout"


def test_stuck_analysis_tasks_are_globally_bounded(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from serverpilot_local.core import project_analyzer

    release = threading.Event()
    monkeypatch.setattr(
        project_analyzer,
        "analyze_project",
        lambda _path: release.wait(2),
    )
    baseline = {
        thread.ident
        for thread in threading.enumerate()
        if thread.name == "serverpilot-analysis-task"
    }
    workers = [
        LibraryAnalysisThread(
            [str(tmp_path / f"site-{index}")],
            index,
            timeout_seconds=0.05,
        )
        for index in range(5)
    ]
    for worker in workers:
        worker.start()
        assert worker.wait(500)

    stuck = [
        thread
        for thread in threading.enumerate()
        if thread.name == "serverpilot-analysis-task"
        and thread.ident not in baseline
    ]
    assert len(stuck) <= 3
    assert all(
        worker.results[str(tmp_path / f"site-{index}")]["reason_code"]
        == "analysis_timeout"
        for index, worker in enumerate(workers)
    )
    release.set()


def test_finished_worker_results_survive_a_generation_change(
    tmp_path: Path,
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    (project / "index.html").write_text("<h1>Site</h1>", encoding="utf-8")
    app = QApplication.instance() or QApplication([])

    class LibraryStore(FakeStore):
        library = [{"projectName": "site", "projectPath": str(project)}]
        data_dir = tmp_path / "data"

    class EmptyManager:
        active_servers = []

        def reconcile(self):
            return []

        def find_available_port(self, start):
            return start

    window = MainWindow(EmptyManager(), LibraryStore())
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    worker = window.analysis_worker
    assert worker is not None
    assert worker.wait(1500)
    window.analysis_generation += 1
    window.project_analyses.clear()

    window._analysis_worker_finished(worker)
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        app.processEvents()
        if str(project) in window.project_analyses:
            break
        time.sleep(0.01)

    assert str(project) in window.project_analyses
    assert window.project_analyses[str(project)].state == ProjectState.READY
    window.cancel_background_tasks()


def test_finished_worker_recovers_results_missing_from_background_thread(
    tmp_path: Path,
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    (project / "index.html").write_text("<h1>Site</h1>", encoding="utf-8")
    app = QApplication.instance() or QApplication([])

    class LibraryStore(FakeStore):
        library = [{"projectName": "site", "projectPath": str(project)}]
        data_dir = tmp_path / "data"

    class EmptyManager:
        active_servers = []

        def reconcile(self):
            return []

        def find_available_port(self, start):
            return start

    window = MainWindow(EmptyManager(), LibraryStore())
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    worker = window.analysis_worker
    assert worker is not None
    assert worker.wait(1500)
    worker.results.clear()
    window.project_analyses.clear()

    window._analysis_worker_finished(worker)
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        app.processEvents()
        if str(project) in window.project_analyses:
            break
        time.sleep(0.01)

    assert str(project) in window.project_analyses
    assert window.project_analyses[str(project)].state == ProjectState.READY
    window.cancel_background_tasks()


def test_repeated_refreshes_keep_one_analysis_worker_and_reuse_cache(
    tmp_path: Path, monkeypatch
) -> None:
    from serverpilot_local.core import project_analyzer

    project = tmp_path / "site"
    project.mkdir()
    app = QApplication.instance() or QApplication([])
    lock = threading.Lock()
    active = 0
    maximum = 0
    calls = 0

    def slow_analysis(path):
        nonlocal active, maximum, calls
        with lock:
            active += 1
            calls += 1
            maximum = max(maximum, active)
        time.sleep(0.08)
        with lock:
            active -= 1
        return {"project_path": str(path), "framework": "HTML", "state": "ready"}

    monkeypatch.setattr(project_analyzer, "analyze_project", slow_analysis)

    class LibraryStore(FakeStore):
        library = [{"projectName": "site", "projectPath": str(project)}]
        data_dir = tmp_path / "data"

    class EmptyManager:
        active_servers = []

        def reconcile(self):
            return []

        def find_available_port(self, start):
            return start

    window = MainWindow(EmptyManager(), LibraryStore())
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    for _ in range(5):
        window._refresh_library()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        app.processEvents()
        if window.analysis_worker is None and not window.pending_analysis_paths:
            break
        time.sleep(0.01)

    assert maximum == 1
    assert calls == 1


def test_interrupted_first_analysis_is_retried_automatically(
    tmp_path: Path, monkeypatch
) -> None:
    from serverpilot_local.core import project_analyzer

    project = tmp_path / "site"
    project.mkdir()
    (project / "index.html").write_text("<h1>Site</h1>", encoding="utf-8")
    app = QApplication.instance() or QApplication([])
    original = project_analyzer.analyze_project
    calls = 0

    def interrupted_once(path, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise InterruptedError("Interruption simulée")
        return original(path, **kwargs)

    monkeypatch.setattr(project_analyzer, "analyze_project", interrupted_once)

    class LibraryStore(FakeStore):
        library = [{"projectName": "site", "projectPath": str(project)}]
        data_dir = tmp_path / "data"

    class EmptyManager:
        active_servers = []

        def reconcile(self):
            return []

        def find_available_port(self, start):
            return start

    window = MainWindow(EmptyManager(), LibraryStore())
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        app.processEvents()
        if window.analysis_worker is None and not window.pending_analysis_paths:
            break
        time.sleep(0.01)

    assert calls == 2
    assert str(project) in window.project_analyses
    assert window.project_analyses[str(project)].state == ProjectState.READY
    window.cancel_background_tasks()


class FakeStore:
    settings = {"open_after_start": False, "stop_on_quit": False}
    library: list[dict] = []
    data_dir = Path("/tmp/serverpilot-ui-test")


class FakeManager:
    def __init__(self, server: ServerRecord):
        self.active_servers = [server]
        self.events: list[str] = []

    def reconcile(self):
        return self.active_servers

    def find_available_port(self, start):
        return start

    def stop(self, server_id):
        self.events.append("stop")
        self.active_servers = []
        return True

    def start_target(self, target, preferred_port=None):
        self.events.append("start")
        server = _server(target.project_path, preferred_port or 4174, "new")
        server.serve_path = str(target.serve_path)
        self.active_servers = [server]
        return server


def _server(project: Path, port: int = 4174, identifier: str = "old") -> ServerRecord:
    return ServerRecord(
        id=identifier,
        project_name=project.name,
        project_path=str(project),
        serve_path=str(project / "dist"),
        port=port,
        url=f"http://localhost:{port}",
        pid=123,
        started_at="2026-07-15T10:00:00+00:00",
        log_path=str(project / "server.log"),
        token=f"serverpilot-{identifier}",
        project_type="Vite",
    )


def _forced_analysis(project: Path, state: ProjectState) -> ProjectAnalysis:
    return ProjectAnalysis(
        project_path=project,
        framework="Vite",
        state=state,
        diagnostic="Reconstruction demandée.",
        serve_path=project / "dist",
        package_manager="npm",
        executable="/tools/npm",
        build_command=("/tools/npm", "run", "build"),
        force_build=True,
    )


def _window(manager: FakeManager) -> MainWindow:
    QApplication.instance() or QApplication([])
    window = MainWindow(manager, FakeStore())
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    return window


class FakeRemoteShares:
    def __init__(self):
        self.snapshots = {}

    def share_for(self, server_id):
        return self.snapshots.get(server_id)

    def stop(self, server_id):
        return self.snapshots.pop(server_id, None) is not None


def test_unresponsive_project_closes_existing_share_before_relaunch(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project = tmp_path / "site"
    (project / "dist").mkdir(parents=True)
    server = _server(project)
    server.status = "unresponsive"
    events = []

    class TrackingManager(FakeManager):
        def stop(self, server_id):
            events.append(("server-stop", server_id))
            return super().stop(server_id)

    class TrackingRemote(FakeRemoteShares):
        def stop(self, server_id):
            events.append(("share-stop", server_id))
            return super().stop(server_id)

    manager = TrackingManager(server)
    remote = TrackingRemote()
    remote.snapshots[server.id] = SimpleNamespace(public_url="https://example.test")
    window = MainWindow(manager, FakeStore(), remote_shares=remote)
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    window.project_analyses[str(project.resolve())] = _forced_analysis(
        project,
        ProjectState.READY,
    )

    class CancelledStaticDialog:
        DialogCode = main_window_module.QDialog.DialogCode
        server = None
        error = ""
        cancelled = True

        def __init__(self, *_args, **_kwargs):
            pass

        def setStyleSheet(self, _style):
            pass

        def exec(self):
            return self.DialogCode.Rejected

    monkeypatch.setattr(main_window_module, "StaticStartDialog", CancelledStaticDialog)

    window.share_project(str(project))

    assert events[:2] == [("share-stop", "old"), ("server-stop", "old")]
    assert remote.snapshots == {}
    window.cancel_background_tasks()


def test_remote_manager_expiration_refreshes_cached_menu_state(tmp_path: Path) -> None:
    application = QApplication.instance() or QApplication([])
    project = tmp_path / "site"
    project.mkdir()
    server = _server(project)

    class ListeningRemote(FakeRemoteShares):
        def __init__(self):
            super().__init__()
            self.listener = None

        @property
        def shares(self):
            return [
                SimpleNamespace(server_id=server_id, **vars(snapshot))
                for server_id, snapshot in self.snapshots.items()
            ]

        def add_listener(self, callback):
            self.listener = callback

    remote = ListeningRemote()
    remote.snapshots[server.id] = SimpleNamespace(public_url="https://example.test")
    window = MainWindow(FakeManager(server), FakeStore(), remote_shares=remote)
    window.uptime_timer.stop()
    window.reconcile_timer.stop()

    assert window.menu_snapshot()["active"][0]["shared"] is True
    remote.snapshots.clear()
    assert remote.listener is not None
    remote.listener(server.id, None)
    application.processEvents()

    assert window.menu_snapshot()["active"][0]["shared"] is False
    window.cancel_background_tasks()


def test_pending_analysis_preserves_share_continuation(tmp_path: Path, monkeypatch) -> None:
    application = QApplication.instance() or QApplication([])
    project = tmp_path / "site"
    project.mkdir()
    window = MainWindow(FakeManager(_server(project)), FakeStore())
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    window.analysis_generation = 7
    continuation = lambda _server: None
    window._pending_starts[str(project.resolve())] = (
        False,
        False,
        continuation,
        False,
    )
    starts = []
    monkeypatch.setattr(
        window,
        "start_server",
        lambda path, **kwargs: starts.append((path, kwargs)),
    )

    window._project_analyzed(
        str(project.resolve()),
        _forced_analysis(project, ProjectState.READY),
        7,
    )
    application.processEvents()

    assert len(starts) == 1
    assert starts[0][0] == str(project.resolve())
    assert starts[0][1]["on_started"] is continuation
    assert starts[0][1]["open_after_start"] is False
    assert window._pending_starts == {}
    window.cancel_background_tasks()


def test_remote_share_dialog_signals_confirmed_state_transitions(tmp_path: Path) -> None:
    application = QApplication.instance() or QApplication([])
    project = tmp_path / "site"
    project.mkdir()
    server = _server(project)
    remote = FakeRemoteShares()
    dialog = RemoteShareDialog(remote, server)
    setup_button = dialog.create_share_button
    changes = []
    dialog.state_changed.connect(changes.append)

    remote.snapshots[server.id] = SimpleNamespace(
        public_url="https://example.trycloudflare.com",
        expires_at=None,
        visitor_count=0,
        last_connection=None,
    )
    dialog._operation_completed(
        True,
        SimpleNamespace(access_code="ABC12345"),
        "",
    )
    assert setup_button.isHidden()
    remote.snapshots.clear()
    dialog._refresh_stats()

    assert changes == [server.id, server.id]
    dialog.refresh_timer.stop()
    dialog.deleteLater()
    application.processEvents()


def test_remote_share_dialog_keeps_two_hour_expiration_selected(tmp_path: Path) -> None:
    application = QApplication.instance() or QApplication([])
    project = tmp_path / "site"
    project.mkdir()
    server = _server(project)
    remote = FakeRemoteShares()
    remote.snapshots[server.id] = SimpleNamespace(
        public_url="https://example.trycloudflare.com",
        expires_at=(datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
        visitor_count=0,
        last_connection=None,
        requires_access_code=True,
    )

    dialog = RemoteShareDialog(remote, server)

    assert dialog.duration.currentData() == 2 * 60 * 60
    dialog.refresh_timer.stop()
    dialog.deleteLater()
    application.processEvents()


def test_remote_share_dialog_can_request_public_two_hour_share(tmp_path: Path) -> None:
    application = QApplication.instance() or QApplication([])
    project = tmp_path / "site"
    project.mkdir()
    server = _server(project)

    class PublicShareManager(FakeRemoteShares):
        def __init__(self):
            super().__init__()
            self.start_options = None

        def start(self, selected_server, **options):
            self.start_options = (selected_server, options)
            return SimpleNamespace(access_code="")

    remote = PublicShareManager()
    dialog = RemoteShareDialog(remote, server)
    dialog.access_code = "OLD23456"
    dialog.duration.setCurrentIndex(dialog.duration.findData(2 * 60 * 60))
    dialog.protect_access.setChecked(False)
    dialog._start_operation = lambda operation, *_args, **_kwargs: operation(
        SimpleNamespace(is_set=lambda: False)
    )

    dialog._start_share()

    assert remote.start_options is not None
    assert remote.start_options[1]["duration_seconds"] == 2 * 60 * 60
    assert remote.start_options[1]["require_access_code"] is False
    remote.snapshots[server.id] = SimpleNamespace(
        public_url="https://public.trycloudflare.com",
        expires_at=(datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
        visitor_count=0,
        active_session_count=0,
        request_count=0,
        last_connection=None,
        requires_access_code=False,
        sessions=(),
    )
    dialog._operation_completed(True, SimpleNamespace(access_code=""), "")
    assert dialog.access_code == ""
    dialog.refresh_timer.stop()
    dialog.deleteLater()
    application.processEvents()


def test_remote_share_dashboard_renders_metrics_and_anonymous_sessions(
    tmp_path: Path,
) -> None:
    application = QApplication.instance() or QApplication([])
    project = tmp_path / "site"
    project.mkdir()
    server = _server(project)
    remote = FakeRemoteShares()
    remote.snapshots[server.id] = SimpleNamespace(
        public_url="https://example.trycloudflare.com",
        expires_at=(datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
        visitor_count=2,
        active_session_count=1,
        request_count=14,
        last_connection=datetime.now(timezone.utc).isoformat(),
        requires_access_code=False,
        sessions=(
            SimpleNamespace(
                session_id="Session 1",
                active=True,
                request_count=11,
                device="Téléphone",
                browser="Safari",
                operating_system="iOS",
                country="FR",
                first_seen=(datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat(),
                last_seen=datetime.now(timezone.utc).isoformat(),
            ),
            SimpleNamespace(
                session_id="Session 2",
                active=False,
                request_count=3,
                device="Ordinateur",
                browser="Chrome",
                operating_system="macOS",
                country=None,
                first_seen=(datetime.now(timezone.utc) - timedelta(minutes=8)).isoformat(),
                last_seen=(datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat(),
            ),
        ),
    )

    dialog = RemoteShareDialog(remote, server)

    assert dialog.visitors_value.text() == "2"
    assert dialog.active_value.text() == "1"
    assert dialog.requests_value.text() == "14"
    texts = {label.text() for label in dialog.findChildren(QLabel)}
    assert {"Session 1", "Session 2", "Active", "Partie"} <= texts
    assert "Téléphone · Safari · iOS · FR" in texts
    assert any(text.startswith("Première activité à ") for text in texts)
    assert all(button.isEnabled() for button in dialog.quick_extension_buttons)
    dialog.refresh_timer.stop()
    dialog.deleteLater()
    application.processEvents()


def test_remote_share_dashboard_extends_deadline_and_disables_unlimited_actions(
    tmp_path: Path,
) -> None:
    application = QApplication.instance() or QApplication([])
    project = tmp_path / "site"
    project.mkdir()
    server = _server(project)

    class DashboardManager(FakeRemoteShares):
        def __init__(self):
            super().__init__()
            self.extension = None

        def extend_duration(self, server_id, seconds):
            self.extension = (server_id, seconds)
            return self.snapshots[server_id]

    remote = DashboardManager()
    remote.snapshots[server.id] = SimpleNamespace(
        public_url="https://example.trycloudflare.com",
        expires_at=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        visitor_count=0,
        active_session_count=0,
        request_count=0,
        last_connection=None,
        requires_access_code=True,
        sessions=(),
    )
    dialog = RemoteShareDialog(remote, server)
    dialog._start_operation = lambda operation, *_args, **_kwargs: operation()

    dialog.quick_extension_buttons[1].click()
    assert remote.extension == (server.id, 60 * 60)

    remote.snapshots[server.id].expires_at = None
    dialog._refresh_stats()
    assert dialog.expiration_label.text() == "Actif jusqu'à l'arrêt du site"
    assert not any(button.isEnabled() for button in dialog.quick_extension_buttons)
    dialog.refresh_timer.stop()
    dialog.deleteLater()
    application.processEvents()


def test_stopped_static_project_launches_then_opens_share_once_without_browser(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project = tmp_path / "site"
    (project / "dist").mkdir(parents=True)
    manager = FakeManager(_server(project))
    manager.active_servers = []
    remote = FakeRemoteShares()
    window = MainWindow(manager, FakeStore(), remote_shares=remote)
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    window.settings["open_after_start"] = True
    window.project_analyses[str(project.resolve())] = _forced_analysis(
        project,
        ProjectState.READY,
    )
    shared = []
    opened = []
    monkeypatch.setattr(window, "show_remote_share", shared.append)
    monkeypatch.setattr(window, "_open_url", opened.append)

    class AcceptedStaticDialog:
        DialogCode = main_window_module.QDialog.DialogCode

        def __init__(self, current_manager, target, preferred_port, _parent):
            self.server = current_manager.start_target(
                target,
                preferred_port=preferred_port,
            )

        def setStyleSheet(self, _style):
            pass

        def exec(self):
            return self.DialogCode.Accepted

    monkeypatch.setattr(main_window_module, "StaticStartDialog", AcceptedStaticDialog)

    window.share_project(str(project))

    assert shared == ["new"]
    assert opened == []
    assert window._pending_starts == {}
    window.cancel_background_tasks()


def test_cancelled_static_share_launch_has_no_continuation(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project = tmp_path / "site"
    (project / "dist").mkdir(parents=True)
    manager = FakeManager(_server(project))
    manager.active_servers = []
    window = MainWindow(manager, FakeStore(), remote_shares=FakeRemoteShares())
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    window.project_analyses[str(project.resolve())] = _forced_analysis(
        project,
        ProjectState.READY,
    )
    shared = []
    monkeypatch.setattr(window, "show_remote_share", shared.append)

    class CancelledStaticDialog:
        DialogCode = main_window_module.QDialog.DialogCode
        server = None
        error = ""
        cancelled = True

        def __init__(self, *_args, **_kwargs):
            pass

        def setStyleSheet(self, _style):
            pass

        def exec(self):
            return self.DialogCode.Rejected

    monkeypatch.setattr(main_window_module, "StaticStartDialog", CancelledStaticDialog)

    window.share_project(str(project))

    assert shared == []
    assert window._pending_starts == {}
    window.cancel_background_tasks()


def test_confirmed_stop_notifies_only_after_manager_success(tmp_path: Path) -> None:
    project = tmp_path / "site"
    project.mkdir()
    manager = FakeManager(_server(project))
    window = _window(manager)
    notifications = []
    window.set_notifier(lambda title, message: notifications.append((title, message)))
    assert notifications == []

    window.stop_server("old")

    assert manager.events == ["stop"]
    assert notifications == [
        (
            "Arrêt terminé",
            "site · Le site et ses accès ont été arrêtés.",
        )
    ]
    window.cancel_background_tasks()


def test_menu_stop_resolves_the_current_server_by_canonical_path(tmp_path: Path) -> None:
    project = tmp_path / "site"
    project.mkdir()

    class TrackingManager(FakeManager):
        def stop(self, server_id):
            self.events.append(server_id)
            self.active_servers = []
            return True

    manager = TrackingManager(_server(project, identifier="stale"))
    window = _window(manager)
    manager.active_servers = [_server(project, identifier="current")]

    window.menu_stop_project(str(project / ".." / "site"))

    assert manager.events == ["current"]
    window.cancel_background_tasks()


def test_missing_server_and_broken_notifier_never_announce_false_success(
    tmp_path: Path,
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    manager = FakeManager(_server(project))
    manager.active_servers = []
    window = _window(manager)
    calls = []

    def broken_notifier(title, message):
        calls.append((title, message))
        raise RuntimeError("notifications indisponibles")

    window.set_notifier(broken_notifier)

    assert window.stop_server("missing") is False
    window._notify_project_result(False, str(project), "Échec confirmé.")

    assert len(calls) == 1
    assert calls[0][0] == "Échec du lancement"
    window.cancel_background_tasks()


def test_cancelled_static_start_is_silent(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "site"
    (project / "dist").mkdir(parents=True)
    manager = FakeManager(_server(project))
    manager.active_servers = []
    window = _window(manager)
    analysis = _forced_analysis(project, ProjectState.READY)
    window.project_analyses[str(project.resolve())] = analysis
    notifications = []
    window.set_notifier(lambda title, message: notifications.append((title, message)))

    class CancelledStaticDialog:
        DialogCode = main_window_module.QDialog.DialogCode
        server = None
        error = ""
        cancelled = True

        def __init__(self, *_args, **_kwargs):
            pass

        def setStyleSheet(self, _style):
            pass

        def exec(self):
            return self.DialogCode.Rejected

    monkeypatch.setattr(main_window_module, "StaticStartDialog", CancelledStaticDialog)
    monkeypatch.setattr(
        main_window_module.QMessageBox,
        "critical",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("Une annulation ne doit pas afficher une erreur.")
        ),
    )

    window.start_server(str(project))

    assert notifications == []
    assert "annulé" in window.statusBar().currentMessage().lower()
    window.cancel_background_tasks()


def test_accepted_static_dialog_without_server_is_a_failure(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project = tmp_path / "site"
    (project / "dist").mkdir(parents=True)
    manager = FakeManager(_server(project))
    manager.active_servers = []
    window = _window(manager)
    window.project_analyses[str(project.resolve())] = _forced_analysis(
        project,
        ProjectState.READY,
    )
    notifications = []
    window.set_notifier(lambda title, message: notifications.append((title, message)))

    class EmptyStaticDialog:
        DialogCode = main_window_module.QDialog.DialogCode
        server = None
        error = "Aucun serveur confirmé."
        cancelled = False

        def __init__(self, *_args, **_kwargs):
            pass

        def setStyleSheet(self, _style):
            pass

        def exec(self):
            return self.DialogCode.Accepted

    monkeypatch.setattr(main_window_module, "StaticStartDialog", EmptyStaticDialog)
    monkeypatch.setattr(main_window_module.QMessageBox, "critical", lambda *_args: None)

    window.start_server(str(project))

    assert notifications[0][0] == "Échec du lancement"
    assert all(title != "Lancement terminé" for title, _message in notifications)
    window.cancel_background_tasks()


def test_unusable_build_output_notifies_terminal_launch_failure(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    manager = FakeManager(_server(project))
    manager.active_servers = []
    window = _window(manager)
    window.project_analyses[str(project.resolve())] = _forced_analysis(
        project,
        ProjectState.BUILD_REQUIRED,
    )
    notifications = []
    window.set_notifier(lambda title, message: notifications.append((title, message)))

    class UnusableBuildDialog:
        DialogCode = main_window_module.QDialog.DialogCode
        prepared_analysis = None
        build_finished = None

        def __init__(self, *_args, **_kwargs):
            pass

        def setStyleSheet(self, _style):
            pass

        def exec(self):
            return self.DialogCode.Accepted

    monkeypatch.setattr(main_window_module, "BuildDialog", UnusableBuildDialog)
    monkeypatch.setattr(main_window_module.QMessageBox, "warning", lambda *_args: None)

    window.start_server(str(project))

    assert notifications[0][0] == "Échec du lancement"
    assert "aucun site statique utilisable" in notifications[0][1]
    window.cancel_background_tasks()


def test_stop_all_notifies_confirmed_success_and_failure(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project = tmp_path / "site"
    project.mkdir()

    class StopAllManager(FakeManager):
        def __init__(self, server):
            super().__init__(server)
            self.fail = False

        def stop_all(self):
            if self.fail:
                return ["site"]
            self.active_servers = []
            return []

    manager = StopAllManager(_server(project))
    window = _window(manager)
    notifications = []
    window.set_notifier(lambda title, message: notifications.append((title, message)))
    warnings = []
    monkeypatch.setattr(
        main_window_module.QMessageBox,
        "warning",
        lambda parent, title, text: warnings.append((title, text)),
    )

    assert window.stop_all() is True
    assert notifications[-1][0] == "Arrêt terminé"

    manager.active_servers = [_server(project)]
    manager.fail = True
    assert window.stop_all() is False
    assert notifications[-1][0] == "Arrêt incomplet"
    assert warnings[-1][0] == "Certains serveurs répondent encore"
    assert "ServerPilot n'a pas pu arrêter : site" in warnings[-1][1]
    window.cancel_background_tasks()


def test_stop_all_reports_orphaned_access_cleanup_failure(
    tmp_path: Path,
    monkeypatch,
) -> None:
    class EmptyManager:
        active_servers = []

    class BrokenAccess:
        def stop_all(self):
            raise RuntimeError("relais bloqué")

    window = _window(EmptyManager())
    window.remote_shares = BrokenAccess()
    notifications = []
    warnings = []
    window.set_notifier(lambda title, message: notifications.append((title, message)))
    monkeypatch.setattr(
        main_window_module.QMessageBox,
        "warning",
        lambda parent, title, text: warnings.append((title, text)),
    )

    assert window.stop_all() is False
    assert warnings[-1][0] == "Arrêt incomplet"
    assert "relais bloqué" in warnings[-1][1]
    assert notifications[-1][0] == "Arrêt incomplet"
    window.cancel_background_tasks()


def test_cancelled_rebuild_keeps_the_current_server(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "site"
    (project / "dist").mkdir(parents=True)
    (project / "dist" / "index.html").write_text("ancienne version", encoding="utf-8")
    manager = FakeManager(_server(project))
    window = _window(manager)
    analysis = _forced_analysis(project, ProjectState.BUILD_REQUIRED)
    monkeypatch.setattr("serverpilot_local.core.project_analyzer.analyze_project", lambda *args, **kwargs: analysis)

    class CancelledDialog:
        DialogCode = main_window_module.BuildDialog.DialogCode
        prepared_analysis = None

        def __init__(self, analysis, *_args):
            self.analysis = analysis

        def setStyleSheet(self, _style):
            pass

        def exec(self):
            assert len(manager.active_servers) == 1
            failed_output = Path(self.analysis.project_path) / "dist"
            failed_output.mkdir()
            (failed_output / "index.html").write_text("build partiel", encoding="utf-8")
            (failed_output / "index.html").unlink()
            return self.DialogCode.Rejected

    monkeypatch.setattr(main_window_module, "BuildDialog", CancelledDialog)
    window.start_server(str(project), force_rebuild=True)

    assert manager.events == []
    assert manager.active_servers[0].id == "old"
    assert (project / "dist" / "index.html").read_text(encoding="utf-8") == "ancienne version"


def test_successful_rebuild_swaps_to_exactly_one_server(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "site"
    (project / "dist").mkdir(parents=True)
    manager = FakeManager(_server(project, 4192))
    window = _window(manager)
    pending = _forced_analysis(project, ProjectState.BUILD_REQUIRED)
    ready = _forced_analysis(project, ProjectState.READY)
    monkeypatch.setattr("serverpilot_local.core.project_analyzer.analyze_project", lambda *args, **kwargs: pending)

    class SuccessfulDialog:
        DialogCode = main_window_module.BuildDialog.DialogCode

        def __init__(self, analysis, *_args):
            output = Path(analysis.project_path) / "dist"
            output.mkdir()
            (output / "index.html").write_text("nouvelle version", encoding="utf-8")
            self.prepared_analysis = replace(
                ready,
                project_path=Path(analysis.project_path),
                serve_path=output,
            )

        def setStyleSheet(self, _style):
            pass

        def exec(self):
            assert manager.events == []
            return self.DialogCode.Accepted

    monkeypatch.setattr(main_window_module, "BuildDialog", SuccessfulDialog)
    window.start_server(str(project), force_rebuild=True)

    assert manager.events == ["stop", "start"]
    assert len(manager.active_servers) == 1
    assert manager.active_servers[0].port == 4192
    assert (project / "dist" / "index.html").read_text(encoding="utf-8") == "nouvelle version"


def test_unresponsive_server_is_stopped_then_relaunched(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "site"
    (project / "dist").mkdir(parents=True)
    stale = _server(project, 4201)
    stale.status = "unresponsive"
    manager = FakeManager(stale)
    window = _window(manager)
    ready = _forced_analysis(project, ProjectState.READY)
    window.project_analyses[str(project.resolve())] = ready
    monkeypatch.setattr(
        "serverpilot_local.core.project_analyzer.analyze_project",
        lambda *args, **kwargs: ready,
    )

    window._project_primary_action(str(project))

    assert manager.events == ["stop", "start"]
    assert len(manager.active_servers) == 1


def test_alternate_port_is_validated_before_the_old_server_stops(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project = tmp_path / "site"
    (project / "dist").mkdir(parents=True)
    old = _server(project, 4174)

    class ParallelManager(FakeManager):
        def find_available_port(self, start):
            return 4190

        def start_target(
            self,
            target,
            preferred_port=None,
            *,
            allow_parallel_project=False,
        ):
            assert allow_parallel_project
            self.events.append("start")
            server = _server(target.project_path, preferred_port or 4190, "replacement")
            self.active_servers.append(server)
            return server

        def stop(self, server_id):
            self.events.append(f"stop:{server_id}")
            self.active_servers = [
                server for server in self.active_servers if server.id != server_id
            ]
            return True

    manager = ParallelManager(old)
    window = _window(manager)
    monkeypatch.setattr(
        main_window_module.QMessageBox,
        "question",
        lambda *_args, **_kwargs: main_window_module.QMessageBox.StandardButton.Yes,
    )

    window.restart_on_alternate_port(str(project))
    deadline = time.monotonic() + 2
    app = QApplication.instance()
    while time.monotonic() < deadline and window.recovery_action_worker is not None:
        app.processEvents()
        time.sleep(0.01)

    assert manager.events == ["start", "stop:old"]
    assert [server.id for server in manager.active_servers] == ["replacement"]
    window.cancel_background_tasks()


def test_project_detail_page_shows_operational_information_and_saves_identity(
    tmp_path: Path,
) -> None:
    project = tmp_path / "site"
    (project / "dist").mkdir(parents=True)
    (project / "dist" / "index.html").write_text("<html></html>", encoding="utf-8")

    class DetailStore(FakeStore):
        data_dir = tmp_path / "data"
        library = [
            {
                "projectName": "site",
                "projectPath": str(project),
                "favorite": True,
                "tags": ["client"],
                "buildHistory": [],
            }
        ]

        def __init__(self):
            self.updated = None

        def update_project_details(self, path, *, display_name, tags):
            self.updated = (path, display_name, tags)
            self.library[0]["displayName"] = display_name
            self.library[0]["tags"] = tags

    store = DetailStore()
    manager = FakeManager(_server(project, 4288))
    app = QApplication.instance() or QApplication([])
    window = MainWindow(manager, store)
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    if window.analysis_worker is not None:
        window.analysis_worker.wait(1500)
    app.processEvents()
    window.project_analyses[str(project.resolve())] = _forced_analysis(
        project, ProjectState.READY
    )

    window.show_project_details(str(project))

    assert window.pages.currentIndex() == 6
    assert window.detail_title.text() == "site"
    assert window.detail_primary.text() == "Ouvrir le site"
    assert window.detail_path.text() == str(project.resolve())

    window.detail_name_input.setText("Cabinet Martin")
    window.detail_tags_input.setText("client, avocat, client")
    name_input = window.detail_name_input
    window.refresh_all()

    assert window.detail_name_input is name_input
    assert window.detail_name_input.text() == "Cabinet Martin"
    assert window.detail_tags_input.text() == "client, avocat, client"

    window._save_project_details()

    assert store.updated == (str(project.resolve()), "Cabinet Martin", ["client", "avocat"])
    assert window.detail_title.text() == "Cabinet Martin"

    window.detail_name_input.setText("")
    window._save_project_details()
    assert store.updated == (str(project.resolve()), "", ["client", "avocat"])
    assert window.detail_title.text() == "site"


def test_activity_page_and_log_maintenance_are_connected(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])

    class MaintenanceStore:
        data_dir = tmp_path / "data"
        library = []
        settings = {
            "open_after_start": False,
            "stop_on_quit": False,
            "future_option": "preserved",
        }

        def __init__(self):
            self.saved_settings = None
            self.cleanup_calls = []

        def save_settings(self, settings):
            self.saved_settings = dict(settings)

        def cleanup_serverpilot_logs(self, **kwargs):
            self.cleanup_calls.append(kwargs)
            return [tmp_path / "old-serverpilot.log"]

    class EmptyManager:
        active_servers = []

        def reconcile(self):
            return []

        def find_available_port(self, start):
            return start

    store = MaintenanceStore()
    window = MainWindow(EmptyManager(), store)
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    window.log_retention_input.setValue(45)

    window.cleanup_old_logs(silent=True)
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline and window.maintenance_worker is not None:
        app.processEvents()
        time.sleep(0.01)
    window.save_settings()
    app.processEvents()

    assert store.cleanup_calls[-1]["retention_days"] == 45
    assert store.saved_settings["log_retention_days"] == 45
    assert store.saved_settings["future_option"] == "preserved"
    event = window.activity_journal.recent(1)[0]
    assert event["type"] == "logs_cleaned"
    assert event["result"] == "success"
    assert window.activity_list.count() >= 2
    window.cancel_background_tasks()


def test_close_button_hides_without_stopping_when_menu_bar_is_available(
    tmp_path: Path,
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    manager = FakeManager(_server(project))
    window = _window(manager)
    window.set_menu_bar_available(True)
    event = QCloseEvent()

    window.closeEvent(event)

    assert not event.isAccepted()
    assert manager.events == []
    assert len(manager.active_servers) == 1


def test_slow_analysis_falls_back_to_a_quick_launchable_result(tmp_path: Path) -> None:
    import json

    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"dev": "node server.mjs"}}), encoding="utf-8"
    )

    class SlowCache:
        def analyze(self, path, cancel_requested):
            while not cancel_requested():
                time.sleep(0.01)
            raise InterruptedError("deadline")

    worker = LibraryAnalysisThread(
        [str(tmp_path)],
        1,
        cache=SlowCache(),
        timeout_seconds=0.05,
    )
    worker.start()
    assert worker.wait(5000)

    result = worker.results[str(tmp_path)]
    assert not isinstance(result, dict)
    assert [profile.script_name for profile in result.launch_profiles] == ["dev"]
