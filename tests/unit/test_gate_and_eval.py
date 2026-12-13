from __future__ import annotations

import pytest

from rsi.algo import HillClimbAlgo, load_algo
from rsi.contract import AdapterConfig, CostInfo, DiffSummary, EvolveConfig, GateDecision, LedgerRecord, ScoreReportModel
from rsi.evaluate import build_evidence_bundle
from rsi.gate import eval_accept_if, evaluate_dev_gate, evaluate_holdout_gate


def _adapter() -> AdapterConfig:
    return AdapterConfig.model_validate(
        {
            "name": "toy",
            "artifact": {"root": "artifact/", "entry": "artifact/parser.py"},
            "mutable": ["artifact/patterns.yml"],
            "evaluate": {"image": "toy:2026.12.13", "command": ["python3", "/eval/main.py"]},
            "splits": {"dev": "data/dev.jsonl", "holdout": "data/holdout.jsonl"},
            "score": {"primary": "field_f1", "fields": ["field_f1"]},
            "noise": {"repeats": 1, "sigma": 0.005},
        }
    )


def _evolve() -> EvolveConfig:
    return EvolveConfig.model_validate(
        {
            "adapter": "toy",
            "algo": "hill_climb",
            "improver": {"kind": "mock"},
            "budget": {"rounds": 10, "candidates_per_round": 1, "max_cost_usd": 10.0},
            "gate": {
                "require_strict_improvement": True,
                "min_delta": 0.015,
                "no_regression": {"per_sample": True, "tolerance": 0.02},
                "holdout": {"every": 1, "accept_if": ">= champion - 0.003"},
            },
        }
    )


def _report(c1: float, c2: float, group1: str = "g1", group2: str = "g2") -> ScoreReportModel:
    avg = (c1 + c2) / 2.0
    return ScoreReportModel.model_validate(
        {
            "schema_version": "1",
            "split": "dev",
            "repeats": 1,
            "scores": {"field_f1": avg},
            "repeat_scores": [{"field_f1": avg}],
            "sigma": {"field_f1": 0.0},
            "cases": [
                {
                    "case_id": "c-1",
                    "group": group1,
                    "weight": 1.0,
                    "scores": {"field_f1": c1},
                    "failures": [] if c1 == 1.0 else [{"field": "ts", "kind": "missing"}],
                    "repeat_count": 1,
                },
                {
                    "case_id": "c-2",
                    "group": group2,
                    "weight": 1.0,
                    "scores": {"field_f1": c2},
                    "failures": [] if c2 == 1.0 else [{"field": "code", "kind": "wrong"}],
                    "repeat_count": 1,
                },
            ],
        }
    )


def test_accept_if_safe_evaluator_and_injection_rejection() -> None:
    assert eval_accept_if(">= champion - 0.003", 0.798, 0.800) is True
    assert eval_accept_if(">= champion - 0.003", 0.790, 0.800) is False
    assert eval_accept_if(">= champion", 0.800, 0.800) is True
    assert eval_accept_if("> champion + 0.01", 0.820, 0.800) is True
    assert eval_accept_if(">= 0.5", 0.6, 0.8) is True

    for bad in ("__import__('os').system('id')", "champion * 2", "invalid expr", ">= unknown_var"):
        with pytest.raises(ValueError):
            eval_accept_if(bad, 0.5, 0.5)


def test_dev_gate_strict_improvement_and_per_sample_regression() -> None:
    ad = _adapter()
    ev = _evolve()
    champ = _report(0.60, 0.60)

    # Strict improvement, no regression
    good = _report(0.70, 0.60)
    d1 = evaluate_dev_gate(good, champ, ad, ev)
    assert d1.decision == "promote"
    assert d1.delta == pytest.approx(0.05)

    # Below min_delta (0.005 < 0.015)
    tiny = _report(0.61, 0.60)
    d2 = evaluate_dev_gate(tiny, champ, ad, ev)
    assert d2.decision == "reject"
    assert "min_delta" in d2.reason

    # Aggregate improves (+0.05), but c-2 drops by 0.10 > tolerance 0.02
    regressed = _report(0.80, 0.50)
    d3 = evaluate_dev_gate(regressed, champ, ad, ev)
    assert d3.decision == "reject"
    assert "c-2" in d3.regressed_cases


def test_holdout_gate_marks_overfit_on_drop() -> None:
    ok = evaluate_holdout_gate(0.798, 0.800, ">= champion - 0.003")
    assert ok.decision == "promote"
    overfit = evaluate_holdout_gate(0.750, 0.800, ">= champion - 0.003")
    assert overfit.decision == "overfit"


def test_build_evidence_bundle_caps_per_group_and_summarizes_failure_codes() -> None:
    ad = _adapter()
    rep = _report(0.25, 0.50, group1="nginx", group2="api")
    bundle = build_evidence_bundle(rep, ad, parent_round="r-0001", top_n_per_group=1)
    assert bundle.parent_round == "r-0001"
    assert bundle.failure_code_distribution == {"ts:missing": 1, "code:wrong": 1}
    assert len(bundle.top_failures_by_group["nginx"]) == 1
    assert bundle.top_failures_by_group["nginx"][0].case_id == "c-1"


def test_hill_climb_selects_latest_promoted_or_seed() -> None:
    algo = load_algo("hill_climb")
    assert isinstance(algo, HillClimbAlgo)
    assert algo.select_parent([], "seed_sha") == "seed_sha"

    r1 = LedgerRecord(
        round="r-0001",
        candidate="c-1",
        parent="seed_sha",
        algo="hill_climb",
        diff=DiffSummary(sha="sha_1"),
        gate=GateDecision(decision="promote", reason="ok"),
        cost=CostInfo(),
        eval_image="toy:2026.12.13",
        trace="t",
    )
    r2 = LedgerRecord(
        round="r-0002",
        candidate="c-2",
        parent="sha_1",
        algo="hill_climb",
        diff=DiffSummary(sha="sha_2"),
        gate=GateDecision(decision="reject", reason="no"),
        cost=CostInfo(),
        eval_image="toy:2026.12.13",
        trace="t",
    )
    assert algo.select_parent([r1, r2], "seed_sha") == "sha_1"
