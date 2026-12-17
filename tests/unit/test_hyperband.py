from __future__ import annotations

import json
from pathlib import Path

import yaml

from rsi.algo import (
    HyperbandAlgo,
    SuccessiveHalvingAlgo,
    build_hyperband_brackets,
    build_sh_bracket,
    load_algo,
    sample_rung_subsets,
)
from rsi.contract import AdapterConfig, EvolveConfig, ScoreReportModel
from rsi.contract.evolve import HyperbandSpec
from rsi.improver import ImproveContext, ImproveResult
from rsi.runner import BuildResult, EvalRunResult
from rsi.scheduler import Scheduler


def test_sh_and_hyperband_brackets_math() -> None:
    spec = HyperbandSpec(eta=2, min_fraction=0.25, max_candidates=4)
    sh = build_sh_bracket(spec)
    assert sh.initial_candidates == 4
    assert sh.rung_fractions == (0.25, 0.5, 1.0)
    assert sh.rung_survivors == (2, 1, 1)

    brackets = build_hyperband_brackets(spec)
    # s_max = floor(log2(4)) = 2 -> brackets s=2, s=1, s=0
    assert [b.bracket_index for b in brackets] == [2, 1, 0]
    assert brackets[0].rung_fractions == (0.25, 0.5, 1.0)
    assert brackets[1].rung_fractions == (0.5, 1.0)
    assert brackets[2].rung_fractions == (1.0,)

    assert isinstance(load_algo("successive_halving"), SuccessiveHalvingAlgo)
    assert isinstance(load_algo("hyperband"), HyperbandAlgo)

    cfg = EvolveConfig.model_validate(
        {
            "adapter": "toy",
            "algo": "hyperband",
            "hyperband": {"eta": 3, "min_fraction": 0.12, "max_candidates": 9, "concurrency": 3},
        }
    )
    assert cfg.algo == "hyperband"
    assert cfg.hyperband.eta == 3
    assert cfg.hyperband.max_candidates == 9


def test_sample_rung_subsets_nested_and_stratified() -> None:
    cases = []
    for g in ("g1", "g2"):
        for i in range(4):
            cases.append(
                {
                    "case_id": f"{g}-{i}",
                    "group": g,
                    "weight": 1.0,
                    "scores": {"pass_rate": 0.5},
                    "failures": [],
                    "repeat_count": 1,
                }
            )
    rep = ScoreReportModel.model_validate(
        {
            "schema_version": "1",
            "split": "dev",
            "repeats": 1,
            "scores": {"pass_rate": 0.5},
            "repeat_scores": [{"pass_rate": 0.5}],
            "sigma": {"pass_rate": 0.0},
            "cases": cases,
        }
    )
    subsets = sample_rung_subsets(rep, (0.25, 0.5, 1.0), seed=42)
    assert subsets[0] is not None and len(subsets[0]) == 2
    assert subsets[1] is not None and len(subsets[1]) == 4
    assert subsets[2] is None

    # Strictly nested
    assert set(subsets[0]).issubset(set(subsets[1]))
    # Stratified across g1 and g2
    assert {cid.split("-")[0] for cid in subsets[0]} == {"g1", "g2"}


def _setup_hb_adapter(tmp_path: Path, *, algo: str, concurrency: int = 1) -> Path:
    ad = tmp_path / f"{algo}_ad"
    (ad / "artifact").mkdir(parents=True)
    (ad / "data").mkdir(parents=True)
    (ad / "artifact" / "SYSTEM.md").write_text("score: 0.40\n", encoding="utf-8")

    dev_lines = [
        json.dumps({"case_id": f"c-{i}", "group": "g1" if i % 2 == 0 else "g2", "input": {}, "gold": {}})
        for i in range(8)
    ]
    (ad / "data" / "dev.jsonl").write_text("\n".join(dev_lines) + "\n", encoding="utf-8")
    (ad / "data" / "holdout.jsonl").write_text(
        json.dumps({"case_id": "h-0", "group": "g1", "input": {}, "gold": {}}) + "\n", encoding="utf-8"
    )
    (ad / "adapter.yaml").write_text(
        yaml.safe_dump(
            {
                "name": f"{algo}_ad",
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
                "adapter": f"{algo}_ad",
                "algo": algo,
                "improver": {"kind": "mock"},
                "budget": {"rounds": 2, "candidates_per_round": 4},
                "hyperband": {
                    "eta": 2,
                    "min_fraction": 0.25,
                    "max_candidates": 4,
                    "concurrency": concurrency,
                    "seed": 7,
                },
                "gate": {
                    "require_strict_improvement": True,
                    "min_delta": 0.01,
                    "no_regression": {"per_sample": False, "tolerance": 0.05},
                    "holdout": {"every": 1, "accept_if": ">= champion - 0.01"},
                },
            }
        ),
        encoding="utf-8",
    )
    return ad


class _ScoreTagImprover:
    """Writes a deterministic score per candidate label so we can verify early elimination."""

    def __init__(self, score_by_label: dict[str, float]) -> None:
        self.score_by_label = score_by_label

    def improve(self, ctx: ImproveContext) -> ImproveResult:
        label = ctx.candidate_label or "cand-1"
        val = self.score_by_label.get(label, 0.5)
        (ctx.worktree / "SYSTEM.md").write_text(
            f"label: {label}\nscore: {val:.4f}\n", encoding="utf-8"
        )
        return ImproveResult(status="ok", summary=f"{label} -> {val:.2f}", agent="mock", version="1", usd=0.01, tokens=50, wall_s=0.01)


class _TrackingRunner:
    def __init__(self) -> None:
        self.eval_calls: list[tuple[str, str, int | None]] = []

    def cleanup_round_containers(self, round_id: str) -> int:
        return 0

    def run_build(self, round_id: str, worktree: Path, adapter: AdapterConfig) -> BuildResult:
        return BuildResult(ok=True, exit_code=0, build_dir=None, stdout="", stderr="", wall_s=0.01)

    def run_eval(
        self,
        round_id: str,
        worktree: Path,
        adapter: AdapterConfig,
        adapter_dir: Path,
        *,
        split_name: str,
        build_dir: Path | None = None,
        subset_ids: list[str] | None = None,
    ) -> EvalRunResult:
        text = (worktree / "SYSTEM.md").read_text(encoding="utf-8")
        val = 0.40
        for line in text.splitlines():
            if line.startswith("score:"):
                val = float(line.split(":", 1)[1].strip())
        self.eval_calls.append((round_id, split_name, len(subset_ids) if subset_ids is not None else None))

        if split_name == "dev":
            all_ids = [f"c-{i}" for i in range(8)]
            used_ids = subset_ids if subset_ids is not None else all_ids
            cases = [
                {
                    "case_id": cid,
                    "group": "g1" if int(cid.split("-")[1]) % 2 == 0 else "g2",
                    "weight": 1.0,
                    "scores": {"pass_rate": val},
                    "failures": [] if val >= 0.6 else [{"field": "f", "kind": "low"}],
                    "repeat_count": 1,
                }
                for cid in used_ids
            ]
        else:
            cases = [
                {
                    "case_id": "h-0",
                    "group": "g1",
                    "weight": 1.0,
                    "scores": {"pass_rate": val},
                    "failures": [],
                    "repeat_count": 1,
                }
            ]
        rep = ScoreReportModel.model_validate(
            {
                "schema_version": "1",
                "split": split_name,
                "repeats": 1,
                "scores": {"pass_rate": val},
                "repeat_scores": [{"pass_rate": val}],
                "sigma": {"pass_rate": 0.0},
                "cases": cases,
            }
        )
        return EvalRunResult(ok=True, exit_code=0, report=rep, reason="ok", image_digest="wb:v1.0", wall_s=0.01)


def test_successive_halving_eliminates_weak_candidates_early(tmp_path: Path) -> None:
    ad = _setup_hb_adapter(tmp_path, algo="successive_halving", concurrency=2)
    runner = _TrackingRunner()
    improver = _ScoreTagImprover({"cand-1": 0.45, "cand-2": 0.55, "cand-3": 0.90, "cand-4": 0.72})

    sched = Scheduler(ad, runner=runner, improver=improver)
    records = sched.run_rounds(rounds=1)
    assert len(records) == 1
    rec = records[0]
    assert rec.gate.decision == "promote"
    assert rec.scores["dev"]["pass_rate"] == 0.90
    assert rec.scores["holdout"]["pass_rate"] == 0.90
    assert "cand-3" in rec.gate.reason

    # Verify multi-fidelity pruning:
    # Rung 0 (25% -> 2 cases): 4 candidates evaluated
    # Rung 1 (50% -> 4 cases): only top 2 (cand-3, cand-4) evaluated
    # Rung 2 (100% -> None): only top 1 (cand-3) evaluated on full dev + holdout!
    r1_dev_calls = [(rid, sub) for rid, split, sub in runner.eval_calls if split == "dev" and rid.startswith("r-0001-")]
    assert sum(1 for _, sub in r1_dev_calls if sub == 2) == 4
    assert sum(1 for _, sub in r1_dev_calls if sub == 4) == 2
    assert sum(1 for _, sub in r1_dev_calls if sub is None) == 1
    # Weak candidates cand-1 and cand-2 were NEVER evaluated on full dev
    assert not any("cand-1" in rid and sub is None for rid, sub in r1_dev_calls)
    assert not any("cand-2" in rid and sub is None for rid, sub in r1_dev_calls)
    # Experience distilled
    assert (ad / ".rsi" / "EXPERIENCE.md").is_file()


def test_hyperband_cycles_brackets_across_rounds(tmp_path: Path) -> None:
    ad = _setup_hb_adapter(tmp_path, algo="hyperband", concurrency=2)
    runner = _TrackingRunner()
    # Round 1 promotes to 0.75 (cand-3), Round 2 promotes to 0.88 (cand-2)
    call_count = {"n": 0}

    class _TwoRoundImprover:
        def improve(self, ctx: ImproveContext) -> ImproveResult:
            call_count["n"] += 1
            label = ctx.candidate_label or "cand-1"
            base = 0.75 if ctx.round_id == "r-0001" else 0.88
            val = base if label == "cand-2" else base - 0.15
            (ctx.worktree / "SYSTEM.md").write_text(
                f"round: {ctx.round_id}\nlabel: {label}\nscore: {val:.4f}\n", encoding="utf-8"
            )
            return ImproveResult(status="ok", summary=f"{ctx.round_id}:{label}", agent="mock", version="1", usd=0.01, tokens=40, wall_s=0.01)

    sched = Scheduler(ad, runner=runner, improver=_TwoRoundImprover())
    records = sched.run_rounds(rounds=2)
    assert [r.gate.decision for r in records] == ["promote", "promote"]
    # Round 1 uses bracket s=2, Round 2 cycles to bracket s=1
    assert "_s2_" in records[0].gate.reason
    assert "_s1_" in records[1].gate.reason
