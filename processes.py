"""Platinum managed processes behind the two shapes Hermes drives.

* :class:`CommandHandle` is the ``ProcessHandle`` a ``ScriptBackend.start`` returns: one Bash script,
  stderr merged into stdout, output delivered live into a local pipe, killable.
* :class:`LongLivedProcess` is a process with both stdio pipes open as bytes, for the hosted
  ``start_process`` / ``attach_process`` / ``stop_process`` interface (an MCP server over stdio).

Both use Platinum's managed processes (``POST /v1/sandboxes/:id/processes``) rather than ``exec``:
``exec`` caps one call at about 85 seconds and cannot be interrupted, while a managed process has
no deadline, takes stdin and can be killed.

A command's output goes to a log file inside the sandbox, read back with ranged file reads while it
runs and to the end once it exits. The managed process's own output stream keeps only the last
256 KiB per stream in the guest, so a command that prints faster than the stream is read (``seq 1
300000``, a ``cat`` of a large file) would lose its head there; the file loses nothing.
"""

from __future__ import annotations

import errno
import logging
import os
import threading
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

# Platinum accepts one stdin write of up to 1 MiB; stay well under it.
STDIN_CHUNK = 512 * 1024
# After a kill, how long to wait to see the process exit before reporting the kill anyway.
KILL_GRACE_S = 5.0
KILLED_RC = 137

# The wrapper sends stdout and stderr to the log file (``$0``) in one ordered stream (and, with no
# stdin to send, reads /dev/null). ``set -m`` puts the script in a process group of its own, whose
# leader's pid goes to ``$0.pid``: when the wrapper exits, Platinum kills the managed process's
# group, and the script's ``cmd &`` jobs are not in it, so they outlive the command as they do on
# the local backend. A kill targets the script's group by that pid. The wrapper's
# own stderr goes to /dev/null once the script runs, so a kill adds no job-status line to the log.
_WRAPPER = ('exec >>"$0" 2>&1{stdin}; set -m; bash {login}-c "$1" & echo $! > "$0.pid"; '
            'exec 2>/dev/null; wait $!')
# Ranged reads of the log: the largest piece per request, and the poll schedule while it runs.
READ_CHUNK = 4 * 1024 * 1024
FIRST_WAIT_MS = 50
MAX_WAIT_MS = 1000
# Consecutive failed polls (network, API) before the command is reported lost.
MAX_POLL_FAILURES = 8


def script_argv(script: str, *, login: bool, has_stdin: bool, log_path: str) -> list[str]:
    """argv for one Hermes shell script: ``bash [-l] -c <script>`` writing to *log_path*."""
    wrapper = _WRAPPER.format(stdin="" if has_stdin else " </dev/null", login="-l " if login else "")
    return ["bash", "-c", wrapper, log_path, script]


def kill_argv(log_path: str) -> list[str]:
    """argv that SIGKILLs the script's process group, waiting briefly for its pid to be recorded."""
    script = ('p=; for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do '
              'p=$(cat "$0.pid" 2>/dev/null); [ -n "$p" ] && break; sleep 0.05; done; '
              '[ -n "$p" ] && kill -KILL -- "-$p" 2>/dev/null; exit 0')
    return ["bash", "-c", script, log_path]


def service_argv(argv: list[str]) -> list[str]:
    """argv for a long-lived process: ``sh`` resolves it on the sandbox's PATH and execs it."""
    return ["/bin/sh", "-c", 'exec "$@"', "sh", *[str(word) for word in argv]]


def _exit_status(event: Any) -> Optional[int]:
    code = getattr(event, "exit_code", None)
    if isinstance(code, int):
        return code
    signal = getattr(event, "exit_signal", None)
    return 128 + signal if isinstance(signal, int) else None


def _write_all(fd: int, data: bytes) -> bool:
    """Write every byte; False once the reader has gone (the caller stops writing, keeps reading)."""
    view = memoryview(data)
    while view:
        try:
            written = os.write(fd, view)
        except InterruptedError:
            continue
        except OSError as exc:
            if exc.errno in (errno.EPIPE, errno.EBADF):
                return False
            raise
        view = view[written:]
    return True


class _Pump:
    """Copies a managed process's output stream into a local pipe until the process exits.

    Only this thread ever closes the pipe's write end: a kill or a timeout reports the exit status
    without touching the descriptor, so the number can never be reused under a pending write.
    """

    def __init__(self, process: Any, write_fd: int, *, streams: tuple[str, ...],
                 on_exit: Callable[[int], None]) -> None:
        self._process = process
        self._fd = write_fd
        self._streams = streams
        self._on_exit = on_exit
        self._reader_gone = False
        self.thread = threading.Thread(target=self._run, name=f"platinum-pump-{getattr(process, 'handle', '')}",
                                       daemon=True)
        self.thread.start()

    def _emit(self, data: bytes) -> None:
        if data and not self._reader_gone:
            self._reader_gone = not _write_all(self._fd, data)

    def _run(self) -> None:
        status: Optional[int] = None
        try:
            for event in self._process.stream(encoding="base64"):
                kind = getattr(event, "type", "")
                if kind in self._streams:
                    dropped = int(getattr(event, "dropped", 0) or 0)
                    if dropped:
                        self._emit(f"\n[platinum: {dropped} bytes of output were lost]\n".encode())
                    data = event.data if isinstance(event.data, bytes) else str(event.data).encode()
                    self._emit(data)
                elif kind == "exit":
                    status = _exit_status(event)
        except Exception as exc:  # the SDK already retried the stream; ask for the record instead
            logger.warning("platinum: output stream of %s failed: %s", getattr(self._process, "handle", "?"), exc)
            status = self._status_after_failure(exc)
        finally:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._on_exit(1 if status is None else status)

    def _status_after_failure(self, exc: BaseException) -> Optional[int]:
        try:
            self._process.refresh()
        except Exception:
            self._emit(f"\n[platinum: lost the output stream: {exc}]\n".encode())
            return 255
        if getattr(self._process, "running", True):
            self._emit(f"\n[platinum: lost the output stream; the process may still run: {exc}]\n".encode())
            return 255
        return _exit_status(self._process)


class _LogTail:
    """Copies a command's log file into a local pipe while the command runs, then to its end.

    Each round waits server-side for the process to exit (up to a short, growing interval) and then
    reads what the log gained, so a fast command costs one wait and one read. Only this thread
    ever closes the pipe's write end; a kill reports its status without touching the descriptor.
    """

    def __init__(self, session: Any, process: Any, log_path: str, write_fd: int, *,
                 on_exit: Callable[[int], None]) -> None:
        self._session = session
        self._process = process
        self._log = log_path
        self._fd = write_fd
        self._on_exit = on_exit
        self._reader_gone = False
        self.thread = threading.Thread(target=self._run, name=f"platinum-tail-{getattr(process, 'handle', '')}",
                                       daemon=True)
        self.thread.start()

    def _emit(self, data: bytes) -> None:
        if data and not self._reader_gone:
            self._reader_gone = not _write_all(self._fd, data)

    def _drain(self) -> None:
        """Read everything the log holds past the bytes already delivered."""
        while True:
            data, eof = self._session.read_range(self._log, self._offset, READ_CHUNK)
            self._emit(data)
            self._offset += len(data)
            if eof or not data:
                return

    def _run(self) -> None:
        status: Optional[int] = None
        self._offset, wait_ms, failures = 0, FIRST_WAIT_MS, 0
        try:
            while status is None:
                try:
                    running, code = self._session.process_status(self._process.handle, wait_ms=wait_ms)
                    before = self._offset
                    self._drain()
                    failures = 0
                except Exception as exc:
                    failures += 1
                    if failures >= MAX_POLL_FAILURES:
                        self._emit(f"\n[platinum: lost contact with the command: {exc}]\n".encode())
                        status = 255
                        break
                    logger.debug("platinum: poll of %s failed (%d): %s", self._process.handle, failures, exc)
                    continue
                if not running:
                    status = code
                    break
                wait_ms = FIRST_WAIT_MS if self._offset > before else min(wait_ms * 2, MAX_WAIT_MS)
        finally:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._on_exit(1 if status is None else status)
            self._session.discard_file(self._log)


class CommandHandle:
    """``ProcessHandle`` for one script in a managed process (stderr already merged into stdout)."""

    def __init__(self, session: Any, script: str, *, login: bool, stdin: Optional[str], log_path: str) -> None:
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._returncode: Optional[int] = None
        self._session = session
        self._log = log_path
        payload = stdin.encode("utf-8", "surrogateescape") if stdin else b""
        read_fd, write_fd = os.pipe()
        self._stdout = os.fdopen(read_fd, "r", encoding="utf-8-sig", errors="replace")
        try:
            self._process = session.start_process(
                script_argv(script, login=login, has_stdin=bool(payload), log_path=log_path))
        except BaseException:
            os.close(write_fd)
            self._stdout.close()
            raise
        self.handle = str(getattr(self._process, "handle", ""))
        if payload:
            threading.Thread(target=self._send_stdin, args=(payload,), name=f"platinum-stdin-{self.handle}",
                             daemon=True).start()
        self._tail = _LogTail(session, self._process, log_path, write_fd, on_exit=self._finish)

    def _send_stdin(self, payload: bytes) -> None:
        try:
            for start in range(0, len(payload), STDIN_CHUNK):
                chunk = payload[start:start + STDIN_CHUNK]
                self._process.stdin(chunk, close=start + STDIN_CHUNK >= len(payload))
        except Exception as exc:
            # Like a broken pipe: the script exited or never reads its input.
            logger.debug("platinum: stdin for %s not delivered: %s", self.handle, exc)

    def _finish(self, status: int) -> None:
        with self._lock:
            if not self._done.is_set():
                self._returncode = status
                self._done.set()

    @property
    def stdout(self):
        return self._stdout

    @property
    def returncode(self) -> Optional[int]:
        return self._returncode if self._done.is_set() else None

    def poll(self) -> Optional[int]:
        return self.returncode

    def wait(self, timeout: Optional[float] = None) -> Optional[int]:
        self._done.wait(timeout)
        return self.returncode

    def kill(self) -> None:
        """SIGKILL the script's process group, then the wrapper. The tail then sees the exit; if
        the sandbox cannot be reached, the kill is reported after a short grace."""
        if self._done.is_set():
            return
        try:
            self._session.run(kill_argv(self._log), timeout_ms=10_000, recover=False)
        except Exception as exc:
            logger.debug("platinum: group kill for %s failed: %s", self.handle, exc)
        try:
            self._process.kill()
        except Exception as exc:
            logger.debug("platinum: kill of %s failed: %s", self.handle, exc)
        timer = threading.Timer(KILL_GRACE_S, self._finish, args=(KILLED_RC,))
        timer.daemon = True
        timer.start()


class StdinPipe:
    """Write side of a long-lived process: bytes buffer locally until ``flush`` sends them."""

    def __init__(self, process: Any) -> None:
        self._process = process
        self._buffer = bytearray()
        self._lock = threading.Lock()
        self._closed = False

    def write(self, data: bytes) -> int:
        with self._lock:
            if self._closed:
                raise ValueError("write to a closed pipe")
            self._buffer += bytes(data)
            return len(data)

    def writelines(self, lines: Any) -> None:
        for line in lines:
            self.write(line)

    def flush(self) -> None:
        with self._lock:
            if self._closed:
                raise ValueError("flush of a closed pipe")
            self._send(close=False)

    def _send(self, *, close: bool) -> None:
        data, self._buffer = bytes(self._buffer), bytearray()
        try:
            if not data and close:
                self._process.stdin(b"", close=True)
            for start in range(0, len(data), STDIN_CHUNK):
                chunk = data[start:start + STDIN_CHUNK]
                self._process.stdin(chunk, close=close and start + STDIN_CHUNK >= len(data))
        except Exception as exc:
            raise BrokenPipeError(f"Platinum process {getattr(self._process, 'handle', '?')}: {exc}") from exc

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._send(close=True)
            except BrokenPipeError:
                pass

    def discard(self) -> None:
        """Close without sending anything: the process is gone."""
        with self._lock:
            self._closed = True
            self._buffer = bytearray()

    @property
    def closed(self) -> bool:
        return self._closed

    def readable(self) -> bool:
        return False

    def writable(self) -> bool:
        return not self._closed


class LongLivedProcess:
    """A managed process with its stdout copied into a local byte pipe and stdin sent on flush."""

    def __init__(self, process: Any) -> None:
        self._process = process
        self._done = threading.Event()
        self._returncode: Optional[int] = None
        read_fd, write_fd = os.pipe()
        self.stdout = os.fdopen(read_fd, "rb")
        self.stdin = StdinPipe(process)
        self.handle = str(getattr(process, "handle", ""))
        self._pump = _Pump(process, write_fd, streams=("stdout",), on_exit=self._finish)

    def _finish(self, status: int) -> None:
        if not self._done.is_set():
            self._returncode = status
            self._done.set()

    def poll(self) -> Optional[int]:
        return self._returncode if self._done.is_set() else None

    def stop(self) -> bool:
        """Kill the process group; True when it was still running."""
        was_running = self.poll() is None
        if was_running:
            try:
                self._process.kill()
            except Exception as exc:
                logger.debug("platinum: kill of %s failed: %s", self.handle, exc)
            if not self._done.wait(KILL_GRACE_S):
                self._finish(KILLED_RC)
        self.stdin.discard()
        try:
            self.stdout.close()
        except OSError:
            pass
        return was_running
