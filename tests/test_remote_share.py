from __future__ import annotations

from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import socket
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

from serverpilot_local.core.remote_share import (
    ACCESS_PATH,
    AccessPortal,
    CloudflaredTunnel,
    RemoteShareError,
    RemoteShareManager,
    SESSION_COOKIE,
    TunnelStartError,
)


class _BackendHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):  # noqa: N802
        payload = (
            f"GET {self.path}|host={self.headers.get('Host')}|"
            f"cookie={self.headers.get('Cookie', '')}"
        ).encode()
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header(
                "Location",
                f"http://127.0.0.1:{self.server.server_address[1]}/destination",
            )
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Cache-Control", "public, max-age=3600")
        self.send_header("X-ServerPilot-Token", "internal-secret")
        self.send_header(
            "Set-Cookie",
            f"{SESSION_COOKIE}=upstream-value; Path=/; Secure",
        )
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        payload = self.rfile.read(length)
        self.send_response(201)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        return None


@pytest.fixture
def backend():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _BackendHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _request(
    portal: AccessPortal,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
):
    port = int(portal.local_url.rsplit(":", 1)[1])
    connection = HTTPConnection("127.0.0.1", port, timeout=3)
    connection.request(method, path, body=body, headers=headers or {})
    response = connection.getresponse()
    payload = response.read()
    result_headers = dict(response.getheaders())
    connection.close()
    return response.status, result_headers, payload


def _login(
    portal: AccessPortal,
    code: str,
    *,
    client: str = "203.0.113.8",
    extra_headers: dict[str, str] | None = None,
) -> str:
    body = urlencode({"code": code}).encode()
    status, headers, _ = _request(
        portal,
        "POST",
        ACCESS_PATH,
        body=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Content-Length": str(len(body)),
            "CF-Connecting-IP": client,
            **(extra_headers or {}),
        },
    )
    assert status == 303
    cookie = headers["Set-Cookie"]
    assert "HttpOnly" in cookie
    assert "Secure" in cookie
    assert "SameSite=Strict" in cookie
    return cookie.split(";", 1)[0]


def test_portal_binds_loopback_hashes_code_and_proxies_only_selected_port(backend):
    code = "ABCD2345"
    portal = AccessPortal(backend.server_address[1])
    try:
        snapshot = portal.start(code)

        assert snapshot.local_url.startswith("http://127.0.0.1:")
        assert code not in repr(portal)
        assert code.encode() not in portal._code_hash
        assert not hasattr(portal, "access_code")

        status, headers, payload = _request(portal, "GET", "/private")
        assert status == 200
        assert b"Code d" in payload
        assert code.encode() not in payload
        assert headers["Cache-Control"] == "no-store"

        cookie = _login(portal, code)
        status, proxied_headers, payload = _request(
            portal,
            "GET",
            "/hello?name=Alex",
            headers={
                "Cookie": f"{cookie}; app_cookie=kept",
                "Host": "public.example",
            },
        )
        assert status == 200
        assert b"GET /hello?name=Alex" in payload
        assert f"host=127.0.0.1:{backend.server_address[1]}".encode() in payload
        assert b"app_cookie=kept" in payload
        assert SESSION_COOKIE.encode() not in payload
        assert proxied_headers["Cache-Control"] == "no-store"
        assert proxied_headers["Cloudflare-CDN-Cache-Control"] == "no-store"
        assert "X-ServerPilot-Token" not in proxied_headers
        assert "Set-Cookie" not in proxied_headers

        status, _, _ = _request(portal, "CONNECT", "example.com:443")
        assert status == 405
        status, _, _ = _request(
            portal,
            "GET",
            "http://example.com/elsewhere",
            headers={"Cookie": cookie},
        )
        assert status == 400

        post_body = b'{"serverpilot":true}'
        status, _, payload = _request(
            portal,
            "POST",
            "/api",
            body=post_body,
            headers={
                "Cookie": cookie,
                "Content-Type": "application/json",
                "Content-Length": str(len(post_body)),
            },
        )
        assert status == 201
        assert payload == post_body

        status, _, _ = _request(
            portal,
            "POST",
            "/api",
            body=post_body,
            headers={
                "Cookie": cookie,
                "Content-Type": "application/json",
                "Content-Length": str(len(post_body)),
                "Host": "public.example",
                "Origin": "https://hostile.example",
            },
        )
        assert status == 403

        status, headers, _ = _request(
            portal,
            "GET",
            "/redirect",
            headers={"Cookie": cookie},
        )
        assert status == 302
        assert headers["Location"] == "/destination"
    finally:
        portal.stop()


def test_portal_can_share_without_code_and_tracks_one_public_visitor(backend):
    portal = AccessPortal(backend.server_address[1])
    try:
        snapshot = portal.start(None)

        assert snapshot.requires_access_code is False
        assert portal.requires_access_code is False
        status, _, payload = _request(
            portal,
            "GET",
            "/public",
            headers={"CF-Connecting-IP": "203.0.113.10"},
        )
        assert status == 200
        assert b"GET /public" in payload

        status, headers, _ = _request(portal, "GET", ACCESS_PATH)
        assert status == 303
        assert headers["Location"] == "/"

        _request(
            portal,
            "GET",
            "/second-resource",
            headers={"CF-Connecting-IP": "203.0.113.10"},
        )
        assert portal.snapshot().visitor_count == 1
    finally:
        portal.stop()


def test_protected_activity_is_anonymous_coarse_and_becomes_inactive(backend):
    wall_clock = [1_000.0]
    monotonic_clock = [500.0]
    portal = AccessPortal(
        backend.server_address[1],
        clock=lambda: wall_clock[0],
        monotonic=lambda: monotonic_clock[0],
    )
    user_agent = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 Chrome/126.0 Safari/537.36"
    )
    try:
        portal.start("SAFE2345")
        cookie = _login(
            portal,
            "SAFE2345",
            client="198.51.100.24",
            extra_headers={"User-Agent": user_agent, "CF-IPCountry": "FR"},
        )
        status, _, _ = _request(
            portal,
            "GET",
            "/dashboard",
            headers={"Cookie": cookie, "User-Agent": user_agent},
        )
        assert status == 200

        snapshot = portal.snapshot()
        assert snapshot.visitor_count == 1
        assert snapshot.active_session_count == 1
        assert snapshot.request_count == 1
        assert len(snapshot.sessions) == 1
        session = snapshot.sessions[0]
        assert session.session_id == "Session 1"
        assert session.device == "Ordinateur"
        assert session.browser == "Chrome"
        assert session.operating_system == "macOS"
        assert session.country == "FR"
        assert session.request_count == 1
        serialized = repr(snapshot)
        assert "198.51.100.24" not in serialized
        assert user_agent not in serialized
        assert cookie not in serialized

        wall_clock[0] += 59
        monotonic_clock[0] += 59
        assert portal.snapshot().sessions[0].active is True
        wall_clock[0] += 1
        monotonic_clock[0] += 1
        inactive = portal.snapshot()
        assert inactive.active_session_count == 0
        assert inactive.sessions[0].active is False
    finally:
        portal.stop()


def test_public_activity_groups_same_browser_and_counts_requests(backend):
    portal = AccessPortal(backend.server_address[1])
    headers = {
        "CF-Connecting-IP": "203.0.113.40",
        "User-Agent": "Mozilla/5.0 (iPhone) AppleWebKit/605.1 Safari/604.1",
        "CF-IPCountry": "CA",
    }
    try:
        portal.start(None)
        assert _request(portal, "GET", "/", headers=headers)[0] == 200
        assert _request(portal, "GET", "/style.css", headers=headers)[0] == 200

        snapshot = portal.snapshot()
        assert snapshot.visitor_count == 1
        assert snapshot.request_count == 2
        assert snapshot.sessions[0].request_count == 2
        assert snapshot.sessions[0].device == "Téléphone"
        assert snapshot.sessions[0].browser == "Safari"
        assert snapshot.sessions[0].operating_system == "iOS"
        assert snapshot.sessions[0].country == "CA"

        other_browser = {**headers, "User-Agent": "Mozilla/5.0 Firefox/128.0"}
        assert _request(portal, "GET", "/other", headers=other_browser)[0] == 200
        assert portal.snapshot().visitor_count == 2
    finally:
        portal.stop()


def test_portal_extends_existing_deadline_without_restarting(backend):
    wall_clock = [1_000.0]
    portal = AccessPortal(
        backend.server_address[1],
        expires_at=1_300.0,
        clock=lambda: wall_clock[0],
    )
    try:
        started = portal.start("SAFE2345")
        generation = portal._verify_code("SAFE2345")
        assert generation is not None
        token = portal._create_session(generation)
        assert token is not None
        extended = portal.extend_duration(60 * 60)

        assert extended.local_url == started.local_url
        assert extended.expires_at == "1970-01-01T01:21:40+00:00"
        assert portal._session_generation(token) == generation
        with pytest.raises(RemoteShareError, match="sept jours"):
            portal.extend_duration(7 * 24 * 60 * 60)
        wall_clock[0] = 4_900.0
        with pytest.raises(RemoteShareError, match="déjà expiré"):
            portal.extend_duration(60 * 60)
    finally:
        portal.stop()


def test_activity_limit_never_invalidates_authenticated_sessions(backend):
    portal = AccessPortal(backend.server_address[1])
    try:
        portal.start("SAFE2345")
        generation = portal._verify_code("SAFE2345")
        assert generation is not None
        tokens = [portal._create_session(generation) for _ in range(101)]

        assert all(tokens)
        assert portal._session_generation(str(tokens[0])) == generation
        snapshot = portal.snapshot()
        assert snapshot.visitor_count == 101
        assert len(snapshot.sessions) == 100
    finally:
        portal.stop()


def test_portal_rejects_non_finite_duration(backend):
    portal = AccessPortal(backend.server_address[1])
    try:
        portal.start(None)
        with pytest.raises(RemoteShareError, match="invalide"):
            portal.set_duration(float("nan"))
        with pytest.raises(RemoteShareError, match="invalide"):
            portal.extend_duration(float("inf"))
    finally:
        portal.stop()


def test_rotation_invalidates_old_sessions_and_never_returns_code_in_snapshot(backend):
    portal = AccessPortal(backend.server_address[1])
    try:
        portal.start("FIRST234")
        old_cookie = _login(portal, "FIRST234")
        new_code = portal.rotate_code("SECOND34")
        assert new_code == "SECOND34"

        status, _, payload = _request(
            portal,
            "GET",
            "/",
            headers={"Cookie": old_cookie},
        )
        assert status == 200
        assert b"Code d" in payload

        wrong_body = urlencode({"code": "FIRST234"}).encode()
        status, _, payload = _request(
            portal,
            "POST",
            ACCESS_PATH,
            body=wrong_body,
            headers={"Content-Length": str(len(wrong_body))},
        )
        assert status == 401
        assert b"incorrect" in payload

        new_cookie = _login(portal, "SECOND34")
        status, _, payload = _request(
            portal,
            "GET",
            "/ok",
            headers={"Cookie": new_cookie},
        )
        assert status == 200
        assert b"GET /ok" in payload
        assert not hasattr(portal.snapshot(), "access_code")
    finally:
        portal.stop()


def test_rotation_cannot_create_session_from_code_verified_before_rotation(backend):
    portal = AccessPortal(backend.server_address[1])
    try:
        portal.start("FIRST234")
        generation = portal._verify_code("FIRST234")
        assert generation is not None

        portal.rotate_code("SECOND34")

        assert portal._create_session(generation) is None
        assert portal.snapshot().visitor_count == 0
    finally:
        portal.stop()


def test_rate_limit_is_per_forwarded_visitor_and_recovers_after_window(backend):
    monotonic = [100.0]
    portal = AccessPortal(
        backend.server_address[1],
        rate_limit_attempts=2,
        rate_limit_window=30,
        monotonic=lambda: monotonic[0],
    )
    try:
        portal.start("RIGHT234")
        body = urlencode({"code": "WRONG234"}).encode()
        headers = {
            "Content-Length": str(len(body)),
            "CF-Connecting-IP": "198.51.100.20",
        }
        assert _request(portal, "POST", ACCESS_PATH, body=body, headers=headers)[0] == 401
        assert _request(portal, "POST", ACCESS_PATH, body=body, headers=headers)[0] == 401
        status, response_headers, payload = _request(
            portal,
            "POST",
            ACCESS_PATH,
            body=body,
            headers=headers,
        )
        assert status == 429
        assert response_headers["Retry-After"] == "30"
        assert b"temporairement" in payload

        other_headers = {
            **headers,
            "CF-Connecting-IP": "198.51.100.21",
        }
        assert (
            _request(
                portal,
                "POST",
                ACCESS_PATH,
                body=body,
                headers=other_headers,
            )[0]
            == 401
        )

        monotonic[0] += 31
        correct = urlencode({"code": "RIGHT234"}).encode()
        headers["Content-Length"] = str(len(correct))
        assert (
            _request(
                portal,
                "POST",
                ACCESS_PATH,
                body=correct,
                headers=headers,
            )[0]
            == 303
        )
    finally:
        portal.stop()


def test_expiration_blocks_existing_session_and_clears_it(backend):
    wall_clock = [1_000.0]
    portal = AccessPortal(
        backend.server_address[1],
        expires_at=1_010.0,
        clock=lambda: wall_clock[0],
    )
    try:
        portal.start("TIME2345")
        cookie = _login(portal, "TIME2345")
        assert portal.snapshot().visitor_count == 1
        wall_clock[0] = 1_011.0

        status, _, payload = _request(
            portal,
            "GET",
            "/",
            headers={"Cookie": cookie},
        )
        assert status == 410
        assert b"expir" in payload
        assert portal._sessions == {}
    finally:
        portal.stop()


class _FakeProcess:
    def __init__(self, output: str, *, resistant: bool = False):
        self.stdout = StringIO(output)
        self.pid = None
        self.returncode = None
        self.resistant = resistant
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        if not self.resistant:
            self.returncode = -15

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        if self.returncode is None:
            raise __import__("subprocess").TimeoutExpired("cloudflared", timeout)
        return self.returncode


def test_cloudflared_uses_argv_without_shell_parses_url_and_stops_resistant_process():
    captured = {}
    process = _FakeProcess(
        "info starting\nhttps://Silver-Tree.trycloudflare.com ready\n"
        "Registered tunnel connection\n",
        resistant=True,
    )

    def popen(arguments, **kwargs):
        captured["arguments"] = arguments
        captured["kwargs"] = kwargs
        return process

    tunnel = CloudflaredTunnel(
        executable="/tools/cloudflared",
        popen_factory=popen,
        startup_timeout=0.5,
        stop_timeout=0.01,
        readiness_delay=0,
    )
    assert (
        tunnel.start("http://127.0.0.1:4312")
        == "https://silver-tree.trycloudflare.com"
    )
    assert captured["arguments"] == [
        "/tools/cloudflared",
        "tunnel",
        "--no-autoupdate",
        "--url",
        "http://127.0.0.1:4312",
    ]
    assert captured["kwargs"]["shell"] is False
    assert captured["kwargs"]["start_new_session"] is True

    tunnel.stop()
    assert process.terminated is True
    assert process.killed is True
    assert tunnel.public_url == ""


def test_cloudflared_rejects_non_loopback_targets_and_missing_public_url():
    tunnel = CloudflaredTunnel(executable="/tools/cloudflared")
    with pytest.raises(TunnelStartError, match="uniquement"):
        tunnel.start("http://192.168.1.20:4174")

    process = _FakeProcess("no public URL\n")
    process.returncode = 1
    tunnel = CloudflaredTunnel(
        executable="/tools/cloudflared",
        popen_factory=lambda *args, **kwargs: process,
        startup_timeout=0.1,
    )
    with pytest.raises(TunnelStartError, match="lien HTTPS"):
        tunnel.start("http://127.0.0.1:4174")


class _FakeTunnel:
    sequence = 0

    def __init__(self):
        type(self).sequence += 1
        self.public_url = ""
        self.stopped = False

    def start(self, local_url):
        assert local_url.startswith("http://127.0.0.1:")
        self.public_url = (
            f"https://share-{type(self).sequence}.trycloudflare.com"
        )
        return self.public_url

    def stop(self):
        self.stopped = True
        self.public_url = ""


def test_manager_supports_multiple_shares_rotation_sync_and_redacted_credentials(
    backend,
):
    second_backend = ThreadingHTTPServer(("127.0.0.1", 0), _BackendHandler)
    second_thread = threading.Thread(target=second_backend.serve_forever, daemon=True)
    second_thread.start()
    manager = RemoteShareManager(
        tunnel_factory=_FakeTunnel,
        monitor_interval=0.02,
    )
    events = []
    manager.add_listener(lambda server_id, state: events.append((server_id, state)))
    first = SimpleNamespace(
        id="server-1",
        port=backend.server_address[1],
        status="running",
    )
    second = SimpleNamespace(
        id="server-2",
        port=second_backend.server_address[1],
        status="running",
    )
    try:
        first_credentials = manager.start(first, duration_seconds=None)
        second_credentials = manager.start(second, duration_seconds=60)

        assert len(manager.shares) == 2
        assert first_credentials.access_code not in repr(first_credentials)
        assert "redacted" in repr(first_credentials)
        assert "access_code" not in first_credentials.share.to_dict()
        assert first_credentials.share.expires_at is None
        assert second_credentials.share.expires_at is not None

        old_cookie = _login(
            manager._shares["server-1"].portal,
            first_credentials.access_code,
        )
        rotated = manager.rotate_code("server-1")
        status, _, payload = _request(
            manager._shares["server-1"].portal,
            "GET",
            "/",
            headers={"Cookie": old_cookie},
        )
        assert status == 200
        assert b"Code d" in payload
        assert rotated.access_code != first_credentials.access_code

        updated = manager.update_duration("server-1", 5 * 60)
        assert updated.public_url == first_credentials.share.public_url
        assert updated.expires_at is not None
        persistent = manager.update_duration("server-1", None)
        assert persistent.expires_at is None

        assert manager.sync_servers([first]) == ["server-2"]
        assert manager.share_for("server-2") is None
        assert manager.stop("server-1") is True
        assert manager.stop("server-1") is False
        assert manager.shares == []
        assert events[-1] == ("server-1", None)
    finally:
        manager.close()
        second_backend.shutdown()
        second_backend.server_close()
        second_thread.join(timeout=2)


def test_manager_exposes_public_share_without_generating_a_secret(backend):
    manager = RemoteShareManager(
        tunnel_factory=_FakeTunnel,
        monitor_interval=0.02,
    )
    server = SimpleNamespace(
        id="public-share",
        port=backend.server_address[1],
        status="running",
    )
    try:
        credentials = manager.start(
            server,
            duration_seconds=2 * 60 * 60,
            require_access_code=False,
        )

        assert credentials.access_code == ""
        assert credentials.share.requires_access_code is False
        assert credentials.share.expires_at is not None
    finally:
        manager.close()


def test_manager_rejects_share_duration_above_seven_days(backend):
    manager = RemoteShareManager(
        tunnel_factory=_FakeTunnel,
        monitor_interval=0.01,
    )
    server = SimpleNamespace(
        id="too-long",
        port=backend.server_address[1],
        status="running",
    )
    try:
        with pytest.raises(RemoteShareError, match="sept jours"):
            manager.start(server, duration_seconds=8 * 24 * 60 * 60)
        assert manager.shares == []
    finally:
        manager.close()


def test_manager_auto_expires_and_rejects_inactive_or_unreachable_server(backend):
    manager = RemoteShareManager(
        tunnel_factory=_FakeTunnel,
        monitor_interval=0.01,
    )
    active = SimpleNamespace(
        id="short",
        port=backend.server_address[1],
        status="running",
    )
    try:
        manager.start(active, duration_seconds=0.03)
        deadline = time.time() + 1
        while manager.share_for("short") is not None and time.time() < deadline:
            time.sleep(0.01)
        assert manager.share_for("short") is None

        with pytest.raises(RemoteShareError, match="actif"):
            manager.start(
                SimpleNamespace(
                    id="stopped",
                    port=backend.server_address[1],
                    status="stopped",
                )
            )
        with pytest.raises(RemoteShareError, match="répond pas"):
            manager.start(
                SimpleNamespace(id="missing", port=9, status="running")
            )
    finally:
        manager.close()


def test_manager_rejects_server_that_is_not_owned_and_closes_stopped_share(backend):
    manager = RemoteShareManager(
        tunnel_factory=_FakeTunnel,
        server_validator=lambda server: server.id != "foreign",
        monitor_interval=0.01,
    )
    owned = SimpleNamespace(
        id="owned",
        port=backend.server_address[1],
        status="running",
    )
    try:
        with pytest.raises(RemoteShareError, match="appartient plus"):
            manager.start(
                SimpleNamespace(
                    id="foreign",
                    port=backend.server_address[1],
                    status="running",
                )
            )

        manager.start(owned)
        owned.status = "stopped"
        assert manager.sync_servers([owned]) == ["owned"]
        assert manager.share_for("owned") is None
    finally:
        manager.close()


def test_close_during_share_creation_cancels_tunnel_and_leaves_no_share(backend):
    started = threading.Event()
    stopped = threading.Event()

    class BlockingTunnel:
        public_url = ""

        @property
        def is_running(self):
            return not stopped.is_set()

        def start(self, local_url, *, cancel_requested):
            started.set()
            while not cancel_requested():
                time.sleep(0.005)
            raise RemoteShareError("annulé")

        def stop(self):
            stopped.set()

    manager = RemoteShareManager(
        tunnel_factory=BlockingTunnel,
        monitor_interval=0.01,
    )
    server = SimpleNamespace(
        id="closing",
        port=backend.server_address[1],
        status="running",
    )
    errors = []
    creation = threading.Thread(
        target=lambda: _capture_error(
            errors,
            lambda: manager.start(server, cancel_requested=lambda: False),
        ),
        daemon=True,
    )
    creation.start()
    assert started.wait(timeout=1)

    manager.close()
    creation.join(timeout=2)

    assert not creation.is_alive()
    assert errors and isinstance(errors[0], RemoteShareError)
    assert stopped.is_set()
    assert manager.shares == []


def _capture_error(errors, operation):
    try:
        operation()
    except Exception as exc:
        errors.append(exc)


def test_websocket_upgrade_is_authenticated_and_relayed():
    ready = threading.Event()
    stopped = threading.Event()
    backend_socket = socket.socket()
    backend_socket.bind(("127.0.0.1", 0))
    backend_socket.listen(1)
    backend_port = backend_socket.getsockname()[1]

    def websocket_backend():
        ready.set()
        connection, _ = backend_socket.accept()
        try:
            request = b""
            while b"\r\n\r\n" not in request:
                request += connection.recv(4096)
            connection.sendall(
                b"HTTP/1.1 101 Switching Protocols\r\n"
                b"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                b"X-ServerPilot-Token: internal-secret\r\n"
                + f"Set-Cookie: {SESSION_COOKIE}=upstream-secret\r\n".encode()
                + b"\r\n"
            )
            payload = connection.recv(1024)
            connection.sendall(payload)
        finally:
            connection.close()
            backend_socket.close()
            stopped.set()

    backend_thread = threading.Thread(target=websocket_backend, daemon=True)
    backend_thread.start()
    ready.wait(1)
    portal = AccessPortal(backend_port)
    try:
        portal.start("SOCKET23")
        cookie = _login(portal, "SOCKET23")
        portal_port = int(portal.local_url.rsplit(":", 1)[1])
        client = socket.create_connection(("127.0.0.1", portal_port), timeout=3)
        client.sendall(
            (
                "GET /socket HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{portal_port}\r\n"
                "Connection: Upgrade\r\n"
                "Upgrade: websocket\r\n"
                "Sec-WebSocket-Key: test\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                f"Cookie: {cookie}\r\n\r\n"
            ).encode()
        )
        handshake = b""
        while b"\r\n\r\n" not in handshake:
            handshake += client.recv(4096)
        assert b"101 Switching Protocols" in handshake
        assert b"internal-secret" not in handshake
        assert SESSION_COOKIE.encode() not in handshake
        client.sendall(b"websocket-payload")
        assert client.recv(1024) == b"websocket-payload"
        client.close()
        assert stopped.wait(1)
    finally:
        portal.stop()
        backend_thread.join(timeout=2)
