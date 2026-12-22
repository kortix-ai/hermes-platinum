"""The Hermes classes this plugin builds on, from the public plugin SDK when Hermes has it.

Hermes releases before the Python plugin SDK (v1.0.8) ship the same classes in
``agent.terminal_env_provider``, the module their native plugin API documents. ``hermes_sdk.terminal``
re-exports exactly those objects, so the rest of the plugin is the same on both.
"""

try:
    from hermes_sdk.terminal import ScriptBackend, ShellScript, TerminalEnvironmentProvider

    HAS_SDK = True
except ImportError:  # Hermes without hermes_sdk (v1.0.8): the native plugin API
    from agent.terminal_env_provider import ScriptBackend, ShellScript, TerminalEnvironmentProvider

    HAS_SDK = False

__all__ = ["HAS_SDK", "ScriptBackend", "ShellScript", "TerminalEnvironmentProvider"]
