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



def execute_harness2_round(sched: Scheduler, round_id: str) -> LedgerRecord:
    """Harness² round: parallel Propose × K -> Probe(dev) -> Contrastive Compose + monotonic fallback."""
    assert isinstance(sched.algo, Harness2Algo)
    t0 = time.monotonic()
    trace_rel = f"runs/{round_id}/trace.jsonl"
    tracer = RoundTracer(sched.state_dir / trace_rel)
    sched._reset_ace_hint()
    seed_sha = sched.repo.resolve_ref("seed")

    records = sched.ledger.list_records()
    parent_sha = sched.algo.select_parent(records, seed_sha)
    parent_round = resolve_parent_round(records, parent_sha)
    sched.ledger.save_checkpoint(round_id, "select", status="running", parent_ref=parent_sha)
    tracer.emit("select", "parent_selected", parent_round=parent_round, parent_sha=parent_sha, algo="harness2")

    champ_dev, champ_holdout = sched._load_champion_scores()
    primary = sched.adapter.score.primary
    evidence_path, exp_store, dev_ref = prepare_evidence_and_paths(sched, round_id, champ_dev, parent_round)
    ace_view = sched._ace_view()
    effective_mutable = sched.interventions.effective_mutable(list(sched.adapter.mutable))
    k = sched.evolve.budget.candidates_per_round
    perspectives = sched.evolve.harness2.perspectives or ["general_improvement"]

    total_usd, saw_usd = 0.0, False
    total_tokens, saw_tokens = 0, False
    improver_info: ImproverInfo | None = None
    probes: list[ProbeCandidate] = []
    created_worktrees: list[str] = []

    try:
        with sched._round_security_proxy(round_id) as proxy:
            sched.ledger.save_checkpoint(round_id, "improve", parent_ref=parent_sha)
            git_lock = threading.Lock()
            trace_lock = threading.Lock()

            cand_specs: list[tuple[int, str, str, str, Path]] = []
            for idx in range(1, k + 1):
                label = f"cand-{idx}"
                wt_id = f"{round_id}-{label}"
                wt = sched.repo.create_worktree(wt_id, parent_sha)
                created_worktrees.append(wt_id)
                cand_specs.append((idx, label, wt_id, perspectives[(idx - 1) % len(perspectives)], wt))

            def _run_probe(spec: tuple[int, str, str, str, Path]):
                idx, label, wt_id, perspective, wt = spec
                prompt = sched.algo.build_propose_prompt(
                    round_id=round_id,
                    candidate_label=label,
                    perspective=perspective,
                    mutable_paths=effective_mutable,
                    evidence_path=evidence_path,
                    experience_path=exp_store.path if exp_store.path.is_file() else None,
                    dev_data_path=dev_ref,
                    playbook_text=ace_view.text or None,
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
                    playbook_text=ace_view.text or None,
                    playbook_path=ace_view.path,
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
                    commit_message=f"rsi: harness2 {round_id} {label}",
                    effective_mutable=effective_mutable,
                    tracer=tracer,
                    label=label,
                    git_lock=git_lock,
                    trace_lock=trace_lock,
                    checkpoint=False,
                )
                if not built.ok:
                    return idx, None, info, imp_res.usd, imp_res.tokens, False, ""

                dev_res = sched.runner.run_eval(
                    wt_id, wt, sched.adapter, sched.adapter_dir, split_name="dev", build_dir=built.build_dir
                )
                if violation := check_proxy_violation(proxy, sched, stage_label="during probe"):
                    return idx, None, info, imp_res.usd, imp_res.tokens, True, violation
                if not dev_res.ok or dev_res.report is None:
                    with trace_lock:
                        tracer.emit("probe", "eval_invalid", label=label, reason=dev_res.reason)
                    return idx, None, info, imp_res.usd, imp_res.tokens, False, ""

                with git_lock:
                    sched.ledger.verify_or_store_case_ids("dev", [c.case_id for c in dev_res.report.cases])

                cand = ProbeCandidate(
                    label=label,
                    perspective=perspective,
                    sha=built.cand_sha,
                    diff=built.diff_summary,
                    summary=imp_res.summary,
                    dev_report=dev_res.report,
                    probe_traces=dev_res.probe_traces,
                    build_dir=built.build_dir,
                    image_digest=dev_res.image_digest,
                    bullet_feedback=tuple((item.bullet_id, item.tag) for item in collect_feedback(imp_res)),
                )
                with trace_lock:
                    tracer.emit("probe", "scored", label=label, dev_score=dev_res.report.scores[primary])
                return idx, cand, info, imp_res.usd, imp_res.tokens, False, ""

            workers = min(k, max(1, sched.evolve.harness2.probe_concurrency))
            if workers > 1:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    probe_results = list(pool.map(_run_probe, cand_specs))
            else:
                probe_results = [_run_probe(s) for s in cand_specs]

            probe_results.sort(key=lambda item: item[0])
            cheat_reason = ""
            for _, cand, info, usd, tokens, is_cheat, c_reason in probe_results:
                if info is not None:
                    improver_info = info
                if usd is not None:
                    total_usd += usd
                    saw_usd = True
                if tokens is not None:
                    total_tokens += tokens
                    saw_tokens = True
                if is_cheat and not cheat_reason:
                    cheat_reason = c_reason
                if cand is not None:
                    probes.append(cand)

            if cheat_reason:
                return sched._finalize(
                    round_id, parent_round, DiffSummary(), {},
                    GateDecision(decision="cheat_detected", reason=cheat_reason),
                    improver_info, total_usd if saw_usd else None, total_tokens if saw_tokens else None,
                    time.monotonic() - t0, "", trace_rel, tracer,
                )
            if not probes:
                return sched._finalize(
                    round_id, parent_round, DiffSummary(), {},
                    GateDecision(decision="no_change", reason="harness2: no valid probe candidates"),
                    improver_info, total_usd if saw_usd else None, total_tokens if saw_tokens else None,
                    time.monotonic() - t0, "", trace_rel, tracer,
                )

            best_probe = max(probes, key=lambda p: p.dev_report.scores[primary])
            selected = best_probe

            # Contrastive Compose stage
            if len(probes) >= 2 and sched.evolve.harness2.compose:
                sched.ledger.save_checkpoint(round_id, "compose", parent_ref=parent_sha)
                compose_ev_path = sched.algo.write_compose_evidence(
                    sched.state_dir / "runs" / round_id / "compose_evidence.json",
                    round_id=round_id,
                    primary_metric=primary,
                    champion_score=champ_dev.scores[primary],
                    probes=probes,
                )
                comp_wt_id = f"{round_id}-composed"
                comp_wt = sched.repo.create_worktree(comp_wt_id, parent_sha)
                created_worktrees.append(comp_wt_id)
                comp_prompt = sched.algo.build_compose_prompt(
                    round_id=round_id,
                    mutable_paths=effective_mutable,
                    compose_evidence_path=compose_ev_path,
                    experience_path=exp_store.path if exp_store.path.is_file() else None,
                    playbook_text=ace_view.text or None,
                )
                comp_ctx = ImproveContext(
                    round_id=round_id,
                    worktree=comp_wt,
                    mutable_paths=effective_mutable,
                    evidence_path=compose_ev_path,
                    dev_data_path=dev_ref,
                    timeout_s=sched.evolve.improver.timeout,
                    prompt_override=comp_prompt,
                    experience_path=exp_store.path if exp_store.path.is_file() else None,
                    playbook_text=ace_view.text or None,
                    playbook_path=ace_view.path,
                    candidate_label="composed",
                )
                comp_res = sched.improver.improve(comp_ctx)
                if comp_res.usd is not None:
                    total_usd += comp_res.usd
                    saw_usd = True
                if comp_res.tokens is not None:
                    total_tokens += comp_res.tokens
                    saw_tokens = True

                if violation := check_proxy_violation(proxy, sched, stage_label="during compose"):
                    return sched._finalize(
                        round_id, parent_round, DiffSummary(), {},
                        GateDecision(decision="cheat_detected", reason=violation),
                        improver_info, total_usd if saw_usd else None, total_tokens if saw_tokens else None,
                        time.monotonic() - t0, "", trace_rel, tracer,
                    )

                if comp_res.status == "ok":
                    comp_built = validate_commit_and_build(
                        sched,
                        round_id=round_id,
                        build_id=comp_wt_id,
                        worktree=comp_wt,
                        parent_sha=parent_sha,
                        commit_message=f"rsi: harness2 {round_id} composed",
                        effective_mutable=effective_mutable,
                        tracer=tracer,
                        label="composed",
                        checkpoint=False,
                    )
                    if comp_built.ok:
                        comp_eval = sched.runner.run_eval(
                            comp_wt_id, comp_wt, sched.adapter, sched.adapter_dir, split_name="dev", build_dir=comp_built.build_dir
                        )
                        if comp_eval.ok and comp_eval.report is not None:
                            sched.ledger.verify_or_store_case_ids("dev", [c.case_id for c in comp_eval.report.cases])
                            comp_score = comp_eval.report.scores[primary]
                            best_score = best_probe.dev_report.scores[primary]
                            tracer.emit("compose", "scored", composed_score=comp_score, best_probe_score=best_score)
                            if comp_score >= best_score:
                                selected = ProbeCandidate(
                                    label="composed",
                                    perspective="composed",
                                    sha=comp_built.cand_sha,
                                    diff=comp_built.diff_summary,
                                    summary=comp_res.summary,
                                    dev_report=comp_eval.report,
                                    probe_traces=comp_eval.probe_traces,
                                    build_dir=comp_built.build_dir,
                                    image_digest=comp_eval.image_digest,
                                    bullet_feedback=tuple((item.bullet_id, item.tag) for item in collect_feedback(comp_res)),
                                )
                            else:
                                tracer.emit("compose", "monotonic_fallback", fallback_to=best_probe.label)

            # Record discarded probes into ACE playbook memory
            for probe in probes:
                if probe.sha == selected.sha:
                    continue
                probe_score = probe.dev_report.scores[primary]
                section = "domain_insight" if probe_score >= champ_dev.scores[primary] else "failure_mode"
                sched._ace_observe(
                    RoundEvidence(
                        round_id=round_id,
                        decision="discarded",
                        reason=f"not selected; dev={probe_score:.4f}",
                        gate_stage="probe",
                        summary=f"Discarded probe {probe.label} ({probe.perspective}): {probe.summary}",
                        delta=probe_score - champ_dev.scores[primary],
                        candidate_label=probe.label,
                        section_hint=section,
                        polarity_hint="failure",
                        dev_score=probe_score,
                        algo=sched.evolve.algo,
                        evidence_refs=(str(evidence_path),),
                    )
                )
            sched._ace_hint.summary = selected.summary
            sched._ace_hint.label = selected.label
            sched._ace_hint.evidence_refs = [str(evidence_path)]
            sched._ace_hint.feedback = [
                BulletFeedback(bullet_id=bid, tag="helpful" if tag == "helpful" else "harmful")
                for bid, tag in selected.bullet_feedback
                if tag in ("helpful", "harmful")
            ]

            sel_wt = sched.state_dir / "worktrees" / f"{round_id}-{selected.label}"
            return gate_holdout_and_promote(
                sched,
                round_id=round_id,
                parent_round=parent_round,
                parent_sha=parent_sha,
                worktree=sel_wt,
                cand_sha=selected.sha,
                diff_summary=selected.diff,
                files=[],
                dev_report=selected.dev_report,
                build_dir=selected.build_dir,
                champ_dev=champ_dev,
                champ_holdout=champ_holdout,
                improver_info=improver_info,
                cost_usd=total_usd if saw_usd else None,
                cost_tokens=total_tokens if saw_tokens else None,
                wall_t0=t0,
                eval_digest=selected.image_digest,
                trace_rel=trace_rel,
                tracer=tracer,
                promote_reason=f"harness2_{selected.label}",
                exp_store=exp_store,
                exp_tag=f"Harness² ({selected.label}): {selected.summary}",
            )
    finally:
        for wt_id in created_worktrees:
            sched.repo.remove_worktree(wt_id)


