from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from rsi.contract.adapter import AdapterConfig


class FailureItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str
    kind: str
    detail: str | None = None


class CaseScoreModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    group: str
    weight: float = Field(default=1.0, gt=0.0)
    scores: dict[str, float]
    failures: list[FailureItemModel] = Field(default_factory=list)
    repeat_count: int = Field(ge=1)


class ScoreReportModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1"]
    split: str
    repeats: int = Field(ge=1)
    scores: dict[str, float]
    repeat_scores: list[dict[str, float]]
    sigma: dict[str, float] = Field(default_factory=dict)
    cases: list[CaseScoreModel]


def _check_finite_and_bounds(
    scores: dict[str, float],
    adapter: AdapterConfig,
    context: str,
) -> None:
    for name, val in scores.items():
        if not isinstance(val, (int, float)) or not math.isfinite(val):
            raise ValueError(f"non-finite score for '{name}' in {context}: {val}")
        lo, hi = adapter.score.bounds_for(name)
        if val < lo or val > hi:
            raise ValueError(f"score '{name}'={val} out of bounds [{lo}, {hi}] in {context}")


def validate_score_report(
    raw: dict[str, Any],
    adapter: AdapterConfig,
    *,
    expected_split: str,
    expected_repeats: int,
    agg_tolerance: float = 1e-4,
) -> ScoreReportModel:
    """Strictly verify a score.json payload against schema v1, bounds, repeats, and aggregate consistency."""
    report = ScoreReportModel.model_validate(raw)

    if report.split != expected_split:
        raise ValueError(f"split mismatch: expected '{expected_split}', got '{report.split}'")
    if report.repeats != expected_repeats:
        raise ValueError(f"repeats mismatch: expected {expected_repeats}, got {report.repeats}")
    if len(report.repeat_scores) != expected_repeats:
        raise ValueError(
            f"repeat_scores length mismatch: expected {expected_repeats}, got {len(report.repeat_scores)}"
        )
    if not report.cases:
        raise ValueError("score report contains zero cases")

    primary = adapter.score.primary
    if primary not in report.scores:
        raise ValueError(f"primary score '{primary}' missing from report.scores")

    _check_finite_and_bounds(report.scores, adapter, "report.scores")
    for idx, rep in enumerate(report.repeat_scores):
        _check_finite_and_bounds(rep, adapter, f"repeat_scores[{idx}]")
    for name, val in report.sigma.items():
        if not math.isfinite(val) or val < 0:
            raise ValueError(f"invalid sigma for '{name}': {val}")

    seen_ids: set[str] = set()
    total_weight = 0.0
    weighted_primary = 0.0
    for case in report.cases:
        if case.case_id in seen_ids:
            raise ValueError(f"duplicate case_id in score report: {case.case_id}")
        seen_ids.add(case.case_id)
        if case.repeat_count != expected_repeats:
            raise ValueError(
                f"case '{case.case_id}' repeat_count mismatch: expected {expected_repeats}, got {case.repeat_count}"
            )
        if primary not in case.scores:
            raise ValueError(f"primary score '{primary}' missing in case '{case.case_id}'")
        _check_finite_and_bounds(case.scores, adapter, f"case[{case.case_id}]")
        total_weight += case.weight
        weighted_primary += case.weight * case.scores[primary]

    recomputed = weighted_primary / total_weight
    reported = report.scores[primary]
    if abs(recomputed - reported) > agg_tolerance:
        raise ValueError(
            f"aggregate score mismatch for '{primary}': reported={reported:.6f}, "
            f"recomputed={recomputed:.6f} (tol={agg_tolerance})"
        )

    return report
