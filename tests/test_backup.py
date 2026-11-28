from __future__ import annotations

import json
from pathlib import Path

import pytest

from serverpilot_local.core.backup import BackupError, BackupService
from serverpilot_local.core.models import ServerRecord, WorkspaceRecord
from serverpilot_local.core.store import AppStore


def test_backup_round_trip_excludes_runtime_state(tmp_path: Path) -> None:
    source = AppStore(tmp_path / "source")
    project = tmp_path / "project"
    project.mkdir()
    source.record_launch(
        ServerRecord(
            id="backup-test",
            project_name="Site",
            project_path=str(project),
            serve_path=str(project),
            port=4174,
            url="http://localhost:4174",
            pid=123,
            started_at="2026-07-28T10:00:00+00:00",
            log_path=str(project / "server.log"),
            token="not-exported",
        )
    )
    source.save_settings({"start_port": 4300, "onboarding_completed": True})
    source.save_workspace(
        WorkspaceRecord(id="clients", name="Clients", project_paths=(str(project),))
    )
    source.active_path.write_text('[{"id": "must-not-return"}]', encoding="utf-8")

    backup = BackupService(source, "1.1.0").export_to(tmp_path / "backup.json")
    payload = json.loads(backup.read_text(encoding="utf-8"))
    assert "active_servers" not in payload["data"]

    restored = AppStore(tmp_path / "restored")
    counts = BackupService(restored, "1.1.0").restore_from(backup)
    assert counts == {"projects": 1, "workspaces": 1}
    assert restored.history[0]["projectName"] == "Site"
    assert restored.settings["start_port"] == 4300
    assert restored.list_workspaces()[0].name == "Clients"
    assert restored.load_active() == []


def test_invalid_backup_does_not_replace_existing_data(tmp_path: Path) -> None:
    store = AppStore(tmp_path / "data")
    store.save_settings({"start_port": 4174})
    invalid = tmp_path / "invalid.json"
    invalid.write_text('{"format": "something-else"}', encoding="utf-8")

    with pytest.raises(BackupError):
        BackupService(store, "1.1.0").restore_from(invalid)

    assert store.settings == {"start_port": 4174}
