"""Plugin settings, resolved once per sandbox from Hermes's plugin settings and declared secrets.

Settings live under ``plugins.entries.platinum.settings`` (declared in ``plugin.yaml`` under
``config_schema``). The API key is the declared ``PLATINUM_API_KEY`` secret, read through Hermes's
secret service, never from a file.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

DEFAULT_API_URL = "https://api.platinum.dev"
DEFAULT_TEMPLATE = "pt-base"
DEFAULT_AUTO_STOP_MINUTES = 30
API_KEY_ENV = "PLATINUM_API_KEY"
API_URL_ENV = "PLATINUM_API_URL"

Getter = Callable[[str], Any]


def _as_bool(value: Any) -> bool | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"expected a boolean, got {value!r}")


def _as_int(value: Any, name: str, *, minimum: int = 0) -> int:
    if value is None or value == "":
        return 0
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be an integer, got {value!r}") from None
    if number < minimum:
        raise ValueError(f"{name} must be at least {minimum}, got {number}")
    return number


def _as_list(value: Any, name: str) -> tuple[str, ...]:
    if value is None or value == "":
        return ()
    if isinstance(value, str):
        items = [part.strip() for part in value.split(",")]
    elif isinstance(value, (list, tuple)):
        items = [str(part).strip() for part in value]
    else:
        raise ValueError(f"{name} must be a list of hostnames or addresses, got {value!r}")
    return tuple(item for item in items if item)


@dataclass(frozen=True)
class PlatinumSettings:
    """Everything one sandbox needs to know, read when it is created."""

    api_url: str = DEFAULT_API_URL
    template: str = DEFAULT_TEMPLATE
    persistent: bool | None = None  # None: follow terminal.container_persistent
    region: str = ""
    cpu: int = 0  # 0: the template's size
    ram_mb: int = 0
    disk_gb: int = 0
    auto_stop_minutes: int = DEFAULT_AUTO_STOP_MINUTES
    internet: bool = True
    allow_out: tuple[str, ...] = field(default_factory=tuple)

    @classmethod
    def read(cls, setting: Getter, secret: Getter) -> "PlatinumSettings":
        """Build from a plugin-setting getter and a declared-secret getter (both return None when unset)."""
        api_url = str(setting("platinum_api_url") or secret(API_URL_ENV) or DEFAULT_API_URL).strip().rstrip("/")
        if not api_url.startswith("https://") and not api_url.startswith("http://127.0.0.1"):
            raise ValueError(f"platinum_api_url must be an https:// URL, got {api_url!r}")
        internet = _as_bool(setting("platinum_internet"))
        return cls(
            api_url=api_url,
            template=str(setting("platinum_template") or DEFAULT_TEMPLATE).strip(),
            persistent=_as_bool(setting("platinum_persistent")),
            region=str(setting("platinum_region") or "").strip(),
            cpu=_as_int(setting("platinum_cpu"), "platinum_cpu"),
            ram_mb=_as_int(setting("platinum_ram_mb"), "platinum_ram_mb"),
            disk_gb=_as_int(setting("platinum_disk_gb"), "platinum_disk_gb"),
            auto_stop_minutes=_as_int(
                DEFAULT_AUTO_STOP_MINUTES if setting("platinum_auto_stop_minutes") is None
                else setting("platinum_auto_stop_minutes"), "platinum_auto_stop_minutes"),
            internet=True if internet is None else internet,
            allow_out=_as_list(setting("platinum_allow_out"), "platinum_allow_out"),
        )

    def create_options(self) -> dict[str, Any]:
        """Keyword arguments for ``client.sandboxes.create`` that come from these settings."""
        options: dict[str, Any] = {"template": self.template, "auto_stop_minutes": self.auto_stop_minutes}
        for key in ("cpu", "ram_mb", "disk_gb"):
            if getattr(self, key):
                options[key] = getattr(self, key)
        if self.region:
            options["region"] = self.region
        if self.allow_out:
            # An allow-list only means something with everything else denied.
            options["network"] = {"allow_out": list(self.allow_out), "deny_out": ["0.0.0.0/0"]}
        elif not self.internet:
            options["allow_internet_access"] = False
        return options
