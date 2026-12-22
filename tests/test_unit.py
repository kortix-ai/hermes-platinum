"""Offline tests: no network, no sandbox. Fakes stand in for the Platinum SDK client and sandbox."""

from __future__ import annotations

import io
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest
from platinum import ConflictError, NotFoundError

import hermes_platinum as package
from hermes_platinum import environment as environment_module
from hermes_platinum import legacy, processes
from hermes_platinum._compat import HAS_SDK
from hermes_platinum.environment import PlatinumBackend, PlatinumEnvironment
from hermes_platinum.processes import CommandHandle, kill_argv, script_argv, service_argv
from hermes_platinum.provider import PlatinumProvider
from hermes_platinum.sandbox import SandboxSession, sandbox_name
from hermes_platinum.settings import PlatinumSettings

from live import MemoryState

# -- settings ------------------------------------------------------------------------------------


def read_settings(**values: Any) -> PlatinumSettings:
    return PlatinumSettings.read(values.get, lambda name: None)


def test_settings_defaults_and_create_options():
    settings = read_settings()
    assert (settings.api_url, settings.template, settings.persistent) == ("https://api.platinum.dev", "pt-base", None)
    assert settings.create_options() == {"template": "pt-base", "auto_stop_minutes": 30}


def test_settings_parse_and_map_to_create_options():
    settings = read_settings(platinum_persistent="false", platinum_cpu="2", platinum_ram_mb=2048,
                             platinum_region="eu-west", platinum_allow_out="example.com, *.github.com",
                             platinum_auto_stop_minutes=0)
    assert settings.persistent is False
    assert settings.create_options() == {
        "template": "pt-base", "auto_stop_minutes": 0, "cpu": 2, "ram_mb": 2048, "region": "eu-west",
        "network": {"allow_out": ["example.com", "*.github.com"], "deny_out": ["0.0.0.0/0"]}}
    assert read_settings(platinum_internet=False).create_options()["allow_internet_access"] is False


@pytest.mark.parametrize("bad", [{"platinum_api_url": "http://example.com"}, {"platinum_cpu": "two"},
                                 {"platinum_persistent": "maybe"}, {"platinum_allow_out": 5}])
def test_settings_reject_bad_values(bad):
    with pytest.raises(ValueError):
        read_settings(**bad)


def test_api_url_falls_back_to_declared_env():
    settings = PlatinumSettings.read({}.get, {"PLATINUM_API_URL": "https://api-dev.platinum.dev/"}.get)
    assert settings.api_url == "https://api-dev.platinum.dev"


# -- argv ----------------------------------------------------------------------------------------


def test_script_argv_runs_the_script_in_its_own_group_writing_to_the_log():
    argv = script_argv("echo hi", login=False, has_stdin=False, log_path="/tmp/x/out.log")
    assert argv[:2] == ["bash", "-c"] and argv[3:] == ["/tmp/x/out.log", "echo hi"]
    wrapper = argv[2]
    assert wrapper.startswith('exec >>"$0" 2>&1 </dev/null; set -m; bash -c "$1" &')
    assert 'echo $! > "$0.pid"' in wrapper and wrapper.endswith("wait $!")
    login = script_argv("echo hi", login=True, has_stdin=True, log_path="/l")[2]
    assert "</dev/null" not in login and 'bash -l -c "$1"' in login
    assert service_argv(["srv", 1]) == ["/bin/sh", "-c", 'exec "$@"', "sh", "srv", "1"]
    assert kill_argv("/l")[-1] == "/l" and 'kill -KILL -- "-$p"' in kill_argv("/l")[2]


# -- command handle ------------------------------------------------------------------------------


class FakeProcess:
    def __init__(self, handle: str = "p_1") -> None:
        self.handle = handle
        self.stdin_writes: list[tuple[bytes, bool]] = []
        self.killed = False

    def stdin(self, data: bytes, close: bool = False) -> int:
        self.stdin_writes.append((bytes(data), close))
        return len(data)

    def kill(self) -> None:
        self.killed = True


class FakeCommandSession:
    """A session whose process writes *chunks* to its log, one per status poll, then exits."""

    def __init__(self, chunks: list[bytes], code: int = 0, *, polls_before_exit: int | None = None) -> None:
        self.chunks = list(chunks)
        self.code = code
        self.log = b""
        self.polls = 0
        self.polls_before_exit = len(chunks) if polls_before_exit is None else polls_before_exit
        self.process = FakeProcess()
        self.started: list[list[str]] = []
        self.discarded: list[str] = []
        self.reads: list[tuple[int, int]] = []

    def start_process(self, argv: list[str], **_: Any) -> FakeProcess:
        self.started.append(argv)
        return self.process

    def process_status(self, handle: str, *, wait_ms: int) -> tuple[bool, int | None]:
        if self.chunks:
            self.log += self.chunks.pop(0)
        self.polls += 1
        if self.process.killed:
            return False, 137
        return (True, None) if self.polls <= self.polls_before_exit else (False, self.code)

    def read_range(self, path: str, offset: int, limit: int) -> tuple[bytes, bool]:
        self.reads.append((offset, limit))
        data = self.log[offset:offset + limit]
        return data, offset + len(data) >= len(self.log)

    def discard_file(self, path: str) -> None:
        self.discarded.append(path)

    def run(self, argv: list[str], *, timeout_ms: int = 30_000, recover: bool = True) -> Any:
        self.group_kills = getattr(self, "group_kills", 0) + 1
        return SimpleNamespace(exit_code=0, stdout="", stderr="")


def run_command(session: Any, *, stdin: str | None = None) -> tuple[str, int | None, CommandHandle]:
    handle = CommandHandle(session, "true", login=False, stdin=stdin, log_path="/tmp/s/out.log")
    output = handle.stdout.read()  # read while it runs, as Hermes's drain thread does: the pipe is bounded
    assert handle.wait(10) is not None
    return output, handle.returncode, handle


def test_command_delivers_every_byte_in_order_and_its_status():
    output, code, _ = run_command(FakeCommandSession([b"one\n", b"", b"two\n", b"three\n"], code=3))
    assert (output, code) == ("one\ntwo\nthree\n", 3)


def test_large_output_is_read_in_ranges_without_loss(monkeypatch):
    monkeypatch.setattr(processes, "READ_CHUNK", 1000)
    payload = b"".join(f"{n}\n".encode() for n in range(1, 30001))
    session = FakeCommandSession([payload])
    output, code, _ = run_command(session)
    assert output.encode() == payload and code == 0
    assert len(session.reads) > len(payload) // 1000
    assert session.discarded == ["/tmp/s/out.log"]


def test_stdin_is_sent_in_chunks_and_closed(monkeypatch):
    monkeypatch.setattr(processes, "STDIN_CHUNK", 4)
    session = FakeCommandSession([b"ok"], polls_before_exit=3)
    run_command(session, stdin="abcdefghij")
    deadline = time.monotonic() + 5
    while len(session.process.stdin_writes) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert session.process.stdin_writes == [(b"abcd", False), (b"efgh", False), (b"ij", True)]
    assert "</dev/null" not in session.started[0][2]


def test_kill_stops_the_group_and_reports_it():
    session = FakeCommandSession([b"partial\n"], polls_before_exit=10**9)
    handle = CommandHandle(session, "sleep 600", login=False, stdin=None, log_path="/l")
    time.sleep(0.2)
    assert handle.poll() is None
    handle.kill()
    assert handle.wait(5) == 137 and session.process.killed and session.group_kills == 1


def test_unreachable_sandbox_reports_the_kill_after_a_grace(monkeypatch):
    monkeypatch.setattr(processes, "KILL_GRACE_S", 0.2)
    monkeypatch.setattr(processes, "MAX_POLL_FAILURES", 10**9)

    class Hung(FakeCommandSession):
        def process_status(self, handle, *, wait_ms):
            time.sleep(0.05)
            raise ConnectionError("unreachable")

    handle = CommandHandle(Hung([]), "sleep 600", login=False, stdin=None, log_path="/l")
    handle.kill()
    assert handle.wait(5) == processes.KILLED_RC


def test_lost_contact_is_a_failure_not_a_hang(monkeypatch):
    monkeypatch.setattr(processes, "MAX_POLL_FAILURES", 3)

    class Broken(FakeCommandSession):
        def process_status(self, handle, *, wait_ms):
            raise ConnectionError("gone")

    output, code, _ = run_command(Broken([]))
    assert code == 255 and "lost contact" in output


# -- sandbox session -----------------------------------------------------------------------------


class FakeSandbox:
    def __init__(self, client: "FakeClient", sandbox_id: str, name: str | None, state: str = "running") -> None:
        self.client, self.id, self.name, self.state = client, sandbox_id, name, state
        self.process = SimpleNamespace(start=self._start_process)
        self.fail_next_start: Exception | None = None

    def refresh(self) -> dict:
        return {"id": self.id, "name": self.name, "state": self.state}

    def start(self, wait_for_running: bool = False, wait_timeout_ms: int | None = None) -> dict:
        self.client.calls.append(("start", self.id))
        self.state = "running"
        return {"state": "running"}

    def stop(self, *args: Any, **kwargs: Any) -> dict:
        self.client.calls.append(("stop", self.id))
        self.state = "stopped"
        return {"state": "stopped"}

    def delete(self) -> None:
        self.client.calls.append(("delete", self.id))
        self.client.sandboxes.rows.pop(self.id, None)

    def wait_running(self, timeout: float = 30.0) -> dict:
        self.state = "running"
        return self.refresh()

    def exec(self, argv: list[str], timeout_ms: int = 30_000) -> Any:
        self.client.calls.append(("exec", self.id, " ".join(argv)))
        return SimpleNamespace(exit_code=0, stdout="", stderr="")

    def _start_process(self, argv: list[str], env: dict | None = None) -> Any:
        if self.fail_next_start is not None:
            error, self.fail_next_start = self.fail_next_start, None
            raise error
        if self.id not in self.client.sandboxes.rows:
            raise NotFoundError(404, {}, "no such sandbox", code="sandbox_not_found")
        if self.state != "running":
            raise ConflictError(409, {}, "not running", code="sandbox_not_running")
        self.client.calls.append(("process", self.id))
        return FakeProcess(f"p_{len(self.client.calls)}")


class FakeSandboxes:
    def __init__(self, client: "FakeClient") -> None:
        self.client = client
        self.rows: dict[str, FakeSandbox] = {}

    def create(self, *, name: str | None = None, **options: Any) -> FakeSandbox:
        if name and any(row.name == name for row in self.rows.values()):
            raise ConflictError(409, {}, "name taken", code="name_taken")
        sandbox = FakeSandbox(self.client, f"sbx_{len(self.rows) + len(self.client.calls)}", name)
        self.rows[sandbox.id] = sandbox
        self.client.created.append(options | {"name": name})
        return sandbox

    def connect(self, sandbox_id: str) -> FakeSandbox:
        if sandbox_id not in self.rows:
            raise NotFoundError(404, {}, "no such sandbox", code="sandbox_not_found")
        return self.rows[sandbox_id]

    def iter(self, page_size: int = 100):
        for row in reversed(list(self.rows.values())):
            yield {"id": row.id, "name": row.name, "state": row.state}


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.created: list[dict] = []
        self.sandboxes = FakeSandboxes(self)
        self.closed = False

    def close(self) -> None:
        self.closed = True


def session(client: FakeClient, *, persistent: bool, state: MemoryState | None = None, key: str = "task-1",
            **settings: Any) -> SandboxSession:
    return SandboxSession(client, read_settings(**settings), key=key, persistent=persistent, state=state)


def test_ephemeral_sandbox_has_no_name_and_is_deleted():
    client = FakeClient()
    s = session(client, persistent=False)
    s.connect()
    assert client.created[0]["name"] is None and client.created[0]["template"] == "pt-base"
    assert client.created[0]["metadata"]["hermes_task"] == "task-1"
    assert any(call[0] == "exec" and "mkdir -p -m 700" in call[2] for call in client.calls)
    sandbox_id = s.sandbox_id
    s.close()
    s.close()  # safe to repeat
    assert [call for call in client.calls if call[0] in ("delete", "stop")] == [("delete", sandbox_id)]
    assert client.closed


def test_persistent_names_are_salted_per_profile_and_resumed_by_id():
    state = MemoryState()
    client = FakeClient()
    first = session(client, persistent=True, state=state)
    first.connect()
    sandbox_id = first.sandbox_id
    assert first.name == sandbox_name(str(state.get("install_id")), "task-1")
    assert session(FakeClient(), persistent=True, state=MemoryState()).name != first.name
    first.close()
    assert ("stop", sandbox_id) in client.calls and ("delete", sandbox_id) not in client.calls
    second = session(client, persistent=True, state=state)
    second.connect()
    assert second.sandbox_id == sandbox_id and ("start", sandbox_id) in client.calls
    assert len(client.created) == 1


def test_a_lost_id_is_found_again_by_name():
    state = MemoryState()
    client = FakeClient()
    first = session(client, persistent=True, state=state)
    first.connect()
    state.delete(f"sandbox:{first.name}")
    second = session(client, persistent=True, state=state)
    second.connect()
    assert second.sandbox_id == first.sandbox_id and len(client.created) == 1


def test_a_stopped_sandbox_is_started_and_a_deleted_one_replaced():
    client = FakeClient()
    s = session(client, persistent=False)
    s.connect()
    sandbox = client.sandboxes.rows[s.sandbox_id]
    sandbox.state = "stopped"
    s.start_process(["true"])
    assert ("start", sandbox.id) in client.calls
    recreated = []
    s.on_recreate = lambda: recreated.append(True)
    client.sandboxes.rows.pop(sandbox.id)
    s.start_process(["true"])
    assert s.sandbox_id != sandbox.id and recreated == [True] and len(client.created) == 2


# -- provider and environment --------------------------------------------------------------------


def test_provider_declares_a_remote_hosted_backend():
    provider = PlatinumProvider(setting={}.get, secret={}.get)
    assert provider.name == "platinum" and provider.is_remote and provider.is_container
    assert provider.serves_hosted_scopes and provider.session_isolated_when_nonpersistent
    assert provider.default_cwd == "~"
    assert {"PLATINUM_API_KEY", "PT_TOKEN"} <= provider.strip_env_keys
    assert provider.is_available() is False and provider.probe()[0] == "needs_setup"
    with pytest.raises(ValueError, match="PLATINUM_API_KEY"):
        provider.create_environment(cwd="~", timeout=10)
    keyed = PlatinumProvider(setting={}.get, secret={"PLATINUM_API_KEY": "k"}.get)
    assert keyed.is_available() and keyed.probe() == ("ready", "")


def test_environment_implements_the_hosted_operation_interface():
    from terminal_backends.hosted_scope import require_hosted_interface

    shell = SimpleNamespace(cwd="/root", execute=lambda command, cwd="", **kw: {"output": command, "returncode": 0},
                            get_temp_dir=lambda: "/tmp/hermes-x", cleanup=lambda: None)
    backend = PlatinumBackend(SimpleNamespace(sandbox_id="sbx_1", suspend=lambda: None))
    env = PlatinumEnvironment(shell, backend)
    require_hosted_interface(env, "platinum")
    assert env.execute("echo", scope=object())["output"] == "echo"
    assert env.cwd == "/root"
    env._hermes_backend_name = "platinum"
    assert shell._hermes_backend_name == "platinum"


def test_long_lived_processes_start_attach_and_stop(monkeypatch):
    class Streamed(FakeProcess):
        def __init__(self) -> None:
            super().__init__("p_srv")
            self.lines: list[bytes] = []
            self.done = threading.Event()

        def stdin(self, data: bytes, close: bool = False) -> int:
            self.lines.append(bytes(data))
            return len(data)

        def stream(self, encoding: str = "utf8"):
            sent = 0
            while not self.done.is_set():
                while sent < len(self.lines):
                    yield SimpleNamespace(type="stdout", data=self.lines[sent], dropped=0)
                    sent += 1
                time.sleep(0.01)
            yield SimpleNamespace(type="exit", exit_code=137, exit_signal=9)

        def kill(self) -> None:
            self.done.set()

    started: list[Any] = []

    def start_process(argv: list[str], env: dict | None = None) -> Streamed:
        started.append((argv, env))
        return Streamed()

    session = SimpleNamespace(sandbox_id="sbx_1", start_process=start_process)
    env = PlatinumEnvironment(SimpleNamespace(), PlatinumBackend(session))
    stream = env.start_process("mcp", ["srv", "--x"], child_env={"A": 1})
    assert started[0] == (["/bin/sh", "-c", 'exec "$@"', "sh", "srv", "--x"], {"A": "1"})
    with pytest.raises(ValueError, match="already running"):
        env.start_process("mcp", ["srv"])
    attached = env.attach_process("mcp")
    attached.stdin.write(b"ping\n")
    attached.stdin.flush()
    assert attached.stdout.readline() == b"ping\n" and stream.poll() is None
    assert env.stop_process("mcp") is True
    assert env.attach_process("mcp") is None and env.stop_process("mcp") is False


@pytest.mark.skipif(not HAS_SDK, reason="this Hermes has no hermes_sdk")
def test_sdk_hermes_gets_one_provider_factory_and_no_register():
    from hermes_sdk.testing import FakeServices

    assert package.plugin.provider_factories == (package.platinum_provider,)
    assert not hasattr(package, "register")
    services = FakeServices(settings={"platinum_template": "my-template"},
                            secrets={"PLATINUM_API_KEY": "k"}, state={})
    provider = package.platinum_provider(services)
    assert isinstance(provider, PlatinumProvider) and provider.is_available()
    assert PlatinumSettings.read(provider._setting, provider._secret).template == "my-template"


class FakeNativeContext:
    """The parts of Hermes v1.0.8's ``PluginContext`` the native path uses."""

    def __init__(self, settings: dict) -> None:
        self.settings = settings
        self.state = SimpleNamespace(data={})
        self.state.get = lambda key, default=None: self.state.data.get(key, default)
        self.state.set = lambda key, value: self.state.data.__setitem__(key, value)
        self.registered: list = []

    def get_config(self, key: str, default: Any = None) -> Any:
        return self.settings.get(key, default)

    def register_terminal_environment_provider(self, provider: Any) -> None:
        self.registered.append(provider)


def test_native_api_registers_the_same_provider(monkeypatch):
    monkeypatch.setenv("PLATINUM_API_KEY", "k")
    ctx = FakeNativeContext({"platinum_template": "native-template"})
    if HAS_SDK:
        assert not hasattr(package, "register")
        provider = legacy.native_provider(ctx)
    else:
        assert not hasattr(package, "plugin")
        package.register(ctx)
        [provider] = ctx.registered
    assert isinstance(provider, PlatinumProvider) and provider.is_available()
    assert PlatinumSettings.read(provider._setting, provider._secret).template == "native-template"
    state = legacy.NativeState(ctx.state)
    state.set("install_id", "abc")
    state.delete("install_id")
    assert state.get("install_id") is None


def test_stdout_pipe_is_a_real_descriptor():
    """Hermes's drain thread select()s on the handle's stdout descriptor."""
    _, _, handle = run_command(FakeCommandSession([b"x"]))
    assert isinstance(handle.stdout, io.TextIOWrapper)
    assert environment_module.CommandHandle is CommandHandle
