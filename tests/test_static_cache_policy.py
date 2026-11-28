import http.client
import os
import threading
from contextlib import contextmanager
from functools import partial
from pathlib import Path

import pytest

from serverpilot_local import __version__
from serverpilot_local.app import QuietStaticHandler


NO_CACHE_HEADERS = {
    "cache-control": "no-store, no-cache, must-revalidate",
    "pragma": "no-cache",
    "expires": "0",
}


@contextmanager
def static_server(
    directory: Path,
    *,
    port: int = 0,
    token: str = "",
    spa_fallback: bool = False,
):
    from http.server import ThreadingHTTPServer

    handler = partial(QuietStaticHandler, directory=str(directory))
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    server.serverpilot_token = token
    server.serverpilot_spa_fallback = spa_fallback
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield int(server.server_address[1])
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def request(
    port: int,
    path: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        body = response.read()
        response_headers = {
            key.lower(): value for key, value in response.getheaders()
        }
        return response.status, response_headers, body
    finally:
        connection.close()


def assert_no_cache(headers: dict[str, str]) -> None:
    for name, value in NO_CACHE_HEADERS.items():
        assert headers[name] == value


def write_site(root: Path, label: str) -> dict[str, bytes]:
    assets = root / "assets"
    assets.mkdir(parents=True)
    files = {
        "/index.html": f"<h1>{label}</h1>".encode(),
        "/assets/site.css": f"body::before {{ content: '{label}'; }}".encode(),
        "/assets/site.js": f"window.project = '{label}';".encode(),
        "/assets/logo.png": f"PNG-{label}".encode(),
    }
    for path, content in files.items():
        (root / path.removeprefix("/")).write_bytes(content)
    return files


def test_all_static_responses_disable_cache_and_preserve_existing_guards(
    tmp_path: Path,
) -> None:
    site = tmp_path / "site"
    files = write_site(site, "CURRENT")
    (site / ".env").write_text("SECRET=hidden", encoding="utf-8")
    (site / ".git").mkdir()
    (site / ".git" / "config").write_text("SECRET=git", encoding="utf-8")

    with static_server(
        site,
        token="serverpilot-test-token",
        spa_fallback=True,
    ) as port:
        for path, expected in files.items():
            request_headers = (
                {"Accept": "text/html", "Sec-Fetch-Dest": "document"}
                if path == "/index.html"
                else None
            )
            status, headers, body = request(port, path, headers=request_headers)
            assert status == 200
            assert body == expected
            assert_no_cache(headers)
            assert headers["x-serverpilot-token"] == "serverpilot-test-token"
            assert headers["x-content-type-options"] == "nosniff"
            assert headers["server"].startswith(f"ServerPilotLocal/{__version__}")
            assert "clear-site-data" not in headers

        status, headers, body = request(port, "/assets/site.js", method="HEAD")
        assert status == 200
        assert body == b""
        assert_no_cache(headers)

        status, headers, body = request(
            port,
            "/dashboard/settings",
            headers={"Accept": "text/html"},
        )
        assert status == 200
        assert body == files["/index.html"]
        assert_no_cache(headers)
        assert "clear-site-data" not in headers

        for path in (
            "/missing.js",
            "/.env",
            "/%2eenv",
            "/.git/config",
            "/%2egit/config",
        ):
            status, headers, body = request(port, path)
            assert status == 404
            assert b"SECRET=hidden" not in body
            assert_no_cache(headers)


@pytest.mark.parametrize(
    "conditional_headers",
    [
        {"If-Modified-Since": "validator-from-an-earlier-response"},
        {
            "If-Modified-Since": "validator-from-an-earlier-response",
            "If-None-Match": '"validator-from-an-earlier-response"',
        },
    ],
)
def test_conditional_validators_are_ignored(
    tmp_path: Path,
    conditional_headers: dict[str, str],
) -> None:
    site = tmp_path / "site"
    files = write_site(site, "LATEST")
    resource = site / "assets" / "site.js"
    os.utime(resource, (1_700_000_000, 1_700_000_000))

    with static_server(site) as port:
        _, initial_headers, _ = request(port, "/assets/site.js")
        headers = dict(conditional_headers)
        if "If-Modified-Since" in headers:
            headers["If-Modified-Since"] = initial_headers["last-modified"]

        status, response_headers, body = request(
            port,
            "/assets/site.js",
            headers=headers,
        )

    assert status == 200
    assert body == files["/assets/site.js"]
    assert_no_cache(response_headers)


def test_reusing_a_port_returns_only_the_second_projects_files(tmp_path: Path) -> None:
    project_a = tmp_path / "project-a"
    project_b = tmp_path / "project-b"
    files_a = write_site(project_a, "PROJECT-A")
    files_b = write_site(project_b, "PROJECT-B")
    shared_mtime = 1_700_000_000
    for root in (project_a, project_b):
        for file_path in root.rglob("*"):
            if file_path.is_file():
                os.utime(file_path, (shared_mtime, shared_mtime))

    validators: dict[str, str] = {}
    with static_server(project_a) as port:
        for path, expected in files_a.items():
            status, headers, body = request(port, path)
            assert status == 200
            assert body == expected
            validators[path] = headers["last-modified"]

    with static_server(project_b, port=port):
        for path, expected in files_b.items():
            status, headers, body = request(
                port,
                path,
                headers={
                    "If-Modified-Since": validators[path],
                    "If-None-Match": '"project-a-validator"',
                },
            )
            assert status == 200
            assert body == expected
            assert b"PROJECT-A" not in body
            assert_no_cache(headers)
