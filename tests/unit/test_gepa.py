from __future__ import annotations

import json
from pathlib import Path

import yaml

from rsi.algo import GepaAlgo, ParetoEntry, ParetoPool, load_algo
from rsi.contract import AdapterConfig, EvolveConfig, ScoreReportModel
from rsi.improver import ImproveContext, ImproveResult
from rsi.runner import BuildResult, EvalRunResult
from rsi.scheduler import Scheduler


def test_pareto_pool_frontier_coverage_and_complementary_crossover(tmp_path: Path) -> None:
    pool_file = tmp_path / "gepa_pool.json"
    pool = ParetoPool(pool_file)

    # Seed: 0.4 on both slices
    assert pool.add(ParetoEntry("seed", "sha0", 0.40, {"g1": 0.4, "g2": 0.4}, "seed")) is True
    # Cand A: strong on g1 (0.9), weak on g2 (0.2) -> Pareto-optimal on g1!
    assert pool.add(ParetoEntry("r-0001", "shaA", 0.55, {"g1": 0.9, "g2": 0.2}, "expert g1")) is True
    # Cand B: weak on g1 (0.2), strong on g2 (0.9) -> Pareto-optimal on g2!
    assert pool.add(ParetoEntry("r-0002", "shaB", 0.55, {"g1": 0.2, "g2": 0.9}, "expert g2")) is True
    # Cand C: strictly dominated (0.3, 0.3) -> NOT on frontier
    assert pool.add(ParetoEntry("r-0003", "shaC", 0.30, {"g1": 0.3, "g2": 0.3}, "dominated")) is False

    frontier_ids = {e.round_id for e in pool.frontier()}
    assert frontier_ids == {"r-0001", "r-0002"}

    # Complementary crossover pair must select (r-0001, r-0002)
    pair = pool.select_crossover_pair(seed=42)
    assert pair is not None
    assert {pair[0].round_id, pair[1].round_id} == {"r-0001", "r-0002"}

    # Reload from disk preserves frontier
    reloaded = ParetoPool(pool_file)
    assert {e.round_id for e in reloaded.frontier()} == {"r-0001", "r-0002"}


def test_evolve_config_accepts_gepa_spec() -> None:
    ev = EvolveConfig.model_validate(
        {
            "adapter": "toy",
            "algo": "gepa",
            "gepa": {"minibatch_size": 6, "merge_prob": 0.3, "seed": 7, "frontier_by": "group"},
        }
    )
    assert ev.algo == "gepa"
    assert ev.gepa.minibatch_size == 6
    assert ev.gepa.merge_prob == 0.3
    assert isinstance(load_algo("gepa"), GepaAlgo)


def _setup_gepa_adapter(tmp_path: Path) -> Path:
    ad = tmp_path / "gepa_ad"
    (ad / "artifact").mkdir(parents=True)
    (ad / "data").mkdir(parents=True)
    (ad / "artifact" / "SYSTEM.md").write_text("g1: 0.40\ng2: 0.40\n", encoding="utf-8")
    (ad / "data" / "dev.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"case_id": "c-1", "group": "g1", "input": {}, "gold": {}}),
                json.dumps({"case_id": "c-2", "group": "g2", "input": {}, "gold": {}}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (ad / "data" / "holdout.jsonl").write_text(
        json.dumps({"case_id": "h-1", "group": "g1", "input": {}, "gold": {}}) + "\n", encoding="utf-8"
    )
    (ad / "adapter.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "gepa_ad",
                "artifact": {"root": "artifact/", "entry": "artifact/SYSTEM.md"},
                "mutable": ["artifact/SYSTEM.md"],
                "evaluate": {"runner": "external_harness", "image": "wb:v1.0", "command": ["echo", "stub"]},
                "splits": {"dev": "data/dev.jsonl", "holdout": "data/holdout.jsonl"},
                "score": {"primary": "pass_rate", "fields": ["pass_rate"]},
            }
        ),
        encoding="utf-8",
    )
    (ad / "evolve.yaml").write_text(
        yaml.safe_dump(
            {
                "adapter": "gepa_ad",
                "algo": "gepa",
                "improver": {"kind": "mock"},
                "budget": {"rounds": 3, "candidates_per_round": 1, "max_cost_usd": 10.0},
                "gepa": {"minibatch_size": 2, "merge_prob": 1.0, "seed": 42, "frontier_by": "group"},
                "gate": {
                    "require_strict_improvement": True,
                    "min_delta": 0.25,
                    "no_regression": {"per_sample": False, "tolerance": 0.02},
                    "holdout": {"every": 1, "accept_if": ">= champion - 0.01"},
                },
            }
        ),
        encoding="utf-8",
    )
    return ad


class _TwoSliceRunner:
    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.holdout_rounds: list[str] = []

    def run_build(self, round_id: str, worktree: Path, adapter: AdapterConfig) -> BuildResult:
        return BuildResult(ok=True, exit_code=0, build_dir=self.state_dir / "b", stdout="", stderr="", wall_s=0.01)

    def run_eval(self, round_id: str, worktree: Path, adapter: AdapterConfig, adapter_dir: Path, *, split_name: str, build_dir=None) -> EvalRunResult:
        if split_name == "holdout":
            self.holdout_rounds.append(round_id)
        cfg = yaml.safe_load((worktree / "SYSTEM.md").read_text(encoding="utf-8"))
        g1 = float(cfg["g1"])
        g2 = float(cfg["g2"])
        avg = (g1 + g2) / 2.0
        if split_name == "dev":
            cases = [
                {"case_id": "c-1", "group": "g1", "weight": 1.0, "scores": {"pass_rate": g1}, "failures": [] if g1 >= 0.9 else [{"field": "f", "kind": "wrong"}], "repeat_count": 1},
                {"case_id": "c-2", "group": "g2", "weight": 1.0, "scores": {"pass_rate": g2}, "failures": [] if g2 >= 0.9 else [{"field": "f", "kind": "wrong"}], "repeat_count": 1},
            ]
        else:
            cases = [
                {"case_id": "h-1", "group": "g1", "weight": 1.0, "scores": {"pass_rate": avg}, "failures": [], "repeat_count": 1},
            ]
        rep = ScoreReportModel.model_validate(
            {
                "schema_version": "1",
                "split": split_name,
                "repeats": 1,
                "scores": {"pass_rate": avg},
                "repeat_scores": [{"pass_rate": avg}],
                "sigma": {"pass_rate": 0.0},
                "cases": cases,
            }
        )
        return EvalRunResult(ok=True, reason="ok", report=rep, exit_code=0, image_digest="wb:v1.0", wall_s=0.01)

    def cleanup_round_containers(self, round_id: str) -> int:
        return 0


class _GepaScriptedImprover:
    name = "gepa_mock"
    version = "0.1"

    def __init__(self) -> None:
        self.modes: list[str] = []

    def improve(self, ctx: ImproveContext) -> ImproveResult:
        prompt = ctx.prompt_override or ""
        if "GEPA Crossover" in prompt:
            self.modes.append("crossover")
            # Merge both Pareto specialists -> 0.90 / 0.90!
            (ctx.worktree / "SYSTEM.md").write_text("g1: 0.90\ng2: 0.90\n", encoding="utf-8")
            return ImproveResult(status="ok", agent=self.name, version=self.version, summary="merged g1+g2", wall_s=0.01)
        self.modes.append("reflect")
        if ctx.round_id == "r-0001":
            # Specialist A: g1=0.90, g2=0.20 (avg=0.55, delta=+0.15 < min_delta=0.25 -> rejected as global champ, but admitted to Pareto!)
            (ctx.worktree / "SYSTEM.md").write_text("g1: 0.90\ng2: 0.20\n", encoding="utf-8")
            return ImproveResult(status="ok", agent=self.name, version=self.version, summary="specialist g1", wall_s=0.01)
        # Specialist B: g1=0.20, g2=0.90 (avg=0.55, admitted to Pareto!)
        (ctx.worktree / "SYSTEM.md").write_text("g1: 0.20\ng2: 0.90\n", encoding="utf-8")
        return ImproveResult(status="ok", agent=self.name, version=self.version, summary="specialist g2", wall_s=0.01)


def test_gepa_end_to_end_pareto_admission_and_crossover_promotion(tmp_path: Path) -> None:
    ad = _setup_gepa_adapter(tmp_path)
    runner = _TwoSliceRunner(ad / ".rsi")
    imp = _GepaScriptedImprover()
    sched = Scheduler(ad, runner=runner, improver=imp)

    sched.run_baseline()
    runner.holdout_rounds.clear()

    recs = sched.run_rounds(rounds=2)
    assert len(recs) == 2
    # r-0001 does not beat global min_delta=0.25 (holdout NOT called), yet enters ParetoPool as g1 leader
    assert recs[0].gate.decision == "reject"
    # r-0002 crosses over complementary Pareto leaders (seed on g2 x r-0001 on g1) -> avg 0.90 -> promotes!
    assert imp.modes == ["reflect", "crossover"]
    assert recs[1].gate.decision == "promote"
    assert recs[1].scores["dev"]["pass_rate"] == 0.90
    assert runner.holdout_rounds == ["r-0002"]
