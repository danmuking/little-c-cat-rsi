"""Read helpful/harmful bullet tags reported by the generator."""

from __future__ import annotations

import re

from rsi.improver.base import ImproveResult
from rsi.memory.models import BulletFeedback

_TAG_RE = re.compile(r"\b(helpful|harmful)\s*[:=]\s*(b-\d+)\b", re.IGNORECASE)


def collect_feedback(result: ImproveResult) -> list[BulletFeedback]:
    found: list[BulletFeedback] = []
    seen: set[tuple[str, str]] = set()

    def add(bullet_id: str, tag: str) -> None:
        cleaned_id = bullet_id.strip()
        cleaned_tag = tag.strip().lower()
        if not cleaned_id or cleaned_tag not in ("helpful", "harmful"):
            return
        key = (cleaned_id, cleaned_tag)
        if key in seen:
            return
        seen.add(key)
        found.append(BulletFeedback(bullet_id=cleaned_id, tag=cleaned_tag))  # type: ignore[arg-type]

    for bullet_id, tag in result.bullet_feedback:
        add(str(bullet_id), str(tag))

    raw = result.raw_output or {}
    items = raw.get("bullet_feedback") if isinstance(raw, dict) else None
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict):
                add(str(item.get("id") or item.get("bullet_id") or ""), str(item.get("tag") or ""))

    for match in _TAG_RE.finditer(result.summary or ""):
        add(match.group(2), match.group(1))
    return found
