from __future__ import annotations

import json
from pathlib import Path

import yaml

from rsi.contract import AdapterConfig, ScoreReportModel
from rsi.deliver import compare_score_reports, export_deliverable, render_regression_markdown
from rsi.improver import ImproveContext, ImproveResult
from rsi.runner import BuildResult, EvalRunResult
from rsi.scheduler import Scheduler


def _rep(split: str, scores_by_case: dict[str, tuple[str, float]]) -> ScoreReportModel:
    cases = [
        {
            "case_id": cid,
            "group": grp,
            "weight": 1.0,
            "scores": {"score": sc},
            "failures": [] if sc >= 0.8 else [{"field": "out", "kind": "low"}],
            "repeat_count": 1,
        }
        for cid, (grp, sc) in scores_by_case.items()
    ]
    avg = sum(sc for _, sc in scores_by_case.values()) / max(len(scores_by_case), 1)
    return ScoreReportModel.model_validate(
        {
            "schema_version": "1",
            "split": split,
            "repeats": 1,
            "scores": {"score": avg},
            "repeat_scores": [{"score": avg}],
            "sigma": {"score": 0.0},
            "cases": cases,
        }
    )


def test_case_level_regression_report_identifies_fixed_and_regressed_cases() -> None:
    base = _rep("dev", {"c-1": ("g1", 0.2), "c-2": ("g1", 0.95), "c-3": ("g2", 0.9)})
    cand = _rep("dev", {"c-1": ("g1", 0.95), "c-2": ("g1", 0.30), "c-3": ("g2", 0.9)})
    reg = compare_score_reports(base, cand, primary="score")
    assert reg.fixed == 1
    assert reg.regressed == 1
    assert reg.unchanged == 1
    md = render_regression_markdown(reg)
    assert "## Fixed Cases (1)" in md and "`c-1`" in md
    assert "## Regressed Cases (1)" in md and "`c-2`" in md


def test_export_deliverable_generates_artifact_patch_regression_pr_and_manifest(tmp_path: Path) -> None:
    ad = tmp_path / "exp_ad"
    (ad / "artifact").mkdir(parents=True)
    (ad / "data").mkdir(parents=True)
    (ad / "artifact" / "prompt.md").write_text("v1 baseline\n", encoding="utf-8")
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
                "name": "exp_ad",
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
        yaml.safe_dump(
            {
                "adapter": "exp_ad",
                "algo": "hill_climb",
                "improver": {"kind": "mock"},
                "budget": {"rounds": 1, "candidates_per_round": 1},
                "gate": {"min_delta": 0.05, "no_regression": {"per_sample": False}},
            }
        ),
        encoding="utf-8",
    )

    class _Imp:
        def improve(self, ctx: ImproveContext) -> ImproveResult:
            (ctx.worktree / "prompt.md").write_text("v2 improved prompt\n", encoding="utf-8")
            return ImproveResult(status="ok", summary="improved prompt", agent="mock", version="1", usd=0.05, tokens=100, wall_s=0.1)

    class _Run:
        def cleanup_round_containers(self, round_id: str) -> int:
            return 0

        def run_build(self, round_id: str, worktree: Path, adapter: AdapterConfig) -> BuildResult:
            return BuildResult(ok=True, exit_code=0, build_dir=None, stdout="", stderr="", wall_s=0.01)

        def run_eval(self, round_id: str, worktree: Path, adapter: AdapterConfig, adapter_dir: Path, *, split_name: str, build_dir=None, subset_ids=None) -> EvalRunResult:
            v2 = "v2" in (worktree / "prompt.md").read_text(encoding="utf-8")
            if split_name == "dev":
                rep = _rep("dev", {"c-1": ("g1", 0.95 if v2 else 0.30), "c-2": ("g2", 0.90 if v2 else 0.85)})
            else:
                rep = _rep("holdout", {"h-1": ("g1", 0.92 if v2 else 0.50)})
            return EvalRunResult(ok=True, reason="ok", report=rep, exit_code=0, image_digest="img:v1", wall_s=0.01)

    sched = Scheduler(ad, runner=_Run(), improver=_Imp())
    recs = sched.run_rounds(rounds=1)
    assert recs[0].gate.decision == "promote"

    out_dir = tmp_path / "release_bundle"
    res = export_deliverable(ad, out_dir)
    assert res.round_id == "r-0001"
    assert (res.artifact_dir / "prompt.md").read_text(encoding="utf-8").strip() == "v2 improved prompt"
    assert "+v2 improved prompt" in res.patch_path.read_text(encoding="utf-8")
    assert res.regression_report_path is not None and res.regression_report_path.is_file()
    reg_md = res.regression_report_path.read_text(encoding="utf-8")
    assert "## Fixed Cases (1)" in reg_md and "`c-1`" in reg_md
    pr_md = res.pr_description_path.read_text(encoding="utf-8")
    assert "VERIFIED" in pr_md and "r-0001" in pr_md
    manifest = json.loads(res.manifest_path.read_text(encoding="utf-8"))
    assert manifest["holdout_verified"] is True
    assert manifest["regression_summary"]["dev_fixed"] == 1
    assert manifest["regression_summary"]["dev_regressed"] == 0
