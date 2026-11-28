import json
from pathlib import Path

import pytest

from serverpilot_local.core import project_analyzer
from serverpilot_local.core import import_planner
from serverpilot_local.core.import_planner import (
    analyze_import_candidates,
    recommend_launch,
    select_launch_profile,
)
from serverpilot_local.core.models import (
    ImportStatus,
    LaunchMode,
    LaunchProfile,
    ProjectAnalysis,
    ProjectState,
)
from serverpilot_local.core.store import AppStore


def write_package(project: Path, content: dict) -> None:
    (project / "package.json").write_text(json.dumps(content), encoding="utf-8")


def make_profile(project: Path, mode: LaunchMode, script: str) -> LaunchProfile:
    return LaunchProfile(
        id=f"npm-{script}",
        mode=mode,
        label=script,
        project_path=project,
        working_directory=project,
        command=("npm", "run", script, "--", "--port", "{port}"),
        package_manager="npm",
        script_name=script,
    )


def test_project_analysis_constructor_remains_compatible(tmp_path: Path) -> None:
    analysis = ProjectAnalysis(
        tmp_path,
        "Site HTML",
        ProjectState.READY,
        "Site prêt.",
        tmp_path,
    )

    assert analysis.reason_code == ""
    assert analysis.evidence == ()
    assert analysis.issues == ()
    assert analysis.to_public_dict()["diagnostic"] == "Site prêt."


def test_recommendation_uses_dev_preview_start_then_static(tmp_path: Path) -> None:
    profiles = (
        make_profile(tmp_path, LaunchMode.START, "start"),
        make_profile(tmp_path, LaunchMode.PREVIEW, "preview"),
        make_profile(tmp_path, LaunchMode.DEVELOPMENT, "dev"),
    )
    analysis = ProjectAnalysis(
        tmp_path,
        "Vite",
        ProjectState.READY,
        "Prêt.",
        tmp_path,
        launch_profiles=profiles,
    )

    proposal = recommend_launch(analysis, requested_port=4310)

    assert select_launch_profile(profiles, None, "auto").id == "npm-dev"
    assert proposal.mode == LaunchMode.DEVELOPMENT
    assert proposal.profile_id == "npm-dev"
    assert proposal.requested_port == 4310
    assert proposal.materialize_command()[-1] == "4310"

    static = recommend_launch(
        ProjectAnalysis(
            tmp_path,
            "Site HTML",
            ProjectState.READY,
            "Prêt.",
            tmp_path,
        )
    )
    assert static.mode == LaunchMode.STATIC
    assert "--serve" in static.command_argv
    assert static.materialize_command()[-1] == "4174"


def test_batch_is_ordered_deduplicated_and_never_starts_a_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "index.html").write_text("first", encoding="utf-8")
    (second / "index.html").write_text("second", encoding="utf-8")
    alias = tmp_path / "alias"
    alias.symlink_to(first, target_is_directory=True)
    invalid_file = tmp_path / "fichier.txt"
    invalid_file.write_text("pas un projet", encoding="utf-8")

    def forbidden(*args, **kwargs):
        raise AssertionError("Aucun processus ne doit être lancé pendant l'import.")

    monkeypatch.setattr("subprocess.Popen", forbidden)
    monkeypatch.setattr("subprocess.run", forbidden)

    candidates = analyze_import_candidates(
        [second, first, alias, tmp_path / "absent", invalid_file]
    )

    assert [candidate.requested_path for candidate in candidates] == [
        second,
        first,
        alias,
        tmp_path / "absent",
        invalid_file,
    ]
    assert [candidate.status for candidate in candidates] == [
        ImportStatus.READY,
        ImportStatus.READY,
        ImportStatus.DUPLICATE,
        ImportStatus.INVALID,
        ImportStatus.INVALID,
    ]
    assert candidates[2].canonical_path == first.resolve()
    assert candidates[2].duplicate_of == first.resolve()


def test_one_analysis_error_does_not_abort_the_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = tmp_path / "broken"
    valid = tmp_path / "valid"
    broken.mkdir()
    valid.mkdir()
    (valid / "index.html").write_text("valid", encoding="utf-8")
    real_analyze = import_planner.analyze_project

    def analyze(path: Path, **kwargs) -> ProjectAnalysis:
        if Path(path) == broken.resolve():
            raise PermissionError("accès retiré")
        return real_analyze(path)

    monkeypatch.setattr(import_planner, "analyze_project", analyze)

    candidates = analyze_import_candidates([broken, valid])

    assert [item.status for item in candidates] == [
        ImportStatus.INVALID,
        ImportStatus.READY,
    ]
    assert "accès retiré" in candidates[0].issues[0].message


def test_analysis_exposes_reason_evidence_and_actionable_issues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_package(
        tmp_path,
        {
            "scripts": {"dev": "vite", "preview": "vite preview"},
            "devDependencies": {"vite": "1"},
        },
    )
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        project_analyzer, "_resolve_executable", lambda name: f"/outils/{name}"
    )

    candidate = analyze_import_candidates([tmp_path])[0]

    assert candidate.analysis is not None
    assert candidate.analysis.reason_code == "package_script"
    assert "package.json" in candidate.analysis.evidence
    assert "script dev" in candidate.analysis.evidence
    assert candidate.issues
    assert candidate.issues[0].action == "installer_dependances"
    assert candidate.proposal is not None
    assert candidate.proposal.requires_confirmation
    assert "commandArgv" not in candidate.analysis.to_public_dict()["issues"][0]


def test_unknown_container_only_suggests_direct_project_children(
    tmp_path: Path,
) -> None:
    direct = tmp_path / "direct"
    direct.mkdir()
    (direct / "index.html").write_text("direct", encoding="utf-8")
    nested = tmp_path / "group" / "nested"
    nested.mkdir(parents=True)
    (nested / "index.html").write_text("nested", encoding="utf-8")

    candidate = analyze_import_candidates([tmp_path])[0]

    assert candidate.status == ImportStatus.CONTAINER
    assert candidate.suggested_children == (direct.resolve(),)
    assert nested.resolve() not in candidate.suggested_children


def test_unknown_project_is_addable_with_configuration_required(
    tmp_path: Path,
) -> None:
    project = tmp_path / "unknown"
    project.mkdir()
    (project / "README.md").write_text("Projet sans mode connu", encoding="utf-8")

    candidate = analyze_import_candidates([project])[0]
    store = AppStore(tmp_path / "data")
    result = store.add_projects([candidate])

    assert candidate.status == ImportStatus.CONFIGURATION_REQUIRED
    assert candidate.analysis is not None
    assert candidate.analysis.reason_code == "unsupported"
    assert candidate.issues[0].action == "configurer_commande"
    assert result.added == (project.resolve(),)
    assert store.history[0]["importStatus"] == "configuration_required"


def test_generic_node_lockfile_conflict_is_explained(tmp_path: Path) -> None:
    write_package(tmp_path, {"scripts": {"dev": "node server.js"}})
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    (tmp_path / "yarn.lock").write_text("", encoding="utf-8")

    candidate = analyze_import_candidates([tmp_path])[0]

    assert candidate.analysis is not None
    assert candidate.analysis.reason_code == "lockfile_conflict"
    assert candidate.issues[0].action == "resoudre_lockfiles"


def test_launch_preview_preserves_literal_port_in_project_path(tmp_path: Path) -> None:
    project = tmp_path / "site-{port}"
    project.mkdir()
    (project / "index.html").write_text("ok", encoding="utf-8")

    candidate = analyze_import_candidates([project], requested_port=4310)[0]

    assert candidate.proposal is not None
    command = candidate.proposal.materialize_command()
    assert str(project) in command
    assert command[-1] == "4310"


def test_import_analysis_never_runs_recursive_staleness_scan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_package(
        tmp_path,
        {
            "scripts": {"build": "vite build"},
            "devDependencies": {"vite": "1"},
        },
    )
    output = tmp_path / "dist"
    output.mkdir()
    (output / "index.html").write_text("ok", encoding="utf-8")
    monkeypatch.setattr(
        project_analyzer,
        "_latest_source_mtime",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("Le scan récursif exige un consentement explicite.")
        ),
    )

    candidate = analyze_import_candidates([tmp_path])[0]

    assert candidate.analysis is not None
    assert candidate.analysis.state == ProjectState.READY


def test_corrupt_library_aborts_batch_without_overwrite(tmp_path: Path) -> None:
    project = tmp_path / "site"
    project.mkdir()
    (project / "index.html").write_text("ok", encoding="utf-8")
    store = AppStore(tmp_path / "data")
    store.history_path.write_text("{fichier incomplet", encoding="utf-8")
    before = store.history_path.read_bytes()

    with pytest.raises(ValueError, match="bibliothèque"):
        store.add_projects(analyze_import_candidates([project]))

    assert store.history_path.read_bytes() == before


def test_known_and_repeated_paths_are_reported_independently(tmp_path: Path) -> None:
    project = tmp_path / "known"
    other = tmp_path / "other"
    project.mkdir()
    other.mkdir()
    (project / "index.html").write_text("known", encoding="utf-8")
    (other / "index.html").write_text("other", encoding="utf-8")

    candidates = analyze_import_candidates(
        [project, other, project],
        known_paths=[project],
    )

    assert [item.status for item in candidates] == [
        ImportStatus.EXISTING,
        ImportStatus.READY,
        ImportStatus.DUPLICATE,
    ]


def test_batch_store_is_atomic_preserves_metadata_and_never_touches_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    known = tmp_path / "known"
    added = tmp_path / "added"
    invalid = tmp_path / "missing"
    known.mkdir()
    added.mkdir()
    (known / "index.html").write_text("known", encoding="utf-8")
    (added / "index.html").write_text("added", encoding="utf-8")

    store = AppStore(tmp_path / "data")
    store.add_project(known, favorite=True, customFlag="preserved")
    store.active_path.write_text('{"sentinel": true}\n', encoding="utf-8")
    active_before = store.active_path.read_bytes()
    candidates = analyze_import_candidates(
        [known, added, invalid],
        known_paths=[entry["projectPath"] for entry in store.history],
    )

    writes: list[Path] = []
    real_atomic_write = store._atomic_write

    def record_write(path: Path, data: object) -> None:
        writes.append(path)
        real_atomic_write(path, data)

    monkeypatch.setattr(store, "_atomic_write", record_write)
    result = store.add_projects(candidates)

    assert result.added == (added.resolve(),)
    assert result.unchanged == (known.resolve(),)
    assert result.rejected[0].path == invalid
    assert writes == [store.history_path]
    assert store.active_path.read_bytes() == active_before
    known_entry = next(
        entry for entry in store.history if entry["projectPath"] == str(known.resolve())
    )
    assert known_entry["favorite"] is True
    assert known_entry["customFlag"] == "preserved"


def test_batch_store_rolls_back_when_atomic_replace_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    (project / "index.html").write_text("site", encoding="utf-8")
    store = AppStore(tmp_path / "data")
    before = store.history_path.read_bytes() if store.history_path.exists() else b""
    candidate = analyze_import_candidates([project])[0]

    monkeypatch.setattr(
        "serverpilot_local.core.store.os.replace",
        lambda source, destination: (_ for _ in ()).throw(OSError("replace failed")),
    )

    with pytest.raises(OSError, match="replace failed"):
        store.add_projects([candidate])
    after = store.history_path.read_bytes() if store.history_path.exists() else b""
    assert after == before
