"""The backend against real Platinum sandboxes, outside hosted scopes: commands, persistence,
cleanup, background processes through Hermes's own tools, recovery and the egress settings."""

from __future__ import annotations

import json
import time

import pytest

from hermes_platinum.provider import PlatinumProvider

from live import RUN_ID, MemoryState, SandboxLedger, live_settings, secret

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def ledger():
    ledger = SandboxLedger()
    yield ledger
    states = ledger.sweep()
    print(f"\n[platinum] sandboxes created by this module: {len(states)}; after the sweep: {states}")
    left = {sid: state for sid, state in states.items() if state not in ("gone", "deleted", "deleting")}
    assert not left, f"sandboxes left behind: {left}"


def make_provider(ledger: SandboxLedger, state: MemoryState | None = None, **settings) -> PlatinumProvider:
    return PlatinumProvider(setting=live_settings(**settings).get, secret=secret, state=state or MemoryState(),
                            client_factory=ledger.client_factory, metadata={"hermes_test_run": RUN_ID})


def sandbox_state(ledger: SandboxLedger, sandbox_id: str) -> str:
    from platinum import NotFoundError

    client = ledger.client_factory(secret("PLATINUM_API_KEY"), live_settings()["platinum_api_url"])
    try:
        return str(client.sandboxes.get(sandbox_id).get("state"))
    except NotFoundError:
        return "gone"
    finally:
        client.close()


@pytest.fixture
def env(ledger):
    environment = make_provider(ledger).create_environment(cwd="~", timeout=60, task_id=f"cmd-{RUN_ID}")
    try:
        yield environment
    finally:
        environment.cleanup()


def test_commands_keep_cwd_and_env_and_merge_stderr(env):
    assert env.cwd == "/root"
    first = env.execute("echo out; echo err >&2; cd /tmp && export HERMES_PT=1")
    assert first["returncode"] == 0 and first["output"] == "out\nerr\n"
    second = env.execute("pwd; echo $HERMES_PT")
    assert second["output"] == "/tmp\n1\n"
    assert env.execute("exit 7")["returncode"] == 7
    assert env.execute("pwd", cwd="/usr")["output"] == "/usr\n"


def test_stdin_timeout_and_large_output(env):
    payload = "line\n" * 300_000  # 1.5 MB: several stdin writes
    assert env.execute("wc -c", stdin_data=payload)["output"].strip() == str(len(payload))
    started = time.monotonic()
    timed_out = env.execute("sleep 60", timeout=3)
    assert timed_out["returncode"] == 124 and time.monotonic() - started < 15
    big = env.execute("seq 1 300000")  # about 2 MB, more than the 256 KiB the guest keeps per stream
    lines = big["output"].splitlines()
    assert big["returncode"] == 0 and lines[0] == "1" and lines[-1] == "300000" and len(lines) == 300_000


def test_background_job_outlives_its_command_and_a_kill_stops_the_whole_command(env):
    """As on the local backend: ``cmd &`` keeps running after the command returns; a timeout or an
    interrupt kills everything the command started in the foreground."""
    assert env.execute("sleep 300 & echo $! > /tmp/bg.pid")["returncode"] == 0
    assert env.execute('kill -0 "$(cat /tmp/bg.pid)" && echo alive')["output"] == "alive\n"
    killed = env.execute("bash -c 'sleep 200; echo late' | cat", timeout=2)
    assert killed["returncode"] == 124
    time.sleep(1)
    # Exact argv match: a pattern search would also match the shell running this check.
    assert env.execute("ps -eo args= | grep -cx 'sleep 200' || true")["output"] == "0\n"


def test_host_environment_and_the_key_stay_out_of_the_sandbox(env, monkeypatch):
    monkeypatch.setenv("HERMES_PT_HOST_ONLY", "host-value")
    result = env.execute('echo "${HERMES_PT_HOST_ONLY:-unset} ${PLATINUM_API_KEY:-unset} ${PT_TOKEN:-unset}"')
    assert result["output"] == "unset unset unset\n"


def test_command_longer_than_one_exec_call(env):
    """A plain ``exec`` call stops at about 85 s; managed processes have no such cap."""
    result = env.execute("sleep 95; echo finished", timeout=150)
    assert result["returncode"] == 0 and result["output"] == "finished\n"


def test_persistent_sandbox_is_stopped_and_resumed(ledger):
    state = MemoryState()
    task = f"persist-{RUN_ID}"
    first = make_provider(ledger, state, platinum_persistent=True).create_environment(cwd="~", timeout=60, task_id=task)
    sandbox_id = first.sandbox_id
    first.execute("echo kept > /root/marker.txt")
    first.cleanup()
    deadline = time.monotonic() + 60
    while sandbox_state(ledger, sandbox_id) not in ("stopped", "archived") and time.monotonic() < deadline:
        time.sleep(1)
    assert sandbox_state(ledger, sandbox_id) == "stopped"
    second = make_provider(ledger, state, platinum_persistent=True).create_environment(
        cwd="~", timeout=60, task_id=task)
    try:
        assert second.sandbox_id == sandbox_id
        assert second.execute("cat /root/marker.txt")["output"] == "kept\n"
    finally:
        second.cleanup()
    # The same profile with its recorded id lost finds the sandbox again by its name.
    third = make_provider(ledger, _copy_salt(state),
                          platinum_persistent=True).create_environment(cwd="~", timeout=60, task_id=task)
    try:
        assert third.sandbox_id == sandbox_id
    finally:
        third.cleanup()


def _copy_salt(state: MemoryState) -> MemoryState:
    copy = MemoryState()
    copy.set("install_id", state.get("install_id"))
    return copy


def test_ephemeral_sandbox_is_deleted_at_cleanup(ledger):
    environment = make_provider(ledger).create_environment(cwd="~", timeout=60, task_id=f"eph-{RUN_ID}")
    sandbox_id = environment.sandbox_id
    assert environment.execute("true")["returncode"] == 0
    environment.cleanup()
    environment.cleanup()  # safe to repeat
    deadline = time.monotonic() + 60
    while sandbox_state(ledger, sandbox_id) not in ("gone", "deleted") and time.monotonic() < deadline:
        time.sleep(1)
    assert sandbox_state(ledger, sandbox_id) in ("gone", "deleted")


def test_stopped_outside_hermes_is_started_and_deleted_outside_is_replaced(ledger, env):
    client = ledger.client_factory(secret("PLATINUM_API_KEY"), live_settings()["platinum_api_url"])
    try:
        client.sandboxes.connect(env.sandbox_id).stop(wait_for_stopped=True)
        assert env.execute("echo back")["output"] == "back\n"
        old = env.sandbox_id
        client.sandboxes.delete(old)
        deadline = time.monotonic() + 60
        while sandbox_state(ledger, old) not in ("gone", "deleted") and time.monotonic() < deadline:
            time.sleep(1)
        assert env.execute("echo replaced")["output"] == "replaced\n"
        assert env.sandbox_id != old
    finally:
        client.close()


def test_background_process_through_hermes_tools(ledger, monkeypatch):
    """``terminal(background=true)`` and ``process_manage`` on this backend, as an agent uses them."""
    import tools.schemas  # noqa: F401
    from agent import terminal_env_registry as registry
    from terminal_backends import process_registry
    from terminal_backends.conformance import call_tool
    from terminal_backends.lifecycle import cleanup_all_environments
    from tools import terminal_tool

    registry._reset_for_tests()
    provider = make_provider(ledger)
    registry.register_provider(provider)
    monkeypatch.setenv("TERMINAL_ENV", provider.name)
    monkeypatch.setattr(terminal_tool, "_active_environments", {})
    monkeypatch.setattr(terminal_tool, "_last_activity", {})
    monkeypatch.setattr(process_registry.process_registry, "_running", {})
    monkeypatch.setattr(process_registry.process_registry, "_finished", {})
    try:
        foreground = call_tool("terminal", {"command": "echo fg; uname -s"}, task_id="bg-task")
        assert foreground.get("exit_code") == 0 and "fg\nLinux" in foreground.get("output", ""), foreground
        key = call_tool("terminal", {"command": 'echo "key=${PLATINUM_API_KEY:-unset}"'}, task_id="bg-task")
        assert key.get("output") == "key=unset", key
        started = call_tool("terminal", {"command": "for i in 1 2 3; do echo tick $i; sleep 1; done; echo bg-done",
                                         "background": True}, task_id="bg-task")
        session_id = started.get("session_id")
        assert session_id, started
        deadline = time.monotonic() + 60
        polled: dict = {}
        while time.monotonic() < deadline:
            polled = call_tool("process_manage", {"action": "poll", "session_id": session_id}, task_id="bg-task")
            if polled.get("status") == "exited":
                break
            time.sleep(1)
        assert polled.get("status") == "exited" and polled.get("exit_code") == 0, polled
        log = call_tool("process_manage", {"action": "log", "session_id": session_id}, task_id="bg-task")
        assert "bg-done" in json.dumps(log), log
        written = call_tool("write_file", {"path": "/root/notes/a.txt", "content": "hello\n"}, task_id="bg-task")
        assert not written.get("error"), written
        read = call_tool("read_file", {"path": "/root/notes/a.txt"}, task_id="bg-task")
        assert "hello" in json.dumps(read), read
        first = call_tool("execute_code", {"code": "x = 41\nprint('set')"}, task_id="bg-task")
        assert first.get("status") == "success", first
        second = call_tool("execute_code", {"code": "print(x + 1)"}, task_id="bg-task")
        assert second.get("status") == "success" and "42" in second.get("output", ""), second
        assert (second.get("kernel") or {}).get("reused") is True, second
    finally:
        cleanup_all_environments()
        registry._reset_for_tests()


def test_no_internet_and_allow_list(ledger):
    probe = ("python3 -c \"import urllib.request,sys; "
             "sys.stdout.write(str(urllib.request.urlopen(sys.argv[1], timeout=8).status))\" {url}")
    closed = make_provider(ledger, platinum_internet=False).create_environment(
        cwd="~", timeout=60, task_id=f"net-off-{RUN_ID}")
    try:
        assert closed.execute(probe.format(url="https://example.com"))["returncode"] != 0
    finally:
        closed.cleanup()
    listed = make_provider(ledger, platinum_allow_out=["example.com"]).create_environment(
        cwd="~", timeout=60, task_id=f"net-list-{RUN_ID}")
    try:
        allowed = listed.execute(probe.format(url="https://example.com"))
        assert allowed["returncode"] == 0 and allowed["output"].strip() == "200", allowed
        assert listed.execute(probe.format(url="https://www.wikipedia.org"))["returncode"] != 0
    finally:
        listed.cleanup()
