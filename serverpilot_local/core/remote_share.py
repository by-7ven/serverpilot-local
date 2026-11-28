"""Protected, temporary Internet sharing for one local ServerPilot server.

This module deliberately has no Qt dependency. Starting a Quick Tunnel can block
for a few seconds and should therefore be called from a Qt worker thread.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from email.utils import formatdate
from hashlib import scrypt, sha256
from http import HTTPStatus
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import ipaddress
import math
import os
from pathlib import Path
from queue import Empty, Full, Queue
import re
import secrets
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any, BinaryIO
from urllib.parse import parse_qs, urlsplit


ACCESS_PATH = "/_serverpilot/access"
SESSION_COOKIE = "__Host-serverpilot_session"
MAX_REQUEST_BODY = 32 * 1024 * 1024
MAX_LOGIN_BODY = 8 * 1024
MAX_SHARE_DURATION = 7 * 24 * 60 * 60
ACTIVE_SESSION_WINDOW = 60
MAX_TRACKED_SESSIONS = 100
QUICK_TUNNEL_PATTERN = re.compile(
    r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.trycloudflare\.com\b",
    re.IGNORECASE,
)
HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


class RemoteShareError(RuntimeError):
    """Base error suitable for display by the desktop application."""


class TunnelUnavailableError(RemoteShareError):
    """Raised when the cloudflared executable cannot be found."""


class TunnelStartError(RemoteShareError):
    """Raised when cloudflared exits or fails to publish an URL."""


@dataclass(frozen=True)
class RemoteShareSessionSnapshot:
    """Anonymous, coarse activity for one browser session."""

    session_id: str
    active: bool
    first_seen: str
    last_seen: str
    request_count: int
    device: str
    browser: str
    operating_system: str
    country: str | None = None


@dataclass(frozen=True)
class RemoteShareSnapshot:
    """Non-secret state that may safely be displayed or serialized."""

    server_id: str
    target_port: int
    public_url: str
    local_portal_url: str
    expires_at: str | None
    visitor_count: int
    last_connection: str | None
    requires_access_code: bool = True
    status: str = "active"
    active_session_count: int = 0
    request_count: int = 0
    sessions: tuple[RemoteShareSessionSnapshot, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, repr=False)
class RemoteShareCredentials:
    """One-time UI result containing the newly generated access code."""

    share: RemoteShareSnapshot
    access_code: str

    def __repr__(self) -> str:
        return (
            "RemoteShareCredentials("
            f"share={self.share!r}, access_code=<redacted>)"
        )


@dataclass(frozen=True)
class _PortalSnapshot:
    local_url: str
    expires_at: str | None
    visitor_count: int
    last_connection: str | None
    requires_access_code: bool
    active_session_count: int
    request_count: int
    sessions: tuple[RemoteShareSessionSnapshot, ...]


@dataclass
class _SessionActivity:
    anonymous_id: str
    first_seen: float
    last_seen: float
    last_seen_monotonic: float
    request_count: int
    device: str
    browser: str
    operating_system: str
    country: str | None
    generation: int
    expires_at: float | None = None


@dataclass
class _AuthenticatedSession:
    created_at: float
    expires_at: float
    generation: int
    activity_id: str


def generate_access_code(length: int = 8) -> str:
    """Return an unambiguous code with enough entropy for temporary sharing."""

    alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
    selected_length = int(length)
    if not 6 <= selected_length <= 16:
        raise ValueError("Le code doit contenir entre 6 et 16 caractères.")
    return "".join(secrets.choice(alphabet) for _ in range(selected_length))


def _hash_access_code(code: str, salt: bytes) -> bytes:
    return scrypt(
        code.encode("utf-8"),
        salt=salt,
        n=2**14,
        r=8,
        p=1,
        dklen=32,
    )


def _utc_iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def _valid_port(value: Any) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise RemoteShareError("Le port du site est invalide.") from exc
    if not 1 <= port <= 65535:
        raise RemoteShareError("Le port du site doit être compris entre 1 et 65535.")
    return port


class _PortalServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, portal: "AccessPortal") -> None:
        self.portal = portal
        super().__init__(("127.0.0.1", 0), _PortalHandler)


class AccessPortal:
    """Loopback-only authentication portal and targeted reverse proxy."""

    def __init__(
        self,
        target_port: int,
        *,
        expires_at: float | None = None,
        rate_limit_attempts: int = 5,
        rate_limit_window: float = 10 * 60,
        global_rate_limit_attempts: int = 40,
        global_rate_limit_window: float = 60,
        session_lifetime: float = 12 * 60 * 60,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self.target_port = _valid_port(target_port)
        self.expires_at = float(expires_at) if expires_at is not None else None
        self.rate_limit_attempts = max(1, int(rate_limit_attempts))
        self.rate_limit_window = max(1.0, float(rate_limit_window))
        self.global_rate_limit_attempts = max(1, int(global_rate_limit_attempts))
        self.global_rate_limit_window = max(1.0, float(global_rate_limit_window))
        self.session_lifetime = max(1.0, float(session_lifetime))
        self._clock = clock
        self._monotonic = monotonic
        self._on_change = on_change
        self._lock = threading.RLock()
        self._server: _PortalServer | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._code_salt = b""
        self._code_hash = b""
        self._code_generation = 0
        self._sessions: dict[bytes, _AuthenticatedSession] = {}
        self._protected_activities: dict[str, _SessionActivity] = {}
        self._attempts: dict[str, deque[float]] = {}
        self._global_attempts: deque[float] = deque()
        self._active_connections: set[socket.socket] = set()
        self._public_visitors: dict[str, _SessionActivity] = {}
        self._visitor_key = secrets.token_bytes(32)
        self._next_visitor_id = 1
        self._visitor_count = 0
        self._request_count = 0
        self._last_connection: float | None = None

    @property
    def local_url(self) -> str:
        with self._lock:
            if self._server is None:
                return ""
            port = int(self._server.server_address[1])
        return f"http://127.0.0.1:{port}"

    @property
    def is_expired(self) -> bool:
        return self.expires_at is not None and self._clock() >= self.expires_at

    @property
    def requires_access_code(self) -> bool:
        with self._lock:
            return bool(self._code_salt and self._code_hash)

    def start(self, access_code: str | None = None) -> _PortalSnapshot:
        with self._lock:
            if self._server is not None:
                raise RemoteShareError("Le portail de partage est déjà actif.")
            if access_code:
                self._replace_code_locked(access_code)
            else:
                self._disable_code_locked()
            self._stop_event.clear()
            try:
                server = _PortalServer(self)
            except OSError as exc:
                self._code_salt = b""
                self._code_hash = b""
                raise RemoteShareError(
                    "Le portail de partage local n'a pas pu démarrer."
                ) from exc
            thread = threading.Thread(
                target=server.serve_forever,
                kwargs={"poll_interval": 0.15},
                name=f"serverpilot-share-portal-{server.server_address[1]}",
                daemon=True,
            )
            self._server = server
            self._thread = thread
            try:
                thread.start()
            except BaseException:
                self._server = None
                self._thread = None
                server.server_close()
                self._code_salt = b""
                self._code_hash = b""
                raise
        return self.snapshot()

    def stop(self) -> None:
        with self._lock:
            server = self._server
            thread = self._thread
            self._server = None
            self._thread = None
            self._stop_event.set()
            self._sessions.clear()
            self._protected_activities.clear()
            self._attempts.clear()
            self._global_attempts.clear()
            self._public_visitors.clear()
            self._code_salt = b""
            self._code_hash = b""
            active_connections = tuple(self._active_connections)
            self._active_connections.clear()
        _close_sockets(active_connections)
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def rotate_code(self, access_code: str | None = None) -> str:
        """Replace the code and immediately invalidate every browser session."""

        selected = access_code or generate_access_code()
        with self._lock:
            if self._server is None:
                raise RemoteShareError("Le portail de partage n'est pas actif.")
            self._replace_code_locked(selected)
            active_connections = tuple(self._active_connections)
            self._active_connections.clear()
        _close_sockets(active_connections)
        self._notify_change()
        return selected

    def set_duration(self, duration_seconds: float | None) -> _PortalSnapshot:
        """Change the deadline without replacing the public URL or access code."""

        duration = _validated_share_duration(duration_seconds)
        with self._lock:
            if self._server is None:
                raise RemoteShareError("Le portail de partage n'est pas actif.")
            now = self._clock()
            self.expires_at = now + duration if duration is not None else None
            for session in self._sessions.values():
                session.expires_at = min(
                    session.created_at + self.session_lifetime,
                    self.expires_at
                    if self.expires_at is not None
                    else session.created_at + self.session_lifetime,
                )
        self._notify_change()
        return self.snapshot()

    def extend_duration(self, additional_seconds: float) -> _PortalSnapshot:
        """Add time to the current deadline while preserving the tunnel."""

        additional = _validated_share_duration(additional_seconds)
        if additional is None:
            raise RemoteShareError("La prolongation du partage est invalide.")
        with self._lock:
            if self._server is None:
                raise RemoteShareError("Le portail de partage n'est pas actif.")
            if self.expires_at is None:
                raise RemoteShareError(
                    "Ce partage est sans limite et n'a pas d'échéance à prolonger."
                )
            now = self._clock()
            if now >= self.expires_at:
                raise RemoteShareError("Ce partage a déjà expiré.")
            new_expiration = self.expires_at + additional
            if new_expiration - now > MAX_SHARE_DURATION:
                raise RemoteShareError(
                    "La prolongation dépasserait la limite de sept jours."
                )
            self.expires_at = new_expiration
            for session in self._sessions.values():
                session.expires_at = min(
                    session.created_at + self.session_lifetime,
                    new_expiration,
                )
        self._notify_change()
        return self.snapshot()

    def snapshot(self) -> _PortalSnapshot:
        with self._lock:
            now = self._clock()
            monotonic_now = self._monotonic()
            last_connection = self._last_connection
            activities = sorted(
                (
                    *self._protected_activities.values(),
                    *self._public_visitors.values(),
                ),
                key=lambda activity: activity.last_seen,
                reverse=True,
            )
            sessions = tuple(
                RemoteShareSessionSnapshot(
                    session_id=activity.anonymous_id,
                    active=(
                        monotonic_now - activity.last_seen_monotonic
                        < ACTIVE_SESSION_WINDOW
                    ),
                    first_seen=_utc_iso(activity.first_seen),
                    last_seen=_utc_iso(activity.last_seen),
                    request_count=activity.request_count,
                    device=activity.device,
                    browser=activity.browser,
                    operating_system=activity.operating_system,
                    country=activity.country,
                )
                for activity in activities
            )
            return _PortalSnapshot(
                local_url=self.local_url,
                expires_at=(
                    _utc_iso(self.expires_at)
                    if self.expires_at is not None
                    else None
                ),
                visitor_count=self._visitor_count,
                last_connection=(
                    _utc_iso(last_connection)
                    if last_connection is not None
                    else None
                ),
                requires_access_code=bool(self._code_salt and self._code_hash),
                active_session_count=sum(session.active for session in sessions),
                request_count=self._request_count,
                sessions=sessions,
            )

    def _reset_activity_locked(self) -> None:
        self._sessions.clear()
        self._protected_activities.clear()
        self._public_visitors.clear()
        self._visitor_key = secrets.token_bytes(32)
        self._next_visitor_id = 1
        self._visitor_count = 0
        self._request_count = 0
        self._last_connection = None

    def _disable_code_locked(self) -> None:
        self._code_generation += 1
        self._code_salt = b""
        self._code_hash = b""
        self._reset_activity_locked()
        self._attempts.clear()
        self._global_attempts.clear()

    def _replace_code_locked(self, access_code: str) -> None:
        salt = secrets.token_bytes(16)
        code_hash = _hash_access_code(access_code, salt)
        self._code_generation += 1
        self._code_salt = salt
        self._code_hash = code_hash
        self._reset_activity_locked()
        self._attempts.clear()
        self._global_attempts.clear()

    def _verify_code(self, candidate: str) -> int | None:
        with self._lock:
            salt = self._code_salt
            expected = self._code_hash
            generation = self._code_generation
        if not salt or not expected or not candidate:
            return None
        actual = _hash_access_code(candidate, salt)
        with self._lock:
            if generation != self._code_generation:
                return None
            if not hmac.compare_digest(actual, self._code_hash):
                return None
        return generation

    def _public_generation(
        self,
    ) -> int | None:
        with self._lock:
            if (
                self._stop_event.is_set()
                or self.is_expired
                or self._code_salt
                or self._code_hash
            ):
                return None
            return self._code_generation

    def _record_public_request(
        self,
        client_key: str,
        handler: BaseHTTPRequestHandler | None = None,
    ) -> str | None:
        profile = _coarse_visitor_profile(handler)
        raw_agent = str(handler.headers.get("User-Agent") or "") if handler else ""
        with self._lock:
            if (
                self._stop_event.is_set()
                or self.is_expired
                or self._code_salt
                or self._code_hash
            ):
                return None
            fingerprint = hmac.new(
                self._visitor_key,
                f"{client_key}\0{raw_agent}".encode("utf-8", "replace"),
                sha256,
            ).hexdigest()
            now = self._clock()
            monotonic_now = self._monotonic()
            activity = self._public_visitors.get(fingerprint)
            if activity is None:
                self._make_room_for_activity_locked()
                activity = self._new_activity_locked(
                    now,
                    monotonic_now,
                    generation=self._code_generation,
                    profile=profile,
                )
                self._public_visitors[fingerprint] = activity
                self._visitor_count += 1
            activity.last_seen = now
            activity.last_seen_monotonic = monotonic_now
            activity.request_count += 1
            self._request_count += 1
            self._last_connection = now
            return activity.anonymous_id

    def _client_key(self, handler: BaseHTTPRequestHandler) -> str:
        forwarded = str(handler.headers.get("CF-Connecting-IP") or "").strip()
        if forwarded:
            try:
                return str(ipaddress.ip_address(forwarded))
            except ValueError:
                pass
        return str(handler.client_address[0])

    def _is_rate_limited(self, client_key: str) -> bool:
        now = self._monotonic()
        with self._lock:
            attempts = self._attempts.setdefault(client_key, deque())
            while attempts and now - attempts[0] >= self.rate_limit_window:
                attempts.popleft()
            while (
                self._global_attempts
                and now - self._global_attempts[0] >= self.global_rate_limit_window
            ):
                self._global_attempts.popleft()
            return (
                len(attempts) >= self.rate_limit_attempts
                or len(self._global_attempts) >= self.global_rate_limit_attempts
            )

    def _record_failed_attempt(self, client_key: str) -> None:
        now = self._monotonic()
        with self._lock:
            attempts = self._attempts.setdefault(client_key, deque())
            while attempts and now - attempts[0] >= self.rate_limit_window:
                attempts.popleft()
            attempts.append(now)
            self._global_attempts.append(now)

    def _clear_attempts(self, client_key: str) -> None:
        with self._lock:
            self._attempts.pop(client_key, None)

    def _create_session(
        self,
        generation: int,
        handler: BaseHTTPRequestHandler | None = None,
    ) -> str | None:
        token = secrets.token_urlsafe(32)
        digest = sha256(token.encode("ascii")).digest()
        now = self._clock()
        expires = now + self.session_lifetime
        if self.expires_at is not None:
            expires = min(expires, self.expires_at)
        with self._lock:
            if generation != self._code_generation or self._stop_event.is_set():
                return None
            self._make_room_for_activity_locked()
            activity = self._new_activity_locked(
                now,
                self._monotonic(),
                generation=generation,
                profile=_coarse_visitor_profile(handler),
                expires_at=expires,
            )
            self._protected_activities[activity.anonymous_id] = activity
            self._sessions[digest] = _AuthenticatedSession(
                created_at=now,
                expires_at=expires,
                generation=generation,
                activity_id=activity.anonymous_id,
            )
            self._visitor_count += 1
            self._last_connection = now
        self._notify_change()
        return token

    def _session_generation(
        self,
        token: str,
    ) -> int | None:
        if not token or self.is_expired:
            return None
        try:
            digest = sha256(token.encode("ascii")).digest()
        except UnicodeEncodeError:
            return None
        now = self._clock()
        with self._lock:
            session = self._sessions.get(digest)
            if session is None:
                return None
            generation = session.generation
            if now >= session.expires_at:
                self._sessions.pop(digest, None)
                return None
            if generation != self._code_generation:
                self._sessions.pop(digest, None)
                return None
            return generation

    def _record_session_request(self, token: str) -> str | None:
        try:
            digest = sha256(token.encode("ascii")).digest()
        except UnicodeEncodeError:
            return None
        now = self._clock()
        monotonic_now = self._monotonic()
        with self._lock:
            session = self._sessions.get(digest)
            if (
                session is None
                or now >= session.expires_at
                or session.generation != self._code_generation
                or self._stop_event.is_set()
                or self.is_expired
            ):
                return None
            activity = self._protected_activities.get(session.activity_id)
            if activity is not None:
                activity.last_seen = now
                activity.last_seen_monotonic = monotonic_now
                activity.request_count += 1
            self._request_count += 1
            self._last_connection = now
            return session.activity_id

    def _new_activity_locked(
        self,
        now: float,
        monotonic_now: float,
        *,
        generation: int,
        profile: tuple[str, str, str, str | None],
        expires_at: float | None = None,
    ) -> _SessionActivity:
        device, browser, operating_system, country = profile
        activity = _SessionActivity(
            anonymous_id=f"Session {self._next_visitor_id}",
            first_seen=now,
            last_seen=now,
            last_seen_monotonic=monotonic_now,
            request_count=0,
            device=device,
            browser=browser,
            operating_system=operating_system,
            country=country,
            generation=generation,
            expires_at=expires_at,
        )
        self._next_visitor_id += 1
        return activity

    def _make_room_for_activity_locked(self) -> None:
        total = len(self._protected_activities) + len(self._public_visitors)
        if total < MAX_TRACKED_SESSIONS:
            return
        protected = min(
            self._protected_activities.items(),
            key=lambda item: item[1].last_seen,
            default=None,
        )
        public = min(
            self._public_visitors.items(),
            key=lambda item: item[1].last_seen,
            default=None,
        )
        if protected is not None and (
            public is None or protected[1].last_seen <= public[1].last_seen
        ):
            self._protected_activities.pop(protected[0], None)
        elif public is not None:
            self._public_visitors.pop(public[0], None)

    def _touch_activity(self, activity_id: str) -> None:
        now = self._clock()
        monotonic_now = self._monotonic()
        with self._lock:
            activity = self._protected_activities.get(activity_id)
            if activity is None:
                activity = next(
                    (
                        candidate
                        for candidate in self._public_visitors.values()
                        if candidate.anonymous_id == activity_id
                    ),
                    None,
                )
            if activity is not None:
                activity.last_seen = now
                activity.last_seen_monotonic = monotonic_now

    def _notify_change(self) -> None:
        callback = self._on_change
        if callback is not None:
            try:
                callback()
            except Exception:
                # UI listeners must never be able to stop the HTTP service.
                pass

    def _register_connections(
        self,
        *connections: socket.socket | None,
        generation: int,
    ) -> bool:
        with self._lock:
            if (
                self._stop_event.is_set()
                or self.is_expired
                or generation != self._code_generation
            ):
                return False
            self._active_connections.update(
                connection for connection in connections if connection is not None
            )
            return True

    def _unregister_connections(self, *connections: socket.socket | None) -> None:
        with self._lock:
            for connection in connections:
                if connection is not None:
                    self._active_connections.discard(connection)


class _PortalHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ServerPilot"
    sys_version = ""

    @property
    def portal(self) -> AccessPortal:
        return self.server.portal  # type: ignore[attr-defined]

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch()

    def do_HEAD(self) -> None:  # noqa: N802
        self._dispatch()

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch()

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch()

    def do_PATCH(self) -> None:  # noqa: N802
        self._dispatch()

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch()

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._dispatch()

    def do_CONNECT(self) -> None:  # noqa: N802
        self._send_text(HTTPStatus.METHOD_NOT_ALLOWED, "Méthode non autorisée.")

    def do_TRACE(self) -> None:  # noqa: N802
        self._send_text(HTTPStatus.METHOD_NOT_ALLOWED, "Méthode non autorisée.")

    def log_message(self, format: str, *args: Any) -> None:
        # Request paths, query strings and credentials must not reach app logs.
        return None

    def _dispatch(self) -> None:
        parsed_request = urlsplit(self.path)
        if parsed_request.scheme or parsed_request.netloc:
            self._send_text(HTTPStatus.BAD_REQUEST, "Adresse de requête invalide.")
            return
        if self.portal.is_expired:
            with self.portal._lock:
                self.portal._sessions.clear()
            self._send_text(
                HTTPStatus.GONE,
                "Ce partage temporaire a expiré.",
            )
            return
        path = urlsplit(self.path).path
        if path == ACCESS_PATH:
            if not self.portal.requires_access_code:
                self.send_response(HTTPStatus.SEE_OTHER)
                self.send_header("Location", "/")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.command == "POST":
                self._authenticate()
            else:
                self._send_login()
            return
        protected = self.portal.requires_access_code
        token = self._session_cookie() if protected else ""
        client_key = self.portal._client_key(self) if not protected else ""
        if protected:
            generation = self.portal._session_generation(token)
        else:
            generation = self.portal._public_generation()
        if generation is None:
            self._send_login()
            return
        websocket = str(self.headers.get("Upgrade") or "").lower() == "websocket"
        if (
            websocket or self.command not in {"GET", "HEAD", "OPTIONS"}
        ) and not self._origin_is_allowed():
            self._send_text(HTTPStatus.FORBIDDEN, "Origine de requête refusée.")
            return
        activity_id = (
            self.portal._record_session_request(token)
            if protected
            else self.portal._record_public_request(client_key, self)
        )
        if activity_id is None:
            self._send_login()
            return
        if websocket:
            self._proxy_websocket(generation, activity_id)
            return
        self._proxy_http(generation)

    def _origin_is_allowed(self) -> bool:
        origin = str(self.headers.get("Origin") or "").strip()
        if not origin:
            return True
        parsed = urlsplit(origin)
        host = str(self.headers.get("Host") or "").strip().casefold()
        return (
            parsed.scheme.casefold() == "https"
            and parsed.netloc.casefold() == host
            and parsed.path in {"", "/"}
            and not parsed.query
            and not parsed.fragment
        )

    def _authenticate(self) -> None:
        client_key = self.portal._client_key(self)
        if self.portal._is_rate_limited(client_key):
            self._send_text(
                HTTPStatus.TOO_MANY_REQUESTS,
                "Accès temporairement indisponible. Réessayez plus tard.",
                extra_headers={"Retry-After": str(int(self.portal.rate_limit_window))},
            )
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_LOGIN_BODY:
            self._send_text(HTTPStatus.BAD_REQUEST, "Requête invalide.")
            return
        body = self.rfile.read(length)
        try:
            values = parse_qs(body.decode("utf-8"), keep_blank_values=True)
            candidate = str(values.get("code", [""])[0]).strip().upper()
        except (UnicodeDecodeError, ValueError):
            candidate = ""
        generation = self.portal._verify_code(candidate)
        if generation is None:
            self.portal._record_failed_attempt(client_key)
            self._send_login(
                status=HTTPStatus.UNAUTHORIZED,
                message="Code incorrect ou expiré.",
            )
            return
        self.portal._clear_attempts(client_key)
        token = self.portal._create_session(generation, self)
        if token is None:
            self._send_login(
                status=HTTPStatus.UNAUTHORIZED,
                message="Le code vient de changer. Saisissez le nouveau code.",
            )
            return
        maximum_age = int(self.portal.session_lifetime)
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", "/")
        self.send_header(
            "Set-Cookie",
            f"{SESSION_COOKIE}={token}; Path=/; Max-Age={maximum_age}; "
            "HttpOnly; Secure; SameSite=Strict",
        )
        self.send_header("Cache-Control", "no-store")
        self.send_header("Cloudflare-CDN-Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_login(
        self,
        *,
        status: HTTPStatus = HTTPStatus.OK,
        message: str = "",
    ) -> None:
        error = f'<p class="error">{_html_escape(message)}</p>' if message else ""
        payload = (
            "<!doctype html><html lang=\"fr\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>Accès ServerPilot</title><style>"
            ":root{color-scheme:dark}*{box-sizing:border-box}"
            "body{margin:0;min-height:100vh;display:grid;place-items:center;"
            "font:16px system-ui;background:#0d1117;color:#e6edf3}"
            "main{width:min(92vw,420px);padding:32px;border:1px solid #30363d;"
            "border-radius:14px;background:#161b22;box-shadow:0 18px 60px #0008}"
            "h1{font-size:22px;margin:0 0 8px}p{color:#8b949e;line-height:1.5}"
            "label{display:block;margin:22px 0 8px;font-weight:650}"
            "input,button{width:100%;height:46px;border-radius:8px;font:inherit}"
            "input{border:1px solid #484f58;background:#0d1117;color:#fff;"
            "padding:0 14px;text-transform:uppercase;letter-spacing:.12em}"
            "button{margin-top:12px;border:0;background:#2f81f7;color:#fff;"
            "font-weight:700;cursor:pointer}.error{color:#ff7b72}"
            "small{display:block;margin-top:18px;color:#6e7681}</style></head>"
            "<body><main><h1>Site partagé avec ServerPilot</h1>"
            "<p>Saisissez le code temporaire transmis par le propriétaire.</p>"
            f"{error}<form method=\"post\" action=\"{ACCESS_PATH}\">"
            "<label for=\"code\">Code d’accès</label>"
            "<input id=\"code\" name=\"code\" autocomplete=\"one-time-code\" "
            "autocapitalize=\"characters\" required autofocus>"
            "<button type=\"submit\">Ouvrir le site</button></form>"
            "<small>Ce lien peut être fermé à tout moment.</small></main></body></html>"
        ).encode("utf-8")
        self.send_response(status)
        self._security_headers()
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def _send_text(
        self,
        status: HTTPStatus,
        message: str,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        payload = message.encode("utf-8")
        self.send_response(status)
        self._security_headers()
        if extra_headers:
            for name, value in extra_headers.items():
                self.send_header(name, value)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def _security_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("Cloudflare-CDN-Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")

    def _session_cookie(self) -> str:
        raw = str(self.headers.get("Cookie") or "")
        try:
            cookie = SimpleCookie()
            cookie.load(raw)
            morsel = cookie.get(SESSION_COOKIE)
            return morsel.value if morsel is not None else ""
        except Exception:
            return ""

    def _request_body(self) -> bytes | None:
        if self.headers.get("Transfer-Encoding"):
            self._send_text(
                HTTPStatus.NOT_IMPLEMENTED,
                "Les requêtes envoyées par blocs ne sont pas prises en charge.",
            )
            return None
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_REQUEST_BODY:
            self._send_text(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                "La requête est trop volumineuse.",
            )
            return None
        return self.rfile.read(length)

    def _upstream_headers(self, *, websocket: bool = False) -> dict[str, str]:
        headers: dict[str, str] = {}
        connection_tokens = {
            token.strip().lower()
            for token in str(self.headers.get("Connection") or "").split(",")
            if token.strip()
        }
        for name, value in self.headers.items():
            lowered = name.lower()
            if lowered == "host" or lowered in connection_tokens:
                continue
            if lowered == "x-serverpilot-token":
                continue
            if lowered in {
                "forwarded",
                "x-forwarded-for",
                "x-forwarded-host",
                "x-forwarded-proto",
                "x-real-ip",
            }:
                continue
            if lowered in HOP_BY_HOP_HEADERS and not (
                websocket and lowered in {"connection", "upgrade"}
            ):
                continue
            if lowered == "cookie":
                value = _without_session_cookie(value)
                if not value:
                    continue
            headers[name] = value
        headers["Host"] = f"127.0.0.1:{self.portal.target_port}"
        headers["X-Forwarded-Proto"] = "https"
        headers["X-Forwarded-Host"] = str(self.headers.get("Host") or "")
        if websocket:
            headers["Connection"] = "Upgrade"
            headers["Upgrade"] = "websocket"
        else:
            headers["Connection"] = "close"
        return headers

    def _proxy_http(self, generation: int) -> None:
        body = self._request_body()
        if body is None:
            return
        connection = HTTPConnection(
            "127.0.0.1",
            self.portal.target_port,
            timeout=15.0,
        )
        client_socket = self.connection
        upstream_socket: socket.socket | None = None
        response_started = False
        try:
            connection.request(
                self.command,
                self.path,
                body=body or None,
                headers=self._upstream_headers(),
            )
            response = connection.getresponse()
            upstream_socket = connection.sock
            if not self.portal._register_connections(
                client_socket,
                upstream_socket,
                generation=generation,
            ):
                return
            self.send_response(response.status, response.reason)
            has_length = False
            for name, value in response.getheaders():
                lowered = name.lower()
                if lowered in HOP_BY_HOP_HEADERS or lowered in {
                    "cache-control",
                    "cloudflare-cdn-cache-control",
                    "expires",
                    "pragma",
                    "server",
                    "x-serverpilot-token",
                }:
                    continue
                if lowered == "set-cookie" and _is_reserved_cookie(value):
                    continue
                if lowered == "content-length":
                    has_length = True
                if lowered == "location":
                    value = _rewrite_local_location(value, self.portal.target_port)
                self.send_header(name, value)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Cloudflare-CDN-Cache-Control", "no-store")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
            self.send_header("X-Content-Type-Options", "nosniff")
            if not has_length:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            response_started = True
            if self.command != "HEAD":
                while True:
                    chunk = response.read(64 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (OSError, TimeoutError):
            if not response_started and not self.wfile.closed:
                try:
                    self._send_text(
                        HTTPStatus.BAD_GATEWAY,
                        "Le site local ne répond pas pour le moment.",
                    )
                except (BrokenPipeError, OSError):
                    pass
        finally:
            self.portal._unregister_connections(client_socket, upstream_socket)
            connection.close()

    def _proxy_websocket(self, generation: int, activity_id: str) -> None:
        self.close_connection = True
        try:
            upstream = socket.create_connection(
                ("127.0.0.1", self.portal.target_port),
                timeout=5.0,
            )
        except OSError:
            self._send_text(
                HTTPStatus.BAD_GATEWAY,
                "Le site local ne répond pas pour le moment.",
            )
            return
        try:
            if not self.portal._register_connections(
                self.connection,
                upstream,
                generation=generation,
            ):
                return
            request = [f"{self.command} {self.path} HTTP/1.1"]
            request.extend(
                f"{name}: {value}"
                for name, value in self._upstream_headers(websocket=True).items()
            )
            upstream.sendall(("\r\n".join(request) + "\r\n\r\n").encode("latin-1"))
            handshake = _read_http_head(upstream)
            if not re.match(br"HTTP/\d\.\d 101\b", handshake):
                self.connection.sendall(handshake)
                return
            self.connection.sendall(_filtered_websocket_handshake(handshake))
            upstream.setblocking(False)
            self.connection.setblocking(False)
            _relay_sockets(
                self.connection,
                upstream,
                stop_event=self.portal._stop_event,
                expired=lambda: self.portal.is_expired,
                on_activity=lambda: self.portal._touch_activity(activity_id),
            )
        except (BrokenPipeError, ConnectionError, OSError):
            return
        finally:
            self.portal._unregister_connections(self.connection, upstream)
            try:
                upstream.close()
            except OSError:
                pass


def _html_escape(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#x27;")
    )


def _coarse_visitor_profile(
    handler: BaseHTTPRequestHandler | None,
) -> tuple[str, str, str, str | None]:
    """Reduce request headers to short labels and discard their source values."""

    if handler is None:
        return ("Appareil inconnu", "Navigateur inconnu", "Système inconnu", None)
    user_agent = str(handler.headers.get("User-Agent") or "").casefold()
    if "ipad" in user_agent or "tablet" in user_agent:
        device = "Tablette"
    elif any(value in user_agent for value in ("iphone", "mobile", "android")):
        device = "Téléphone"
    else:
        device = "Ordinateur"

    if "edg/" in user_agent or "edgios" in user_agent:
        browser = "Edge"
    elif "crios" in user_agent or "chrome/" in user_agent:
        browser = "Chrome"
    elif "fxios" in user_agent or "firefox/" in user_agent:
        browser = "Firefox"
    elif "safari/" in user_agent:
        browser = "Safari"
    else:
        browser = "Navigateur inconnu"

    if "ipad" in user_agent:
        operating_system = "iPadOS"
    elif "iphone" in user_agent:
        operating_system = "iOS"
    elif "android" in user_agent:
        operating_system = "Android"
    elif "windows" in user_agent:
        operating_system = "Windows"
    elif "mac os x" in user_agent or "macintosh" in user_agent:
        operating_system = "macOS"
    elif "linux" in user_agent:
        operating_system = "Linux"
    else:
        operating_system = "Système inconnu"

    country_value = str(handler.headers.get("CF-IPCountry") or "").strip().upper()
    country = country_value if re.fullmatch(r"[A-Z]{2}", country_value) else None
    return (device, browser, operating_system, country)


def _close_sockets(connections: Iterable[socket.socket]) -> None:
    for connection in connections:
        try:
            connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            connection.close()
        except OSError:
            pass


def _without_session_cookie(value: str) -> str:
    kept = []
    for item in value.split(";"):
        name = item.strip().partition("=")[0].strip()
        if name != SESSION_COOKIE and item.strip():
            kept.append(item.strip())
    return "; ".join(kept)


def _is_reserved_cookie(value: str) -> bool:
    return value.partition("=")[0].strip().casefold() == SESSION_COOKIE.casefold()


def _rewrite_local_location(value: str, target_port: int) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme in {"http", "https"}
        and parsed.hostname in {"127.0.0.1", "localhost"}
        and parsed.port == target_port
    ):
        path = parsed.path or "/"
        if parsed.query:
            path += f"?{parsed.query}"
        if parsed.fragment:
            path += f"#{parsed.fragment}"
        return path
    return value


def _read_http_head(stream: socket.socket, maximum: int = 64 * 1024) -> bytes:
    payload = bytearray()
    while b"\r\n\r\n" not in payload:
        chunk = stream.recv(4096)
        if not chunk:
            break
        payload.extend(chunk)
        if len(payload) > maximum:
            raise OSError("Réponse WebSocket trop volumineuse.")
    return bytes(payload)


def _filtered_websocket_handshake(handshake: bytes) -> bytes:
    """Remove ServerPilot secrets while preserving a valid 101 response."""

    head, separator, remainder = handshake.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    if not lines:
        return handshake
    filtered = [lines[0]]
    for line in lines[1:]:
        name, delimiter, value = line.partition(b":")
        if not delimiter:
            continue
        lowered = name.strip().lower()
        if lowered == b"x-serverpilot-token":
            continue
        if lowered == b"set-cookie" and _is_reserved_cookie(
            value.decode("latin-1", "replace").strip()
        ):
            continue
        filtered.append(line)
    return b"\r\n".join(filtered) + separator + remainder


def _relay_sockets(
    first: socket.socket,
    second: socket.socket,
    *,
    stop_event: threading.Event,
    expired: Callable[[], bool],
    on_activity: Callable[[], None] | None = None,
) -> None:
    sockets = (first, second)
    buffers = {first: bytearray(), second: bytearray()}
    readable = set(sockets)
    last_activity = time.monotonic()
    while not stop_event.is_set() and not expired():
        if time.monotonic() - last_activity > 120.0:
            return
        reads = [
            source
            for source in readable
            if len(buffers[second if source is first else first]) < 256 * 1024
        ]
        writes = [destination for destination in sockets if buffers[destination]]
        ready_read, ready_write, exceptional = select.select(
            reads,
            writes,
            sockets,
            0.25,
        )
        if exceptional:
            return
        for source in ready_read:
            try:
                chunk = source.recv(64 * 1024)
            except BlockingIOError:
                continue
            if not chunk:
                readable.discard(source)
                continue
            buffers[second if source is first else first].extend(chunk)
            last_activity = time.monotonic()
            if on_activity is not None:
                on_activity()
        for destination in ready_write:
            sent = destination.send(buffers[destination])
            if sent <= 0:
                return
            del buffers[destination][:sent]
            last_activity = time.monotonic()
        if not readable and not any(buffers.values()):
            return


class CloudflaredTunnel:
    """Own one account-free Cloudflare Quick Tunnel process."""

    def __init__(
        self,
        executable: str | Path | None = None,
        *,
        startup_timeout: float = 20.0,
        stop_timeout: float = 3.0,
        readiness_delay: float = 5.0,
        popen_factory: Callable[..., Any] = subprocess.Popen,
    ) -> None:
        self.executable = str(executable) if executable else ""
        self.startup_timeout = max(0.1, float(startup_timeout))
        self.stop_timeout = max(0.1, float(stop_timeout))
        self.readiness_delay = max(0.0, float(readiness_delay))
        self._popen_factory = popen_factory
        self._lock = threading.RLock()
        self._process: Any = None
        self._reader: threading.Thread | None = None
        self._public_url = ""

    @property
    def public_url(self) -> str:
        with self._lock:
            return self._public_url

    @property
    def is_running(self) -> bool:
        with self._lock:
            process = self._process
        return process is not None and process.poll() is None

    @staticmethod
    def find_executable() -> str | None:
        candidates: list[Path] = []
        bundled_root = getattr(sys, "_MEIPASS", "")
        if bundled_root:
            candidates.append(Path(bundled_root) / "cloudflared")
        candidates.extend(
            [
                Path("/opt/homebrew/bin/cloudflared"),
                Path("/usr/local/bin/cloudflared"),
            ]
        )
        discovered = shutil.which("cloudflared")
        if discovered:
            candidates.append(Path(discovered))
        for candidate in candidates:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
        return None

    def start(
        self,
        local_url: str,
        *,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> str:
        parsed = urlsplit(local_url)
        if (
            parsed.scheme != "http"
            or parsed.hostname != "127.0.0.1"
            or not parsed.port
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise TunnelStartError(
                "Le tunnel doit cibler uniquement un portail local ServerPilot."
            )
        with self._lock:
            if self._process is not None:
                raise TunnelStartError("Le tunnel distant est déjà actif.")
            executable = self.executable or self.find_executable()
            if not executable:
                raise TunnelUnavailableError(
                    "cloudflared est introuvable. Son installation doit être "
                    "autorisée avant de créer un partage Internet."
                )
            arguments = [
                executable,
                "tunnel",
                "--no-autoupdate",
                "--url",
                f"http://127.0.0.1:{parsed.port}",
            ]
            try:
                process = self._popen_factory(
                    arguments,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    close_fds=True,
                    start_new_session=True,
                    shell=False,
                )
            except OSError as exc:
                raise TunnelStartError(
                    "Le processus de partage distant n'a pas pu démarrer."
                ) from exc
            self._process = process

        output: Queue[str | None] = Queue(maxsize=256)
        capture_output = threading.Event()
        capture_output.set()

        def read_output(stream: BinaryIO | Any) -> None:
            try:
                for line in iter(stream.readline, ""):
                    if not capture_output.is_set():
                        continue
                    try:
                        output.put_nowait(str(line))
                    except Full:
                        pass
            finally:
                if capture_output.is_set():
                    try:
                        output.put_nowait(None)
                    except Full:
                        pass

        stream = process.stdout
        if stream is None:
            self.stop()
            raise TunnelStartError("cloudflared n'a fourni aucun flux de démarrage.")
        reader = threading.Thread(
            target=read_output,
            args=(stream,),
            name="serverpilot-cloudflared-output",
            daemon=True,
        )
        with self._lock:
            self._reader = reader
        reader.start()

        deadline = time.monotonic() + self.startup_timeout
        public_url = ""
        registered = False
        while time.monotonic() < deadline:
            if cancel_requested is not None and cancel_requested():
                self.stop()
                raise RemoteShareError("Création du partage annulée.")
            if process.poll() is not None and output.empty():
                break
            try:
                line = output.get(timeout=min(0.1, max(0.01, deadline - time.monotonic())))
            except Empty:
                continue
            if line is None:
                if process.poll() is not None:
                    break
                continue
            match = QUICK_TUNNEL_PATTERN.search(line)
            if match:
                public_url = match.group(0).lower()
            if "registered tunnel connection" in line.casefold():
                registered = True
            if public_url and registered:
                break
        if not public_url or not registered:
            capture_output.clear()
            self.stop()
            raise TunnelStartError(
                "cloudflared n'a pas confirmé la connexion du lien HTTPS temporaire."
            )
        ready_at = time.monotonic() + self.readiness_delay
        while time.monotonic() < ready_at:
            if cancel_requested is not None and cancel_requested():
                capture_output.clear()
                self.stop()
                raise RemoteShareError("Création du partage annulée.")
            if process.poll() is not None:
                capture_output.clear()
                self.stop()
                raise TunnelStartError(
                    "La connexion Cloudflare s'est arrêtée pendant sa préparation."
                )
            time.sleep(min(0.1, ready_at - time.monotonic()))
        capture_output.clear()
        with self._lock:
            self._public_url = public_url
        return public_url

    def stop(self) -> None:
        with self._lock:
            process = self._process
            reader = self._reader
            self._process = None
            self._reader = None
            self._public_url = ""
        if process is None:
            return
        if process.poll() is None:
            _terminate_process_group(process)
            try:
                process.wait(timeout=self.stop_timeout)
            except subprocess.TimeoutExpired:
                _kill_process_group(process)
                try:
                    process.wait(timeout=self.stop_timeout)
                except subprocess.TimeoutExpired:
                    pass
        stream = getattr(process, "stdout", None)
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=0.5)


def _terminate_process_group(process: Any) -> None:
    pid = getattr(process, "pid", None)
    if pid and os.name == "posix":
        try:
            os.killpg(int(pid), signal.SIGTERM)
            return
        except (OSError, ProcessLookupError, ValueError):
            pass
    try:
        process.terminate()
    except (OSError, ProcessLookupError):
        pass


def _kill_process_group(process: Any) -> None:
    pid = getattr(process, "pid", None)
    if pid and os.name == "posix":
        try:
            os.killpg(int(pid), signal.SIGKILL)
            return
        except (OSError, ProcessLookupError, ValueError):
            pass
    try:
        process.kill()
    except (OSError, ProcessLookupError):
        pass


@dataclass
class _ManagedShare:
    server_id: str
    target_port: int
    portal: AccessPortal
    tunnel: CloudflaredTunnel
    public_url: str


class RemoteShareManager:
    """Own concurrent temporary shares and expose polling-friendly Qt state."""

    def __init__(
        self,
        *,
        tunnel_factory: Callable[[], CloudflaredTunnel] = CloudflaredTunnel,
        portal_factory: Callable[..., AccessPortal] = AccessPortal,
        probe_target: Callable[[int], bool] | None = None,
        server_validator: Callable[[Any], bool] | None = None,
        monitor_interval: float = 0.5,
    ) -> None:
        self._tunnel_factory = tunnel_factory
        self._portal_factory = portal_factory
        self._probe_target = probe_target or _probe_loopback_port
        self._server_validator = server_validator
        self._monitor_interval = max(0.05, float(monitor_interval))
        self._lock = threading.RLock()
        self._lifecycle_lock = threading.RLock()
        self._shares: dict[str, _ManagedShare] = {}
        self._cleanup_threads: set[threading.Thread] = set()
        self._listeners: list[Callable[[str, RemoteShareSnapshot | None], None]] = []
        self._closed = threading.Event()
        self._monitor = threading.Thread(
            target=self._monitor_expiration,
            name="serverpilot-share-expiration",
            daemon=True,
        )
        self._monitor.start()

    @property
    def shares(self) -> list[RemoteShareSnapshot]:
        with self._lock:
            managed = list(self._shares.values())
        return [self._snapshot(item) for item in managed]

    def share_for(self, server_id: str) -> RemoteShareSnapshot | None:
        with self._lock:
            managed = self._shares.get(str(server_id))
        return self._snapshot(managed) if managed is not None else None

    def add_listener(
        self,
        callback: Callable[[str, RemoteShareSnapshot | None], None],
    ) -> None:
        """Register a callback; Qt callers must marshal it onto the UI thread."""

        with self._lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def remove_listener(
        self,
        callback: Callable[[str, RemoteShareSnapshot | None], None],
    ) -> None:
        with self._lock:
            try:
                self._listeners.remove(callback)
            except ValueError:
                pass

    def start(
        self,
        server: Any,
        *,
        duration_seconds: float | None = 60 * 60,
        require_access_code: bool = True,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> RemoteShareCredentials:
        """Start one share.

        This method waits for cloudflared's URL and belongs in a worker thread.
        A ``None`` duration means "until explicitly stopped or the app closes".
        """

        if self._closed.is_set():
            raise RemoteShareError("Le gestionnaire de partage est fermé.")
        server_id = str(getattr(server, "id", "") or "").strip()
        target_port = _valid_port(getattr(server, "port", 0))
        status = str(getattr(server, "status", "running") or "running").lower()
        if not server_id or status not in {"running", "healthy", "active"}:
            raise RemoteShareError(
                "Seul un serveur ServerPilot actif peut être partagé."
            )
        duration_seconds = _validated_share_duration(duration_seconds)
        if not self._probe_target(target_port):
            raise RemoteShareError(
                "Le site local ne répond pas sur le port sélectionné."
            )
        if self._server_validator is not None and not self._server_validator(server):
            raise RemoteShareError(
                "Ce port n'appartient plus au serveur ServerPilot sélectionné."
            )
        with self._lifecycle_lock:
            if self._closed.is_set():
                raise RemoteShareError("Le gestionnaire de partage est fermé.")
            existing = self.share_for(server_id)
            if existing is not None:
                raise RemoteShareError("Ce site possède déjà un partage actif.")
            expires_at = (
                time.time() + float(duration_seconds)
                if duration_seconds is not None
                else None
            )
            portal = self._portal_factory(
                target_port,
                expires_at=expires_at,
                on_change=lambda: self._portal_changed(server_id),
            )
            tunnel = self._tunnel_factory()
            access_code = generate_access_code() if require_access_code else ""
            combined_cancel = lambda: self._closed.is_set() or (
                cancel_requested is not None and cancel_requested()
            )
            try:
                portal.start(access_code or None)
                if isinstance(tunnel, CloudflaredTunnel) or cancel_requested is not None:
                    public_url = tunnel.start(
                        portal.local_url,
                        cancel_requested=combined_cancel,
                    )
                    if combined_cancel():
                        raise RemoteShareError("Création du partage annulée.")
                else:
                    public_url = tunnel.start(portal.local_url)
            except BaseException:
                try:
                    tunnel.stop()
                finally:
                    portal.stop()
                raise
            managed = _ManagedShare(
                server_id=server_id,
                target_port=target_port,
                portal=portal,
                tunnel=tunnel,
                public_url=public_url,
            )
            with self._lock:
                self._shares[server_id] = managed
            snapshot = self._snapshot(managed)
            self._notify(server_id, snapshot)
            return RemoteShareCredentials(snapshot, access_code)

    def rotate_code(self, server_id: str) -> RemoteShareCredentials:
        with self._lifecycle_lock:
            with self._lock:
                managed = self._shares.get(str(server_id))
            if managed is None:
                raise RemoteShareError("Aucun partage actif pour ce site.")
            access_code = managed.portal.rotate_code()
            snapshot = self._snapshot(managed)
            self._notify(managed.server_id, snapshot)
            return RemoteShareCredentials(snapshot, access_code)

    def update_duration(
        self,
        server_id: str,
        duration_seconds: float | None,
    ) -> RemoteShareSnapshot:
        with self._lifecycle_lock:
            with self._lock:
                managed = self._shares.get(str(server_id))
            if managed is None:
                raise RemoteShareError("Aucun partage actif pour ce site.")
            managed.portal.set_duration(duration_seconds)
            snapshot = self._snapshot(managed)
            self._notify(managed.server_id, snapshot)
            return snapshot

    def extend_duration(
        self,
        server_id: str,
        additional_seconds: float,
    ) -> RemoteShareSnapshot:
        with self._lifecycle_lock:
            with self._lock:
                managed = self._shares.get(str(server_id))
            if managed is None:
                raise RemoteShareError("Aucun partage actif pour ce site.")
            managed.portal.extend_duration(additional_seconds)
            snapshot = self._snapshot(managed)
            self._notify(managed.server_id, snapshot)
            return snapshot

    def stop(self, server_id: str) -> bool:
        with self._lifecycle_lock:
            with self._lock:
                managed = self._shares.pop(str(server_id), None)
            if managed is None:
                return False
            try:
                managed.portal.stop()
            finally:
                self._stop_tunnel_in_background(managed.tunnel)
            self._notify(managed.server_id, None)
            return True

    def stop_all(self) -> None:
        with self._lifecycle_lock:
            with self._lock:
                server_ids = list(self._shares)
            errors: list[str] = []
            for server_id in server_ids:
                try:
                    self.stop(server_id)
                except Exception as exc:
                    errors.append(str(exc))
            if errors:
                raise RemoteShareError(
                    "Certains partages n'ont pas pu être fermés: "
                    + "; ".join(errors)
                )

    def sync_servers(self, active_servers: Iterable[Any]) -> list[str]:
        """Stop shares whose owning server disappeared or changed port."""

        active = {
            str(getattr(server, "id", "") or ""): (
                int(getattr(server, "port", 0) or 0),
                str(getattr(server, "status", "") or "").lower(),
            )
            for server in active_servers
            if getattr(server, "id", None)
        }
        with self._lock:
            stale = [
                server_id
                for server_id, managed in self._shares.items()
                if active.get(server_id)
                not in {
                    (managed.target_port, "running"),
                    (managed.target_port, "healthy"),
                    (managed.target_port, "active"),
                }
            ]
        for server_id in stale:
            self.stop(server_id)
        return stale

    def close(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        with self._lifecycle_lock:
            self.stop_all()
        if self._monitor is not threading.current_thread():
            self._monitor.join(timeout=max(1.0, self._monitor_interval * 2))

    def _snapshot(self, managed: _ManagedShare) -> RemoteShareSnapshot:
        portal = managed.portal.snapshot()
        return RemoteShareSnapshot(
            server_id=managed.server_id,
            target_port=managed.target_port,
            public_url=managed.public_url,
            local_portal_url=portal.local_url,
            expires_at=portal.expires_at,
            visitor_count=portal.visitor_count,
            last_connection=portal.last_connection,
            requires_access_code=portal.requires_access_code,
            active_session_count=portal.active_session_count,
            request_count=portal.request_count,
            sessions=portal.sessions,
        )

    def _portal_changed(self, server_id: str) -> None:
        snapshot = self.share_for(server_id)
        if snapshot is not None:
            self._notify(server_id, snapshot)

    def _notify(
        self,
        server_id: str,
        snapshot: RemoteShareSnapshot | None,
    ) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for callback in listeners:
            try:
                callback(server_id, snapshot)
            except Exception:
                pass

    def _monitor_expiration(self) -> None:
        while not self._closed.wait(self._monitor_interval):
            with self._lock:
                expired = [
                    server_id
                    for server_id, managed in self._shares.items()
                    if managed.portal.is_expired
                    or not bool(getattr(managed.tunnel, "is_running", True))
                ]
            for server_id in expired:
                with self._lifecycle_lock:
                    with self._lock:
                        managed = self._shares.get(server_id)
                    if managed is not None and (
                        managed.portal.is_expired
                        or not bool(getattr(managed.tunnel, "is_running", True))
                    ):
                        self.stop(server_id)

    def _stop_tunnel_in_background(self, tunnel: CloudflaredTunnel) -> None:
        """Keep tunnel teardown off Qt while retaining process-exit guarantees."""

        thread: threading.Thread

        def cleanup() -> None:
            try:
                tunnel.stop()
            finally:
                with self._lock:
                    self._cleanup_threads.discard(thread)

        thread = threading.Thread(
            target=cleanup,
            name="serverpilot-tunnel-cleanup",
            daemon=False,
        )
        with self._lock:
            self._cleanup_threads.add(thread)
        thread.start()

    def __enter__(self) -> "RemoteShareManager":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()


def _probe_loopback_port(port: int) -> bool:
    try:
        connection = socket.create_connection(("127.0.0.1", int(port)), timeout=1.0)
    except OSError:
        return False
    connection.close()
    return True


def _validated_share_duration(duration_seconds: float | None) -> float | None:
    if duration_seconds is None:
        return None
    try:
        duration = float(duration_seconds)
    except (TypeError, ValueError) as exc:
        raise RemoteShareError("La durée du partage est invalide.") from exc
    if not math.isfinite(duration):
        raise RemoteShareError("La durée du partage est invalide.")
    if duration <= 0:
        raise RemoteShareError("La durée du partage doit être positive.")
    if duration > MAX_SHARE_DURATION:
        raise RemoteShareError("Un partage temporaire est limité à sept jours.")
    return duration


__all__ = [
    "ACCESS_PATH",
    "AccessPortal",
    "CloudflaredTunnel",
    "MAX_SHARE_DURATION",
    "RemoteShareCredentials",
    "RemoteShareError",
    "RemoteShareManager",
    "RemoteShareSessionSnapshot",
    "RemoteShareSnapshot",
    "SESSION_COOKIE",
    "TunnelStartError",
    "TunnelUnavailableError",
    "generate_access_code",
]
