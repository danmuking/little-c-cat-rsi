from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from rsi.contract import AdapterConfig, CostInfo, DiffSummary, GateDecision, LedgerRecord
from rsi.improver import AntigravityImprover, ImproveContext, PiAgentImprover
from rsi.improver.piagent import _parse_pi_jsonl
from rsi.ledger import LedgerStore
from rsi.runner import ExternalHarnessRunner
from rsi.versions import ArtifactRepo

REPO_ROOT = Path(__file__).resolve().parents[2]
WB_ADAPTER = REPO_ROOT / "adapters" / "workbuddy_bench"


def _load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_c1_parse_harbor_results_handles_null_reward_and_trial_hash_dirs(tmp_path: Path) -> None:
    run_wb = _load_mod("wb_run_wb_c1", WB_ADAPTER / "eval" / "run_wb.py")
    res_dir = tmp_path / "wb_results"
    t1 = res_dir / "code_01__abc123"
    t2 = res_dir / "code_02__def456"
    t1.mkdir(parents=True)
    t2.mkdir(parents=True)
    (t1 / "result.json").write_text(
        json.dumps({"task_name": "code_01", "verifier_result": {"rewards": {"reward": 1.0}}, "steps": 8}),
        encoding="utf-8",
    )
    (t2 / "result.json").write_text(
        json.dumps({"task_name": "code_02", "verifier_result": {"rewards": {"reward": None}}, "timed_out": True}),
        encoding="utf-8",
    )
    parsed = run_wb.parse_harbor_results(res_dir)
    assert parsed["code_01"]["passed"] is True
    assert parsed["code_02"]["passed"] is False
    assert parsed["code_02"]["timed_out"] is True


def test_i7_validate_harness_yaml_rejects_invalid_types_and_values(tmp_path: Path) -> None:
    pi_wb = _load_mod("wb_pi_harness_i7", WB_ADAPTER / "eval" / "pi_wb_harness.py")
    bad = tmp_path / "harness.yaml"
    bad.write_text("max_turns: many\nthinking_level: bogus\ntool_timeout_s: -5\n", encoding="utf-8")
    with pytest.raises(ValueError):
        pi_wb.validate_harness_yaml(bad)


def test_i3_parse_pi_jsonl_does_not_double_count_streaming_and_turn_end() -> None:
    stream = "\n".join(
        [
            json.dumps({"type": "message_update", "message": {"role": "assistant", "usage": {"input": 100, "output": 50, "cost": {"total": 0.01}}}}),
            json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "done"}], "usage": {"input": 100, "output": 50, "cost": {"total": 0.01}}}}),
            json.dumps({"type": "turn_end", "message": {"role": "assistant", "usage": {"input": 100, "output": 50, "cost": {"total": 0.01}}}}),
        ]
    )
    summary, tokens, usd, _ = _parse_pi_jsonl(stream)
    assert summary == "done"
    assert tokens == 150
    assert usd == pytest.approx(0.01)


def test_i4_remove_round_worktrees_cleans_cand_and_composed_prefixes(tmp_path: Path) -> None:
    src = tmp_path / "artifact"
    src.mkdir()
    (src / "a.txt").write_text("v0\n", encoding="utf-8")
    repo = ArtifactRepo(tmp_path / ".rsi", src)
    seed = repo.ensure_initialized()

    w1 = repo.create_worktree("r-0001-cand-1", seed)
    w2 = repo.create_worktree("r-0001-composed", seed)
    w_other = repo.create_worktree("r-0002-cand-1", seed)

    repo.remove_round_worktrees("r-0001")
    assert not w1.exists()
    assert not w2.exists()
    assert w_other.exists()


def test_i5_external_runner_kills_process_group_on_timeout(tmp_path: Path) -> None:
    ad_dir = tmp_path / "ad"
    (ad_dir / "data").mkdir(parents=True)
    (ad_dir / "data" / "dev.jsonl").write_text(json.dumps({"case_id": "c-1", "group": "g", "input": {}, "gold": {}}) + "\n", encoding="utf-8")
    wt = tmp_path / "wt"
    wt.mkdir()
    pid_file = tmp_path / "child.pid"
    slow = tmp_path / "slow_eval.py"
    slow.write_text(
        "import subprocess, time, pathlib\n"
        "p = subprocess.Popen(['sleep', '30'])\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(p.pid))\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    ad = AdapterConfig.model_validate(
        {
            "name": "slow_ext",
            "artifact": {"root": "artifact/", "entry": "artifact/a.py"},
            "mutable": ["artifact/a.py"],
            "evaluate": {"runner": "external_harness", "image": "wb:v1.0", "command": [sys.executable, str(slow)], "timeout": 1},
            "splits": {"dev": "data/dev.jsonl", "holdout": "data/dev.jsonl"},
            "score": {"primary": "s", "fields": ["s"]},
        }
    )
    runner = ExternalHarnessRunner(tmp_path / ".rsi")
    res = runner.run_eval("r-0001", wt, ad, ad_dir, split_name="dev")
    assert res.ok is False
    assert "timed out" in res.reason
    if pid_file.exists():
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())
        try:
            os.kill(child_pid, 0)
            alive = True
        except ProcessLookupError:
            alive = False
        assert alive is False


def test_i6_ledger_and_antigravity_redact_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "sk-secret-value-must-never-leak-12345"
    monkeypatch.setenv("MODEL_API_KEY", secret)

    # LedgerStore redacts secrets before writing SQLite/JSONL
    store = LedgerStore(tmp_path / ".rsi")
    store.record_round(
        LedgerRecord(
            round="r-0001",
            candidate="c-1",
            parent="seed",
            algo="hill_climb",
            diff=DiffSummary(sha="abc1234"),
            gate=GateDecision(decision="no_change", reason=f"failed auth Bearer {secret}"),
            cost=CostInfo(),
            eval_image="toy:2026.12.13",
            trace="t",
        )
    )
    assert secret not in (tmp_path / ".rsi" / "ledger.jsonl").read_text(encoding="utf-8")

    # AntigravityImprover redacts secrets in stderr summary
    stub = tmp_path / "fail_agy.py"
    stub.write_text(f"#!/usr/bin/env python3\nimport sys\nsys.stderr.write('err Bearer {secret}')\nsys.exit(1)\n", encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    wt = tmp_path / "wt"
    wt.mkdir()
    ev = tmp_path / "ev.json"
    ev.write_text("{}", encoding="utf-8")
    res = AntigravityImprover(command=str(stub)).improve(
        ImproveContext(round_id="r-1", worktree=wt, mutable_paths=["a"], evidence_path=ev, dev_data_path=None)
    )
    assert secret not in res.summary


def test_c2_harness2_materializes_round_out_dev_score_for_crash_recovery(tmp_path: Path) -> None:
    h2_mod = _load_mod("test_harness2_helper", REPO_ROOT / "tests" / "unit" / "test_harness2.py")
    from rsi.scheduler import Scheduler

    ad = h2_mod._setup_harness2_adapter(tmp_path, candidates_per_round=2)
    sched = Scheduler(ad, runner=h2_mod._ScoreFromPromptRunner(ad / ".rsi"), improver=h2_mod._ScriptedHarness2Improver(0.85))
    sched.run_baseline()
    sched.run_rounds(rounds=1)
    assert (ad / ".rsi" / "runs" / "r-0001" / "out_dev" / "score.json").is_file()
