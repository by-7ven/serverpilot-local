import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMenu

from serverpilot_local.core.models import ServerRecord
from serverpilot_local.ui.menu_bar import MenuBarController, create_menu_bar_icon


def _server(name: str, port: int, identifier: str) -> ServerRecord:
    return ServerRecord(
        id=identifier,
        project_name=name,
        project_path=f"/tmp/{name}",
        serve_path=f"/tmp/{name}/dist",
        port=port,
        url=f"http://localhost:{port}",
        pid=123,
        started_at="2026-07-15T10:00:00+00:00",
        log_path=str(Path("/tmp") / f"{identifier}.log"),
        token=f"serverpilot-{identifier}",
    )


def _active_snapshot(*servers: ServerRecord) -> dict:
    return {
        "active_count": len(servers),
        "active": tuple(
            {
                "name": server.project_name,
                "path": server.project_path,
                "port": server.port,
                "url": server.url,
                "status": server.status,
            }
            for server in servers
        ),
        "quick": (),
    }


def _controller(snapshot=None):
    app = QApplication.instance() or QApplication([])
    events = []
    state = {"snapshot": snapshot or {}}

    def stop_all():
        events.append("stop-all")
        state["snapshot"] = {}
        return True

    controller = MenuBarController(
        show_window=lambda: events.append("show"),
        stop_all=stop_all,
        request_quit=lambda: events.append("quit"),
        snapshot=lambda: state["snapshot"],
        primary_project=lambda path: events.append(("primary", path)),
        show_project=lambda path: events.append(("details", path)),
        stop_project=lambda path: events.append(("stop", path)),
        share_project=lambda path: events.append(("share", path)),
        copy_share=lambda path: events.append(("copy-share", path)),
        stop_share=lambda path: events.append(("stop-share", path)),
        parent=app,
        show_icon=False,
    )
    return app, controller, events


def test_template_server_icon_is_not_empty() -> None:
    app = QApplication.instance() or QApplication([])
    icon = create_menu_bar_icon()
    assert app is not None
    assert not icon.isNull()
    assert icon.isMask()


def test_menu_without_servers_has_disabled_stop_action() -> None:
    _app, controller, events = _controller()
    actions = {action.text(): action for action in controller.menu.actions() if action.text()}
    assert "ServerPilot Local · Aucun site actif" in actions
    assert not actions["Tout arrêter"].isEnabled()
    actions["Afficher ServerPilot Local"].trigger()
    actions["Quitter ServerPilot Local"].trigger()
    assert events == ["show", "quit"]


def test_menu_opens_the_correct_server_and_stops_all() -> None:
    portfolio = _server("Portfolio", 4174, "one")
    avocat = _server("Avocat", 4175, "two")
    _app, controller, events = _controller(_active_snapshot(portfolio, avocat))
    actions = {action.text(): action for action in controller.menu.actions() if action.text()}
    assert "ServerPilot Local · 2 sites actifs" in actions
    avocat_menu = actions["Avocat  ·  :4175"].menu()
    assert avocat_menu is not None
    avocat_actions = {action.text(): action for action in avocat_menu.actions()}
    avocat_actions["Ouvrir"].trigger()
    assert events == [("primary", "/tmp/Avocat")]
    actions["Tout arrêter"].trigger()
    assert events[-1] == "stop-all"
    assert "ServerPilot Local · Aucun site actif" in {
        action.text() for action in controller.menu.actions() if action.text()
    }


def test_failed_stop_all_restores_the_main_window() -> None:
    app = QApplication.instance() or QApplication([])
    events = []
    controller = MenuBarController(
        show_window=lambda: events.append("show"),
        stop_all=lambda: False,
        request_quit=lambda: None,
        snapshot=lambda: _active_snapshot(_server("Portfolio", 4174, "one")),
        parent=app,
        show_icon=False,
    )

    controller._stop_all()

    assert events == ["show"]


def test_menu_has_contextual_active_actions(tmp_path: Path) -> None:
    project = tmp_path / "portfolio"
    project.mkdir()
    server = _server("Portfolio", 4174, "one")
    server.project_path = str(project)
    app = QApplication.instance() or QApplication([])
    events = []
    controller = MenuBarController(
        show_window=lambda: events.append("show"),
        stop_all=lambda: True,
        request_quit=lambda: None,
        snapshot=lambda: _active_snapshot(server),
        primary_project=lambda path: events.append(("primary", path)),
        show_project=lambda path: events.append(("details", path)),
        stop_project=lambda path: events.append(("stop", path)),
        share_project=lambda path: events.append(("share", path)),
        parent=app,
        show_icon=False,
    )

    project_menu = next(
        action.menu()
        for action in controller.menu.actions()
        if action.text() == "Portfolio  ·  :4174"
    )
    actions = {action.text(): action for action in project_menu.actions()}
    actions["Fiche projet"].trigger()
    actions["Partager sur Internet"].trigger()
    actions["Arrêter"].trigger()

    assert events == [
        ("details", str(project)),
        ("share", str(project)),
        ("stop", str(project)),
    ]
    assert "Lancement rapide" not in {
        action.text() for action in controller.menu.actions()
    }


def test_quick_launch_is_bounded_and_handles_missing_projects(tmp_path: Path) -> None:
    projects = []
    for index in range(7):
        path = tmp_path / f"site-{index}"
        if index != 0:
            path.mkdir()
        projects.append({"name": f"Site {index}", "path": str(path), "exists": index != 0})
    app = QApplication.instance() or QApplication([])
    events = []
    controller = MenuBarController(
        show_window=lambda: None,
        stop_all=lambda: True,
        request_quit=lambda: None,
        snapshot=lambda: {"active_count": 0, "active": (), "quick": projects},
        primary_project=lambda path: events.append(("launch", path)),
        show_project=lambda path: events.append(("details", path)),
        locate_project=lambda path: events.append(("locate", path)),
        share_project=lambda path: events.append(("share", path)),
        parent=app,
        show_icon=False,
    )

    quick_header = next(
        index
        for index, action in enumerate(controller.menu.actions())
        if action.text() == "Lancement rapide"
    )
    quick_menus = [
        action.menu()
        for action in controller.menu.actions()[quick_header + 1 :]
        if action.menu() is not None
    ]
    assert len(quick_menus) == 5
    first_actions = {action.text(): action for action in quick_menus[0].actions()}
    first_actions["Retrouver le dossier"].trigger()
    assert not first_actions["Lancer puis partager"].isEnabled()
    second_actions = {action.text(): action for action in quick_menus[1].actions()}
    second_actions["Lancer"].trigger()
    second_actions["Lancer puis partager"].trigger()

    assert events == [
        ("locate", projects[0]["path"]),
        ("launch", projects[1]["path"]),
        ("share", projects[1]["path"]),
    ]


def test_shared_project_menu_exposes_management_copy_and_close() -> None:
    snapshot = _active_snapshot(_server("Portfolio", 4174, "one"))
    snapshot["active"][0]["shared"] = True
    _app, controller, events = _controller(snapshot)
    submenu = next(
        action.menu()
        for action in controller.menu.actions()
        if action.text() == "Portfolio  ·  :4174"
    )
    actions = {action.text(): action for action in submenu.actions()}

    actions["Gérer le partage"].trigger()
    actions["Copier le lien"].trigger()
    actions["Fermer l'accès"].trigger()

    assert events == [
        ("share", "/tmp/Portfolio"),
        ("copy-share", "/tmp/Portfolio"),
        ("stop-share", "/tmp/Portfolio"),
    ]


def test_unresponsive_server_offers_relaunch_by_project_path() -> None:
    server = _server("Portfolio", 4174, "stale")
    server.status = "unresponsive"
    _app, controller, events = _controller(_active_snapshot(server))
    action = next(
        action
        for action in controller.menu.actions()
        if action.text() == "Portfolio  ·  :4174"
    )
    submenu = action.menu()
    actions = {item.text(): item for item in submenu.actions()}

    assert "Ouvrir" not in actions
    actions["Relancer"].trigger()

    assert events == [("primary", "/tmp/Portfolio")]


def test_refresh_menu_only_consumes_the_cached_snapshot(monkeypatch) -> None:
    monkeypatch.setattr(
        Path,
        "resolve",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("Le menu ne doit pas résoudre de chemin.")
        ),
    )
    monkeypatch.setattr(
        Path,
        "is_dir",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("Le menu ne doit pas consulter le disque.")
        ),
    )
    _app, controller, _events = _controller(
        {
            "active_count": 0,
            "active": (),
            "quick": ({"name": "Portfolio", "path": "/cache/portfolio", "exists": True},),
        }
    )

    controller.refresh_menu()
    assert "Lancement rapide" in {
        action.text() for action in controller.menu.actions()
    }


def test_refresh_menu_releases_replaced_project_submenus() -> None:
    app, controller, _events = _controller(
        _active_snapshot(_server("Portfolio", 4174, "one"))
    )
    initial_count = len(controller.menu.findChildren(QMenu))

    for _ in range(10):
        controller.refresh_menu()
        app.processEvents()

    assert len(controller.menu.findChildren(QMenu)) <= initial_count + 1
