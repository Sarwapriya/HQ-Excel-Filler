"""Samsung Knox / FabriX provider (primary).

The request shape is the one the trial API accepts:

    GET  {base_url}/openapi/chat/v1/models        model ids and names
    POST {base_url}/openapi/chat/v1/messages      {"modelIds": [id], "contents": [prompt]}

The POST answers with a server-sent event stream. Events whose event_status is
"CHUNK" carry the answer text, one piece at a time; "THINK" events carry the
model's reasoning, which is not the answer and is dropped here.
"""
import json
from collections.abc import Callable
from dataclasses import dataclass

from .base_provider import BaseProvider, CredentialField, Status
from .errors import ConfigurationError, InvalidResponseError

MODELS_PATH = "openapi/chat/v1/models"


@dataclass(frozen=True)
class KnoxContract:
    # (model id, system prompt, user prompt) -> JSON body
    build_body: Callable[[str, str, str], dict]
    # raw response text (an event stream) -> model text
    read_text: Callable[[str], str]


def _build_body(model_id: str, system: str, user: str) -> dict:
    return {"modelIds": [model_id], "contents": [system + "\n\n" + user]}


def _read_text(text: str) -> str:
    """Join the answer chunks of the event stream, ignoring reasoning events."""
    answer, final = [], []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            event = json.loads(payload)
        except ValueError:
            raise InvalidResponseError(
                "FabriX returned an unexpected response structure.") from None
        if not isinstance(event, dict):
            continue
        content = event.get("content")
        if not isinstance(content, str):
            continue
        if event.get("event_status") == "CHUNK":
            answer.append(content)
        elif event.get("event_status") == "FINAL_ANSWER":
            final.append(content)
    joined = "".join(answer) or "".join(final)
    if not joined.strip():
        raise InvalidResponseError("FabriX returned no answer text.")
    return joined


KNOX_CONTRACT = KnoxContract(build_body=_build_body, read_text=_read_text)


class KnoxProvider(BaseProvider):
    name = "knox"
    credential_fields = (
        CredentialField("x-openapi-token", "API Token (x-openapi-token)"),
        CredentialField("x-fabrix-client", "Client Key (x-fabrix-client)"),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._model_id: str | None = None

    def authenticate(self) -> Status:
        """Check the credentials, then let the server confirm them."""
        return self.test_connection()

    def test_connection(self) -> Status:
        self._complete("Reply in JSON.", 'Reply with the JSON object {"ok": true}')
        return Status(True, f"Connected. Model '{self.config.model}' answered.")

    def _model_id_for(self, secrets: dict[str, str]) -> str:
        """The API takes a model id; the settings screen stores the model name."""
        if self._model_id:
            return self._model_id
        wanted = self.config.model.strip()
        if not wanted:
            raise ConfigurationError("Model Name is not set. Add it in AI Provider Settings.")
        models = self._request("GET", self.config.url(MODELS_PATH), secrets, secrets)
        if not isinstance(models, list):
            raise InvalidResponseError("FabriX returned an unexpected model list.")
        offered = []
        for item in models:
            if not isinstance(item, dict) or not isinstance(item.get("modelId"), str):
                continue
            names = [n["content"] for n in item.get("name", [])
                     if isinstance(n, dict) and isinstance(n.get("content"), str)]
            if wanted == item["modelId"] or wanted in names:
                self._model_id = item["modelId"]
                return self._model_id
            offered.append(names[0] if names else item["modelId"])
        raise ConfigurationError(
            f"Model '{wanted}' is not offered by FabriX. Available models: "
            + ", ".join(offered[:20]) + ".")

    def _complete(self, system: str, user: str) -> str:
        self.config.validate()
        secrets = self._credentials()
        model_id = self._model_id_for(secrets)
        text = self._request_text("POST", self.config.url(), secrets, secrets,
                                  KNOX_CONTRACT.build_body(model_id, system, user))
        return KNOX_CONTRACT.read_text(text)
