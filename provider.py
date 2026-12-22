"""``terminal.backend: platinum``: Hermes's terminal, file and code tools in a Platinum microVM sandbox."""

from __future__ import annotations

import importlib.util
import logging
from typing import Any, Callable, Optional

from hermes_sdk.terminal import TerminalEnvironmentProvider

from .environment import PlatinumBackend, PlatinumEnvironment
from .sandbox import SandboxSession, StateStore
from .settings import API_KEY_ENV, PlatinumSettings

logger = logging.getLogger(__name__)

BACKEND_NAME = "platinum"
Getter = Callable[[str], Any]


def _sdk_installed() -> bool:
    return importlib.util.find_spec("platinum") is not None


def default_client(api_key: str, api_url: str) -> Any:
    from platinum import Platinum

    return Platinum(token=api_key, api_url=api_url)


class PlatinumProvider(TerminalEnvironmentProvider):
    """Creates (or resumes) one Platinum sandbox per Hermes task, or per hosted agent."""

    is_remote = True
    is_container = True
    # Persistent sandboxes are resumed by name, so ephemeral runs need their own identity.
    session_isolated_when_nonpersistent = True
    supports_streams = False
    serves_hosted_scopes = True

    def __init__(self, *, setting: Getter, secret: Getter, state: Optional[StateStore] = None,
                 client_factory: Callable[[str, str], Any] = default_client,
                 metadata: Optional[dict[str, Any]] = None) -> None:
        self._setting = setting
        self._secret = secret
        self._state = state
        self._client_factory = client_factory
        self._metadata = dict(metadata or {})

    @classmethod
    def from_services(cls, services: Any) -> "PlatinumProvider":
        """Bind to one Hermes profile's settings, declared secrets and plugin state."""
        def setting(key: str) -> Any:
            return services.settings.get(key, None)

        def secret(name: str) -> Any:
            return services.secrets.get(name)

        return cls(setting=setting, secret=secret, state=getattr(services, "state", None))

    # -- identity and classification ------------------------------------------------------------

    @property
    def name(self) -> str:
        return BACKEND_NAME

    @property
    def display_name(self) -> str:
        return "Platinum"

    @property
    def description(self) -> str:
        return "Run commands in a Platinum cloud sandbox (a Linux microVM), one per task or agent."

    @property
    def env_description(self) -> str:
        return "a Platinum cloud sandbox (Linux microVM)"

    @property
    def default_cwd(self) -> Optional[str]:
        return "~"  # each sandbox's own home, resolved inside it

    @property
    def strip_env_keys(self) -> frozenset[str]:
        return frozenset({API_KEY_ENV, "PT_TOKEN"})

    def get_setup_schema(self) -> dict[str, Any]:
        return {"name": self.display_name, "badge": "", "tag": "cloud sandbox",
                "env_vars": [{"key": API_KEY_ENV, "prompt": "Platinum API key",
                              "url": "https://www.platinum.dev/dashboard#apikeys"}]}

    # -- readiness (no network) -----------------------------------------------------------------

    def _api_key(self) -> str:
        value = self._secret(API_KEY_ENV)
        return value.strip() if isinstance(value, str) else ""

    def is_available(self) -> bool:
        try:
            return _sdk_installed() and bool(self._api_key())
        except Exception:
            return False

    def check_requirements(self, config: dict[str, object]) -> bool:
        if not _sdk_installed():
            logger.error("platinum: the platinum-sdk package is not installed; reinstall the plugin "
                         "with its dependencies (hermes plugins install ...)")
            return False
        if not self._api_key():
            logger.error("platinum: %s is not set for this profile; create a key at "
                         "https://www.platinum.dev/dashboard#apikeys and add it to the profile's .env",
                         API_KEY_ENV)
            return False
        try:
            PlatinumSettings.read(self._setting, self._secret)
        except ValueError as exc:
            logger.error("platinum: invalid setting: %s", exc)
            return False
        return True

    def probe(self) -> tuple[str, str]:
        try:
            if not _sdk_installed():
                return ("unavailable", "platinum-sdk is not installed")
            if not self._api_key():
                return ("needs_setup", f"Set {API_KEY_ENV}")
            return ("ready", "")
        except Exception as exc:
            return ("unavailable", str(exc))

    def setup_instructions(self) -> list[str]:
        return [
            f"Create an API key at https://www.platinum.dev/dashboard#apikeys and set {API_KEY_ENV}.",
            "Optional: hermes config set plugins.entries.platinum.settings.platinum_template <template>",
            "Sandboxes are stopped and kept between sessions while terminal.container_persistent is true.",
        ]

    def doctor_checks(self) -> list[tuple[bool, str, str]]:
        sdk, key = _sdk_installed(), bool(self._api_key())
        rows = [(sdk, "Platinum SDK", "(platinum-sdk installed)" if sdk else "(platinum-sdk missing)"),
                (key, "Platinum API key", f"({API_KEY_ENV} set)" if key else f"({API_KEY_ENV} not set)")]
        try:
            settings = PlatinumSettings.read(self._setting, self._secret)
            rows.append((True, "Platinum settings", f"(template {settings.template}, {settings.api_url})"))
        except ValueError as exc:
            rows.append((False, "Platinum settings", f"({exc})"))
        return rows

    # -- environments ---------------------------------------------------------------------------

    def create_environment(self, *, cwd: str, timeout: int, task_id: str = "default", image: str | None = None,
                           container_config: dict[str, object] | None = None, **kwargs: object) -> PlatinumEnvironment:
        api_key = self._api_key()
        if not api_key:
            raise ValueError(f"{API_KEY_ENV} is not set for this profile; the Platinum backend cannot "
                             "create a sandbox without it")
        settings = PlatinumSettings.read(self._setting, self._secret)
        config = container_config or {}
        persistent = settings.persistent
        if persistent is None:
            persistent = bool(config.get("container_persistent", True))
        sandbox = kwargs.get("sandbox")
        key = getattr(sandbox, "key", None) or task_id or "default"
        session = SandboxSession(
            self._client_factory(api_key, settings.api_url), settings, key=str(key), persistent=persistent,
            template=(image or "").strip() or None, state=self._state, metadata=self._metadata)
        backend = PlatinumBackend(session)
        try:
            session.connect()
            shell = backend.open(cwd=cwd or "~", timeout=timeout, scratch=session.scratch, persistent=True)
        except BaseException:
            try:
                backend.close()
            except Exception:
                logger.warning("platinum: releasing sandbox %s after a failed start failed",
                               session.sandbox_id, exc_info=True)
            raise
        logger.info("platinum: task %s runs in sandbox %s (%s)", key, session.sandbox_id,
                    "persistent" if persistent else "deleted at cleanup")
        return PlatinumEnvironment(shell, backend)
