"""Helpers for the live tests: a provider bound to environment settings, a record of every sandbox
the tests create, and a sweep that deletes them all (and proves they are gone)."""

from __future__ import annotations

import logging
import os
import threading
import uuid
from typing import Any

logger = logging.getLogger("hermes_platinum.tests")

RUN_ID = uuid.uuid4().hex[:12]


class SandboxLedger:
    """Every sandbox id a test client created, so the sweep can delete exactly those."""

    def __init__(self) -> None:
        self.ids: list[str] = []
        self._lock = threading.Lock()

    def client_factory(self, api_key: str, api_url: str) -> Any:
        from platinum import Platinum

        client = Platinum(token=api_key, api_url=api_url)
        create = client.sandboxes.create

        def recording_create(**kwargs: Any) -> Any:
            sandbox = create(**kwargs)
            with self._lock:
                self.ids.append(sandbox.id)
            return sandbox

        client.sandboxes.create = recording_create
        return client

    def sweep(self) -> dict[str, str]:
        """Delete every recorded sandbox; return id -> final state ("gone" when the API says 404)."""
        from platinum import NotFoundError, Platinum

        result: dict[str, str] = {}
        with Platinum(token=os.environ["PLATINUM_API_KEY"], api_url=api_url()) as client:
            for sandbox_id in dict.fromkeys(self.ids):
                try:
                    client.sandboxes.delete(sandbox_id)
                except NotFoundError:
                    pass
                except Exception as exc:  # report, keep sweeping
                    logger.warning("sweep: delete %s failed: %s", sandbox_id, exc)
            for sandbox_id in dict.fromkeys(self.ids):
                try:
                    row = client.sandboxes.get(sandbox_id)
                    result[sandbox_id] = str(row.get("state"))
                except NotFoundError:
                    result[sandbox_id] = "gone"
        return result


def api_url() -> str:
    return os.environ.get("PLATINUM_API_URL", "https://api.platinum.dev")


def live_settings(**overrides: Any) -> dict[str, Any]:
    settings = {"platinum_api_url": api_url(), "platinum_persistent": False, "platinum_auto_stop_minutes": 15}
    settings.update(overrides)
    return settings


def secret(name: str) -> str | None:
    return os.environ.get(name)


class MemoryState:
    """Stands in for Hermes's plugin state service."""

    def __init__(self) -> None:
        self.data: dict[str, object] = {}

    def get(self, key: str, default: object = None) -> object:
        return self.data.get(key, default)

    def set(self, key: str, value: object) -> None:
        self.data[key] = value

    def delete(self, key: str) -> None:
        self.data.pop(key, None)
