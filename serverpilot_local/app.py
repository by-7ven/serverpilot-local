"""Application entry point and bundled static HTTP server."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
from tempfile import TemporaryDirectory
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from serverpilot_local import __version__


LOGGER = logging.getLogger(__name__)


class QuietStaticHandler(SimpleHTTPRequestHandler):
    """Static handler that keeps access logs useful but compact."""

    server_version = f"ServerPilotLocal/{__version__}"

    def end_headers(self) -> None:
        token = str(getattr(self.server, "serverpilot_token", ""))
        if token:
            self.send_header("X-ServerPilot-Token", token)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        super().end_headers()

    def send_head(self):
        for validator in ("If-Modified-Since", "If-None-Match"):
            if validator in self.headers:
                del self.headers[validator]
        request_path = unquote(urlsplit(self.path).path)
        parts = PurePosixPath(request_path).parts
        if any(part.startswith(".") and part not in {".", ".."} for part in parts):
            self.send_error(404, "Fichier non disponible")
            return None
        translated = Path(self.translate_path(self.path)).resolve()
        try:
            translated.relative_to(Path(self.directory).resolve())
        except ValueError:
            self.send_error(404, "Fichier non disponible")
            return None
        spa_fallback = bool(getattr(self.server, "serverpilot_spa_fallback", False))
        accepts_html = (
            "text/html" in self.headers.get("Accept", "")
            or self.headers.get("Sec-Fetch-Dest", "") == "document"
        )
        has_document = translated.is_file() or (
            translated.is_dir() and (translated / "index.html").is_file()
        )
        if (
            spa_fallback
            and accepts_html
            and not has_document
        ):
            self.path = "/index.html"
        return super().send_head()

    def list_directory(self, path):
        self.send_error(404, "Aucun fichier index.html à cette adresse")
        return None

    def log_message(self, format: str, *args: object) -> None:
        print(f"[HTTP] {self.address_string()} - {format % args}", flush=True)


def run_static_server(
    directory: str,
    port: int,
    token: str = "",
    spa_fallback: bool = False,
) -> int:
    target = Path(directory).expanduser().resolve()
    if not target.is_dir():
        print(f"Dossier introuvable : {target}", file=sys.stderr, flush=True)
        return 2
    handler = partial(QuietStaticHandler, directory=str(target))
    server = ThreadingHTTPServer(("127.0.0.1", int(port)), handler)
    server.daemon_threads = True
    server.serverpilot_token = token
    server.serverpilot_spa_fallback = spa_fallback

    def shutdown(signum, frame) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    print(f"ServerPilot sert {target} sur http://127.0.0.1:{port}", flush=True)
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def data_directory() -> Path:
    override = os.environ.get("SERVERPILOT_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    return Path.home() / "Library" / "Application Support" / "ServerPilot Local"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ServerPilot Local")
    parser.add_argument("--serve", nargs=2, metavar=("DIRECTORY", "PORT"))
    parser.add_argument("--server-id", help=argparse.SUPPRESS)
    parser.add_argument("--spa-fallback", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--supervise", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--supervisor-cwd", help=argparse.SUPPRESS)
    parser.add_argument("--supervisor-log", help=argparse.SUPPRESS)
    parser.add_argument("--supervisor-port", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--open-project", metavar="DIRECTORY")
    parser.add_argument("--codex", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    parser.add_argument("--smoke-test", action="store_true")
    parser.add_argument("supervisor_command", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    return parser


def run_gui(open_project: str | None = None, smoke_test: bool = False) -> int:
    from PySide6.QtCore import QCoreApplication, QLibraryInfo, QLocale, QTimer, QTranslator
    from PySide6.QtGui import QIcon
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    from PySide6.QtWidgets import QApplication

    from serverpilot_local.core.manager import ServerManager
    from serverpilot_local.core.lan_exposure import LanExposureManager
    from serverpilot_local.core.remote_share import RemoteShareManager
    from serverpilot_local.core.store import AppStore
    from serverpilot_local.codex_bridge import CodexBridge, bridge_socket_path
    from serverpilot_local.codex_protocol import CodexService
    from serverpilot_local.ui.main_window import MainWindow
    from serverpilot_local.ui.menu_bar import MenuBarController

    QCoreApplication.setApplicationName("ServerPilot Local")
    QCoreApplication.setOrganizationName("ServerPilot")
    app = QApplication(sys.argv[:1])
    qt_translator = QTranslator(app)
    translations = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    if qt_translator.load(QLocale(QLocale.Language.French), "qtbase", "_", translations):
        app.installTranslator(qt_translator)
    app.setQuitOnLastWindowClosed(True)
    ipc_name = "local.serverpilot.app.v2"
    if os.environ.get("SERVERPILOT_DATA_DIR"):
        ipc_name = os.environ.get("SERVERPILOT_IPC_NAME", ipc_name)

    if not smoke_test:
        client = QLocalSocket()
        client.connectToServer(ipc_name)
        if client.waitForConnected(250):
            message = open_project or "__activate__"
            client.write((message + "\n").encode("utf-8"))
            client.waitForBytesWritten(500)
            client.disconnectFromServer()
            return 0
        QLocalServer.removeServer(ipc_name)

    icon = Path(__file__).resolve().parent.parent / "assets" / "serverpilot_server.icns"
    if icon.is_file():
        app.setWindowIcon(QIcon(str(icon)))

    smoke_data: TemporaryDirectory[str] | None = None
    if smoke_test:
        smoke_data = TemporaryDirectory(prefix="serverpilot-smoke-")
    store = AppStore(Path(smoke_data.name) if smoke_data is not None else data_directory())
    try:
        manager = ServerManager(store=store)
    except TypeError:
        manager = ServerManager(store)
    try:
        store.cleanup_build_staging(
            protected_paths=[server.serve_path for server in manager.active_servers]
        )
    except OSError as exc:
        LOGGER.warning("Nettoyage des constructions temporaires impossible : %s", exc)
    lan_exposure = LanExposureManager()
    remote_shares = RemoteShareManager(
        server_validator=manager.server_is_shareable,
    )
    window = MainWindow(
        manager,
        store,
        open_project=open_project,
        lan_exposure=lan_exposure,
        remote_shares=remote_shares,
    )
    app.aboutToQuit.connect(window.cancel_background_tasks)
    app.aboutToQuit.connect(lan_exposure.stop_all)
    app.aboutToQuit.connect(remote_shares.close)
    codex_bridge: CodexBridge | None = None
    if not smoke_test:
        try:
            codex_bridge = CodexBridge(
                bridge_socket_path(store.data_dir),
                CodexService(manager, store),
            )
            codex_bridge.start()
            app.aboutToQuit.connect(codex_bridge.close)
        except Exception as exc:
            codex_bridge = None
            LOGGER.warning("Pont Codex indisponible : %s", exc)
    menu_bar: MenuBarController | None = None
    if not smoke_test and MenuBarController.is_available():
        app.setQuitOnLastWindowClosed(False)
        menu_bar = MenuBarController(
            show_window=window.restore_window,
            stop_all=window.stop_all,
            request_quit=window.request_quit,
            snapshot=window.menu_snapshot,
            primary_project=window.menu_primary_project,
            show_project=window.menu_show_project,
            stop_project=window.menu_stop_project,
            locate_project=window.menu_locate_project,
            share_project=window.menu_share_project,
            copy_share=window.menu_copy_share,
            stop_share=window.menu_stop_share,
            parent=app,
        )
        window.set_menu_bar_available(True)
        window.set_notifier(menu_bar.notify)
        app.aboutToQuit.connect(menu_bar.shutdown)
    ipc_server = QLocalServer(window)
    ipc_clients: list[QLocalSocket] = []

    def receive_request() -> None:
        client = ipc_server.nextPendingConnection()
        if client is None:
            return
        ipc_clients.append(client)

        def consume() -> None:
            request = bytes(client.readAll()).decode("utf-8", "replace").strip()
            window.restore_window()
            if request and request != "__activate__":
                window.start_server(request)
            client.disconnectFromServer()
            if client in ipc_clients:
                ipc_clients.remove(client)

        client.readyRead.connect(consume)
        if client.bytesAvailable():
            consume()

    if not smoke_test:
        ipc_server.listen(ipc_name)
        ipc_server.newConnection.connect(receive_request)
    window._ipc_server = ipc_server
    window._ipc_clients = ipc_clients
    window._menu_bar_controller = menu_bar
    window._codex_bridge = codex_bridge
    window.show()
    if smoke_test:
        QTimer.singleShot(350, app.quit)
    result = app.exec()
    if smoke_data is not None:
        smoke_data.cleanup()
    return result


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.codex is not None:
        from serverpilot_local.codex_cli import run_codex_cli

        return run_codex_cli(args.codex, data_directory())
    if args.supervise:
        from serverpilot_local.core.process_supervisor import SupervisorError, run_supervisor

        command = list(args.supervisor_command)
        if command[:1] == ["--"]:
            command.pop(0)
        if (
            not args.server_id
            or not args.server_id.startswith("serverpilot-")
            or not args.supervisor_cwd
            or not args.supervisor_log
            or not command
        ):
            print("Configuration du superviseur incomplète.", file=sys.stderr)
            return 2
        try:
            return run_supervisor(
                command,
                working_directory=args.supervisor_cwd,
                log_path=args.supervisor_log,
            )
        except SupervisorError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    if args.serve:
        directory, raw_port = args.serve
        return run_static_server(
            directory,
            int(raw_port),
            args.server_id or "",
            args.spa_fallback,
        )
    return run_gui(open_project=args.open_project, smoke_test=args.smoke_test)


if __name__ == "__main__":
    raise SystemExit(main())
