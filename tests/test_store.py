import json
from pathlib import Path

from serverpilot_local.core.models import ServerRecord
from serverpilot_local.core.store import AppStore


def make_server(project: Path, count: int = 1) -> ServerRecord:
    return ServerRecord(
        id=f"id-{count}",
        project_name=project.name,
        project_path=str(project),
        serve_path=str(project),
        port=4174 + count,
        url=f"http://localhost:{4174 + count}",
        pid=100 + count,
        started_at="2026-07-15T10:00:00+00:00",
        log_path=str(project / ".serverpilot" / "logs" / "test.log"),
        token=f"serverpilot-id-{count}",
    )


def test_existing_history_schema_is_preserved_and_incremented(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    project = tmp_path / "portfolio"
    project.mkdir()
    (data / "servers.json").write_text(
        json.dumps(
            [
                {
                    "projectName": "portfolio",
                    "projectPath": str(project),
                    "lastPort": 4195,
                    "launchCount": 24,
                }
            ]
        ),
        encoding="utf-8",
    )
    store = AppStore(data)

    store.record_launch(make_server(project))

    assert store.history[0]["launchCount"] == 25
    assert store.history[0]["projectPath"] == str(project)


def test_active_registry_round_trip_and_settings(tmp_path: Path) -> None:
    store = AppStore(tmp_path / "data")
    project = tmp_path / "site"
    project.mkdir()
    server = make_server(project)

    store.save_active([server])
    store.save_settings({"start_port": 4200, "stop_on_quit": True})

    assert store.load_active()[0].token == server.token
    assert store.settings["start_port"] == 4200


def test_static_launch_clears_the_previous_dynamic_profile(tmp_path: Path) -> None:
    store = AppStore(tmp_path / "data")
    project = tmp_path / "site"
    project.mkdir()
    dynamic = make_server(project)
    dynamic.server_type = "development-server"
    dynamic.launch_mode = "dev"
    dynamic.command_argv = ("npm", "run", "dev", "--", "--port", "{port}")
    dynamic.working_directory = str(project)
    dynamic.requested_port = 4175
    dynamic.profile_id = "npm-dev"
    dynamic.script_name = "dev"
    dynamic.package_manager = "npm"
    dynamic.profile_label = "Serveur de développement"

    store.record_launch(dynamic)
    assert store.load_launch_profile(project) is not None

    store.record_launch(make_server(project, count=2))
    assert store.load_launch_profile(project) is None
