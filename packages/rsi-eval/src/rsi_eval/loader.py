from __future__ import annotations

import statistics
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from typing import Any

from rsi_eval.caseset import CaseSet
from rsi_eval.sampler import Sampler
from rsi_eval.types import Case, CaseResult, FailureItem, ScoreReport

Evaluator = Callable[[Case], CaseResult]


def _normalize_failures(raw_failures: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in raw_failures:
        if isinstance(item, FailureItem):
            out.append(item.to_dict())
        elif isinstance(item, dict):
            out.append(dict(item))
        else:
            out.append({"field": "unknown", "kind": str(item)})
    return out


class Loader:
    """Runs an evaluator over sampled cases with concurrency, timeouts, and repeats."""

    def __init__(
        self,
        caseset: CaseSet,
        sampler: Sampler,
        evaluator: Evaluator,
        *,
        concurrency: int = 8,
        timeout: float = 60.0,
        repeats: int = 1,
    ) -> None:
        if repeats < 1:
            raise ValueError("repeats must be >= 1")
        if concurrency < 1:
            raise ValueError("concurrency must be >= 1")
        self.caseset = caseset
        self.sampler = sampler
        self.evaluator = evaluator
        self.concurrency = concurrency
        self.timeout = timeout
        self.repeats = repeats

    def _run_one(self, case: Case) -> CaseResult:
        try:
            return self.evaluator(case)
        except Exception as exc:  # noqa: BLE001
            return CaseResult(
                scores={},
                failures=[FailureItem(field="__case__", kind="error", detail=f"{type(exc).__name__}: {exc}")],
                error=str(exc),
            )

    def run(self, *, split: str = "dev") -> ScoreReport:
        cases = [self.caseset[i] for i in self.sampler]
        if not cases:
            raise ValueError("sampler yielded zero cases")

        per_case_runs: dict[str, list[CaseResult]] = {c.case_id: [] for c in cases}
        metric_names: set[str] = set()

        with ThreadPoolExecutor(max_workers=self.concurrency) as pool:
            for _ in range(self.repeats):
                futures = [(case, pool.submit(self._run_one, case)) for case in cases]
                for case, fut in futures:
                    try:
                        res = fut.result(timeout=self.timeout)
                    except FutureTimeout:
                        res = CaseResult(
                            scores={},
                            failures=[FailureItem(field="__case__", kind="timeout", detail=f"exceeded {self.timeout}s")],
                            error="timeout",
                        )
                    per_case_runs[case.case_id].append(res)
                    metric_names.update(res.scores.keys())

        ordered_metrics = sorted(metric_names)
        total_weight = sum(c.weight for c in cases)

        repeat_scores: list[dict[str, float]] = []
        for rep_idx in range(self.repeats):
            rep_agg: dict[str, float] = {}
            for m in ordered_metrics:
                weighted_sum = sum(
                    c.weight * float(per_case_runs[c.case_id][rep_idx].scores.get(m, 0.0))
                    for c in cases
                )
                rep_agg[m] = weighted_sum / total_weight
            repeat_scores.append(rep_agg)

        agg_scores: dict[str, float] = {}
        sigma: dict[str, float] = {}
        for m in ordered_metrics:
            vals = [r[m] for r in repeat_scores]
            agg_scores[m] = sum(vals) / len(vals)
            sigma[m] = statistics.stdev(vals) if len(vals) > 1 else 0.0

        case_records: list[dict[str, Any]] = []
        for case in cases:
            runs = per_case_runs[case.case_id]
            case_avg_scores = {
                m: sum(float(r.scores.get(m, 0.0)) for r in runs) / len(runs)
                for m in ordered_metrics
            }
            # Deduplicate failure entries while preserving order
            failures: list[dict[str, Any]] = []
            seen_fail: set[tuple[str, str, str | None]] = set()
            for r in runs:
                for f in _normalize_failures(r.failures):
                    key = (str(f.get("field", "")), str(f.get("kind", "")), f.get("detail"))
                    if key not in seen_fail:
                        seen_fail.add(key)
                        failures.append(f)

            case_records.append(
                {
                    "case_id": case.case_id,
                    "group": case.group,
                    "weight": case.weight,
                    "scores": case_avg_scores,
                    "failures": failures,
                    "repeat_count": len(runs),
                }
            )

        return ScoreReport(
            schema_version="1",
            split=split,
            repeats=self.repeats,
            scores=agg_scores,
            repeat_scores=repeat_scores,
            sigma=sigma,
            cases=case_records,
        )
