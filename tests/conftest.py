"""Test setup: a throwaway HERMES_HOME before any Hermes module loads, and the plugin as a package.

Offline tests need only Hermes (for ``hermes_sdk``) and ``platinum-sdk`` importable. Live tests
(marked ``live``) also need ``PLATINUM_API_KEY`` in the environment, and ``PLATINUM_API_URL`` for
anything but production; they create real sandboxes and delete every one they create.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

# Before Hermes is imported: its modules read HERMES_HOME at import time.
os.environ["HERMES_HOME"] = tempfile.mkdtemp(prefix="hermes-platinum-tests-")

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest  # noqa: E402

from _load import load_plugin  # noqa: E402

load_plugin()


def pytest_configure(config):
    config.addinivalue_line("markers", "live: creates real Platinum sandboxes (needs PLATINUM_API_KEY)")


def pytest_collection_modifyitems(config, items):
    if os.environ.get("PLATINUM_API_KEY"):
        return
    skip = pytest.mark.skip(reason="live test: set PLATINUM_API_KEY (and PLATINUM_API_URL) to run")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)
