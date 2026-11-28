"""Aperçus des sites : une capture de la page d'accueil prise par un navigateur sans fenêtre.

La capture est faite uniquement sur une adresse locale (127.0.0.1 / localhost),
avec un profil de navigateur temporaire et jetable : rien n'est lu ni écrit
dans le profil de l'utilisateur. L'image est réduite puis enregistrée de façon
atomique dans le dossier de données de ServerPilot.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

PREVIEW_DIRECTORY = "previews"
PREVIEW_WIDTH = 640
CAPTURE_SIZE = (1280, 800)
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

BROWSER_CANDIDATES = (
    "Google Chrome.app/Contents/MacOS/Google Chrome",
    "Chromium.app/Contents/MacOS/Chromium",
    "Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "Brave Browser.app/Contents/MacOS/Brave Browser",
)


class PreviewError(RuntimeError):
    pass


def find_browser() -> str | None:
    """Return a Chromium-based browser able to take headless screenshots."""
    for root in (Path("/Applications"), Path.home() / "Applications"):
        for relative in BROWSER_CANDIDATES:
            candidate = root / relative
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    return None


def preview_path(data_dir: str | Path, project_path: str | Path) -> Path:
    canonical = str(Path(project_path).expanduser().resolve())
    digest = hashlib.sha1(canonical.encode("utf-8", "surrogateescape")).hexdigest()[:20]
    return Path(data_dir) / PREVIEW_DIRECTORY / f"{digest}.png"


def existing_preview(data_dir: str | Path, project_path: str | Path) -> str | None:
    path = preview_path(data_dir, project_path)
    try:
        if path.is_file() and path.stat().st_size > 0:
            return str(path)
    except OSError:
        return None
    return None


def _require_local_url(url: str) -> str:
    parts = urlsplit(str(url))
    if parts.scheme not in {"http", "https"} or (parts.hostname or "") not in LOCAL_HOSTS:
        raise PreviewError("Seules les adresses locales peuvent être capturées.")
    return parts.geturl()


def capture_preview(
    url: str,
    destination: str | Path,
    *,
    browser: str | None = None,
    timeout: float = 25.0,
) -> Path:
    """Capture ``url`` into ``destination`` (PNG, 640 px de large)."""
    target = _require_local_url(url)
    executable = browser or find_browser()
    if not executable:
        raise PreviewError("Aucun navigateur Chrome, Chromium, Edge ou Brave n'est installé.")
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    width, height = CAPTURE_SIZE
    with tempfile.TemporaryDirectory(prefix="serverpilot-preview-", ignore_cleanup_errors=True) as workspace:
        raw = Path(workspace) / "capture.png"
        command = [
            executable,
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--mute-audio",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-background-networking",
            f"--user-data-dir={Path(workspace) / 'profile'}",
            f"--window-size={width},{height}",
            "--virtual-time-budget=4000",
            f"--screenshot={raw}",
            target,
        ]
        try:
            subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PreviewError(f"La capture n'a pas abouti : {exc}") from exc
        if not raw.is_file() or raw.stat().st_size == 0:
            raise PreviewError("Le navigateur n'a produit aucune image.")
        reduced = Path(workspace) / "reduced.png"
        sips = shutil.which("sips") or "/usr/bin/sips"
        try:
            subprocess.run(
                [sips, "-Z", str(PREVIEW_WIDTH), str(raw), "--out", str(reduced)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
        source = reduced if reduced.is_file() and reduced.stat().st_size > 0 else raw
        partial = destination.with_suffix(".partial.png")
        shutil.copyfile(source, partial)
        os.replace(partial, destination)
    return destination


def preview_is_stale(preview: str | Path, started_at_epoch: float) -> bool:
    """True when the preview predates the server start (or does not exist)."""
    try:
        return Path(preview).stat().st_mtime < started_at_epoch
    except OSError:
        return True
