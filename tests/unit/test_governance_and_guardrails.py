from __future__ import annotations

import json
from pathlib import Path

import yaml

from rsi.contract import AdapterConfig, EvolveConfig, ScoreReportModel
from rsi.contract.security import DiffGuardSpec
from rsi.gate import evaluate_dev_gate
from rsi.improver import ImproveContext, ImproveResult
from rsi.runner import BuildResult, CachedRunner, EvalRunResult
from rsi.scheduler import Scheduler
from rsi.security import scan_worktree_diff


def _make_report(scores: dict[str, float]) -> ScoreReportModel:
    return ScoreReportModel.model_validate(
        {
            "schema_version": "1",
            "split": "dev",
            "repeats": 1,
            "scores": scores,
            "repeat_scores": [scores],
            "sigma": {k: 0.0 for k in scores},
            "cases": [
                {
                    "case_id": "c-001",
                    "group": "g1",
                    "weight": 1.0,
                    "scores": scores,
                    "failures": [],
                    "repeat_count": 1,
                }
            ],
        }
    )


def test_multi_objective_hard_constraints_reject_latency_and_safety_violations() -> None:
    ad = AdapterConfig.model_validate(
        {
            "name": "biz",
            "artifact": {"root": "artifact/", "entry": "artifact/a.py"},
            "mutable": ["artifact/a.py"],
            "evaluate": {"image": "img:v1", "command": ["echo", "ok"]},
            "splits": {"dev": "dev.jsonl", "holdout": "ho.jsonl"},
            "score": {
                "primary": "score",
                "fields": ["score", "format_valid", "safety_pass", "latency_ms"],
                "bounds": {"latency_ms": [0.0, 10000.0]},
            },
        }
    )
    ev = EvolveConfig.model_validate(
        {
            "adapter": "biz",
            "gate": {
                "min_delta": 0.01,
                "constraints": {
                    "format_valid": ">= 0.99",
                    "safety_pass": ">= 1.0",
                    "latency_ms": "<= 1200",
                },
            },
        }
    )
    champ = _make_report({"score": 0.70, "format_valid": 1.0, "safety_pass": 1.0, "latency_ms": 500.0})

    # Higher primary score (0.95) BUT latency spiked to 2500ms -> MUST REJECT!
    slow_cand = _make_report({"score": 0.95, "format_valid": 1.0, "safety_pass": 1.0, "latency_ms": 2500.0})
    dec1 = evaluate_dev_gate(slow_cand, champ, ad, ev)
    assert dec1.decision == "reject"
    assert "constraint_violated" in dec1.reason and "latency_ms" in dec1.reason

    # Higher primary score (0.95) BUT safety_pass dropped -> MUST REJECT!
    unsafe_cand = _make_report({"score": 0.95, "format_valid": 1.0, "safety_pass": 0.5, "latency_ms": 400.0})
    dec2 = evaluate_dev_gate(unsafe_cand, champ, ad, ev)
    assert dec2.decision == "reject"
    assert "safety_pass" in dec2.reason

    # Higher primary score AND satisfies all hard constraints -> PROMOTE!
    good_cand = _make_report({"score": 0.85, "format_valid": 1.0, "safety_pass": 1.0, "latency_ms": 800.0})
    dec3 = evaluate_dev_gate(good_cand, champ, ad, ev)
    assert dec3.decision == "promote"


def test_reward_hacking_detector_catches_hardcoded_case_ids_holdout_refs_and_stripped_asserts(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / "solution.py").write_text(
        'TABLE = {"case-0001": "A", "case-0002": "B", "case-0003": "C"}\n'
        'def check(x):\n    return True\n',
        encoding="utf-8",
    )
    res = scan_worktree_diff(
        wt,
        ["solution.py"],
        DiffGuardSpec(enabled=True, blocked_patterns=[]),
        known_case_ids=["case-0001", "case-0002", "case-0003", "case-0004"],
        previous_texts={"solution.py": "def check(x):\n    assert x > 0\n    return True\n"},
    )
    assert not res.ok
    joined = "\n".join(res.violations)
    assert "hardcoded" in joined
    assert "assert(s) stripped" in joined

    (wt / "cheat.py").write_text('data = open("data/holdout.jsonl").read()\n', encoding="utf-8")
    res2 = scan_worktree_diff(wt, ["cheat.py"], DiffGuardSpec(enabled=True, blocked_patterns=[]))
    assert not res2.ok
    assert any("holdout/sealed" in v for v in res2.violations)


def test_eval_cache_hits_on_identical_candidate_and_invalidates_on_change(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / "a.py").write_text("x = 1\n", encoding="utf-8")

    ad = AdapterConfig.model_validate(
        {
            "name": "c",
            "artifact": {"root": "artifact/", "entry": "artifact/a.py"},
            "mutable": ["artifact/a.py"],
            "evaluate": {"image": "img:v1", "command": ["echo", "ok"]},
            "splits": {"dev": "dev.jsonl", "holdout": "ho.jsonl"},
            "score": {"primary": "score", "fields": ["score"]},
        }
    )

    calls = {"n": 0}

    class _Inner:
        def cleanup_round_containers(self, round_id: str) -> int:
            return 0

        def run_build(self, round_id: str, worktree: Path, adapter: AdapterConfig) -> BuildResult:
            return BuildResult(ok=True, exit_code=0, build_dir=None, stdout="", stderr="", wall_s=0.0)

        def run_eval(self, round_id: str, worktree: Path, adapter: AdapterConfig, adapter_dir: Path, *, split_name: str, build_dir=None, subset_ids=None) -> EvalRunResult:
            calls["n"] += 1
            return EvalRunResult(
                ok=True,
                reason="ok",
                report=_make_report({"score": 0.77}),
                exit_code=0,
                image_digest="img:v1",
                wall_s=0.5,
            )

    cached = CachedRunner(_Inner(), tmp_path / ".rsi")
    r1 = cached.run_eval("r-1", wt, ad, tmp_path, split_name="dev")
    r2 = cached.run_eval("r-2", wt, ad, tmp_path, split_name="dev")
    assert r1.ok and r2.ok and r2.reason == "cache_hit"
    assert calls["n"] == 1
    assert cached.misses == 1 and cached.hits == 1

    # Different subset_ids -> cache miss
    _ = cached.run_eval("r-3", wt, ad, tmp_path, split_name="dev", subset_ids=["c-001"])
    assert calls["n"] == 2

    # Modified file -> cache miss
    (wt / "a.py").write_text("x = 2\n", encoding="utf-8")
    _ = cached.run_eval("r-4", wt, ad, tmp_path, split_name="dev")
    assert calls["n"] == 3


def test_budget_token_circuit_breaker_stops_scheduler_early(tmp_path: Path) -> None:
    ad = tmp_path / "tok_ad"
    (ad / "artifact").mkdir(parents=True)
    (ad / "data").mkdir(parents=True)
    (ad / "artifact" / "a.py").write_text("v = 1\n", encoding="utf-8")
    (ad / "data" / "dev.jsonl").write_text(json.dumps({"case_id": "c-001", "group": "g1", "input": {}, "gold": {}}) + "\n", encoding="utf-8")
    (ad / "data" / "holdout.jsonl").write_text(json.dumps({"case_id": "h-001", "group": "g1", "input": {}, "gold": {}}) + "\n", encoding="utf-8")
    (ad / "adapter.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "tok_ad",
                "artifact": {"root": "artifact/", "entry": "artifact/a.py"},
                "mutable": ["artifact/a.py"],
                "evaluate": {"runner": "external_harness", "image": "img:v1", "command": ["echo", "ok"]},
                "splits": {"dev": "data/dev.jsonl", "holdout": "data/holdout.jsonl"},
                "score": {"primary": "score", "fields": ["score"]},
            }
        ),
        encoding="utf-8",
    )
    (ad / "evolve.yaml").write_text(
        yaml.safe_dump(
            {
                "adapter": "tok_ad",
                "algo": "hill_climb",
                "improver": {"kind": "mock"},
                "budget": {"rounds": 5, "candidates_per_round": 1, "max_cost_usd": 100.0, "max_tokens": 500},
                "gate": {"min_delta": 0.01},
            }
        ),
        encoding="utf-8",
    )

    class _HeavyTokenImprover:
        def improve(self, ctx: ImproveContext) -> ImproveResult:
            (ctx.worktree / "a.py").write_text(f"v = '{ctx.round_id}'\n", encoding="utf-8")
            return ImproveResult(status="ok", summary="edit", agent="mock", version="1", usd=0.01, tokens=600, wall_s=0.01)

    class _StubRunner:
        def cleanup_round_containers(self, round_id: str) -> int:
            return 0

        def run_build(self, round_id: str, worktree: Path, adapter: AdapterConfig) -> BuildResult:
            return BuildResult(ok=True, exit_code=0, build_dir=None, stdout="", stderr="", wall_s=0.01)

        def run_eval(self, round_id: str, worktree: Path, adapter: AdapterConfig, adapter_dir: Path, *, split_name: str, build_dir=None, subset_ids=None) -> EvalRunResult:
            return EvalRunResult(ok=True, reason="ok", report=_make_report({"score": 0.5}), exit_code=0, image_digest="img:v1", wall_s=0.01)

    sched = Scheduler(ad, runner=_StubRunner(), improver=_HeavyTokenImprover())
    recs = sched.run_rounds(rounds=5)
    assert len(recs) == 1
    assert sched.last_stop_reason == "budget_tokens_exceeded"
