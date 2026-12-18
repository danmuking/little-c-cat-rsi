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
