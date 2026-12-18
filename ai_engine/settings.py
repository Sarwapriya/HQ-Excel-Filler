"""Non-secret provider settings, kept as JSON in the user's profile."""
import json
import os
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .errors import ConfigurationError
from .http_client import require_https

_SECRET_HEADER = re.compile(r"auth|token|key|secret|cookie|password|credential|x-fabrix-client", re.I)
_HEADER_NAME = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")


@dataclass
class ProviderConfig:
    display_name: str = ""
    base_url: str = ""
    endpoint: str = ""
    model: str = ""
    auth_type: str = ""
    timeout: float = 60.0
    extra_headers: dict[str, str] = field(default_factory=dict)

    def validate(self, require_url: bool = True) -> None:
        """A draft may be saved without a Base URL; a request may not be sent without one."""
        if not self.base_url and require_url:
            raise ConfigurationError("API Base URL is not set.")
        if self.base_url:
            require_https(self.base_url)
        if "://" in self.endpoint:
            raise ConfigurationError("API Endpoint must be a path, not a full URL.")
        if not 1 <= self.timeout <= 600:
            raise ConfigurationError("Request Timeout must be between 1 and 600 seconds.")
        for name, value in self.extra_headers.items():
            if not _HEADER_NAME.match(name) or not all(32 <= ord(c) < 127 for c in value):
                raise ConfigurationError("An additional header is not valid.")
            if _SECRET_HEADER.search(name):
                raise ConfigurationError(
                    f"Additional header '{name}' looks like a credential. These headers are "
                    "saved as plain text; use the token fields instead.")

    def url(self, path: str | None = None) -> str:
        path = self.endpoint if path is None else path
        return self.base_url.strip().rstrip("/") + "/" + path.strip().lstrip("/")


DEFAULTS = {
    "knox": dict(display_name="Samsung Knox / FabriX",
                 base_url="https://nsds-api.fabrix-s.samsungsds.com/sds/trial/api-chat",
                 endpoint="openapi/chat/v1/messages",
                 model="DeepSeek-V4.1-Flash-1017", auth_type="FabriX dual header"),
    "openai": dict(display_name="OpenAI", base_url="https://api.openai.com/v1",
                   endpoint="chat/completions", auth_type="Bearer token"),
}


@dataclass
class AISettings:
    active: str = "knox"
    providers: dict[str, ProviderConfig] = field(
        default_factory=lambda: {k: ProviderConfig(**v) for k, v in DEFAULTS.items()})


def default_path() -> Path:
    return Path(os.environ.get("APPDATA", Path.home())) / "HQ-Excel-Filler" / "ai_settings.json"


def load_settings(path: Path | None = None) -> AISettings:
    path = path or default_path()
    settings = AISettings()
    if not path.exists():
        return settings
    try:
        raw = json.loads(path.read_text("utf-8"))
        known = {f.name for f in fields(ProviderConfig)}
        for name in settings.providers:
            saved = {k: v for k, v in raw["providers"].get(name, {}).items() if k in known}
            settings.providers[name] = ProviderConfig(**{**DEFAULTS[name], **saved})
        if raw["active"] in settings.providers:
            settings.active = raw["active"]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ConfigurationError(f"The settings file is damaged: {path}") from None
    return settings


def save_settings(settings: AISettings, path: Path | None = None) -> None:
    path = path or default_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(settings), indent=2), "utf-8")
    tmp.replace(path)
