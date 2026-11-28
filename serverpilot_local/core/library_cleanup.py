"""Repérer les projets de la bibliothèque qui n'ont plus lieu d'être affichés.

Rien n'est supprimé ici : on classe seulement les entrées. L'interface les
masque par défaut et propose de les retirer de la liste (jamais du disque).
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Iterable

MISSING = "missing"
TEMPORARY = "temporary"
HIDDEN_COPY = "hidden_copy"

REASON_LABELS = {
    MISSING: ("introuvable", "introuvables"),
    TEMPORARY: ("copie temporaire", "copies temporaires"),
    HIDDEN_COPY: ("copie dans un dossier caché", "copies dans des dossiers cachés"),
}

TEMPORARY_ROOTS = (
    Path("/tmp"),
    Path("/private/tmp"),
)


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _volume_unplugged(path: Path) -> bool:
    parts = path.parts
    if len(parts) >= 3 and parts[0] == "/" and parts[1] == "Volumes":
        return not Path("/", "Volumes", parts[2]).is_dir()
    return False


def stale_reason(project_path: str | Path) -> str | None:
    """Return why a library entry is dead weight, or None if it should stay."""
    raw = str(project_path or "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    if any(_is_within(path, root) for root in TEMPORARY_ROOTS):
        return TEMPORARY
    # Un dossier caché (.cache, .claude…) contient des copies de travail,
    # pas le projet lui-même.
    if any(part.startswith(".") and part not in {".", ".."} for part in path.parts[1:]):
        return HIDDEN_COPY
    if _volume_unplugged(path):
        # Disque externe débranché : le projet existe sûrement encore.
        return None
    if not path.is_dir():
        return MISSING
    return None


def describe(reasons: Iterable[str]) -> str:
    """French summary such as « 10 introuvables, 9 copies temporaires »."""
    counts = Counter(reasons)
    parts = []
    for key in (MISSING, TEMPORARY, HIDDEN_COPY):
        count = counts.get(key, 0)
        if count:
            singular, plural = REASON_LABELS[key]
            parts.append(f"{count} {singular if count == 1 else plural}")
    return ", ".join(parts)
