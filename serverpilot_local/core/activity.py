"""Bounded, privacy-conscious activity storage for ServerPilot Local."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile
import threading
from typing import Any
from urllib.parse import urlsplit, urlunsplit


MAX_ACTIVITY_EVENTS = 200
MAX_ACTIVITY_FILE_BYTES = 1024 * 1024
MAX_PROJECT_LENGTH = 120
MAX_SUMMARY_LENGTH = 280
VALID_RESULTS = {"success", "failure", "cancelled", "info"}

_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b("
    r"api[_-]?key|authorization|auth|access[_-]?token|refresh[_-]?token|"
    r"client[_-]?secret|session[_-]?token|id[_-]?token|private[_-]?key|"
    r"password|passwd|secret|token"
    r")\b(\s*[:=]\s*)("
    r"bearer\s+[A-Za-z0-9._~+/=-]+|\"[^\"]*\"|'[^']*'|[^\s,;]+"
    r")"
)
_SECRET_PLAIN = re.compile(
    r"(?i)\b("
    r"api[_-]?key|authorization|auth|access[_-]?token|refresh[_-]?token|"
    r"client[_-]?secret|session[_-]?token|id[_-]?token|private[_-]?key|"
    r"password|passwd|secret|token"
    r")\b(\s+)([^\s,;]+)"
)
_BEARER_TOKEN = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")
_PID_VALUE = re.compile(r"(?i)\bpid\b(\s*[:=#]?\s*)\d+")
_URL_WITH_CREDENTIALS = re.compile(r"\bhttps?://[^\s<>'\"]+")
_PRIVATE_KEY_TAIL = re.compile(r"(?i)\bprivate[_-]?key\b.*")


class ActivityJournal:
    """Persist short user-facing events without technical or secret details."""

    def __init__(
        self,
        path: str | Path,
        *,
        max_events: int = MAX_ACTIVITY_EVENTS,
    ):
        selected = Path(path).expanduser()
        self.path = (
            selected / "activity.json"
            if selected.suffix.casefold() != ".json"
            else selected
        )
        self.max_events = max(1, min(int(max_events), 1000))
        self._lock = threading.RLock()

    @property
    def events(self) -> list[dict[str, str]]:
        return self.recent()

    def recent(self, limit: int | None = None) -> list[dict[str, str]]:
        """Return newest events first, ignoring invalid or oversized storage."""
        with self._lock:
            events = self._read()
        if limit is None:
            return events
        return events[: max(0, int(limit))]

    def record(
        self,
        event_type: str,
        project: str | Path = "",
        summary: str = "",
        result: str = "info",
        *,
        occurred_at: str | None = None,
    ) -> dict[str, str]:
        event = self._normalise_event(
            {
                "type": event_type,
                "project": project,
                "summary": summary,
                "timestamp": occurred_at or datetime.now(timezone.utc).isoformat(),
                "result": result,
            }
        )
        if event is None:
            raise ValueError("Le type d'activité est obligatoire.")
        with self._lock:
            events = [event, *self._read()][: self.max_events]
            self._atomic_write(events)
        return dict(event)

    def append(
        self,
        event_type: str,
        project: str | Path = "",
        summary: str = "",
        result: str = "info",
        *,
        occurred_at: str | None = None,
    ) -> dict[str, str]:
        """Compatibility alias for callers that treat the journal as a list."""
        return self.record(
            event_type,
            project,
            summary,
            result,
            occurred_at=occurred_at,
        )

    def _read(self) -> list[dict[str, str]]:
        if not self.path.is_file() or self.path.is_symlink():
            return []
        try:
            if self.path.stat().st_size > MAX_ACTIVITY_FILE_BYTES:
                return []
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(payload, list):
            return []
        events: list[dict[str, str]] = []
        for item in payload:
            event = self._normalise_event(item)
            if event is not None:
                events.append(event)
            if len(events) >= self.max_events:
                break
        events.sort(key=lambda item: item["timestamp"], reverse=True)
        return events

    def _atomic_write(self, events: list[dict[str, str]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(events, ensure_ascii=False, indent=2) + "\n"
        descriptor, temporary_name = tempfile.mkstemp(
            dir=self.path.parent,
            prefix=f".{self.path.name}.",
            suffix=".tmp",
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
            try:
                directory_fd = os.open(self.path.parent, os.O_RDONLY)
            except OSError:
                return
            try:
                try:
                    os.fsync(directory_fd)
                except OSError:
                    pass
            finally:
                os.close(directory_fd)
        except BaseException:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
            raise

    @classmethod
    def _normalise_event(cls, value: Any) -> dict[str, str] | None:
        if not isinstance(value, dict):
            return None
        event_type = re.sub(
            r"[^a-z0-9_-]+",
            "_",
            cls._redact(
                value.get("type") or value.get("eventType") or ""
            ).strip().casefold(),
        ).strip("_")[:48]
        if not event_type:
            return None
        timestamp = cls._normalise_timestamp(
            value.get("timestamp") or value.get("occurredAt")
        )
        project = cls._project_label(value.get("project") or value.get("projectName"))
        summary = cls._redact(value.get("summary") or "")[:MAX_SUMMARY_LENGTH]
        result = str(value.get("result") or "info").strip().casefold()
        if result not in VALID_RESULTS:
            result = "info"
        return {
            "type": event_type,
            "project": project,
            "summary": summary,
            "timestamp": timestamp,
            "result": result,
        }

    @classmethod
    def _project_label(cls, value: Any) -> str:
        raw = " ".join(str(value or "").split())
        if "/" in raw or "\\" in raw:
            raw = raw.replace("\\", "/").rsplit("/", 1)[-1]
        return cls._redact(raw)[:MAX_PROJECT_LENGTH]

    @staticmethod
    def _normalise_timestamp(value: Any) -> str:
        raw = str(value or "").strip()
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return datetime.now(timezone.utc).isoformat()
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat()

    @classmethod
    def _redact(cls, value: Any) -> str:
        text = " ".join(str(value or "").split())
        text = _PRIVATE_KEY_TAIL.sub("private_key [expurgé]", text)
        text = _SECRET_ASSIGNMENT.sub(lambda match: f"{match.group(1)}=[expurgé]", text)
        text = _SECRET_PLAIN.sub(lambda match: f"{match.group(1)} [expurgé]", text)
        text = _BEARER_TOKEN.sub("Bearer [expurgé]", text)
        text = _PID_VALUE.sub("PID [expurgé]", text)
        return _URL_WITH_CREDENTIALS.sub(cls._redact_url, text)

    @staticmethod
    def _redact_url(match: re.Match[str]) -> str:
        raw = match.group(0)
        try:
            parts = urlsplit(raw)
            if parts.username is None and parts.password is None:
                return raw
            host = parts.hostname or ""
            if parts.port is not None:
                host = f"{host}:{parts.port}"
        except ValueError:
            return "[adresse expurgée]"
        return urlunsplit((parts.scheme, host, parts.path, parts.query, parts.fragment))


ActivityLog = ActivityJournal
