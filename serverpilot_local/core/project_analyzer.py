"""Inspect web projects without executing their configuration or scripts."""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from .models import (
    DetectionCode,
    LaunchMode,
    LaunchProfile,
    ProjectAnalysis,
    ProjectIssue,
    ProjectState,
)
from .launch_diagnostics import diagnose_project_path


LOCKFILES = {
    "pnpm-lock.yaml": "pnpm",
    "yarn.lock": "yarn",
    "bun.lock": "bun",
    "bun.lockb": "bun",
    "package-lock.json": "npm",
}


def _package_manager(project: Path, package: dict[str, Any]) -> tuple[str | None, str | None]:
    declared = str(package.get("packageManager") or "").split("@", 1)[0].strip()
    detected = {manager for filename, manager in LOCKFILES.items() if (project / filename).is_file()}
    if len(detected) > 1:
        return None, "Plusieurs lockfiles incompatibles sont présents. Gardez celui du gestionnaire utilisé."
    if detected:
        locked = detected.pop()
        if declared in {"npm", "pnpm", "yarn", "bun"} and declared != locked:
            return None, "Le champ packageManager ne correspond pas au lockfile du projet."
        return locked, None
    if declared in {"npm", "pnpm", "yarn", "bun"}:
        return declared, None
    # Sans lockfile ni champ packageManager, Node utilise npm : c'est le cas
    # des petits serveurs (« node server.mjs ») qui n'ont aucune dépendance.
    return "npm", None


def _resolve_executable(name: str) -> str | None:
    paths = [
        os.environ.get("PATH", ""),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        str(Path.home() / ".local" / "bin"),
    ]
    search_path = os.pathsep.join(part for part in paths if part)
    return shutil.which(name, path=search_path)


def _declares_dependencies(project: Path) -> bool:
    try:
        package = json.loads((project / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    if not isinstance(package, dict):
        return True
    return any(
        isinstance(package.get(key), dict) and bool(package.get(key))
        for key in ("dependencies", "devDependencies", "optionalDependencies")
    )


def _dependencies_present(project: Path) -> bool:
    if (project / "package.json").is_file() and not _declares_dependencies(project):
        return True
    return (project / "node_modules").is_dir() or any(
        (project / filename).is_file()
        for filename in (".pnp.cjs", ".pnp.js", ".pnp.loader.mjs")
    )


def _commands(manager: str, executable: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    install = (executable, "install")
    if manager in {"npm", "pnpm", "bun"}:
        build = (executable, "run", "build")
    else:
        build = (executable, "build")
    return install, build


def _dynamic_project_type(package: dict[str, Any], fallback: str) -> str:
    dependencies: dict[str, Any] = {}
    for key in ("dependencies", "devDependencies"):
        current = package.get(key)
        if isinstance(current, dict):
            dependencies.update(current)
    if "next" in dependencies:
        return "Next.js"
    if "nuxt" in dependencies:
        return "Nuxt"
    if "@sveltejs/kit" in dependencies:
        return "SvelteKit"
    if "svelte" in dependencies:
        return "Svelte"
    if "@angular/core" in dependencies:
        return "Angular"
    if "vue" in dependencies:
        return "Vue"
    return fallback if fallback != "Site HTML" else "Projet web"


def _script_command(
    manager: str,
    executable: str,
    script_name: str,
    project_type: str,
) -> tuple[str, ...]:
    if manager == "yarn":
        base = (executable, script_name)
        separator: tuple[str, ...] = ()
    else:
        base = (executable, "run", script_name)
        separator = ("--",)
    if project_type == "Next.js":
        port_arguments = ("-H", "127.0.0.1", "-p", "{port}")
    elif project_type == "Angular":
        port_arguments = ("--host", "127.0.0.1", "--port", "{port}")
    else:
        port_arguments = ("--host", "127.0.0.1", "--port", "{port}")
    return (*base, *separator, *port_arguments)


def _launch_profiles(
    project: Path,
    package: dict[str, Any],
    fallback_type: str,
) -> tuple[LaunchProfile, ...]:
    scripts = package.get("scripts") if isinstance(package.get("scripts"), dict) else {}
    detected = [
        name
        for name in ("dev", "start", "preview")
        if isinstance(scripts.get(name), str) and bool(str(scripts.get(name)).strip())
    ]
    if not detected:
        return ()
    manager, manager_error = _package_manager(project, package)
    if manager_error or manager is None:
        return ()
    executable = _resolve_executable(manager)
    if executable is None:
        return ()
    labels = {
        "dev": "Serveur de développement",
        "start": "Démarrage du projet",
        "preview": "Aperçu de la technologie",
    }
    modes = {
        "dev": LaunchMode.DEVELOPMENT,
        "start": LaunchMode.START,
        "preview": LaunchMode.PREVIEW,
    }
    project_type = _dynamic_project_type(package, fallback_type)
    dependencies_present = _dependencies_present(project)
    return tuple(
        LaunchProfile(
            id=f"{manager}-{script_name}",
            mode=modes[script_name],
            label=labels[script_name],
            project_path=project,
            working_directory=project,
            command=_script_command(manager, executable, script_name, project_type),
            package_manager=manager,
            script_name=script_name,
            project_type=project_type,
            dependencies_present=dependencies_present,
        )
        for script_name in detected
    )


def _structured_analysis(
    analysis: ProjectAnalysis,
    package: dict[str, Any],
) -> ProjectAnalysis:
    project = analysis.project_path
    diagnostic = analysis.diagnostic.casefold()
    evidence: list[str] = []
    issues: list[ProjectIssue] = []

    lockfiles = sorted(
        filename for filename in LOCKFILES if (project / filename).is_file()
    )
    if (project / "package.json").is_file():
        evidence.append("package.json")

    for marker in (
        "astro.config.mjs",
        "astro.config.js",
        "astro.config.ts",
        "vite.config.js",
        "vite.config.mjs",
        "vite.config.ts",
    ):
        if (project / marker).is_file():
            evidence.append(marker)
    evidence.extend(lockfiles)
    evidence.extend(
        f"script {profile.script_name}"
        for profile in analysis.launch_profiles
        if profile.script_name
    )

    if "package.json est invalide" in diagnostic or "doit contenir un objet" in diagnostic:
        reason_code = DetectionCode.INVALID_PACKAGE.value
        issues.append(
            ProjectIssue(
                code="invalid_package",
                message=analysis.diagnostic,
                action="corriger_package",
                action_label="Corriger package.json",
            )
        )
    elif "lockfile" in diagnostic or "packagemanager ne correspond pas" in diagnostic:
        reason_code = DetectionCode.LOCKFILE_CONFLICT.value
        issues.append(
            ProjectIssue(
                code="lockfile_conflict",
                message=analysis.diagnostic,
                action="resoudre_lockfiles",
                action_label="Vérifier les lockfiles",
            )
        )
    elif "exécutable est introuvable" in diagnostic:
        reason_code = DetectionCode.MISSING_EXECUTABLE.value
        issues.append(
            ProjectIssue(
                code="missing_executable",
                message=analysis.diagnostic,
                action="installer_gestionnaire",
                action_label=f"Installer {analysis.package_manager or 'le gestionnaire'}",
            )
        )
    elif analysis.launch_profiles:
        reason_code = DetectionCode.PACKAGE_SCRIPT.value
    elif analysis.state == ProjectState.READY and analysis.serve_path is not None:
        if analysis.serve_path == project and (project / "index.html").is_file():
            reason_code = DetectionCode.HTML_ROOT.value
            evidence.append("index.html")
        else:
            reason_code = DetectionCode.STATIC_OUTPUT.value
            try:
                relative = analysis.serve_path.relative_to(project)
                evidence.append(f"{relative}/index.html")
            except ValueError:
                evidence.append(str(analysis.serve_path))
    elif analysis.framework not in {"Projet web", "Site HTML"}:
        reason_code = DetectionCode.FRAMEWORK_MARKER.value
    else:
        reason_code = DetectionCode.UNSUPPORTED.value

    dynamic_dependencies_missing = any(
        not profile.dependencies_present for profile in analysis.launch_profiles
    )
    if analysis.state == ProjectState.DEPENDENCIES_MISSING or dynamic_dependencies_missing:
        install_command = analysis.install_command
        if install_command is None and analysis.launch_profiles:
            profile = analysis.launch_profiles[0]
            if profile.package_manager:
                executable = _resolve_executable(profile.package_manager)
                if executable is not None:
                    install_command, _ = _commands(
                        profile.package_manager,
                        executable,
                    )
        issues.insert(
            0,
            ProjectIssue(
                code="dependencies_missing",
                message="Les dépendances du projet ne sont pas installées.",
                action="installer_dependances",
                action_label="Installer les dépendances",
                command_argv=install_command,
            ),
        )
    elif analysis.state == ProjectState.BUILD_REQUIRED:
        issues.append(
            ProjectIssue(
                code="build_required",
                message=analysis.diagnostic,
                action="construire_projet",
                action_label="Construire le projet",
                command_argv=analysis.build_command,
            )
        )
    elif analysis.state == ProjectState.UNKNOWN and not issues:
        issues.append(
            ProjectIssue(
                code="configuration_required",
                message=analysis.diagnostic,
                action="configurer_commande",
                action_label="Configurer le lancement",
            )
        )
    elif analysis.state == ProjectState.ERROR and not issues:
        issues.append(
            ProjectIssue(
                code="analysis_error",
                message=analysis.diagnostic,
                action="ouvrir_dossier",
                action_label="Ouvrir le dossier",
            )
        )

    unique_evidence = tuple(dict.fromkeys(evidence))
    return replace(
        analysis,
        reason_code=reason_code,
        evidence=unique_evidence,
        issues=tuple(issues),
    )


def _framework(project: Path, package: dict[str, Any]) -> tuple[str, tuple[str, ...], bool]:
    dependencies: dict[str, Any] = {}
    for key in ("dependencies", "devDependencies"):
        current = package.get(key)
        if isinstance(current, dict):
            dependencies.update(current)
    scripts = package.get("scripts") if isinstance(package.get("scripts"), dict) else {}
    build_script = str(scripts.get("build") or "")
    root_names = {item.name for item in project.iterdir()} if project.is_dir() else set()

    astro_configs = {"astro.config.mjs", "astro.config.js", "astro.config.ts", "astro.config.mts"}
    vite_configs = {"vite.config.js", "vite.config.mjs", "vite.config.ts", "vite.config.mts"}
    astro = "astro" in dependencies or bool(root_names & astro_configs)
    vite = (
        "vite" in dependencies
        or bool(root_names & vite_configs)
        or "vite" in build_script.split()
    )
    react = "react" in dependencies
    if astro:
        return "Astro", ("dist", "build", "out", "public"), False
    if vite:
        return ("React + Vite" if react else "Vite"), ("dist", "build", "out", "public"), react
    return "Site HTML", ("dist", "build", "out"), False


def _safe_output(project: Path, names: tuple[str, ...]) -> Path | None:
    for name in names:
        candidate = project / name
        if not (candidate / "index.html").is_file():
            continue
        try:
            resolved = candidate.resolve()
            resolved.relative_to(project)
        except (OSError, ValueError):
            continue
        return resolved
    return None


def _latest_source_mtime(
    project: Path,
    output: Path,
    cancel_requested: Callable[[], bool] | None = None,
) -> float:
    latest = 0.0
    root_files = [
        "package.json",
        "index.html",
        "astro.config.mjs",
        "astro.config.js",
        "astro.config.ts",
        "vite.config.js",
        "vite.config.mjs",
        "vite.config.ts",
        *LOCKFILES,
    ]
    candidates = [project / name for name in root_files]
    excluded = {"node_modules", ".git", ".serverpilot", ".astro", "dist", "build", "out"}
    visited = 0
    for root, directories, filenames in os.walk(project, followlinks=False):
        if cancel_requested is not None and cancel_requested():
            return latest
        root_path = Path(root)
        directories[:] = [
            name
            for name in directories
            if name not in excluded
            and not name.startswith(".")
            and not (root_path / name).is_symlink()
        ]
        for filename in filenames:
            if cancel_requested is not None and cancel_requested():
                return latest
            candidates.append(root_path / filename)
            visited += 1
            if visited >= 10_000:
                directories.clear()
                break
    for candidate in candidates:
        if cancel_requested is not None and cancel_requested():
            return latest
        try:
            resolved = candidate.resolve()
            resolved.relative_to(project)
            if output == resolved or output in resolved.parents:
                continue
            latest = max(latest, candidate.stat().st_mtime)
        except (OSError, ValueError):
            continue
    return latest


def _analyze_static_project(
    path: str | Path,
    force_build: bool = False,
    cancel_requested: Callable[[], bool] | None = None,
    shallow: bool = False,
) -> ProjectAnalysis:
    project = Path(path).expanduser().resolve()
    if not project.is_dir():
        return ProjectAnalysis(
            project, "Projet web", ProjectState.ERROR, f"Dossier introuvable : {project}"
        )

    package_path = project / "package.json"
    package: dict[str, Any] = {}
    if package_path.is_file():
        try:
            loaded = json.loads(package_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return ProjectAnalysis(
                project,
                "Projet web",
                ProjectState.ERROR,
                f"Le fichier package.json est invalide : {exc}",
            )
        if not isinstance(loaded, dict):
            return ProjectAnalysis(
                project, "Projet web", ProjectState.ERROR, "package.json doit contenir un objet JSON."
            )
        package = loaded

    framework, output_names, spa_fallback = _framework(project, package)
    recognized_framework = framework != "Site HTML"
    output = _safe_output(project, output_names)

    if not recognized_framework:
        if output is not None:
            return ProjectAnalysis(
                project, framework, ProjectState.READY, f"Sortie statique détectée dans {output.name}/.", output
            )
        root_index = project / "index.html"
        if root_index.is_file():
            return ProjectAnalysis(
                project, framework, ProjectState.READY, "Site HTML détecté à la racine.", project
            )
        public = project / "public"
        if (public / "index.html").is_file():
            return ProjectAnalysis(
                project, framework, ProjectState.READY, "Site HTML détecté dans public/.", public.resolve()
            )
        if not package:
            return ProjectAnalysis(
                project,
                "Projet web",
                ProjectState.UNKNOWN,
                "ServerPilot ne peut pas préparer ce projet automatiquement. "
                "Aucun index.html ni projet Astro ou Vite n'a été détecté. "
                "Construisez d'abord une sortie statique contenant un index.html, puis actualisez l'analyse.",
            )
        return ProjectAnalysis(
            project,
            "Projet web",
            ProjectState.UNKNOWN,
            "Ce type de projet n'est pas encore pris en charge par le lancement intelligent. "
            "Exportez d'abord une version statique contenant un index.html, puis utilisez "
            "« Relancer l'analyse ». ServerPilot détecte automatiquement HTML, Astro et Vite.",
        )

    scripts = package.get("scripts") if isinstance(package.get("scripts"), dict) else {}
    has_build = isinstance(scripts.get("build"), str) and bool(scripts.get("build", "").strip())
    stale = False
    if output is not None:
        try:
            stale = False if shallow else (
                _latest_source_mtime(
                    project,
                    output,
                    cancel_requested,
                ) > (output / "index.html").stat().st_mtime + 0.01
            )
        except OSError:
            stale = True
        if not stale and not force_build:
            manager, _ = _package_manager(project, package) if package else (None, None)
            executable = _resolve_executable(manager) if manager and has_build else None
            install_command = None
            build_command = None
            if executable is not None and manager is not None:
                install_command, build_command = _commands(manager, executable)
            return ProjectAnalysis(
                project,
                framework,
                ProjectState.READY,
                f"Version {framework} prête dans {output.name}/.",
                output,
                package_manager=manager,
                executable=executable,
                install_command=install_command,
                build_command=build_command,
                dependencies_present=_dependencies_present(project),
                output_stale=False,
                build_script_present=has_build,
                spa_fallback=spa_fallback,
            )
    manager, manager_error = _package_manager(project, package)
    if manager_error:
        return ProjectAnalysis(
            project, framework, ProjectState.UNKNOWN, manager_error, output, build_script_present=has_build,
            spa_fallback=spa_fallback,
        )
    if not has_build:
        return ProjectAnalysis(
            project,
            framework if recognized_framework else "Projet web",
            ProjectState.UNKNOWN,
            "Aucun script de construction n'est défini dans package.json. "
            "Ajoutez ou exécutez manuellement le script de construction prévu par ce projet, puis actualisez l'analyse.",
            output,
            package_manager=manager,
            build_script_present=False,
            spa_fallback=spa_fallback,
        )

    executable = _resolve_executable(manager or "npm")
    if executable is None:
        return ProjectAnalysis(
            project,
            framework,
            ProjectState.ERROR,
            f"{manager or 'npm'} est détecté mais son exécutable est introuvable sur ce Mac. "
            "Installez cet outil ou rendez-le accessible dans le PATH, puis actualisez l'analyse.",
            output,
            package_manager=manager,
            build_script_present=True,
            spa_fallback=spa_fallback,
        )
    install_command, build_command = _commands(manager or "npm", executable)
    dependencies_present = _dependencies_present(project)
    state = ProjectState.BUILD_REQUIRED if dependencies_present else ProjectState.DEPENDENCIES_MISSING
    diagnostic = (
        "Une reconstruction complète a été demandée."
        if force_build and output is not None and not stale
        else (
            "La construction existante est plus ancienne que les sources."
            if stale
            else "Le projet doit être construit avant son lancement."
        )
    )
    if not dependencies_present:
        diagnostic += " Les dépendances doivent d'abord être installées."
    return ProjectAnalysis(
        project,
        framework,
        state,
        diagnostic,
        output,
        manager,
        executable,
        install_command,
        build_command,
        dependencies_present,
        stale,
        True,
        spa_fallback,
        force_build,
    )


def analyze_project(
    path: str | Path,
    force_build: bool = False,
    cancel_requested: Callable[[], bool] | None = None,
    shallow: bool = False,
) -> ProjectAnalysis:
    """Analyze static output and expose safe dynamic argv templates when available."""
    issue = diagnose_project_path(path)
    if issue is not None:
        return ProjectAnalysis(
            Path(path).expanduser().absolute(), "Projet web", ProjectState.ERROR,
            issue.message, reason_code=issue.code.lower(),
            issues=(ProjectIssue(issue.code.lower(), issue.message, issue.action, issue.action_label),),
        )
    analysis = _analyze_static_project(
        path,
        force_build=force_build,
        cancel_requested=cancel_requested,
        shallow=shallow,
    )
    project = analysis.project_path
    package_path = project / "package.json"
    if not package_path.is_file():
        return _structured_analysis(analysis, {})
    try:
        package = json.loads(package_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _structured_analysis(analysis, {})
    if not isinstance(package, dict):
        return _structured_analysis(analysis, {})
    _manager, manager_error = _package_manager(project, package)
    if manager_error and (
        "Plusieurs lockfiles" in manager_error
        or "ne correspond pas au lockfile" in manager_error
    ):
        return _structured_analysis(
            replace(
                analysis,
                state=ProjectState.UNKNOWN,
                diagnostic=manager_error,
                launch_profiles=(),
            ),
            package,
        )
    profiles = _launch_profiles(project, package, analysis.framework)
    if profiles and analysis.framework in {"Projet web", "Site HTML"}:
        # Pas de framework reconnu mais un script « node … » : c'est un serveur Node.
        scripts = package.get("scripts") if isinstance(package.get("scripts"), dict) else {}
        if any(str(scripts.get(name, "")).strip().startswith("node ") for name in ("dev", "start")):
            analysis = replace(analysis, framework="Node.js")
    if profiles and analysis.state == ProjectState.UNKNOWN:
        # Pas de version statique, mais un script de lancement : c'est un
        # serveur (Node, Vite…) que ServerPilot sait démarrer directement.
        first = profiles[0]
        analysis = replace(
            analysis,
            diagnostic=(
                f"Serveur détecté : ServerPilot le lance avec « {first.package_manager} "
                f"run {first.script_name} » et lui donne son port."
            ),
        )
    return _structured_analysis(
        replace(analysis, launch_profiles=profiles),
        package,
    )
