from __future__ import annotations

import json
from pathlib import Path

import yaml

from rsi.algo import Harness2Algo, ExperienceStore, load_algo
from rsi.contract import AdapterConfig, ScoreReportModel
from rsi.improver import ImproveContext, ImproveResult
from rsi.runner import BuildResult, EvalRunResult
from rsi.scheduler import Scheduler


def _setup_harness2_adapter(tmp_path: Path, *, candidates_per_round: int = 2) -> Path:
    ad = tmp_path / "h2_ad"
    (ad / "artifact").mkdir(parents=True)
    (ad / "data").mkdir(parents=True)
    (ad / "artifact" / "SYSTEM.md").write_text("base: 0.40\n", encoding="utf-8")
    (ad / "data" / "dev.jsonl").write_text(
        json.dumps({"case_id": "c-1", "group": "code", "input": {}, "gold": {}}) + "\n", encoding="utf-8"
    )
    (ad / "data" / "holdout.jsonl").write_text(
        json.dumps({"case_id": "h-1", "group": "code", "input": {}, "gold": {}}) + "\n", encoding="utf-8"
    )
    (ad / "adapter.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "h2_ad",
                "artifact": {"root": "artifact/", "entry": "artifact/SYSTEM.md"},
                "mutable": ["artifact/SYSTEM.md"],
                "evaluate": {"runner": "external_harness", "image": "wb:v1.0", "command": ["echo", "stub"]},
                "splits": {"dev": "data/dev.jsonl", "holdout": "data/holdout.jsonl"},
                "score": {"primary": "pass_rate", "fields": ["pass_rate"]},
                "noise": {"repeats": 1, "sigma": 0.0},
            }
        ),
        encoding="utf-8",
    )
    (ad / "evolve.yaml").write_text(
        yaml.safe_dump(
            {
                "adapter": "h2_ad",
                "algo": "harness2",
                "improver": {"kind": "mock"},
                "budget": {"rounds": 2, "candidates_per_round": candidates_per_round, "max_cost_usd": 10.0},
                "harness2": {"probe_concurrency": 1, "compose": True, "experience_max_chars": 2000},
                "gate": {
                    "require_strict_improvement": True,
                    "min_delta": 0.05,
                    "no_regression": {"per_sample": False, "tolerance": 0.02},
                    "holdout": {"every": 1, "accept_if": ">= champion - 0.01"},
                },
            }
        ),
        encoding="utf-8",
    )
    return ad


class _ScoreFromPromptRunner:
    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.eval_log: list[tuple[str, str]] = []

    def run_build(self, round_id: str, worktree: Path, adapter: AdapterConfig) -> BuildResult:
        return BuildResult(ok=True, exit_code=0, build_dir=self.state_dir / "build", stdout="", stderr="", wall_s=0.01)

    def run_eval(self, round_id: str, worktree: Path, adapter: AdapterConfig, adapter_dir: Path, *, split_name: str, build_dir=None) -> EvalRunResult:
        self.eval_log.append((round_id, split_name))
        text = (worktree / "SYSTEM.md").read_text(encoding="utf-8")
        # Parse score from last "score: X" or "base: X"
        val = 0.40
        for line in text.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                if k.strip() in ("base", "score", f"score_{split_name}"):
                    val = float(v.strip())
        cid = "c-1" if split_name == "dev" else "h-1"
        rep = ScoreReportModel.model_validate(
            {
                "schema_version": "1",
                "split": split_name,
                "repeats": 1,
                "scores": {"pass_rate": val},
                "repeat_scores": [{"pass_rate": val}],
                "sigma": {"pass_rate": 0.0},
                "cases": [
                    {
                        "case_id": cid,
                        "group": "code",
                        "weight": 1.0,
                        "scores": {"pass_rate": val},
                        "failures": [] if val >= 0.9 else [{"field": "test", "kind": "failed"}],
                        "repeat_count": 1,
                    }
                ],
            }
        )
        return EvalRunResult(
            ok=True,
            reason="ok",
            report=rep,
            exit_code=0,
            image_digest="wb:v1.0",
            wall_s=0.01,
            probe_traces={"cases": [{"case_id": cid, "status": "pass" if val >= 0.5 else "fail", "summary": f"val={val}"}]},
        )

    def cleanup_round_containers(self, round_id: str) -> int:
        return 0


class _ScriptedHarness2Improver:
    name = "mock"
    version = "0.1.0"

    def __init__(self, composed_score: float) -> None:
        self.composed_score = composed_score
        self.seen_labels: list[str] = []
        self.seen_prompts: list[str] = []

    def improve(self, ctx: ImproveContext) -> ImproveResult:
        self.seen_labels.append(ctx.candidate_label)
        self.seen_prompts.append(ctx.prompt_override or "")
        if ctx.candidate_label == "cand-1":
            (ctx.worktree / "SYSTEM.md").write_text("score: 0.60\n", encoding="utf-8")
            return ImproveResult(status="ok", agent="mock", version="0.1", summary="cand1 planning", wall_s=0.01, usd=0.02)
        if ctx.candidate_label == "cand-2":
            (ctx.worktree / "SYSTEM.md").write_text("score: 0.70\n", encoding="utf-8")
            return ImproveResult(status="ok", agent="mock", version="0.1", summary="cand2 tooling", wall_s=0.01, usd=0.02)
        if ctx.candidate_label == "composed":
            (ctx.worktree / "SYSTEM.md").write_text(f"score: {self.composed_score}\n", encoding="utf-8")
            return ImproveResult(status="ok", agent="mock", version="0.1", summary="composed best", wall_s=0.01, usd=0.03)
        return ImproveResult(status="no_change", agent="mock", version="0.1", summary="noop", wall_s=0.01)


def test_harness2_propose_probe_compose_and_experience_extraction(tmp_path: Path) -> None:
    assert isinstance(load_algo("harness2"), Harness2Algo)
    ad = _setup_harness2_adapter(tmp_path, candidates_per_round=2)
    runner = _ScoreFromPromptRunner(ad / ".rsi")
    imp = _ScriptedHarness2Improver(composed_score=0.85)

    sched = Scheduler(ad, runner=runner, improver=imp)
    sched.run_baseline()
    runner.eval_log.clear()

    records = sched.run_rounds(rounds=1)
    assert len(records) == 1
    rec = records[0]
    assert rec.gate.decision == "promote"
    assert rec.scores["dev"]["pass_rate"] == 0.85
    assert rec.scores["holdout"]["pass_rate"] == 0.85
    assert imp.seen_labels == ["cand-1", "cand-2", "composed"]

    # Holdout MUST NEVER be called during Probe (only once at Stage 7 after gate)
    holdout_calls = [x for x in runner.eval_log if x[1] == "holdout"]
    assert len(holdout_calls) == 1
    assert holdout_calls[0][0] == "r-0001"

    # EXPERIENCE.md populated with lesson from promoted round
    exp_path = ad / ".rsi" / "EXPERIENCE.md"
    assert exp_path.is_file()
    exp_text = exp_path.read_text(encoding="utf-8")
    assert "r-0001" in exp_text
    assert "promote" in exp_text


def test_harness2_monotonic_fallback_when_composed_worse_than_best_probe(tmp_path: Path) -> None:
    ad = _setup_harness2_adapter(tmp_path, candidates_per_round=2)
    runner = _ScoreFromPromptRunner(ad / ".rsi")
    # Composed (0.50) is worse than cand-2 (0.70) -> must fall back to cand-2 (0.70)
    imp = _ScriptedHarness2Improver(composed_score=0.50)

    sched = Scheduler(ad, runner=runner, improver=imp)
    sched.run_baseline()
    records = sched.run_rounds(rounds=1)
    assert records[0].gate.decision == "promote"
    assert records[0].scores["dev"]["pass_rate"] == 0.70


def test_experience_store_enforces_max_chars(tmp_path: Path) -> None:
    store = ExperienceStore(tmp_path / "EXPERIENCE.md", max_chars=500)
    for i in range(20):
        store.append_lesson(
            round_id=f"r-{i:04d}",
            decision="promote",
            delta=0.05,
            summary=f"lesson number {i} " + ("x" * 40),
        )
    text = store.read()
    assert len(text) <= 500
    assert "r-0019" in text
