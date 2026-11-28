import os
from pathlib import Path

import pytest

from serverpilot_local.core.models import ServerRecord
from serverpilot_local.core.store import AppStore


def test_project_identity_is_normalized_and_preserves_existing_metadata(tmp_path: Path) -> None:
    project = tmp_path / "site"
    project.mkdir()
    store = AppStore(tmp_path / "data")
    store.add_project(project, {"favorite": True, "launchCount": 4})

    updated = store.update_project_details(
        project,
        display_name="  Cabinet   Martin  ",
        tags=["Client", " avocat ", "client", "", "une-etiquette-beaucoup-trop-longue"],
    )

    assert updated["displayName"] == "Cabinet Martin"
    assert updated["tags"][:2] == ["Client", "avocat"]
    assert updated["tags"][2].startswith("une-etiquette-beaucoup")
    assert len(updated["tags"][2]) == 24
    assert updated["favorite"] is True
    assert updated["launchCount"] == 4
    restored = AppStore(tmp_path / "data").library[0]
    assert restored["displayName"] == "Cabinet Martin"
    assert restored["tags"] == updated["tags"]


def test_build_history_is_newest_first_bounded_and_details_are_bounded(tmp_path: Path) -> None:
    project = tmp_path / "site"
    project.mkdir()
    store = AppStore(tmp_path / "data")
    store.add_project(project)

    for index in range(25):
        store.record_build(
            project,
            succeeded=index % 2 == 0,
            duration_seconds=index + 0.25,
            summary=f"Résultat {index}",
            details=("x" * 25_000) + str(index),
            command="npm run build",
        )

    entry = store.library[0]
    history = entry["buildHistory"]
    assert len(history) == 20
    assert history[0]["summary"] == "Résultat 24"
    assert history[-1]["summary"] == "Résultat 5"
    assert len(history[0]["details"]) == store.MAX_BUILD_DETAILS
    assert history[0]["command"] == "npm run build"


def test_cleanup_removes_only_old_serverpilot_staging_directories(tmp_path: Path) -> None:
    store = AppStore(tmp_path / "data")
    root = store.data_dir / "build-staging"
    old_build = root / "build-old"
    recent_build = root / "build-recent"
    unrelated = root / "notes"
    old_build.mkdir(parents=True)
    recent_build.mkdir()
    unrelated.mkdir()
    (old_build / "partial.txt").write_text("ancien", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    link = root / "build-link"
    link.symlink_to(outside, target_is_directory=True)
    now = 1_800_000_000.0
    os.utime(old_build, (now - 10_000, now - 10_000))
    os.utime(recent_build, (now - 30, now - 30))
    os.utime(unrelated, (now - 10_000, now - 10_000))

    removed = store.cleanup_build_staging(max_age_seconds=3600, now=now)

    assert removed == [old_build]
    assert not old_build.exists()
    assert recent_build.exists()
    assert unrelated.exists()
    assert link.is_symlink()
    assert outside.exists()


def test_cleanup_preserves_an_old_staging_directory_still_being_served(tmp_path: Path) -> None:
    store = AppStore(tmp_path / "data")
    served = store.data_dir / "build-staging" / "build-active"
    obsolete = store.data_dir / "build-staging" / "build-obsolete"
    served.mkdir(parents=True)
    obsolete.mkdir()
    now = 1_800_000_000.0
    os.utime(served, (now - 10_000, now - 10_000))
    os.utime(obsolete, (now - 10_000, now - 10_000))

    removed = store.cleanup_build_staging(
        max_age_seconds=3600,
        now=now,
        protected_paths=[served],
    )

    assert removed == [obsolete]
    assert served.exists()


def test_log_cleanup_removes_only_old_serverpilot_logs_from_known_projects(
    tmp_path: Path,
) -> None:
    project = tmp_path / "site"
    logs = project / ".serverpilot" / "logs"
    logs.mkdir(parents=True)
    store = AppStore(tmp_path / "data")
    store.add_project(project)
    old_log = logs / "old-server.log"
    old_rotation = logs / "old-server.log.1"
    recent_log = logs / "recent-server.log"
    unrelated = logs / "notes.txt"
    nested = logs / "archive"
    nested.mkdir()
    nested_log = nested / "nested.log"
    for path in (old_log, old_rotation, recent_log, unrelated, nested_log):
        path.write_text("journal", encoding="utf-8")
    external = tmp_path / "external.log"
    external.write_text("extérieur", encoding="utf-8")
    linked = logs / "linked.log"
    linked.symlink_to(external)
    outside_log = tmp_path / "outside.log"
    outside_log.write_text("hors projet", encoding="utf-8")
    now = 1_800_000_000.0
    old_time = now - (40 * 24 * 60 * 60)
    for path in (old_log, old_rotation, unrelated, nested_log, outside_log, external):
        os.utime(path, (old_time, old_time))
    os.utime(recent_log, (now - 60, now - 60))

    removed = store.cleanup_serverpilot_logs(retention_days=30, now=now)

    assert removed == [old_log, old_rotation]
    assert recent_log.exists()
    assert unrelated.exists()
    assert nested_log.exists()
    assert linked.is_symlink()
    assert external.exists()
    assert outside_log.exists()


def test_log_cleanup_preserves_active_log_and_its_rotation(tmp_path: Path) -> None:
    project = tmp_path / "site"
    logs = project / ".serverpilot" / "logs"
    logs.mkdir(parents=True)
    store = AppStore(tmp_path / "data")
    store.add_project(project)
    active_log = logs / "active.log"
    active_rotation = logs / "active.log.1"
    obsolete = logs / "obsolete.log"
    for path in (active_log, active_rotation, obsolete):
        path.write_text("journal", encoding="utf-8")
    now = 1_800_000_000.0
    old_time = now - (90 * 24 * 60 * 60)
    for path in (active_log, active_rotation, obsolete):
        os.utime(path, (old_time, old_time))
    active = ServerRecord(
        id="active",
        project_name="site",
        project_path=str(project),
        serve_path=str(project),
        port=4174,
        url="http://localhost:4174",
        pid=1234,
        started_at="2026-07-29T10:00:00+00:00",
        log_path=str(active_log),
        token="serverpilot-active",
    )

    removed = store.cleanup_serverpilot_logs(
        retention_days=30,
        now=now,
        active_records=[active],
    )

    assert removed == [obsolete]
    assert active_log.exists()
    assert active_rotation.exists()


def test_log_cleanup_skips_a_symbolic_log_root(tmp_path: Path) -> None:
    project = tmp_path / "site"
    project.mkdir()
    external_logs = tmp_path / "external-logs"
    external_logs.mkdir()
    external_log = external_logs / "old.log"
    external_log.write_text("extérieur", encoding="utf-8")
    config = project / ".serverpilot"
    config.mkdir()
    (config / "logs").symlink_to(external_logs, target_is_directory=True)
    store = AppStore(tmp_path / "data")
    store.add_project(project)
    second_project = tmp_path / "second-site"
    second_project.mkdir()
    external_config = tmp_path / "external-config"
    (external_config / "logs").mkdir(parents=True)
    second_external_log = external_config / "logs" / "second-old.log"
    second_external_log.write_text("extérieur", encoding="utf-8")
    (second_project / ".serverpilot").symlink_to(
        external_config,
        target_is_directory=True,
    )
    store.add_project(second_project)
    now = 1_800_000_000.0
    os.utime(external_log, (now - (90 * 24 * 60 * 60),) * 2)
    os.utime(second_external_log, (now - (90 * 24 * 60 * 60),) * 2)

    assert store.cleanup_serverpilot_logs(retention_days=30, now=now) == []
    assert external_log.exists()
    assert second_external_log.exists()


def test_log_retention_setting_preserves_unknown_settings(tmp_path: Path) -> None:
    store = AppStore(tmp_path / "data")
    store.save_settings({"start_port": 4190, "futureOption": {"enabled": True}})

    assert store.log_retention_days == 30
    assert store.save_log_retention_days(45) == 45
    assert store.settings == {
        "start_port": 4190,
        "futureOption": {"enabled": True},
        "log_retention_days": 45,
    }
    with pytest.raises(ValueError):
        store.save_log_retention_days(0)
