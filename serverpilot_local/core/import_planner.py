"""Plan project imports without launching commands or mutating application state."""

from __future__ import annotations

import os
from pathlib import Path
import sys
from typing import Callable, Iterable, Mapping

from .models import (
    ImportCandidate,
    ImportStatus,
    LaunchMode,
    LaunchProfile,
    LaunchProposal,
    ProjectAnalysis,
    ProjectIssue,
    ProjectState,
)
from .project_analyzer import analyze_project


PROJECT_MARKERS = (
    "index.html",
    "package.json",
    "astro.config.js",
    "astro.config.mjs",
    "astro.config.mts",
    "astro.config.ts",
    "vite.config.js",
    "vite.config.mjs",
    "vite.config.mts",
    "vite.config.ts",
)


def canonical_path(path: str | Path) -> Path:
    return Path(path).expanduser().resolve(strict=False)


def select_launch_profile(
    profiles: tuple[LaunchProfile, ...],
    saved: LaunchProfile | None,
    requested_mode: str,
) -> LaunchProfile | None:
    """Select a reviewed profile using the common ServerPilot launch policy."""
    by_id = {profile.id: profile for profile in profiles}
    if requested_mode == "saved":
        if saved is None:
            return None
        return by_id.get(saved.id)
    if requested_mode not in {"auto", LaunchMode.STATIC.value}:
        return next(
            (profile for profile in profiles if profile.mode.value == requested_mode),
            None,
        )
    if requested_mode == LaunchMode.STATIC.value:
        return None
    if saved is not None and not saved.custom and saved.id in by_id:
        return by_id[saved.id]
    priority = (
        LaunchMode.DEVELOPMENT,
        LaunchMode.PREVIEW,
        LaunchMode.START,
    )
    return next(
        (
            profile
            for mode in priority
            for profile in profiles
            if profile.mode == mode
        ),
        None,
    )


def recommend_launch(
    analysis: ProjectAnalysis,
    *,
    saved_profile: LaunchProfile | None = None,
    requested_port: int = 4174,
) -> LaunchProposal:
    """Recommend a launch mode without executing or preparing the project."""
    selected_port = int(requested_port)
    if not 1024 <= selected_port <= 65535:
        raise ValueError("Le port demandé doit être compris entre 1024 et 65535.")
    profile = select_launch_profile(
        analysis.launch_profiles,
        saved_profile,
        "auto",
    )
    if profile is not None:
        return LaunchProposal(
            mode=profile.mode,
            profile_id=profile.id,
            reason_code=analysis.reason_code or "package_script",
            reason=f"{profile.label} proposé à partir de package.json.",
            working_directory=profile.working_directory,
            requested_port=selected_port,
            command_argv=profile.command,
            requires_confirmation=(
                profile.custom or not profile.dependencies_present
            ),
        )
    if analysis.state == ProjectState.READY and analysis.serve_path is not None:
        command = (
            (
                sys.executable,
                "--serve",
                str(analysis.serve_path),
                "{port}",
            )
            if getattr(sys, "frozen", False)
            else (
                sys.executable,
                "-m",
                "serverpilot_local.app",
                "--serve",
                str(analysis.serve_path),
                "{port}",
            )
        )
        return LaunchProposal(
            mode=LaunchMode.STATIC,
            profile_id=None,
            reason_code=analysis.reason_code or "static_output",
            reason="Le serveur statique intégré peut servir cette sortie.",
            working_directory=analysis.serve_path,
            requested_port=selected_port,
            command_argv=command,
        )
    return LaunchProposal(
        mode=None,
        profile_id=None,
        reason_code=analysis.reason_code or "unsupported",
        reason=analysis.diagnostic,
        working_directory=analysis.project_path,
        requested_port=selected_port,
        requires_confirmation=bool(analysis.issues),
    )


def _direct_project_children(
    project: Path,
    cancel_requested: Callable[[], bool] | None = None,
) -> tuple[Path, ...]:
    try:
        children = sorted(project.iterdir(), key=lambda item: item.name.casefold())
    except OSError:
        return ()
    suggestions: list[Path] = []
    for child in children:
        if cancel_requested is not None and cancel_requested():
            break
        if len(suggestions) >= 500:
            break
        try:
            resolved = child.resolve()
            if (
                resolved.is_dir()
                and os.access(resolved, os.R_OK | os.X_OK)
                and any((resolved / marker).is_file() for marker in PROJECT_MARKERS)
                and resolved not in suggestions
            ):
                suggestions.append(resolved)
        except OSError:
            continue
    return tuple(suggestions)


def _invalid_candidate(
    requested: Path,
    canonical: Path,
    message: str,
) -> ImportCandidate:
    issue = ProjectIssue(
        code="invalid_path",
        message=message,
        action="choisir_dossier",
        action_label="Choisir un autre dossier",
    )
    return ImportCandidate(
        requested_path=requested,
        canonical_path=canonical,
        status=ImportStatus.INVALID,
        issues=(issue,),
    )


def analyze_import_candidates(
    paths: Iterable[str | Path],
    *,
    known_paths: Iterable[str | Path] = (),
    saved_profiles: Mapping[str, LaunchProfile] | None = None,
    requested_port: int = 4174,
    cancel_requested: Callable[[], bool] | None = None,
    on_candidate: Callable[[int, ImportCandidate], None] | None = None,
) -> tuple[ImportCandidate, ...]:
    """Analyze an ordered batch and represent every failure as a result."""
    known: set[Path] = set()
    known_identities: set[tuple[int, int]] = set()
    for path in known_paths:
        try:
            known_path = canonical_path(path)
            known.add(known_path)
            stat = known_path.stat()
            known_identities.add((stat.st_dev, stat.st_ino))
        except OSError:
            continue
    profiles = saved_profiles or {}
    seen: dict[Path, Path] = {}
    seen_identities: dict[tuple[int, int], Path] = {}
    results: list[ImportCandidate] = []

    def record(candidate: ImportCandidate) -> None:
        index = len(results)
        results.append(candidate)
        if on_candidate is not None:
            on_candidate(index, candidate)

    for raw_path in paths:
        if cancel_requested is not None and cancel_requested():
            break
        requested = Path(raw_path).expanduser()
        try:
            canonical = canonical_path(requested)
        except (OSError, RuntimeError, ValueError) as exc:
            record(
                _invalid_candidate(
                    requested,
                    requested.absolute(),
                    f"Le chemin ne peut pas être résolu : {exc}",
                )
            )
            continue
        identity: tuple[int, int] | None = None
        try:
            stat = canonical.stat()
            identity = (stat.st_dev, stat.st_ino)
        except OSError:
            pass
        duplicate_of = seen.get(canonical)
        if duplicate_of is None and identity is not None:
            duplicate_of = seen_identities.get(identity)
        if duplicate_of is not None:
            issue = ProjectIssue(
                code="duplicate_path",
                message="Ce dossier figure déjà dans cette sélection.",
                action="ignorer_doublon",
                action_label="Ignorer le doublon",
            )
            record(
                ImportCandidate(
                    requested_path=requested,
                    canonical_path=canonical,
                    status=ImportStatus.DUPLICATE,
                    issues=(issue,),
                    duplicate_of=duplicate_of,
                )
            )
            continue
        seen[canonical] = canonical
        if identity is not None:
            seen_identities[identity] = canonical

        if not requested.exists():
            record(
                _invalid_candidate(
                    requested,
                    canonical,
                    f"Le dossier est introuvable : {requested}",
                )
            )
            continue
        if not requested.is_dir():
            record(
                _invalid_candidate(
                    requested,
                    canonical,
                    f"L'entrée n'est pas un dossier : {requested}",
                )
            )
            continue
        if not os.access(requested, os.R_OK | os.X_OK):
            record(
                _invalid_candidate(
                    requested,
                    canonical,
                    f"Le dossier est illisible : {requested}",
                )
            )
            continue

        try:
            analysis = analyze_project(
                canonical,
                cancel_requested=cancel_requested,
                shallow=True,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            record(
                _invalid_candidate(
                    requested,
                    canonical,
                    f"Le dossier ne peut pas être analysé : {exc}",
                )
            )
            continue
        if cancel_requested is not None and cancel_requested():
            break
        saved = profiles.get(str(canonical))
        proposal = recommend_launch(
            analysis,
            saved_profile=saved,
            requested_port=requested_port,
        )
        suggestions = (
            _direct_project_children(canonical, cancel_requested)
            if analysis.state in {ProjectState.UNKNOWN, ProjectState.ERROR}
            else ()
        )
        if canonical in known or (
            identity is not None and identity in known_identities
        ):
            status = ImportStatus.EXISTING
        elif suggestions:
            status = ImportStatus.CONTAINER
        elif analysis.state == ProjectState.READY and not analysis.issues:
            status = ImportStatus.READY
        elif analysis.state in {
            ProjectState.BUILD_REQUIRED,
            ProjectState.DEPENDENCIES_MISSING,
        }:
            status = ImportStatus.ACTION_REQUIRED
        elif analysis.state in {ProjectState.UNKNOWN, ProjectState.ERROR}:
            status = ImportStatus.CONFIGURATION_REQUIRED
        elif analysis.issues:
            status = ImportStatus.ACTION_REQUIRED
        else:
            status = ImportStatus.CONFIGURATION_REQUIRED
        record(
            ImportCandidate(
                requested_path=requested,
                canonical_path=canonical,
                status=status,
                analysis=analysis,
                proposal=proposal,
                issues=analysis.issues,
                suggested_children=suggestions,
            )
        )
    return tuple(results)
