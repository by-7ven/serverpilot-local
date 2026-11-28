import threading
import time
from pathlib import Path

import pytest

from serverpilot_local.core.build_runner import (
    BuildCommandError,
    BuildRunner,
    validate_command,
)


def test_only_known_package_commands_are_accepted() -> None:
    assert validate_command(["npm", "run", "build"]) == ("npm", "run", "build")
    assert validate_command(["/usr/local/bin/pnpm", "install"])[-1] == "install"
    with pytest.raises(BuildCommandError, match="refusé"):
        validate_command(["npm", "run", "postinstall"])
    with pytest.raises(BuildCommandError, match="refusé"):
        validate_command(["sh", "-c", "echo non"])


def _fake_allowed_executable(tmp_path: Path, name: str, body: str) -> Path:
    executable = tmp_path / name
    executable.write_text(f"#!/usr/bin/env python3\n{body}\n", encoding="utf-8")
    executable.chmod(0o755)
    return executable


def test_runner_streams_output_and_bounds_saved_log(tmp_path: Path) -> None:
    npm = _fake_allowed_executable(
        tmp_path,
        "npm",
        "import sys\nfor i in range(140): print(f'ligne {i}', flush=True)\nsys.exit(0)",
    )
    seen: list[str] = []

    result = BuildRunner(maximum_lines=100).run(
        [str(npm), "run", "build"], tmp_path, seen.append
    )

    assert result.succeeded
    assert seen[0] == "ligne 0"
    assert "ligne 0" not in result.output
    assert "ligne 139" in result.output


def test_runner_reports_failure(tmp_path: Path) -> None:
    yarn = _fake_allowed_executable(
        tmp_path, "yarn", "import sys\nprint('build cassé', flush=True)\nsys.exit(7)"
    )

    result = BuildRunner().run([str(yarn), "build"], tmp_path)

    assert not result.succeeded
    assert result.returncode == 7
    assert "build cassé" in result.output


def test_runner_can_cancel_process_group(tmp_path: Path) -> None:
    bun = _fake_allowed_executable(
        tmp_path,
        "bun",
        "import time\nprint('début', flush=True)\ntime.sleep(30)",
    )
    runner = BuildRunner()
    completed = []
    thread = threading.Thread(
        target=lambda: completed.append(runner.run([str(bun), "run", "build"], tmp_path)),
        daemon=True,
    )
    thread.start()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and not runner.cancel():
        time.sleep(0.02)
    thread.join(timeout=4)

    assert not thread.is_alive()
    assert completed[0].cancelled
    assert not completed[0].succeeded


def test_cancel_before_command_prevents_process_start(tmp_path: Path) -> None:
    npm = _fake_allowed_executable(tmp_path, "npm", "raise SystemExit(99)")
    runner = BuildRunner()
    assert runner.cancel() is False
    result = runner.run([str(npm), "run", "build"], tmp_path)
    assert result.cancelled
    assert result.returncode < 0
