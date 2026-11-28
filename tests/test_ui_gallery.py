from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QLabel

from serverpilot_local.core.store import AppStore
from serverpilot_local.ui.components import LiveSiteHero, ProjectCard, ProjectRow, tech_badge
from serverpilot_local.ui.main_window import MainWindow


def app() -> QApplication:
    return QApplication.instance() or QApplication([])


def flush() -> None:
    app().processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app().processEvents()


def make_window(tmp_path: Path, servers=()) -> MainWindow:
    application = app()
    for name in ("alpha", "beta"):
        project = tmp_path / name
        project.mkdir()
        (project / "index.html").write_text("<h1>Test</h1>", encoding="utf-8")
    store = AppStore(tmp_path / "data")
    store.add_project(tmp_path / "alpha")
    store.add_project(tmp_path / "beta")

    class Manager:
        active_servers = list(servers)

        def reconcile(self):
            return []

    window = MainWindow(Manager(), store)
    window.uptime_timer.stop()
    window.reconcile_timer.stop()
    if window.analysis_worker is not None:
        window.analysis_worker.wait(2000)
    application.processEvents()
    return window


def test_projects_are_shown_as_gallery_cards_by_default(tmp_path: Path) -> None:
    window = make_window(tmp_path)
    window._fill_projects()
    flush()
    cards = window.findChildren(ProjectCard)
    assert {Path(card.path).name for card in cards} == {"alpha", "beta"}
    assert all(card.thumbnail_label.pixmap() is not None for card in cards)
    assert not window.project_drop_zone.isVisible()


def test_list_view_switch_is_remembered(tmp_path: Path) -> None:
    window = make_window(tmp_path)
    window._set_project_view("list")
    flush()
    rows = [row for row in window.findChildren(ProjectRow) if not isinstance(row, ProjectCard)]
    assert {Path(row.path).name for row in rows} == {"alpha", "beta"}
    assert not [card for card in window.findChildren(ProjectCard) if card.isVisible()]
    assert window.settings["project_view"] == "list"


def test_running_site_is_featured_at_the_top(tmp_path: Path) -> None:
    project = tmp_path / "alpha"
    server = SimpleNamespace(
        id="server-1",
        project_name="alpha",
        project_path=str(project),
        serve_path=str(project),
        project_type="Site HTML",
        url="http://localhost:4174",
        status="running",
        started_at="2026-07-18T10:00:00+00:00",
        pid=123,
        note="",
    )
    window = make_window(tmp_path, servers=[server])
    window._fill_projects()
    flush()
    heroes = window.findChildren(LiveSiteHero)
    assert heroes and {hero.server_id for hero in heroes} == {"server-1"}


def test_tech_badges_are_recognisable() -> None:
    assert tech_badge("React + Vite")[0] == "R"
    assert tech_badge("Site HTML")[0] == "H"
    assert tech_badge("Projet web")[0] == "P"


def test_sidebar_keeps_only_projects_and_spaces(tmp_path: Path) -> None:
    window = make_window(tmp_path)
    assert [button.text().strip() for button in window.nav_buttons] == [
        "Projets",
        "Espaces",
        "Réglages",
    ]
    window._show_page(5)
    assert [button.isChecked() for button in window.nav_buttons] == [False, False, True]
    window._show_page(4)  # le journal reste accessible depuis les Réglages
    assert window.pages.currentIndex() == 4
    assert window.nav_buttons[2].isChecked()


def test_status_badge_points_to_projects_that_need_attention(tmp_path: Path) -> None:
    window = make_window(tmp_path)
    window._attention_count = 3
    window._update_global_status()
    assert window.global_status_label.text() == "3 projets à vérifier"
    window._open_global_status()
    assert window.project_filter == "attention"


def test_project_page_lists_its_own_history(tmp_path: Path) -> None:
    window = make_window(tmp_path)
    project = str(tmp_path / "alpha")
    window.activity_journal.record("site_started", project, "Site lancé sur le port 4174.", "success")
    window.activity_journal.record("site_started", str(tmp_path / "beta"), "Autre projet.", "success")
    window.show_project_details(project)
    flush()
    texts = [label.text() for label in window.project_detail_page.findChildren(QLabel)]
    assert "Historique" in texts
    assert texts.count("Site lancé") == 1


def test_running_project_page_shows_live_logs(tmp_path: Path) -> None:
    project = tmp_path / "alpha"
    log = tmp_path / "server.log"
    log.write_text(
        "[ServerPilot] Démarrage de ['npm', 'run', 'dev']\nServeur sur http://127.0.0.1:4174\nGET / 200\n",
        encoding="utf-8",
    )
    server = SimpleNamespace(
        id="server-1",
        project_name="alpha",
        project_path=str(project),
        serve_path=str(project),
        project_type="Site HTML",
        url="http://localhost:4174",
        status="running",
        started_at="2026-07-18T10:00:00+00:00",
        pid=123,
        note="",
        log_path=str(log),
    )
    window = make_window(tmp_path, servers=[server])
    window.show_project_details(str(project))
    flush()
    window._refresh_detail_log()
    view = window._detail_log_view
    assert view is not None
    assert "GET / 200" in view.toPlainText()
    assert "Démarrage de" not in view.toPlainText()


def test_sidebar_spaces_filter_the_gallery(tmp_path: Path) -> None:
    window = make_window(tmp_path)
    saved = window.store.save_workspace(
        {"id": "space-1", "name": "Clients", "projectPaths": [str(tmp_path / "alpha")]}
    )
    window.store.save_workspace(
        {"id": "space-empty", "name": "Vide", "projectPaths": [str(tmp_path / "disparu")]}
    )
    window.refresh_all()
    flush()
    assert list(window._space_buttons) == [saved.id]  # les espaces vides sont masqués
    window.show_workspace_projects(saved.id)
    flush()
    cards = window.findChildren(ProjectCard)
    assert {Path(card.path).name for card in cards} == {"alpha"}
    assert window._space_buttons[saved.id].isChecked()
    assert not window.nav_buttons[0].isChecked()
    window.show_workspace_projects(None)
    flush()
    assert {Path(card.path).name for card in window.findChildren(ProjectCard)} == {"alpha", "beta"}


def test_menu_actions_run_after_the_menu_closes(tmp_path: Path) -> None:
    from PySide6.QtWidgets import QToolButton

    window = make_window(tmp_path)
    window._fill_projects()
    flush()
    card = window.findChildren(ProjectCard)[0]
    received: list[str] = []
    card.finder_requested.connect(received.append)
    menu = card.findChild(QToolButton, "MoreButton").menu()
    action = next(a for a in menu.actions() if a.text() == "Afficher dans Finder")
    action.trigger()
    assert received == []  # rien pendant le clic : le menu peut finir son travail
    flush()
    assert received == [card.path]


def test_background_threads_are_stopped_before_quitting(tmp_path: Path) -> None:
    import time as _time

    from PySide6.QtCore import QThread

    class Slow(QThread):
        def run(self) -> None:
            while not self.isInterruptionRequested():
                _time.sleep(0.01)

    window = make_window(tmp_path)
    worker = Slow(window)
    worker.start()
    window._stop_background_threads()
    assert not worker.isRunning()
