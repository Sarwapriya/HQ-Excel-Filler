"""Builds the configured provider, giving it access to its own credentials only."""
from security.credential_store import CredentialStore

from .base_provider import BaseProvider
from .errors import ConfigurationError
from .knox_provider import KnoxProvider
from .openai_provider import OpenAIProvider
from .settings import AISettings, ProviderConfig

PROVIDERS: dict[str, type[BaseProvider]] = {"knox": KnoxProvider, "openai": OpenAIProvider}


class ProviderManager:
    def __init__(self, settings: AISettings, store: CredentialStore, transport=None):
        self.settings = settings
        self.store = store
        self._transport = transport

    def get(self, name: str | None = None, config: ProviderConfig | None = None,
            unsaved: dict[str, str] | None = None) -> BaseProvider:
        """`config` and `unsaved` let the settings screen test values before saving them."""
        name = name or self.settings.active
        if name not in PROVIDERS:
            raise ConfigurationError(f"Unknown AI provider: {name}")
        unsaved = unsaved or {}

        def get_secret(field: str) -> str | None:
            return unsaved.get(field) or self.store.get(name, field)

        return PROVIDERS[name](config or self.settings.providers[name], get_secret, self._transport)
