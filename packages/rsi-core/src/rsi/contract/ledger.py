from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class DiffSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    files: int = 0
    added: int = 0
    removed: int = 0
    sha: str = ""


class GateDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal[
        "baseline",
        "promote",
        "reject",
        "overfit",
        "no_change",
        "out_of_scope",
        "build_failed",
        "eval_invalid",
        "timeout",
        "cheat_detected",
    ]
    reason: str
    delta: float | None = None
    regressed_cases: list[str] = Field(default_factory=list)


class CostInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    usd: float | None = None
    tokens: int | None = None
    wall_s: float = 0.0


class ImproverInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent: str
    version: str = "0.0.0"


class LedgerRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    round: str
    candidate: str
    parent: str
    algo: str
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    diff: DiffSummary = Field(default_factory=DiffSummary)
    scores: dict[str, dict[str, float]] = Field(default_factory=dict)
    gate: GateDecision
    improver: ImproverInfo | None = None
    cost: CostInfo = Field(default_factory=CostInfo)
    eval_image: str
    eval_image_digest: str = ""
    trace: str
    sealed: dict[str, Any] = Field(default_factory=lambda: {"queried": False})
    extra: dict[str, Any] = Field(default_factory=dict)
