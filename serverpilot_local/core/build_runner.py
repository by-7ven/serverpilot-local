"""Run the small, explicit set of project preparation commands."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence


ALLOWED_COMMANDS = {
    ("npm", "install"),
    ("npm", "run", "build"),
    ("pnpm", "install"),
    ("pnpm", "run", "build"),
    ("yarn", "install"),
    ("yarn", "build"),
    ("bun", "install"),
    ("bun", "run", "build"),
}


@dataclass(frozen=True)
class BuildResult:
    command: tuple[str, ...]
    returncode: int
    output: str
    elapsed_seconds: float
    cancelled: bool = False

    @property
    def succeeded(self) -> bool:
        return self.returncode == 0 and not self.cancelled


class BuildCommandError(RuntimeError):
    pass


def validate_command(command: Sequence[str]) -> tuple[str, ...]:
    normalized = tuple(str(part) for part in command)
    if not normalized:
        raise BuildCommandError("La commande de préparation est vide.")
    executable = Path(normalized[0]).name
    signature = (executable, *normalized[1:])
    if signature not in ALLOWED_COMMANDS:
        raise BuildCommandError(
            "ServerPilot a refusé une commande qui ne fait pas partie des actions autorisées."
        )
    return normalized


class BuildRunner:
    """Synchronous runner designed to be hosted by a UI worker thread."""

    def __init__(self, maximum_lines: int = 1200):
        self.maximum_lines = max(100, int(maximum_lines))
        self._lock = threading.Lock()
        self._process: subprocess.Popen[str] | None = None
        self._cancel_requested = False

    def run(
        self,
        command: Sequence[str],
        cwd: str | Path,
        on_output: Callable[[str], None] | None = None,
    ) -> BuildResult:
        safe_command = validate_command(command)
        project = Path(cwd).expanduser().resolve()
        if not project.is_dir():
            raise BuildCommandError(f"Le dossier du projet est introuvable : {project}")

        with self._lock:
            if self._process is not None:
                raise BuildCommandError("Une préparation est déjà en cours.")
            if self._cancel_requested:
                return BuildResult(safe_command, -signal.SIGTERM, "", 0.0, cancelled=True)

        started = time.monotonic()
        lines: deque[str] = deque(maxlen=self.maximum_lines)
        try:
            process = subprocess.Popen(
                list(safe_command),
                cwd=str(project),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                start_new_session=True,
                close_fds=True,
            )
        except OSError as exc:
            raise BuildCommandError(f"Impossible de lancer {safe_command[0]} : {exc}") from exc

        with self._lock:
            self._process = process
            cancelled_before_start = self._cancel_requested
        if cancelled_before_start:
            self._terminate(process)

        try:
            if process.stdout is not None:
                for raw_line in process.stdout:
                    line = raw_line.rstrip("\r\n")
                    lines.append(line)
                    if on_output is not None:
                        try:
                            on_output(line)
                        except Exception:
                            on_output = None
            returncode = process.wait()
        finally:
            with self._lock:
                cancelled = self._cancel_requested
                self._process = None

        return BuildResult(
            command=safe_command,
            returncode=returncode,
            output="\n".join(lines),
            elapsed_seconds=time.monotonic() - started,
            cancelled=cancelled,
        )

    def cancel(self) -> bool:
        with self._lock:
            process = self._process
            if process is None:
                self._cancel_requested = True
                return False
            if process.poll() is not None:
                return False
            self._cancel_requested = True
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            return False
        threading.Thread(
            target=self._kill_after_timeout,
            args=(process,),
            daemon=True,
            name="serverpilot-build-cancel",
        ).start()
        return True

    @staticmethod
    def _kill_after_timeout(process: subprocess.Popen[str]) -> None:
        try:
            process.wait(timeout=2.0)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            return

    @staticmethod
    def _terminate(process: subprocess.Popen[str]) -> None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                return
        except (ProcessLookupError, PermissionError):
            return
