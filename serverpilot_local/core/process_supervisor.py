"""Durable wrapper for development servers owned by ServerPilot Local."""

from __future__ import annotations

import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import BinaryIO, Sequence


MAX_LOG_BYTES = 5 * 1024 * 1024


class SupervisorError(RuntimeError):
    pass


class BoundedLog:
    """Write one current log and one bounded rotated backup."""

    def __init__(self, path: str | Path, maximum_bytes: int = MAX_LOG_BYTES):
        self.path = Path(path)
        self.maximum_bytes = max(1024, int(maximum_bytes))
        self._handle: BinaryIO | None = None
        self._size = 0

    def __enter__(self) -> "BoundedLog":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_file() and self.path.stat().st_size >= self.maximum_bytes:
            self._rotate()
        self._handle = self.path.open("ab", buffering=0)
        self._size = self.path.stat().st_size
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None

    def write(self, payload: bytes) -> None:
        if not payload:
            return
        if self._handle is None:
            raise RuntimeError("Le journal n'est pas ouvert.")
        if len(payload) >= self.maximum_bytes:
            payload = payload[-self.maximum_bytes :]
            self._rotate_open_handle()
        elif self._size + len(payload) > self.maximum_bytes:
            self._rotate_open_handle()
        self._handle.write(payload)
        self._size += len(payload)

    def _rotate_open_handle(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None
        self._rotate()
        self._handle = self.path.open("ab", buffering=0)
        self._size = 0

    def _rotate(self) -> None:
        backup = self.path.with_suffix(self.path.suffix + ".1")
        try:
            backup.unlink()
        except FileNotFoundError:
            pass
        try:
            self.path.replace(backup)
        except FileNotFoundError:
            pass


def supervisor_wrapper_command(
    command: Sequence[str],
    *,
    working_directory: str | Path,
    log_path: str | Path,
    port: int,
    token: str,
) -> list[str]:
    arguments = _validated_command(command)
    if not token.startswith("serverpilot-"):
        raise SupervisorError("L'identité du superviseur est invalide.")
    if getattr(sys, "frozen", False):
        wrapper = [sys.executable]
    else:
        wrapper = [sys.executable, "-m", "serverpilot_local.app"]
    return [
        *wrapper,
        "--supervise",
        "--supervisor-cwd",
        str(Path(working_directory).expanduser().resolve()),
        "--supervisor-log",
        str(Path(log_path).expanduser().resolve()),
        "--supervisor-port",
        str(int(port)),
        "--server-id",
        token,
        "--",
        *arguments,
    ]


def run_supervisor(
    command: Sequence[str],
    *,
    working_directory: str | Path,
    log_path: str | Path,
) -> int:
    """Run argv directly and mirror its output into a bounded log."""
    arguments = _validated_command(command)
    cwd = Path(working_directory).expanduser().resolve()
    if not cwd.is_dir():
        raise SupervisorError(f"Dossier d'exécution introuvable : {cwd}")

    with BoundedLog(log_path) as output:
        output.write(("[ServerPilot] Démarrage de " + repr(arguments) + "\n").encode("utf-8"))
        try:
            child = subprocess.Popen(
                arguments,
                cwd=str(cwd),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                close_fds=True,
                start_new_session=False,
            )
        except OSError as exc:
            output.write(f"[ServerPilot] Lancement impossible : {exc}\n".encode("utf-8"))
            return 127

        stopping = threading.Event()

        def request_stop(signum, frame) -> None:
            stopping.set()
            if child.poll() is None:
                try:
                    child.terminate()
                except ProcessLookupError:
                    pass

        signal.signal(signal.SIGTERM, request_stop)
        signal.signal(signal.SIGINT, request_stop)
        copy_error: list[OSError] = []

        def copy_output() -> None:
            assert child.stdout is not None
            try:
                while True:
                    chunk = child.stdout.read(64 * 1024)
                    if not chunk:
                        break
                    output.write(chunk)
            except OSError as exc:
                copy_error.append(exc)
                stopping.set()
                if child.poll() is None:
                    try:
                        child.terminate()
                    except ProcessLookupError:
                        pass

        reader = threading.Thread(target=copy_output, name="serverpilot-log", daemon=True)
        reader.start()
        return_code = child.wait()
        reader.join(timeout=2.0)
        if copy_error:
            return 74
        if stopping.is_set():
            output.write("\n[ServerPilot] Serveur arrêté.\n".encode("utf-8"))
        else:
            output.write(
                f"\n[ServerPilot] Processus terminé avec le code {return_code}.\n".encode(
                    "utf-8"
                )
            )
        return int(return_code)


def _validated_command(command: Sequence[str]) -> list[str]:
    arguments = [str(argument) for argument in command]
    if not arguments or any(not argument for argument in arguments):
        raise SupervisorError("La commande supervisée contient un argument vide.")
    if any("\x00" in argument for argument in arguments):
        raise SupervisorError("La commande supervisée contient un caractère interdit.")
    return arguments
