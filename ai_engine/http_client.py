"""HTTPS JSON client: timeouts, bounded retries, error mapping, secret redaction."""
import logging
import ssl
import time

import httpx

from . import errors as e

log = logging.getLogger(__name__)

RETRY_STATUS = {429, 502, 503, 504}
MAX_ATTEMPTS = 3
MAX_WAIT = 30.0


def require_https(url: str) -> str:
    try:
        parsed = httpx.URL(url.strip())
    except httpx.InvalidURL:
        raise e.ConfigurationError("The API URL is not valid.") from None
    if parsed.scheme != "https" or not parsed.host:
        raise e.ConfigurationError("The API URL must start with https://.")
    if parsed.userinfo:
        raise e.ConfigurationError("Do not put credentials in the API URL.")
    return str(parsed)


class HttpClient:
    def __init__(self, timeout: float, secrets: list[str], transport=None, sleep=time.sleep):
        self._timeout = timeout
        self._secrets = set()
        for s in secrets:
            self._secrets.add(s)
            if s[:7].lower() == "bearer ":
                self._secrets.add(s[7:].strip())
        self._transport = transport
        self._sleep = sleep

    def redact(self, text: str) -> str:
        for s in sorted(filter(None, self._secrets), key=len, reverse=True):
            text = text.replace(s, "[REDACTED]")
        return text

    def request_json(self, method: str, url: str, headers: dict, body: dict | None = None):
        response = self._send(method, url, headers, body)
        try:
            return response.json()
        except ValueError:
            raise e.InvalidResponseError(
                "The AI service returned a response that is not JSON.") from None

    def request_text(self, method: str, url: str, headers: dict, body: dict | None = None) -> str:
        """For endpoints that answer with an event stream or plain text, not one JSON object."""
        return self._send(method, url, headers, body).text

    def _send(self, method: str, url: str, headers: dict, body: dict | None = None) -> httpx.Response:
        url = require_https(url)
        # Redirects stay off so credentials cannot follow one to another host.
        # The default SSL context trusts the Windows store, including company CAs.
        with httpx.Client(
            timeout=self._timeout, follow_redirects=False,
            transport=self._transport, verify=ssl.create_default_context(),
        ) as client:
            for attempt in range(1, MAX_ATTEMPTS + 1):
                last = attempt == MAX_ATTEMPTS
                wait = float(2 ** (attempt - 1))
                try:
                    response = client.request(method, url, headers=headers, json=body)
                except httpx.TimeoutException:
                    failure = e.RequestTimeoutError(
                        f"The AI service did not answer within {self._timeout:g} seconds.")
                except httpx.TransportError as ex:
                    failure = e.NetworkError(
                        "Could not reach the AI service. Check the network, VPN, proxy and "
                        f"Base URL. ({type(ex).__name__})")
                else:
                    if response.is_success:
                        return response
                    failure = self._map_error(response)
                    if response.status_code not in RETRY_STATUS:
                        raise failure
                    try:
                        wait = max(0.0, float(response.headers.get("retry-after", wait)))
                    except ValueError:
                        pass
                    if wait > MAX_WAIT:
                        raise failure
                if last:
                    raise failure
                log.warning("AI request attempt %d failed (%s); retrying in %.0fs",
                            attempt, type(failure).__name__, wait)
                self._sleep(wait)

    def _map_error(self, r: httpx.Response) -> e.AIProviderError:
        detail = self.redact(_error_detail(r))[:300]
        low = detail.lower()
        suffix = f" Server message: {detail}" if detail else ""
        code = r.status_code
        if 300 <= code < 400:
            return e.EndpointNotFoundError(
                "The API URL redirects elsewhere, so the request was stopped to protect "
                "the token. Check the Base URL and endpoint.")
        if code == 401:
            if "expired" in low:
                return e.TokenExpiredError("The API token has expired. Replace it in AI Provider Settings." + suffix)
            return e.AuthenticationError("The API token was rejected (401). Check or replace it." + suffix)
        if code == 403:
            return e.ForbiddenError("The token is valid but is not allowed to use this API or model (403)." + suffix)
        if "model" in low and code in (400, 404, 422):
            return e.UnsupportedModelError("The model was rejected. Check the Model Name." + suffix)
        if code in (404, 405):
            return e.EndpointNotFoundError(f"The API endpoint was not found ({code}). Check the Base URL and endpoint." + suffix)
        if code == 429:
            retry = r.headers.get("retry-after")
            hint = f" Retry after: {retry}." if retry else ""
            return e.RateLimitError("The AI service rate limit was reached (429)." + hint + suffix)
        if code in (408, 504):
            return e.RequestTimeoutError(f"The AI service timed out ({code})." + suffix)
        if code >= 500:
            return e.ServiceUnavailableError(f"The AI service is unavailable ({code})." + suffix)
        return e.UnsupportedRequestError(f"The AI service rejected the request format ({code})." + suffix)


def _error_detail(r: httpx.Response) -> str:
    """Pull a message from a JSON error body. Never echo HTML or unknown text."""
    try:
        data = r.json()
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    if isinstance(data.get("error"), dict):
        data = data["error"]
    texts = [data.get(k) for k in ("message", "description", "error")]
    return ": ".join(t for t in texts if isinstance(t, str) and t)
