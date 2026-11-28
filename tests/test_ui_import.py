from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from serverpilot_local.core.store import AppStore
from serverpilot_local.ui.components import ProjectDropZone, ProjectImportDialog
from serverpilot_local.ui.main_window import MainWindow


def app() -> QApplication:
    return QApplication.instance() or QApplication([])


class EmptyManager:
    active_servers = []

    def reconcile(self):
        return []

    def find_available_port(self, start: int) -> int:
        return start


def test_drop_zone_is_ready_for_multiple_local_folders() -> None:
    application = app()
    zone = ProjectDropZone()

    assert zone.acceptDrops()
    assert "plusieurs dossiers" in zone.title.text()

    zone.deleteLater()
    application.processEvents()


def test_import_dialog_explains_detection_and_launch_command(
    tmp_path: Path,
) -> None:
    application = app()
    site = tmp_path / "site-client"
    site.mkdir()
    (site / "index.html").write_text("<h1>Site client</h1>", encoding="utf-8")

    dialog = ProjectImportDialog(
        [str(site)],
        known_paths=[],
        saved_profiles={},
        requested_port=4312,
    )
    assert dialog.worker is not None
    assert dialog.worker.wait(4000)
    application.processEvents()

    assert len(dialog._candidates) == 1
    assert dialog.tree.topLevelItem(0).text(1) == "Site HTML"
    assert "4312" in dialog.command_label.text()
    assert "index.html" in dialog.reason_label.text()
    assert dialog.primary_button.isEnabled()

    dialog._accept_selected()
    assert len(dialog.selected_candidates) == 1
    dialog.deleteLater()
    application.processEvents()


def test_invalid_import_cannot_be_selected(tmp_path: Path) -> None:
    application = app()
    invalid = tmp_path / "fichier.txt"
    invalid.write_text("pas un projet", encoding="utf-8")

    dialog = ProjectImportDialog(
        [str(invalid)],
        known_paths=[],
        saved_profiles={},
        requested_port=4312,
    )
    assert dialog.worker is not None
    assert dialog.worker.wait(4000)
    application.processEvents()

    item = dialog.tree.topLevelItem(0)
    item.setCheckState(0, Qt.CheckState.Checked)
    application.processEvents()

    assert dialog._selected() == ()
    assert not dialog.primary_button.isEnabled()
    assert dialog.cancel_and_wait()
    dialog.deleteLater()
    application.processEvents()


def test_worker_failure_releases_the_dialog(
    tmp_path: Path,
    monkeypatch,
) -> None:
    application = app()
    project = tmp_path / "site"
    project.mkdir()

    from serverpilot_local.core import import_planner

    monkeypatch.setattr(
        import_planner,
        "analyze_import_candidates",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("volume indisponible")),
    )
    dialog = ProjectImportDialog(
        [str(project)],
        known_paths=[],
        saved_profiles={},
        requested_port=4312,
    )
    worker = dialog.worker
    assert worker is not None and worker.wait(4000)
    application.processEvents()

    assert not dialog._analysis_running
    assert dialog.cancel_button.text() == "Fermer"
    assert "volume indisponible" in dialog.diagnostic_label.text()
    assert not dialog.primary_button.isEnabled()
    dialog.deleteLater()
    application.processEvents()


def test_suggestions_cannot_restart_while_analysis_is_running(tmp_path: Path) -> None:
    application = app()
    project = tmp_path / "conteneur"
    project.mkdir()
    dialog = ProjectImportDialog(
        [str(project)],
        known_paths=[],
        saved_profiles={},
        requested_port=4312,
    )
    worker = dialog.worker
    assert worker is not None and worker.wait(4000)
    application.processEvents()

    original = list(dialog._paths)
    dialog._current_suggestions = (tmp_path / "enfant",)
    dialog._analysis_running = True
    dialog._use_suggestions()

    assert dialog._paths == original
    dialog._analysis_running = False
    dialog.deleteLater()
    application.processEvents()

def test_completed_import_preserves_active_server_registry(
    tmp_path: Path,
    monkeypatch,
) -> None:
    application = app()
    site = tmp_path / "site-client"
    site.mkdir()
    (site / "index.html").write_text("<h1>Site client</h1>", encoding="utf-8")
    store = AppStore(tmp_path / "data")
    store.active_path.write_text('{"sentinel": true}\n', encoding="utf-8")
    active_before = store.active_path.read_bytes()

    from serverpilot_local.core.import_planner import analyze_import_candidates

    candidates = analyze_import_candidates([site])
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda *args, **kwargs: QMessageBox.StandardButton.Ok,
    )
    active = SimpleNamespace(
        id="server-actif",
        project_path=str(tmp_path / "autre-site"),
        project_name="Autre site",
        serve_path=str(tmp_path / "autre-site"),
        port=4399,
        pid=9876,
        status="running",
        url="http://autre-site.localhost:4399",
        started_at="2026-07-25T12:00:00+00:00",
        project_type="Site HTML",
        note="",
    )

    class ActiveManager(EmptyManager):
        active_servers = [active]

        def reconcile(self):
            return list(self.active_servers)

    manager = ActiveManager()
    before = (active.pid, active.port, active.status)
    window = MainWindow(manager, store)
    window.uptime_timer.stop()
    window.reconcile_timer.stop()

    result = window._complete_project_import(candidates)

    assert result is not None
    assert result.added == (site.resolve(),)
    assert store.active_path.read_bytes() == active_before
    assert store.history[0]["projectPath"] == str(site.resolve())
    assert (active.pid, active.port, active.status) == before
    assert manager.active_servers == [active]

    if window.analysis_worker is not None:
        window.analysis_worker.wait(4000)
    manager.active_servers = []
    window.close()
    application.processEvents()
