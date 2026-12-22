"""End-to-end check of an INSTALLED plugin: Hermes's own plugin discovery loads it, then the agent's
tools run through it. Not collected by pytest.

    hermes plugins enable platinum                  # in the HERMES_HOME under test
    hermes config set terminal.backend platinum
    hermes config set terminal.container_persistent false
    PLATINUM_API_KEY=... python tests/e2e_installed.py   # with the Python of Hermes's runtime environment

Creates one sandbox and deletes it at the end (container_persistent false).
"""

from __future__ import annotations

import json
import time


def main() -> None:
    from hermes_cli.plugins import discover_plugins

    discover_plugins()
    import tools.schemas  # noqa: F401  registers the tools
    from agent.terminal_env_registry import plugin_backend_names
    from terminal_backends.lifecycle import cleanup_all_environments, get_active_env
    from tools.registry import registry

    print("terminal backends registered by plugins:", plugin_backend_names())

    def call(name: str, args: dict) -> dict:
        started = time.monotonic()
        raw = registry.dispatch(name, args, task_id="e2e")
        result = json.loads(raw) if isinstance(raw, str) else raw
        print(f"{name} {json.dumps(args)[:60]} -> {json.dumps(result)[:200]} ({time.monotonic() - started:.2f}s)")
        return result

    try:
        call("terminal", {"command": "uname -sm; whoami; pwd"})
        env = get_active_env("e2e")
        print("environment:", type(env).__name__, getattr(env, "sandbox_id", None))
        call("write_file", {"path": "/root/demo/hello.py", "content": "print('hello from platinum')\n"})
        call("terminal", {"command": "python3 /root/demo/hello.py"})
        call("read_file", {"path": "/root/demo/hello.py"})
        call("patch", {"path": "/root/demo/hello.py", "old_string": "hello", "new_string": "hi"})
        call("search_files", {"pattern": "platinum", "path": "/root/demo"})
        call("execute_code", {"code": "import platform; print(platform.machine())"})
    finally:
        cleanup_all_environments()
        print("cleaned up")


if __name__ == "__main__":
    main()
