from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Case:
    case_id: str
    group: str
    input: dict[str, Any]
    gold: dict[str, Any]
    weight: float = 1.0


@dataclass(frozen=True)
class FailureItem:
    field: str
    kind: str
    detail: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"field": self.field, "kind": self.kind}
        if self.detail is not None:
            d["detail"] = self.detail
        return d


@dataclass(frozen=True)
class CaseResult:
    scores: dict[str, float]
    failures: list[FailureItem] = field(default_factory=list)
    error: str | None = None


@dataclass(frozen=True)
class ScoreReport:
    schema_version: str
    split: str
    repeats: int
    scores: dict[str, float]
    repeat_scores: list[dict[str, float]]
    sigma: dict[str, float]
    cases: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "split": self.split,
            "repeats": self.repeats,
            "scores": self.scores,
            "repeat_scores": self.repeat_scores,
            "sigma": self.sigma,
            "cases": self.cases,
        }
