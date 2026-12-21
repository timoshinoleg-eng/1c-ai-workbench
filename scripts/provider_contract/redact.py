from __future__ import annotations

import re
from collections.abc import Iterable

_AUTH_HEADER = re.compile(r"(?i)(authorization:\s*(?:basic|bearer)\s+)\S+")
_ACCESS_TOKEN = re.compile(r'(?i)("access_token"\s*:\s*")[^"]*')


def redact(text: str, secrets: Iterable[str]) -> str:
    """Remove secret values. Header scheme names stay; the credential does not."""
    cleaned = text
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(secret, "***")
    cleaned = _AUTH_HEADER.sub(r"\1***", cleaned)
    return _ACCESS_TOKEN.sub(r"\1***", cleaned)
