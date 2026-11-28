"""Compatibility wrapper around the structured project analysis."""

from __future__ import annotations

from pathlib import Path

from .models import ProjectTarget
from .project_analyzer import analyze_project


class ProjectDetectionError(ValueError):
    pass


def detect_static_target(raw_path: str | Path) -> ProjectTarget:
    analysis = analyze_project(raw_path)
    if analysis.state.value == "ready":
        return analysis.to_target()
    raise ProjectDetectionError(analysis.diagnostic)
