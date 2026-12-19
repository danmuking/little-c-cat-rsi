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



def execute_map_elites_round(sched: Scheduler, round_id: str) -> LedgerRecord:
    """MAP-Elites + Multi-Island ring migration round."""
    assert isinstance(sched.algo, MapElitesAlgo)
    t0 = time.monotonic()
    trace_rel = f"runs/{round_id}/trace.jsonl"
    tracer = RoundTracer(sched.state_dir / trace_rel)
    sched._reset_ace_hint()
    seed_sha = sched.repo.resolve_ref("seed")
    primary = sched.adapter.score.primary
    me_cfg = sched.evolve.map_elites

    records = sched.ledger.list_records()
    non_base_count = sum(1 for r in records if r.round != "seed")
    champ_dev, champ_holdout = sched._load_champion_scores()

    archive = MapElitesArchive(
        sched.state_dir / "map_elites_archive.json",
        num_islands=me_cfg.num_islands,
        feature_bins=me_cfg.feature_bins,
    )
    seed_cell, seed_groups = compute_behavioral_cell(champ_dev, primary, DiffSummary(), feature_bins=me_cfg.feature_bins)
    seed_rec = next((r for r in records if r.round == "seed"), None)
    seed_score = seed_rec.scores.get("dev", {}).get(primary, champ_dev.scores[primary]) if seed_rec else champ_dev.scores[primary]
    archive.ensure_seeded(
        EliteEntry("seed", seed_sha, seed_score, seed_cell, 0, 0, "initial baseline", seed_groups)
    )

    island_id = sched.algo.active_island(non_base_count, me_cfg.num_islands)
    parent = archive.select_parent(island_id, exploration_prob=me_cfg.exploration_prob, seed=me_cfg.seed + non_base_count)
    inspirations = archive.sample_inspirations(
        island_id, exclude_sha=parent.sha, k=me_cfg.inspirations, seed=me_cfg.seed + non_base_count * 31 + 7
    )

    sched.ledger.save_checkpoint(round_id, "select", status="running", parent_ref=parent.sha)
    tracer.emit(
        "select",
        "map_elites_selected",
        island_id=island_id,
        parent_round=parent.round_id,
        parent_sha=parent.sha,
        parent_cell=list(parent.cell),
        inspirations=[e.round_id for e in inspirations],
        occupied_niches=archive.total_occupied_niches(),
    )

    evidence_path, exp_store, dev_ref = prepare_evidence_and_paths(sched, round_id, champ_dev, parent.round_id)
    effective_mutable = sched.interventions.effective_mutable(list(sched.adapter.mutable))
    wt = sched.repo.create_worktree(round_id, parent.sha)
    improver_info: ImproverInfo | None = None
    cost_usd: float | None = None
    cost_tokens: int | None = None
    eval_digest = ""

    try:
        with sched._round_security_proxy(round_id) as proxy:
            sched.ledger.save_checkpoint(round_id, "improve", parent_ref=parent.sha)
            prompt = sched.algo.build_propose_prompt(
                round_id=round_id,
                island_id=island_id,
                parent=parent,
                inspirations=inspirations,
                mutable_paths=effective_mutable,
                evidence_path=evidence_path,
                experience_path=exp_store.path if exp_store.path.is_file() else None,
                dev_data_path=dev_ref,
            )
            ctx = ImproveContext(
                round_id=round_id,
                worktree=wt,
                mutable_paths=effective_mutable,
                evidence_path=evidence_path,
                dev_data_path=dev_ref,
                timeout_s=sched.evolve.improver.timeout,
                prompt_override=prompt,
                experience_path=exp_store.path if exp_store.path.is_file() else None,
            )
            imp_res = sched.improver.improve(ctx)
            improver_info = ImproverInfo(agent=imp_res.agent, version=imp_res.version)
            cost_usd, cost_tokens = imp_res.usd, imp_res.tokens
            tracer.emit("improve", "completed", status=imp_res.status, summary=imp_res.summary, island_id=island_id)

            if violation := check_proxy_violation(proxy, sched):
                return sched._finalize(
                    round_id, parent.round_id, DiffSummary(), {},
                    GateDecision(decision="cheat_detected", reason=violation),
                    improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                )
            if imp_res.status != "ok":
                return sched._finalize(
                    round_id, parent.round_id, DiffSummary(), {},
                    GateDecision(decision="improver_failed", reason=imp_res.summary or imp_res.status),
                    improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                )

            built = validate_commit_and_build(
                sched,
                round_id=round_id,
                build_id=round_id,
                worktree=wt,
                parent_sha=parent.sha,
                commit_message=f"rsi: map_elites {round_id} island-{island_id}",
                effective_mutable=effective_mutable,
                tracer=tracer,
            )
            if not built.ok:
                return sched._finalize(
                    round_id, parent.round_id, built.diff_summary, {},
                    GateDecision(decision=built.decision, reason=built.reason),
                    improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                )

            sched.ledger.save_checkpoint(round_id, "evaluate_dev", parent_ref=parent.sha, candidate_sha=built.cand_sha)
            dev_res = sched.runner.run_eval(
                round_id, wt, sched.adapter, sched.adapter_dir, split_name="dev", build_dir=built.build_dir
            )
            eval_digest = dev_res.image_digest
            if violation := check_proxy_violation(proxy, sched, stage_label="during eval"):
                return sched._finalize(
                    round_id, parent.round_id, built.diff_summary, {},
                    GateDecision(decision="cheat_detected", reason=violation),
                    improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                )
            if not dev_res.ok or dev_res.report is None:
                return sched._finalize(
                    round_id, parent.round_id, built.diff_summary, {},
                    GateDecision(decision="eval_invalid", reason=dev_res.reason),
                    improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                )
            sched.ledger.verify_or_store_case_ids("dev", [c.case_id for c in dev_res.report.cases])

            cell, group_scores = compute_behavioral_cell(
                dev_res.report, primary, built.diff_summary, feature_bins=me_cfg.feature_bins
            )
            admitted, replaced = archive.add(
                EliteEntry(
                    round_id=round_id,
                    sha=built.cand_sha,
                    score=dev_res.report.scores[primary],
                    cell=cell,
                    island_id=island_id,
                    diff_lines=built.diff_summary.added + built.diff_summary.removed,
                    summary=imp_res.summary,
                    group_scores=group_scores,
                ),
                island_id,
            )
            tracer.emit(
                "map_elites",
                "archive_updated",
                island_id=island_id,
                cell=list(cell),
                admitted=admitted,
                replaced=replaced,
                occupied_niches=archive.total_occupied_niches(),
            )
            if (non_base_count + 1) % me_cfg.migration_every == 0:
                migrated = archive.migrate_ring()
                tracer.emit("map_elites", "island_migration", migrated=migrated, occupied_niches=archive.total_occupied_niches())

            return gate_holdout_and_promote(
                sched,
                round_id=round_id,
                parent_round=parent.round_id,
                parent_sha=parent.sha,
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
                promote_reason=f"map_elites_island{island_id}_cell_{cell[0]}_{cell[1]}",
                exp_store=exp_store,
                exp_tag=f"MAP-Elites (island-{island_id}, cell={cell}): {imp_res.summary}",
            )
    finally:
        sched.repo.remove_worktree(round_id)
