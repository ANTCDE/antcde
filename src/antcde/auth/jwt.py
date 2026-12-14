"""
Read the payload of an ANT personal access token (a JWT) without verifying it.

Only `exp` and `jti` are used: to show when a token expires and to match it
against `GET tokens`. The token itself is never logged or returned.
"""

import base64
import json
from datetime import datetime, timezone
from typing import Any, Dict, Optional


def payload(token: str) -> Optional[Dict[str, Any]]:
    parts = (token or "").split(".")
    if len(parts) != 3:
        return None
    segment = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(segment.encode("ascii")))
    except (ValueError, UnicodeError):
        return None
    return data if isinstance(data, dict) else None


def expiry(token: str) -> Optional[datetime]:
    exp = (payload(token) or {}).get("exp")
    if not isinstance(exp, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(exp, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def token_id(token: str) -> Optional[str]:
    jti = (payload(token) or {}).get("jti")
    return jti if isinstance(jti, str) else None
