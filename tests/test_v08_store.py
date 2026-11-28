import json
from pathlib import Path
from uuid import UUID

from serverpilot_local.core.models import ServerRecord, WorkspaceRecord
from serverpilot_local.core.store import AppStore


def make_server(project: Path) -> ServerRecord:
    return ServerRecord(
        id="server-v08",
        project_name=project.name,
        project_path=str(project),
        serve_path=str(project),
        port=4190,
        url="http://site.localhost:4190",
        pid=808,
        started_at="2026-07-18T10:00:00+00:00",
        log_path=str(project / ".serverpilot" / "logs" / "server-v08.log"),
        token="serverpilot-server-v08",
        alias_slug="site",
        loopback_url="http://127.0.0.1:4190",
        lan_address="192.168.1.20",
    )


def test_server_record_network_fields_are_backward_compatible(tmp_path: Path) -> None:
    legacy = ServerRecord.from_dict(
        {
            "id": "legacy",
            "projectPath": str(tmp_path),
            "port": 4180,
            "url": "http://127.0.0.1:4180",
            "pid": 42,
            "token": "serverpilot-legacy",
        }
    )

    assert legacy.alias_slug == ""
    assert legacy.loopback_url == ""
    assert legacy.lan_address == ""

    restored = ServerRecord.from_dict(make_server(tmp_path).to_dict())
    assert restored.alias_slug == "site"
    assert restored.loopback_url == "http://127.0.0.1:4190"
    assert restored.lan_address == "192.168.1.20"
    assert restored.to_public_dict()["aliasSlug"] == "site"


def test_v072_projects_receive_stable_unique_identities_without_data_loss(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    first = tmp_path / "Client" / "site"
    second = tmp_path / "Archive" / "site"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    legacy = [
        {
            "projectName": "Site",
            "projectPath": str(first),
            "legacyField": {"keep": True},
        },
        {"projectName": "Site", "projectPath": str(second)},
    ]
    (data_dir / "servers.json").write_text(json.dumps(legacy), encoding="utf-8")

    store = AppStore(data_dir)
    first_pass = json.loads(store.history_path.read_text(encoding="utf-8"))
    restarted = AppStore(data_dir)
    second_pass = json.loads(restarted.history_path.read_text(encoding="utf-8"))

    assert first_pass == second_pass
    assert len({entry["projectId"] for entry in first_pass}) == 2
    assert all(str(UUID(entry["projectId"])) == entry["projectId"] for entry in first_pass)
    assert len({entry["localAlias"] for entry in first_pass}) == 2
    assert all(entry["localAlias"].startswith("site") for entry in first_pass)
    migrated_first = next(
        entry for entry in restarted.history if entry["projectPath"] == str(first.resolve())
    )
    assert migrated_first["legacyField"] == {"keep": True}


def test_add_and_launch_keep_the_same_project_identity(tmp_path: Path) -> None:
    project = tmp_path / "Mon portfolio"
    project.mkdir()
    store = AppStore(tmp_path / "data")

    added = store.add_project(project)
    store.record_launch(make_server(project))
    launched = store.history[0]

    assert launched["projectId"] == added["projectId"]
    assert launched["localAlias"] == added["localAlias"] == "mon-portfolio"


def test_workspace_crud_preserves_order_and_never_changes_projects(tmp_path: Path) -> None:
    first = tmp_path / "one"
    second = tmp_path / "two"
    first.mkdir()
    second.mkdir()
    store = AppStore(tmp_path / "data")
    store.add_project(first)
    store.add_project(second)
    projects_before = store.history

    assert store.workspaces_path.is_file()
    workspace = WorkspaceRecord(
        id="d265ea56-dba7-4973-b7ea-ddb6d670bdc4",
        name="  Mes sites client  ",
        project_paths=(str(second), str(first), str(second)),
        created_at="2026-07-18T09:00:00+00:00",
        updated_at="2026-07-18T09:00:00+00:00",
    )
    saved = store.save_workspace(workspace)
    restored = AppStore(store.data_dir).list_workspaces()[0]

    assert saved.name == "Mes sites client"
    assert restored.project_paths == (str(second.resolve()), str(first.resolve()))
    assert restored.created_at == "2026-07-18T09:00:00+00:00"
    assert store.history == projects_before
    assert store.delete_workspace(saved.id) is True
    assert store.delete_workspace(saved.id) is False
    assert store.history == projects_before
    assert first.is_dir() and second.is_dir()


def test_workspace_record_reads_legacy_snake_case() -> None:
    record = WorkspaceRecord.from_dict(
        {
            "id": "9ab0b4e7-1b4c-466a-af92-1a42b65f761d",
            "name": "Client",
            "project_paths": ["/tmp/b", "/tmp/a"],
            "created_at": "2026-07-18T08:00:00+00:00",
            "updated_at": "2026-07-18T08:30:00+00:00",
        }
    )

    assert record.project_paths == ("/tmp/b", "/tmp/a")
    assert record.to_dict()["projectPaths"] == ["/tmp/b", "/tmp/a"]


def test_workspace_save_preserves_unreadable_and_future_records(tmp_path: Path) -> None:
    store = AppStore(tmp_path / "data")
    future = {"schema": 99, "payload": {"keep": True}}
    invalid = "future-format"
    store.workspaces_path.write_text(
        json.dumps([future, invalid]),
        encoding="utf-8",
    )

    saved = store.save_workspace(
        WorkspaceRecord(id="workspace-current", name="Courant", project_paths=())
    )
    payload = json.loads(store.workspaces_path.read_text(encoding="utf-8"))

    assert payload[:2] == [future, invalid]
    assert payload[2]["id"] == saved.id


def test_relocate_project_preserves_identity_alias_and_workspace(tmp_path: Path) -> None:
    old_path = tmp_path / "A" / "site"
    collision = tmp_path / "M" / "site"
    new_path = tmp_path / "Z" / "site"
    old_path.mkdir(parents=True)
    collision.mkdir(parents=True)
    new_path.mkdir(parents=True)
    store = AppStore(tmp_path / "data")
    original = store.add_project(old_path)
    store.add_project(collision)
    store.save_workspace(
        WorkspaceRecord(
            id="relocation-space",
            name="Sites",
            project_paths=(str(old_path), str(collision)),
        )
    )

    relocated = store.relocate_project(old_path, new_path)

    assert relocated["projectId"] == original["projectId"]
    assert relocated["localAlias"] == original["localAlias"]
    assert not any(entry["projectPath"] == str(old_path) for entry in store.history)
    workspace = store.list_workspaces()[0]
    assert workspace.project_paths == (
        str(new_path.resolve()),
        str(collision.resolve()),
    )
