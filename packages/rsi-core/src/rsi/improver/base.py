from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol


@dataclass(frozen=True)
class ImproveContext:
    round_id: str
    worktree: Path
    mutable_paths: list[str]
    evidence_path: Path
    dev_data_path: Path | None
    timeout_s: int = 300
    prompt_override: str | None = None
    experience_path: Path | None = None
    candidate_label: str = ""
    playbook_text: str | None = None
    playbook_path: Path | None = None


@dataclass(frozen=True)
class ImproveResult:
    status: Literal["ok", "no_change", "timeout", "error"]
    agent: str
    version: str
    summary: str
    wall_s: float
    tokens: int | None = None
    usd: float | None = None
    raw_output: dict[str, Any] | None = None
    bullet_feedback: tuple[tuple[str, str], ...] = ()


class Improver(Protocol):
    name: str
    version: str

    def improve(self, ctx: ImproveContext) -> ImproveResult: ...
