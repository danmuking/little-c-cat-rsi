from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import yaml

from rsi.contract import AdapterConfig, ScoreReportModel
from rsi.improver import ImproveContext, ImproveResult
from rsi.runner import BuildResult, EvalRunResult
from rsi.scheduler import Scheduler


def _setup_parallel_h2(tmp_path: Path, *, concurrency: int = 3) -> Path:
    ad = tmp_path / "par_h2"
    (ad / "artifact").mkdir(parents=True)
    (ad / "data").mkdir(parents=True)
    (ad / "artifact" / "SYSTEM.md").write_text("score: 0.40\n", encoding="utf-8")
    (ad / "data" / "dev.jsonl").write_text(
        json.dumps({"case_id": "c-1", "group": "g1", "input": {}, "gold": {}}) + "\n", encoding="utf-8"
    )
    (ad / "data" / "holdout.jsonl").write_text(
        json.dumps({"case_id": "h-1", "group": "g1", "input": {}, "gold": {}}) + "\n", encoding="utf-8"
    )
    (ad / "adapter.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "par_h2",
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
                "adapter": "par_h2",
                "algo": "harness2",
                "improver": {"kind": "mock"},
                "budget": {"rounds": 1, "candidates_per_round": 3, "max_cost_usd": 10.0},
                "harness2": {"probe_concurrency": concurrency, "compose": False, "experience_max_chars": 2000},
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


def test_harness2_probe_concurrency_runs_candidates_in_parallel(tmp_path: Path) -> None:
    ad = _setup_parallel_h2(tmp_path, concurrency=3)

    active = 0
    max_active = 0
    lock = threading.Lock()

    class _ConcurrentImprover:
        name = "par_mock"
        version = "0.1"

        def improve(self, ctx: ImproveContext) -> ImproveResult:
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.25)
            score_map = {"cand-1": 0.60, "cand-2": 0.85, "cand-3": 0.70}
            val = score_map.get(ctx.candidate_label, 0.50)
            (ctx.worktree / "SYSTEM.md").write_text(f"score: {val}\n", encoding="utf-8")
            with lock:
                active -= 1
            return ImproveResult(status="ok", agent=self.name, version=self.version, summary=ctx.candidate_label, wall_s=0.25, usd=0.01)

    class _Runner:
        def __init__(self, state_dir: Path) -> None:
            self.state_dir = state_dir

        def run_build(self, round_id: str, worktree: Path, adapter: AdapterConfig) -> BuildResult:
            return BuildResult(ok=True, exit_code=0, build_dir=self.state_dir / "b", stdout="", stderr="", wall_s=0.01)

        def run_eval(self, round_id: str, worktree: Path, adapter: AdapterConfig, adapter_dir: Path, *, split_name: str, build_dir=None, subset_ids=None) -> EvalRunResult:
            txt = (worktree / "SYSTEM.md").read_text(encoding="utf-8")
            val = float(txt.split(":", 1)[1].strip())
            cid = "c-1" if split_name == "dev" else "h-1"
            rep = ScoreReportModel.model_validate(
                {
                    "schema_version": "1",
                    "split": split_name,
                    "repeats": 1,
                    "scores": {"pass_rate": val},
                    "repeat_scores": [{"pass_rate": val}],
                    "sigma": {"pass_rate": 0.0},
                    "cases": [{"case_id": cid, "group": "g1", "weight": 1.0, "scores": {"pass_rate": val}, "failures": [], "repeat_count": 1}],
                }
            )
            return EvalRunResult(ok=True, reason="ok", report=rep, exit_code=0, image_digest="wb:v1.0", wall_s=0.01)

        def cleanup_round_containers(self, round_id: str) -> int:
            return 0

    sched = Scheduler(ad, runner=_Runner(ad / ".rsi"), improver=_ConcurrentImprover())
    sched.run_baseline()
    recs = sched.run_rounds(rounds=1)
    assert recs[0].gate.decision == "promote"
    assert recs[0].scores["dev"]["pass_rate"] == 0.85
    # Verify actual parallel execution (at least 2 candidates overlapped!)
    assert max_active >= 2


def test_rsi_eval_runner_supports_subset_ids(tmp_path: Path) -> None:
    from rsi_eval import Case, CaseResult, run

    data = tmp_path / "dev.jsonl"
    data.write_text(
        "\n".join(json.dumps({"case_id": f"c-{i}", "group": "g", "input": {}, "gold": {}}) for i in range(1, 5)) + "\n",
        encoding="utf-8",
    )
    out = tmp_path / "score.json"
    rc = run(
        lambda c: CaseResult(scores={"s": 1.0}),
        argv=["--split", str(data), "--out", str(out), "--subset-ids", "c-1,c-3"],
    )
    assert rc == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert [c["case_id"] for c in payload["cases"]] == ["c-1", "c-3"]


def test_gepa_two_stage_minibatch_rejects_early_and_writes_experience(tmp_path: Path) -> None:
    ad = tmp_path / "gepa_mb"
    (ad / "artifact").mkdir(parents=True)
    (ad / "data").mkdir(parents=True)
    (ad / "artifact" / "SYSTEM.md").write_text("score: 0.40\n", encoding="utf-8")
    (ad / "data" / "dev.jsonl").write_text(
        "\n".join(json.dumps({"case_id": f"c-{i}", "group": "g", "input": {}, "gold": {}}) for i in range(1, 5)) + "\n",
        encoding="utf-8",
    )
    (ad / "data" / "holdout.jsonl").write_text(
        json.dumps({"case_id": "h-1", "group": "g", "input": {}, "gold": {}}) + "\n", encoding="utf-8"
    )
    (ad / "adapter.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "gepa_mb",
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
                "adapter": "gepa_mb",
                "algo": "gepa",
                "improver": {"kind": "mock"},
                "budget": {"rounds": 2, "candidates_per_round": 1, "max_cost_usd": 10.0},
                "gepa": {"minibatch_size": 2, "minibatch_eval": True, "merge_prob": 0.0, "seed": 42},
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

    eval_calls: list[tuple[str, str, list[str] | None]] = []

    class _MbRunner:
        def __init__(self, state_dir: Path) -> None:
            self.state_dir = state_dir

        def run_build(self, round_id: str, worktree: Path, adapter: AdapterConfig) -> BuildResult:
            return BuildResult(ok=True, exit_code=0, build_dir=self.state_dir / "b", stdout="", stderr="", wall_s=0.01)

        def run_eval(
            self,
            round_id: str,
            worktree: Path,
            adapter: AdapterConfig,
            adapter_dir: Path,
            *,
            split_name: str,
            build_dir=None,
            subset_ids: list[str] | None = None,
        ) -> EvalRunResult:
            eval_calls.append((round_id, split_name, subset_ids))
            val = float((worktree / "SYSTEM.md").read_text(encoding="utf-8").split(":", 1)[1].strip())
            cids = subset_ids if subset_ids is not None else ([f"c-{i}" for i in range(1, 5)] if split_name == "dev" else ["h-1"])
            rep = ScoreReportModel.model_validate(
                {
                    "schema_version": "1",
                    "split": split_name,
                    "repeats": 1,
                    "scores": {"pass_rate": val},
                    "repeat_scores": [{"pass_rate": val}],
                    "sigma": {"pass_rate": 0.0},
                    "cases": [
                        {"case_id": cid, "group": "g", "weight": 1.0, "scores": {"pass_rate": val}, "failures": [] if val >= 0.9 else [{"field": "f", "kind": "wrong"}], "repeat_count": 1}
                        for cid in cids
                    ],
                }
            )
            return EvalRunResult(ok=True, reason="ok", report=rep, exit_code=0, image_digest="wb:v1.0", wall_s=0.01)

        def cleanup_round_containers(self, round_id: str) -> int:
            return 0

    class _MbImprover:
        name = "mb_mock"
        version = "0.1"

        def improve(self, ctx: ImproveContext) -> ImproveResult:
            val = 0.35 if ctx.round_id == "r-0001" else 0.80
            (ctx.worktree / "SYSTEM.md").write_text(f"score: {val}\n", encoding="utf-8")
            return ImproveResult(status="ok", agent=self.name, version=self.version, summary=f"set {val}", wall_s=0.01)

    sched = Scheduler(ad, runner=_MbRunner(ad / ".rsi"), improver=_MbImprover())
    sched.run_baseline()
    eval_calls.clear()

    recs = sched.run_rounds(rounds=2)
    # r-0001 fails minibatch (0.35 <= 0.40) -> NEVER runs full dev eval!
    assert recs[0].gate.decision == "reject"
    assert "minibatch" in recs[0].gate.reason
    r1_calls = [c for c in eval_calls if c[0] == "r-0001"]
    assert len(r1_calls) == 1 and r1_calls[0][2] is not None and len(r1_calls[0][2]) == 2

    # r-0002 passes minibatch (0.80 > 0.40) -> runs full dev -> promotes -> writes EXPERIENCE.md!
    assert recs[1].gate.decision == "promote"
    r2_dev_full = [c for c in eval_calls if c[0] == "r-0002" and c[1] == "dev" and c[2] is None]
    assert len(r2_dev_full) == 1
    assert (ad / ".rsi" / "EXPERIENCE.md").is_file()
    assert "r-0002" in (ad / ".rsi" / "EXPERIENCE.md").read_text(encoding="utf-8")
