from pathlib import Path
from uuid import uuid4

from PySide6.QtWidgets import QApplication, QMessageBox

from serverpilot_local.core.change_tracker import fingerprint_project
from serverpilot_local.core.change_tracker import ProjectFingerprint
from serverpilot_local.core.manager import ServerManager
from serverpilot_local.core.models import WorkspaceRecord
from serverpilot_local.core.store import AppStore
from serverpilot_local.ui.main_window import MainWindow


def test_workspace_starts_and_stops_static_projects_best_effort(
    tmp_path: Path,
    monkeypatch,
) -> None:
    projects = []
    store = AppStore(tmp_path / "data")
    for name in ("site-one", "site-two"):
        project = tmp_path / name
        project.mkdir()
        (project / "index.html").write_text(name, encoding="utf-8")
        store.add_project(project)
        projects.append(str(project.resolve()))
    workspace = store.save_workspace(
        WorkspaceRecord(
            id=str(uuid4()),
            name="Sites clients",
            project_paths=tuple(projects),
        )
    )
    monkeypatch.setattr(QMessageBox, "information", lambda *args, **kwargs: None)

    app = QApplication.instance() or QApplication([])
    manager = ServerManager(store)
    window = MainWindow(manager, store)
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    if window.analysis_worker is not None:
        window.analysis_worker.wait(2000)
    app.processEvents()
    try:
        window.start_workspace(workspace.id)
        assert {record.project_path for record in manager.active_servers} == set(projects)

        window.stop_workspace(workspace.id)
        assert manager.active_servers == []
    finally:
        manager.stop_all()
        window.close()
        app.processEvents()


def test_change_result_only_marks_and_never_rebuilds(tmp_path: Path) -> None:
    project = tmp_path / "site"
    project.mkdir()
    source = project / "index.html"
    source.write_text("before", encoding="utf-8")
    store = AppStore(tmp_path / "data")
    store.add_project(project)
    app = QApplication.instance() or QApplication([])

    class Manager:
        active_servers = []

        def reconcile(self):
            return []

    window = MainWindow(Manager(), store)
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    before = fingerprint_project(project)
    window._change_check_completed(str(project), before, "")
    source.write_text("after", encoding="utf-8")
    after = fingerprint_project(project)
    window._change_check_completed(str(project), after, "")

    assert str(project.resolve()) in window.changed_projects
    assert window._manager_servers() == []
    window.close()
    app.processEvents()


def test_truncated_change_result_is_never_reported_as_unchanged(tmp_path: Path) -> None:
    project = tmp_path / "large-site"
    project.mkdir()
    app = QApplication.instance() or QApplication([])

    class Manager:
        active_servers = []

        def reconcile(self):
            return []

    window = MainWindow(Manager(), AppStore(tmp_path / "data"))
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    analysis = {"project_path": str(project), "state": "ready"}
    window.project_analyses[str(project.resolve())] = analysis
    result = ProjectFingerprint(project, "partial", 2000, 1, True)

    window._change_check_completed(str(project), result, "")

    assert str(project.resolve()) not in window.project_fingerprints
    assert window.project_analyses[str(project.resolve())] is analysis
    assert "trop volumineux" in window.statusBar().currentMessage()
    window.close()
    app.processEvents()
