from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class EvidenceCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    group: str
    primary_score: float
    failures: list[dict[str, Any]] = Field(default_factory=list)


class EvidenceBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parent_round: str
    primary_metric: str
    parent_primary_score: float
    total_cases: int
    failure_code_distribution: dict[str, int] = Field(default_factory=dict)
    top_failures_by_group: dict[str, list[EvidenceCase]] = Field(default_factory=dict)
