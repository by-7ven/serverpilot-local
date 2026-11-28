from __future__ import annotations

from io import StringIO
import json
from pathlib import Path
import socket
import stat

import pytest

from serverpilot_local.codex_bridge import (
    CodexBridge,
    CodexBridgeClient,
    CodexBridgeError,
)
from serverpilot_local.codex_cli import (
    _current_bundle_path,
    request_from_arguments,
    run_codex_cli,
)
from serverpilot_local.codex_protocol import response_envelope


class StubService:
    def execute(self, request):
        return response_envelope(
            str(request.get("command") or ""),
            str(request.get("requestId") or "test"),
            data={"echo": request.get("command")},
        )


def test_private_bridge_round_trip_and_permissions(tmp_path: Path) -> None:
    path = tmp_path / "private" / "codex.sock"
    bridge = CodexBridge(path, StubService())
    bridge.start()
    try:
        response = CodexBridgeClient(path).request(
            {"command": "ping", "requestId": "round-trip"}
        )
        assert response["ok"] is True
        assert response["requestId"] == "round-trip"
        assert response["data"]["echo"] == "ping"
        assert stat.S_IMODE(bridge.socket_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(bridge.socket_path.parent.stat().st_mode) == 0o700
    finally:
        bridge.close()
    assert not bridge.socket_path.exists()


def test_bridge_returns_json_for_malformed_input(tmp_path: Path) -> None:
    path = tmp_path / "codex.sock"
    bridge = CodexBridge(path, StubService())
    bridge.start()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(2)
            client.connect(str(bridge.socket_path))
            client.sendall(b"{invalid-json}\n")
            response = json.loads(client.recv(16_384).decode("utf-8"))
        assert response["ok"] is False
        assert response["error"]["code"] == "INVALID_JSON"
    finally:
        bridge.close()


def test_bridge_classifies_python_integer_limit_as_invalid_json(tmp_path: Path) -> None:
    path = tmp_path / "codex.sock"
    bridge = CodexBridge(path, StubService())
    bridge.start()
    try:
        payload = b'{"command":"ping","number":' + (b"9" * 5000) + b"}\n"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(2)
            client.connect(str(bridge.socket_path))
            client.sendall(payload)
            response = json.loads(client.recv(16_384).decode("utf-8"))
        assert response["error"]["code"] == "INVALID_JSON"
    finally:
        bridge.close()


def test_active_bridge_is_never_replaced(tmp_path: Path) -> None:
    path = tmp_path / "codex.sock"
    first = CodexBridge(path, StubService())
    second = CodexBridge(path, StubService())
    first.start()
    try:
        with pytest.raises(CodexBridgeError, match="déjà actif"):
            second.start()
        second.close()
        assert CodexBridgeClient(path).request({"command": "ping"})["ok"] is True
    finally:
        first.close()


def test_cli_outputs_exactly_one_json_line() -> None:
    class SuccessfulClient:
        def __init__(self, path, timeout):
            self.path = path

        def request(self, request):
            return response_envelope(
                request["command"],
                request["requestId"],
                data={"projects": [], "servers": []},
            )

    output = StringIO()
    code = run_codex_cli(
        ["list"],
        "/tmp/serverpilot-cli-test",
        output=output,
        client_factory=SuccessfulClient,
    )

    lines = output.getvalue().splitlines()
    assert code == 0
    assert len(lines) == 1
    assert json.loads(lines[0])["ok"] is True


def test_cli_invalid_arguments_are_json_and_exit_two() -> None:
    output = StringIO()

    code = run_codex_cli(
        ["start"],
        "/tmp/serverpilot-cli-test",
        output=output,
        launch_app=lambda: False,
        wait_seconds=0,
    )

    response = json.loads(output.getvalue())
    assert code == 2
    assert response["error"]["code"] == "INVALID_ARGUMENTS"


def test_cli_help_cannot_write_non_json_to_stdout() -> None:
    output = StringIO()

    code = run_codex_cli(["start", "--help"], "/tmp/serverpilot-cli-test", output=output)

    assert code == 2
    assert len(output.getvalue().splitlines()) == 1
    assert json.loads(output.getvalue())["error"]["code"] == "INVALID_ARGUMENTS"


def test_cli_can_launch_the_app_then_retry_the_bridge() -> None:
    state = {"launched": False}

    class DelayedClient:
        def __init__(self, path, timeout):
            self.path = path

        def request(self, request):
            if not state["launched"]:
                raise CodexBridgeError("pas encore")
            return response_envelope(
                request["command"],
                request["requestId"],
                data={"ready": True},
            )

    def launch():
        state["launched"] = True
        return True

    output = StringIO()
    code = run_codex_cli(
        ["ping"],
        "/tmp/serverpilot-cli-test",
        output=output,
        launch_app=launch,
        client_factory=DelayedClient,
        wait_seconds=0.2,
    )

    assert code == 0
    assert json.loads(output.getvalue())["data"]["ready"] is True


def test_cli_no_launch_returns_a_stable_unavailable_error() -> None:
    class MissingClient:
        def __init__(self, path, timeout):
            self.path = path

        def request(self, request):
            raise CodexBridgeError("absent")

    output = StringIO()
    code = run_codex_cli(
        ["--no-launch", "list"],
        "/tmp/serverpilot-cli-test",
        output=output,
        client_factory=MissingClient,
    )

    response = json.loads(output.getvalue())
    assert code == 7
    assert response["error"]["code"] == "APP_UNAVAILABLE"


def test_cli_preserves_paths_with_spaces() -> None:
    request, no_launch = request_from_arguments(
        ["start", "--project", "/tmp/un projet web", "--port", "4199"]
    )

    assert no_launch is False
    assert request["project"] == "/tmp/un projet web"
    assert request["port"] == 4199


def test_frozen_cli_finds_its_own_bundle(tmp_path: Path, monkeypatch) -> None:
    executable = tmp_path / "ServerPilot Local.app" / "Contents" / "MacOS" / "ServerPilot Local"
    executable.parent.mkdir(parents=True)
    executable.write_text("", encoding="utf-8")
    monkeypatch.setattr("serverpilot_local.codex_cli.sys.executable", str(executable))

    assert _current_bundle_path() == tmp_path / "ServerPilot Local.app"
