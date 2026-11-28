import json
import os
from pathlib import Path

import pytest

from serverpilot_local.core.models import ProjectState
from serverpilot_local.core import project_analyzer
from serverpilot_local.core.project_analyzer import analyze_project


def write_package(project: Path, content: dict) -> None:
    (project / "package.json").write_text(json.dumps(content), encoding="utf-8")


def test_html_is_ready_without_package_manager(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("bonjour", encoding="utf-8")
    analysis = analyze_project(tmp_path)
    assert analysis.state == ProjectState.READY
    assert analysis.serve_path == tmp_path.resolve()


def test_vite_source_index_is_not_served_without_build(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("source", encoding="utf-8")
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    write_package(tmp_path, {"devDependencies": {"vite": "1"}, "scripts": {"build": "vite build"}})
    analysis = analyze_project(tmp_path)
    assert analysis.framework == "Vite"
    assert analysis.state == ProjectState.BUILD_REQUIRED
    assert analysis.serve_path is None


def test_react_vite_build_has_spa_fallback(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    write_package(
        tmp_path,
        {"dependencies": {"react": "1"}, "devDependencies": {"vite": "1"}, "scripts": {"build": "vite build"}},
    )
    (dist / "index.html").write_text("build", encoding="utf-8")
    os.utime(dist / "index.html", (2_000_000_000, 2_000_000_000))
    analysis = analyze_project(tmp_path)
    assert analysis.state == ProjectState.READY
    assert analysis.framework == "React + Vite"
    assert analysis.spa_fallback


def test_force_build_rebuilds_an_existing_fresh_output(tmp_path: Path, monkeypatch) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("build", encoding="utf-8")
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    write_package(
        tmp_path,
        {"devDependencies": {"vite": "1"}, "scripts": {"build": "vite build"}},
    )
    os.utime(dist / "index.html", (2_000_000_000, 2_000_000_000))
    monkeypatch.setattr(project_analyzer, "_resolve_executable", lambda name: f"/outils/{name}")

    regular = analyze_project(tmp_path)
    forced = analyze_project(tmp_path, force_build=True)

    assert regular.state == ProjectState.READY
    assert regular.build_command == ("/outils/npm", "run", "build")
    assert forced.state == ProjectState.BUILD_REQUIRED
    assert forced.serve_path == dist.resolve()
    assert forced.build_command == ("/outils/npm", "run", "build")
    assert "reconstruction" in forced.diagnostic.lower()


@pytest.mark.skipif(
    project_analyzer._resolve_executable("pnpm") is None,
    reason="pnpm n'est pas installé sur cette machine",
)
def test_astro_missing_dependencies_requires_confirmation(tmp_path: Path) -> None:
    (tmp_path / "astro.config.mjs").write_text("", encoding="utf-8")
    (tmp_path / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    write_package(tmp_path, {"scripts": {"build": "astro build"}, "dependencies": {"astro": "1"}})
    analysis = analyze_project(tmp_path)
    assert analysis.state == ProjectState.DEPENDENCIES_MISSING
    assert analysis.package_manager == "pnpm"
    assert analysis.install_command and analysis.install_command[-1] == "install"
    assert analysis.build_command and analysis.build_command[-2:] == ("run", "build")


def test_lockfile_conflict_is_not_guessed(tmp_path: Path) -> None:
    write_package(tmp_path, {"scripts": {"build": "vite build"}, "devDependencies": {"vite": "1"}})
    (tmp_path / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    (tmp_path / "yarn.lock").write_text("", encoding="utf-8")
    analysis = analyze_project(tmp_path)
    assert analysis.state == ProjectState.UNKNOWN
    assert "Plusieurs lockfiles" in analysis.diagnostic


def test_declared_package_manager_must_match_lockfile(tmp_path: Path) -> None:
    write_package(
        tmp_path,
        {"packageManager": "yarn@4.0.0", "scripts": {"build": "vite build"}, "devDependencies": {"vite": "1"}},
    )
    (tmp_path / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    analysis = analyze_project(tmp_path)
    assert analysis.state == ProjectState.UNKNOWN
    assert "ne correspond pas" in analysis.diagnostic


def test_declared_package_manager_is_used_without_lockfile(tmp_path: Path) -> None:
    write_package(
        tmp_path,
        {"packageManager": "yarn@4.0.0", "scripts": {"build": "vite build"}, "devDependencies": {"vite": "1"}},
    )
    assert analyze_project(tmp_path).package_manager == "yarn"


def test_yarn_plug_and_play_counts_as_installed_dependencies(
    tmp_path: Path, monkeypatch
) -> None:
    write_package(
        tmp_path,
        {
            "packageManager": "yarn@4.0.0",
            "scripts": {"dev": "vite"},
            "devDependencies": {"vite": "1"},
        },
    )
    (tmp_path / ".pnp.cjs").write_text("", encoding="utf-8")
    monkeypatch.setattr(project_analyzer, "_resolve_executable", lambda name: "/outils/yarn")
    profile = analyze_project(tmp_path).launch_profiles[0]
    assert profile.dependencies_present


def test_newer_source_marks_existing_output_stale(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    source = tmp_path / "src"
    dist.mkdir()
    source.mkdir()
    write_package(tmp_path, {"scripts": {"build": "vite build"}, "devDependencies": {"vite": "1"}})
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (dist / "index.html").write_text("old", encoding="utf-8")
    (source / "main.js").write_text("new", encoding="utf-8")
    os.utime(dist / "index.html", (1000, 1000))
    os.utime(source / "main.js", (2000, 2000))
    analysis = analyze_project(tmp_path)
    assert analysis.state == ProjectState.BUILD_REQUIRED
    assert analysis.output_stale


def test_missing_build_script_and_invalid_json_are_diagnostic(tmp_path: Path) -> None:
    write_package(tmp_path, {"devDependencies": {"vite": "1"}})
    assert analyze_project(tmp_path).state == ProjectState.UNKNOWN
    (tmp_path / "package.json").write_text("{", encoding="utf-8")
    assert analyze_project(tmp_path).state == ProjectState.ERROR


@pytest.mark.parametrize(
    ("manager", "expected"),
    [
        ("npm", ("run", "build")),
        ("pnpm", ("run", "build")),
        ("yarn", ("build",)),
        ("bun", ("run", "build")),
    ],
)
def test_commands_are_fixed_for_each_manager(
    tmp_path: Path, monkeypatch, manager: str, expected: tuple[str, ...]
) -> None:
    write_package(
        tmp_path,
        {
            "packageManager": f"{manager}@1",
            "scripts": {"build": "texte du projet ignoré"},
            "devDependencies": {"vite": "1"},
        },
    )
    (tmp_path / "node_modules").mkdir()
    monkeypatch.setattr(project_analyzer, "_resolve_executable", lambda name: f"/outils/{name}")
    analysis = analyze_project(tmp_path)
    assert analysis.state == ProjectState.BUILD_REQUIRED
    assert analysis.build_command == (f"/outils/{manager}", *expected)


def test_missing_executable_and_unsafe_output_are_rejected(tmp_path: Path, monkeypatch) -> None:
    write_package(tmp_path, {"scripts": {"build": "vite build"}, "devDependencies": {"vite": "1"}})
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    outside = tmp_path.parent / "outside-build"
    outside.mkdir(exist_ok=True)
    (outside / "index.html").write_text("secret", encoding="utf-8")
    (tmp_path / "dist").symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(project_analyzer, "_resolve_executable", lambda name: None)
    analysis = analyze_project(tmp_path)
    assert analysis.state == ProjectState.ERROR
    assert analysis.serve_path is None
    assert "introuvable" in analysis.diagnostic


def test_framework_public_output_and_unknown_framework(tmp_path: Path) -> None:
    public = tmp_path / "public"
    public.mkdir()
    (public / "index.html").write_text("vite public", encoding="utf-8")
    write_package(tmp_path, {"scripts": {"build": "vite build"}, "devDependencies": {"vite": "1"}})
    assert analyze_project(tmp_path).serve_path == public.resolve()

    (public / "index.html").unlink()
    write_package(tmp_path, {"scripts": {"build": "next build"}, "dependencies": {"next": "1"}})
    analysis = analyze_project(tmp_path)
    assert analysis.state == ProjectState.UNKNOWN
    assert "pas encore pris en charge" in analysis.diagnostic


def test_backup_config_filename_does_not_turn_html_into_vite(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("html", encoding="utf-8")
    (tmp_path / "vite.config.backup").write_text("", encoding="utf-8")
    assert analyze_project(tmp_path).framework == "Site HTML"


def test_plain_node_server_without_lockfile_launches_with_npm(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(project_analyzer, "_resolve_executable", lambda name: f"/usr/local/bin/{name}")
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"dev": "node server.mjs", "start": "node server.mjs"}}),
        encoding="utf-8",
    )
    (tmp_path / "server.mjs").write_text("// serveur\n", encoding="utf-8")

    analysis = analyze_project(tmp_path)

    assert [profile.script_name for profile in analysis.launch_profiles] == ["dev", "start"]
    assert all(profile.package_manager == "npm" for profile in analysis.launch_profiles)
    # Aucune dépendance déclarée : rien à installer avant de lancer.
    assert all(profile.dependencies_present for profile in analysis.launch_profiles)


def test_hidden_folders_are_not_scanned_for_freshness(tmp_path: Path) -> None:
    output = tmp_path / "dist"
    output.mkdir()
    (output / "index.html").write_text("<h1>ok</h1>", encoding="utf-8")
    hidden = tmp_path / ".cache" / "copie"
    hidden.mkdir(parents=True)
    newer = hidden / "main.js"
    newer.write_text("// copie", encoding="utf-8")
    later = (output / "index.html").stat().st_mtime + 100
    os.utime(newer, (later, later))

    assert project_analyzer._latest_source_mtime(tmp_path, output) < later


def test_node_server_diagnostic_says_it_can_be_launched(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(project_analyzer, "_resolve_executable", lambda name: f"/usr/local/bin/{name}")
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"dev": "node server.mjs"}}), encoding="utf-8"
    )

    analysis = analyze_project(tmp_path)

    assert "npm run dev" in analysis.diagnostic
    assert "pas encore pris en charge" not in analysis.diagnostic


def test_plain_node_server_is_labelled_node(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(project_analyzer, "_resolve_executable", lambda name: f"/usr/local/bin/{name}")
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"start": "node server.mjs"}}), encoding="utf-8"
    )
    assert analyze_project(tmp_path).framework == "Node.js"
