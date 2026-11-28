"""Private Unix-socket bridge between Codex commands and the running app."""

from __future__ import annotations

import json
import errno
import hashlib
import os
from pathlib import Path
import socket
import socketserver
import stat
import threading
from typing import Any
import uuid

from .codex_protocol import (
    CodexService,
    EXIT_INTERNAL,
    EXIT_USAGE,
    error_response,
)


MAX_MESSAGE_BYTES = 128 * 1024
SOCKET_FILENAME = "codex-v1.sock"
MAX_UNIX_PATH_BYTES = 100


class CodexBridgeError(RuntimeError):
    def __init__(self, message: str, *, os_error: int | None = None):
        super().__init__(message)
        self.os_error = os_error


def bridge_socket_path(data_directory: str | Path) -> Path:
    return _safe_socket_path(
        Path(data_directory).expanduser().resolve() / SOCKET_FILENAME
    )


def _safe_socket_path(path: str | Path) -> Path:
    desired = Path(path).expanduser().resolve()
    if len(os.fsencode(desired)) <= MAX_UNIX_PATH_BYTES:
        return desired
    digest = hashlib.sha256(os.fsencode(desired)).hexdigest()[:16]
    return Path("/private/tmp") / f"serverpilot-{os.getuid()}" / f"{digest}.sock"


class _BridgeServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    allow_reuse_address = False
    daemon_threads = True
    block_on_close = False

    def __init__(self, path: str, service: CodexService):
        self.service = service
        super().__init__(path, _BridgeHandler)


class _BridgeHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.request.settimeout(35)
        request_id = uuid.uuid4().hex
        command = ""
        try:
            payload = self.rfile.readline(MAX_MESSAGE_BYTES + 1)
            if not payload:
                return
            if len(payload) > MAX_MESSAGE_BYTES or not payload.endswith(b"\n"):
                response = error_response(
                    command,
                    request_id,
                    "REQUEST_TOO_LARGE",
                    "La requête Codex dépasse la taille autorisée.",
                    EXIT_USAGE,
                )
            else:
                decoded = json.loads(payload.decode("utf-8"))
                if isinstance(decoded, dict):
                    command = str(decoded.get("command") or "")
                    request_id = str(decoded.get("requestId") or request_id)
                response = self.server.service.execute(decoded)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            response = error_response(
                command,
                request_id,
                "INVALID_JSON",
                "La requête Codex n'est pas un JSON valide.",
                EXIT_USAGE,
            )
        except OSError:
            response = error_response(
                command,
                request_id,
                "BRIDGE_ERROR",
                "Le pont local n'a pas pu traiter la requête.",
                EXIT_INTERNAL,
            )
        encoded = (
            json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n"
        ).encode("utf-8")
        if len(encoded) > MAX_MESSAGE_BYTES:
            encoded = (
                json.dumps(
                    error_response(
                        command,
                        request_id,
                        "RESPONSE_TOO_LARGE",
                        "La réponse ServerPilot dépasse la taille autorisée.",
                        EXIT_INTERNAL,
                    ),
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                + "\n"
            ).encode("utf-8")
        try:
            self.wfile.write(encoded)
            self.wfile.flush()
        except OSError:
            return


class CodexBridge:
    def __init__(self, socket_path: str | Path, service: CodexService):
        self.socket_path = _safe_socket_path(socket_path)
        self.service = service
        self._server: _BridgeServer | None = None
        self._thread: threading.Thread | None = None
        self._owns_socket = False

    def start(self) -> None:
        if self._server is not None:
            return
        _ensure_private_directory(self.socket_path.parent)
        if self.socket_path.exists():
            try:
                CodexBridgeClient(self.socket_path, timeout=1.0).request(
                    {"command": "ping", "requestId": "bridge-probe"}
                )
            except CodexBridgeError as exc:
                if exc.os_error not in {errno.ENOENT, errno.ECONNREFUSED}:
                    raise CodexBridgeError(
                        "Le pont existant ne peut pas être vérifié. Il est conservé ; vérifiez les autorisations puis réessayez.",
                        os_error=exc.os_error,
                    ) from exc
                try:
                    self.socket_path.unlink()
                except FileNotFoundError:
                    pass
            else:
                raise CodexBridgeError("Un pont Codex ServerPilot est déjà actif.")
        try:
            server = _BridgeServer(str(self.socket_path), self.service)
            os.chmod(self.socket_path, 0o600)
        except OSError as exc:
            raise CodexBridgeError(
                f"Impossible de créer le pont local ServerPilot : {exc}"
            ) from exc
        self._server = server
        self._owns_socket = True
        self._thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.1},
            name="ServerPilotCodexBridge",
            daemon=True,
        )
        self._thread.start()

    def close(self) -> None:
        server = self._server
        thread = self._thread
        self._server = None
        self._thread = None
        owns_socket = self._owns_socket
        self._owns_socket = False
        prepare_shutdown = getattr(self.service, "begin_shutdown", None)
        if callable(prepare_shutdown):
            prepare_shutdown()
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)
        self._stop_servers_requested_on_quit()
        if owns_socket:
            try:
                self.socket_path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass

    def _stop_servers_requested_on_quit(self) -> None:
        store = getattr(self.service, "store", None)
        manager = getattr(self.service, "manager", None)
        if store is None or manager is None:
            return
        settings = getattr(store, "settings", {})
        if callable(settings):
            settings = settings()
        if not isinstance(settings, dict) or not bool(settings.get("stop_on_quit", True)):
            return
        stop_all = getattr(manager, "stop_all", None)
        if callable(stop_all):
            stop_all()


class CodexBridgeClient:
    def __init__(self, socket_path: str | Path, *, timeout: float = 8.0):
        self.socket_path = _safe_socket_path(socket_path)
        self.timeout = max(0.05, float(timeout))

    def request(self, request: dict[str, Any]) -> dict[str, Any]:
        encoded = (
            json.dumps(request, ensure_ascii=False, separators=(",", ":")) + "\n"
        ).encode("utf-8")
        if len(encoded) > MAX_MESSAGE_BYTES:
            raise CodexBridgeError("La requête dépasse la taille autorisée.")
        received = bytearray()
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(self.timeout)
                client.connect(str(self.socket_path))
                client.sendall(encoded)
                client.shutdown(socket.SHUT_WR)
                while b"\n" not in received:
                    chunk = client.recv(min(16_384, MAX_MESSAGE_BYTES + 1 - len(received)))
                    if not chunk:
                        break
                    received.extend(chunk)
                    if len(received) > MAX_MESSAGE_BYTES:
                        raise CodexBridgeError("La réponse dépasse la taille autorisée.")
        except (OSError, TimeoutError) as exc:
            raise CodexBridgeError(
                "L'application ServerPilot ne répond pas sur son pont local "
                f"({exc}).",
                os_error=errno.ETIMEDOUT if isinstance(exc, TimeoutError) else getattr(exc, "errno", None),
            ) from exc
        if not received or b"\n" not in received:
            raise CodexBridgeError("La réponse du pont local est incomplète.")
        try:
            response = json.loads(bytes(received).split(b"\n", 1)[0].decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CodexBridgeError("La réponse du pont local est invalide.") from exc
        if not isinstance(response, dict):
            raise CodexBridgeError("La réponse du pont local n'est pas un objet JSON.")
        return response


def _ensure_private_directory(path: Path) -> None:
    try:
        path.mkdir(parents=True, mode=0o700, exist_ok=True)
        metadata = path.lstat()
        if not stat.S_ISDIR(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
            raise CodexBridgeError("Le dossier du pont local n'est pas sûr.")
        if metadata.st_uid != os.getuid():
            raise CodexBridgeError("Le dossier du pont local appartient à un autre compte.")
        if stat.S_IMODE(metadata.st_mode) != 0o700:
            path.chmod(0o700)
            metadata = path.lstat()
        if metadata.st_uid != os.getuid() or stat.S_IMODE(metadata.st_mode) != 0o700:
            raise CodexBridgeError("Les permissions du pont local ne sont pas sûres.")
    except CodexBridgeError:
        raise
    except OSError as exc:
        raise CodexBridgeError(
            f"Impossible de sécuriser le dossier du pont local : {exc}"
        ) from exc
