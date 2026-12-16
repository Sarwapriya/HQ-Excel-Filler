"""Read a JWT's expiry locally. The signature is not checked: that is the server's job."""
import base64
import json
from datetime import datetime, timezone


def jwt_expiry(token: str) -> datetime | None:
    """Expiry of a JWT (with or without a 'Bearer ' prefix), or None if unknown."""
    if token[:7].lower() == "bearer ":
        token = token[7:]
    parts = token.strip().split(".")
    if len(parts) != 3:
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
        return datetime.fromtimestamp(payload["exp"], timezone.utc)
    except (ValueError, KeyError, TypeError, OverflowError, OSError):
        return None
