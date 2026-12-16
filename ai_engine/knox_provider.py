"""Samsung Knox / FabriX provider (primary).

The two credential header names come from the project owner. The request body,
response format and model parameter must come from the official FabriX API
documentation, which has not been supplied. Until then KNOX_CONTRACT is None
and every network call is refused with a clear message: nothing is guessed, and
no credential is sent. To finish the integration, define a KnoxContract from
the documentation and assign it to KNOX_CONTRACT.
"""
from collections.abc import Callable
from dataclasses import dataclass

from security.tokens import jwt_expiry

from .base_provider import BaseProvider, CredentialField, Status
from .errors import ContractNotVerifiedError, InvalidResponseError
from .settings import ProviderConfig


@dataclass(frozen=True)
class KnoxContract:
    # (config, system prompt, user prompt) -> JSON body
    build_body: Callable[[ProviderConfig, str, str], dict]
    # parsed JSON response -> model text
    read_text: Callable[[dict], str]
    # documented headers other than the two credentials, such as a model selector
    build_headers: Callable[[ProviderConfig], dict] = lambda config: {}


KNOX_CONTRACT: KnoxContract | None = None


class KnoxProvider(BaseProvider):
    name = "knox"
    credential_fields = (
        CredentialField("x-openapi-token", "API Token (x-openapi-token)"),
        CredentialField("x-fabrix-client", "Client Key (x-fabrix-client)"),
    )

    def authenticate(self) -> Status:
        """Check credentials locally, then with the server once the API is documented."""
        secrets = self._credentials()
        if KNOX_CONTRACT:
            return self.test_connection()
        dates = []
        for f in self.credential_fields:
            expiry = jwt_expiry(secrets[f.name])
            dates.append(f"{f.name}: " + (f"expires {expiry:%Y-%m-%d}" if expiry else "expiry unknown"))
        return Status(False, "Both credentials are present and none is known to be expired, but the "
                             "server has not verified them (API documentation needed). " + "; ".join(dates))

    def test_connection(self) -> Status:
        self._complete("Reply in JSON.", 'Reply with the JSON object {"ok": true}')
        return Status(True, "Connected. The Knox / FabriX model answered.")

    def _complete(self, system: str, user: str) -> str:
        contract = KNOX_CONTRACT
        if contract is None:
            raise ContractNotVerifiedError(
                "Knox / FabriX calls are not enabled yet: the official API documentation "
                "(endpoint, request and response format) is still needed. Nothing was sent.")
        self.config.validate()
        secrets = self._credentials()
        headers = {**contract.build_headers(self.config), **secrets}
        data = self._request("POST", self.config.url(), headers, secrets,
                             contract.build_body(self.config, system, user))
        try:
            return contract.read_text(data)
        except (KeyError, IndexError, TypeError, AttributeError):
            raise InvalidResponseError("Knox / FabriX returned an unexpected response structure.") from None
