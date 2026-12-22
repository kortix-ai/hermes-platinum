"""Platinum terminal backend for Hermes Agent.

Select it with ``terminal.backend: platinum``. Hermes's terminal, file and code tools then run in a
Platinum cloud sandbox (a Linux microVM): one per Hermes task, or one per agent under a hosted scope.
See README.md.
"""

from hermes_sdk import Plugin, Services

from .provider import PlatinumProvider

plugin = Plugin()


def platinum_provider(services: Services) -> PlatinumProvider:
    """The provider for one Hermes profile, reading that profile's settings and secrets per call."""
    return PlatinumProvider.from_services(services)


plugin.provider(platinum_provider)
