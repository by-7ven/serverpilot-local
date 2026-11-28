import json
import os
import urllib.request
from pathlib import Path

from serverpilot_local.core.build_runner import BuildRunner
from serverpilot_local.core.manager import ServerManager
from serverpilot_local.core.models import ProjectState
from serverpilot_local.core.project_analyzer import analyze_project
from serverpilot_local.core.store import AppStore


def test_controlled_build_is_reinspected_and_served(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "vite-site"
    tools = tmp_path / "tools"
    project.mkdir()
    tools.mkdir()
    (project / "node_modules").mkdir()
    (project / "package-lock.json").write_text("{}", encoding="utf-8")
    (project / "package.json").write_text(
        json.dumps({"scripts": {"build": "vite build"}, "devDependencies": {"vite": "1"}}),
        encoding="utf-8",
    )
    npm = tools / "npm"
    npm.write_text(
        "#!/usr/bin/env python3\n"
        "from pathlib import Path\n"
        "dist = Path.cwd() / 'dist'\n"
        "dist.mkdir(exist_ok=True)\n"
        "(dist / 'index.html').write_text('<h1>Build contrôlé</h1>', encoding='utf-8')\n",
        encoding="utf-8",
    )
    npm.chmod(0o755)
    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.environ.get("PATH", ""))

    before = analyze_project(project)
    assert before.state == ProjectState.BUILD_REQUIRED
    result = BuildRunner().run(before.build_command or (), project)
    assert result.succeeded
    after = analyze_project(project)
    assert after.state == ProjectState.READY

    manager = ServerManager(AppStore(tmp_path / "data"))
    server = manager.start_target(after.to_target(), preferred_port=43700)
    try:
        body = urllib.request.urlopen(server.loopback_url, timeout=2).read().decode("utf-8")
        assert "Build contrôlé" in body
    finally:
        assert manager.stop(server.id)
