"""JSON-only command line client for the ServerPilot Codex bridge."""

from __future__ import annotations

import argparse
import errno
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Callable, TextIO
import uuid

from .codex_bridge import (
    CodexBridgeClient,
    CodexBridgeError,
    bridge_socket_path,
)
from .codex_protocol import EXIT_OPERATION, EXIT_SECURITY, EXIT_USAGE, error_response


class CodexCLIUsageError(ValueError):
    pass


class _JSONArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CodexCLIUsageError(message)


def build_codex_parser() -> argparse.ArgumentParser:
    parser = _JSONArgumentParser(prog="serverpilot --codex", add_help=False)
    parser.add_argument(
        "--no-launch",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("ping", add_help=False)
    list_command = commands.add_parser("list", add_help=False)
    list_command.add_argument("--limit", type=int)
    list_command.add_argument("--cursor", type=int)

    for name in ("inspect", "add"):
        command = commands.add_parser(name, add_help=False)
        command.add_argument("--project", required=True)

    for name in ("start", "open"):
        command = commands.add_parser(name, add_help=False)
        command.add_argument("--project", required=True)
        command.add_argument(
            "--mode",
            choices=("auto", "saved", "static", "dev", "start", "preview"),
            default="auto",
        )
        command.add_argument("--port", type=int)

    for name in ("status", "stop", "restart", "logs"):
        command = commands.add_parser(name, add_help=False)
        reference = command.add_mutually_exclusive_group(required=True)
        reference.add_argument("--project")
        reference.add_argument("--server")
        if name == "logs":
            command.add_argument("--tail", type=int, default=120)

    return parser


def request_from_arguments(arguments: list[str]) -> tuple[dict[str, Any], bool]:
    namespace = build_codex_parser().parse_args(arguments)
    request: dict[str, Any] = {
        "requestId": uuid.uuid4().hex,
        "command": namespace.command,
    }
    for name in ("project", "server", "mode", "port", "tail", "limit", "cursor"):
        value = getattr(namespace, name, None)
        if value is not None:
            request[name] = value
    return request, bool(namespace.no_launch)


def run_codex_cli(
    arguments: list[str],
    data_directory: str | Path,
    *,
    output: TextIO | None = None,
    launch_app: Callable[[], bool] | None = None,
    client_factory: Callable[..., CodexBridgeClient] = CodexBridgeClient,
    wait_seconds: float = 8.0,
) -> int:
    stream = output or sys.stdout
    try:
        request, no_launch = request_from_arguments(list(arguments))
    except (CodexCLIUsageError, SystemExit) as exc:
        response = error_response(
            "",
            uuid.uuid4().hex,
            "INVALID_ARGUMENTS",
            str(exc) or "Les arguments de la commande Codex sont invalides.",
            EXIT_USAGE,
        )
        _write_response(stream, response)
        return EXIT_USAGE

    socket_path = bridge_socket_path(data_directory)
    launcher = launch_app or _launch_serverpilot
    response: dict[str, Any] | None = None
    last_error = ""
    last_os_error = None
    try:
        response = client_factory(socket_path, timeout=40.0).request(request)
    except CodexBridgeError as exc:
        last_error = str(exc)
        last_os_error = exc.os_error
        if last_os_error not in {errno.EACCES, errno.EPERM, errno.ETIMEDOUT} and not no_launch and launcher():
            deadline = time.monotonic() + max(0.2, float(wait_seconds))
            while time.monotonic() < deadline:
                try:
                    client_factory(socket_path, timeout=0.5).request(
                        {
                            "command": "ping",
                            "requestId": f"{request['requestId']}-probe",
                        }
                    )
                    response = client_factory(socket_path, timeout=40.0).request(
                        request
                    )
                    break
                except CodexBridgeError as exc:
                    last_error = str(exc)
                    last_os_error = exc.os_error
                    if last_os_error in {errno.EACCES, errno.EPERM}:
                        break
                    time.sleep(0.1)
    if response is None:
        denied = last_os_error in {errno.EACCES, errno.EPERM}
        timed_out = last_os_error == errno.ETIMEDOUT
        code = "BRIDGE_ACCESS_DENIED" if denied else "BRIDGE_TIMEOUT" if timed_out else "APP_UNAVAILABLE"
        message = (
            "Codex n'a pas l'autorisation d'accéder au pont local ServerPilot. "
            "Demandez l'autorisation d'exécuter cette commande hors du bac à sable dans Codex."
            if denied else
            "Le pont ServerPilot met trop de temps à répondre. Réessayez, puis ouvrez l'application si nécessaire."
            if timed_out else
            "ServerPilot Local n'a pas pu être démarré ou ne répond pas. Ouvrez l'application puis réessayez."
        )
        response = error_response(
            str(request.get("command") or ""),
            str(request.get("requestId") or uuid.uuid4().hex),
            code,
            message,
            EXIT_SECURITY if denied else EXIT_OPERATION,
            details={
                "socketPath": str(socket_path), "reason": last_error,
                "action": "request_codex_approval" if denied else "retry_bridge" if timed_out else "open_application",
                "retryable": not denied,
            },
        )
    _write_response(stream, response)
    if bool(response.get("ok")):
        return 0
    error = response.get("error")
    if isinstance(error, dict):
        try:
            return int(error.get("exitCode") or EXIT_OPERATION)
        except (TypeError, ValueError):
            pass
    return EXIT_OPERATION


def _write_response(stream: TextIO, response: dict[str, Any]) -> None:
    stream.write(
        json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n"
    )
    stream.flush()


def _launch_serverpilot() -> bool:
    bundle = _current_bundle_path()
    command = (
        ["open", "-g", "-j", str(bundle)]
        if bundle is not None
        else ["open", "-g", "-j", "-a", "ServerPilot Local"]
    )
    try:
        result = subprocess.run(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _current_bundle_path() -> Path | None:
    executable = Path(sys.executable).expanduser().resolve()
    for candidate in executable.parents:
        if candidate.suffix.casefold() == ".app" and candidate.is_dir():
            return candidate
    return None
