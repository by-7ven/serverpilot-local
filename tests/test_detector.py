from pathlib import Path

import pytest

from serverpilot_local.core.detector import ProjectDetectionError, detect_static_target


def test_root_index_is_served(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<h1>Bonjour</h1>", encoding="utf-8")

    target = detect_static_target(tmp_path)

    assert target.project_path == tmp_path.resolve()
    assert target.serve_path == tmp_path.resolve()
    assert "racine" in target.note


def test_astro_build_is_preferred_over_source_index(tmp_path: Path) -> None:
    (tmp_path / "astro.config.mjs").write_text("", encoding="utf-8")
    (tmp_path / "index.html").write_text("source", encoding="utf-8")
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / "index.html").write_text("build", encoding="utf-8")

    target = detect_static_target(tmp_path)

    assert target.serve_path == (tmp_path / "dist").resolve()
    assert target.project_type == "Astro"
    assert "dist/" in target.note


def test_public_fallback_and_missing_index_note(tmp_path: Path) -> None:
    public = tmp_path / "public"
    public.mkdir()
    (public / "index.html").write_text("public", encoding="utf-8")
    assert detect_static_target(tmp_path).serve_path == public.resolve()

    (public / "index.html").unlink()
    with pytest.raises(ProjectDetectionError, match="Aucun index.html"):
        detect_static_target(tmp_path)


def test_build_directory_wins_without_framework_marker(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("source", encoding="utf-8")
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "index.html").write_text("build", encoding="utf-8")

    assert detect_static_target(tmp_path).serve_path == (tmp_path / "build").resolve()
