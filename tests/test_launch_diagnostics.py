import errno
from io import StringIO
import json
from pathlib import Path

from serverpilot_local.codex_bridge import CodexBridgeError
from serverpilot_local.codex_cli import run_codex_cli
from serverpilot_local.core.launch_diagnostics import diagnose_project_path
from serverpilot_local.core.project_analyzer import analyze_project


def test_codex_permission_denial_never_relaunches_app_or_hides_cause(tmp_path):
    class Denied:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, request):
            raise CodexBridgeError("Operation not permitted", os_error=errno.EPERM)

    def launcher():
        raise AssertionError("A permission failure must not relaunch the application")

    output = StringIO()
    result = run_codex_cli(["ping"], tmp_path, output=output, client_factory=Denied, launch_app=launcher)
    error = json.loads(output.getvalue())["error"]
    assert result == 6
    assert error["code"] == "BRIDGE_ACCESS_DENIED"
    assert error["details"]["action"] == "request_codex_approval"
    assert "Codex" in error["message"]


def test_missing_volume_has_specific_diagnostic_and_recovery_action():
    path = "/Volumes/ServerPilot-unmounted-diagnostic-test/site"
    issue = diagnose_project_path(path)
    assert issue.code == "VOLUME_UNAVAILABLE"
    analysis = analyze_project(path)
    assert analysis.reason_code == "volume_unavailable"
    assert analysis.issues[0].action == "reconnect_volume"


def test_moved_project_offers_relocation(tmp_path):
    analysis = analyze_project(tmp_path / "missing")
    assert analysis.issues[0].action == "locate_project"
    assert analysis.reason_code == "project_not_found"


def test_directory_permission_denial_is_distinguished(tmp_path, monkeypatch):
    original = Path.iterdir

    def iterdir(path):
        if path == tmp_path:
            raise PermissionError("denied")
        return original(path)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    issue = diagnose_project_path(tmp_path)
    assert issue.code == "PROJECT_ACCESS_DENIED"
    assert issue.action == "locate_project"


def test_slow_bridge_is_not_relaunched(tmp_path):
    class SlowClient:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, request):
            raise CodexBridgeError("timeout", os_error=errno.ETIMEDOUT)

    output = StringIO()
    code = run_codex_cli(["ping"], tmp_path, output=output, client_factory=SlowClient,
                         launch_app=lambda: (_ for _ in ()).throw(AssertionError("No restart")))
    assert code == 7
    assert json.loads(output.getvalue())["error"]["code"] == "BRIDGE_TIMEOUT"


def test_unverifiable_existing_bridge_is_preserved(tmp_path, monkeypatch):
    from serverpilot_local.codex_bridge import CodexBridge, CodexBridgeClient
    from unittest.mock import Mock
    import pytest

    bridge = CodexBridge(tmp_path / "private" / "codex.sock", Mock())
    path = bridge.socket_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("do not delete")

    def denied(*args):
        raise CodexBridgeError("denied", os_error=errno.EPERM)

    monkeypatch.setattr(CodexBridgeClient, "request", denied)
    try:
        with pytest.raises(CodexBridgeError, match="conservé"):
            bridge.start()
        assert path.read_text() == "do not delete"
    finally:
        bridge.close()
        path.unlink(missing_ok=True)
