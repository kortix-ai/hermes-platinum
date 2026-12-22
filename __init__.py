"""Platinum terminal backend for Hermes Agent.

Select it with ``terminal.backend: platinum``. Hermes's terminal, file and code tools then run in a
Platinum cloud sandbox (a Linux microVM): one per Hermes task, or one per agent under a hosted scope.
See README.md.

Hermes with the Python plugin SDK loads the exported ``plugin``. Hermes v1.0.8, which has no
``hermes_sdk``, loads ``register(ctx)`` instead; both register the same provider.
"""

from ._compat import HAS_SDK
from .provider import PlatinumProvider

if HAS_SDK:
    from hermes_sdk import Plugin, Services

    plugin = Plugin()

    def platinum_provider(services: Services) -> PlatinumProvider:
        """The provider for one Hermes profile, reading that profile's settings and secrets per call."""
        return PlatinumProvider.from_services(services)

    plugin.provider(platinum_provider)
else:
    def register(ctx) -> None:
        """Native plugin API (Hermes v1.0.8)."""
        from .legacy import native_provider

        ctx.register_terminal_environment_provider(native_provider(ctx))
