from __future__ import annotations

from rsi.contract import AdapterConfig, EvolveConfig, GateDecision, ScoreReportModel
from rsi.gate.expr import eval_accept_if


def evaluate_metric_constraints(
    candidate: ScoreReportModel,
    champion: ScoreReportModel,
    constraints: dict[str, str],
) -> list[str]:
    """Evaluate multi-objective hard constraints (latency, format_valid, safety_pass, etc.)."""
    violations: list[str] = []
    for metric, expr in constraints.items():
        if metric not in candidate.scores:
            violations.append(f"{metric} missing from score report (required {expr})")
            continue
        cand_v = candidate.scores[metric]
        champ_v = champion.scores.get(metric, 0.0)
        if not eval_accept_if(expr, cand_v, champ_v):
            violations.append(f"{metric}={cand_v:.4f} violated '{expr}' (champion={champ_v:.4f})")
    return violations


def evaluate_dev_gate(
    candidate: ScoreReportModel,
    champion: ScoreReportModel,
    adapter: AdapterConfig,
    evolve: EvolveConfig,
) -> GateDecision:
    primary = adapter.score.primary
    cand_score = candidate.scores[primary]
    champ_score = champion.scores[primary]
    delta = cand_score - champ_score
    min_delta = evolve.effective_min_delta(sigma=adapter.noise.sigma)

    if evolve.gate.constraints:
        c_violations = evaluate_metric_constraints(candidate, champion, evolve.gate.constraints)
        if c_violations:
            return GateDecision(
                decision="reject",
                reason=f"constraint_violated: {'; '.join(c_violations)}",
                delta=delta,
            )

    if evolve.gate.require_strict_improvement:
        if (min_delta == 0.0 and delta <= 0.0) or (min_delta > 0.0 and delta < min_delta):
            return GateDecision(
                decision="reject",
                reason=f"delta {delta:.6f} below min_delta {min_delta:.6f}",
                delta=delta,
            )

    if evolve.gate.no_regression.per_sample:
        tol = evolve.gate.no_regression.tolerance
        champ_by_id = {c.case_id: c.scores[primary] for c in champion.cases}
        regressed: list[str] = []
        for c in candidate.cases:
            prev = champ_by_id.get(c.case_id)
            if prev is not None and (prev - c.scores[primary]) > tol + 1e-12:
                regressed.append(c.case_id)
        if regressed:
            return GateDecision(
                decision="reject",
                reason=f"per_sample regression on {len(regressed)} case(s) beyond tolerance {tol}",
                delta=delta,
                regressed_cases=regressed,
            )

    return GateDecision(
        decision="promote",
        reason="strict_improvement",
        delta=delta,
    )


def evaluate_holdout_gate(
    candidate_score: float,
    champion_score: float,
    accept_if: str,
) -> GateDecision:
    delta = candidate_score - champion_score
    if eval_accept_if(accept_if, candidate_score, champion_score):
        return GateDecision(
            decision="promote",
            reason="holdout_accepted",
            delta=delta,
        )
    return GateDecision(
        decision="overfit",
        reason=f"holdout {candidate_score:.6f} failed '{accept_if}' (champion={champion_score:.6f})",
        delta=delta,
    )
