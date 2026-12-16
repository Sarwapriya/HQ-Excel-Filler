"""API credentials in Windows Credential Manager, via keyring.

Credential Manager caps one entry at 2560 bytes (1280 UTF-16 characters), and
gateway JWTs can be longer, so values are split over several entries. A
manifest entry holds the part count and a digest to detect partial writes.
"""
import hashlib
import json

import keyring
from keyring.errors import PasswordDeleteError

SERVICE = "HQ-Excel-Filler"
CHUNK = 1000


class CredentialError(Exception):
    pass


def clean_secret(value: str) -> str:
    """Trim a pasted secret and reject characters unsafe in an HTTP header."""
    value = value.strip()
    if not value:
        raise CredentialError("The credential is empty.")
    if not all(32 <= ord(c) < 127 for c in value):
        raise CredentialError(
            "The credential contains line breaks or unsupported characters. "
            "Paste it again as a single line."
        )
    return value


class CredentialStore:
    def __init__(self, backend=None):
        self._kr = backend or keyring

    @staticmethod
    def _key(provider: str, name: str) -> str:
        return f"{provider}/{name}"

    def _manifest(self, key: str) -> dict | None:
        raw = self._kr.get_password(SERVICE, key)
        if raw is None:
            return None
        try:
            manifest = json.loads(raw)
            return {"parts": int(manifest["parts"]), "sha256": str(manifest["sha256"])}
        except (ValueError, KeyError, TypeError):
            raise CredentialError("The stored credential is damaged. Enter it again.") from None

    def set(self, provider: str, name: str, value: str) -> None:
        value = clean_secret(value)
        self.delete(provider, name)
        key = self._key(provider, name)
        parts = [value[i:i + CHUNK] for i in range(0, len(value), CHUNK)]
        for i, part in enumerate(parts):
            self._kr.set_password(SERVICE, f"{key}#{i}", part)
        digest = hashlib.sha256(value.encode()).hexdigest()
        self._kr.set_password(SERVICE, key, json.dumps({"parts": len(parts), "sha256": digest}))

    def get(self, provider: str, name: str) -> str | None:
        key = self._key(provider, name)
        manifest = self._manifest(key)
        if manifest is None:
            return None
        parts = [self._kr.get_password(SERVICE, f"{key}#{i}") for i in range(manifest["parts"])]
        value = "".join(p or "" for p in parts)
        if hashlib.sha256(value.encode()).hexdigest() != manifest["sha256"]:
            raise CredentialError("The stored credential is damaged. Enter it again.")
        return value

    def exists(self, provider: str, name: str) -> bool:
        return self._kr.get_password(SERVICE, self._key(provider, name)) is not None

    def delete(self, provider: str, name: str) -> None:
        key = self._key(provider, name)
        # Remove parts until the first gap, so a damaged manifest cannot strand any.
        i = 0
        while self._kr.get_password(SERVICE, f"{key}#{i}") is not None:
            self._kr.delete_password(SERVICE, f"{key}#{i}")
            i += 1
        try:
            self._kr.delete_password(SERVICE, key)
        except PasswordDeleteError:
            pass
