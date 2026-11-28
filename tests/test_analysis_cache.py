import json
import os
from pathlib import Path

from serverpilot_local.core import project_analyzer
from serverpilot_local.core.analysis_cache import (
    CACHE_VERSION,
    ProjectAnalysisCache,
    project_analysis_signature,
)


def test_unchanged_project_uses_persistent_cache(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    (project / "index.html").write_text("<h1>Bonjour</h1>", encoding="utf-8")
    cache_path = tmp_path / "data" / "analysis_cache.json"
    original = project_analyzer.analyze_project
    calls = 0

    def counted(path, **kwargs):
        nonlocal calls
        calls += 1
        return original(path, **kwargs)

    monkeypatch.setattr(project_analyzer, "analyze_project", counted)
    first = ProjectAnalysisCache(cache_path).analyze(project)
    second = ProjectAnalysisCache(cache_path).analyze(project)

    assert calls == 1
    assert first.from_cache is False
    assert second.from_cache is True
    assert second.project_path == project.resolve()
    assert second.serve_path == project.resolve()


def test_source_change_invalidates_analysis_cache(
    tmp_path: Path, monkeypatch
) -> None:
    project = tmp_path / "site"
    project.mkdir()
    page = project / "index.html"
    page.write_text("première version", encoding="utf-8")
    cache = ProjectAnalysisCache(tmp_path / "cache.json")
    original = project_analyzer.analyze_project
    calls = 0

    def counted(path, **kwargs):
        nonlocal calls
        calls += 1
        return original(path, **kwargs)

    monkeypatch.setattr(project_analyzer, "analyze_project", counted)
    cache.analyze(project)
    page.write_text("deuxième version, plus longue", encoding="utf-8")
    os.utime(page, None)
    refreshed = cache.analyze(project)

    assert calls == 2
    assert refreshed.from_cache is False


def test_invalid_cache_is_ignored_and_replaced(tmp_path: Path) -> None:
    project = tmp_path / "site"
    project.mkdir()
    (project / "index.html").write_text("ok", encoding="utf-8")
    cache_path = tmp_path / "cache.json"
    cache_path.write_text("{fichier cassé", encoding="utf-8")

    result = ProjectAnalysisCache(cache_path).analyze(project)
    payload = json.loads(cache_path.read_text(encoding="utf-8"))

    assert result.from_cache is False
    assert payload["version"] == CACHE_VERSION
    assert str(project.resolve()) in payload["entries"]


def test_signature_does_not_read_environment_file(tmp_path: Path) -> None:
    project = tmp_path / "site"
    project.mkdir()
    secret = project / ".env"
    secret.write_text("PASSWORD=secret", encoding="utf-8")
    before = project_analysis_signature(project)
    secret.write_text("PASSWORD=autre", encoding="utf-8")
    after = project_analysis_signature(project)

    assert before == after


def test_truncated_signature_is_never_reused(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "large-site"
    project.mkdir()
    for index in range(4):
        (project / f"{index}.html").write_text(str(index), encoding="utf-8")
    cache = ProjectAnalysisCache(
        tmp_path / "cache.json",
        max_signature_files=2,
    )
    original = project_analyzer.analyze_project
    calls = 0

    def counted(path, **kwargs):
        nonlocal calls
        calls += 1
        return original(path, **kwargs)

    monkeypatch.setattr(project_analyzer, "analyze_project", counted)
    cache.analyze(project)
    cache.analyze(project)

    assert calls == 2


def test_exact_signature_limit_remains_cacheable(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "exact-site"
    project.mkdir()
    for index in range(2):
        (project / f"{index}.txt").write_text(str(index), encoding="utf-8")
    cache = ProjectAnalysisCache(
        tmp_path / "cache.json",
        max_signature_files=2,
    )
    original = project_analyzer.analyze_project
    calls = 0

    def counted(path, **kwargs):
        nonlocal calls
        calls += 1
        return original(path, **kwargs)

    monkeypatch.setattr(project_analyzer, "analyze_project", counted)
    cache.analyze(project)
    cached = cache.analyze(project)

    assert calls == 1
    assert cached.from_cache is True


def test_decision_file_content_change_invalidates_same_metadata(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project = tmp_path / "decision-site"
    project.mkdir()
    package = project / "package.json"
    package.write_text('{"scripts":{"dev":"vite"}}', encoding="utf-8")
    cache = ProjectAnalysisCache(tmp_path / "cache.json")
    original = project_analyzer.analyze_project
    calls = 0

    def counted(path, **kwargs):
        nonlocal calls
        calls += 1
        return original(path, **kwargs)

    monkeypatch.setattr(project_analyzer, "analyze_project", counted)
    cache.analyze(project)
    metadata = package.stat()
    package.write_text('{"scripts":{"dev":"next"}}', encoding="utf-8")
    os.utime(package, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
    cache.analyze(project)

    assert calls == 2
