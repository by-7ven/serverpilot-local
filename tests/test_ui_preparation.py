import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from serverpilot_local.core.build_runner import BuildResult
from serverpilot_local.core.models import ProjectAnalysis, ProjectState
from PySide6.QtWidgets import QApplication

from serverpilot_local.ui.components import BuildDialog, PreparationThread


def test_cancellation_between_install_and_build_stops_sequence(tmp_path: Path) -> None:
    analysis = ProjectAnalysis(
        project_path=tmp_path,
        framework="Vite",
        state=ProjectState.DEPENDENCIES_MISSING,
        diagnostic="Dépendances absentes.",
        package_manager="npm",
        executable="/tools/npm",
        install_command=("/tools/npm", "install"),
        build_command=("/tools/npm", "run", "build"),
        dependencies_present=False,
        build_script_present=True,
    )
    thread = PreparationThread(analysis, True)
    calls: list[tuple[str, ...]] = []

    class FakeRunner:
        def run(self, command, cwd, on_output):
            calls.append(tuple(command))
            thread.cancel()
            return BuildResult(tuple(command), 0, "", 0.01)

        def cancel(self):
            return True

    thread.runner = FakeRunner()
    outcomes = []
    thread.completed.connect(outcomes.append)
    thread.run()

    assert calls == [("/tools/npm", "install")]
    assert outcomes[0]["cancelled"] is True


def test_installation_only_outcome_is_not_emitted_as_a_build(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    analysis = ProjectAnalysis(
        project_path=tmp_path,
        framework="Vite",
        state=ProjectState.READY,
        diagnostic="Projet prêt.",
        serve_path=tmp_path,
    )
    dialog = BuildDialog(analysis)
    emitted = []
    dialog.build_finished.connect(emitted.append)

    dialog._completed(
        {
            "ok": True,
            "cancelled": False,
            "analysis": analysis,
            "operation": "installation",
        }
    )

    assert app is not None
    assert emitted == []
    assert dialog.prepared_analysis is analysis
