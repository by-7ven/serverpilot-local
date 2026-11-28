"""Small, dependency-free update manifest client."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
from typing import Any
from urllib.parse import urlparse
from urllib.request import Request, urlopen


MAX_MANIFEST_BYTES = 128 * 1024
VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")


@dataclass(frozen=True)
class UpdateResult:
    status: str
    current_version: str
    latest_version: str = ""
    download_url: str = ""
    notes: str = ""
    message: str = ""


def parse_version(version: str) -> tuple[int, int, int]:
    clean = str(version).split("+", 1)[0].split("-", 1)[0]
    if not VERSION_PATTERN.match(str(version)):
        raise ValueError("Version invalide")
    major, minor, patch = clean.split(".")
    return int(major), int(minor), int(patch)


def parse_manifest(payload: Any, current_version: str) -> UpdateResult:
    if not isinstance(payload, dict):
        raise ValueError("Le manifeste de mise à jour est invalide.")
    latest = str(payload.get("version", "")).strip()
    download_url = str(payload.get("url", "")).strip()
    notes = str(payload.get("notes", "")).strip()
    parse_version(current_version)
    parse_version(latest)
    parsed_url = urlparse(download_url)
    if parsed_url.scheme != "https" or not parsed_url.netloc:
        raise ValueError("Le lien de téléchargement doit utiliser HTTPS.")
    available = parse_version(latest) > parse_version(current_version)
    return UpdateResult(
        status="available" if available else "current",
        current_version=current_version,
        latest_version=latest,
        download_url=download_url,
        notes=notes,
        message=(
            f"ServerPilot Local {latest} est disponible."
            if available
            else "Vous utilisez la version la plus récente."
        ),
    )


def check_for_update(current_version: str, manifest_url: str = "") -> UpdateResult:
    url = manifest_url.strip() or os.environ.get(
        "SERVERPILOT_UPDATE_MANIFEST_URL", ""
    ).strip()
    if not url:
        return UpdateResult(
            status="unconfigured",
            current_version=current_version,
            message=(
                "Le canal de mise à jour n'est pas encore configuré. "
                "La version installée reste utilisable."
            ),
        )
    parsed_url = urlparse(url)
    if parsed_url.scheme != "https" or not parsed_url.netloc:
        return UpdateResult(
            status="error",
            current_version=current_version,
            message="L'adresse de mise à jour configurée n'est pas sécurisée.",
        )
    try:
        request = Request(url, headers={"User-Agent": f"ServerPilotLocal/{current_version}"})
        with urlopen(request, timeout=5) as response:
            content_length = int(response.headers.get("Content-Length", "0") or 0)
            if content_length > MAX_MANIFEST_BYTES:
                raise ValueError("Le manifeste de mise à jour est trop volumineux.")
            raw = response.read(MAX_MANIFEST_BYTES + 1)
        if len(raw) > MAX_MANIFEST_BYTES:
            raise ValueError("Le manifeste de mise à jour est trop volumineux.")
        return parse_manifest(json.loads(raw.decode("utf-8")), current_version)
    except Exception as exc:
        return UpdateResult(
            status="error",
            current_version=current_version,
            message=f"Impossible de vérifier les mises à jour : {exc}",
        )
