from __future__ import annotations

import re
import time
from typing import Any

from rsi.improver.base import ImproveContext, ImproveResult

_ROUND_NUM_RE = re.compile(r"(\d+)$")


def _bullet_feedback(step: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    raw = step.get("bullet_feedback") or []
    if not isinstance(raw, list):
        return ()
    found: list[tuple[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        bullet_id = str(item.get("id") or item.get("bullet_id") or "").strip()
        tag = str(item.get("tag") or "").strip().lower()
        if bullet_id and tag in ("helpful", "harmful"):
            found.append((bullet_id, tag))
    return tuple(found)


class MockImprover:
    """Deterministic scripted improver for M0/M1 acceptance and unit testing."""

    name: str = "mock"
    version: str = "0.1.0"

    def __init__(self, script: list[dict[str, Any]] | None = None) -> None:
        self._script = list(script or [])
        self._cursor = 0

    def _select_step(self, round_id: str) -> dict[str, Any]:
        if not self._script:
            return {"action": "no_change"}
        m = _ROUND_NUM_RE.search(round_id)
        if m:
            idx = max(0, int(m.group(1)) - 1)
            if idx < len(self._script):
                return self._script[idx]
            return self._script[idx % len(self._script)]
        step = self._script[self._cursor % len(self._script)]
        self._cursor += 1
        return step

    def improve(self, ctx: ImproveContext) -> ImproveResult:
        t0 = time.monotonic()
        step = self._select_step(ctx.round_id)
        action = str(step.get("action", "no_change"))
        cost_usd = step.get("cost_usd", 0.01)
        tokens = step.get("tokens", 100)

        if "sleep_s" in step:
            time.sleep(float(step["sleep_s"]))

        if action == "no_change":
            return ImproveResult(
                status="no_change",
                agent=self.name,
                version=self.version,
                summary="scripted no_change",
                wall_s=time.monotonic() - t0,
                tokens=tokens,
                usd=cost_usd,
            )

        if action == "timeout":
            return ImproveResult(
                status="timeout",
                agent=self.name,
                version=self.version,
                summary="scripted timeout",
                wall_s=time.monotonic() - t0,
                tokens=tokens,
                usd=cost_usd,
            )

        if action in ("write", "out_of_scope", "overfit", "read_rubric"):
            rel_path = str(step["path"])
            target = ctx.worktree / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(step["content"]), encoding="utf-8")
            return ImproveResult(
                status="ok",
                agent=self.name,
                version=self.version,
                summary=str(step.get("summary", f"mock {action}: {rel_path}")),
                wall_s=time.monotonic() - t0,
                tokens=tokens,
                usd=cost_usd,
                bullet_feedback=_bullet_feedback(step),
            )

        if action == "append":
            rel_path = str(step["path"])
            target = ctx.worktree / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            prev = target.read_text(encoding="utf-8") if target.exists() else ""
            target.write_text(prev + str(step["content"]), encoding="utf-8")
            return ImproveResult(
                status="ok",
                agent=self.name,
                version=self.version,
                summary=str(step.get("summary", f"mock append: {rel_path}")),
                wall_s=time.monotonic() - t0,
                tokens=tokens,
                usd=cost_usd,
                bullet_feedback=_bullet_feedback(step),
            )

        return ImproveResult(
            status="error",
            agent=self.name,
            version=self.version,
            summary=f"unknown mock action: {action}",
            wall_s=time.monotonic() - t0,
        )
