from __future__ import annotations

import json
from pathlib import Path

import yaml

from rsi.contract import AdapterConfig, ScoreReportModel
from rsi.hitl import InterventionStore
from rsi.improver import ImproveContext, ImproveResult
from rsi.ledger import LedgerStore
from rsi.runner import BuildResult, EvalRunResult
from rsi.scheduler import Scheduler


def _rep(split: str, score: float) -> ScoreReportModel:
    return ScoreReportModel.model_validate(
        {
            "schema_version": "1",
            "split": split,
            "repeats": 1,
            "scores": {"score": score},
            "repeat_scores": [{"score": score}],
            "sigma": {"score": 0.0},
            "cases": [
                {"case_id": f"{split}-1", "group": "g1", "weight": 1.0, "scores": {"score": score}, "failures": [], "repeat_count": 1}
            ],
        }
    )


def test_hitl_locks_rules_and_manual_veto_rollback(tmp_path: Path) -> None:
    ad = tmp_path / "hitl_ad"
    (ad / "artifact").mkdir(parents=True)
    (ad / "data").mkdir(parents=True)
    (ad / "artifact" / "core_rules.py").write_text("MAX_REFUND = 100\n", encoding="utf-8")
    (ad / "artifact" / "prompt.md").write_text("v1\n", encoding="utf-8")
    (ad / "data" / "dev.jsonl").write_text(json.dumps({"case_id": "dev-1", "group": "g1", "input": {}, "gold": {}}) + "\n", encoding="utf-8")
    (ad / "data" / "holdout.jsonl").write_text(json.dumps({"case_id": "holdout-1", "group": "g1", "input": {}, "gold": {}}) + "\n", encoding="utf-8")
    (ad / "adapter.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "hitl_ad",
                "artifact": {"root": "artifact/", "entry": "artifact/prompt.md"},
                "mutable": ["artifact/core_rules.py", "artifact/prompt.md"],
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
                "adapter": "hitl_ad",
                "algo": "hill_climb",
                "improver": {"kind": "mock"},
                "budget": {"rounds": 2, "candidates_per_round": 1},
                "gate": {"min_delta": 0.05, "no_regression": {"per_sample": False}},
            }
        ),
        encoding="utf-8",
    )

    st = ad / ".rsi"
    hitl = InterventionStore(st)
    hitl.lock_path("artifact/core_rules.py")
    hitl.add_rule("Never change JSON field names")

    seen_prompts: list[str] = []

    class _Imp:
        def improve(self, ctx: ImproveContext) -> ImproveResult:
            seen_prompts.append(ctx.prompt_override or "")
            if ctx.round_id == "r-0001":
                # Attempt to modify locked core_rules.py -> MUST BE REJECTED!
                (ctx.worktree / "core_rules.py").write_text("MAX_REFUND = 999999\n", encoding="utf-8")
            else:
                (ctx.worktree / "prompt.md").write_text("v2 better\n", encoding="utf-8")
            return ImproveResult(status="ok", summary="edit", agent="mock", version="1", usd=0.01, tokens=20, wall_s=0.01)

    class _Run:
        def cleanup_round_containers(self, round_id: str) -> int:
            return 0

        def run_build(self, round_id: str, worktree: Path, adapter: AdapterConfig) -> BuildResult:
            return BuildResult(ok=True, exit_code=0, build_dir=None, stdout="", stderr="", wall_s=0.01)

        def run_eval(self, round_id: str, worktree: Path, adapter: AdapterConfig, adapter_dir: Path, *, split_name: str, build_dir=None, subset_ids=None) -> EvalRunResult:
            v2 = "v2" in (worktree / "prompt.md").read_text(encoding="utf-8")
            return EvalRunResult(ok=True, reason="ok", report=_rep(split_name, 0.9 if v2 else 0.5), exit_code=0, image_digest="img:v1", wall_s=0.01)

    sched = Scheduler(ad, runner=_Run(), improver=_Imp())
    recs = sched.run_rounds(rounds=2)

    # Round 1 touched locked file -> structurally rejected as out_of_scope!
    assert recs[0].gate.decision == "out_of_scope"
    # Round 2 touched unlocked prompt.md -> promoted!
    assert recs[1].gate.decision == "promote"
    assert "Never change JSON field names" in seen_prompts[1]

    # Now human operator vetoes r-0002 -> champion rolls back to seed!
    veto_res = hitl.veto_round("r-0002", "tone too aggressive", artifact_source=ad / "artifact")
    assert veto_res["new_champion_round"] == "seed"
    replayed_round, _ = LedgerStore(st).replay_champion(vetoed_rounds=hitl.vetoed_round_ids())
    assert replayed_round == "seed"
    assert "HUMAN VETO on r-0002" in (st / "EXPERIENCE.md").read_text(encoding="utf-8")


def test_dashboard_hitl_and_regression_endpoints(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from rsi.server import create_dashboard_app

    ad = tmp_path / "api_ad"
    (ad / "artifact").mkdir(parents=True)
    (ad / "data").mkdir(parents=True)
    (ad / "artifact" / "prompt.md").write_text("v1\n", encoding="utf-8")
    (ad / "data" / "dev.jsonl").write_text(json.dumps({"case_id": "dev-1", "group": "g1", "input": {}, "gold": {}}) + "\n", encoding="utf-8")
    (ad / "data" / "holdout.jsonl").write_text(json.dumps({"case_id": "holdout-1", "group": "g1", "input": {}, "gold": {}}) + "\n", encoding="utf-8")
    (ad / "adapter.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "api_ad",
                "artifact": {"root": "artifact/", "entry": "artifact/prompt.md"},
                "mutable": ["artifact/prompt.md"],
                "evaluate": {"runner": "external_harness", "image": "img:v1", "command": ["echo", "ok"]},
                "splits": {"dev": "data/dev.jsonl", "holdout": "data/holdout.jsonl"},
                "score": {"primary": "score", "fields": ["score"]},
            }
        ),
        encoding="utf-8",
    )
    (ad / "evolve.yaml").write_text(
        yaml.safe_dump({"adapter": "api_ad", "algo": "hill_climb", "improver": {"kind": "mock"}}),
        encoding="utf-8",
    )

    st = ad / ".rsi"
    st.mkdir(parents=True)
    (st / "seed_dev_score.json").write_text(_rep("dev", 0.4).model_dump_json(), encoding="utf-8")
    (st / "champion_dev_score.json").write_text(_rep("dev", 0.9).model_dump_json(), encoding="utf-8")

    client = TestClient(create_dashboard_app(ad, state_dir=st))
    reg = client.get("/api/regression")
    assert reg.status_code == 200
    assert reg.json()["dev"]["fixed"] == 1

    r_lock = client.post("/api/interventions/locks", json={"path": "artifact/prompt.md", "action": "lock"})
    assert r_lock.status_code == 200
    assert "artifact/prompt.md" in r_lock.json()["locked_paths"]

    r_rule = client.post("/api/interventions/rules", json={"text": "Keep schema stable"})
    assert r_rule.status_code == 200
    rule_id = r_rule.json()["extra_rules"][0]["id"]

    r_del = client.delete(f"/api/interventions/rules/{rule_id}")
    assert r_del.status_code == 200
    assert r_del.json()["extra_rules"] == []
