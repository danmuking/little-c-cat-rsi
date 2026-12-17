"""ACE playbook memory: incremental merge, grow-and-refine, and scheduler wiring."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from rsi.algo import ExperienceStore
from rsi.contract import AdapterConfig, EvolveConfig, ScoreReportModel
from rsi.improver import ImproveContext, ImproveResult, MockImprover
from rsi.memory import (
    AceMemory,
    AceMemorySpec,
    BulletFeedback,
    DeterministicReflector,
    Playbook,
    RoundEvidence,
    collect_feedback,
    merge_deltas,
    render_generator_context,
)
from rsi.memory.models import Bullet, DeltaOp, Provenance
from rsi.runner import BuildResult, EvalRunResult
from rsi.scheduler import Scheduler


def _prov(round_id: str = "r-0001", decision: str = "promote") -> Provenance:
    return Provenance(
        round_id=round_id,
        gate_stage="holdout",
        decision=decision,
        files=("artifact/patterns.yml",),
        evidence_refs=("runs/r-0001/evidence.json",),
    )


def _bullet(bid: str, content: str, *, helpful: int = 0, harmful: int = 0, section: str = "strategy") -> Bullet:
    return Bullet(
        id=bid,
        section=section,
        content=content,
        helpful=helpful,
        harmful=harmful,
        status="active",
        polarity="success" if section == "strategy" else "failure",
        provenance=_prov(),
        updated_round="r-0001",
    )


def _add_op(op_id: str, content: str, *, section: str = "strategy", polarity: str = "success", round_id: str = "r-0002") -> DeltaOp:
    return DeltaOp(
        op_id=op_id,
        op="add",
        section=section,
        content=content,
        polarity=polarity,
        provenance=_prov(round_id, "promote" if polarity == "success" else "reject"),
    )


def test_merge_is_incremental_and_does_not_rewrite_existing_bullets() -> None:
    original = _bullet("b-0001", "Keep edits scoped to the mutable instruction file.")
    playbook = Playbook(bullets=[original], next_id=2, applied_op_ids=set())
    updated, applied = merge_deltas(
        playbook,
        [_add_op("add-1", "Record holdout misses as overfit warnings before widening a pattern.")],
        dedup_similarity=0.82,
    )

    assert [op.op_id for op in applied] == ["add-1"]
    assert updated.bullets[0].id == "b-0001"
    assert updated.bullets[0].content == original.content
    assert updated.bullets[0].helpful == original.helpful
    assert updated.bullets[1].id == "b-0002"
    assert updated.bullets[1].content.startswith("Record holdout misses")
    assert playbook.bullets[0].content == original.content
    assert len(playbook.bullets) == 1


def test_merge_is_idempotent_for_the_same_delta_ids() -> None:
    playbook = Playbook(bullets=[], next_id=1, applied_op_ids=set())
    op = _add_op("add-same", "Prefer one verifiable edit over a broad rewrite.")
    once, applied_once = merge_deltas(playbook, [op], dedup_similarity=0.82)
    twice, applied_twice = merge_deltas(once, [op], dedup_similarity=0.82)

    assert len(applied_once) == 1
    assert applied_twice == []
    assert [(b.id, b.content) for b in twice.bullets] == [(b.id, b.content) for b in once.bullets]
    assert twice.next_id == once.next_id


def test_similar_add_reinforces_instead_of_duplicating() -> None:
    playbook = Playbook(
        bullets=[_bullet("b-0001", "Dev gate rejected constant-only tuning of the score threshold.", section="failure_mode")],
        next_id=2,
        applied_op_ids=set(),
    )
    op = _add_op(
        "add-dup",
        "Dev gate rejected constant-only tuning of the score threshold in patterns.",
        section="failure_mode",
        polarity="failure",
    )
    updated, _applied = merge_deltas(playbook, [op], dedup_similarity=0.82)
    active = [b for b in updated.bullets if b.status == "active"]
    assert len(active) == 1
    assert active[0].id == "b-0001"
    assert active[0].helpful == 1


def test_feedback_updates_and_prunes_harmful_bullets_under_budget(tmp_path: Path) -> None:
    mem = AceMemory(
        tmp_path,
        AceMemorySpec(enabled=True, max_active_bullets=8, prune_min_utility=0.25, min_feedback_to_prune=2),
    )
    first = mem.ingest(
        RoundEvidence(
            round_id="r-0001",
            decision="reject",
            reason="delta below min_delta because the edit only retuned a constant",
            gate_stage="dev",
            summary="constant tweak rejected on dev",
            files=("artifact/patterns.yml",),
            evidence_refs=("runs/r-0001/evidence.json",),
        )
    )
    target = next(b for b in first.bullets if b.section == "failure_mode")
    assert target.helpful == 0 and target.harmful == 0

    current = first
    for idx in range(2, 5):
        current = mem.ingest(
            RoundEvidence(
                round_id=f"r-{idx:04d}",
                decision="reject",
                reason=f"unrelated parser crash on case group {idx} with a missing field",
                gate_stage="dev",
                summary=f"distinct failure {idx} about missing field {idx}",
            ),
            feedback=[BulletFeedback(bullet_id=target.id, tag="harmful")],
        )

    stored = next(b for b in current.bullets if b.id == target.id)
    assert stored.harmful == 3
    assert stored.status == "pruned"
    assert stored.content == target.content
    assert any(b.status == "active" for b in current.bullets)
    assert (tmp_path / "ace" / "playbook.json").is_file()
    assert (tmp_path / "ace" / "PLAYBOOK.md").is_file()


def test_budget_archives_lowest_utility_without_deleting_history(tmp_path: Path) -> None:
    mem = AceMemory(tmp_path, AceMemorySpec(enabled=True, max_active_bullets=2, prune_min_utility=0.0))
    reasons = [
        "first lesson about planning decomposition order",
        "second lesson about tool verification commands",
        "third lesson about error recovery guardrails",
    ]
    last = None
    for idx, reason in enumerate(reasons, start=1):
        last = mem.ingest(
            RoundEvidence(
                round_id=f"r-{idx:04d}",
                decision="promote",
                reason=reason,
                gate_stage="holdout",
                summary=reason,
                delta=0.05 * idx,
                files=(f"artifact/file_{idx}.md",),
            )
        )
    assert last is not None
    assert len(last.bullets) >= 3
    active = [b for b in last.bullets if b.status == "active"]
    assert len(active) == 2
    archived = [b for b in last.bullets if b.status != "active"]
    assert archived
    assert all(b.content for b in archived)
    assert "b-0001" in {b.id for b in archived}


def test_reflector_separates_success_and_failure_lessons() -> None:
    reflector = DeterministicReflector()
    empty = Playbook(bullets=[], next_id=1, applied_op_ids=set())
    success, failure = reflector.reflect_split(
        RoundEvidence(
            round_id="r-0004",
            decision="promote",
            reason="strict_improvement",
            gate_stage="holdout",
            summary="added a general auth pattern",
            delta=0.25,
            files=("artifact/patterns.yml",),
            evidence_refs=("runs/r-0004/evidence.json",),
        ),
        empty,
    )
    assert success
    assert failure == []
    assert {item.section for item in success} >= {"strategy", "domain_insight"}
    assert all(item.polarity == "success" for item in success)

    success2, failure2 = reflector.reflect_split(
        RoundEvidence(
            round_id="r-0005",
            decision="overfit",
            reason="holdout 0.40 failed '>= champion - 0.003' (champion=0.60)",
            gate_stage="holdout",
            summary="dev-only pattern",
            delta=0.30,
            dev_score=0.90,
            holdout_score=0.40,
        ),
        empty,
    )
    assert success2 == []
    assert len(failure2) == 1
    assert failure2[0].section == "overfit_warning"
    assert failure2[0].polarity == "failure"
    assert "holdout" in failure2[0].content.lower() or "overfit" in failure2[0].content.lower() or "dev" in failure2[0].content.lower()


def test_deterministic_fallback_when_llm_reflector_is_missing_or_raises(tmp_path: Path) -> None:
    class _Boom:
        def reflect(self, evidence: RoundEvidence, playbook: Playbook) -> list:
            raise RuntimeError("reflector endpoint unavailable")

    evidence = RoundEvidence(
        round_id="r-0008",
        decision="build_failed",
        reason="build exit_code=1",
        gate_stage="build",
        summary="syntax error in parser",
        files=("artifact/parser.py",),
    )
    for reflector in (None, _Boom()):
        mem = AceMemory(
            tmp_path / reflector.__class__.__name__,
            AceMemorySpec(enabled=True, reflector="llm"),
            reflector=reflector,
        )
        playbook = mem.ingest(evidence)
        assert any(b.section == "failure_mode" and b.polarity == "failure" for b in playbook.bullets)


def test_store_roundtrip_is_atomic_and_delta_log_is_idempotent(tmp_path: Path) -> None:
    mem = AceMemory(tmp_path, AceMemorySpec(enabled=True))
    evidence = RoundEvidence(
        round_id="r-0001",
        decision="eval_invalid",
        reason="score.json missing cases",
        gate_stage="evaluate",
        summary="eval harness crashed",
    )
    mem.ingest(evidence)
    mem.ingest(evidence)
    delta_log = (tmp_path / "ace" / "deltas.jsonl").read_text(encoding="utf-8").splitlines()
    op_ids = [json.loads(line)["op_id"] for line in delta_log]
    assert op_ids
    assert len(op_ids) == len(set(op_ids))
    raw = json.loads((tmp_path / "ace" / "playbook.json").read_text(encoding="utf-8"))
    assert raw["version"] == 1
    assert raw["bullets"][0]["status"] == "active"
    assert not list(tmp_path.joinpath("ace").glob("*.tmp"))
    rendered = (tmp_path / "ace" / "PLAYBOOK.md").read_text(encoding="utf-8")
    assert "Failure lessons" in rendered
    assert "Success lessons" in rendered


def test_generator_context_includes_active_ids_and_omits_archived(tmp_path: Path) -> None:
    mem = AceMemory(tmp_path, AceMemorySpec(enabled=True, max_active_bullets=1, max_context_chars=500))
    mem.ingest(
        RoundEvidence(
            round_id="r-0001",
            decision="promote",
            reason="keep the focused planning edit",
            gate_stage="holdout",
            summary="focused planning edit",
            delta=0.1,
            files=("artifact/SYSTEM.md",),
        )
    )
    mem.ingest(
        RoundEvidence(
            round_id="r-0002",
            decision="promote",
            reason="keep the focused verification edit",
            gate_stage="holdout",
            summary="focused verification edit",
            delta=0.2,
            files=("artifact/TOOLS.md",),
        )
    )
    view = mem.generator_context()
    assert "b-" in view.text
    assert "helpful:" in view.text or "helpful=" in view.text
    playbook = mem.store.load()
    archived_ids = [b.id for b in playbook.bullets if b.status != "active"]
    assert archived_ids
    for bid in archived_ids:
        assert bid not in view.text
    assert len(view.text) <= 500


def test_disabled_memory_does_not_write_playbook(tmp_path: Path) -> None:
    mem = AceMemory(tmp_path, AceMemorySpec(enabled=False))
    result = mem.ingest(
        RoundEvidence(round_id="r-0001", decision="promote", reason="strict_improvement", gate_stage="holdout")
    )
    assert result.bullets == []
    assert not (tmp_path / "ace" / "playbook.json").exists()
    assert mem.generator_context().text == ""


def test_collect_feedback_from_result_fields_and_summary() -> None:
    result = ImproveResult(
        status="ok",
        agent="mock",
        version="0.1.0",
        summary="used the planning bullet helpful:b-0002 and harmful:b-0003",
        wall_s=0.01,
        bullet_feedback=(("b-0001", "helpful"),),
        raw_output={"bullet_feedback": [{"id": "b-0004", "tag": "harmful"}]},
    )
    tags = {(item.bullet_id, item.tag) for item in collect_feedback(result)}
    assert tags == {("b-0001", "helpful"), ("b-0002", "helpful"), ("b-0003", "harmful"), ("b-0004", "harmful")}


def test_render_generator_context_respects_char_budget() -> None:
    bullets = [
        _bullet(f"b-{idx:04d}", f"lesson {idx} " + ("token " * 30), helpful=idx)
        for idx in range(1, 6)
    ]
    text = render_generator_context(Playbook(bullets=bullets, next_id=6, applied_op_ids=set()), max_chars=280, max_bullets=5)
    assert len(text) <= 280
    assert "b-0005" in text


def test_experience_store_api_remains_append_only(tmp_path: Path) -> None:
    store = ExperienceStore(tmp_path / "EXPERIENCE.md", max_chars=12000)
    store.append_lesson(round_id="r-0001", decision="promote", delta=0.1, summary="legacy lesson")
    text = store.read()
    assert "r-0001" in text and "promote" in text


def _ace_adapter(tmp_path: Path, *, enabled: bool, algo: str = "hill_climb", candidates: int = 1, script: list | None = None) -> Path:
    ad = tmp_path / "ad"
    (ad / "artifact").mkdir(parents=True)
    (ad / "data").mkdir(parents=True)
    (ad / "artifact" / "SYSTEM.md").write_text("base: 0.40\n", encoding="utf-8")
    if algo == "hill_climb":
        (ad / "artifact" / "patterns.yml").write_text("score_dev: 0.60\nscore_holdout: 0.60\n", encoding="utf-8")
    (ad / "data" / "dev.jsonl").write_text(json.dumps({"case_id": "c-1", "group": "g", "input": {}, "gold": {}}) + "\n", encoding="utf-8")
    (ad / "data" / "holdout.jsonl").write_text(json.dumps({"case_id": "h-1", "group": "g", "input": {}, "gold": {}}) + "\n", encoding="utf-8")
    mutable = ["artifact/patterns.yml"] if algo == "hill_climb" else ["artifact/SYSTEM.md"]
    entry = "artifact/patterns.yml" if algo == "hill_climb" else "artifact/SYSTEM.md"
    (ad / "adapter.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "ace_ad",
                "artifact": {"root": "artifact/", "entry": entry},
                "mutable": mutable,
                "evaluate": {"runner": "external_harness", "image": "toy:2026.12.13", "command": ["echo", "stub"]},
                "splits": {"dev": "data/dev.jsonl", "holdout": "data/holdout.jsonl"},
                "score": {"primary": "pass_rate", "fields": ["pass_rate"]},
                "noise": {"repeats": 1, "sigma": 0.0},
            }
        ),
        encoding="utf-8",
    )
    evolve: dict = {
        "adapter": "ace_ad",
        "algo": algo,
        "improver": {"kind": "mock", "extra": {"script": script or []}},
        "budget": {"rounds": 3, "candidates_per_round": candidates, "max_cost_usd": 10.0},
        "gate": {
            "require_strict_improvement": True,
            "min_delta": 0.05,
            "no_regression": {"per_sample": False, "tolerance": 0.02},
            "holdout": {"every": 1, "accept_if": ">= champion - 0.01"},
        },
        "memory": {"ace": {"enabled": enabled, "max_active_bullets": 16, "max_context_chars": 2000}},
    }
    if algo == "harness2":
        evolve["harness2"] = {"probe_concurrency": 1, "compose": False, "experience_max_chars": 2000}
    (ad / "evolve.yaml").write_text(yaml.safe_dump(evolve), encoding="utf-8")
    return ad


class _PatternRunner:
    def __init__(self, state_dir: Path, *, build_ok: bool = True, eval_ok: bool = True) -> None:
        self.state_dir = state_dir
        self.build_ok = build_ok
        self.eval_ok = eval_ok
        self.calls: list[tuple[str, str]] = []

    def run_build(self, round_id: str, worktree: Path, adapter: AdapterConfig) -> BuildResult:
        return BuildResult(
            ok=self.build_ok,
            exit_code=0 if self.build_ok else 1,
            build_dir=self.state_dir / "build",
            stdout="",
            stderr="" if self.build_ok else "compile error",
            wall_s=0.01,
        )

    def run_eval(self, round_id, worktree, adapter, adapter_dir, *, split_name, build_dir=None, subset_ids=None) -> EvalRunResult:
        self.calls.append((round_id, split_name))
        if not self.eval_ok:
            return EvalRunResult(ok=False, reason="score.json missing", report=None, exit_code=1, image_digest="sha", wall_s=0.01)
        system = worktree / "SYSTEM.md"
        patterns = worktree / "patterns.yml"
        val = 0.40
        if patterns.is_file() and "score_" in patterns.read_text(encoding="utf-8"):
            cfg = yaml.safe_load(patterns.read_text(encoding="utf-8"))
            val = float(cfg[f"score_{split_name}"])
        elif system.is_file():
            for line in system.read_text(encoding="utf-8").splitlines():
                if ":" in line:
                    key, raw = line.split(":", 1)
                    if key.strip() in ("base", "score", f"score_{split_name}"):
                        val = float(raw.strip())
        cid = "c-1" if split_name == "dev" else "h-1"
        report = ScoreReportModel.model_validate(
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
                        "group": "g",
                        "weight": 1.0,
                        "scores": {"pass_rate": val},
                        "failures": [] if val >= 0.99 else [{"field": "test", "kind": "failed"}],
                        "repeat_count": 1,
                    }
                ],
            }
        )
        return EvalRunResult(ok=True, reason="ok", report=report, exit_code=0, image_digest="sha", wall_s=0.01, probe_traces={"cases": []})

    def cleanup_round_containers(self, round_id: str) -> int:
        return 0


class _RecordingImprover:
    name = "mock"
    version = "0.1.0"

    def __init__(self) -> None:
        self.contexts: list[ImproveContext] = []

    def improve(self, ctx: ImproveContext) -> ImproveResult:
        self.contexts.append(ctx)
        n = len(self.contexts)
        if n == 1:
            (ctx.worktree / "patterns.yml").write_text("score_dev: 0.80\nscore_holdout: 0.80\n", encoding="utf-8")
            return ImproveResult(status="ok", agent="mock", version="0.1", summary="promoted a general pattern", wall_s=0.01, bullet_feedback=())
        if n == 2:
            (ctx.worktree / "patterns.yml").write_text("score_dev: 0.81\nscore_holdout: 0.81\n", encoding="utf-8")
            return ImproveResult(
                status="ok",
                agent="mock",
                version="0.1",
                summary="small tweak helpful:b-0001",
                wall_s=0.01,
                bullet_feedback=(("b-0001", "helpful"),),
            )
        (ctx.worktree / "patterns.yml").write_text("score_dev: 0.99\nscore_holdout: 0.40\n", encoding="utf-8")
        return ImproveResult(status="ok", agent="mock", version="0.1", summary="dev-only overfit pattern", wall_s=0.01)


def test_evolve_config_defaults_keep_ace_disabled() -> None:
    cfg = EvolveConfig.model_validate({"adapter": "toy"})
    assert cfg.memory.ace.enabled is False
    assert cfg.memory.ace.reflector == "deterministic"
    assert cfg.memory.ace.max_active_bullets == 48
    enabled = EvolveConfig.model_validate(
        {"adapter": "toy", "algo": "harness2", "budget": {"candidates_per_round": 2}, "memory": {"ace": {"enabled": True}}}
    )
    assert enabled.memory.ace.enabled is True
    with pytest.raises(Exception):
        EvolveConfig.model_validate({"adapter": "toy", "memory": {"ace": {"unknown": True}}})


def test_scheduler_records_promote_dev_failure_and_overfit_and_injects_bullets(tmp_path: Path) -> None:
    ad = _ace_adapter(tmp_path, enabled=True)
    runner = _PatternRunner(ad / ".rsi")
    improver = _RecordingImprover()
    sched = Scheduler(ad, runner=runner, improver=improver)
    sched.run_baseline()
    records = sched.run_rounds(rounds=3)
    assert [r.gate.decision for r in records] == ["promote", "reject", "overfit"]

    playbook = json.loads((ad / ".rsi" / "ace" / "playbook.json").read_text(encoding="utf-8"))
    sections = {b["section"] for b in playbook["bullets"]}
    decisions = {b["provenance"]["decision"] for b in playbook["bullets"]}
    assert "strategy" in sections
    assert "failure_mode" in sections
    assert "overfit_warning" in sections
    assert {"promote", "reject", "overfit"} <= decisions
    promoted = next(b for b in playbook["bullets"] if b["id"] == "b-0001")
    assert promoted["helpful"] >= 2
    assert improver.contexts[1].playbook_text
    assert "b-0001" in improver.contexts[1].playbook_text
    assert improver.contexts[0].playbook_text in (None, "")


class _BaselineThenFailBuild(_PatternRunner):
    def run_build(self, round_id: str, worktree: Path, adapter: AdapterConfig) -> BuildResult:
        if round_id == "seed":
            return super().run_build(round_id, worktree, adapter)
        self.build_ok = False
        return super().run_build(round_id, worktree, adapter)


class _BaselineThenFailEval(_PatternRunner):
    def __init__(self, state_dir: Path) -> None:
        super().__init__(state_dir, eval_ok=True)
        self._baseline_done = False

    def run_eval(self, round_id, worktree, adapter, adapter_dir, *, split_name, build_dir=None, subset_ids=None) -> EvalRunResult:
        if round_id == "seed":
            return super().run_eval(round_id, worktree, adapter, adapter_dir, split_name=split_name, build_dir=build_dir)
        self.eval_ok = False
        return super().run_eval(round_id, worktree, adapter, adapter_dir, split_name=split_name, build_dir=build_dir)


def test_scheduler_records_build_eval_and_scope_failures(tmp_path: Path) -> None:
    script = [{"action": "write", "path": "patterns.yml", "content": "score_dev: 0.90\nscore_holdout: 0.90\n", "summary": "broke the build"}]
    ad = _ace_adapter(tmp_path / "build", enabled=True, script=script)
    sched = Scheduler(ad, runner=_BaselineThenFailBuild(ad / ".rsi"), improver=MockImprover(script=script))
    sched.run_baseline()
    rec = sched.run_rounds(rounds=1)[0]
    assert rec.gate.decision == "build_failed"
    bullets = json.loads((ad / ".rsi" / "ace" / "playbook.json").read_text(encoding="utf-8"))["bullets"]
    assert any(b["provenance"]["decision"] == "build_failed" and b["polarity"] == "failure" for b in bullets)


def test_scheduler_records_eval_invalid_and_out_of_scope(tmp_path: Path) -> None:
    script_eval = [{"action": "write", "path": "patterns.yml", "content": "score_dev: 0.90\nscore_holdout: 0.90\n", "summary": "eval crashed"}]
    ad_eval = _ace_adapter(tmp_path / "eval", enabled=True, script=script_eval)
    sched_eval = Scheduler(
        ad_eval,
        runner=_BaselineThenFailEval(ad_eval / ".rsi"),
        improver=MockImprover(script=script_eval),
    )
    sched_eval.run_baseline()
    rec_eval = sched_eval.run_rounds(rounds=1)[0]
    assert rec_eval.gate.decision == "eval_invalid"
    eval_bullets = json.loads((ad_eval / ".rsi" / "ace" / "playbook.json").read_text(encoding="utf-8"))["bullets"]
    assert any(b["provenance"]["decision"] == "eval_invalid" for b in eval_bullets)

    script_scope = [{"action": "out_of_scope", "path": "secret.txt", "content": "nope\n", "summary": "wrote outside mutable paths"}]
    ad_scope = _ace_adapter(tmp_path / "scope", enabled=True, script=script_scope)
    sched_scope = Scheduler(ad_scope, runner=_PatternRunner(ad_scope / ".rsi"), improver=MockImprover(script=script_scope))
    sched_scope.run_baseline()
    rec_scope = sched_scope.run_rounds(rounds=1)[0]
    assert rec_scope.gate.decision == "out_of_scope"
    scope_bullets = json.loads((ad_scope / ".rsi" / "ace" / "playbook.json").read_text(encoding="utf-8"))["bullets"]
    assert any(b["provenance"]["decision"] == "out_of_scope" and b["polarity"] == "failure" for b in scope_bullets)


class _HarnessImprover:
    name = "mock"
    version = "0.1.0"

    def __init__(self, *, fail_cand1: bool = False) -> None:
        self.fail_cand1 = fail_cand1
        self.prompts: list[str] = []

    def improve(self, ctx: ImproveContext) -> ImproveResult:
        self.prompts.append(ctx.prompt_override or "")
        if ctx.candidate_label == "cand-1" and self.fail_cand1:
            return ImproveResult(status="no_change", agent="mock", version="0.1", summary="probe produced nothing", wall_s=0.01)
        (ctx.worktree / "SYSTEM.md").write_text("score: 0.80\n", encoding="utf-8")
        return ImproveResult(status="ok", agent="mock", version="0.1", summary="probe improved verification", wall_s=0.01)


def test_harness2_ace_records_failed_probe_and_keeps_legacy_experience_when_disabled(tmp_path: Path) -> None:
    enabled = _ace_adapter(tmp_path / "on", enabled=True, algo="harness2", candidates=2)
    runner = _PatternRunner(enabled / ".rsi")
    improver = _HarnessImprover(fail_cand1=True)
    sched = Scheduler(enabled, runner=runner, improver=improver)
    sched.run_baseline()
    rec = sched.run_rounds(rounds=1)[0]
    assert rec.gate.decision == "promote"
    bullets = json.loads((enabled / ".rsi" / "ace" / "playbook.json").read_text(encoding="utf-8"))["bullets"]
    assert any(b["provenance"]["decision"] == "no_change" and b["provenance"].get("candidate_label") == "cand-1" for b in bullets)
    assert any(b["provenance"]["decision"] == "promote" for b in bullets)
    legacy = (enabled / ".rsi" / "EXPERIENCE.md").read_text(encoding="utf-8")
    assert "r-0001" in legacy and "promote" in legacy

    disabled = _ace_adapter(tmp_path / "off", enabled=False, algo="harness2", candidates=2)
    runner_off = _PatternRunner(disabled / ".rsi")
    sched_off = Scheduler(disabled, runner=runner_off, improver=_HarnessImprover())
    sched_off.run_baseline()
    rec_off = sched_off.run_rounds(rounds=1)[0]
    assert rec_off.gate.decision == "promote"
    assert (disabled / ".rsi" / "EXPERIENCE.md").is_file()
    assert not (disabled / ".rsi" / "ace" / "playbook.json").exists()


def test_second_harness_round_injects_playbook_into_prompt(tmp_path: Path) -> None:
    ad = _ace_adapter(tmp_path, enabled=True, algo="harness2", candidates=1)
    improver = _HarnessImprover()
    sched = Scheduler(ad, runner=_PatternRunner(ad / ".rsi"), improver=improver)
    sched.run_baseline()
    sched.run_rounds(rounds=2)
    assert improver.prompts[0]
    assert "b-" not in improver.prompts[0]
    assert "b-0001" in improver.prompts[1]
