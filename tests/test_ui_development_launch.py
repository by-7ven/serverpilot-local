import os
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from serverpilot_local.core.models import (
    LaunchMode,
    LaunchProfile,
    ProjectAnalysis,
    ProjectState,
    ServerRecord,
)
from serverpilot_local.ui import main_window as main_window_module
from serverpilot_local.ui import components as components_module
from serverpilot_local.ui.components import (
    DynamicStartDialog,
    DynamicStartThread,
    LaunchConfigurationDialog,
    StaticStartDialog,
    StaticStartThread,
)
from serverpilot_local.ui.main_window import MainWindow


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _profile(project: Path, *, custom: bool = False) -> LaunchProfile:
    return LaunchProfile(
        id="custom-command" if custom else "npm-dev",
        mode=LaunchMode.CUSTOM if custom else LaunchMode.DEVELOPMENT,
        label="Commande personnalisée" if custom else "Serveur de développement",
        project_path=project,
        working_directory=project,
        command=(
            ("node", "dev server.js", "--port", "{port}")
            if custom
            else ("/tools/npm", "run", "dev", "--", "--port", "{port}")
        ),
        requested_port=4174,
        package_manager=None if custom else "npm",
        script_name=None if custom else "dev",
        project_type="Next.js",
        dependencies_present=True,
        custom=custom,
    )


def _analysis(project: Path, profile: LaunchProfile) -> ProjectAnalysis:
    return ProjectAnalysis(
        project_path=project,
        framework="Next.js",
        state=ProjectState.UNKNOWN,
        diagnostic="Un serveur de développement est disponible.",
        package_manager="npm",
        executable="/tools/npm",
        install_command=("/tools/npm", "install"),
        dependencies_present=True,
        launch_profiles=(profile,),
    )


def _server(project: Path, profile: LaunchProfile, identifier: str = "dynamic") -> ServerRecord:
    return ServerRecord(
        id=identifier,
        project_name=project.name,
        project_path=str(project),
        serve_path=str(project),
        port=profile.requested_port,
        url=f"http://localhost:{profile.requested_port}",
        pid=123,
        started_at="2026-07-16T10:00:00+00:00",
        log_path=str(project / "server.log"),
        token=f"serverpilot-{identifier}",
        server_type="development-server",
        project_type=profile.project_type,
        launch_mode=profile.mode.value,
        command_argv=profile.command,
        working_directory=str(project),
        requested_port=profile.requested_port,
        profile_id=profile.id,
        script_name=profile.script_name or "",
        custom_command=profile.custom,
        package_manager=profile.package_manager or "",
        profile_label=profile.label,
    )


def test_start_threads_stop_a_server_created_during_cancellation(tmp_path: Path) -> None:
    project = tmp_path / "site"
    project.mkdir()
    profile = _profile(project)
    created = _server(project, profile)

    class Manager:
        def __init__(self):
            self.stopped = []

        def start_target(self, target, *, preferred_port, cancel_event):
            cancel_event.set()
            return created

        def start_profile(
            self,
            current_profile,
            *,
            preferred_port,
            cancel_event,
            progress_callback,
        ):
            cancel_event.set()
            return created

        def stop(self, server_id):
            self.stopped.append(server_id)
            return True

    manager = Manager()
    static = StaticStartThread(
        manager,
        SimpleNamespace(project_path=project),
        4174,
    )
    dynamic = DynamicStartThread(manager, profile, 4174)
    static_results = []
    dynamic_results = []
    static.completed.connect(static_results.append)
    dynamic.completed.connect(dynamic_results.append)

    static.run()
    dynamic.run()

    assert manager.stopped == [created.id, created.id]
    assert static_results == [{"ok": False, "cancelled": True}]
    assert dynamic_results == [{"ok": False, "cancelled": True}]


class LaunchStore:
    settings = {"open_after_start": False, "stop_on_quit": False}

    def __init__(self, project: Path, saved_profile: LaunchProfile | None = None):
        self.data_dir = project / ".serverpilot-data"
        self.library = [{"projectName": project.name, "projectPath": str(project)}]
        self.saved_profile = saved_profile

    def load_launch_profile(self, _path):
        return self.saved_profile


class LaunchManager:
    def __init__(self):
        self.active_servers: list[ServerRecord] = []
        self.events: list[tuple[str, object]] = []

    def reconcile(self):
        return self.active_servers

    def find_available_port(self, start):
        return start

    def start_profile(self, profile, preferred_port=None, **kwargs):
        progress_callback = kwargs.get("progress_callback")
        if callable(progress_callback):
            progress_callback(str(Path(profile.project_path) / "server.log"))
        self.events.append(("start_profile", profile))
        server = _server(
            Path(profile.project_path),
            profile,
            identifier=f"dynamic-{len(self.events)}",
        )
        server.port = preferred_port or profile.requested_port
        server.url = f"http://localhost:{server.port}"
        self.active_servers = [server]
        return server

    def stop(self, server_id):
        self.events.append(("stop", server_id))
        self.active_servers = []
        return True


class EmptyRemoteShares:
    def share_for(self, _server_id):
        return None


def _window(project: Path, manager: LaunchManager, store: LaunchStore) -> MainWindow:
    _app()
    window = MainWindow(manager, store)
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    if window.analysis_worker is not None:
        window.analysis_worker.wait(1500)
    return window


def test_start_dialogs_expose_cancellation_without_error(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _app()
    project = tmp_path / "site"
    project.mkdir()
    profile = _profile(project)
    target = SimpleNamespace(project_path=project)
    monkeypatch.setattr(components_module.QTimer, "singleShot", lambda *_args: None)

    static_dialog = StaticStartDialog(LaunchManager(), target, 4174)
    static_dialog._completed({"ok": False, "cancelled": True})
    dynamic_dialog = DynamicStartDialog(LaunchManager(), profile, 4174)
    dynamic_dialog._completed({"ok": False, "cancelled": True})

    assert static_dialog.cancelled is True
    assert static_dialog.error == ""
    assert static_dialog.result() == QDialog.DialogCode.Rejected
    assert dynamic_dialog.cancelled is True
    assert dynamic_dialog.error == ""
    assert dynamic_dialog.result() == QDialog.DialogCode.Rejected


def test_launch_sheet_shows_exact_dynamic_command_directory_and_port(tmp_path: Path) -> None:
    _app()
    project = tmp_path / "site"
    project.mkdir()
    profile = _profile(project)
    dialog = LaunchConfigurationDialog(_analysis(project, profile), 4312)

    assert dialog.windowTitle() == "Lancer ce projet"
    assert "/tools/npm run dev -- --port 4312" in dialog.command_preview.text()
    assert str(project) in dialog.directory_preview.text()
    assert dialog.port_input.value() == 4312
    assert any(
        "prochain port libre" in label.text()
        for label in dialog.findChildren(main_window_module.QLabel)
    )

    dialog._validate_and_accept()

    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.selected_profile is not None
    assert dialog.selected_profile.requested_port == 4312


def test_custom_command_is_split_into_argv_and_requires_confirmation(
    tmp_path: Path, monkeypatch
) -> None:
    _app()
    project = tmp_path / "site"
    project.mkdir()
    analysis = ProjectAnalysis(
        project,
        "Projet web",
        ProjectState.UNKNOWN,
        "Commande personnalisée nécessaire.",
    )
    dialog = LaunchConfigurationDialog(analysis, 4400)
    dialog.custom_command.setText('node "dev server.js" --port {port}')
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )

    dialog._validate_and_accept()

    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.selected_profile is not None
    assert dialog.selected_profile.command == (
        "node",
        "dev server.js",
        "--port",
        "{port}",
    )
    assert dialog.selected_profile.custom is True


def test_first_dynamic_launch_uses_sheet_then_manager_profile(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    profile = _profile(project)
    analysis = _analysis(project, profile)
    manager = LaunchManager()
    window = _window(project, manager, LaunchStore(project))
    monkeypatch.setattr(
        "serverpilot_local.core.project_analyzer.analyze_project",
        lambda *_args, **_kwargs: analysis,
    )
    opened = []

    class AcceptedLaunchDialog:
        DialogCode = QDialog.DialogCode
        selected_kind = "dynamic"
        selected_profile = profile

        def __init__(self, current_analysis, requested_port, saved_profile, _parent):
            opened.append((current_analysis, requested_port, saved_profile))

        def setStyleSheet(self, _style):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

    class AcceptedStartDialog:
        DialogCode = QDialog.DialogCode

        def __init__(self, current_manager, current_profile, preferred_port, _parent):
            self.server = current_manager.start_profile(
                current_profile, preferred_port=preferred_port
            )

        def setStyleSheet(self, _style):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(main_window_module, "LaunchConfigurationDialog", AcceptedLaunchDialog)
    monkeypatch.setattr(main_window_module, "DynamicStartDialog", AcceptedStartDialog)
    notifications = []
    window.set_notifier(lambda title, message: notifications.append((title, message)))
    assert notifications == []

    window.start_server(str(project))

    assert len(opened) == 1
    assert opened[0][2] is None
    assert [event[0] for event in manager.events] == ["start_profile"]
    assert manager.active_servers[0].server_type == "development-server"
    assert len(notifications) == 1
    assert notifications[0][0] == "Lancement terminé"
    assert "port 4174" in notifications[0][1]


def test_stopped_dynamic_project_shares_new_server_once_without_opening_local_url(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    profile = _profile(project)
    analysis = _analysis(project, profile)
    manager = LaunchManager()
    window = MainWindow(
        manager,
        LaunchStore(project, profile),
        remote_shares=EmptyRemoteShares(),
    )
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    window.settings["open_after_start"] = True
    window.project_analyses[str(project.resolve())] = analysis
    shared = []
    opened = []
    monkeypatch.setattr(window, "show_remote_share", shared.append)
    monkeypatch.setattr(window, "_open_url", opened.append)

    class AcceptedStartDialog:
        DialogCode = QDialog.DialogCode

        def __init__(self, current_manager, current_profile, preferred_port, _parent):
            self.server = current_manager.start_profile(
                current_profile,
                preferred_port=preferred_port,
            )
            self.server.port = 4999
            self.server.url = "http://localhost:4999"

        def setStyleSheet(self, _style):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(main_window_module, "DynamicStartDialog", AcceptedStartDialog)

    window.share_project(str(project))

    assert shared == ["dynamic-1"]
    assert manager.active_servers[0].port == 4999
    assert opened == []
    assert window._pending_starts == {}
    window.cancel_background_tasks()


def test_cancelled_dynamic_start_is_silent(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "site"
    project.mkdir()
    profile = _profile(project)
    manager = LaunchManager()
    window = _window(project, manager, LaunchStore(project, profile))
    notifications = []
    window.set_notifier(lambda title, message: notifications.append((title, message)))

    class CancelledStartDialog:
        DialogCode = QDialog.DialogCode
        server = None
        error = ""
        cancelled = True
        modify_requested = False

        def __init__(self, *_args, **_kwargs):
            pass

        def setStyleSheet(self, _style):
            pass

        def exec(self):
            return QDialog.DialogCode.Rejected

    monkeypatch.setattr(main_window_module, "DynamicStartDialog", CancelledStartDialog)

    continued = []
    window._launch_dynamic_profile(
        profile,
        _analysis(project, profile),
        None,
        on_started=continued.append,
        open_after_start=False,
    )

    assert notifications == []
    assert continued == []
    assert "annulé" in window.statusBar().currentMessage().lower()
    window.cancel_background_tasks()


def test_dynamic_relaunch_notifies_when_previous_server_cannot_stop(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    profile = _profile(project)

    class RefusingManager(LaunchManager):
        def stop(self, server_id):
            self.events.append(("stop", server_id))
            return False

    manager = RefusingManager()
    previous = _server(project, profile, "previous")
    manager.active_servers = [previous]
    window = _window(project, manager, LaunchStore(project, profile))
    notifications = []
    window.set_notifier(lambda title, message: notifications.append((title, message)))
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args, **_kwargs: None)

    window._launch_dynamic_profile(profile, _analysis(project, profile), previous)

    assert manager.events == [("stop", "previous")]
    assert notifications[0][0] == "Échec du lancement"
    assert "précédent" in notifications[0][1]
    window.cancel_background_tasks()


def test_saved_profile_skips_configuration_sheet(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "site"
    project.mkdir()
    profile = _profile(project)
    analysis = _analysis(project, profile)
    manager = LaunchManager()
    window = _window(project, manager, LaunchStore(project, profile))
    monkeypatch.setattr(
        "serverpilot_local.core.project_analyzer.analyze_project",
        lambda *_args, **_kwargs: analysis,
    )

    class UnexpectedLaunchDialog:
        def __init__(self, *_args, **_kwargs):
            raise AssertionError("Le profil réussi doit être réutilisé sans nouvelle feuille.")

    class AcceptedStartDialog:
        DialogCode = QDialog.DialogCode

        def __init__(self, current_manager, current_profile, preferred_port, _parent):
            self.server = current_manager.start_profile(
                current_profile, preferred_port=preferred_port
            )

        def setStyleSheet(self, _style):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(main_window_module, "LaunchConfigurationDialog", UnexpectedLaunchDialog)
    monkeypatch.setattr(main_window_module, "DynamicStartDialog", AcceptedStartDialog)

    window.start_server(str(project))

    assert [event[0] for event in manager.events] == ["start_profile"]
    assert manager.events[0][1].id == profile.id


def test_failed_mode_change_restores_previous_dynamic_server(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    previous_profile = _profile(project)
    new_profile = LaunchProfile(
        **{
            **previous_profile.__dict__,
            "id": "npm-preview",
            "mode": LaunchMode.PREVIEW,
            "label": "Aperçu du framework",
            "script_name": "preview",
        }
    )
    manager = LaunchManager()
    previous = _server(project, previous_profile, "previous")
    manager.active_servers = [previous]
    window = _window(project, manager, LaunchStore(project, previous_profile))
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )

    class FailedStartDialog:
        DialogCode = QDialog.DialogCode
        server = None

        def __init__(self, *_args, **_kwargs):
            pass

        def setStyleSheet(self, _style):
            pass

        def exec(self):
            return QDialog.DialogCode.Rejected

    monkeypatch.setattr(main_window_module, "DynamicStartDialog", FailedStartDialog)

    window._launch_dynamic_profile(
        new_profile,
        _analysis(project, new_profile),
        previous,
    )

    assert [event[0] for event in manager.events] == ["stop", "start_profile"]
    assert manager.events[-1][1].id == previous_profile.id
    assert manager.active_servers
