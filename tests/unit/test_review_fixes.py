from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from pydantic import ValidationError
from typer.testing import CliRunner

from rsi.cli import app
from rsi.contract import (
    AdapterConfig,
    CostInfo,
    DiffSummary,
    EvolveConfig,
    GateDecision,
    LedgerRecord,
    ScoreReportModel,
    validate_score_report,
)
from rsi.gate import evaluate_dev_gate
from rsi.ledger import LedgerStore
from rsi.runner import DockerRunner
from rsi.versions import ArtifactRepo
from rsi_eval.caseset import JsonlCaseSet


def _adapter_cfg() -> AdapterConfig:
    return AdapterConfig.model_validate(
        {
            "name": "toy",
            "artifact": {"root": "./artifact/", "entry": "artifact/parser.py"},
            "mutable": ["./artifact/.env", "artifact/patterns.yml"],
            "evaluate": {
                "image": "toy:2026.12.13",
                "command": ["python3", "/eval/main.py", "--split", "{split}", "--manifest", "{manifest}", "--out", "{out}"],
            },
            "splits": {"dev": "data/dev.jsonl", "holdout": "data/holdout.jsonl"},
            "manifest": None,
            "score": {"primary": "field_f1", "fields": ["field_f1"]},
            "noise": {"repeats": 2, "sigma": 0.0},
        }
    )


def test_c1_rejects_infinite_weight_forged_aggregate() -> None:
    ad = _adapter_cfg()
    raw = {
        "schema_version": "1",
        "split": "dev",
        "repeats": 2,
        "scores": {"field_f1": 1.0},
        "repeat_scores": [{"field_f1": 1.0}, {"field_f1": 1.0}],
        "sigma": {"field_f1": 0.0},
        "cases": [
            {
                "case_id": "c-1",
                "group": "g",
                "weight": float("inf"),
                "scores": {"field_f1": 0.0},
                "failures": [],
                "repeat_count": 2,
            }
        ],
    }
    with pytest.raises((ValueError, ValidationError)):
        validate_score_report(raw, ad, expected_split="dev", expected_repeats=2)


def test_i4_rejects_empty_repeat_scores_and_bool_values() -> None:
    ad = _adapter_cfg()
    raw_empty_rep = {
        "schema_version": "1",
        "split": "dev",
        "repeats": 2,
        "scores": {"field_f1": 0.8},
        "repeat_scores": [{}, {}],
        "sigma": {"field_f1": 0.0},
        "cases": [
            {"case_id": "c-1", "group": "g", "weight": 1.0, "scores": {"field_f1": 0.8}, "failures": [], "repeat_count": 2}
        ],
    }
    with pytest.raises(ValueError, match="repeat_scores"):
        validate_score_report(raw_empty_rep, ad, expected_split="dev", expected_repeats=2)

    raw_mismatch_rep = dict(raw_empty_rep)
    raw_mismatch_rep["repeat_scores"] = [{"field_f1": 0.1}, {"field_f1": 0.1}]
    with pytest.raises(ValueError, match="repeat_scores"):
        validate_score_report(raw_mismatch_rep, ad, expected_split="dev", expected_repeats=2)


def test_c2_rejects_agent_git_commit_and_gitignored_symlink(tmp_path: Path) -> None:
    src = tmp_path / "artifact"
    src.mkdir()
    (src / "patterns.yml").write_text("v0\n", encoding="utf-8")
    (src / "locked.py").write_text("LOCKED = True\n", encoding="utf-8")
    (src / ".gitignore").write_text("ignored_*\n", encoding="utf-8")

    repo = ArtifactRepo(state_dir=tmp_path / ".rsi", artifact_source=src)
    seed_sha = repo.ensure_initialized()

    # (a) Agent commits a locked file inside worktree
    wt1 = repo.create_worktree("r-0001", seed_sha)
    (wt1 / "locked.py").write_text("HACKED = True\n", encoding="utf-8")
    repo.commit_candidate(wt1, "sneaky agent commit")
    (wt1 / "patterns.yml").write_text("v1\n", encoding="utf-8")
    check1 = repo.validate_mutable_diff(wt1, "artifact/", ["artifact/patterns.yml"], parent_ref=seed_sha)
    assert check1.ok is False
    assert any("commit" in v.lower() for v in check1.violations)

    # (b) Agent drops a .gitignored symlink escaping worktree
    wt2 = repo.create_worktree("r-0002", seed_sha)
    secret = tmp_path / "secret.txt"
    secret.write_text("secret", encoding="utf-8")
    os.symlink(secret, wt2 / "ignored_leak")
    (wt2 / "patterns.yml").write_text("v2\n", encoding="utf-8")
    check2 = repo.validate_mutable_diff(wt2, "artifact/", ["artifact/patterns.yml"], parent_ref=seed_sha)
    assert check2.ok is False
    assert any("symlink" in v.lower() or "ignored" in v.lower() for v in check2.violations)


def test_i1_dot_slash_artifact_root_and_dotfile_mutable(tmp_path: Path) -> None:
    src = tmp_path / "artifact"
    src.mkdir()
    (src / ".env").write_text("A=1\n", encoding="utf-8")
    (src / "patterns.yml").write_text("v0\n", encoding="utf-8")
    repo = ArtifactRepo(state_dir=tmp_path / ".rsi", artifact_source=src)
    seed_sha = repo.ensure_initialized()

    wt = repo.create_worktree("r-0001", seed_sha)
    (wt / ".env").write_text("A=2\n", encoding="utf-8")
    (wt / "patterns.yml").write_text("v1\n", encoding="utf-8")
    check = repo.validate_mutable_diff(wt, "./artifact/", ["./artifact/.env", "artifact/patterns.yml"], parent_ref=seed_sha)
    assert check.ok is True, check.violations


def test_c3_record_round_leaves_checkpoint_recorded_until_marked_done(tmp_path: Path) -> None:
    store = LedgerStore(tmp_path / ".rsi")
    rec = LedgerRecord(
        round="r-0001",
        candidate="c-aaa",
        parent="seed",
        algo="hill_climb",
        diff=DiffSummary(sha="aaa1111"),
        gate=GateDecision(decision="promote", reason="ok"),
        cost=CostInfo(),
        eval_image="toy:2026.12.13",
        trace="t",
    )
    store.record_round(rec)
    cp = store.get_incomplete_round()
    assert cp is not None
    assert cp.status == "recorded"
    store.mark_checkpoint_done("r-0001")
    assert store.get_incomplete_round() is None


def test_i5_reconcile_handles_truncated_utf8_and_cli_status_recovers(tmp_path: Path) -> None:
    ad = tmp_path / "ad"
    ad.mkdir()
    store = LedgerStore(ad / ".rsi")
    rec = LedgerRecord(
        round="r-0001",
        candidate="c-aaa",
        parent="seed",
        algo="hill_climb",
        diff=DiffSummary(sha="aaa1111"),
        gate=GateDecision(decision="promote", reason="ok"),
        cost=CostInfo(),
        eval_image="toy:2026.12.13",
        trace="t",
    )
    store.record_round(rec)
    # Append invalid truncated UTF-8 bytes at EOF
    with (ad / ".rsi" / "ledger.jsonl").open("ab") as fh:
        fh.write(b'{"round":"r-0002","bad":"\xe4\xb8')

    cli = CliRunner()
    res = cli.invoke(app, ["status", "--adapter", str(ad)])
    assert res.exit_code == 0, res.stdout
    assert "r-0001" in res.stdout


def test_i3_evolve_validates_accept_if_at_load_time() -> None:
    with pytest.raises(ValidationError):
        EvolveConfig.model_validate(
            {
                "adapter": "toy",
                "gate": {"holdout": {"every": 1, "accept_if": "__import__('os').system('id')"}},
            }
        )


def test_i8_strict_improvement_rejects_zero_delta_when_sigma_is_zero() -> None:
    ad = _adapter_cfg()
    ev = EvolveConfig.model_validate({"adapter": "toy", "gate": {"require_strict_improvement": True}})
    rep = ScoreReportModel.model_validate(
        {
            "schema_version": "1",
            "split": "dev",
            "repeats": 2,
            "scores": {"field_f1": 0.5},
            "repeat_scores": [{"field_f1": 0.5}, {"field_f1": 0.5}],
            "sigma": {"field_f1": 0.0},
            "cases": [
                {"case_id": "c-1", "group": "g", "weight": 1.0, "scores": {"field_f1": 0.5}, "failures": [], "repeat_count": 2}
            ],
        }
    )
    dec = evaluate_dev_gate(rep, rep, ad, ev)
    assert dec.decision == "reject"


def test_i7_empty_manifest_handled_cleanly(tmp_path: Path) -> None:
    data = tmp_path / "dev.jsonl"
    data.write_text(json.dumps({"case_id": "c-1", "group": "g", "input": {}, "gold": {}}) + "\n", encoding="utf-8")
    cs = JsonlCaseSet(data, manifest_path="")
    assert len(cs) == 1


def test_i2_eval_out_dir_is_0700_and_dac_override_passed(tmp_path: Path) -> None:
    ad_dir = tmp_path / "ad"
    (ad_dir / "data").mkdir(parents=True)
    (ad_dir / "data" / "dev.jsonl").write_text(
        json.dumps({"case_id": "c-1", "group": "g", "input": {}, "gold": {}}) + "\n", encoding="utf-8"
    )
    wt = tmp_path / "wt"
    wt.mkdir()
    runner = DockerRunner(state_dir=tmp_path / ".rsi")
    ad = _adapter_cfg()

    seen_out_mode: int | None = None
    seen_cmd: list[str] = []

    def fake_run(cmd, **kwargs):
        nonlocal seen_out_mode, seen_cmd
        cl = list(cmd)
        if cl[:3] == ["docker", "image", "inspect"]:
            return type("P", (), {"returncode": 0, "stdout": "sha256:x", "stderr": ""})()
        seen_cmd = cl
        for i, tok in enumerate(cl):
            if tok == "-v" and cl[i + 1].endswith(":/out:rw"):
                out_dir = Path(cl[i + 1].split(":")[0])
                seen_out_mode = stat.S_IMODE(out_dir.stat().st_mode)
        return type("P", (), {"returncode": 1, "stdout": "", "stderr": ""})()

    with patch("rsi.runner.docker.subprocess.run", side_effect=fake_run):
        runner.run_eval("r-0001", wt, ad, ad_dir, split_name="dev")

    assert seen_out_mode == 0o700
    assert "DAC_OVERRIDE" in seen_cmd
    assert "--manifest" not in seen_cmd  # I7: omitted when adapter.manifest is None


def test_i6_cli_promote_syncs_ledger_replay_champion(tmp_path: Path) -> None:
    ad_dir = tmp_path / "ad"
    (ad_dir / "artifact").mkdir(parents=True)
    (ad_dir / "artifact" / "parser.py").write_text("v0\n", encoding="utf-8")
    (ad_dir / "adapter.yaml").write_text(yaml.safe_dump(_adapter_cfg().model_dump()), encoding="utf-8")

    state_dir = ad_dir / ".rsi"
    repo = ArtifactRepo(state_dir, ad_dir / "artifact")
    seed_sha = repo.ensure_initialized()
    wt = repo.create_worktree("r-0001", seed_sha)
    (wt / "parser.py").write_text("v1\n", encoding="utf-8")
    sha1 = repo.commit_candidate(wt, "r1")
    repo.remove_worktree("r-0001")

    store = LedgerStore(state_dir)
    store.record_round(
        LedgerRecord(
            round="r-0001",
            candidate=f"c-{sha1[:7]}",
            parent="seed",
            algo="hill_climb",
            diff=DiffSummary(sha=sha1),
            gate=GateDecision(decision="reject", reason="manual candidate"),
            cost=CostInfo(),
            eval_image="toy:2026.12.13",
            trace="t",
        )
    )
    store.mark_checkpoint_done("r-0001")

    cli = CliRunner()
    res = cli.invoke(app, ["promote", "--adapter", str(ad_dir), "--round", "r-0001"])
    assert res.exit_code == 0, res.stdout
    assert repo.get_champion_sha() == sha1
    assert store.replay_champion()[1] == sha1


def test_i9_spawn_unprivileged_does_not_use_preexec_fn() -> None:
    import inspect
    from rsi_eval import sandbox

    src = inspect.getsource(sandbox.spawn_unprivileged)
    assert "preexec_fn" not in src
    assert "extra_groups" in src
