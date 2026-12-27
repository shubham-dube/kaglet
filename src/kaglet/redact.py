"""Hide secrets in anything that is about to be printed or logged."""

from __future__ import annotations

import re

_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(jupyter-proxy\.kaggle\.net/k/[^/\s]+/)[^/\s\"'<>]+"), r"\1***"),
    (re.compile(r"\beyJ[\w-]{8,}(?:\.[\w-]*){1,4}"), "***"),
    (re.compile(r"\bKG[AR]T_\w+"), "***"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]{8,}"), r"\1 ***"),
    (re.compile(r"(?i)([?&](?:token|access_token|key)=)[^&\s\"'<>]+"), r"\1***"),
    (
        re.compile(
            r"(?i)(\"?(?:cookie|set-cookie|authorization|refresh_token|access_token|x-xsrf-token)\"?\s*[:=]\s*)\S.*"
        ),
        r"\1***",
    ),
]


def redact(text: str) -> str:
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return text
