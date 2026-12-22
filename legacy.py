"""The provider for Hermes releases without ``hermes_sdk`` (v1.0.8), through the native plugin API.

Settings come from ``ctx.get_config`` (``plugins.entries.platinum.settings``), the declared secrets
from ``agent.secret_scope.get_secret`` (the route the catalog rules name for native plugins), and
the plugin's state from ``ctx.state``.
"""

from __future__ import annotations

from typing import Any

from .provider import PlatinumProvider


class NativeState:
    """``ctx.state`` with the ``delete`` the plugin's state store needs (v1.0.8 has get and set)."""

    def __init__(self, state: Any) -> None:
        self._state = state

    def get(self, key: str, default: object = None) -> object:
        return self._state.get(key, default)

    def set(self, key: str, value: object) -> None:
        self._state.set(key, value)

    def delete(self, key: str) -> None:
        delete = getattr(self._state, "delete", None)
        if callable(delete):
            delete(key)
        else:
            self._state.set(key, None)


def native_provider(ctx: Any) -> PlatinumProvider:
    from agent.secret_scope import get_secret

    def setting(key: str) -> Any:
        return ctx.get_config(key, None)

    def secret(name: str) -> Any:
        return get_secret(name)

    return PlatinumProvider(setting=setting, secret=secret, state=NativeState(ctx.state))
