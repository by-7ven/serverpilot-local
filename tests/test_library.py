import json
from pathlib import Path

import pytest

from serverpilot_local.core.models import ServerRecord
from serverpilot_local.core.store import AppStore


def make_server(project: Path) -> ServerRecord:
    return ServerRecord(
        id="server-1",
        project_name=project.name,
        project_path=str(project),
        serve_path=str(project),
        port=4180,
        url="http://localhost:4180",
        pid=101,
        started_at="2026-07-16T12:00:00+00:00",
        log_path=str(project / ".serverpilot" / "logs" / "server-1.log"),
        token="serverpilot-server-1",
    )


def test_v03_history_is_migrated_and_deduplicated_by_canonical_path(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    project = tmp_path / "portfolio"
    project.mkdir()
    alternate_path = project / ".." / project.name
    (data_dir / "servers.json").write_text(
        json.dumps(
            [
                {
                    "projectName": "Ancien nom",
                    "projectPath": str(alternate_path),
                    "lastStartedAt": "2026-07-14T08:00:00+00:00",
                    "launchCount": 2,
                    "legacyField": "conservé",
                },
                {
                    "projectName": "portfolio",
                    "projectPath": str(project.resolve()),
                    "lastStartedAt": "2026-07-15T08:00:00+00:00",
                    "launchCount": 3,
                    "favorite": True,
                    "analysisField": "présent",
                },
            ]
        ),
        encoding="utf-8",
    )

    store = AppStore(data_dir)

    assert len(store.history) == 1
    entry = store.history[0]
    assert entry["projectPath"] == str(project.resolve())
    assert entry["launchCount"] == 5
    assert entry["favorite"] is True
    assert entry["legacyField"] == "conservé"
    assert entry["analysisField"] == "présent"
    assert json.loads(store.history_path.read_text(encoding="utf-8")) == store.history


def test_migration_merges_tags_from_duplicate_project_entries(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    project = tmp_path / "portfolio"
    project.mkdir()
    (data_dir / "servers.json").write_text(
        json.dumps(
            [
                {
                    "projectPath": str(project),
                    "lastStartedAt": "2026-07-14T08:00:00+00:00",
                    "tags": ["client", "vitrine"],
                },
                {
                    "projectPath": str(project.resolve()),
                    "lastStartedAt": "2026-07-15T08:00:00+00:00",
                    "tags": [],
                },
            ]
        ),
        encoding="utf-8",
    )

    store = AppStore(data_dir)

    assert store.history[0]["tags"] == ["client", "vitrine"]


def test_add_project_does_not_launch_and_rejects_a_missing_folder(
    tmp_path: Path,
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    store = AppStore(tmp_path / "data")

    added = store.add_project(project, {"projectType": "Astro"})
    store.add_project(project / ".." / project.name)

    assert len(store.history) == 1
    assert added["launchCount"] == 0
    assert "lastStartedAt" not in added
    assert store.history[0]["projectType"] == "Astro"
    with pytest.raises(FileNotFoundError, match="introuvable"):
        store.add_project(tmp_path / "absent")


def test_favorites_are_persistent_and_sorted_before_more_recent_projects(
    tmp_path: Path,
) -> None:
    older = tmp_path / "older"
    newer = tmp_path / "newer"
    older.mkdir()
    newer.mkdir()
    data_dir = tmp_path / "data"
    store = AppStore(data_dir)
    store.add_project(older, addedAt="2026-07-10T10:00:00+00:00")
    store.add_project(newer, addedAt="2026-07-15T10:00:00+00:00")

    assert store.set_favorite(older, True) is True

    restarted = AppStore(data_dir)
    assert [entry["projectName"] for entry in restarted.history] == ["older", "newer"]
    assert restarted.history[0]["favorite"] is True


def test_record_launch_preserves_favorite_and_unknown_fields(tmp_path: Path) -> None:
    project = tmp_path / "site"
    project.mkdir()
    store = AppStore(tmp_path / "data")
    store.add_project(
        project,
        favorite=True,
        analysis={"framework": "Astro", "state": "ready"},
        customFlag="keep-me",
    )

    store.record_launch(make_server(project / ".." / project.name))

    entry = store.history[0]
    assert entry["favorite"] is True
    assert entry["analysis"] == {"framework": "Astro", "state": "ready"}
    assert entry["customFlag"] == "keep-me"
    assert entry["launchCount"] == 1
    assert entry["lastPort"] == 4180


def test_missing_project_can_still_be_removed(tmp_path: Path) -> None:
    project = tmp_path / "movable"
    project.mkdir()
    data_dir = tmp_path / "data"
    store = AppStore(data_dir)
    store.add_project(project)
    project.rmdir()

    restarted = AppStore(data_dir)
    assert len(restarted.history) == 1
    assert restarted.remove_project(project) is True
    assert restarted.history == []


def test_failed_atomic_replace_keeps_previous_library(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    store = AppStore(tmp_path / "data")
    store.add_project(project)
    previous = store.history_path.read_bytes()

    def fail_replace(source: Path, destination: Path) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr("serverpilot_local.core.store.os.replace", fail_replace)
    with pytest.raises(OSError, match="replace failed"):
        store.set_favorite(project, True)

    assert store.history_path.read_bytes() == previous
    assert list(store.data_dir.glob(".servers.json.*.tmp")) == []


def test_unwritable_migration_does_not_prevent_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    project = tmp_path / "site"
    project.mkdir()
    (data_dir / "servers.json").write_text(
        json.dumps([{"projectPath": str(project), "projectName": "site"}]),
        encoding="utf-8",
    )
    monkeypatch.setattr(AppStore, "_atomic_write", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("read only")))

    store = AppStore(data_dir)

    assert store.history[0]["projectPath"] == str(project.resolve())


def test_directory_fsync_failure_does_not_turn_a_committed_write_into_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    store = AppStore(tmp_path / "data")
    real_fsync = __import__("os").fsync
    calls = 0

    def fail_directory_fsync(descriptor: int) -> None:
        nonlocal calls
        calls += 1
        if calls > 1:
            raise OSError("directory fsync unavailable")
        real_fsync(descriptor)

    monkeypatch.setattr("serverpilot_local.core.store.os.fsync", fail_directory_fsync)

    store.add_project(project)

    assert store.history[0]["projectPath"] == str(project.resolve())
