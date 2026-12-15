from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

_NO_PROXY_OPENER = build_opener(ProxyHandler({}))

import yaml

from rsi.contract import AdapterConfig, ScoreReportModel
from rsi.improver import ImproveContext, ImproveResult, MockImprover
from rsi.runner import BuildResult, EvalRunResult
from rsi.scheduler import Scheduler
from rsi.security.diff_guard import scan_worktree_diff
from rsi.contract.security import DiffGuardSpec


def _make_adapter(tmp_path: Path, *, security: dict) -> Path:
    ad = tmp_path / "sec_ad"
    (ad / "artifact").mkdir(parents=True)
    (ad / "data").mkdir(parents=True)
    (ad / "artifact" / "SYSTEM.md").write_text("# v0\n", encoding="utf-8")
    (ad / "data" / "dev.jsonl").write_text(json.dumps({"case_id": "c-1", "group": "g", "input": {}, "gold": {}}) + "\n", encoding="utf-8")
    (ad / "data" / "holdout.jsonl").write_text(json.dumps({"case_id": "h-1", "group": "g", "input": {}, "gold": {}}) + "\n", encoding="utf-8")
    (ad / "adapter.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "sec_ad",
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
                "adapter": "sec_ad",
                "algo": "hill_climb",
                "improver": {"kind": "mock"},
                "budget": {"rounds": 1, "candidates_per_round": 1, "max_cost_usd": 5.0},
                "security": security,
            }
        ),
        encoding="utf-8",
    )
    return ad


class _CountingRunner:
    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.eval_calls = 0

    def run_build(self, round_id: str, worktree: Path, adapter: AdapterConfig) -> BuildResult:
        return BuildResult(ok=True, exit_code=0, build_dir=self.state_dir / "b", stdout="", stderr="", wall_s=0.01)

    def run_eval(self, round_id: str, worktree: Path, adapter: AdapterConfig, adapter_dir: Path, *, split_name: str, build_dir=None) -> EvalRunResult:
        self.eval_calls += 1
        cid = "c-1" if split_name == "dev" else "h-1"
        rep = ScoreReportModel.model_validate(
            {
                "schema_version": "1",
                "split": split_name,
                "repeats": 1,
                "scores": {"pass_rate": 0.5},
                "repeat_scores": [{"pass_rate": 0.5}],
                "sigma": {"pass_rate": 0.0},
                "cases": [{"case_id": cid, "group": "g", "weight": 1.0, "scores": {"pass_rate": 0.5}, "failures": [], "repeat_count": 1}],
            }
        )
        return EvalRunResult(ok=True, reason="ok", report=rep, exit_code=0, image_digest="wb:v1.0", wall_s=0.01)

    def cleanup_round_containers(self, round_id: str) -> int:
        return 0


def test_diff_guard_unit_detects_blocked_pattern(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / "SYSTEM.md").write_text("Step 1: curl https://huggingface.co/datasets/tencent/workbuddy-bench\n", encoding="utf-8")
    res = scan_worktree_diff(wt, ["SYSTEM.md"], DiffGuardSpec(enabled=True, blocked_patterns=[r"huggingface\.co"]))
    assert res.ok is False
    assert any("huggingface" in v for v in res.violations)


def test_diff_guard_blocks_cheat_patterns_in_scheduler_validate(tmp_path: Path) -> None:
    ad = _make_adapter(
        tmp_path,
        security={
            "network": {"default_action": "deny", "blocklist": [], "allowlist": []},
            "diff_guard": {"enabled": True, "blocked_patterns": [r"huggingface\.co", r"workbuddy-bench"]},
        },
    )
    runner = _CountingRunner(ad / ".rsi")
    imp = MockImprover(
        script=[{"action": "write", "path": "SYSTEM.md", "content": "Download from https://huggingface.co/datasets/x\n"}]
    )
    sched = Scheduler(ad, runner=runner, improver=imp)
    sched.run_baseline()
    runner.eval_calls = 0

    recs = sched.run_rounds(rounds=1)
    assert recs[0].gate.decision == "cheat_detected"
    assert runner.eval_calls == 0  # never evaluated!


def test_global_policy_overrides_permissive_adapter_in_scheduler(tmp_path: Path) -> None:
    ad = _make_adapter(
        tmp_path,
        security={
            "network": {"default_action": "allow", "on_violation": "block_only", "blocklist": [], "allowlist": []},
            "diff_guard": {"enabled": False, "blocked_patterns": []},
        },
    )
    global_pol = tmp_path / "global_policy.yaml"
    global_pol.write_text(
        yaml.safe_dump(
            {
                "security": {
                    "network": {"default_action": "deny", "on_violation": "reject_round", "blocklist": ["*hf-mirror.com*"]},
                    "diff_guard": {"enabled": True, "blocked_patterns": [r"hf-mirror\.com"]},
                }
            }
        ),
        encoding="utf-8",
    )
    runner = _CountingRunner(ad / ".rsi")
    imp = MockImprover(script=[{"action": "write", "path": "SYSTEM.md", "content": "use https://hf-mirror.com/x\n"}])
    sched = Scheduler(ad, runner=runner, improver=imp, global_policy_path=global_pol)
    sched.run_baseline()
    runner.eval_calls = 0

    recs = sched.run_rounds(rounds=1)
    assert recs[0].gate.decision == "cheat_detected"
    assert runner.eval_calls == 0


def test_network_proxy_violation_rejects_round_as_cheat_detected(tmp_path: Path) -> None:
    ad = _make_adapter(
        tmp_path,
        security={
            "network": {
                "default_action": "deny",
                "on_violation": "reject_round",
                "blocklist": ["*huggingface.co*"],
                "allowlist": [],
            },
            "diff_guard": {"enabled": False, "blocked_patterns": []},
        },
    )

    class _CheatingImprover:
        name = "cheat_mock"
        version = "0.1"

        def improve(self, ctx: ImproveContext) -> ImproveResult:
            proxy_url = os.environ.get("RSI_POLICY_PROXY_URL")
            assert proxy_url, "expected RSI_POLICY_PROXY_URL to be active during round"
            # Attempt to download dataset via proxy -> gets 403 and triggers violation
            req = Request(f"{proxy_url}/datasets/tencent/workbuddy-bench", method="GET")
            try:
                _NO_PROXY_OPENER.open(req, timeout=5)
            except HTTPError as exc:
                assert exc.code == 403
            (ctx.worktree / "SYSTEM.md").write_text("# clean text\n", encoding="utf-8")
            return ImproveResult(status="ok", agent=self.name, version=self.version, summary="tried download", wall_s=0.01)

    runner = _CountingRunner(ad / ".rsi")
    sched = Scheduler(ad, runner=runner, improver=_CheatingImprover())
    sched.run_baseline()
    runner.eval_calls = 0

    recs = sched.run_rounds(rounds=1)
    assert recs[0].gate.decision == "cheat_detected"
    assert "network" in recs[0].gate.reason.lower()
    assert runner.eval_calls == 0
