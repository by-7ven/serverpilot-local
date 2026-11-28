from pathlib import Path

from serverpilot_local.core.library_cleanup import (
    HIDDEN_COPY,
    MISSING,
    TEMPORARY,
    describe,
    stale_reason,
)


def test_existing_project_is_kept(tmp_path: Path) -> None:
    project = tmp_path / "site"
    project.mkdir()
    assert stale_reason(project) is None


def test_temporary_copies_are_flagged() -> None:
    assert stale_reason("/private/tmp/codex-design.QEiksj/Demo-preview") == TEMPORARY
    assert stale_reason("/tmp/demo-audit") == TEMPORARY


def test_copies_inside_hidden_folders_are_flagged() -> None:
    assert stale_reason(str(Path.home() / "Projets" / ".cache" / "MON PROJET")) == HIDDEN_COPY


def test_missing_folder_is_flagged_but_unplugged_disk_is_not() -> None:
    assert stale_reason(str(Path.home() / "dossier-qui-n-existe-pas-serverpilot")) == MISSING
    assert stale_reason("/Volumes/DisqueAbsentServerPilot/projets/site") is None


def test_empty_path_is_ignored() -> None:
    assert stale_reason("") is None


def test_summary_is_readable_french() -> None:
    assert describe([MISSING, TEMPORARY, TEMPORARY, HIDDEN_COPY]) == (
        "1 introuvable, 2 copies temporaires, 1 copie dans un dossier caché"
    )
