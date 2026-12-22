"""One Platinum sandbox for one Hermes environment: create or resume it, start processes in it,
suspend it, and stop or delete it at the end.

Persistent sandboxes are found again by a deterministic name (``hermes-<digest>``) derived from a
random per-profile install id and the Hermes task key, so two Hermes profiles sharing one Platinum
organization never adopt each other's sandbox. The sandbox id is also kept in the plugin's own
state store so a resume is one ``GET``, not a list scan.
"""

from __future__ import annotations

import hashlib
import logging
import shlex
import threading
import uuid
from typing import Any, Callable, Optional, Protocol

from .settings import PlatinumSettings

logger = logging.getLogger(__name__)

NAME_PREFIX = "hermes-"
# A resumed sandbox may still be finishing a stop; Platinum joins a start that is in flight.
_START_WAIT_MS = 120_000
_CREATE_WAIT_MS = 120_000
# How far a lost-name lookup scans the organization's sandboxes (newest first).
_NAME_SCAN_LIMIT = 2_000
_LIVE_STATES = frozenset({"provisioning", "running", "starting", "resuming"})
_RESUMABLE_STATES = frozenset({"stopped", "stopping", "archived", "archiving", "paused"})


class StateStore(Protocol):
    def get(self, key: str, default: object = None) -> object: ...
    def set(self, key: str, value: object) -> None: ...
    def delete(self, key: str) -> None: ...


class _SafeState:
    """The plugin's state store, or nothing when Hermes has none: names still find sandboxes."""

    def __init__(self, inner: StateStore | None) -> None:
        self._inner = inner

    def get(self, key: str, default: object = None) -> object:
        try:
            return default if self._inner is None else self._inner.get(key, default)
        except Exception:
            logger.debug("platinum: plugin state unavailable", exc_info=True)
            return default

    def set(self, key: str, value: object) -> None:
        if self._inner is None:
            raise RuntimeError("no plugin state store")
        self._inner.set(key, value)

    def delete(self, key: str) -> None:
        if self._inner is not None:
            self._inner.delete(key)


def _sdk() -> Any:
    import platinum  # the vendor SDK, a declared dependency

    return platinum


def install_id(state: StateStore) -> str:
    """A random id for this Hermes profile, created once and kept in the plugin's state."""
    try:
        value = state.get("install_id", None)
        if isinstance(value, str) and value:
            return value
        value = uuid.uuid4().hex
        state.set("install_id", value)
        return value
    except Exception:
        logger.debug("platinum: no plugin state service; sandbox names are not salted", exc_info=True)
        return ""


def sandbox_name(salt: str, key: str) -> str:
    """Platinum names are 1 to 63 characters; a digest keeps any task key inside that."""
    return NAME_PREFIX + hashlib.sha256(f"{salt}\0{key}".encode("utf-8")).hexdigest()[:24]


def _status(exc: BaseException) -> int:
    value = getattr(exc, "status", 0)
    return value if isinstance(value, int) else 0


def _code(exc: BaseException) -> str:
    return str(getattr(exc, "code", "") or "")


def is_not_found(exc: BaseException) -> bool:
    return _status(exc) == 404 and _code(exc) in ("", "sandbox_not_found", "not_found")


def is_not_running(exc: BaseException) -> bool:
    return _status(exc) == 409 and _code(exc) in ("sandbox_not_running", "sandbox_stopping", "sandbox_starting")


class SandboxSession:
    """The sandbox behind one Hermes environment. Thread-safe."""

    def __init__(self, client: Any, settings: PlatinumSettings, *, key: str, persistent: bool,
                 template: str | None = None, state: StateStore | None = None,
                 metadata: dict[str, Any] | None = None) -> None:
        self._client = client
        self._settings = settings
        self._key = key
        self.persistent = persistent
        self._template = template or settings.template
        self._state = _SafeState(state)
        self._metadata = metadata or {}
        self._lock = threading.RLock()
        self._sandbox: Any = None
        self._closed = False
        self.name = sandbox_name(install_id(self._state), key) if persistent else None
        self.scratch = f"/tmp/hermes-{uuid.uuid4().hex[:12]}"  # no-tmp: ok, a path inside the sandbox
        self.on_recreate: Optional[Callable[[], None]] = None

    # -- identity -------------------------------------------------------------------------------

    @property
    def sandbox_id(self) -> str:
        sandbox = self._sandbox
        return sandbox.id if sandbox is not None else ""

    def _state_key(self) -> str:
        return f"sandbox:{self.name}"

    def _remember(self) -> None:
        if self.persistent and self.name and self._sandbox is not None:
            try:
                self._state.set(self._state_key(), self._sandbox.id)
            except Exception:
                logger.debug("platinum: could not record sandbox id", exc_info=True)

    def _forget(self) -> None:
        if self.persistent and self.name:
            try:
                self._state.delete(self._state_key())
            except Exception:
                logger.debug("platinum: could not forget sandbox id", exc_info=True)

    # -- lifecycle ------------------------------------------------------------------------------

    def connect(self) -> None:
        """Resume this key's persistent sandbox, or create a new one, then make the scratch dir."""
        with self._lock:
            if self._closed:
                raise RuntimeError("this Platinum sandbox session is closed")
            if self._sandbox is None:
                self._sandbox = self._resume_existing() if self.persistent else None
                if self._sandbox is None:
                    self._sandbox = self._create()
                self._remember()
            self._make_scratch()

    def _resume_existing(self) -> Any:
        stored = self._state.get(self._state_key(), None) if self.name else None
        if isinstance(stored, str) and stored:
            sandbox = self._adopt(stored)
            if sandbox is not None:
                return sandbox
            self._forget()
        return None

    def _adopt(self, sandbox_id: str) -> Any:
        """Connect to an existing sandbox and make sure it runs; None when it is gone or unusable."""
        platinum = _sdk()
        try:
            sandbox = self._client.sandboxes.connect(sandbox_id)
        except platinum.PlatinumError as exc:
            if is_not_found(exc):
                return None
            raise
        state = str(sandbox.refresh().get("state") or "")
        if self.name and sandbox.name not in (None, self.name):
            return None  # renamed by someone else: not ours any more
        if state in _RESUMABLE_STATES:
            logger.info("platinum: resuming sandbox %s (%s)", sandbox_id, state)
            sandbox.start(wait_for_running=True, wait_timeout_ms=_START_WAIT_MS)
        elif state not in _LIVE_STATES:
            logger.warning("platinum: sandbox %s is %s; creating a new one", sandbox_id, state or "unknown")
            return None
        elif state != "running":
            sandbox.wait_running(timeout=_START_WAIT_MS / 1000)
        return sandbox

    def _create(self) -> Any:
        platinum = _sdk()
        options = self._settings.create_options()
        options["template"] = self._template
        metadata = {"hermes_plugin": "platinum", "hermes_task": self._key[:200],
                    "hermes_persistent": self.persistent, **self._metadata}
        try:
            sandbox = self._client.sandboxes.create(
                name=self.name, metadata=metadata, wait_for_running=True,
                wait_timeout_ms=_CREATE_WAIT_MS, **options)
        except platinum.PlatinumError as exc:
            if not (self.name and _status(exc) == 409 and _code(exc) == "name_taken"):
                raise
            sandbox = self._adopt_by_name()
            if sandbox is None:
                raise
            return sandbox
        logger.info("platinum: created sandbox %s from %s for task %s", sandbox.id, self._template, self._key)
        return sandbox

    def _adopt_by_name(self) -> Any:
        """The name is taken but the id was not recorded (state lost): find it in the org's list."""
        seen = 0
        for row in self._client.sandboxes.iter(page_size=200):
            seen += 1
            if row.get("name") == self.name and row.get("id"):
                logger.info("platinum: found sandbox %s by name %s", row["id"], self.name)
                return self._adopt(str(row["id"]))
            if seen >= _NAME_SCAN_LIMIT:
                break
        return None

    def _make_scratch(self) -> None:
        result = self.exec(f"mkdir -p -m 700 {shlex.quote(self.scratch)}", timeout_ms=30_000)
        if result.exit_code != 0:
            raise RuntimeError(f"could not create {self.scratch} in Platinum sandbox {self.sandbox_id}: "
                               f"{(result.stdout + result.stderr).strip()}")

    def _require(self) -> Any:
        with self._lock:
            if self._closed or self._sandbox is None:
                raise RuntimeError("the Platinum sandbox is not attached (closed or never connected)")
            return self._sandbox

    def resume(self) -> None:
        """Start a stopped sandbox again (a suspended one, or one Platinum's idle timer stopped)."""
        sandbox = self._require()
        logger.info("platinum: starting sandbox %s", sandbox.id)
        sandbox.start(wait_for_running=True, wait_timeout_ms=_START_WAIT_MS)

    def _recreate(self) -> None:
        """The sandbox was deleted outside Hermes: make a new one under the same name."""
        with self._lock:
            if self._closed:
                raise RuntimeError("this Platinum sandbox session is closed")
            old = self.sandbox_id
            self._forget()
            self._sandbox = self._create()
            self._remember()
            self._make_scratch()
            logger.warning("platinum: sandbox %s was gone; continuing in new sandbox %s (shell state reset)",
                           old, self._sandbox.id)
        if self.on_recreate is not None:
            self.on_recreate()

    def _call(self, fn: Callable[[Any], Any], *, recover: bool = True) -> Any:
        """Run one sandbox call, starting a stopped sandbox or (with *recover*) replacing a deleted
        one, once. Calls about a process already running pass ``recover=False``: its sandbox
        is the one that matters, and a replacement would not have it."""
        platinum = _sdk()
        sandbox = self._require()
        try:
            return fn(sandbox)
        except platinum.PlatinumError as exc:
            if is_not_running(exc):
                self.resume()
            elif recover and is_not_found(exc):
                self._recreate()
            else:
                raise
        return fn(self._require())

    def exec(self, command: str, *, timeout_ms: int = 30_000) -> Any:
        """A short shell command through ``exec`` (its process group dies when it returns)."""
        return self.run(["sh", "-c", command], timeout_ms=timeout_ms)

    def run(self, argv: list[str], *, timeout_ms: int = 30_000, recover: bool = True) -> Any:
        """A short argv through ``exec``."""
        return self._call(lambda sandbox: sandbox.exec(list(argv), timeout_ms=timeout_ms), recover=recover)

    def start_process(self, argv: list[str], *, env: dict[str, str] | None = None) -> Any:
        """A managed process: returns at once with a handle (``platinum.Process``)."""
        return self._call(lambda sandbox: sandbox.process.start(list(argv), env=env or None))

    def new_log_path(self) -> str:
        """A fresh file in the scratch directory for one command's output."""
        return f"{self.scratch}/out-{uuid.uuid4().hex}.log"

    def _route(self, suffix: str) -> str:
        return f"/v1/sandboxes/{self._require().id}{suffix}"

    def read_range(self, path: str, offset: int, limit: int) -> tuple[bytes, bool]:
        """Up to *limit* bytes of *path* from *offset*, and whether that reached the end.

        A file that does not exist yet (the command has not opened its log) reads as empty."""
        platinum = _sdk()

        def read(_: Any) -> Any:
            return self._client.request("GET", self._route("/files"), raw_response=True,
                                        query={"path": path, "offset": offset, "limit": limit})
        try:
            response = self._call(read, recover=False)
        except platinum.PlatinumError as exc:
            if _status(exc) == 404 and _code(exc) == "path_not_found":
                return b"", False
            raise
        return response.content, response.headers.get("x-pt-eof", "true").lower() == "true"

    def process_status(self, handle: str, *, wait_ms: int) -> tuple[bool, Optional[int]]:
        """Wait server-side up to *wait_ms* for the process to exit; ``(running, exit status)``."""
        row = self._call(lambda _: self._client.request(
            "GET", self._route(f"/processes/{handle}"), query={"wait_ms": wait_ms},
            timeout=wait_ms / 1000 + 30), recover=False)
        if row.get("running") is True:
            return True, None
        code = row.get("exit_code")
        signal = row.get("signal")
        if isinstance(signal, int) and signal and not isinstance(signal, bool) and not code:
            code = 128 + signal
        return False, int(code or 0)

    def discard_file(self, path: str) -> None:
        """Remove a command's log (and its pid file) in the background; a failure only leaves files
        in the scratch directory, which is removed with the sandbox or at cleanup."""
        def remove() -> None:
            try:
                self.run(["rm", "-f", "--", path, f"{path}.pid"], timeout_ms=15_000, recover=False)
            except Exception:
                logger.debug("platinum: could not remove %s", path, exc_info=True)

        threading.Thread(target=remove, name="platinum-log-cleanup", daemon=True).start()

    def suspend(self) -> None:
        """Stop the sandbox and keep it (memory and disk); the next call starts it again."""
        with self._lock:
            sandbox = self._sandbox
            if sandbox is None or self._closed:
                return
        try:
            sandbox.stop()
            logger.info("platinum: suspended sandbox %s", sandbox.id)
        except Exception as exc:
            if not (is_not_found(exc) or is_not_running(exc)):
                raise

    def close(self) -> None:
        """Stop (persistent) or delete (ephemeral) the sandbox. Safe to repeat. Raises only while
        the sandbox may still be running, and then a later call tries again."""
        with self._lock:
            if self._closed:
                return
            sandbox = self._sandbox
            if sandbox is not None:
                self._release(sandbox)
            self._closed = True
            self._sandbox = None
        close = getattr(self._client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                logger.debug("platinum: client close failed", exc_info=True)

    def _release(self, sandbox: Any) -> None:
        if not self.persistent:
            try:
                sandbox.delete()
                logger.info("platinum: deleted sandbox %s", sandbox.id)
            except Exception as exc:
                if not is_not_found(exc):
                    raise
            return
        try:
            sandbox.exec(["rm", "-rf", "--", self.scratch], timeout_ms=15_000)
        except Exception:
            logger.debug("platinum: scratch cleanup failed in %s", sandbox.id, exc_info=True)
        try:
            sandbox.stop()
            logger.info("platinum: stopped sandbox %s (kept for task %s)", sandbox.id, self._key)
        except Exception as exc:
            if is_not_found(exc):
                self._forget()
            elif not is_not_running(exc):
                raise
