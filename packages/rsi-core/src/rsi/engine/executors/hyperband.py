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



def execute_hyperband_round(sched: Scheduler, round_id: str) -> LedgerRecord:
    """Successive Halving / Hyperband multi-fidelity tournament over nested dev subsets."""
    assert isinstance(sched.algo, (SuccessiveHalvingAlgo, HyperbandAlgo))
    t0 = time.monotonic()
    trace_rel = f"runs/{round_id}/trace.jsonl"
    tracer = RoundTracer(sched.state_dir / trace_rel)
    sched._reset_ace_hint()
    seed_sha = sched.repo.resolve_ref("seed")
    primary = sched.adapter.score.primary
    hb_cfg = sched.evolve.hyperband

    records = sched.ledger.list_records()
    non_base_count = sum(1 for r in records if r.round != "seed")
    parent_sha = sched.algo.select_parent(records, seed_sha)
    parent_round = resolve_parent_round(records, parent_sha)
    bracket = sched.algo.select_bracket(hb_cfg, non_base_count)
    champ_dev, champ_holdout = sched._load_champion_scores()
    rung_subsets = sample_rung_subsets(champ_dev, bracket.rung_fractions, seed=hb_cfg.seed + non_base_count)

    sched.ledger.save_checkpoint(round_id, "select", status="running", parent_ref=parent_sha)
    tracer.emit(
        "select",
        "hyperband_bracket_selected",
        algo=sched.algo.name,
        parent_round=parent_round,
        parent_sha=parent_sha,
        bracket=bracket.bracket_index,
        initial_candidates=bracket.initial_candidates,
        rung_fractions=list(bracket.rung_fractions),
        rung_survivors=list(bracket.rung_survivors),
    )

    evidence_path, exp_store, dev_ref = prepare_evidence_and_paths(sched, round_id, champ_dev, parent_round)
    effective_mutable = sched.interventions.effective_mutable(list(sched.adapter.mutable))
    created_worktrees: list[str] = []
    total_cost_usd: float | None = None
    total_cost_tokens: int | None = None
    last_improver_info: ImproverInfo | None = None

    try:
        with sched._round_security_proxy(round_id) as proxy:
            sched.ledger.save_checkpoint(round_id, "improve", parent_ref=parent_sha)
            git_lock = threading.Lock()
            trace_lock = threading.Lock()
            perspectives = hb_cfg.perspectives or ["general_improvement"]

            cand_specs: list[tuple[int, str, str, str, Path]] = []
            for idx in range(1, bracket.initial_candidates + 1):
                label = f"cand-{idx}"
                wt_id = f"{round_id}-{label}"
                wt = sched.repo.create_worktree(wt_id, parent_sha)
                created_worktrees.append(wt_id)
                cand_specs.append((idx, label, wt_id, perspectives[(idx - 1) % len(perspectives)], wt))

            def _prepare_cand(spec: tuple[int, str, str, str, Path]):
                idx, label, wt_id, perspective, wt = spec
                prompt = sched.algo.build_propose_prompt(
                    round_id=round_id,
                    candidate_label=label,
                    perspective=perspective,
                    bracket=bracket,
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
                    candidate_label=label,
                )
                imp_res = sched.improver.improve(ctx)
                info = ImproverInfo(agent=imp_res.agent, version=imp_res.version)
                with trace_lock:
                    tracer.emit("propose", "completed", label=label, perspective=perspective, status=imp_res.status, summary=imp_res.summary)

                if violation := check_proxy_violation(proxy, sched):
                    return idx, None, info, imp_res.usd, imp_res.tokens, True, violation
                if imp_res.status != "ok":
                    with trace_lock:
                        sched._ace_observe(
                            RoundEvidence(
                                round_id=round_id,
                                decision="timeout" if imp_res.status == "timeout" else "no_change",
                                reason=imp_res.summary or imp_res.status,
                                gate_stage="improve",
                                summary=f"Failed probe {label} ({perspective}): {imp_res.summary or imp_res.status}",
                                candidate_label=label,
                                section_hint="failure_mode",
                                polarity_hint="failure",
                                algo=sched.evolve.algo,
                                evidence_refs=(str(evidence_path),),
                            ),
                            collect_feedback(imp_res),
                        )
                    return idx, None, info, imp_res.usd, imp_res.tokens, False, ""

                built = validate_commit_and_build(
                    sched,
                    round_id=round_id,
                    build_id=wt_id,
                    worktree=wt,
                    parent_sha=parent_sha,
                    commit_message=f"rsi: {sched.algo.name} {round_id} {label}",
                    effective_mutable=effective_mutable,
                    tracer=tracer,
                    label=label,
                    git_lock=git_lock,
                    trace_lock=trace_lock,
                    checkpoint=False,
                )
                if not built.ok:
                    return idx, None, info, imp_res.usd, imp_res.tokens, False, ""

                return (
                    idx,
                    {
                        "idx": idx,
                        "label": label,
                        "wt_id": wt_id,
                        "wt": wt,
                        "sha": built.cand_sha,
                        "diff": built.diff_summary,
                        "files": built.files,
                        "summary": imp_res.summary,
                        "build_dir": built.build_dir,
                        "full_dev_report": None,
                        "image_digest": "",
                        "last_score": float("-inf"),
                    },
                    info,
                    imp_res.usd,
                    imp_res.tokens,
                    False,
                    "",
                )

            workers = min(len(cand_specs), max(1, hb_cfg.concurrency))
            if workers > 1:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    prep_results = list(pool.map(_prepare_cand, cand_specs))
            else:
                prep_results = [_prepare_cand(s) for s in cand_specs]

            prep_results.sort(key=lambda item: item[0])
            survivors: list[dict[str, Any]] = []
            for _, cand_obj, info, usd, tokens, is_cheat, cheat_reason in prep_results:
                if info is not None:
                    last_improver_info = info
                if usd is not None:
                    total_cost_usd = (total_cost_usd or 0.0) + usd
                if tokens is not None:
                    total_cost_tokens = (total_cost_tokens or 0) + tokens
                if is_cheat:
                    return sched._finalize(
                        round_id, parent_round, DiffSummary(), {},
                        GateDecision(decision="cheat_detected", reason=cheat_reason),
                        last_improver_info, total_cost_usd, total_cost_tokens, time.monotonic() - t0, "", trace_rel, tracer,
                    )
                if cand_obj is not None:
                    survivors.append(cand_obj)

            if not survivors:
                return sched._finalize(
                    round_id, parent_round, DiffSummary(), {},
                    GateDecision(decision="improver_failed", reason=f"all {sched.algo.name} candidates invalid or failed build"),
                    last_improver_info, total_cost_usd, total_cost_tokens, time.monotonic() - t0, "", trace_rel, tracer,
                )

            sched.ledger.save_checkpoint(round_id, "evaluate_dev", parent_ref=parent_sha)
            for rung_idx, (frac, keep_k, subset_ids) in enumerate(
                zip(bracket.rung_fractions, bracket.rung_survivors, rung_subsets, strict=True)
            ):
                def _eval_rung(cand: dict[str, Any]):
                    res = sched.runner.run_eval(
                        f"{cand['wt_id']}-r{rung_idx}", cand["wt"], sched.adapter, sched.adapter_dir,
                        split_name="dev", build_dir=cand["build_dir"], subset_ids=subset_ids,
                    )
                    if violation := check_proxy_violation(proxy, sched, stage_label=f"during rung {rung_idx}"):
                        return cand, None, None, res.image_digest, True, violation
                    if not res.ok or res.report is None:
                        return cand, None, None, res.image_digest, False, res.reason
                    if subset_ids is None:
                        with git_lock:
                            sched.ledger.verify_or_store_case_ids("dev", [c.case_id for c in res.report.cases])
                    return cand, res.report.scores[primary], res.report, res.image_digest, False, ""

                rung_workers = min(len(survivors), max(1, hb_cfg.concurrency))
                if rung_workers > 1:
                    with ThreadPoolExecutor(max_workers=rung_workers) as pool:
                        eval_outs = list(pool.map(_eval_rung, survivors))
                else:
                    eval_outs = [_eval_rung(c) for c in survivors]

                scored: list[dict[str, Any]] = []
                rung_scores_log: dict[str, float] = {}
                for cand, score_val, report, digest, is_cheat, err_reason in eval_outs:
                    if is_cheat:
                        return sched._finalize(
                            round_id, parent_round, cand["diff"], {},
                            GateDecision(decision="cheat_detected", reason=err_reason),
                            last_improver_info, total_cost_usd, total_cost_tokens, time.monotonic() - t0, digest, trace_rel, tracer,
                        )
                    if score_val is None or report is None:
                        tracer.emit("hyperband", "rung_eval_invalid", rung=rung_idx, label=cand["label"], reason=err_reason)
                        continue
                    cand["last_score"] = score_val
                    cand["image_digest"] = digest
                    if subset_ids is None:
                        cand["full_dev_report"] = report
                    rung_scores_log[cand["label"]] = score_val
                    scored.append(cand)

                if not scored:
                    return sched._finalize(
                        round_id, parent_round, DiffSummary(), {},
                        GateDecision(decision="eval_invalid", reason=f"all candidates failed at rung {rung_idx}"),
                        last_improver_info, total_cost_usd, total_cost_tokens, time.monotonic() - t0, "", trace_rel, tracer,
                    )

                scored.sort(key=lambda c: (-c["last_score"], c["idx"]))
                survivors = scored[: max(1, keep_k)]
                tracer.emit(
                    "hyperband",
                    "rung_completed",
                    bracket=bracket.bracket_index,
                    rung=rung_idx,
                    fraction=frac,
                    subset_size=len(subset_ids) if subset_ids is not None else len(champ_dev.cases),
                    evaluated=len(scored),
                    survivors=[c["label"] for c in survivors],
                    scores=rung_scores_log,
                )

            winner = survivors[0]
            if winner["full_dev_report"] is None:
                full_res = sched.runner.run_eval(
                    f"{winner['wt_id']}-full", winner["wt"], sched.adapter, sched.adapter_dir,
                    split_name="dev", build_dir=winner["build_dir"], subset_ids=None,
                )
                if not full_res.ok or full_res.report is None:
                    return sched._finalize(
                        round_id, parent_round, winner["diff"], {},
                        GateDecision(decision="eval_invalid", reason=f"winner full dev eval failed: {full_res.reason}"),
                        last_improver_info, total_cost_usd, total_cost_tokens, time.monotonic() - t0, full_res.image_digest, trace_rel, tracer,
                    )
                sched.ledger.verify_or_store_case_ids("dev", [c.case_id for c in full_res.report.cases])
                winner["full_dev_report"] = full_res.report
                winner["image_digest"] = full_res.image_digest

            return gate_holdout_and_promote(
                sched,
                round_id=round_id,
                parent_round=parent_round,
                parent_sha=parent_sha,
                worktree=winner["wt"],
                cand_sha=winner["sha"],
                diff_summary=winner["diff"],
                files=winner["files"],
                dev_report=winner["full_dev_report"],
                build_dir=winner["build_dir"],
                champ_dev=champ_dev,
                champ_holdout=champ_holdout,
                improver_info=last_improver_info,
                cost_usd=total_cost_usd,
                cost_tokens=total_cost_tokens,
                wall_t0=t0,
                eval_digest=winner["image_digest"],
                trace_rel=trace_rel,
                tracer=tracer,
                promote_reason=f"{sched.algo.name}_s{bracket.bracket_index}_winner_{winner['label']}",
                exp_store=exp_store,
                exp_tag=f"{sched.algo.name} (s={bracket.bracket_index}) {winner['label']}: {winner['summary']}",
                record_reject_lesson=True,
            )
    finally:
        for wt_id in created_worktrees:
            sched.repo.remove_worktree(wt_id)


