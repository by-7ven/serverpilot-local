from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QScrollArea, QToolButton

from serverpilot_local.core.store import AppStore
from serverpilot_local.ui.components import (
    ProjectRow,
    ServerCard,
    WorkspaceCard,
    format_project_recency,
)
from serverpilot_local.ui.main_window import MainWindow
from serverpilot_local.ui.styles import APP_STYLESHEET


def app() -> QApplication:
    return QApplication.instance() or QApplication([])


def menu_labels(widget) -> list[str]:
    button = widget.findChild(QToolButton, "MoreButton")
    assert button is not None
    assert button.menu() is not None
    return [action.text() for action in button.menu().actions() if not action.isSeparator()]


def test_project_recency_uses_compact_french_labels() -> None:
    now = datetime(2026, 7, 29, 12, 0, tzinfo=timezone.utc)
    assert (
        format_project_recency("2026-07-29T11:42:00+00:00", now)
        == "Lancé il y a 18 min"
    )
    assert format_project_recency("2026-07-28T10:00:00+00:00", now) == "Lancé hier"
    assert format_project_recency("", now) == ""


def test_project_primary_action_keeps_the_global_accent_style() -> None:
    assert "QPushButton#PrimaryButton" in APP_STYLESHEET
    assert "QFrame#ProjectRow QPushButton#PrimaryButton" not in APP_STYLESHEET


def test_server_card_keeps_only_two_primary_actions_visible(tmp_path: Path) -> None:
    application = app()
    project = tmp_path / "site"
    project.mkdir()
    server = SimpleNamespace(
        id="server-1",
        project_name="Site client",
        project_path=str(project),
        serve_path=str(project),
        project_type="Site statique",
        url="http://site-client.localhost:4174",
        status="running",
        started_at="2026-07-18T10:00:00+00:00",
        pid=123,
        note="",
    )

    card = ServerCard(server)
    labels = [button.text() for button in card.findChildren(QPushButton)]

    assert labels == ["Arrêter", "Ouvrir"]
    assert menu_labels(card) == [
        "Copier l'adresse",
        "Afficher le journal",
        "Aperçu sur téléphone",
        "Partager sur Internet",
        "Afficher dans Finder",
    ]
    card.deleteLater()
    application.processEvents()


def test_development_server_disables_phone_preview(tmp_path: Path) -> None:
    application = app()
    project = tmp_path / "dev-site"
    project.mkdir()
    server = SimpleNamespace(
        id="server-dev",
        project_name="Application",
        project_path=str(project),
        serve_path=str(project),
        project_type="Vite",
        server_type="development-server",
        url="http://application.localhost:4174",
        status="running",
        started_at="2026-07-18T10:00:00+00:00",
        pid=456,
        note="",
    )
    card = ServerCard(server)
    button = card.findChild(QToolButton, "MoreButton")
    assert button is not None and button.accessibleName()
    phone = next(action for action in button.menu().actions() if "téléphone" in action.text())
    assert not phone.isEnabled()
    assert "sites statiques" in phone.toolTip()
    card.deleteLater()
    application.processEvents()


def test_workspace_card_moves_edit_to_overflow_menu() -> None:
    application = app()
    workspace = SimpleNamespace(id="clients", name="Sites clients")

    card = WorkspaceCard(workspace, ["Portfolio", "Cabinet"], 1)
    labels = [button.text() for button in card.findChildren(QPushButton)]

    assert labels == ["Tout arrêter", "Tout lancer"]
    assert menu_labels(card) == ["Modifier l'espace", "Supprimer l'espace"]
    card.deleteLater()
    application.processEvents()


def test_project_row_hides_secondary_metadata_when_compact(tmp_path: Path) -> None:
    application = app()
    project = tmp_path / "site"
    project.mkdir()
    entry = SimpleNamespace(projectPath=str(project), displayName="Site client")
    analysis = SimpleNamespace(
        project_path=str(project),
        framework="Astro",
        state="ready",
        launch_profiles=(),
        build_command=None,
    )
    row = ProjectRow(entry, analysis=analysis, changed=True)
    row.show()

    row.resize(760, 68)
    application.processEvents()
    assert not row.framework_label.isVisible()
    assert row.change_badge is not None and row.change_badge.isVisible()

    row.resize(680, 68)
    application.processEvents()
    assert not row.change_badge.isVisible()

    row.resize(820, 68)
    application.processEvents()
    assert row.framework_label.isVisible()
    row.close()
    application.processEvents()


def test_main_window_uses_compact_sidebar_and_margins(tmp_path: Path) -> None:
    application = app()

    class Manager:
        active_servers = []

        def reconcile(self):
            return []

    window = MainWindow(Manager(), AppStore(tmp_path / "data"))
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    assert window.minimumWidth() == 960
    assert window.minimumHeight() == 680

    window.resize(1000, 700)
    window.show()
    application.processEvents()
    assert window.sidebar.width() == 200
    assert window._content_layouts[0].contentsMargins().left() == 20

    window.resize(1220, 780)
    application.processEvents()
    assert window.sidebar.width() == 224
    assert window._content_layouts[0].contentsMargins().left() == 28
    window.close()
    application.processEvents()


def test_project_list_has_no_horizontal_overflow_at_1040(tmp_path: Path) -> None:
    application = app()
    project = tmp_path / ("projet-client-avec-un-nom-particulierement-long-" * 2)
    project.mkdir()
    (project / "index.html").write_text("<h1>Test</h1>", encoding="utf-8")
    store = AppStore(tmp_path / "data")
    store.add_project(project)
    store.update_project_details(
        project,
        display_name="Projet client avec un nom très long " * 3,
        tags=[],
    )

    class Manager:
        active_servers = []

        def reconcile(self):
            return []

    window = MainWindow(Manager(), store)
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    window.resize(1040, 700)
    window.show()
    if window.analysis_worker is not None:
        window.analysis_worker.wait(2000)
    application.processEvents()

    scroll = window.projects_page.findChild(QScrollArea)
    assert scroll is not None
    assert scroll.horizontalScrollBar().maximum() == 0
    window.close()
    application.processEvents()


def test_project_center_shows_groups_counts_and_search_shortcut(tmp_path: Path) -> None:
    application = app()
    favorite = tmp_path / "favorite"
    recent = tmp_path / "recent"
    other = tmp_path / "other"
    for project in (favorite, recent, other):
        project.mkdir()
        (project / "index.html").write_text("<h1>Test</h1>", encoding="utf-8")
    store = AppStore(tmp_path / "data")
    store.add_project(
        favorite,
        favorite=True,
        lastStartedAt="2026-07-29T10:00:00+00:00",
    )
    store.add_project(recent, last_started_at="2026-07-28T10:00:00+00:00")
    store.add_project(other)

    class Manager:
        active_servers = []

        def reconcile(self):
            return []

    window = MainWindow(Manager(), store)
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    if window.analysis_worker is not None:
        window.analysis_worker.wait(2000)
    application.processEvents()
    window._fill_projects()

    headings = []
    for index in range(window.projects_list.count()):
        widget = window.projects_list.itemAt(index).widget()
        if isinstance(widget, QLabel) and widget.objectName() == "ListSection":
            headings.append(widget.text())
    assert headings == ["Favoris", "Récents", "Autres projets"]
    assert window.filter_buttons["all"].text() == "Tous · 3"
    assert window.filter_buttons["favorites"].text() == "Favoris · 1"

    window.show()
    application.processEvents()
    shortcuts = {
        shortcut.key().toString(QKeySequence.SequenceFormat.PortableText)
        for shortcut in window.findChildren(QShortcut)
    }
    assert "Meta+K" in shortcuts
    assert "Ctrl+K" not in shortcuts
    window._show_page(3)
    window.focus_project_search()
    application.processEvents()
    assert window.pages.currentIndex() == 0
    assert window.project_search.hasFocus()
    window.project_search.setText("recent")
    window.clear_project_search()
    assert window.project_search.text() == ""
    window.cancel_background_tasks()
    window.close()
    application.processEvents()


def test_menu_snapshot_deduplicates_canonical_paths_and_legacy_recency(
    tmp_path: Path,
) -> None:
    application = app()
    active_path = tmp_path / "active"
    recent_path = tmp_path / "recent"
    active_path.mkdir()
    recent_path.mkdir()

    class Store:
        data_dir = tmp_path / "data"
        settings = {"open_after_start": False, "stop_on_quit": False}
        library = [
            {
                "projectName": "Actif dupliqué",
                "projectPath": str(active_path / ".." / "active"),
                "favorite": True,
            },
            {
                "projectName": "Récent",
                "projectPath": str(recent_path),
                "last_started_at": "2026-07-28T10:00:00+00:00",
            },
            {
                "projectName": "Récent dupliqué",
                "projectPath": str(recent_path / ".." / "recent"),
                "favorite": True,
            },
        ]

    class Manager:
        active_servers = [
            SimpleNamespace(
                project_name="Actif",
                project_path=str(active_path),
                port=4174,
                url="http://localhost:4174",
                status="running",
            )
        ]

        def reconcile(self):
            return self.active_servers

    window = MainWindow(Manager(), Store())
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    snapshot = window.menu_snapshot()

    assert [item["name"] for item in snapshot["active"]] == ["Actif"]
    assert [item["name"] for item in snapshot["quick"]] == ["Récent"]
    assert snapshot["quick"][0]["exists"] is True
    window.cancel_background_tasks()
    window.close()
    application.processEvents()


def test_background_analysis_does_not_send_a_notification(tmp_path: Path) -> None:
    application = app()
    project = tmp_path / "site"
    project.mkdir()
    (project / "index.html").write_text("<h1>Test</h1>", encoding="utf-8")
    store = AppStore(tmp_path / "data")
    store.add_project(project)

    class Manager:
        active_servers = []

        def reconcile(self):
            return []

    window = MainWindow(Manager(), store)
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    if window.analysis_worker is not None:
        window.analysis_worker.wait(2000)
    application.processEvents()
    notifications = []
    window.set_notifier(lambda title, message: notifications.append((title, message)))

    window.reanalyze_project(str(project))
    if window.analysis_worker is not None:
        window.analysis_worker.wait(2000)
    application.processEvents()

    assert notifications == []
    window.cancel_background_tasks()
    window.close()
    application.processEvents()
