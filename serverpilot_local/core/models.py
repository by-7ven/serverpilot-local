"""Data models shared by storage, process management and UI."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any


SHELL_EXECUTABLES = {"bash", "csh", "dash", "fish", "ksh", "sh", "tcsh", "zsh"}
SENSITIVE_ARGUMENT_NAMES = {
    "api_key",
    "apikey",
    "auth",
    "authorization",
    "access_token",
    "password",
    "passwd",
    "secret",
    "token",
}


def validate_custom_command(command: tuple[str, ...]) -> None:
    """Reject shell indirection and arguments that would persist credentials."""
    executable = Path(command[0]).name.casefold() if command else ""
    if executable in SHELL_EXECUTABLES:
        raise ValueError(
            "Les interpréteurs de commandes ne sont pas autorisés. "
            "Saisissez directement le programme et ses arguments."
        )
    for argument in command:
        lowered = str(argument).strip().casefold()
        name = lowered.split("=", 1)[0].lstrip("-").replace("-", "_")
        if name in SENSITIVE_ARGUMENT_NAMES:
            raise ValueError(
                "La commande semble contenir un secret. Configurez cette valeur dans le projet "
                "sans l'enregistrer dans ServerPilot."
            )
        if "://" in lowered:
            authority = lowered.split("://", 1)[1].split("/", 1)[0]
            if "@" in authority and ":" in authority.split("@", 1)[0]:
                raise ValueError(
                    "Une URL contenant des identifiants ne peut pas être enregistrée."
                )


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class ProjectTarget:
    project_path: Path
    serve_path: Path
    note: str
    project_type: str = "Site statique"
    spa_fallback: bool = False


class ProjectState(str, Enum):
    READY = "ready"
    BUILD_REQUIRED = "build_required"
    DEPENDENCIES_MISSING = "dependencies_missing"
    UNKNOWN = "unknown"
    ERROR = "error"


class LaunchMode(str, Enum):
    STATIC = "static"
    DEVELOPMENT = "dev"
    START = "start"
    PREVIEW = "preview"
    CUSTOM = "custom"


class ImportStatus(str, Enum):
    READY = "ready"
    ACTION_REQUIRED = "action_required"
    CONFIGURATION_REQUIRED = "configuration_required"
    EXISTING = "existing"
    DUPLICATE = "duplicate"
    INVALID = "invalid"
    CONTAINER = "container"


class DetectionCode(str, Enum):
    HTML_ROOT = "html_root"
    STATIC_OUTPUT = "static_output"
    FRAMEWORK_MARKER = "framework_marker"
    PACKAGE_SCRIPT = "package_script"
    INVALID_PACKAGE = "invalid_package"
    LOCKFILE_CONFLICT = "lockfile_conflict"
    MISSING_EXECUTABLE = "missing_executable"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True)
class ProjectIssue:
    code: str
    message: str
    action: str
    action_label: str
    command_argv: tuple[str, ...] | None = None

    def to_dict(self, *, include_command: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "action": self.action,
            "actionLabel": self.action_label,
        }
        if include_command:
            data["commandArgv"] = (
                list(self.command_argv) if self.command_argv else None
            )
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProjectIssue":
        raw_command = data.get("commandArgv") or data.get("command_argv")
        command = (
            tuple(str(argument) for argument in raw_command)
            if isinstance(raw_command, (list, tuple))
            else None
        )
        return cls(
            code=str(data.get("code") or "unknown"),
            message=str(data.get("message") or ""),
            action=str(data.get("action") or ""),
            action_label=str(data.get("actionLabel") or data.get("action_label") or ""),
            command_argv=command,
        )


@dataclass(frozen=True)
class LaunchProfile:
    """A reviewed argv template for one project launch mode."""

    id: str
    mode: LaunchMode
    label: str
    project_path: Path
    working_directory: Path
    command: tuple[str, ...]
    requested_port: int = 4174
    package_manager: str | None = None
    script_name: str | None = None
    project_type: str = "Projet web"
    dependencies_present: bool = True
    custom: bool = False

    def __post_init__(self) -> None:
        if not self.id.strip() or not self.label.strip():
            raise ValueError("Le profil de lancement doit avoir un identifiant et un nom.")
        if not self.command or any(not str(argument) for argument in self.command):
            raise ValueError("La commande de lancement contient un argument vide.")
        if any("\x00" in str(argument) for argument in self.command):
            raise ValueError("La commande de lancement contient un caractère interdit.")
        if not 1024 <= int(self.requested_port) <= 65535:
            raise ValueError("Le port demandé doit être compris entre 1024 et 65535.")
        if self.mode != LaunchMode.STATIC and not self.has_port_placeholder:
            raise ValueError("La commande doit contenir le marqueur {port}.")
        if self.custom:
            validate_custom_command(self.command)

    @property
    def has_port_placeholder(self) -> bool:
        return any("{port}" in str(argument) for argument in self.command)

    def materialize_command(self, port: int) -> tuple[str, ...]:
        selected = int(port)
        if not 1024 <= selected <= 65535:
            raise ValueError("Le port choisi doit être compris entre 1024 et 65535.")
        if self.mode != LaunchMode.STATIC and not self.has_port_placeholder:
            raise ValueError("La commande ne fournit aucune stratégie de port.")
        return tuple(str(argument).replace("{port}", str(selected)) for argument in self.command)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "mode": self.mode.value,
            "label": self.label,
            "projectPath": str(self.project_path),
            "workingDirectory": str(self.working_directory),
            "command": list(self.command),
            "requestedPort": self.requested_port,
            "packageManager": self.package_manager,
            "scriptName": self.script_name,
            "projectType": self.project_type,
            "dependenciesPresent": self.dependencies_present,
            "custom": self.custom,
        }

    def to_public_dict(self) -> dict[str, Any]:
        """Return the reviewed fields that may be exposed to local automation."""
        data: dict[str, Any] = {
            "id": self.id,
            "mode": self.mode.value,
            "label": self.label,
            "workingDirectory": str(self.working_directory),
            "requestedPort": self.requested_port,
            "packageManager": self.package_manager,
            "scriptName": self.script_name,
            "projectType": self.project_type,
            "dependenciesPresent": self.dependencies_present,
            "custom": self.custom,
        }
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LaunchProfile":
        raw_command = data.get("command") or data.get("commandArgv") or []
        if not isinstance(raw_command, (list, tuple)):
            raise ValueError("La commande enregistrée n'est pas une liste d'arguments.")
        raw_mode = str(data.get("mode") or LaunchMode.CUSTOM.value)
        try:
            mode = LaunchMode(raw_mode)
        except ValueError as exc:
            raise ValueError(f"Mode de lancement inconnu : {raw_mode}") from exc
        project_path = Path(str(data.get("projectPath") or data.get("project_path") or ""))
        working_directory = Path(
            str(data.get("workingDirectory") or data.get("working_directory") or project_path)
        )
        return cls(
            id=str(data.get("id") or f"{mode.value}-profile"),
            mode=mode,
            label=str(data.get("label") or "Commande personnalisée"),
            project_path=project_path,
            working_directory=working_directory,
            command=tuple(str(argument) for argument in raw_command),
            requested_port=int(data.get("requestedPort") or data.get("requested_port") or 4174),
            package_manager=(
                str(data.get("packageManager") or data.get("package_manager") or "") or None
            ),
            script_name=str(data.get("scriptName") or data.get("script_name") or "") or None,
            project_type=str(data.get("projectType") or data.get("project_type") or "Projet web"),
            dependencies_present=bool(
                data.get("dependenciesPresent", data.get("dependencies_present", True))
            ),
            custom=bool(data.get("custom", mode == LaunchMode.CUSTOM)),
        )


@dataclass(frozen=True)
class LaunchProposal:
    mode: LaunchMode | None
    profile_id: str | None
    reason_code: str
    reason: str
    working_directory: Path
    requested_port: int = 4174
    command_argv: tuple[str, ...] = ()
    requires_confirmation: bool = False

    def materialize_command(self, port: int | None = None) -> tuple[str, ...]:
        selected = self.requested_port if port is None else int(port)
        if not 1024 <= selected <= 65535:
            raise ValueError("Le port choisi doit être compris entre 1024 et 65535.")
        def materialize(argument: str) -> str:
            text = str(argument)
            if text == "{port}" or (text.startswith("-") and "{port}" in text):
                return text.replace("{port}", str(selected))
            return text

        return tuple(materialize(argument) for argument in self.command_argv)


@dataclass(frozen=True)
class ProjectAnalysis:
    project_path: Path
    framework: str
    state: ProjectState
    diagnostic: str
    serve_path: Path | None = None
    package_manager: str | None = None
    executable: str | None = None
    install_command: tuple[str, ...] | None = None
    build_command: tuple[str, ...] | None = None
    dependencies_present: bool = True
    output_stale: bool = False
    build_script_present: bool = False
    spa_fallback: bool = False
    force_build: bool = False
    display_project_path: Path | None = None
    launch_profiles: tuple[LaunchProfile, ...] = ()
    reason_code: str = ""
    evidence: tuple[str, ...] = ()
    issues: tuple[ProjectIssue, ...] = ()
    analysis_duration_ms: int = 0
    from_cache: bool = False
    analyzed_at: str = ""

    def to_target(self) -> ProjectTarget:
        if self.state != ProjectState.READY or self.serve_path is None:
            raise ValueError("Le projet n'est pas prêt à être servi.")
        return ProjectTarget(
            project_path=self.project_path,
            serve_path=self.serve_path,
            note=self.diagnostic,
            project_type=self.framework,
            spa_fallback=self.spa_fallback,
        )

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "projectPath": str(self.project_path),
            "framework": self.framework,
            "state": self.state.value,
            "diagnostic": self.diagnostic,
            "servePath": str(self.serve_path) if self.serve_path else None,
            "packageManager": self.package_manager,
            "dependenciesPresent": self.dependencies_present,
            "outputStale": self.output_stale,
            "buildRequired": self.state == ProjectState.BUILD_REQUIRED,
            "installCommand": list(self.install_command) if self.install_command else None,
            "buildCommand": list(self.build_command) if self.build_command else None,
            "launchProfiles": [
                profile.to_public_dict() for profile in self.launch_profiles
            ],
            "reasonCode": self.reason_code,
            "evidence": list(self.evidence),
            "issues": [
                issue.to_dict(include_command=False) for issue in self.issues
            ],
            "analysisDurationMs": self.analysis_duration_ms,
            "fromCache": self.from_cache,
            "analyzedAt": self.analyzed_at,
        }

    def to_cache_dict(self) -> dict[str, Any]:
        return {
            **self.to_public_dict(),
            "executable": self.executable,
            "buildScriptPresent": self.build_script_present,
            "spaFallback": self.spa_fallback,
            "forceBuild": self.force_build,
            "displayProjectPath": (
                str(self.display_project_path) if self.display_project_path else None
            ),
            "launchProfiles": [profile.to_dict() for profile in self.launch_profiles],
            "issues": [issue.to_dict() for issue in self.issues],
        }

    @classmethod
    def from_cache_dict(cls, data: dict[str, Any]) -> "ProjectAnalysis":
        raw_state = str(data.get("state") or ProjectState.ERROR.value)
        try:
            state = ProjectState(raw_state)
        except ValueError:
            state = ProjectState.ERROR
        raw_profiles = data.get("launchProfiles")
        raw_issues = data.get("issues")
        return cls(
            project_path=Path(str(data.get("projectPath") or "")),
            framework=str(data.get("framework") or "Projet web"),
            state=state,
            diagnostic=str(data.get("diagnostic") or ""),
            serve_path=(
                Path(str(data["servePath"])) if data.get("servePath") else None
            ),
            package_manager=str(data.get("packageManager") or "") or None,
            executable=str(data.get("executable") or "") or None,
            install_command=(
                tuple(str(item) for item in data["installCommand"])
                if isinstance(data.get("installCommand"), list)
                else None
            ),
            build_command=(
                tuple(str(item) for item in data["buildCommand"])
                if isinstance(data.get("buildCommand"), list)
                else None
            ),
            dependencies_present=bool(data.get("dependenciesPresent", True)),
            output_stale=bool(data.get("outputStale", False)),
            build_script_present=bool(data.get("buildScriptPresent", False)),
            spa_fallback=bool(data.get("spaFallback", False)),
            force_build=bool(data.get("forceBuild", False)),
            display_project_path=(
                Path(str(data["displayProjectPath"]))
                if data.get("displayProjectPath")
                else None
            ),
            launch_profiles=tuple(
                LaunchProfile.from_dict(item)
                for item in raw_profiles
                if isinstance(item, dict)
            )
            if isinstance(raw_profiles, list)
            else (),
            reason_code=str(data.get("reasonCode") or ""),
            evidence=tuple(
                str(item) for item in data.get("evidence", []) if item
            ),
            issues=tuple(
                ProjectIssue.from_dict(item)
                for item in raw_issues
                if isinstance(item, dict)
            )
            if isinstance(raw_issues, list)
            else (),
            analysis_duration_ms=int(data.get("analysisDurationMs") or 0),
            from_cache=bool(data.get("fromCache", False)),
            analyzed_at=str(data.get("analyzedAt") or ""),
        )


@dataclass(frozen=True)
class ImportCandidate:
    requested_path: Path
    canonical_path: Path | None
    status: ImportStatus
    analysis: ProjectAnalysis | None = None
    proposal: LaunchProposal | None = None
    issues: tuple[ProjectIssue, ...] = ()
    duplicate_of: Path | None = None
    suggested_children: tuple[Path, ...] = ()


@dataclass(frozen=True)
class BatchImportRejection:
    path: Path
    reason: str


@dataclass(frozen=True)
class BatchImportResult:
    added: tuple[Path, ...] = ()
    updated: tuple[Path, ...] = ()
    unchanged: tuple[Path, ...] = ()
    rejected: tuple[BatchImportRejection, ...] = ()


@dataclass(frozen=True)
class WorkspaceRecord:
    """A persistent, ordered group of projects."""

    id: str
    name: str
    project_paths: tuple[str, ...] = ()
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        if not str(self.id).strip():
            raise ValueError("L'espace doit avoir un identifiant.")
        if not " ".join(str(self.name).split()).strip():
            raise ValueError("L'espace doit avoir un nom.")
        object.__setattr__(self, "id", str(self.id).strip())
        object.__setattr__(self, "name", " ".join(str(self.name).split()).strip()[:80])
        object.__setattr__(
            self,
            "project_paths",
            tuple(str(path) for path in self.project_paths if str(path).strip()),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "projectPaths": list(self.project_paths),
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WorkspaceRecord":
        raw_paths = data.get("projectPaths", data.get("project_paths", []))
        if not isinstance(raw_paths, (list, tuple)):
            raw_paths = []
        created_at = str(data.get("createdAt") or data.get("created_at") or utc_now())
        return cls(
            id=str(data.get("id") or ""),
            name=str(data.get("name") or ""),
            project_paths=tuple(str(path) for path in raw_paths),
            created_at=created_at,
            updated_at=str(
                data.get("updatedAt") or data.get("updated_at") or created_at
            ),
        )


@dataclass(frozen=True)
class RecoveryIssue:
    """A user-facing health finding produced while reconciling local servers."""

    id: str
    code: str
    severity: str
    title: str
    message: str
    action: str = "dismiss"
    action_label: str = "Masquer"
    detected_at: str = field(default_factory=utc_now)
    server_id: str = ""
    project_name: str = ""
    project_path: str = ""
    port: int = 0
    resolved_automatically: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RecoveryIssue":
        return cls(
            id=str(data.get("id") or ""),
            code=str(data.get("code") or ""),
            severity=str(data.get("severity") or "info"),
            title=str(data.get("title") or "Diagnostic de récupération"),
            message=str(data.get("message") or ""),
            action=str(data.get("action") or "dismiss"),
            action_label=str(data.get("action_label") or data.get("actionLabel") or "Masquer"),
            detected_at=str(data.get("detected_at") or data.get("detectedAt") or utc_now()),
            server_id=str(data.get("server_id") or data.get("serverId") or ""),
            project_name=str(data.get("project_name") or data.get("projectName") or ""),
            project_path=str(data.get("project_path") or data.get("projectPath") or ""),
            port=int(data.get("port") or 0),
            resolved_automatically=bool(
                data.get("resolved_automatically")
                or data.get("resolvedAutomatically")
                or False
            ),
        )


@dataclass
class ServerRecord:
    id: str
    project_name: str
    project_path: str
    serve_path: str
    port: int
    url: str
    pid: int
    started_at: str
    log_path: str
    token: str
    status: str = "running"
    note: str = ""
    server_type: str = "python-http-server"
    project_type: str = "Site statique"
    spa_fallback: bool = False
    launch_mode: str = LaunchMode.STATIC.value
    command_argv: tuple[str, ...] = ()
    working_directory: str = ""
    requested_port: int = 0
    profile_id: str = ""
    script_name: str = ""
    custom_command: bool = False
    package_manager: str = ""
    profile_label: str = ""
    alias_slug: str = ""
    loopback_url: str = ""
    lan_address: str = ""
    process_start_marker: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_public_dict(self, *, http_available: bool | None = None) -> dict[str, Any]:
        technical_url = self.loopback_url or self.url
        data: dict[str, Any] = {
            "serverId": self.id,
            "projectName": self.project_name,
            "projectPath": self.project_path,
            "servePath": self.serve_path,
            "url": technical_url,
            "browserUrl": self.url,
            "port": self.port,
            "startedAt": self.started_at,
            "status": self.status,
            "serverType": self.server_type,
            "projectType": self.project_type,
            "launchMode": self.launch_mode,
            "workingDirectory": self.working_directory or self.serve_path,
            "requestedPort": self.requested_port or self.port,
            "profileId": self.profile_id or None,
            "profileLabel": self.profile_label or None,
            "packageManager": self.package_manager or None,
            "aliasSlug": self.alias_slug or None,
            "loopbackUrl": technical_url or None,
            "lanAddress": self.lan_address or None,
        }
        if http_available is not None:
            data["httpAvailable"] = bool(http_available)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ServerRecord":
        project_path = str(data.get("project_path") or data.get("projectPath") or "")
        raw_command = data.get("command_argv") or data.get("commandArgv") or []
        if not isinstance(raw_command, (list, tuple)):
            raise ValueError("La commande active enregistrée n'est pas une liste d'arguments.")
        return cls(
            id=str(data.get("id") or data.get("serverId") or ""),
            project_name=str(
                data.get("project_name")
                or data.get("projectName")
                or Path(project_path).name
                or "Projet local"
            ),
            project_path=project_path,
            serve_path=str(data.get("serve_path") or data.get("servePath") or project_path),
            port=int(data.get("port") or data.get("lastPort") or 0),
            url=str(data.get("url") or data.get("lastUrl") or ""),
            pid=int(data.get("pid") or 0),
            started_at=str(
                data.get("started_at")
                or data.get("startedAt")
                or data.get("lastStartedAt")
                or utc_now()
            ),
            log_path=str(data.get("log_path") or data.get("logPath") or ""),
            token=str(data.get("token") or ""),
            status=str(data.get("status") or "running"),
            note=str(data.get("note") or ""),
            server_type=str(
                data.get("server_type") or data.get("serverType") or "python-http-server"
            ),
            project_type=str(
                data.get("project_type") or data.get("projectType") or "Site statique"
            ),
            spa_fallback=bool(data.get("spa_fallback") or data.get("spaFallback") or False),
            launch_mode=str(
                data.get("launch_mode") or data.get("launchMode") or LaunchMode.STATIC.value
            ),
            command_argv=tuple(
                str(argument) for argument in raw_command
            ),
            working_directory=str(
                data.get("working_directory") or data.get("workingDirectory") or ""
            ),
            requested_port=int(
                data.get("requested_port") or data.get("requestedPort") or data.get("port") or 0
            ),
            profile_id=str(data.get("profile_id") or data.get("profileId") or ""),
            script_name=str(data.get("script_name") or data.get("scriptName") or ""),
            custom_command=bool(
                data.get("custom_command") or data.get("customCommand") or False
            ),
            package_manager=str(
                data.get("package_manager") or data.get("packageManager") or ""
            ),
            profile_label=str(data.get("profile_label") or data.get("profileLabel") or ""),
            alias_slug=str(data.get("alias_slug") or data.get("aliasSlug") or ""),
            loopback_url=str(
                data.get("loopback_url") or data.get("loopbackUrl") or ""
            ),
            lan_address=str(data.get("lan_address") or data.get("lanAddress") or ""),
            process_start_marker=str(
                data.get("process_start_marker") or data.get("processStartMarker") or ""
            ),
        )

    def launch_profile(self) -> LaunchProfile | None:
        if self.launch_mode == LaunchMode.STATIC.value or not self.command_argv:
            return None
        try:
            mode = LaunchMode(self.launch_mode)
        except ValueError:
            mode = LaunchMode.CUSTOM
        return LaunchProfile(
            id=self.profile_id or f"{mode.value}-profile",
            mode=mode,
            label=self.profile_label or {
                LaunchMode.DEVELOPMENT: "Serveur de développement",
                LaunchMode.START: "Démarrage du projet",
                LaunchMode.PREVIEW: "Aperçu du framework",
                LaunchMode.CUSTOM: "Commande personnalisée",
            }.get(mode, "Serveur de développement"),
            project_path=Path(self.project_path),
            working_directory=Path(self.working_directory or self.project_path),
            command=self.command_argv,
            requested_port=self.requested_port or self.port,
            package_manager=self.package_manager or None,
            script_name=self.script_name or None,
            project_type=self.project_type,
            custom=self.custom_command,
        )
