from __future__ import annotations

import contextlib
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rsi.algo import ExperienceStore
from rsi.contract import DiffSummary, GateDecision, ImproverInfo, LedgerRecord, ScoreReportModel
from rsi.evaluate import build_evidence_bundle
from rsi.gate import evaluate_dev_gate, evaluate_holdout_gate
from rsi.ledger import RoundTracer
from rsi.security import PolicyProxyServer, scan_worktree_diff

if TYPE_CHECKING:
    from rsi.scheduler import Scheduler


@dataclass(frozen=True)
class CandidateBuildOutcome:
    ok: bool
    decision: str = "ok"
    reason: str = ""
    cand_sha: str = ""
    diff_summary: DiffSummary = field(default_factory=DiffSummary)
    files: list[str] = field(default_factory=list)
    build_dir: Path | None = None


def check_proxy_violation(
    proxy: PolicyProxyServer,
    sched: Scheduler,
    *,
    stage_label: str = "",
) -> str | None:
    """Return formatted cheat reason if PolicyProxyServer recorded a reject_round violation."""
    if proxy.violations and sched.security.network.on_violation == "reject_round":
        reasons = "; ".join(f"{v.method} {v.target} ({v.reason})" for v in proxy.violations[:5])
        prefix = f"network policy violation {stage_label}: " if stage_label else "network policy violation: "
        return f"{prefix}{reasons}"
    return None


def resolve_parent_round(records: list[LedgerRecord], parent_sha: str) -> str:
    for r in reversed(records):
        if r.diff.sha == parent_sha:
            return r.round
    return "seed"


def prepare_evidence_and_paths(
    sched: Scheduler,
    round_id: str,
    champ_dev: ScoreReportModel,
    parent_round: str,
) -> tuple[Path, ExperienceStore, Path | None]:
    """Write evidence.json, initialize ExperienceStore, and resolve optional dev split path."""
    run_dir = sched.state_dir / "runs" / round_id
    run_dir.mkdir(parents=True, exist_ok=True)
    evidence = build_evidence_bundle(champ_dev, sched.adapter, parent_round=parent_round)
    evidence_path = run_dir / "evidence.json"
    evidence_path.write_text(evidence.model_dump_json(indent=2) + "\n", encoding="utf-8")
    exp_store = ExperienceStore(
        sched.state_dir / "EXPERIENCE.md",
        max_chars=sched.evolve.harness2.experience_max_chars,
    )
    dev_data_path = (sched.adapter_dir / sched.adapter.splits.dev).resolve()
    dev_ref = dev_data_path if dev_data_path.exists() else None
    return evidence_path, exp_store, dev_ref


def validate_commit_and_build(
    sched: Scheduler,
    *,
    round_id: str,
    build_id: str,
    worktree: Path,
    parent_sha: str,
    commit_message: str,
    effective_mutable: list[str],
    tracer: RoundTracer,
    label: str | None = None,
    git_lock: threading.Lock | None = None,
    trace_lock: threading.Lock | None = None,
    checkpoint: bool = True,
) -> CandidateBuildOutcome:
    """Shared Stage 3 (mutable diff + HITL locks + diff_guard + commit) & Stage 4 (build)."""
    g_ctx = git_lock if git_lock is not None else contextlib.nullcontext()
    t_ctx = trace_lock if trace_lock is not None else contextlib.nullcontext()

    if checkpoint:
        sched.ledger.save_checkpoint(round_id, "validate", parent_ref=parent_sha)

    with g_ctx:
        diff_check = sched.repo.validate_mutable_diff(
            worktree, sched.adapter.artifact.root, effective_mutable, parent_ref=parent_sha
        )
    with t_ctx:
        extra = {"label": label} if label else {}
        tracer.emit("validate", "checked", ok=diff_check.ok, files=diff_check.files, violations=diff_check.violations, **extra)

    if not diff_check.files:
        return CandidateBuildOutcome(ok=False, decision="no_change", reason="empty patch")

    if not diff_check.ok:
        return CandidateBuildOutcome(
            ok=False,
            decision="out_of_scope",
            reason="; ".join(diff_check.violations),
            diff_summary=DiffSummary(files=len(diff_check.files), added=diff_check.added, removed=diff_check.removed, sha=""),
            files=list(diff_check.files),
        )

    guard_res = scan_worktree_diff(worktree, diff_check.files, sched.security.diff_guard)
    if not guard_res.ok:
        with t_ctx:
            tracer.emit("security", "diff_guard_violation", violations=guard_res.violations, **extra)
        return CandidateBuildOutcome(
            ok=False,
            decision="cheat_detected",
            reason="; ".join(guard_res.violations),
            diff_summary=DiffSummary(files=len(diff_check.files), added=diff_check.added, removed=diff_check.removed, sha=""),
            files=list(diff_check.files),
        )

    with g_ctx:
        cand_sha = sched.repo.commit_candidate(worktree, commit_message)
    diff_summary = DiffSummary(
        files=len(diff_check.files), added=diff_check.added, removed=diff_check.removed, sha=cand_sha
    )

    if checkpoint:
        sched.ledger.save_checkpoint(round_id, "build", parent_ref=parent_sha, candidate_sha=cand_sha)

    build_res = sched.runner.run_build(build_id, worktree, sched.adapter)
    with t_ctx:
        tracer.emit("build", "completed", ok=build_res.ok, exit_code=build_res.exit_code, wall_s=build_res.wall_s, **extra)
    if not build_res.ok:
        return CandidateBuildOutcome(
            ok=False,
            decision="build_failed",
            reason=f"build exit_code={build_res.exit_code}",
            cand_sha=cand_sha,
            diff_summary=diff_summary,
            files=list(diff_check.files),
        )

    return CandidateBuildOutcome(
        ok=True,
        cand_sha=cand_sha,
        diff_summary=diff_summary,
        files=list(diff_check.files),
        build_dir=build_res.build_dir,
    )


def gate_holdout_and_promote(
    sched: Scheduler,
    *,
    round_id: str,
    parent_round: str,
    parent_sha: str,
    worktree: Path,
    cand_sha: str,
    diff_summary: DiffSummary,
    files: list[str],
    dev_report: ScoreReportModel,
    build_dir: Path | None,
    champ_dev: ScoreReportModel,
    champ_holdout: ScoreReportModel,
    improver_info: ImproverInfo | None,
    cost_usd: float | None,
    cost_tokens: int | None,
    wall_t0: float,
    eval_digest: str,
    trace_rel: str,
    tracer: RoundTracer,
    promote_reason: str = "strict_improvement",
    exp_store: ExperienceStore | None = None,
    exp_tag: str = "",
    record_reject_lesson: bool = False,
) -> LedgerRecord:
    """Shared Stage 6 (dev gate) -> Stage 7 (holdout eval & gate) -> Stage 8 (promote & EXPERIENCE.md)."""
    primary = sched.adapter.score.primary

    # Materialize canonical runs/<round_id>/out_dev/score.json for crash recovery & `rsi promote`
    canon_dev_dir = sched.state_dir / "runs" / round_id / "out_dev"
    canon_dev_dir.mkdir(parents=True, exist_ok=True)
    canon_dev_file = canon_dev_dir / "score.json"
    if not canon_dev_file.exists():
        tmp = canon_dev_file.with_suffix(".json.tmp")
        tmp.write_text(dev_report.model_dump_json(indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, canon_dev_file)

    # Stage 6: dev gate
    sched.ledger.save_checkpoint(round_id, "gate", parent_ref=parent_sha, candidate_sha=cand_sha)
    dev_gate = evaluate_dev_gate(dev_report, champ_dev, sched.adapter, sched.evolve)
    tracer.emit("gate", "dev_decision", decision=dev_gate.decision, reason=dev_gate.reason, delta=dev_gate.delta)
    if dev_gate.decision != "promote":
        sched.repo.tag_round(round_id, cand_sha)
        if exp_store is not None and record_reject_lesson:
            exp_store.append_lesson(
                round_id=round_id,
                decision=dev_gate.decision,
                delta=dev_gate.delta,
                summary=f"{exp_tag} rejected: {dev_gate.reason}".strip(),
                files=files,
            )
        return sched._finalize(
            round_id,
            parent_round,
            diff_summary,
            {"dev": dev_report.scores},
            dev_gate,
            improver_info,
            cost_usd,
            cost_tokens,
            time.monotonic() - wall_t0,
            eval_digest,
            trace_rel,
            tracer,
        )

    # Stage 7: holdout evaluation (ONLY after dev gate passes!)
    sched.ledger.save_checkpoint(round_id, "evaluate_holdout", parent_ref=parent_sha, candidate_sha=cand_sha)
    holdout_res = sched.runner.run_eval(
        round_id, worktree, sched.adapter, sched.adapter_dir, split_name="holdout", build_dir=build_dir
    )
    tracer.emit("evaluate_holdout", "completed", ok=holdout_res.ok, reason=holdout_res.reason, wall_s=holdout_res.wall_s)
    if not holdout_res.ok or holdout_res.report is None:
        return sched._finalize(
            round_id,
            parent_round,
            diff_summary,
            {"dev": dev_report.scores},
            GateDecision(decision="eval_invalid", reason=f"holdout: {holdout_res.reason}"),
            improver_info,
            cost_usd,
            cost_tokens,
            time.monotonic() - wall_t0,
            eval_digest,
            trace_rel,
            tracer,
        )
    sched.ledger.verify_or_store_case_ids("holdout", [c.case_id for c in holdout_res.report.cases])

    holdout_gate = evaluate_holdout_gate(
        holdout_res.report.scores[primary],
        champ_holdout.scores[primary],
        sched.evolve.gate.holdout.accept_if,
    )
    tracer.emit("gate", "holdout_decision", decision=holdout_gate.decision, reason=holdout_gate.reason)
    scores_payload = {"dev": dev_report.scores, "holdout": holdout_res.report.scores}
    if holdout_gate.decision != "promote":
        sched.repo.tag_round(round_id, cand_sha)
        if exp_store is not None:
            exp_store.append_lesson(
                round_id=round_id,
                decision="overfit",
                delta=dev_gate.delta,
                summary=f"{exp_tag} overfit".strip(),
                files=files,
            )
        return sched._finalize(
            round_id,
            parent_round,
            diff_summary,
            scores_payload,
            holdout_gate,
            improver_info,
            cost_usd,
            cost_tokens,
            time.monotonic() - wall_t0,
            eval_digest,
            trace_rel,
            tracer,
        )

    # Stage 8: record / promote
    sched.ledger.save_checkpoint(round_id, "record_promote", parent_ref=parent_sha, candidate_sha=cand_sha)
    final_gate = GateDecision(decision="promote", reason=promote_reason, delta=dev_gate.delta)
    record = sched._finalize(
        round_id,
        parent_round,
        diff_summary,
        scores_payload,
        final_gate,
        improver_info,
        cost_usd,
        cost_tokens,
        time.monotonic() - wall_t0,
        eval_digest,
        trace_rel,
        tracer,
        mark_done=False,
    )
    sched._save_champion_scores(dev_report, holdout_res.report)
    sched.repo.tag_round(round_id, cand_sha)
    sched.repo.set_champion(cand_sha)
    if exp_store is not None:
        exp_store.append_lesson(
            round_id=round_id,
            decision="promote",
            delta=dev_gate.delta,
            summary=f"{exp_tag} promoted".strip(),
            files=files,
        )
    sched.ledger.mark_checkpoint_done(round_id)
    return record
