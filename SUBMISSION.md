# Catalog submission notes

Draft notes for adding `plugin-catalog/platinum.yaml` to
[NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent). Nothing here has been
published: there is no public repository, no package upload and no pull request yet.

The rules are quoted in short from `plugin-catalog/README.md` (the canonical copy, mirrored in
`apps/docs/content/en/developer-guide/plugins/catalog-submission.md`) at hermes-agent commit
`3625c854`. "Checked" means a command or test was run; "by design" means the code was read for it.

The plugin supports two Hermes plugin APIs. Where `hermes_sdk` imports (hermes-agent `main`), it
exports an SDK `plugin`; on Hermes v1.0.8, which has no `hermes_sdk`, it defines the native
`register(ctx)`. Both register the same provider. Everything below was checked on both Hermes
v1.0.8 (release, `a6a70598`) and `main` (`3625c854`).

## The SDK requirement conflicts with the v1.0.8 fallback

`hermes plugins validate --require-sdk` fails on `main`, by construction: the fallback imports
`agent.terminal_env_provider` and `agent.secret_scope`, and defines `register` (5 findings, output
below). Plain `hermes plugins validate --install-deps` passes on both versions.

What that means for the catalog, from `scripts/ci/catalog_validate_pinned_entries.py` and
`.github/workflows/plugin-catalog-ci.yml` at `3625c854`:

- **Today** CI runs with `--warn-sdk-for-added`: a new entry that is not SDK-only gets a loud
  "Python SDK required soon" warning, and CI validates it without `--require-sdk`, which passes.
- **About one week after the first Hermes release that ships `hermes_sdk`**, CI flips to
  `--require-sdk-for-added` and rejects a new entry with these findings. An entry already in the
  catalog by then only gets a warning ("Existing Python plugin is not on hermes_sdk yet").
- So the dual-API plugin can be listed if the PR merges before that flip. After it, the catalog
  needs an SDK-only build (drop `legacy.py`, the `_compat.py` fallback and `register`), and v1.0.8
  users would install from the repository instead of the catalog.

## Before you submit

| Requirement | Status |
| --- | --- |
| A public repository (`https://`, GitHub or GitLab) | **Open.** `repo` in the entry is a placeholder (`https://github.com/OWNER/hermes-platinum`). |
| A loadable plugin at the pinned commit: `plugin.yaml` plus an entry point | `plugin.yaml` and `__init__.py` at the repository root, so `subdir` is empty. Checked: `hermes plugins validate` passes its `loadable` check (entry `__init__.py`). |
| Use the public SDK: import Hermes only through `hermes_sdk`, commit the generated manifest | **Partly.** On `main` the plugin registers through `hermes_sdk` and `hermes plugins manifest --check .` passes ("plugin.yaml matches the SDK declarations"). The v1.0.8 fallback imports core modules, so `--require-sdk` fails (see above). |
| `hermes plugins validate --install-deps` passes locally | Checked on Hermes v1.0.8 and on `main`, output below. |

## Admission rules

1. **Human-merged gate.** The entry goes in only through a PR to `hermes-agent` that a maintainer
   merges. Not opened, by instruction. Steps are at the end of this file.
2. **Exact SHA pins.** `sha` must be a full 40-character commit. **Open:** the entry carries a
   placeholder (`"0000…0000"`). Pin the commit of the public repository that the PR asks reviewers to
   read.
3. **No self-updating code.** By design: the plugin never downloads, replaces or reloads its own
   files. Its only network traffic is Platinum API calls made through `platinum-sdk`.
4. **SHA bumps are new PRs.** Process rule. Every update is a new PR that bumps `sha` and
   `version` together.
5. **Owner-or-major-contributor submissions.** Submit from the account or organization that owns
   the public repository (Platinum). **Open:** which GitHub organization hosts it.
6. **Declared capabilities match reality.** The plugin registers one terminal backend provider and
   no tools, hooks or middleware; `requires_env` is `PLATINUM_API_KEY`. Checked: the validator's
   `declared tools`, `declared hooks`, `declared middleware` and `requires_env` checks pass on both
   versions. The entry's `capabilities` block lists the same.
7. **The install scanner runs at admission.** Checked: the validator's `security scan` check
   reports safe on both versions (no `caution` or `dangerous` findings). The entry has no `reviewed_scan_findings` (maintainers only).
8. **Desktop plugins stay inside the SDK surface.** Not applicable: no `desktop/plugin.js`.
9. **No runtime overrides of Hermes core.** Checked: the validator's `no core override` check
   passes on both versions. The plugin extends Hermes only through `plugin.provider(...)` (SDK) or
   `ctx.register_terminal_environment_provider(...)` (v1.0.8) with a `TerminalEnvironmentProvider`.
   The fallback's core imports (`agent.terminal_env_provider`, `agent.secret_scope`) are both on
   Hermes's public plugin API list (`hermes_cli/data/plugin_api.json`), so validation without
   `--require-sdk` reports no undocumented-import warning. The test suite under `tests/` imports core modules to drive
   Hermes's own conformance checks; Hermes never loads `tests/`, and the validator skips it.
10. **Dependency security policy is the plugin's.** One dependency: `platinum-sdk>=0.11.1,<0.13`
    (pre-1.0, so the ceiling is two minor versions out, as CONTRIBUTING.md asks). The floor is the
    newest release, the only version tested; a reviewer may ask for the oldest API-compatible floor.
    `platinum-sdk` depends only on `httpx`, which Hermes already pins.
11. **Credentials come through Hermes, never from files.** `PLATINUM_API_KEY` is declared in
    `requires_env` and read each time a sandbox is created: with `services.secrets.get(...)` (the
    SDK's route to the active profile's secret scope) on `main`, and with
    `agent.secret_scope.get_secret(...)`, the function this rule names, on v1.0.8. `PLATINUM_API_URL` is declared in
    `optional_env`. The plugin reads no `.env`, `auth.json`, CLI login or keychain, and has no OAuth
    client. The key is stripped from agent subprocesses (`strip_env_keys`) and never sent into the
    sandbox. Checked by a live test (`key=unset` inside the sandbox).
12. **Approvals and unattended runs are respected.** By design: no prompts, no auto-approval, no
    spawned Hermes processes. Hermes itself skips the dangerous-command prompt for container-style
    backends (`skip_container_guards` defaults to `is_container`); the plugin does not override it,
    and the disclosure says so.
13. **Risky behaviour is disclosed.** README "Disclosure" section and the entry's description:
    network calls to the Platinum API with the user's key, billable sandboxes created without a
    prompt, persistent stopped sandboxes, task ids in sandbox metadata, skipped approvals, root in
    the sandbox, open outbound network by default, what is not copied into the sandbox, plugin
    state kept, no telemetry. The PR description should repeat these lines.
14. **Compatibility metadata is truthful.** `version: "0.1.0"` matches `plugin.yaml`.
    `requires_hermes` is `">=1.0.8"` in both files: v1.0.8 is the latest release and the first
    with `ScriptBackend` (absent from v1.0.7 and earlier), and the plugin was tested on v1.0.8 and
    on `main`. `hermes plugins validate --install-deps` passes on both.
15. **No skins or forks of bundled plugins.** Not a fork: a new backend for a vendor Hermes does
    not bundle.
16. **One listing per plugin lineage.** Original work; no other Platinum entry exists in
    `plugin-catalog/` at `3625c854`.
17. **No unscannable executable payloads.** The tree is Python, YAML, Markdown and the license
    text. No binaries, bytecode or archives.
18. **Password managers come from their vendor.** Not applicable: no login backend.
19. **No plugins built to reach infringing content.** Not applicable.
20. **No coin or token promotion.** Not applicable.
21. **The file is named after the entry.** `plugin-catalog/platinum.yaml` with `name: platinum`.
    Checked: `scripts/validate_plugin_catalog.py plugin-catalog/platinum.yaml` prints
    "OK: 1 file(s) valid".

## Validator output

Hermes v1.0.8, `hermes plugins validate --install-deps --catalog-entry plugin-catalog/platinum.yaml .`
(v1.0.8 has no `--require-sdk`):

```text
✓ manifest — plugin.yaml parses
✓ manifest fields — name, version, description present
✓ requires_hermes — spec '>=1.0.8' parses
✓ config schema — shape valid
✓ requires_env — all entries UPPER_SNAKE
✓ oauth — not declared
✓ loadable — entry: __init__.py
✓ python dependencies — 1 requirements from manifest
✓ capability probe — register() ran in isolation
✓ declared tools — matches registrations
✓ declared hooks — matches registrations
✓ declared middleware — matches registrations
✓ built-in tool collisions — no tools to check
✓ security scan — safe
✓ no core override — no runtime rebinds of Hermes core
◆ Isolation — runs in the plugin host (plugins.isolation: host)
Validation passed.
```

`main`, the same command:

```text
✓ manifest — plugin.yaml parses
✓ manifest fields — name, version, description present
✓ requires_hermes — spec '>=1.0.8' parses
✓ config schema — shape valid
✓ requires_env — all entries UPPER_SNAKE
✓ oauth — not declared
✓ loadable — entry: __init__.py
✓ python dependencies — 1 requirements from manifest
✓ capability probe — register() ran in isolation
✓ declared tools — matches registrations
✓ declared hooks — matches registrations
✓ declared middleware — matches registrations
✓ built-in tool collisions — no tools to check
✓ security scan — safe
✓ no core override — no runtime rebinds of Hermes core
◆ Isolation — runs in the plugin host (plugins.isolation: host)
Validation passed.
```

`main`, `hermes plugins validate --install-deps --require-sdk .`:

```text
✓ manifest — plugin.yaml parses
✓ manifest fields — name, version, description present
✓ requires_hermes — spec '>=1.0.8' parses
✓ config schema — shape valid
✓ requires_env — all entries UPPER_SNAKE
✓ oauth — not declared
✓ loadable — entry: __init__.py
✓ python dependencies — 1 requirements from manifest
✓ capability probe — register() ran in isolation
✓ declared tools — matches registrations
✓ declared hooks — matches registrations
✓ declared middleware — matches registrations
✗ Python SDK — __init__.py:1 export plugin = hermes_sdk.Plugin() instead of 
legacy register(ctx)
✗ Python SDK — _compat.py:13 agent.terminal_env_provider.ScriptBackend: only 
public hermes_sdk imports are allowed
✗ Python SDK — _compat.py:13 agent.terminal_env_provider.ShellScript: only 
public hermes_sdk imports are allowed
✗ Python SDK — _compat.py:13 
agent.terminal_env_provider.TerminalEnvironmentProvider: only public hermes_sdk 
imports are allowed
✗ Python SDK — legacy.py:36 agent.secret_scope.get_secret: only public 
hermes_sdk imports are allowed
✓ built-in tool collisions — no tools to check
✓ security scan — safe
✓ no core override — no runtime rebinds of Hermes core
◆ Isolation — runs in the plugin host (plugins.isolation: host)
Validation failed.
```

The last row is informational. A terminal backend of this kind (a `ScriptBackend`) runs only with
`plugins.isolation: in_process`, Hermes's default; the README and `known_issues` say so.

## Conformance results

`tests/test_conformance_live.py` runs every check in hermes-agent's
`terminal_backends/conformance.py` (the module of the Hermes version under test) through Hermes's
real tool registry, with each operation executed in a real Platinum sandbox (Platinum's Dev
environment, template `pt-base`):

| Check | Hermes v1.0.8 | `main` |
| --- | --- | --- |
| tools_address_own_sandbox | pass | pass |
| foreign_handle_refused | pass | pass |
| file_tools_never_touch_host | pass | pass |
| media_never_read_on_host | pass | pass |
| background_process_invisible | pass | pass |
| process_notifications_private | pass | pass |
| host_tools_refused | pass | pass |
| oversized_results_stay_in_sandbox | pass | pass |
| idle_sandbox_kept_while_working | pass | pass |
| idle_sandbox_suspended_not_destroyed | pass | pass |
| same agent in another tenant gets its own sandbox (core's extra test) | pass | pass |

Harness difference from core's stub: `foreign_handle_refused` starts a long-lived process named
`srv` and expects an echo; the harness installs `/usr/local/bin/srv` (`exec cat`) in each test
sandbox.

Whole suite (`tests/`: offline tests, the 10 live backend tests, the 11 conformance tests):

| Hermes | Result | Sandboxes created / left |
| --- | --- | --- |
| v1.0.8 | 44 passed, 1 skipped (the SDK-only unit test) | 25 / 0 |
| `main` | 45 passed (rerun; the first run had 1 failure, an HTTP 502 from the Dev edge on one `POST /processes`) | 25 / 0 |

Every sandbox a test module creates is recorded and deleted at the end of the module; the module
fails if any is left. `tests/e2e_installed.py` (plugin installed into a fresh `HERMES_HOME`, loaded
by Hermes's own discovery) passed on both: through `register(ctx)` on v1.0.8 and through the SDK
`plugin` on `main`.

## Publishing steps

1. Create the public repository (for example `github.com/<platinum-org>/hermes-platinum`), push this
   tree, and replace `OWNER` in `plugin.yaml` (`homepage`), `README.md` and
   `plugin-catalog/platinum.yaml` (`repo`, `docs_url`).
2. Decide the SDK question above: submit the dual-API plugin before catalog CI flips to
   `--require-sdk-for-added`, or submit an SDK-only build (and keep the dual-API one in the
   repository for v1.0.8 users).
3. Commit, push, and copy the full commit SHA into the entry's `sha`.
4. Fork `NousResearch/hermes-agent`, add only `plugin-catalog/platinum.yaml`, and run
   `python3 scripts/validate_plugin_catalog.py plugin-catalog/platinum.yaml`.
5. Open the PR from the Platinum-owned account. In the description: what the plugin does, the
   surface it uses (`plugin.provider`, or `ctx.register_terminal_environment_provider` on v1.0.8,
   with a `TerminalEnvironmentProvider` built on `ScriptBackend`), the disclosure lines from the
   README, and the conformance table above.
6. Wait for the catalog CI job (`plugin-catalog-ci.yml`) to clone the pinned commit and run
   `hermes plugins validate`, then for a maintainer review. Later updates are new PRs that bump
   `sha` and `version` together.

PyPI is not needed: Hermes installs catalog plugins from the pinned Git commit, and installs
`platinum-sdk` from PyPI as a declared dependency.
