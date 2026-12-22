"""The Hermes-facing objects: a ``ScriptBackend`` that runs each shell script in a Platinum managed
process, and the environment Hermes drives.

Hermes's ``ScriptBackend.open`` builds the shell (snapshot sourcing, cwd tracking, timeouts,
interrupts, stdin, background launches) around :meth:`PlatinumBackend.start`. The environment
returned to Hermes wraps that shell and adds what the shell does not have:

* the hosted operation interface (every operation accepts ``scope=``, plus ``stop_idle``), so one
  agent's sandbox can be served under a hosted scope;
* long-lived processes with both stdio pipes open (``start_process`` / ``attach_process`` /
  ``stop_process``), run as Platinum managed processes.

Every other attribute (``cwd``, ``timeout``, ``fetch_file`` ...) reads and writes through to the shell.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Callable, Optional

from hermes_sdk.terminal import ScriptBackend, ShellScript

from .processes import CommandHandle, LongLivedProcess, service_argv
from .sandbox import SandboxSession

logger = logging.getLogger(__name__)


class PlatinumBackend(ScriptBackend):
    """Runs each Hermes shell script as a Platinum managed process in one sandbox."""

    def __init__(self, session: SandboxSession) -> None:
        self._session = session

    @property
    def session(self) -> SandboxSession:
        return self._session

    def start(self, request: ShellScript) -> CommandHandle:
        # ``request.timeout`` is enforced by Hermes's own wait loop, which kills the handle; the
        # managed process gets no deadline of its own, so a command Hermes hands to the background
        # (yield) keeps running.
        return CommandHandle(self._session, request.script, login=request.login, stdin=request.stdin,
                             log_path=self._session.new_log_path())

    def close(self) -> None:
        self._session.close()


@dataclass(frozen=True)
class ProcessRef:
    """A long-lived process: the sandbox it runs in and its name there."""

    sandbox: str
    name: str


@dataclass(frozen=True)
class ProcessStream:
    """A long-lived process with byte pipes ``stdin`` and ``stdout``; ``poll`` gives its exit status."""

    ref: ProcessRef
    stdin: IO[bytes]
    stdout: IO[bytes]
    poll: Callable[[], Optional[int]] = field(compare=False)


class PlatinumEnvironment:
    """One Hermes terminal environment in one Platinum sandbox."""

    uses_host_filesystem = False
    is_local = False

    def __init__(self, shell: Any, backend: PlatinumBackend) -> None:
        object.__setattr__(self, "_shell", shell)
        object.__setattr__(self, "_backend", backend)
        object.__setattr__(self, "_services", {})
        object.__setattr__(self, "_services_lock", threading.Lock())

    # Attribute pass-through: Hermes reads and stamps attributes (cwd, timeout, _hermes_*).
    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_shell"), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._shell, name, value)

    def __repr__(self) -> str:
        return f"PlatinumEnvironment({self.sandbox_id or 'detached'})"

    @property
    def sandbox_id(self) -> str:
        return self._backend.session.sandbox_id

    # -- the hosted operation interface ---------------------------------------------------------

    def execute(self, command: str, cwd: str = "", *, scope: Any = None, **kwargs: Any) -> dict:
        return self._shell.execute(command, cwd, **kwargs)

    def get_temp_dir(self, *, scope: Any = None) -> str:
        return self._shell.get_temp_dir()

    def fetch_file(self, remote_path: str, local_dest: Path, *, max_bytes: int, scope: Any = None) -> None:
        return self._shell.fetch_file(remote_path, local_dest, max_bytes=max_bytes)

    def fetch_realpath(self, remote_path: str, *, scope: Any = None) -> Optional[str]:
        return self._shell.fetch_realpath(remote_path)

    def stop_idle(self, *, scope: Any = None) -> None:
        """Suspend: stop the sandbox and keep memory and disk; the next call starts it again."""
        self._stop_services()
        self._backend.session.suspend()

    def cleanup(self, *, scope: Any = None) -> None:
        """Release the sandbox: stopped and kept in persistent mode, deleted otherwise."""
        self._stop_services()
        self._shell.cleanup()

    # -- long-lived processes ---------------------------------------------------------------------

    def start_process(self, name: str, argv: list[str], *, child_env: Optional[dict] = None,
                      scope: Any = None) -> ProcessStream:
        """Start *argv* in the sandbox as the long-lived process *name*, stdio open both ways."""
        env = {str(key): str(value) for key, value in (child_env or {}).items()}
        with self._services_lock:
            running = self._services.get(name)
            if running is not None and running.poll() is None:
                raise ValueError(f"a long-lived process named {name!r} is already running; attach to it")
            stale = self._services.pop(name, None)
            process = LongLivedProcess(self._backend.session.start_process(service_argv(argv), env=env))
            self._services[name] = process
        if stale is not None:
            stale.stop()
        return self._stream(name, process)

    def attach_process(self, name: str, *, scope: Any = None) -> Optional[ProcessStream]:
        with self._services_lock:
            process = self._services.get(name)
        if process is None or process.poll() is not None:
            return None
        return self._stream(name, process)

    def stop_process(self, name: str, *, scope: Any = None) -> bool:
        with self._services_lock:
            process = self._services.pop(name, None)
        return False if process is None else process.stop()

    def _stream(self, name: str, process: LongLivedProcess) -> ProcessStream:
        return ProcessStream(ProcessRef(self.sandbox_id, name), process.stdin, process.stdout, process.poll)

    def _stop_services(self) -> None:
        with self._services_lock:
            services = list(self._services.values())
            self._services.clear()
        for process in services:
            try:
                process.stop()
            except Exception:
                logger.debug("platinum: stopping a long-lived process failed", exc_info=True)
