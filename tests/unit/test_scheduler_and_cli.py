from __future__ import annotations

import json
from pathlib import Path

import yaml
from typer.testing import CliRunner

from rsi.cli import app
from rsi.contract import AdapterConfig, ScoreReportModel
from rsi.improver import MockImprover
from rsi.runner import BuildResult, EvalRunResult
from rsi.scheduler import Scheduler


def _setup_fake_adapter(tmp_path: Path, *, max_cost_usd: float = 50.0, script: list[dict] | None = None) -> Path:
    ad = tmp_path / "toy_ad"
    (ad / "artifact").mkdir(parents=True)
    (ad / "data").mkdir(parents=True)
    (ad / "artifact" / "parser.py").write_text("SCORE = 0.60\n", encoding="utf-8")
    (ad / "artifact" / "patterns.yml").write_text("score_dev: 0.60\nscore_holdout: 0.60\n", encoding="utf-8")
    (ad / "data" / "dev.jsonl").write_text(
        json.dumps({"case_id": "c-1", "group": "g1", "input": {}, "gold": {}}) + "\n",
        encoding="utf-8",
    )
    (ad / "data" / "holdout.jsonl").write_text(
        json.dumps({"case_id": "h-1", "group": "g1", "input": {}, "gold": {}}) + "\n",
        encoding="utf-8",
    )
    (ad / "adapter.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "toy_ad",
                "artifact": {"root": "artifact/", "entry": "artifact/parser.py"},
                "mutable": ["artifact/patterns.yml"],
                "evaluate": {"image": "toy:2026.12.13", "command": ["python3", "/eval/main.py"]},
                "splits": {"dev": "data/dev.jsonl", "holdout": "data/holdout.jsonl"},
                "score": {"primary": "field_f1", "fields": ["field_f1"]},
                "noise": {"repeats": 1, "sigma": 0.005},
            }
        ),
        encoding="utf-8",
    )
    (ad / "evolve.yaml").write_text(
        yaml.safe_dump(
            {
                "adapter": "toy_ad",
                "algo": "hill_climb",
                "improver": {"kind": "mock", "extra": {"script": script or []}},
                "budget": {"rounds": 5, "candidates_per_round": 1, "max_cost_usd": max_cost_usd},
                "gate": {
                    "require_strict_improvement": True,
                    "min_delta": 0.02,
                    "no_regression": {"per_sample": True, "tolerance": 0.02},
                    "holdout": {"every": 1, "accept_if": ">= champion - 0.003"},
                },
            }
        ),
        encoding="utf-8",
    )
    return ad


class _FakeRunner:
    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.eval_calls: list[tuple[str, str]] = []
        self.cleaned_rounds: list[str] = []

    def run_build(self, round_id: str, worktree: Path, adapter: AdapterConfig) -> BuildResult:
        return BuildResult(ok=True, exit_code=0, build_dir=self.state_dir / "build", stdout="", stderr="", wall_s=0.01)

    def run_eval(self, round_id: str, worktree: Path, adapter: AdapterConfig, adapter_dir: Path, *, split_name: str, build_dir=None) -> EvalRunResult:
        self.eval_calls.append((round_id, split_name))
        cfg = yaml.safe_load((worktree / "patterns.yml").read_text(encoding="utf-8"))
        val = float(cfg[f"score_{split_name}"])
        cid = "c-1" if split_name == "dev" else "h-1"
        report = ScoreReportModel.model_validate(
            {
                "schema_version": "1",
                "split": split_name,
                "repeats": 1,
                "scores": {"field_f1": val},
                "repeat_scores": [{"field_f1": val}],
                "sigma": {"field_f1": 0.0},
                "cases": [
                    {
                        "case_id": cid,
                        "group": "g1",
                        "weight": 1.0,
                        "scores": {"field_f1": val},
                        "failures": [] if val >= 1.0 else [{"field": "code", "kind": "wrong"}],
                        "repeat_count": 1,
                    }
                ],
            }
        )
        return EvalRunResult(ok=True, reason="ok", report=report, exit_code=0, image_digest="sha256:fake", wall_s=0.01)

    def cleanup_round_containers(self, round_id: str) -> int:
        self.cleaned_rounds.append(round_id)
        return 0


def test_holdout_never_called_when_dev_gate_rejects(tmp_path: Path) -> None:
    script = [
        {"action": "write", "path": "patterns.yml", "content": "score_dev: 0.605\nscore_holdout: 0.99\n"},
    ]
    ad = _setup_fake_adapter(tmp_path, script=script)
    runner = _FakeRunner(ad / ".rsi")
    sched = Scheduler(ad, runner=runner, improver=MockImprover(script=script))

    sched.run_baseline()
    runner.eval_calls.clear()

    records = sched.run_rounds(rounds=1)
    assert len(records) == 1
    assert records[0].gate.decision == "reject"
    assert ("r-0001", "dev") in runner.eval_calls
    assert ("r-0001", "holdout") not in runner.eval_calls


def test_scheduler_recovers_incomplete_checkpoint_and_resumes(tmp_path: Path) -> None:
    script = [
        {"action": "write", "path": "patterns.yml", "content": "score_dev: 0.70\nscore_holdout: 0.70\n"},
    ]
    ad = _setup_fake_adapter(tmp_path, script=script)
    runner = _FakeRunner(ad / ".rsi")
    sched = Scheduler(ad, runner=runner, improver=MockImprover(script=script))
    sched.run_baseline()

    # Simulate crash mid-round r-0001
    sched.ledger.save_checkpoint("r-0001", "evaluate_dev", status="running", parent_ref=sched.repo.get_champion_sha())
    records = sched.run_rounds(rounds=1)
    assert "r-0001" in runner.cleaned_rounds
    assert records[0].round == "r-0001"
    assert records[0].gate.decision == "promote"
    assert sched.ledger.get_incomplete_round() is None


def test_scheduler_stops_when_max_cost_usd_reached(tmp_path: Path) -> None:
    script = [
        {"action": "write", "path": "patterns.yml", "content": "score_dev: 0.70\nscore_holdout: 0.70\n", "cost_usd": 0.60},
        {"action": "write", "path": "patterns.yml", "content": "score_dev: 0.80\nscore_holdout: 0.80\n", "cost_usd": 0.60},
        {"action": "write", "path": "patterns.yml", "content": "score_dev: 0.90\nscore_holdout: 0.90\n", "cost_usd": 0.60},
    ]
    ad = _setup_fake_adapter(tmp_path, max_cost_usd=1.0, script=script)
    runner = _FakeRunner(ad / ".rsi")
    sched = Scheduler(ad, runner=runner, improver=MockImprover(script=script))
    sched.run_baseline()
    records = sched.run_rounds(rounds=3)
    assert len(records) == 2  # stops after cost hits 1.20 >= 1.0


def test_cli_new_adapter_and_validate_commands(tmp_path: Path) -> None:
    cli = CliRunner()
    target = tmp_path / "demo_biz"
    r1 = cli.invoke(app, ["new-adapter", str(target)])
    assert r1.exit_code == 0, r1.stdout
    assert (target / "adapter.yaml").exists()
    assert (target / "evolve.yaml").exists()

    r2 = cli.invoke(app, ["validate", "--adapter", str(target)])
    assert r2.exit_code == 0, r2.stdout
    assert "ok" in r2.stdout.lower()
