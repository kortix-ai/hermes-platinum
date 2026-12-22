# Catalog submission notes

Draft notes for adding `plugin-catalog/platinum.yaml` to
[NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent). Nothing here has been
published: there is no public repository, no package upload and no pull request yet.

The rules are quoted in short from `plugin-catalog/README.md` (the canonical copy, mirrored in
`apps/docs/content/en/developer-guide/plugins/catalog-submission.md`) at hermes-agent commit
`3625c854`. "Checked" means a command or test was run; "by design" means the code was read for it.

## Before you submit

| Requirement | Status |
| --- | --- |
| A public repository (`https://`, GitHub or GitLab) | **Open.** `repo` in the entry is a placeholder (`https://github.com/OWNER/hermes-platinum`). |
| A loadable plugin at the pinned commit: `plugin.yaml` plus an entry point | `plugin.yaml` and `__init__.py` at the repository root, so `subdir` is empty. Checked: `hermes plugins validate` passes its `loadable` check (entry `__init__.py`). |
| Use the public SDK: import Hermes only through `hermes_sdk`, commit the generated manifest | The plugin imports only `hermes_sdk`, `hermes_sdk.terminal` and its own modules. Checked: `hermes plugins manifest --check .` ("plugin.yaml matches the SDK declarations") and `hermes plugins validate --require-sdk` (its `Python SDK` check passes). |
| `hermes plugins validate --install-deps` passes locally | Checked on hermes-agent `main` (`3625c854`), output below. |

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
   `declared tools`, `declared hooks`, `declared middleware` and `requires_env` checks pass. The entry's `capabilities` block lists the same.
7. **The install scanner runs at admission.** Checked: the validator's `security scan` check reports safe (no
   `caution` or `dangerous` findings). The entry has no `reviewed_scan_findings` (maintainers only).
8. **Desktop plugins stay inside the SDK surface.** Not applicable: no `desktop/plugin.js`.
9. **No runtime overrides of Hermes core.** Checked: the validator's `no core override` check
   passes. The plugin extends Hermes only through `plugin.provider(...)` with a
   `TerminalEnvironmentProvider`. The test suite under `tests/` imports core modules to drive
   Hermes's own conformance checks; Hermes never loads `tests/`, and the validator skips it.
10. **Dependency security policy is the plugin's.** One dependency: `platinum-sdk>=0.11.1,<0.13`
    (pre-1.0, so the ceiling is two minor versions out, as CONTRIBUTING.md asks). The floor is the
    newest release, the only version tested; a reviewer may ask for the oldest API-compatible floor.
    `platinum-sdk` depends only on `httpx`, which Hermes already pins.
11. **Credentials come through Hermes, never from files.** `PLATINUM_API_KEY` is declared in
    `requires_env` and read with `services.secrets.get(...)` (the SDK's route to the active
    profile's secret scope) each time a sandbox is created. `PLATINUM_API_URL` is declared in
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
    `requires_hermes` is the same in both files. **Open:** it is a placeholder (`>=1.0.9`) for the
    first Hermes release that ships `hermes_sdk.terminal`; v1.0.8 (latest at the time of writing)
    does not, and the rule forbids a floor newer than the current release, so set it at submission
    time.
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

`hermes plugins validate --install-deps --require-sdk --catalog-entry plugin-catalog/platinum.yaml .`
on hermes-agent `main` (`3625c854`):

```text
✓ manifest — plugin.yaml parses
✓ manifest fields — name, version, description present
✓ requires_hermes — spec '>=1.0.9' parses
✓ config schema — shape valid
✓ requires_env — all entries UPPER_SNAKE
✓ oauth — not declared
✓ loadable — entry: __init__.py
✓ python dependencies — 1 requirements from manifest
✓ capability probe — register() ran in isolation
✓ declared tools — matches registrations
✓ declared hooks — matches registrations
✓ declared middleware — matches registrations
✓ Python SDK — Public declarations match the manifest
✓ built-in tool collisions — no tools to check
✓ security scan — safe
✓ no core override — no runtime rebinds of Hermes core
◆ Isolation — runs in the plugin host (plugins.isolation: host)

Validation passed.
```

The last row is informational. A terminal backend of this kind (a `ScriptBackend`) runs only with
`plugins.isolation: in_process`, Hermes's default; the README and `known_issues` say so.

## Conformance results

`tests/test_conformance_live.py` runs every check in hermes-agent's
`terminal_backends/conformance.py` through Hermes's real tool registry, with each operation
executed in a real Platinum sandbox (Platinum's Dev environment, template `pt-base`):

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
| same agent in another tenant gets its own sandbox (core's extra test) | pass |

Harness difference from core's stub: `foreign_handle_refused` starts a long-lived process named
`srv` and expects an echo; the harness installs `/usr/local/bin/srv` (`exec cat`) in each test
sandbox.

Every sandbox a test module creates is recorded and deleted at the end of the module; the module
fails if any is left. The last full run (`tests/`, 44 tests: 23 offline, 21 live) passed, created
25 sandboxes and left none.

## Publishing steps

1. Create the public repository (for example `github.com/<platinum-org>/hermes-platinum`), push this
   tree, and replace `OWNER` in `plugin.yaml` (`homepage`), `README.md` and
   `plugin-catalog/platinum.yaml` (`repo`, `docs_url`).
2. Wait for a Hermes release that ships `hermes_sdk.terminal`. Set `requires_hermes` in
   `plugin.yaml` and in the entry to that release (`">=X.Y.Z"`), then rerun
   `hermes plugins validate --install-deps --require-sdk .` with that release and the live tests.
3. Commit, push, and copy the full commit SHA into the entry's `sha`.
4. Fork `NousResearch/hermes-agent`, add only `plugin-catalog/platinum.yaml`, and run
   `python3 scripts/validate_plugin_catalog.py plugin-catalog/platinum.yaml`.
5. Open the PR from the Platinum-owned account. In the description: what the plugin does, the
   surface it uses (`plugin.provider` with a `TerminalEnvironmentProvider` built on
   `hermes_sdk.terminal.ScriptBackend`), the disclosure lines from the README, and the conformance
   table above.
6. Wait for the catalog CI job (`plugin-catalog-ci.yml`) to clone the pinned commit and run
   `hermes plugins validate`, then for a maintainer review. Later updates are new PRs that bump
   `sha` and `version` together.

PyPI is not needed: Hermes installs catalog plugins from the pinned Git commit, and installs
`platinum-sdk` from PyPI as a declared dependency.
