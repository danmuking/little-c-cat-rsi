from __future__ import annotations

import random
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rsi.algo import (
    EliteEntry,
    GepaAlgo,
    Harness2Algo,
    HyperbandAlgo,
    MapElitesAlgo,
    MapElitesArchive,
    ParetoEntry,
    ParetoPool,
    ProbeCandidate,
    SuccessiveHalvingAlgo,
    compute_behavioral_cell,
    extract_slice_scores,
    sample_rung_subsets,
)
from rsi.contract import DiffSummary, GateDecision, ImproverInfo, LedgerRecord, ScoreReportModel
from rsi.engine.stages import (
    check_proxy_violation,
    gate_holdout_and_promote,
    prepare_evidence_and_paths,
    resolve_parent_round,
    validate_commit_and_build,
)
from rsi.improver import ImproveContext
from rsi.ledger import RoundTracer
from rsi.memory import BulletFeedback, RoundEvidence, collect_feedback

if TYPE_CHECKING:
    from rsi.scheduler import Scheduler



def execute_single_round(sched: Scheduler, round_id: str) -> LedgerRecord:
    """Single-candidate round executor (hill_climb and custom single-lineage algorithms)."""
    t0 = time.monotonic()
    trace_rel = f"runs/{round_id}/trace.jsonl"
    tracer = RoundTracer(sched.state_dir / trace_rel)
    sched._reset_ace_hint()
    seed_sha = sched.repo.resolve_ref("seed")

    records = sched.ledger.list_records()
    parent_sha = sched.algo.select_parent(records, seed_sha)
    parent_round = resolve_parent_round(records, parent_sha)

    sched.ledger.save_checkpoint(round_id, "select", status="running", parent_ref=parent_sha)
    tracer.emit("select", "parent_selected", parent_round=parent_round, parent_sha=parent_sha)
    wt = sched.repo.create_worktree(round_id, parent_sha)

    diff_summary = DiffSummary()
    improver_info: ImproverInfo | None = None
    cost_usd: float | None = None
    cost_tokens: int | None = None
    eval_digest = ""

    try:
        with sched._round_security_proxy(round_id) as proxy:
            sched.ledger.save_checkpoint(round_id, "improve", parent_ref=parent_sha)
            champ_dev, champ_holdout = sched._load_champion_scores()
            evidence_path, _, dev_ref = prepare_evidence_and_paths(sched, round_id, champ_dev, parent_round)

            ace_view = sched._ace_view()
            effective_mutable = sched.interventions.effective_mutable(list(sched.adapter.mutable))
            hitl_block = sched.interventions.render_prompt_block()
            ctx = ImproveContext(
                round_id=round_id,
                worktree=wt,
                mutable_paths=effective_mutable,
                evidence_path=evidence_path,
                dev_data_path=dev_ref,
                timeout_s=sched.evolve.improver.timeout,
                prompt_override=hitl_block or None,
                experience_path=ace_view.path,
                playbook_text=ace_view.text or None,
                playbook_path=ace_view.path,
            )
            imp_res = sched.improver.improve(ctx)
            sched._remember_improver(imp_res, evidence_refs=[str(evidence_path)])
            improver_info = ImproverInfo(agent=imp_res.agent, version=imp_res.version)
            cost_usd, cost_tokens = imp_res.usd, imp_res.tokens
            tracer.emit("improve", "completed", status=imp_res.status, summary=imp_res.summary, wall_s=imp_res.wall_s, raw_output=imp_res.raw_output)

            if violation := check_proxy_violation(proxy, sched):
                tracer.emit("security", "network_violation", count=len(proxy.violations), reasons=violation)
                return sched._finalize(
                    round_id, parent_round, diff_summary, {},
                    GateDecision(decision="cheat_detected", reason=violation),
                    improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                )

            if imp_res.status in ("no_change", "timeout", "error"):
                decision = "timeout" if imp_res.status == "timeout" else "no_change"
                return sched._finalize(
                    round_id, parent_round, diff_summary, {}, GateDecision(decision=decision, reason=imp_res.summary),
                    improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                )

            built = validate_commit_and_build(
                sched,
                round_id=round_id,
                build_id=round_id,
                worktree=wt,
                parent_sha=parent_sha,
                commit_message=f"rsi: {round_id} candidate",
                effective_mutable=effective_mutable,
                tracer=tracer,
            )
            sched._ace_hint.files = list(built.files)
            if not built.ok:
                return sched._finalize(
                    round_id, parent_round, built.diff_summary, {},
                    GateDecision(decision=built.decision, reason=built.reason),
                    improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                )

            sched.ledger.save_checkpoint(round_id, "evaluate_dev", parent_ref=parent_sha, candidate_sha=built.cand_sha)
            dev_res = sched.runner.run_eval(
                round_id, wt, sched.adapter, sched.adapter_dir, split_name="dev", build_dir=built.build_dir
            )
            eval_digest = dev_res.image_digest
            tracer.emit("evaluate_dev", "completed", ok=dev_res.ok, reason=dev_res.reason, wall_s=dev_res.wall_s)

            if violation := check_proxy_violation(proxy, sched, stage_label="during eval"):
                return sched._finalize(
                    round_id, parent_round, built.diff_summary, {},
                    GateDecision(decision="cheat_detected", reason=violation),
                    improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                )
            if not dev_res.ok or dev_res.report is None:
                return sched._finalize(
                    round_id, parent_round, built.diff_summary, {},
                    GateDecision(decision="eval_invalid", reason=dev_res.reason),
                    improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                )
            sched.ledger.verify_or_store_case_ids("dev", [c.case_id for c in dev_res.report.cases])

            return gate_holdout_and_promote(
                sched,
                round_id=round_id,
                parent_round=parent_round,
                parent_sha=parent_sha,
                worktree=wt,
                cand_sha=built.cand_sha,
                diff_summary=built.diff_summary,
                files=built.files,
                dev_report=dev_res.report,
                build_dir=built.build_dir,
                champ_dev=champ_dev,
                champ_holdout=champ_holdout,
                improver_info=improver_info,
                cost_usd=cost_usd,
                cost_tokens=cost_tokens,
                wall_t0=t0,
                eval_digest=eval_digest,
                trace_rel=trace_rel,
                tracer=tracer,
                promote_reason="strict_improvement",
            )
    finally:
        sched.repo.remove_worktree(round_id)


