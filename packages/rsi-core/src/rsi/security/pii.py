from __future__ import annotations

import re
from collections import Counter
from typing import Any

# Ordered from most specific to most general so IDs/cards aren't misclassified as phones.
_PII_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("secret", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|Bearer\s+[A-Za-z0-9._-]{16,})\b"), "[SECRET_REDACTED]"),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[EMAIL_REDACTED]"),
    ("id_card", re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"), "[ID_CARD_REDACTED]"),
    ("card", re.compile(r"(?<!\d)(?:\d{4}[-\s]?){3}\d{4,7}(?!\d)"), "[CARD_REDACTED]"),
    ("phone", re.compile(r"(?<!\d)(?:\+?86[-\s]?)?1[3-9]\d{9}(?!\d)"), "[PHONE_REDACTED]"),
    ("ip", re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\b"), "[IP_REDACTED]"),
]


def sanitize_pii_text(text: str) -> tuple[str, dict[str, int]]:
    """Mask common business PII (phones, emails, ID cards, bank cards, secrets, IPs)."""
    counts: Counter[str] = Counter()
    out = text
    for kind, pattern, token in _PII_PATTERNS:
        out, n = pattern.subn(token, out)
        if n > 0:
            counts[kind] += n
    return out, dict(counts)


def sanitize_pii_obj(obj: Any) -> tuple[Any, dict[str, int]]:
    """Recursively sanitize PII in nested dict/list/str structures."""
    total: Counter[str] = Counter()

    def _walk(val: Any) -> Any:
        if isinstance(val, str):
            clean, c = sanitize_pii_text(val)
            total.update(c)
            return clean
        if isinstance(val, list):
            return [_walk(v) for v in val]
        if isinstance(val, dict):
            return {k: _walk(v) for k, v in val.items()}
        return val

    return _walk(obj), dict(total)
