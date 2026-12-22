"""Hermes's hosted-backend conformance suite (``terminal_backends/conformance.py``) against real
Platinum sandboxes.

Core runs these checks against ``RecordingSandboxProvider``, a stub that records the identity each
sandbox was created for and every call it receives. Here the same two records (``created`` and
``calls``) are kept by a thin recorder around the real Platinum environment, so every check drives
Hermes's real tools through the tool registry and every command runs in a Platinum sandbox.

The one fixture difference: ``foreign_handle_refused`` starts a long-lived process named ``srv``
and expects it to echo its input, which is what the stub's in-process ``cat`` does. Each test
sandbox therefore gets ``/usr/local/bin/srv`` (``exec cat``) when it is created.
"""

from __future__ import annotations

from typing import Any, Optional

import pytest

from hermes_platinum.provider import PlatinumProvider

from live import RUN_ID, MemoryState, SandboxLedger, live_settings, secret

pytestmark = pytest.mark.live

SRV_SHIM = "printf '#!/bin/sh\\nexec cat\\n' > /usr/local/bin/srv && chmod 755 /usr/local/bin/srv"


def _conformance():
    from terminal_backends import conformance

    return conformance


class RecordingEnvironment:
    """Records each hosted operation the way the core stub does, then runs it in Platinum."""

    uses_host_filesystem = False

    def __init__(self, provider: "RecordingPlatinumProvider", identity: Any, inner: Any) -> None:
        object.__setattr__(self, "_provider", provider)
        object.__setattr__(self, "_identity", identity)
        object.__setattr__(self, "_inner", inner)

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_inner"), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._inner, name, value)

    def _record(self, op: str, scope: Any, command: str = "", stdin: Optional[str] = None) -> None:
        call = _conformance().Call(self._identity, op, scope, command, stdin or "")
        self._provider.calls.append(call)

    def execute(self, command: str, cwd: str = "", *, scope: Any, stdin_data: Optional[str] = None, **kw: Any) -> dict:
        self._record("execute", scope, command, stdin_data)
        return self._inner.execute(command, cwd, scope=scope, stdin_data=stdin_data, **kw)

    def get_temp_dir(self, *, scope: Any) -> str:
        return self._inner.get_temp_dir(scope=scope)

    def fetch_realpath(self, remote_path: str, *, scope: Any) -> Optional[str]:
        self._record("fetch_realpath", scope, remote_path)
        return self._inner.fetch_realpath(remote_path, scope=scope)

    def fetch_file(self, remote_path: str, local_dest: Any, *, max_bytes: int, scope: Any) -> None:
        self._record("fetch_file", scope, remote_path)
        return self._inner.fetch_file(remote_path, local_dest, max_bytes=max_bytes, scope=scope)

    def cleanup(self, *, scope: Any) -> None:
        self._record("cleanup", scope)
        self._inner.cleanup(scope=scope)

    def stop_idle(self, *, scope: Any) -> None:
        self._record("stop_idle", scope)
        self._inner.stop_idle(scope=scope)

    def start_process(self, name: str, argv: list[str], *, child_env: Optional[dict] = None, scope: Any) -> Any:
        self._record("start_process", scope, " ".join(argv))
        return self._inner.start_process(name, argv, child_env=child_env, scope=scope)

    def attach_process(self, name: str, *, scope: Any) -> Any:
        self._record("attach_process", scope, name)
        return self._inner.attach_process(name, scope=scope)

    def stop_process(self, name: str, *, scope: Any) -> bool:
        self._record("stop_process", scope, name)
        return self._inner.stop_process(name, scope=scope)


class RecordingPlatinumProvider(PlatinumProvider):
    """The real provider, plus the ``created`` and ``calls`` records the conformance checks read."""

    def __init__(self, ledger: SandboxLedger) -> None:
        super().__init__(setting=live_settings().get, secret=secret, state=MemoryState(),
                         client_factory=ledger.client_factory, metadata={"hermes_test_run": RUN_ID})
        self.created: list[Any] = []
        self.calls: list[Any] = []
        self.environments: list[RecordingEnvironment] = []

    def create_environment(self, **kwargs: Any) -> Any:
        sandbox, scope = kwargs["sandbox"], kwargs["scope"]
        assert kwargs["task_id"] == sandbox.key, "a hosted sandbox is created by its identity, never a task id"
        assert (scope.tenant, scope.agent) == (sandbox.tenant, sandbox.agent)
        env = super().create_environment(**kwargs)
        shim = env._backend.session.exec(SRV_SHIM)
        assert shim.exit_code == 0, shim.stderr
        self.created.append(sandbox)
        recorder = RecordingEnvironment(self, sandbox, env)
        self.environments.append(recorder)
        return recorder

    def release_all(self) -> None:
        for recorder in self.environments:
            try:
                recorder._inner.cleanup()
            except Exception:
                pass


@pytest.fixture(scope="module")
def ledger():
    ledger = SandboxLedger()
    yield ledger
    states = ledger.sweep()
    print(f"\n[platinum] sandboxes created by this module: {len(states)}; after the sweep: {states}")
    left = {sid: state for sid, state in states.items() if state not in ("gone", "deleted", "deleting")}
    assert not left, f"sandboxes left behind: {left}"


@pytest.fixture
def provider(monkeypatch, ledger):
    import tools.schemas  # noqa: F401  registers the tools the checks dispatch
    from agent import terminal_env_registry as registry
    from terminal_backends import process_registry
    from tools import terminal_tool
    from tools.builtin.files import tool as file_tools

    registry._reset_for_tests()
    provider = RecordingPlatinumProvider(ledger)
    registry.register_provider(provider)
    monkeypatch.setenv("TERMINAL_ENV", provider.name)
    monkeypatch.setattr(terminal_tool, "_active_environments", {})
    monkeypatch.setattr(terminal_tool, "_last_activity", {})
    monkeypatch.setattr(file_tools, "_file_ops_cache", {})
    monkeypatch.setattr(process_registry.process_registry, "_running", {})
    monkeypatch.setattr(process_registry.process_registry, "_finished", {})
    try:
        yield provider
    finally:
        provider.release_all()
        registry._reset_for_tests()


@pytest.fixture
def host_dir(tmp_path):
    path = tmp_path / "host-workspace"
    path.mkdir()
    return path


def _scopes():
    conformance = _conformance()
    return conformance.hosted_scope_for("agent-a"), conformance.hosted_scope_for("agent-b")


def _check_names() -> list[str]:
    return [name for name, _ in _conformance().checks()]


@pytest.mark.parametrize("name", _check_names())
def test_conformance(name, provider, host_dir):
    check = dict(_conformance().checks())[name]
    a, b = _scopes()
    if name in ("file_tools_never_touch_host", "media_never_read_on_host"):
        check(provider, a, host_dir)
    else:
        check(provider, a, b)


def test_same_agent_in_another_tenant_gets_its_own_sandbox(provider):
    conformance = _conformance()
    a = conformance.hosted_scope_for("agent-a")
    other = conformance.hosted_scope_for("agent-a", tenant="globex")
    conformance.check_tools_address_own_sandbox(provider, a, other)
