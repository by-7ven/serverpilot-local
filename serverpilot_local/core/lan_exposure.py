"""Temporary, explicit TCP relays for previews on the local network."""

from __future__ import annotations

from dataclasses import dataclass
import select
import socket
import socketserver
import threading
import time
from typing import Any

from .networking import discover_lan_ipv4, lan_url


class LanExposureError(RuntimeError):
    pass


@dataclass(frozen=True)
class LanExposure:
    server_id: str
    address: str
    port: int
    url: str
    target_port: int = 0


class _RelayServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 32

    def __init__(self, server_address: tuple[str, int], target_port: int):
        self.target_port = int(target_port)
        self.stop_event = threading.Event()
        self.serve_ready = threading.Event()
        self.connection_slots = threading.BoundedSemaphore(32)
        super().__init__(server_address, _RelayHandler)

    def serve_forever(self, poll_interval: float = 0.2) -> None:
        self.serve_ready.set()
        super().serve_forever(poll_interval=poll_interval)

    def server_close(self) -> None:
        self.stop_event.set()
        super().server_close()


class _RelayHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        relay = self.server
        if not relay.connection_slots.acquire(blocking=False):
            return
        try:
            upstream = socket.create_connection(
                ("127.0.0.1", int(relay.target_port)), timeout=2.0
            )
        except OSError:
            relay.connection_slots.release()
            return
        client = self.request
        client.setblocking(False)
        upstream.setblocking(False)
        sockets = (client, upstream)
        readable = set(sockets)
        buffers = {client: bytearray(), upstream: bytearray()}
        pending_shutdown: set[socket.socket] = set()
        last_activity = time.monotonic()
        try:
            while not relay.stop_event.is_set():
                if time.monotonic() - last_activity > 30.0:
                    return
                read_candidates = [
                    source
                    for source in readable
                    if len(buffers[upstream if source is client else client]) < 256 * 1024
                ]
                write_candidates = [destination for destination in sockets if buffers[destination]]
                ready_read, ready_write, exceptional = select.select(
                    read_candidates, write_candidates, sockets, 0.25
                )
                if exceptional:
                    return
                for source in ready_read:
                    try:
                        chunk = source.recv(64 * 1024)
                    except BlockingIOError:
                        continue
                    except (ConnectionResetError, OSError):
                        return
                    if not chunk:
                        readable.discard(source)
                        pending_shutdown.add(upstream if source is client else client)
                        continue
                    buffers[upstream if source is client else client].extend(chunk)
                    last_activity = time.monotonic()
                for destination in ready_write:
                    try:
                        sent = destination.send(buffers[destination])
                    except BlockingIOError:
                        continue
                    except OSError:
                        return
                    if sent <= 0:
                        return
                    del buffers[destination][:sent]
                    last_activity = time.monotonic()
                for destination in list(pending_shutdown):
                    if buffers[destination]:
                        continue
                    try:
                        destination.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    pending_shutdown.discard(destination)
                if not readable and not any(buffers.values()):
                    return
        finally:
            try:
                upstream.close()
            except OSError:
                pass
            relay.connection_slots.release()


class LanExposureManager:
    """Own temporary relays without persisting or restoring them."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._lifecycle_lock = threading.RLock()
        self._relays: dict[str, tuple[_RelayServer, threading.Thread, LanExposure]] = {}

    @property
    def exposures(self) -> list[LanExposure]:
        with self._lock:
            return [entry[2] for entry in self._relays.values()]

    def exposure_for(self, server_id: str) -> LanExposure | None:
        with self._lock:
            entry = self._relays.get(str(server_id))
            return entry[2] if entry else None

    def start(self, server: Any, address: str | None = None) -> LanExposure:
        with self._lifecycle_lock:
            return self._start_locked(server, address)

    def _start_locked(self, server: Any, address: str | None) -> LanExposure:
        server_id = str(getattr(server, "id", "") or "").strip()
        port = int(getattr(server, "port", 0) or 0)
        if not server_id or not 1024 <= port <= 65535:
            raise LanExposureError("Le serveur selectionne n'est pas partageable.")
        if str(getattr(server, "server_type", "") or "") == "development-server":
            raise LanExposureError(
                "L'aperçu téléphone des serveurs de développement n'est pas encore "
                "validé dans cette version."
            )
        selected_address = address or discover_lan_ipv4()
        if not selected_address:
            raise LanExposureError(
                "Aucune adresse Wi-Fi privee n'a ete trouvee sur ce Mac."
            )
        try:
            lan_url(selected_address, port)
        except ValueError as exc:
            raise LanExposureError(str(exc)) from exc
        existing = self.exposure_for(server_id)
        if existing is not None:
            if (
                existing.address == selected_address
                and (existing.target_port or existing.port) == port
            ):
                return existing
            self.stop(server_id)
        try:
            relay = _RelayServer((selected_address, port), port)
        except OSError:
            try:
                relay = _RelayServer((selected_address, 0), port)
            except OSError as exc:
                raise LanExposureError(
                    "Le partage n'a pas pu s'ouvrir sur le réseau local. "
                    "Vérifiez le pare-feu et les autorisations réseau."
                ) from exc
        published_port = int(getattr(relay, "server_address", ("", port))[1])
        url = lan_url(selected_address, published_port)
        thread = threading.Thread(
            target=relay.serve_forever,
            kwargs={"poll_interval": 0.2},
            name=f"serverpilot-lan-{server_id[:8]}",
            daemon=True,
        )
        exposure = LanExposure(
            server_id,
            selected_address,
            published_port,
            url,
            target_port=port,
        )
        try:
            thread.start()
        except BaseException:
            relay.server_close()
            raise
        ready = getattr(relay, "serve_ready", None)
        if ready is not None and not ready.wait(timeout=1.0):
            relay.server_close()
            raise LanExposureError("Le service de partage local n'a pas démarré.")
        with self._lock:
            self._relays[server_id] = (relay, thread, exposure)
        return exposure

    def stop(self, server_id: str) -> bool:
        with self._lifecycle_lock:
            with self._lock:
                entry = self._relays.pop(str(server_id), None)
            if entry is None:
                return False
            relay, thread, _ = entry
            ready = getattr(relay, "serve_ready", None)
            if thread.is_alive() and (ready is None or ready.is_set()):
                relay.shutdown()
            relay.server_close()
            thread.join(timeout=1.5)
            return True

    def stop_all(self) -> None:
        with self._lock:
            server_ids = list(self._relays)
        for server_id in server_ids:
            self.stop(server_id)

    def stop_stale_network_exposures(self) -> list[str]:
        """Stop relays that no longer match the Mac's current private address."""
        with self._lock:
            entries = [(server_id, entry[2]) for server_id, entry in self._relays.items()]
        if not entries:
            return []
        current_address = discover_lan_ipv4()
        stale_ids = [
            server_id
            for server_id, exposure in entries
            if exposure.address != current_address
        ]
        for server_id in stale_ids:
            self.stop(server_id)
        return stale_ids
