"""Optional alternative provider: OpenAI Chat Completions."""
from .base_provider import BaseProvider, CredentialField, Status
from .errors import ConfigurationError, InvalidResponseError


class OpenAIProvider(BaseProvider):
    name = "openai"
    credential_fields = (CredentialField("api_key", "OpenAI API Key"),)

    def _send(self, method: str, url: str, body=None):
        self.config.validate()
        secrets = self._credentials()
        return self._request(method, url, {"Authorization": f"Bearer {secrets['api_key']}"}, secrets, body)

    def authenticate(self) -> Status:
        self._send("GET", self.config.url("models"))
        return Status(True, "OpenAI accepted the API key.")

    def test_connection(self) -> Status:
        self._complete("Reply in JSON.", 'Reply with the JSON object {"ok": true}')
        return Status(True, f"Connected. Model '{self.config.model}' answered.")

    def _complete(self, system: str, user: str) -> str:
        if not self.config.model:
            raise ConfigurationError("Model Name is not set.")
        data = self._send("POST", self.config.url(), {
            "model": self.config.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"},
        })
        try:
            choice = data["choices"][0]
            content, finish = choice["message"]["content"], choice.get("finish_reason")
        except (KeyError, IndexError, TypeError, AttributeError):
            raise InvalidResponseError("OpenAI returned an unexpected response structure.") from None
        if finish == "length":
            raise InvalidResponseError("The AI answer was cut off. Use fewer tables or headers.")
        return content or ""
