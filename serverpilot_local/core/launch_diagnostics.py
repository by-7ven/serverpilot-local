"""Actionable path checks shared by project analysis and the Codex API."""

from dataclasses import dataclass
from pathlib import Path
import stat


@dataclass(frozen=True)
class PathDiagnostic:
    code: str
    message: str
    action: str
    action_label: str


def diagnose_project_path(path: str | Path) -> PathDiagnostic | None:
    project = Path(path).expanduser().absolute()
    try:
        metadata = project.stat()
        if not stat.S_ISDIR(metadata.st_mode):
            return PathDiagnostic("PROJECT_INVALID", "Le projet choisi est un fichier. Sélectionnez son dossier.", "locate_project", "Choisir un dossier")
        # Opening the directory also detects macOS privacy restrictions on existing folders.
        next(project.iterdir(), None)
        return None
    except PermissionError:
        return PathDiagnostic("PROJECT_ACCESS_DENIED", "L'accès au dossier du projet est refusé. Sélectionnez à nouveau le dossier dans ServerPilot et vérifiez les autorisations de l'application.", "locate_project", "Choisir à nouveau le dossier")
    except FileNotFoundError:
        parts = project.parts
        if len(parts) >= 3 and parts[1] == "Volumes":
            try:
                Path(*parts[:3]).stat()
            except FileNotFoundError:
                return PathDiagnostic("VOLUME_UNAVAILABLE", f"Le disque « {parts[2]} » est débranché ou n'est pas monté. Rebranchez-le puis relancez l'analyse.", "reconnect_volume", "Rebrancher le disque puis réessayer")
            except OSError:
                pass
        return PathDiagnostic("PROJECT_NOT_FOUND", f"Dossier introuvable : {project}. Il a peut-être été déplacé. Retrouvez-le pour conserver ce projet dans la bibliothèque.", "locate_project", "Retrouver le dossier")
    except OSError:
        return PathDiagnostic("PROJECT_UNREADABLE", "Le dossier du projet ne peut pas être lu. Vérifiez le disque puis réessayez.", "retry_analysis", "Réessayer l'analyse")
