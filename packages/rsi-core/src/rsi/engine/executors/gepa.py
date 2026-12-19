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



def execute_gepa_round(sched: Scheduler, round_id: str) -> LedgerRecord:
    """GEPA round: Pareto frontier pool + reflective minibatch mutation / complementary crossover."""
    assert isinstance(sched.algo, GepaAlgo)
    t0 = time.monotonic()
    trace_rel = f"runs/{round_id}/trace.jsonl"
    tracer = RoundTracer(sched.state_dir / trace_rel)
    sched._reset_ace_hint()
    seed_sha = sched.repo.resolve_ref("seed")
    primary = sched.adapter.score.primary
    gepa_cfg = sched.evolve.gepa

    champ_dev, champ_holdout = sched._load_champion_scores()
    pool = ParetoPool(sched.state_dir / "gepa_pool.json")
    if not pool.frontier():
        pool.add(
            ParetoEntry(
                round_id="seed",
                sha=seed_sha,
                aggregate_score=champ_dev.scores[primary],
                per_slice_scores=extract_slice_scores(champ_dev, primary, frontier_by=gepa_cfg.frontier_by),
                summary="initial seed baseline",
            )
        )

    round_num = int(round_id.split("-")[-1]) if round_id.split("-")[-1].isdigit() else len(sched.ledger.list_records())
    round_seed = gepa_cfg.seed + round_num * 997
    rng = random.Random(round_seed)
    use_crossover = rng.random() < gepa_cfg.merge_prob
    pair = pool.select_crossover_pair(seed=round_seed) if use_crossover else None
    mode = "crossover" if pair is not None else "reflective_mutation"
    parent = pair[0] if pair is not None else pool.select_parent(seed=round_seed)

    sched.ledger.save_checkpoint(round_id, "select", status="running", parent_ref=parent.sha)
    tracer.emit(
        "select",
        "gepa_selected",
        mode=mode,
        parent_round=parent.round_id,
        parent_sha=parent.sha,
        frontier_size=len(pool.frontier()),
        crossover_partner=pair[1].round_id if pair is not None else None,
    )

    wt = sched.repo.create_worktree(round_id, parent.sha)
    _, exp_store, dev_ref = prepare_evidence_and_paths(sched, round_id, champ_dev, parent.round_id)
    effective_mutable = sched.interventions.effective_mutable(list(sched.adapter.mutable))
    ace_view = sched._ace_view()
    playbook_text = ace_view.text or None

    parent_dev_report = champ_dev
    if parent.round_id != "seed":
        p_file = sched.state_dir / "runs" / parent.round_id / "out_dev" / "score.json"
        if p_file.is_file():
            parent_dev_report = ScoreReportModel.model_validate_json(p_file.read_text(encoding="utf-8"))

    minibatch_ids: list[str] = []
    improver_info: ImproverInfo | None = None
    cost_usd: float | None = None
    cost_tokens: int | None = None
    eval_digest = ""

    try:
        with sched._round_security_proxy(round_id) as proxy:
            sched.ledger.save_checkpoint(round_id, "improve", parent_ref=parent.sha)
            if pair is not None:
                diff_proc = subprocess.run(
                    ["git", "--git-dir", str(sched.repo.git_dir), "diff", pair[0].sha, pair[1].sha],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                ev_path = sched.algo.write_crossover_evidence(
                    sched.state_dir / "runs" / round_id / "gepa_crossover.json",
                    round_id=round_id,
                    parent_a=pair[0],
                    parent_b=pair[1],
                    diff_b_vs_a=diff_proc.stdout,
                )
                prompt = sched.algo.build_crossover_prompt(
                    round_id=round_id,
                    parent_a=pair[0],
                    parent_b=pair[1],
                    mutable_paths=effective_mutable,
                    crossover_evidence_path=ev_path,
                    playbook_text=playbook_text,
                )
            else:
                ev_path, minibatch_ids = sched.algo.write_minibatch_reflection_evidence(
                    sched.state_dir / "runs" / round_id / "gepa_reflection.json",
                    round_id=round_id,
                    parent=parent,
                    dev_report=parent_dev_report,
                    primary_metric=primary,
                    minibatch_size=gepa_cfg.minibatch_size,
                    seed=round_seed,
                )
                prompt = sched.algo.build_reflection_prompt(
                    round_id=round_id,
                    parent=parent,
                    mutable_paths=effective_mutable,
                    evidence_path=ev_path,
                    dev_data_path=dev_ref,
                    experience_path=exp_store.path if exp_store.path.is_file() else None,
                    playbook_text=playbook_text,
                )

            ctx = ImproveContext(
                round_id=round_id,
                worktree=wt,
                mutable_paths=effective_mutable,
                evidence_path=ev_path,
                dev_data_path=dev_ref,
                timeout_s=sched.evolve.improver.timeout,
                prompt_override=prompt,
                experience_path=exp_store.path if exp_store.path.is_file() else None,
                candidate_label=mode,
                playbook_text=playbook_text,
                playbook_path=ace_view.path,
            )
            imp_res = sched.improver.improve(ctx)
            sched._remember_improver(imp_res, label=mode, evidence_refs=[str(ev_path)])
            improver_info = ImproverInfo(agent=imp_res.agent, version=imp_res.version)
            cost_usd, cost_tokens = imp_res.usd, imp_res.tokens

            if violation := check_proxy_violation(proxy, sched):
                return sched._finalize(
                    round_id, parent.round_id, DiffSummary(), {},
                    GateDecision(decision="cheat_detected", reason=violation),
                    improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                )
            if imp_res.status != "ok":
                return sched._finalize(
                    round_id, parent.round_id, DiffSummary(), {},
                    GateDecision(decision="no_change", reason=imp_res.summary or imp_res.status),
                    improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                )

            built = validate_commit_and_build(
                sched,
                round_id=round_id,
                build_id=round_id,
                worktree=wt,
                parent_sha=parent.sha,
                commit_message=f"rsi: gepa {mode} {round_id}",
                effective_mutable=effective_mutable,
                tracer=tracer,
            )
            sched._ace_hint.files = list(built.files)
            if not built.ok:
                return sched._finalize(
                    round_id, parent.round_id, built.diff_summary, {},
                    GateDecision(decision=built.decision, reason=built.reason),
                    improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                )

            # Optional GEPA two-stage minibatch fast screening
            if gepa_cfg.minibatch_eval and minibatch_ids:
                mb_res = sched.runner.run_eval(
                    round_id, wt, sched.adapter, sched.adapter_dir,
                    split_name="dev", build_dir=built.build_dir, subset_ids=minibatch_ids,
                )
                if violation := check_proxy_violation(proxy, sched, stage_label="during minibatch"):
                    return sched._finalize(
                        round_id, parent.round_id, built.diff_summary, {},
                        GateDecision(decision="cheat_detected", reason=violation),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, mb_res.image_digest, trace_rel, tracer,
                    )
                if not mb_res.ok or mb_res.report is None:
                    return sched._finalize(
                        round_id, parent.round_id, built.diff_summary, {},
                        GateDecision(decision="eval_invalid", reason=f"minibatch: {mb_res.reason}"),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, mb_res.image_digest, trace_rel, tracer,
                    )
                parent_by_id = {c.case_id: c.scores[primary] for c in parent_dev_report.cases}
                parent_mb_vals = [parent_by_id[cid] for cid in minibatch_ids if cid in parent_by_id]
                parent_mb_avg = sum(parent_mb_vals) / len(parent_mb_vals) if parent_mb_vals else parent.aggregate_score
                cand_mb_score = mb_res.report.scores[primary]
                tracer.emit("gepa", "minibatch_screened", cand=cand_mb_score, parent=parent_mb_avg, size=len(minibatch_ids))
                if cand_mb_score <= parent_mb_avg:
                    sched.repo.tag_round(round_id, built.cand_sha)
                    sched._ace_hint.gate_stage = "minibatch"
                    exp_store.append_lesson(
                        round_id=round_id,
                        decision="reject",
                        delta=cand_mb_score - parent_mb_avg,
                        summary=f"GEPA ({mode} minibatch): {imp_res.summary}",
                        files=built.files,
                    )
                    return sched._finalize(
                        round_id, parent.round_id, built.diff_summary, {"dev_minibatch": mb_res.report.scores},
                        GateDecision(
                            decision="reject",
                            reason=f"gepa minibatch screening {cand_mb_score:.4f} <= parent {parent_mb_avg:.4f}",
                            delta=cand_mb_score - parent_mb_avg,
                        ),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, mb_res.image_digest, trace_rel, tracer,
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

            admitted = pool.add(
                ParetoEntry(
                    round_id=round_id,
                    sha=built.cand_sha,
                    aggregate_score=dev_res.report.scores[primary],
                    per_slice_scores=extract_slice_scores(dev_res.report, primary, frontier_by=gepa_cfg.frontier_by),
                    summary=imp_res.summary,
                )
            )
            tracer.emit("gepa", "pareto_check", admitted=admitted, frontier_size=len(pool.frontier()))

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
                promote_reason=f"gepa_{mode}",
                exp_store=exp_store,
                exp_tag=f"GEPA ({mode}): {imp_res.summary}",
            )
    finally:
        sched.repo.remove_worktree(round_id)


