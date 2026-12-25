# Platinum terminal backend for Hermes Agent

Run Hermes Agent's terminal, file and code tools in a [Platinum](https://platinum.dev) cloud sandbox,
a Linux microVM, instead of on your machine. Each Hermes task gets its own sandbox. Under a hosted
scope, each agent gets one.

```yaml
# ~/.hermes/config.yaml
terminal:
  backend: platinum
```

What you get:

- **One sandbox per task or agent.** Created on the first command, from the `pt-base` template by
  default. On `pt-base`, commands run as `root` and start in `/root`.
- **Persistent mode.** At the end of a session the sandbox is stopped, not deleted, and the next
  session for the same task starts it again with its files (and, when Platinum saved memory, its
  processes). Turn it off and each sandbox is deleted at cleanup.
- **Everything the agent runs stays in the sandbox.** `terminal`, background processes,
  `read_file`, `write_file`, `patch`, `search_files` and `execute_code` all run there.
- **Hosted scopes.** The backend declares `serves_hosted_scopes` and passes Hermes's hosted-backend
  conformance suite (results below).
- **Outbound network policy.** Block the internet or allow-list hosts per sandbox.

## Requirements

- Hermes Agent v1.0.8 or newer. Where Hermes has the Python plugin SDK (`hermes_sdk`, on `main` at
  the time of writing) the plugin registers through it; on v1.0.8, which has no `hermes_sdk`, it
  falls back to the native `register(ctx)` API. Both paths register the same provider and were
  tested: Hermes v1.0.8 and `main` at `3625c854`. Releases before v1.0.8 lack the `ScriptBackend`
  class the backend is built on.
- `plugins.isolation: in_process` (the default). Hermes refuses this kind of backend under
  `plugins.isolation: host`.
- A Platinum API key. Per Platinum's docs a key with the `sandboxes:write` scope covers every call
  the plugin makes; the tests used a full-access key. Create one in the dashboard under **API Keys**.
- The `platinum-sdk` Python package. Hermes installs it with the plugin.

## Install

From a Git URL, once the repository is public (Hermes asks for consent before it installs
`platinum-sdk`):

```bash
hermes plugins install https://github.com/kortix-ai/hermes-platinum --enable
```

Or copy this directory to `~/.hermes/plugins/platinum` and enable it (the path tested so far):

```bash
cp -r hermes-platinum ~/.hermes/plugins/platinum
hermes plugins enable platinum
```

This plugin ships as a directory plugin only, with its dependency in `plugin.yaml`. Hermes's docs
route managed installs through `hermes plugins install` / `enable`, and a `pyproject.toml` with a
build system next to `plugin.yaml` would make Hermes's package manager install the plugin directory
itself as a package, so there is no pip entry point.

## Configure

Set the API key in your profile's `.env` (Hermes reads it through its secret service; the plugin
never reads files for it):

```bash
echo 'PLATINUM_API_KEY=pt_live_...' >> ~/.hermes/.env
hermes config set terminal.backend platinum
```

Settings live under `plugins.entries.platinum.settings` and are declared in `plugin.yaml`:

| Setting | Default | Meaning |
| --- | --- | --- |
| `platinum_template` | `pt-base` | Template each new sandbox boots from. |
| `platinum_persistent` | unset | `true` stops and keeps the sandbox between sessions, `false` deletes it. Unset follows `terminal.container_persistent` (Hermes default `true`). |
| `platinum_api_url` | `https://api.platinum.dev` | API base URL. `PLATINUM_API_URL` is used when this is unset. |
| `platinum_region` | template's | Region for new sandboxes. |
| `platinum_cpu`, `platinum_ram_mb`, `platinum_disk_gb` | template's | Size of new sandboxes. `0` keeps the template's size. Hermes's `container_cpu/memory/disk` are not used. |
| `platinum_auto_stop_minutes` | `30` | Platinum stops a sandbox after this many idle minutes (`0` never). The next command starts it again. |
| `platinum_internet` | `true` | `false` blocks all outbound traffic. |
| `platinum_allow_out` | `[]` | Outbound allow-list: hostnames, `*.` wildcards, IPv4 addresses or CIDRs. When set, everything else is blocked. |

Example:

```bash
hermes config set plugins.entries.platinum.settings.platinum_template my-template
hermes config set plugins.entries.platinum.settings.platinum_allow_out '["pypi.org", "*.pythonhosted.org"]'
```

A per-task image override from Hermes (`<backend>_image`, used by batch runs) is treated as a
Platinum template name.

`hermes doctor` shows three rows for the backend: the SDK, the API key and the resolved settings.

## Quick demo

With a model configured, select the backend and ask the agent to work:

```bash
hermes config set terminal.backend platinum
hermes chat
> run `uname -a`, then write hello.py that prints "hello from platinum" and run it
```

Without a model, `tests/e2e_installed.py` drives the same tools directly, after Hermes's own plugin
discovery has loaded the installed plugin. Its run against Platinum's Dev environment (plugin
copied into a fresh `HERMES_HOME` and enabled, `terminal.container_persistent: false`), the same on
Hermes v1.0.8 (native API) and `main` (SDK):

```text
terminal     uname -sm; whoami; pwd      -> Linux x86_64 / root / /root
write_file   /root/demo/hello.py         -> bytes_written 29, verified
terminal     python3 /root/demo/hello.py -> hello from platinum
read_file, patch, search_files           -> ok
execute_code import platform; ...        -> x86_64 (session kernel in the sandbox)
```

## How it works

- **Sandboxes.** The provider creates one sandbox per Hermes task id (or per hosted agent). A
  persistent sandbox is named `hermes-<digest>`, where the digest covers a random id kept in the
  plugin's Hermes state store and the task id, so two Hermes profiles that share a Platinum
  organization never adopt each other's sandbox. Its id is kept in the same store; a lost id is
  found again by name.
- **Commands.** Hermes's own shell layer (snapshot of the login environment, working directory
  tracking, timeouts, interrupts, background launches) runs each script through a Platinum managed
  process. Output goes to a log file in the sandbox, which the plugin reads with ranged file reads
  while the command runs and to the end after it exits, so large output arrives complete and in
  order. The script runs in its own process group: a timeout or interrupt kills that group, and a
  `cmd &` job outlives its command, as on the local backend.
- **Stdin** is sent through the managed process's stdin, in pieces of 512 KiB.
- **Long commands.** Managed processes have no time limit, so a command can run past the roughly
  85 seconds one `exec` call allows. Hermes's `terminal.timeout` still applies.
- **Stopped or missing sandboxes.** A sandbox that Platinum's idle timer (or anyone) stopped is
  started again on the next command. One that was deleted outside Hermes is replaced by a new one
  under the same name; its shell state starts fresh.
- **Hosted scopes.** Every environment operation accepts `scope=`, `stop_idle` suspends (stops and
  keeps) the sandbox, and long-lived processes with open stdin and stdout (an MCP server over
  stdio) run as managed processes.

## Disclosure

What this plugin does that you may want to know before installing it:

- **Network.** It calls the Platinum API (`https://api.platinum.dev`, or the URL you configure) with
  your `PLATINUM_API_KEY`. Every command, file path and file content the agent's terminal, file and
  code tools handle is sent to your sandbox through that API.
- **Billing.** The first command of a task creates a sandbox in the key's organization, billed by
  Platinum, with no approval prompt. Persistent mode keeps one stopped sandbox per task (its disk
  is billed while stopped; Platinum's documented default archives a stopped sandbox after 7 days).
  Sandboxes stop after `platinum_auto_stop_minutes` idle minutes (default 30).
- **Metadata.** Each sandbox carries metadata `hermes_plugin`, `hermes_task` (the Hermes task id, or
  `sandbox:<tenant>/<agent>` under a hosted scope) and `hermes_persistent`, visible in the Platinum
  dashboard.
- **Approvals.** The backend declares itself a container (`is_container`), and Hermes's default for
  container backends skips the dangerous-command approval prompt. Commands run as `root` inside the
  sandbox.
- **Outbound traffic.** Sandboxes reach the internet unless you set `platinum_internet: false` or
  `platinum_allow_out`.
- **Credentials.** The key is read through Hermes's secret service, passed to the Platinum SDK, and
  never sent into the sandbox. The provider lists `PLATINUM_API_KEY` and `PT_TOKEN` in
  `strip_env_keys`, which Hermes removes from every subprocess it starts.
- **Not copied into the sandbox.** Host environment variables, Hermes skills, Hermes's cache and
  skill credential files. Host paths that Hermes shows for cached files do not exist in the sandbox.
- **Local state.** A random install id and the ids of persistent sandboxes, in Hermes's plugin state
  store. Command logs live in `/tmp/hermes-<id>/` inside the sandbox and are removed after each
  command.
- **Threads, not processes.** Per running command, short-lived daemon threads poll the sandbox for
  output and send stdin. The plugin starts no local processes.
- **No telemetry.**

## Known limitations

- Needs `plugins.isolation: in_process`.
- Hermes skills, cache and credential files are not synced into the sandbox.
- A long-lived stdio process (hosted MCP) reads its output through Platinum's live output stream,
  which keeps the last 256 KiB per stream in the guest. Output that arrives faster than the stream
  is read loses bytes, and the plugin marks the gap in the output. Commands are not affected.
- The native-API fallback imports `agent.terminal_env_provider` and `agent.secret_scope`, so
  `hermes plugins validate --require-sdk` reports them; plain validation passes on v1.0.8 and `main`.
- A transient API error while a command starts (an HTTP 502, seen once on Dev) fails that one tool
  call. The plugin does not send the command again, since it may already have started.

## Tests

```bash
# Offline (no network): fakes for the Platinum client and sandbox
python -m pytest -c tests/pytest.ini tests

# Live: creates real sandboxes and deletes every one it creates
export PLATINUM_API_KEY=...                      # from your secret store, not a command argument
export PLATINUM_API_URL=https://api.platinum.dev  # or another Platinum environment
python -m pytest -c tests/pytest.ini tests -m live
```

Run them with the Python of a Hermes checkout (v1.0.8 or newer) with `platinum-sdk` importable.
`tests/test_conformance_live.py` runs every check in Hermes's
`terminal_backends/conformance.py` against real sandboxes. Results on Platinum's Dev environment,
the same on Hermes v1.0.8 and on `main` (details in `SUBMISSION.md`):

| Check | Result |
| --- | --- |
| tools_address_own_sandbox | pass |
| foreign_handle_refused | pass |
| file_tools_never_touch_host | pass |
| media_never_read_on_host | pass |
| background_process_invisible | pass |
| process_notifications_private | pass |
| host_tools_refused | pass |
| oversized_results_stay_in_sandbox | pass |
| idle_sandbox_kept_while_working | pass |
| idle_sandbox_suspended_not_destroyed | pass |
| same agent in another tenant gets its own sandbox | pass |

The one harness difference from core's stub: `foreign_handle_refused` starts a long-lived process
named `srv` and expects it to echo its input (the stub runs `cat`), so each test sandbox gets a
`/usr/local/bin/srv` that runs `cat`.

## License

MIT. See [LICENSE](LICENSE).

## See also

- [Hermes Agent config.yaml generator and checker](https://agentharnessguide.com/hermes-agent-config-generator/) and the [agent harness comparison](https://agentharnessguide.com/)
