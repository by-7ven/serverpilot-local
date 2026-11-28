from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
from types import SimpleNamespace
from urllib.request import ProxyHandler, build_opener

import pytest

import serverpilot_local.core.lan_exposure as module
from serverpilot_local.core.lan_exposure import LanExposureError, LanExposureManager
from serverpilot_local.core.networking import discover_lan_ipv4


class FakeRelay:
    def __init__(self, server_address, target_port):
        self.server_address = server_address
        self.target_port = target_port
        self.closed = False

    def serve_forever(self, poll_interval=0.2):
        return None

    def shutdown(self):
        return None

    def server_close(self):
        self.closed = True


def test_lan_exposure_is_explicit_temporary_and_not_persisted(monkeypatch) -> None:
    monkeypatch.setattr(module, "_RelayServer", FakeRelay)
    manager = LanExposureManager()
    server = SimpleNamespace(id="server-1", port=4174)

    exposure = manager.start(server, address="192.168.1.25")

    assert exposure.url == "http://192.168.1.25:4174"
    assert manager.exposure_for("server-1") == exposure
    assert manager.start(server, address="192.168.1.25") == exposure
    assert manager.stop("server-1") is True
    assert manager.exposure_for("server-1") is None
    assert manager.stop("server-1") is False


def test_lan_exposure_rejects_missing_or_unsafe_network(monkeypatch) -> None:
    manager = LanExposureManager()
    with pytest.raises(LanExposureError, match="partageable"):
        manager.start(SimpleNamespace(id="", port=4174), address="192.168.1.2")

    monkeypatch.setattr(module, "discover_lan_ipv4", lambda: None)
    with pytest.raises(LanExposureError, match="Aucune adresse"):
        manager.start(SimpleNamespace(id="server-2", port=4174))

    with pytest.raises(LanExposureError, match="IPv4 privée"):
        manager.start(SimpleNamespace(id="server-3", port=4174), address="8.8.8.8")

    with pytest.raises(LanExposureError, match="développement"):
        manager.start(
            SimpleNamespace(
                id="server-4",
                port=4174,
                server_type="development-server",
            ),
            address="192.168.1.2",
        )


def test_lan_exposure_stops_when_private_address_changes(monkeypatch) -> None:
    monkeypatch.setattr(module, "_RelayServer", FakeRelay)
    manager = LanExposureManager()
    manager.start(SimpleNamespace(id="server-1", port=4174), address="192.168.1.25")
    monkeypatch.setattr(module, "discover_lan_ipv4", lambda: "192.168.1.99")

    assert manager.stop_stale_network_exposures() == ["server-1"]
    assert manager.exposures == []


def test_real_relay_forwards_a_large_http_response() -> None:
    address = discover_lan_ipv4()
    if address is None:
        pytest.skip("Aucune adresse reseau locale pour le test du relais.")

    payload = b"serverpilot-v08-" * 65_536

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format, *args):
            return None

    backend = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = int(backend.server_address[1])
    thread = threading.Thread(target=backend.serve_forever, daemon=True)
    thread.start()
    manager = LanExposureManager()
    try:
        exposure = manager.start(SimpleNamespace(id="real", port=port), address=address)
        opener = build_opener(ProxyHandler({}))
        with opener.open(exposure.url, timeout=5) as response:
            assert response.read() == payload
    finally:
        manager.stop_all()
        backend.shutdown()
        backend.server_close()
        thread.join(timeout=2)


def test_lan_exposure_selects_an_alternate_public_port(monkeypatch) -> None:
    class AlternateRelay(FakeRelay):
        def __init__(self, server_address, target_port):
            if server_address[1] != 0:
                raise OSError("busy")
            super().__init__((server_address[0], 54321), target_port)

    monkeypatch.setattr(module, "_RelayServer", AlternateRelay)
    manager = LanExposureManager()
    exposure = manager.start(
        SimpleNamespace(id="alternate", port=4174),
        address="192.168.1.25",
    )

    assert exposure.port == 54321
    assert exposure.target_port == 4174
    assert exposure.url == "http://192.168.1.25:54321"
    assert manager.start(
        SimpleNamespace(id="alternate", port=4174),
        address="192.168.1.25",
    ) == exposure
    manager.stop_all()
