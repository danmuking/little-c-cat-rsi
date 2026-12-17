from __future__ import annotations

import contextlib
import json
import os
import random
import subprocess
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rsi.algo import (
    EliteEntry,
    ExperienceStore,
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
    load_algo,
    sample_rung_subsets,
)
from rsi.contract import (
    AdapterConfig,
    CostInfo,
    DiffSummary,
    EvolveConfig,
    GateDecision,
    ImproverInfo,
    LedgerRecord,
    ScoreReportModel,
    load_adapter,
    load_evolve,
    load_security_policy,
)
from rsi.evaluate import build_evidence_bundle
from rsi.gate import evaluate_dev_gate, evaluate_holdout_gate
from rsi.hitl import InterventionStore
from rsi.improver import ImproveContext, ImproveResult, Improver, load_improver
from rsi.memory import (
    AceMemory,
    BulletFeedback,
    GeneratorView,
    RoundEvidence,
    collect_feedback,
    stage_for_decision,
)
from rsi.ledger import LedgerStore, RoundTracer
from rsi.runner import CachedRunner, create_runner
from rsi.security import PolicyProxyServer, merge_security_policies, scan_worktree_diff
from rsi.versions import ArtifactRepo


@dataclass
class _AceHint:
    summary: str = ""
    files: list[str] = field(default_factory=list)
    label: str = ""
    feedback: list[BulletFeedback] = field(default_factory=list)
    evidence_refs: list[str] = field(default_factory=list)
    gate_stage: str = ""


class Scheduler:
    """Orchestrates the 8-stage RSI round lifecycle with checkpointed crash recovery."""

    def __init__(
        self,
        adapter_dir: Path,
        *,
        state_dir: Path | None = None,
        runner: Any | None = None,
        improver: Improver | None = None,
        global_policy_path: Path | None = None,
        ace_reflector: Any | None = None,
    ) -> None:
        self.adapter_dir = adapter_dir.resolve()
        self.adapter: AdapterConfig = load_adapter(self.adapter_dir / "adapter.yaml")
        self.evolve: EvolveConfig = load_evolve(self.adapter_dir / "evolve.yaml")
        global_pol = load_security_policy(global_policy_path) if global_policy_path is not None else None
        self.security = merge_security_policies(global_pol, self.evolve.security)
        self.state_dir = (state_dir or (self.adapter_dir / ".rsi")).resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)

        self.artifact_source = (self.adapter_dir / self.adapter.artifact.root).resolve()
        self.repo = ArtifactRepo(state_dir=self.state_dir, artifact_source=self.artifact_source)
        self.ledger = LedgerStore(state_dir=self.state_dir)
        base_runner = runner if runner is not None else create_runner(self.adapter, self.state_dir)
        self.runner = (
            CachedRunner(base_runner, self.state_dir)
            if (runner is None and self.evolve.budget.eval_cache)
            else base_runner
        )
        self.improver = improver if improver is not None else load_improver(self.evolve)
        self.algo = load_algo(self.evolve.algo)
        self.interventions = InterventionStore(self.state_dir)
        self.last_stop_reason: str = "completed"
        self.ace = AceMemory(self.state_dir, self.evolve.memory.ace, reflector=ace_reflector)
        self._ace_hint = _AceHint()

        self._champ_dev_path = self.state_dir / "champion_dev_score.json"
        self._champ_holdout_path = self.state_dir / "champion_holdout_score.json"

    def _reset_ace_hint(self) -> None:
        self._ace_hint = _AceHint()

    def _ace_view(self) -> GeneratorView:
        if not self.ace.enabled:
            return GeneratorView("", None)
        return self.ace.generator_context()

    def _remember_improver(
        self,
        result: ImproveResult,
        *,
        label: str = "",
        evidence_refs: list[str] | None = None,
    ) -> None:
        if result.summary:
            self._ace_hint.summary = result.summary
        if label:
            self._ace_hint.label = label
        self._ace_hint.feedback = collect_feedback(result)
        if evidence_refs is not None:
            self._ace_hint.evidence_refs = list(evidence_refs)

    def _ace_observe(self, evidence: RoundEvidence, feedback: list[BulletFeedback] | None = None) -> None:
        if not self.ace.enabled:
            return
        try:
            self.ace.ingest(evidence, feedback or [])
        except Exception:
            return

    def _ace_record(
        self,
        round_id: str,
        gate: GateDecision,
        scores: dict[str, dict[str, float]],
        tracer: RoundTracer,
    ) -> None:
        if not self.ace.enabled or gate.decision == "baseline":
            return
        hint = self._ace_hint
        primary = self.adapter.score.primary
        dev_scores = scores.get("dev") or {}
        ho_scores = scores.get("holdout") or {}
        evidence = RoundEvidence(
            round_id=round_id,
            decision=gate.decision,
            reason=gate.reason,
            gate_stage=hint.gate_stage or stage_for_decision(gate.decision, gate.reason),
            summary=hint.summary or gate.reason,
            delta=gate.delta,
            files=tuple(hint.files),
            evidence_refs=tuple(hint.evidence_refs),
            candidate_label=hint.label,
            dev_score=dev_scores.get(primary) if isinstance(dev_scores, dict) else None,
            holdout_score=ho_scores.get(primary) if isinstance(ho_scores, dict) else None,
            algo=self.evolve.algo,
        )
        try:
            self.ace.ingest(evidence, list(hint.feedback))
        except Exception as exc:
            tracer.emit("ace", "ingest_failed", error=str(exc)[:300])

    @contextlib.contextmanager
    def _round_security_proxy(self, round_id: str) -> Iterator[PolicyProxyServer]:
        audit_path = self.state_dir / "runs" / round_id / "proxy_audit.jsonl"
        upstream = os.environ.get(self.evolve.improver.base_url_env, "") or self.evolve.improver.base_url
        api_key = os.environ.get(self.evolve.improver.api_key_env, "")
        auth_hdr = f"Bearer {api_key}" if api_key else None
        prev_proxy_url = os.environ.get("RSI_POLICY_PROXY_URL")
        with PolicyProxyServer(
            self.security.network,
            upstream_base_url=upstream or None,
            inject_auth_header=auth_hdr,
            audit_log_path=audit_path,
        ) as proxy:
            os.environ["RSI_POLICY_PROXY_URL"] = proxy.base_url
            try:
                yield proxy
            finally:
                if prev_proxy_url is None:
                    os.environ.pop("RSI_POLICY_PROXY_URL", None)
                else:
                    os.environ["RSI_POLICY_PROXY_URL"] = prev_proxy_url

    def _save_champion_scores(self, dev: ScoreReportModel, holdout: ScoreReportModel) -> None:
        for path, model in ((self._champ_dev_path, dev), (self._champ_holdout_path, holdout)):
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(model.model_dump_json(indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, path)

    def _load_champion_scores(self) -> tuple[ScoreReportModel, ScoreReportModel]:
        if not self._champ_dev_path.exists() or not self._champ_holdout_path.exists():
            raise RuntimeError("baseline scores not found; run 'rsi baseline' first")
        dev = ScoreReportModel.model_validate_json(self._champ_dev_path.read_text(encoding="utf-8"))
        holdout = ScoreReportModel.model_validate_json(self._champ_holdout_path.read_text(encoding="utf-8"))
        return dev, holdout

    def _recover_if_needed(self) -> str | None:
        self.ledger.reconcile()
        incomplete = self.ledger.get_incomplete_round()
        if incomplete is None:
            return None

        rid = incomplete.round_id
        self.runner.cleanup_round_containers(rid)
        self.repo.remove_round_worktrees(rid)

        existing = self.ledger.get_record(rid)
        if existing is not None:
            if existing.diff.sha:
                self.repo.tag_round(rid, existing.diff.sha)
                if existing.gate.decision in ("promote", "baseline"):
                    self.repo.set_champion(existing.diff.sha)
                    dev_out = self.state_dir / "runs" / rid / "out_dev" / "score.json"
                    ho_out = self.state_dir / "runs" / rid / "out_holdout" / "score.json"
                    if dev_out.exists() and ho_out.exists():
                        self._save_champion_scores(
                            ScoreReportModel.model_validate_json(dev_out.read_text(encoding="utf-8")),
                            ScoreReportModel.model_validate_json(ho_out.read_text(encoding="utf-8")),
                        )
            self.ledger.mark_checkpoint_done(rid)
            return None
        return rid

    def run_baseline(self) -> LedgerRecord:
        t0 = time.monotonic()
        seed_sha = self.repo.ensure_initialized()
        existing = self.ledger.get_record("seed")
        if existing is not None and self._champ_dev_path.exists() and self._champ_holdout_path.exists():
            return existing

        round_id = "seed"
        trace_rel = f"runs/{round_id}/trace.jsonl"
        tracer = RoundTracer(self.state_dir / trace_rel)
        wt = self.repo.create_worktree(round_id, seed_sha)
        try:
            tracer.emit("build", "start")
            build_res = self.runner.run_build(round_id, wt, self.adapter)
            if not build_res.ok:
                raise RuntimeError(f"baseline build failed (rc={build_res.exit_code}): {build_res.stderr}")

            tracer.emit("evaluate_dev", "start")
            dev_res = self.runner.run_eval(
                round_id, wt, self.adapter, self.adapter_dir, split_name="dev", build_dir=build_res.build_dir
            )
            if not dev_res.ok or dev_res.report is None:
                raise RuntimeError(f"baseline dev evaluation failed: {dev_res.reason}")
            self.ledger.verify_or_store_case_ids("dev", [c.case_id for c in dev_res.report.cases])

            tracer.emit("evaluate_holdout", "start")
            holdout_res = self.runner.run_eval(
                round_id, wt, self.adapter, self.adapter_dir, split_name="holdout", build_dir=build_res.build_dir
            )
            if not holdout_res.ok or holdout_res.report is None:
                raise RuntimeError(f"baseline holdout evaluation failed: {holdout_res.reason}")
            self.ledger.verify_or_store_case_ids("holdout", [c.case_id for c in holdout_res.report.cases])

            record = LedgerRecord(
                round=round_id,
                candidate=f"c-{seed_sha[:7]}",
                parent=seed_sha,
                algo=self.evolve.algo,
                diff=DiffSummary(files=0, added=0, removed=0, sha=seed_sha),
                scores={"dev": dev_res.report.scores, "holdout": holdout_res.report.scores},
                gate=GateDecision(decision="baseline", reason="initial_baseline", delta=0.0),
                cost=CostInfo(usd=0.0, tokens=0, wall_s=time.monotonic() - t0),
                eval_image=self.adapter.evaluate.image,
                eval_image_digest=dev_res.image_digest,
                trace=trace_rel,
            )
            self.ledger.record_round(record)
            self._save_champion_scores(dev_res.report, holdout_res.report)
            # Preserve immutable baseline score snapshots for case-level regression reports
            for p, rep in (
                (self.state_dir / "seed_dev_score.json", dev_res.report),
                (self.state_dir / "seed_holdout_score.json", holdout_res.report),
            ):
                if not p.exists():
                    p.write_text(rep.model_dump_json(indent=2) + "\n", encoding="utf-8")
            self.repo.set_champion(seed_sha)
            self.ledger.mark_checkpoint_done(round_id)
            tracer.emit("record_promote", "baseline_recorded", scores=record.scores)
            return record
        finally:
            self.repo.remove_worktree(round_id)

    def run_rounds(self, rounds: int | None = None) -> list[LedgerRecord]:
        self.repo.ensure_initialized()
        if (
            self.ledger.get_record("seed") is None
            or not self._champ_dev_path.exists()
            or not self._champ_holdout_path.exists()
        ):
            self.run_baseline()

        target_rounds = rounds if rounds is not None else self.evolve.budget.rounds
        resumed_round_id = self._recover_if_needed()
        run_t0 = time.monotonic()
        self.last_stop_reason = "rounds_reached"

        produced: list[LedgerRecord] = []
        while True:
            non_baseline = [r for r in self.ledger.list_records() if r.round != "seed"]
            if len(non_baseline) >= target_rounds:
                self.last_stop_reason = "rounds_reached"
                break
            if self.evolve.budget.max_cost_usd > 0 and self.ledger.total_cost_usd() >= self.evolve.budget.max_cost_usd:
                self.last_stop_reason = "budget_cost_exceeded"
                break
            if self.evolve.budget.max_tokens is not None and self.ledger.total_tokens() >= self.evolve.budget.max_tokens:
                self.last_stop_reason = "budget_tokens_exceeded"
                break
            if (
                self.evolve.budget.max_wall_seconds is not None
                and (time.monotonic() - run_t0) >= self.evolve.budget.max_wall_seconds
            ):
                self.last_stop_reason = "budget_wall_time_exceeded"
                break

            round_id = resumed_round_id or self.ledger.next_round_id()
            resumed_round_id = None
            if isinstance(self.algo, Harness2Algo):
                rec = self._execute_harness2_round(round_id)
            elif isinstance(self.algo, GepaAlgo):
                rec = self._execute_gepa_round(round_id)
            elif isinstance(self.algo, (SuccessiveHalvingAlgo, HyperbandAlgo)):
                rec = self._execute_hyperband_round(round_id)
            elif isinstance(self.algo, MapElitesAlgo):
                rec = self._execute_map_elites_round(round_id)
            else:
                rec = self._execute_round(round_id)
            produced.append(rec)

        return produced

    def _execute_round(self, round_id: str) -> LedgerRecord:
        t0 = time.monotonic()
        trace_rel = f"runs/{round_id}/trace.jsonl"
        tracer = RoundTracer(self.state_dir / trace_rel)
        self._reset_ace_hint()
        seed_sha = self.repo.resolve_ref("seed")

        # Stage 1: select
        records = self.ledger.list_records()
        parent_sha = self.algo.select_parent(records, seed_sha)
        parent_round = "seed"
        for r in reversed(records):
            if r.diff.sha == parent_sha:
                parent_round = r.round
                break

        self.ledger.save_checkpoint(round_id, "select", status="running", parent_ref=parent_sha)
        tracer.emit("select", "parent_selected", parent_round=parent_round, parent_sha=parent_sha)
        wt = self.repo.create_worktree(round_id, parent_sha)

        cand_sha = ""
        diff_summary = DiffSummary()
        improver_info: ImproverInfo | None = None
        cost_usd: float | None = None
        cost_tokens: int | None = None
        eval_digest = ""

        try:
            with self._round_security_proxy(round_id) as proxy:
                # Stage 2: improve
                self.ledger.save_checkpoint(round_id, "improve", parent_ref=parent_sha)
                champ_dev, champ_holdout = self._load_champion_scores()
                evidence = build_evidence_bundle(champ_dev, self.adapter, parent_round=parent_round)
                evidence_path = self.state_dir / "runs" / round_id / "evidence.json"
                evidence_path.parent.mkdir(parents=True, exist_ok=True)
                evidence_path.write_text(evidence.model_dump_json(indent=2) + "\n", encoding="utf-8")

                dev_data_path = (self.adapter_dir / self.adapter.splits.dev).resolve()
                ace_view = self._ace_view()
                effective_mutable = self.interventions.effective_mutable(list(self.adapter.mutable))
                hitl_block = self.interventions.render_prompt_block()
                ctx = ImproveContext(
                    round_id=round_id,
                    worktree=wt,
                    mutable_paths=effective_mutable,
                    evidence_path=evidence_path,
                    dev_data_path=dev_data_path if dev_data_path.exists() else None,
                    timeout_s=self.evolve.improver.timeout,
                    prompt_override=hitl_block or None,
                    experience_path=ace_view.path,
                    playbook_text=ace_view.text or None,
                    playbook_path=ace_view.path,
                )
                imp_res = self.improver.improve(ctx)
                self._remember_improver(imp_res, evidence_refs=[str(evidence_path)])
                improver_info = ImproverInfo(agent=imp_res.agent, version=imp_res.version)
                cost_usd = imp_res.usd
                cost_tokens = imp_res.tokens
                tracer.emit(
                    "improve",
                    "completed",
                    status=imp_res.status,
                    summary=imp_res.summary,
                    wall_s=imp_res.wall_s,
                    raw_output=imp_res.raw_output,
                )

                if proxy.violations and self.security.network.on_violation == "reject_round":
                    reasons = "; ".join(f"{v.method} {v.target} ({v.reason})" for v in proxy.violations[:5])
                    tracer.emit("security", "network_violation", count=len(proxy.violations), reasons=reasons)
                    return self._finalize(
                        round_id, parent_round, diff_summary, {},
                        GateDecision(decision="cheat_detected", reason=f"network policy violation: {reasons}"),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                if imp_res.status in ("no_change", "timeout", "error"):
                    decision = "timeout" if imp_res.status == "timeout" else "no_change"
                    return self._finalize(
                        round_id, parent_round, diff_summary, {}, GateDecision(decision=decision, reason=imp_res.summary),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                # Stage 3: validate (mutable boundary + HITL locks + static anti-cheat diff_guard)
                self.ledger.save_checkpoint(round_id, "validate", parent_ref=parent_sha)
                diff_check = self.repo.validate_mutable_diff(
                    wt, self.adapter.artifact.root, effective_mutable, parent_ref=parent_sha
                )
                self._ace_hint.files = list(diff_check.files)
                tracer.emit("validate", "checked", ok=diff_check.ok, files=diff_check.files, violations=diff_check.violations)

                if not diff_check.files:
                    return self._finalize(
                        round_id, parent_round, diff_summary, {}, GateDecision(decision="no_change", reason="empty patch"),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                if not diff_check.ok:
                    return self._finalize(
                        round_id, parent_round,
                        DiffSummary(files=len(diff_check.files), added=diff_check.added, removed=diff_check.removed, sha=""),
                        {},
                        GateDecision(decision="out_of_scope", reason="; ".join(diff_check.violations)),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                guard_res = scan_worktree_diff(wt, diff_check.files, self.security.diff_guard)
                if not guard_res.ok:
                    tracer.emit("security", "diff_guard_violation", violations=guard_res.violations)
                    return self._finalize(
                        round_id, parent_round,
                        DiffSummary(files=len(diff_check.files), added=diff_check.added, removed=diff_check.removed, sha=""),
                        {},
                        GateDecision(decision="cheat_detected", reason="; ".join(guard_res.violations)),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                cand_sha = self.repo.commit_candidate(wt, f"rsi: candidate {round_id}")
                diff_summary = DiffSummary(
                    files=len(diff_check.files), added=diff_check.added, removed=diff_check.removed, sha=cand_sha
                )
                self.ledger.save_checkpoint(round_id, "build", parent_ref=parent_sha, candidate_sha=cand_sha)

                # Stage 4: build
                build_res = self.runner.run_build(round_id, wt, self.adapter)
                tracer.emit("build", "completed", ok=build_res.ok, exit_code=build_res.exit_code, wall_s=build_res.wall_s)
                if not build_res.ok:
                    return self._finalize(
                        round_id, parent_round, diff_summary, {},
                        GateDecision(decision="build_failed", reason=f"build exit_code={build_res.exit_code}"),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                # Stage 5: evaluate dev
                self.ledger.save_checkpoint(round_id, "evaluate_dev", parent_ref=parent_sha, candidate_sha=cand_sha)
                dev_res = self.runner.run_eval(
                    round_id, wt, self.adapter, self.adapter_dir, split_name="dev", build_dir=build_res.build_dir
                )
                eval_digest = dev_res.image_digest
                tracer.emit("evaluate_dev", "completed", ok=dev_res.ok, reason=dev_res.reason, wall_s=dev_res.wall_s)
                if proxy.violations and self.security.network.on_violation == "reject_round":
                    reasons = "; ".join(f"{v.method} {v.target} ({v.reason})" for v in proxy.violations[:5])
                    return self._finalize(
                        round_id, parent_round, diff_summary, {},
                        GateDecision(decision="cheat_detected", reason=f"network policy violation during eval: {reasons}"),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )
                if not dev_res.ok or dev_res.report is None:
                    return self._finalize(
                        round_id, parent_round, diff_summary, {},
                        GateDecision(decision="eval_invalid", reason=dev_res.reason),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )
                self.ledger.verify_or_store_case_ids("dev", [c.case_id for c in dev_res.report.cases])

                # Stage 6: gate (dev)
                self.ledger.save_checkpoint(round_id, "gate", parent_ref=parent_sha, candidate_sha=cand_sha)
                dev_gate = evaluate_dev_gate(dev_res.report, champ_dev, self.adapter, self.evolve)
                tracer.emit("gate", "dev_decision", decision=dev_gate.decision, reason=dev_gate.reason, delta=dev_gate.delta)
                if dev_gate.decision != "promote":
                    self.repo.tag_round(round_id, cand_sha)
                    return self._finalize(
                        round_id, parent_round, diff_summary, {"dev": dev_res.report.scores}, dev_gate,
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                # Stage 7: evaluate holdout (ONLY after dev gate passes!)
                self.ledger.save_checkpoint(round_id, "evaluate_holdout", parent_ref=parent_sha, candidate_sha=cand_sha)
                holdout_res = self.runner.run_eval(
                    round_id, wt, self.adapter, self.adapter_dir, split_name="holdout", build_dir=build_res.build_dir
                )
                tracer.emit("evaluate_holdout", "completed", ok=holdout_res.ok, reason=holdout_res.reason, wall_s=holdout_res.wall_s)
                if not holdout_res.ok or holdout_res.report is None:
                    return self._finalize(
                        round_id, parent_round, diff_summary, {"dev": dev_res.report.scores},
                        GateDecision(decision="eval_invalid", reason=f"holdout: {holdout_res.reason}"),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )
                self.ledger.verify_or_store_case_ids("holdout", [c.case_id for c in holdout_res.report.cases])

                primary = self.adapter.score.primary
                holdout_gate = evaluate_holdout_gate(
                    holdout_res.report.scores[primary],
                    champ_holdout.scores[primary],
                    self.evolve.gate.holdout.accept_if,
                )
                tracer.emit("gate", "holdout_decision", decision=holdout_gate.decision, reason=holdout_gate.reason)

                scores_payload = {"dev": dev_res.report.scores, "holdout": holdout_res.report.scores}
                if holdout_gate.decision != "promote":
                    self.repo.tag_round(round_id, cand_sha)
                    return self._finalize(
                        round_id, parent_round, diff_summary, scores_payload, holdout_gate,
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                # Stage 8: record / promote
                self.ledger.save_checkpoint(round_id, "record_promote", parent_ref=parent_sha, candidate_sha=cand_sha)
                final_gate = GateDecision(
                    decision="promote",
                    reason="strict_improvement",
                    delta=dev_gate.delta,
                )
                record = self._finalize(
                    round_id, parent_round, diff_summary, scores_payload, final_gate,
                    improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    mark_done=False,
                )
                self._save_champion_scores(dev_res.report, holdout_res.report)
                self.repo.tag_round(round_id, cand_sha)
                self.repo.set_champion(cand_sha)
                self.ledger.mark_checkpoint_done(round_id)
                return record
        finally:
            self.repo.remove_worktree(round_id)

    def _finalize(
        self,
        round_id: str,
        parent_round: str,
        diff: DiffSummary,
        scores: dict[str, dict[str, float]],
        gate: GateDecision,
        improver_info: ImproverInfo | None,
        cost_usd: float | None,
        cost_tokens: int | None,
        wall_s: float,
        eval_digest: str,
        trace_rel: str,
        tracer: RoundTracer,
        *,
        mark_done: bool = True,
    ) -> LedgerRecord:
        cand_id = f"c-{diff.sha[:7]}" if diff.sha else f"c-{round_id}"
        record = LedgerRecord(
            round=round_id,
            candidate=cand_id,
            parent=parent_round,
            algo=self.evolve.algo,
            diff=diff,
            scores=scores,
            gate=gate,
            improver=improver_info,
            cost=CostInfo(usd=cost_usd, tokens=cost_tokens, wall_s=round(wall_s, 3)),
            eval_image=self.adapter.evaluate.image,
            eval_image_digest=eval_digest,
            trace=trace_rel,
        )
        self.ledger.record_round(record)
        if mark_done:
            self.ledger.mark_checkpoint_done(round_id)
        tracer.emit("record_promote", "recorded", decision=gate.decision, reason=gate.reason)
        self._ace_record(round_id, gate, scores, tracer)
        return record

    def _execute_harness2_round(self, round_id: str) -> LedgerRecord:
        assert isinstance(self.algo, Harness2Algo)
        t0 = time.monotonic()
        trace_rel = f"runs/{round_id}/trace.jsonl"
        tracer = RoundTracer(self.state_dir / trace_rel)
        self._reset_ace_hint()
        seed_sha = self.repo.resolve_ref("seed")

        records = self.ledger.list_records()
        parent_sha = self.algo.select_parent(records, seed_sha)
        parent_round = "seed"
        for r in reversed(records):
            if r.diff.sha == parent_sha:
                parent_round = r.round
                break

        self.ledger.save_checkpoint(round_id, "select", status="running", parent_ref=parent_sha)
        tracer.emit("select", "harness2_parent_selected", parent_round=parent_round, parent_sha=parent_sha)

        champ_dev, champ_holdout = self._load_champion_scores()
        primary = self.adapter.score.primary
        exp_store = ExperienceStore(
            self.state_dir / "EXPERIENCE.md",
            max_chars=self.evolve.harness2.experience_max_chars,
        )
        evidence = build_evidence_bundle(champ_dev, self.adapter, parent_round=parent_round)
        evidence_path = self.state_dir / "runs" / round_id / "evidence.json"
        evidence_path.parent.mkdir(parents=True, exist_ok=True)
        evidence_path.write_text(evidence.model_dump_json(indent=2) + "\n", encoding="utf-8")

        dev_data_path = (self.adapter_dir / self.adapter.splits.dev).resolve()
        dev_ref = dev_data_path if dev_data_path.exists() else None
        ace_view = self._ace_view()
        playbook_text = ace_view.text or None
        k = self.evolve.budget.candidates_per_round
        perspectives = self.evolve.harness2.perspectives or ["general_improvement"]

        total_usd = 0.0
        saw_usd = False
        total_tokens = 0
        saw_tokens = False
        improver_info: ImproverInfo | None = None
        probes: list[ProbeCandidate] = []
        created_worktrees: list[str] = []

        try:
            with self._round_security_proxy(round_id) as proxy:
                # Stage 2-5 (Propose + Probe × K on dev ONLY — parallel when probe_concurrency > 1)
                self.ledger.save_checkpoint(round_id, "improve", parent_ref=parent_sha)
                git_lock = threading.Lock()
                trace_lock = threading.Lock()

                # Pre-create worktrees sequentially so git metadata never races
                candidate_specs: list[tuple[int, str, str, str, Path]] = []
                for idx in range(1, k + 1):
                    label = f"cand-{idx}"
                    wt_id = f"{round_id}-{label}"
                    perspective = perspectives[(idx - 1) % len(perspectives)]
                    wt = self.repo.create_worktree(wt_id, parent_sha)
                    created_worktrees.append(wt_id)
                    candidate_specs.append((idx, label, wt_id, perspective, wt))

                def _run_probe(spec: tuple[int, str, str, str, Path]) -> tuple[int, ProbeCandidate | None, ImproverInfo | None, float | None, int | None, bool, str]:
                    idx, label, wt_id, perspective, wt = spec
                    prompt = self.algo.build_propose_prompt(
                        round_id=round_id,
                        candidate_label=label,
                        perspective=perspective,
                        mutable_paths=list(self.adapter.mutable),
                        evidence_path=evidence_path,
                        experience_path=exp_store.path if exp_store.path.is_file() else None,
                        dev_data_path=dev_ref,
                        playbook_text=playbook_text,
                    )
                    ctx = ImproveContext(
                        round_id=round_id,
                        worktree=wt,
                        mutable_paths=list(self.adapter.mutable),
                        evidence_path=evidence_path,
                        dev_data_path=dev_ref,
                        timeout_s=self.evolve.improver.timeout,
                        prompt_override=prompt,
                        experience_path=exp_store.path if exp_store.path.is_file() else None,
                        candidate_label=label,
                        playbook_text=playbook_text,
                        playbook_path=ace_view.path,
                    )
                    imp_res = self.improver.improve(ctx)
                    probe_feedback = collect_feedback(imp_res)
                    info = ImproverInfo(agent=imp_res.agent, version=imp_res.version)
                    with trace_lock:
                        tracer.emit("propose", "completed", label=label, perspective=perspective, status=imp_res.status, summary=imp_res.summary)

                    if proxy.violations and self.security.network.on_violation == "reject_round":
                        reasons = "; ".join(f"{v.method} {v.target} ({v.reason})" for v in proxy.violations[:5])
                        return idx, None, info, imp_res.usd, imp_res.tokens, True, f"network policy violation: {reasons}"

                    if imp_res.status != "ok":
                        decision = "timeout" if imp_res.status == "timeout" else "no_change"
                        self._ace_observe(
                            RoundEvidence(
                                round_id=round_id,
                                decision=decision,
                                reason=imp_res.summary,
                                gate_stage=stage_for_decision(decision, imp_res.summary),
                                summary=imp_res.summary,
                                evidence_refs=(str(evidence_path),),
                                candidate_label=label,
                                algo=self.evolve.algo,
                            ),
                            probe_feedback,
                        )
                        return idx, None, info, imp_res.usd, imp_res.tokens, False, ""

                    with git_lock:
                        diff_check = self.repo.validate_mutable_diff(
                            wt, self.adapter.artifact.root, self.adapter.mutable, parent_ref=parent_sha
                        )
                    if not diff_check.ok or not diff_check.files:
                        with trace_lock:
                            tracer.emit("validate", "probe_rejected", label=label, ok=diff_check.ok, violations=diff_check.violations)
                        decision = "no_change" if not diff_check.files else "out_of_scope"
                        reason = "empty patch" if not diff_check.files else "; ".join(diff_check.violations)
                        self._ace_observe(
                            RoundEvidence(
                                round_id=round_id,
                                decision=decision,
                                reason=reason,
                                gate_stage=stage_for_decision(decision, reason),
                                summary=imp_res.summary,
                                files=tuple(diff_check.files),
                                evidence_refs=(str(evidence_path),),
                                candidate_label=label,
                                algo=self.evolve.algo,
                            ),
                            probe_feedback,
                        )
                        return idx, None, info, imp_res.usd, imp_res.tokens, False, ""

                    guard_res = scan_worktree_diff(wt, diff_check.files, self.security.diff_guard)
                    if not guard_res.ok:
                        with trace_lock:
                            tracer.emit("security", "probe_diff_guard_violation", label=label, violations=guard_res.violations)
                        self._ace_observe(
                            RoundEvidence(
                                round_id=round_id,
                                decision="cheat_detected",
                                reason="; ".join(guard_res.violations),
                                gate_stage="security",
                                summary=imp_res.summary,
                                files=tuple(diff_check.files),
                                evidence_refs=(str(evidence_path),),
                                candidate_label=label,
                                algo=self.evolve.algo,
                            ),
                            probe_feedback,
                        )
                        return idx, None, info, imp_res.usd, imp_res.tokens, False, ""

                    with git_lock:
                        cand_sha = self.repo.commit_candidate(wt, f"rsi: harness2 {round_id} {label}")
                    diff_summary = DiffSummary(
                        files=len(diff_check.files), added=diff_check.added, removed=diff_check.removed, sha=cand_sha
                    )

                    build_res = self.runner.run_build(wt_id, wt, self.adapter)
                    if not build_res.ok:
                        with trace_lock:
                            tracer.emit("build", "probe_failed", label=label, exit_code=build_res.exit_code)
                        self._ace_observe(
                            RoundEvidence(
                                round_id=round_id,
                                decision="build_failed",
                                reason=f"build exit_code={build_res.exit_code}",
                                gate_stage="build",
                                summary=imp_res.summary,
                                files=tuple(diff_check.files),
                                evidence_refs=(str(evidence_path),),
                                candidate_label=label,
                                algo=self.evolve.algo,
                            ),
                            probe_feedback,
                        )
                        return idx, None, info, imp_res.usd, imp_res.tokens, False, ""

                    dev_res = self.runner.run_eval(
                        wt_id, wt, self.adapter, self.adapter_dir, split_name="dev", build_dir=build_res.build_dir
                    )
                    if proxy.violations and self.security.network.on_violation == "reject_round":
                        reasons = "; ".join(f"{v.method} {v.target} ({v.reason})" for v in proxy.violations[:5])
                        return idx, None, info, imp_res.usd, imp_res.tokens, True, f"network policy violation during probe: {reasons}"
                    if not dev_res.ok or dev_res.report is None:
                        with trace_lock:
                            tracer.emit("probe", "eval_invalid", label=label, reason=dev_res.reason)
                        self._ace_observe(
                            RoundEvidence(
                                round_id=round_id,
                                decision="eval_invalid",
                                reason=dev_res.reason,
                                gate_stage="evaluate",
                                summary=imp_res.summary,
                                files=tuple(diff_check.files),
                                evidence_refs=(str(evidence_path),),
                                candidate_label=label,
                                algo=self.evolve.algo,
                            ),
                            probe_feedback,
                        )
                        return idx, None, info, imp_res.usd, imp_res.tokens, False, ""

                    with git_lock:
                        self.ledger.verify_or_store_case_ids("dev", [c.case_id for c in dev_res.report.cases])

                    cand = ProbeCandidate(
                        label=label,
                        perspective=perspective,
                        sha=cand_sha,
                        diff=diff_summary,
                        summary=imp_res.summary,
                        dev_report=dev_res.report,
                        probe_traces=dev_res.probe_traces,
                        build_dir=build_res.build_dir,
                        image_digest=dev_res.image_digest,
                        bullet_feedback=tuple((item.bullet_id, item.tag) for item in probe_feedback),
                    )
                    with trace_lock:
                        tracer.emit("probe", "scored", label=label, dev_score=dev_res.report.scores[primary])
                    return idx, cand, info, imp_res.usd, imp_res.tokens, False, ""

                workers = min(k, max(1, self.evolve.harness2.probe_concurrency))
                if workers > 1:
                    with ThreadPoolExecutor(max_workers=workers) as pool:
                        results = list(pool.map(_run_probe, candidate_specs))
                else:
                    results = [_run_probe(sp) for sp in candidate_specs]

                results.sort(key=lambda r: r[0])
                cheat_reason = ""
                for _idx, cand, info, usd_v, tok_v, is_cheat, c_reason in results:
                    if info is not None:
                        improver_info = info
                    if usd_v is not None:
                        total_usd += usd_v
                        saw_usd = True
                    if tok_v is not None:
                        total_tokens += tok_v
                        saw_tokens = True
                    if is_cheat and not cheat_reason:
                        cheat_reason = c_reason
                    if cand is not None:
                        probes.append(cand)

                if cheat_reason:
                    return self._finalize(
                        round_id, parent_round, DiffSummary(), {},
                        GateDecision(decision="cheat_detected", reason=cheat_reason),
                        improver_info, total_usd if saw_usd else None, total_tokens if saw_tokens else None,
                        time.monotonic() - t0, "", trace_rel, tracer,
                    )

                if not probes:
                    return self._finalize(
                        round_id, parent_round, DiffSummary(), {},
                        GateDecision(decision="no_change", reason="harness2: no valid probe candidates"),
                        improver_info, total_usd if saw_usd else None, total_tokens if saw_tokens else None,
                        time.monotonic() - t0, "", trace_rel, tracer,
                    )

                best_probe = max(probes, key=lambda p: p.dev_report.scores[primary])
                selected = best_probe

                # Compose stage (contrastive synthesis when >= 2 valid probes)
                if len(probes) >= 2 and self.evolve.harness2.compose:
                    self.ledger.save_checkpoint(round_id, "compose", parent_ref=parent_sha)
                    compose_ev_path = self.algo.write_compose_evidence(
                        self.state_dir / "runs" / round_id / "compose_evidence.json",
                        round_id=round_id,
                        primary_metric=primary,
                        champion_score=champ_dev.scores[primary],
                        probes=probes,
                    )
                    comp_wt_id = f"{round_id}-composed"
                    comp_wt = self.repo.create_worktree(comp_wt_id, parent_sha)
                    created_worktrees.append(comp_wt_id)

                    comp_prompt = self.algo.build_compose_prompt(
                        round_id=round_id,
                        mutable_paths=list(self.adapter.mutable),
                        compose_evidence_path=compose_ev_path,
                        experience_path=exp_store.path if exp_store.path.is_file() else None,
                        playbook_text=playbook_text,
                    )
                    comp_ctx = ImproveContext(
                        round_id=round_id,
                        worktree=comp_wt,
                        mutable_paths=list(self.adapter.mutable),
                        evidence_path=compose_ev_path,
                        dev_data_path=dev_ref,
                        timeout_s=self.evolve.improver.timeout,
                        prompt_override=comp_prompt,
                        experience_path=exp_store.path if exp_store.path.is_file() else None,
                        candidate_label="composed",
                        playbook_text=playbook_text,
                        playbook_path=ace_view.path,
                    )
                    comp_res = self.improver.improve(comp_ctx)
                    if comp_res.usd is not None:
                        total_usd += comp_res.usd
                        saw_usd = True
                    if comp_res.tokens is not None:
                        total_tokens += comp_res.tokens
                        saw_tokens = True

                    if comp_res.status == "ok":
                        comp_diff = self.repo.validate_mutable_diff(
                            comp_wt, self.adapter.artifact.root, self.adapter.mutable, parent_ref=parent_sha
                        )
                        comp_guard = scan_worktree_diff(comp_wt, comp_diff.files, self.security.diff_guard) if comp_diff.ok else None
                        if comp_diff.ok and comp_diff.files and comp_guard is not None and comp_guard.ok:
                            comp_sha = self.repo.commit_candidate(comp_wt, f"rsi: harness2 {round_id} composed")
                            comp_build = self.runner.run_build(comp_wt_id, comp_wt, self.adapter)
                            if comp_build.ok:
                                comp_eval = self.runner.run_eval(
                                    comp_wt_id, comp_wt, self.adapter, self.adapter_dir, split_name="dev", build_dir=comp_build.build_dir
                                )
                                if comp_eval.ok and comp_eval.report is not None:
                                    self.ledger.verify_or_store_case_ids("dev", [c.case_id for c in comp_eval.report.cases])
                                    comp_score = comp_eval.report.scores[primary]
                                    best_score = best_probe.dev_report.scores[primary]
                                    tracer.emit("compose", "scored", composed_score=comp_score, best_probe_score=best_score)
                                    if comp_score >= best_score:
                                        selected = ProbeCandidate(
                                            label="composed",
                                            perspective="composed",
                                            sha=comp_sha,
                                            diff=DiffSummary(
                                                files=len(comp_diff.files),
                                                added=comp_diff.added,
                                                removed=comp_diff.removed,
                                                sha=comp_sha,
                                            ),
                                            summary=comp_res.summary,
                                            dev_report=comp_eval.report,
                                            probe_traces=comp_eval.probe_traces,
                                            build_dir=comp_build.build_dir,
                                            image_digest=comp_eval.image_digest,
                                            bullet_feedback=tuple((item.bullet_id, item.tag) for item in collect_feedback(comp_res)),
                                        )
                                    else:
                                        tracer.emit("compose", "monotonic_fallback", fallback_to=best_probe.label)

                for probe in probes:
                    if probe.sha == selected.sha:
                        continue
                    probe_score = probe.dev_report.scores[primary]
                    section = "domain_insight" if probe_score >= champ_dev.scores[primary] else "failure_mode"
                    self._ace_observe(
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
                            algo=self.evolve.algo,
                            evidence_refs=(str(evidence_path),),
                        )
                    )
                self._ace_hint.summary = selected.summary
                self._ace_hint.label = selected.label
                self._ace_hint.evidence_refs = [str(evidence_path)]
                self._ace_hint.feedback = [
                    BulletFeedback(bullet_id=bullet_id, tag="helpful" if tag == "helpful" else "harmful")
                    for bullet_id, tag in selected.bullet_feedback
                    if tag in ("helpful", "harmful")
                ]

                # Stage 6: dev gate
                self.ledger.save_checkpoint(round_id, "gate", parent_ref=parent_sha, candidate_sha=selected.sha)
                dev_gate = evaluate_dev_gate(selected.dev_report, champ_dev, self.adapter, self.evolve)
                tracer.emit("gate", "dev_decision", selected=selected.label, decision=dev_gate.decision, delta=dev_gate.delta)
                if dev_gate.decision != "promote":
                    self.repo.tag_round(round_id, selected.sha)
                    return self._finalize(
                        round_id, parent_round, selected.diff, {"dev": selected.dev_report.scores}, dev_gate,
                        improver_info, total_usd if saw_usd else None, total_tokens if saw_tokens else None,
                        time.monotonic() - t0, selected.image_digest, trace_rel, tracer,
                    )

                # Stage 7: evaluate holdout (ONLY after dev gate passes!)
                self.ledger.save_checkpoint(round_id, "evaluate_holdout", parent_ref=parent_sha, candidate_sha=selected.sha)
                sel_wt_id = f"{round_id}-{selected.label}"
                sel_wt = self.state_dir / "worktrees" / sel_wt_id
                holdout_res = self.runner.run_eval(
                    round_id, sel_wt, self.adapter, self.adapter_dir, split_name="holdout", build_dir=selected.build_dir
                )
                if not holdout_res.ok or holdout_res.report is None:
                    return self._finalize(
                        round_id, parent_round, selected.diff, {"dev": selected.dev_report.scores},
                        GateDecision(decision="eval_invalid", reason=f"holdout: {holdout_res.reason}"),
                        improver_info, total_usd if saw_usd else None, total_tokens if saw_tokens else None,
                        time.monotonic() - t0, selected.image_digest, trace_rel, tracer,
                    )
                self.ledger.verify_or_store_case_ids("holdout", [c.case_id for c in holdout_res.report.cases])

                holdout_gate = evaluate_holdout_gate(
                    holdout_res.report.scores[primary],
                    champ_holdout.scores[primary],
                    self.evolve.gate.holdout.accept_if,
                )
                scores_payload = {"dev": selected.dev_report.scores, "holdout": holdout_res.report.scores}
                if holdout_gate.decision != "promote":
                    self.repo.tag_round(round_id, selected.sha)
                    exp_store.append_lesson(
                        round_id=round_id,
                        decision="overfit",
                        delta=dev_gate.delta,
                        summary=f"Avoid overfit ({selected.label}): {selected.summary}",
                    )
                    return self._finalize(
                        round_id, parent_round, selected.diff, scores_payload, holdout_gate,
                        improver_info, total_usd if saw_usd else None, total_tokens if saw_tokens else None,
                        time.monotonic() - t0, selected.image_digest, trace_rel, tracer,
                    )

                # Stage 8: record / promote + Experience Extraction
                self.ledger.save_checkpoint(round_id, "record_promote", parent_ref=parent_sha, candidate_sha=selected.sha)
                # Materialize canonical round out_dev/score.json so crash recovery and `rsi promote` stay synced
                canon_dev_dir = self.state_dir / "runs" / round_id / "out_dev"
                canon_dev_dir.mkdir(parents=True, exist_ok=True)
                canon_dev_tmp = canon_dev_dir / "score.json.tmp"
                canon_dev_tmp.write_text(selected.dev_report.model_dump_json(indent=2) + "\n", encoding="utf-8")
                os.replace(canon_dev_tmp, canon_dev_dir / "score.json")

                final_gate = GateDecision(decision="promote", reason=f"harness2_{selected.label}", delta=dev_gate.delta)
                record = self._finalize(
                    round_id, parent_round, selected.diff, scores_payload, final_gate,
                    improver_info, total_usd if saw_usd else None, total_tokens if saw_tokens else None,
                    time.monotonic() - t0, selected.image_digest, trace_rel, tracer,
                    mark_done=False,
                )
                self._save_champion_scores(selected.dev_report, holdout_res.report)
                self.repo.tag_round(round_id, selected.sha)
                self.repo.set_champion(selected.sha)
                exp_store.append_lesson(
                    round_id=round_id,
                    decision="promote",
                    delta=dev_gate.delta,
                    summary=f"Promoted ({selected.label}): {selected.summary}",
                )
                self.ledger.mark_checkpoint_done(round_id)
                return record
        finally:
            for wt_id in created_worktrees:
                self.repo.remove_worktree(wt_id)
    def _execute_gepa_round(self, round_id: str) -> LedgerRecord:
        assert isinstance(self.algo, GepaAlgo)
        t0 = time.monotonic()
        trace_rel = f"runs/{round_id}/trace.jsonl"
        tracer = RoundTracer(self.state_dir / trace_rel)
        self._reset_ace_hint()
        seed_sha = self.repo.resolve_ref("seed")

        champ_dev, champ_holdout = self._load_champion_scores()
        primary = self.adapter.score.primary
        gepa_cfg = self.evolve.gepa
        exp_store = ExperienceStore(
            self.state_dir / "EXPERIENCE.md",
            max_chars=self.evolve.harness2.experience_max_chars,
        )
        pool = ParetoPool(self.state_dir / "gepa_pool.json")
        if len(pool) == 0:
            pool.add(
                ParetoEntry(
                    round_id="seed",
                    sha=seed_sha,
                    aggregate_score=champ_dev.scores[primary],
                    per_slice_scores=extract_slice_scores(champ_dev, primary, frontier_by=gepa_cfg.frontier_by),
                    summary="initial baseline",
                )
            )

        # Deterministic per-round seed derived from round_id + gepa_cfg.seed
        round_num = int(round_id.split("-")[-1]) if round_id.split("-")[-1].isdigit() else len(self.ledger.list_records())
        round_seed = gepa_cfg.seed + round_num * 997
        rng = random.Random(round_seed)

        crossover_pair = pool.select_crossover_pair(seed=round_seed) if rng.random() < gepa_cfg.merge_prob else None
        if crossover_pair is not None:
            parent_a, parent_b = crossover_pair
            parent = parent_a
            mode = "crossover"
        else:
            parent_a, parent_b = None, None
            parent = pool.select_parent(seed=round_seed)
            mode = "reflective_mutation"

        self.ledger.save_checkpoint(round_id, "select", status="running", parent_ref=parent.sha)
        tracer.emit(
            "select",
            "gepa_selected",
            mode=mode,
            parent_round=parent.round_id,
            parent_b=parent_b.round_id if parent_b else None,
            frontier_size=len(pool.frontier()),
        )

        wt = self.repo.create_worktree(round_id, parent.sha)
        diff_summary = DiffSummary()
        improver_info: ImproverInfo | None = None
        cost_usd: float | None = None
        cost_tokens: int | None = None
        eval_digest = ""

        try:
            with self._round_security_proxy(round_id) as proxy:
                self.ledger.save_checkpoint(round_id, "improve", parent_ref=parent.sha)
                dev_data_path = (self.adapter_dir / self.adapter.splits.dev).resolve()
                dev_ref = dev_data_path if dev_data_path.exists() else None

                minibatch_ids: list[str] = []
                parent_dev_report = champ_dev
                ace_view = self._ace_view()
                playbook_text = ace_view.text or None
                if mode == "crossover" and parent_a is not None and parent_b is not None:
                    diff_proc = subprocess.run(
                        ["git", "--git-dir", str(self.repo.git_dir), "diff", parent_a.sha, parent_b.sha],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    ev_path = self.algo.write_crossover_evidence(
                        self.state_dir / "runs" / round_id / "gepa_crossover.json",
                        round_id=round_id,
                        parent_a=parent_a,
                        parent_b=parent_b,
                        diff_b_vs_a=diff_proc.stdout,
                    )
                    prompt = self.algo.build_crossover_prompt(
                        round_id=round_id,
                        parent_a=parent_a,
                        parent_b=parent_b,
                        mutable_paths=list(self.adapter.mutable),
                        crossover_evidence_path=ev_path,
                        playbook_text=playbook_text,
                    )
                else:
                    parent_dev_file = self.state_dir / "runs" / parent.round_id / "out_dev" / "score.json"
                    parent_dev_report = (
                        ScoreReportModel.model_validate_json(parent_dev_file.read_text(encoding="utf-8"))
                        if parent_dev_file.is_file()
                        else champ_dev
                    )
                    ev_path, minibatch_ids = self.algo.write_minibatch_reflection_evidence(
                        self.state_dir / "runs" / round_id / "gepa_reflection.json",
                        round_id=round_id,
                        parent=parent,
                        dev_report=parent_dev_report,
                        primary_metric=primary,
                        minibatch_size=gepa_cfg.minibatch_size,
                        seed=round_seed,
                    )
                    prompt = self.algo.build_reflection_prompt(
                        round_id=round_id,
                        parent=parent,
                        mutable_paths=list(self.adapter.mutable),
                        evidence_path=ev_path,
                        dev_data_path=dev_ref,
                        experience_path=exp_store.path if exp_store.path.is_file() else None,
                        playbook_text=playbook_text,
                    )

                ctx = ImproveContext(
                    round_id=round_id,
                    worktree=wt,
                    mutable_paths=list(self.adapter.mutable),
                    evidence_path=ev_path,
                    dev_data_path=dev_ref,
                    timeout_s=self.evolve.improver.timeout,
                    prompt_override=prompt,
                    experience_path=exp_store.path if exp_store.path.is_file() else None,
                    candidate_label=mode,
                    playbook_text=playbook_text,
                    playbook_path=ace_view.path,
                )
                imp_res = self.improver.improve(ctx)
                self._remember_improver(imp_res, label=mode, evidence_refs=[str(ev_path)])
                improver_info = ImproverInfo(agent=imp_res.agent, version=imp_res.version)
                cost_usd = imp_res.usd
                cost_tokens = imp_res.tokens
                tracer.emit("improve", "completed", mode=mode, status=imp_res.status, summary=imp_res.summary)

                if proxy.violations and self.security.network.on_violation == "reject_round":
                    reasons = "; ".join(f"{v.method} {v.target} ({v.reason})" for v in proxy.violations[:5])
                    return self._finalize(
                        round_id, parent.round_id, diff_summary, {},
                        GateDecision(decision="cheat_detected", reason=f"network policy violation: {reasons}"),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                if imp_res.status in ("no_change", "timeout", "error"):
                    decision = "timeout" if imp_res.status == "timeout" else "no_change"
                    return self._finalize(
                        round_id, parent.round_id, diff_summary, {},
                        GateDecision(decision=decision, reason=imp_res.summary),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                # Stage 3: validate (mutable boundary + diff_guard)
                self.ledger.save_checkpoint(round_id, "validate", parent_ref=parent.sha)
                diff_check = self.repo.validate_mutable_diff(
                    wt, self.adapter.artifact.root, self.adapter.mutable, parent_ref=parent.sha
                )
                self._ace_hint.files = list(diff_check.files)
                if not diff_check.files:
                    return self._finalize(
                        round_id, parent.round_id, diff_summary, {},
                        GateDecision(decision="no_change", reason="empty patch"),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )
                if not diff_check.ok:
                    return self._finalize(
                        round_id, parent.round_id,
                        DiffSummary(files=len(diff_check.files), added=diff_check.added, removed=diff_check.removed, sha=""),
                        {},
                        GateDecision(decision="out_of_scope", reason="; ".join(diff_check.violations)),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )
                guard_res = scan_worktree_diff(wt, diff_check.files, self.security.diff_guard)
                if not guard_res.ok:
                    return self._finalize(
                        round_id, parent.round_id,
                        DiffSummary(files=len(diff_check.files), added=diff_check.added, removed=diff_check.removed, sha=""),
                        {},
                        GateDecision(decision="cheat_detected", reason="; ".join(guard_res.violations)),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                cand_sha = self.repo.commit_candidate(wt, f"rsi: gepa {mode} {round_id}")
                diff_summary = DiffSummary(
                    files=len(diff_check.files), added=diff_check.added, removed=diff_check.removed, sha=cand_sha
                )

                # Stage 4: build
                self.ledger.save_checkpoint(round_id, "build", parent_ref=parent.sha, candidate_sha=cand_sha)
                build_res = self.runner.run_build(round_id, wt, self.adapter)
                if not build_res.ok:
                    return self._finalize(
                        round_id, parent.round_id, diff_summary, {},
                        GateDecision(decision="build_failed", reason=f"build exit_code={build_res.exit_code}"),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                # Stage 5a: optional GEPA two-stage minibatch fast screening
                if gepa_cfg.minibatch_eval and minibatch_ids:
                    mb_res = self.runner.run_eval(
                        round_id,
                        wt,
                        self.adapter,
                        self.adapter_dir,
                        split_name="dev",
                        build_dir=build_res.build_dir,
                        subset_ids=minibatch_ids,
                    )
                    if proxy.violations and self.security.network.on_violation == "reject_round":
                        reasons = "; ".join(f"{v.method} {v.target} ({v.reason})" for v in proxy.violations[:5])
                        return self._finalize(
                            round_id, parent.round_id, diff_summary, {},
                            GateDecision(decision="cheat_detected", reason=f"network policy violation during minibatch: {reasons}"),
                            improver_info, cost_usd, cost_tokens, time.monotonic() - t0, mb_res.image_digest, trace_rel, tracer,
                        )
                    if not mb_res.ok or mb_res.report is None:
                        return self._finalize(
                            round_id, parent.round_id, diff_summary, {},
                            GateDecision(decision="eval_invalid", reason=f"minibatch: {mb_res.reason}"),
                            improver_info, cost_usd, cost_tokens, time.monotonic() - t0, mb_res.image_digest, trace_rel, tracer,
                        )
                    parent_by_id = {c.case_id: c.scores[primary] for c in parent_dev_report.cases}
                    parent_mb_vals = [parent_by_id[cid] for cid in minibatch_ids if cid in parent_by_id]
                    parent_mb_avg = sum(parent_mb_vals) / len(parent_mb_vals) if parent_mb_vals else parent.aggregate_score
                    cand_mb_score = mb_res.report.scores[primary]
                    tracer.emit("gepa", "minibatch_screened", cand=cand_mb_score, parent=parent_mb_avg, size=len(minibatch_ids))
                    if cand_mb_score <= parent_mb_avg:
                        self.repo.tag_round(round_id, cand_sha)
                        self._ace_hint.gate_stage = "minibatch"
                        return self._finalize(
                            round_id, parent.round_id, diff_summary, {"dev_minibatch": mb_res.report.scores},
                            GateDecision(
                                decision="reject",
                                reason=f"gepa minibatch screening {cand_mb_score:.4f} <= parent {parent_mb_avg:.4f}",
                                delta=cand_mb_score - parent_mb_avg,
                            ),
                            improver_info, cost_usd, cost_tokens, time.monotonic() - t0, mb_res.image_digest, trace_rel, tracer,
                        )

                # Stage 5b: evaluate full dev
                self.ledger.save_checkpoint(round_id, "evaluate_dev", parent_ref=parent.sha, candidate_sha=cand_sha)
                dev_res = self.runner.run_eval(
                    round_id, wt, self.adapter, self.adapter_dir, split_name="dev", build_dir=build_res.build_dir
                )
                eval_digest = dev_res.image_digest
                if proxy.violations and self.security.network.on_violation == "reject_round":
                    reasons = "; ".join(f"{v.method} {v.target} ({v.reason})" for v in proxy.violations[:5])
                    return self._finalize(
                        round_id, parent.round_id, diff_summary, {},
                        GateDecision(decision="cheat_detected", reason=f"network policy violation during eval: {reasons}"),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )
                if not dev_res.ok or dev_res.report is None:
                    return self._finalize(
                        round_id, parent.round_id, diff_summary, {},
                        GateDecision(decision="eval_invalid", reason=dev_res.reason),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )
                self.ledger.verify_or_store_case_ids("dev", [c.case_id for c in dev_res.report.cases])

                # Admit to ParetoPool if candidate reaches the Pareto frontier on any slice!
                admitted = pool.add(
                    ParetoEntry(
                        round_id=round_id,
                        sha=cand_sha,
                        aggregate_score=dev_res.report.scores[primary],
                        per_slice_scores=extract_slice_scores(dev_res.report, primary, frontier_by=gepa_cfg.frontier_by),
                        summary=imp_res.summary,
                    )
                )
                tracer.emit("gepa", "pareto_check", admitted=admitted, frontier_size=len(pool.frontier()))
                self.repo.tag_round(round_id, cand_sha)

                # Stage 6: global dev gate (holdout ONLY runs if global champion is beaten!)
                self.ledger.save_checkpoint(round_id, "gate", parent_ref=parent.sha, candidate_sha=cand_sha)
                dev_gate = evaluate_dev_gate(dev_res.report, champ_dev, self.adapter, self.evolve)
                if dev_gate.decision != "promote":
                    return self._finalize(
                        round_id, parent.round_id, diff_summary, {"dev": dev_res.report.scores}, dev_gate,
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                # Stage 7: evaluate holdout
                self.ledger.save_checkpoint(round_id, "evaluate_holdout", parent_ref=parent.sha, candidate_sha=cand_sha)
                holdout_res = self.runner.run_eval(
                    round_id, wt, self.adapter, self.adapter_dir, split_name="holdout", build_dir=build_res.build_dir
                )
                if not holdout_res.ok or holdout_res.report is None:
                    return self._finalize(
                        round_id, parent.round_id, diff_summary, {"dev": dev_res.report.scores},
                        GateDecision(decision="eval_invalid", reason=f"holdout: {holdout_res.reason}"),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )
                self.ledger.verify_or_store_case_ids("holdout", [c.case_id for c in holdout_res.report.cases])

                holdout_gate = evaluate_holdout_gate(
                    holdout_res.report.scores[primary],
                    champ_holdout.scores[primary],
                    self.evolve.gate.holdout.accept_if,
                )
                scores_payload = {"dev": dev_res.report.scores, "holdout": holdout_res.report.scores}
                if holdout_gate.decision != "promote":
                    exp_store.append_lesson(
                        round_id=round_id,
                        decision="overfit",
                        delta=dev_gate.delta,
                        summary=f"GEPA ({mode}) overfit: {imp_res.summary}",
                        files=diff_check.files,
                    )
                    return self._finalize(
                        round_id, parent.round_id, diff_summary, scores_payload, holdout_gate,
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                # Stage 8: record / promote + EXPERIENCE.md
                self.ledger.save_checkpoint(round_id, "record_promote", parent_ref=parent.sha, candidate_sha=cand_sha)
                final_gate = GateDecision(decision="promote", reason=f"gepa_{mode}", delta=dev_gate.delta)
                record = self._finalize(
                    round_id, parent.round_id, diff_summary, scores_payload, final_gate,
                    improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    mark_done=False,
                )
                self._save_champion_scores(dev_res.report, holdout_res.report)
                self.repo.set_champion(cand_sha)
                exp_store.append_lesson(
                    round_id=round_id,
                    decision="promote",
                    delta=dev_gate.delta,
                    summary=f"GEPA ({mode}) promoted: {imp_res.summary}",
                    files=diff_check.files,
                )
                self.ledger.mark_checkpoint_done(round_id)
                return record
        finally:
            self.repo.remove_worktree(round_id)

    def _execute_hyperband_round(self, round_id: str) -> LedgerRecord:
        assert isinstance(self.algo, (SuccessiveHalvingAlgo, HyperbandAlgo))
        t0 = time.monotonic()
        trace_rel = f"runs/{round_id}/trace.jsonl"
        tracer = RoundTracer(self.state_dir / trace_rel)
        seed_sha = self.repo.resolve_ref("seed")
        primary = self.adapter.score.primary
        hb_cfg = self.evolve.hyperband

        records = self.ledger.list_records()
        non_base_count = sum(1 for r in records if r.round != "seed")
        parent_sha = self.algo.select_parent(records, seed_sha)
        parent_round = "seed"
        for r in reversed(records):
            if r.diff.sha == parent_sha:
                parent_round = r.round
                break

        bracket = self.algo.select_bracket(hb_cfg, non_base_count)
        champ_dev, champ_holdout = self._load_champion_scores()
        rung_subsets = sample_rung_subsets(
            champ_dev,
            bracket.rung_fractions,
            seed=hb_cfg.seed + non_base_count,
        )

        self.ledger.save_checkpoint(round_id, "select", status="running", parent_ref=parent_sha)
        tracer.emit(
            "select",
            "hyperband_bracket_selected",
            algo=self.algo.name,
            parent_round=parent_round,
            parent_sha=parent_sha,
            bracket=bracket.bracket_index,
            initial_candidates=bracket.initial_candidates,
            rung_fractions=list(bracket.rung_fractions),
            rung_survivors=list(bracket.rung_survivors),
        )

        run_dir = self.state_dir / "runs" / round_id
        run_dir.mkdir(parents=True, exist_ok=True)
        evidence = build_evidence_bundle(champ_dev, self.adapter, parent_round=parent_round)
        evidence_path = run_dir / "evidence.json"
        evidence_path.write_text(evidence.model_dump_json(indent=2) + "\n", encoding="utf-8")
        exp_store = ExperienceStore(self.state_dir / "EXPERIENCE.md", max_chars=self.evolve.harness2.experience_max_chars)
        dev_data_path = (self.adapter_dir / self.adapter.splits.dev).resolve()
        dev_ref = dev_data_path if dev_data_path.exists() else None

        created_worktrees: list[str] = []
        total_cost_usd: float | None = None
        total_cost_tokens: int | None = None
        last_improver_info: ImproverInfo | None = None

        def _add_cost(usd: float | None, tokens: int | None) -> None:
            nonlocal total_cost_usd, total_cost_tokens
            if usd is not None:
                total_cost_usd = (total_cost_usd or 0.0) + usd
            if tokens is not None:
                total_cost_tokens = (total_cost_tokens or 0) + tokens

        try:
            with self._round_security_proxy(round_id) as proxy:
                self.ledger.save_checkpoint(round_id, "improve", parent_ref=parent_sha)
                git_lock = threading.Lock()
                trace_lock = threading.Lock()
                perspectives = hb_cfg.perspectives or ["general_improvement"]

                cand_specs: list[tuple[int, str, str, str, Path]] = []
                for idx in range(1, bracket.initial_candidates + 1):
                    label = f"cand-{idx}"
                    wt_id = f"{round_id}-{label}"
                    perspective = perspectives[(idx - 1) % len(perspectives)]
                    wt = self.repo.create_worktree(wt_id, parent_sha)
                    created_worktrees.append(wt_id)
                    cand_specs.append((idx, label, wt_id, perspective, wt))

                def _prepare_candidate(
                    spec: tuple[int, str, str, str, Path],
                ) -> tuple[int, dict[str, Any] | None, ImproverInfo | None, float | None, int | None, bool, str]:
                    idx, label, wt_id, perspective, wt = spec
                    prompt = self.algo.build_propose_prompt(
                        round_id=round_id,
                        candidate_label=label,
                        perspective=perspective,
                        bracket=bracket,
                        mutable_paths=list(self.adapter.mutable),
                        evidence_path=evidence_path,
                        experience_path=exp_store.path if exp_store.path.is_file() else None,
                        dev_data_path=dev_ref,
                    )
                    ctx = ImproveContext(
                        round_id=round_id,
                        worktree=wt,
                        mutable_paths=list(self.adapter.mutable),
                        evidence_path=evidence_path,
                        dev_data_path=dev_ref,
                        timeout_s=self.evolve.improver.timeout,
                        prompt_override=prompt,
                        experience_path=exp_store.path if exp_store.path.is_file() else None,
                        candidate_label=label,
                    )
                    imp_res = self.improver.improve(ctx)
                    info = ImproverInfo(agent=imp_res.agent, version=imp_res.version)
                    with trace_lock:
                        tracer.emit("propose", "completed", label=label, perspective=perspective, status=imp_res.status, summary=imp_res.summary)

                    if proxy.violations and self.security.network.on_violation == "reject_round":
                        reasons = "; ".join(f"{v.method} {v.target} ({v.reason})" for v in proxy.violations[:5])
                        return idx, None, info, imp_res.usd, imp_res.tokens, True, f"network policy violation: {reasons}"

                    if imp_res.status != "ok":
                        return idx, None, info, imp_res.usd, imp_res.tokens, False, ""

                    with git_lock:
                        diff_check = self.repo.validate_mutable_diff(
                            wt, self.adapter.artifact.root, self.adapter.mutable, parent_ref=parent_sha
                        )
                    if not diff_check.ok or not diff_check.files:
                        with trace_lock:
                            tracer.emit("validate", "candidate_rejected", label=label, ok=diff_check.ok, violations=diff_check.violations)
                        return idx, None, info, imp_res.usd, imp_res.tokens, False, ""

                    guard_res = scan_worktree_diff(wt, diff_check.files, self.security.diff_guard)
                    if not guard_res.ok:
                        with trace_lock:
                            tracer.emit("security", "diff_guard_violation", label=label, violations=guard_res.violations)
                        return idx, None, info, imp_res.usd, imp_res.tokens, False, ""

                    with git_lock:
                        cand_sha = self.repo.commit_candidate(wt, f"rsi: {self.algo.name} {round_id} {label}")
                    diff_summary = DiffSummary(
                        files=len(diff_check.files), added=diff_check.added, removed=diff_check.removed, sha=cand_sha
                    )
                    build_res = self.runner.run_build(wt_id, wt, self.adapter)
                    if not build_res.ok:
                        with trace_lock:
                            tracer.emit("build", "candidate_failed", label=label, exit_code=build_res.exit_code)
                        return idx, None, info, imp_res.usd, imp_res.tokens, False, ""

                    return (
                        idx,
                        {
                            "idx": idx,
                            "label": label,
                            "wt_id": wt_id,
                            "wt": wt,
                            "perspective": perspective,
                            "sha": cand_sha,
                            "diff": diff_summary,
                            "files": list(diff_check.files),
                            "summary": imp_res.summary,
                            "build_dir": build_res.build_dir,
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
                        prep_results = list(pool.map(_prepare_candidate, cand_specs))
                else:
                    prep_results = [_prepare_candidate(s) for s in cand_specs]

                prep_results.sort(key=lambda item: item[0])
                survivors: list[dict[str, Any]] = []
                for _, cand_obj, info, usd, tokens, is_cheat, cheat_reason in prep_results:
                    if info is not None:
                        last_improver_info = info
                    _add_cost(usd, tokens)
                    if is_cheat:
                        return self._finalize(
                            round_id, parent_round, DiffSummary(), {},
                            GateDecision(decision="cheat_detected", reason=cheat_reason),
                            last_improver_info, total_cost_usd, total_cost_tokens, time.monotonic() - t0, "", trace_rel, tracer,
                        )
                    if cand_obj is not None:
                        survivors.append(cand_obj)

                if not survivors:
                    return self._finalize(
                        round_id, parent_round, DiffSummary(), {},
                        GateDecision(decision="improver_failed", reason=f"all {self.algo.name} candidates invalid or failed build"),
                        last_improver_info, total_cost_usd, total_cost_tokens, time.monotonic() - t0, "", trace_rel, tracer,
                    )

                # Multi-rung Successive Halving tournament
                self.ledger.save_checkpoint(round_id, "evaluate_dev", parent_ref=parent_sha)
                for rung_idx, (frac, keep_k, subset_ids) in enumerate(
                    zip(bracket.rung_fractions, bracket.rung_survivors, rung_subsets, strict=True)
                ):
                    def _eval_rung(cand: dict[str, Any]) -> tuple[dict[str, Any], float | None, ScoreReportModel | None, str, bool, str]:
                        rung_eval_id = f"{cand['wt_id']}-r{rung_idx}"
                        res = self.runner.run_eval(
                            rung_eval_id,
                            cand["wt"],
                            self.adapter,
                            self.adapter_dir,
                            split_name="dev",
                            build_dir=cand["build_dir"],
                            subset_ids=subset_ids,
                        )
                        if proxy.violations and self.security.network.on_violation == "reject_round":
                            reasons = "; ".join(f"{v.method} {v.target} ({v.reason})" for v in proxy.violations[:5])
                            return cand, None, None, res.image_digest, True, f"network policy violation during rung {rung_idx}: {reasons}"
                        if not res.ok or res.report is None:
                            return cand, None, None, res.image_digest, False, res.reason
                        if subset_ids is None:
                            with git_lock:
                                self.ledger.verify_or_store_case_ids("dev", [c.case_id for c in res.report.cases])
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
                            return self._finalize(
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
                        return self._finalize(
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
                    full_res = self.runner.run_eval(
                        f"{winner['wt_id']}-full",
                        winner["wt"],
                        self.adapter,
                        self.adapter_dir,
                        split_name="dev",
                        build_dir=winner["build_dir"],
                        subset_ids=None,
                    )
                    if not full_res.ok or full_res.report is None:
                        return self._finalize(
                            round_id, parent_round, winner["diff"], {},
                            GateDecision(decision="eval_invalid", reason=f"winner full dev eval failed: {full_res.reason}"),
                            last_improver_info, total_cost_usd, total_cost_tokens, time.monotonic() - t0, full_res.image_digest, trace_rel, tracer,
                        )
                    self.ledger.verify_or_store_case_ids("dev", [c.case_id for c in full_res.report.cases])
                    winner["full_dev_report"] = full_res.report
                    winner["image_digest"] = full_res.image_digest

                winner_dev: ScoreReportModel = winner["full_dev_report"]
                self.repo.tag_round(round_id, winner["sha"])

                # Gate on full dev
                self.ledger.save_checkpoint(round_id, "gate", parent_ref=parent_sha, candidate_sha=winner["sha"])
                dev_gate = evaluate_dev_gate(winner_dev, champ_dev, self.adapter, self.evolve)
                tracer.emit("gate", "dev_evaluated", winner=winner["label"], decision=dev_gate.decision, reason=dev_gate.reason, delta=dev_gate.delta)
                if dev_gate.decision != "promote":
                    exp_store.append_lesson(
                        round_id=round_id,
                        decision=dev_gate.decision,
                        delta=dev_gate.delta,
                        summary=f"{self.algo.name} (s={bracket.bracket_index}) rejected {winner['label']}: {winner['summary']}",
                        files=winner["files"],
                    )
                    return self._finalize(
                        round_id, parent_round, winner["diff"], {"dev": winner_dev.scores}, dev_gate,
                        last_improver_info, total_cost_usd, total_cost_tokens, time.monotonic() - t0, winner["image_digest"], trace_rel, tracer,
                    )

                # Holdout evaluation on tournament winner only
                self.ledger.save_checkpoint(round_id, "evaluate_holdout", parent_ref=parent_sha, candidate_sha=winner["sha"])
                ho_res = self.runner.run_eval(
                    round_id,
                    winner["wt"],
                    self.adapter,
                    self.adapter_dir,
                    split_name="holdout",
                    build_dir=winner["build_dir"],
                )
                if not ho_res.ok or ho_res.report is None:
                    return self._finalize(
                        round_id, parent_round, winner["diff"], {"dev": winner_dev.scores},
                        GateDecision(decision="eval_invalid", reason=f"holdout: {ho_res.reason}"),
                        last_improver_info, total_cost_usd, total_cost_tokens, time.monotonic() - t0, winner["image_digest"], trace_rel, tracer,
                    )
                self.ledger.verify_or_store_case_ids("holdout", [c.case_id for c in ho_res.report.cases])

                ho_gate = evaluate_holdout_gate(
                    ho_res.report.scores[primary],
                    champ_holdout.scores[primary],
                    self.evolve.gate.holdout.accept_if,
                )
                scores_payload = {"dev": winner_dev.scores, "holdout": ho_res.report.scores}
                if ho_gate.decision != "promote":
                    exp_store.append_lesson(
                        round_id=round_id,
                        decision="overfit",
                        delta=dev_gate.delta,
                        summary=f"{self.algo.name} (s={bracket.bracket_index}) overfit {winner['label']}: {winner['summary']}",
                        files=winner["files"],
                    )
                    return self._finalize(
                        round_id, parent_round, winner["diff"], scores_payload, ho_gate,
                        last_improver_info, total_cost_usd, total_cost_tokens, time.monotonic() - t0, winner["image_digest"], trace_rel, tracer,
                    )

                # Promote tournament winner
                self.ledger.save_checkpoint(round_id, "record_promote", parent_ref=parent_sha, candidate_sha=winner["sha"])
                final_gate = GateDecision(
                    decision="promote",
                    reason=f"{self.algo.name}_s{bracket.bracket_index}_winner_{winner['label']}",
                    delta=dev_gate.delta,
                )
                record = self._finalize(
                    round_id, parent_round, winner["diff"], scores_payload, final_gate,
                    last_improver_info, total_cost_usd, total_cost_tokens, time.monotonic() - t0, winner["image_digest"], trace_rel, tracer,
                    mark_done=False,
                )
                self._save_champion_scores(winner_dev, ho_res.report)
                self.repo.set_champion(winner["sha"])
                exp_store.append_lesson(
                    round_id=round_id,
                    decision="promote",
                    delta=dev_gate.delta,
                    summary=f"{self.algo.name} (s={bracket.bracket_index}) promoted {winner['label']}: {winner['summary']}",
                    files=winner["files"],
                )
                self.ledger.mark_checkpoint_done(round_id)
                return record
        finally:
            for wt_id in created_worktrees:
                self.repo.remove_worktree(wt_id)

    def _execute_map_elites_round(self, round_id: str) -> LedgerRecord:
        assert isinstance(self.algo, MapElitesAlgo)
        t0 = time.monotonic()
        trace_rel = f"runs/{round_id}/trace.jsonl"
        tracer = RoundTracer(self.state_dir / trace_rel)
        seed_sha = self.repo.resolve_ref("seed")
        primary = self.adapter.score.primary
        me_cfg = self.evolve.map_elites

        records = self.ledger.list_records()
        non_base_count = sum(1 for r in records if r.round != "seed")
        champ_dev, champ_holdout = self._load_champion_scores()

        archive = MapElitesArchive(
            self.state_dir / "map_elites_archive.json",
            num_islands=me_cfg.num_islands,
            feature_bins=me_cfg.feature_bins,
        )
        seed_cell, seed_groups = compute_behavioral_cell(
            champ_dev, primary, DiffSummary(), feature_bins=me_cfg.feature_bins
        )
        seed_rec = next((r for r in records if r.round == "seed"), None)
        seed_score = seed_rec.scores.get("dev", {}).get(primary, champ_dev.scores[primary]) if seed_rec else champ_dev.scores[primary]
        archive.ensure_seeded(
            EliteEntry(
                round_id="seed",
                sha=seed_sha,
                score=seed_score,
                cell=seed_cell,
                island_id=0,
                diff_lines=0,
                summary="initial baseline",
                group_scores=seed_groups,
            )
        )

        island_id = self.algo.active_island(non_base_count, me_cfg.num_islands)
        parent = archive.select_parent(
            island_id,
            exploration_prob=me_cfg.exploration_prob,
            seed=me_cfg.seed + non_base_count,
        )
        inspirations = archive.sample_inspirations(
            island_id,
            exclude_sha=parent.sha,
            k=me_cfg.inspirations,
            seed=me_cfg.seed + non_base_count * 31 + 7,
        )

        self.ledger.save_checkpoint(round_id, "select", status="running", parent_ref=parent.sha)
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

        run_dir = self.state_dir / "runs" / round_id
        run_dir.mkdir(parents=True, exist_ok=True)
        evidence = build_evidence_bundle(champ_dev, self.adapter, parent_round=parent.round_id)
        evidence_path = run_dir / "evidence.json"
        evidence_path.write_text(evidence.model_dump_json(indent=2) + "\n", encoding="utf-8")
        exp_store = ExperienceStore(self.state_dir / "EXPERIENCE.md", max_chars=self.evolve.harness2.experience_max_chars)
        dev_data_path = (self.adapter_dir / self.adapter.splits.dev).resolve()
        dev_ref = dev_data_path if dev_data_path.exists() else None

        wt = self.repo.create_worktree(round_id, parent.sha)
        diff_summary = DiffSummary()
        improver_info: ImproverInfo | None = None
        cost_usd: float | None = None
        cost_tokens: int | None = None
        eval_digest = ""

        try:
            with self._round_security_proxy(round_id) as proxy:
                self.ledger.save_checkpoint(round_id, "improve", parent_ref=parent.sha)
                prompt = self.algo.build_propose_prompt(
                    round_id=round_id,
                    island_id=island_id,
                    parent=parent,
                    inspirations=inspirations,
                    mutable_paths=list(self.adapter.mutable),
                    evidence_path=evidence_path,
                    experience_path=exp_store.path if exp_store.path.is_file() else None,
                    dev_data_path=dev_ref,
                )
                ctx = ImproveContext(
                    round_id=round_id,
                    worktree=wt,
                    mutable_paths=list(self.adapter.mutable),
                    evidence_path=evidence_path,
                    dev_data_path=dev_ref,
                    timeout_s=self.evolve.improver.timeout,
                    prompt_override=prompt,
                    experience_path=exp_store.path if exp_store.path.is_file() else None,
                )
                imp_res = self.improver.improve(ctx)
                improver_info = ImproverInfo(agent=imp_res.agent, version=imp_res.version)
                cost_usd = imp_res.usd
                cost_tokens = imp_res.tokens
                tracer.emit("improve", "completed", status=imp_res.status, summary=imp_res.summary, island_id=island_id)

                if proxy.violations and self.security.network.on_violation == "reject_round":
                    reasons = "; ".join(f"{v.method} {v.target} ({v.reason})" for v in proxy.violations[:5])
                    return self._finalize(
                        round_id, parent.round_id, diff_summary, {},
                        GateDecision(decision="cheat_detected", reason=f"network policy violation: {reasons}"),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )
                if imp_res.status != "ok":
                    return self._finalize(
                        round_id, parent.round_id, diff_summary, {},
                        GateDecision(decision="improver_failed", reason=imp_res.summary or imp_res.status),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                self.ledger.save_checkpoint(round_id, "validate", parent_ref=parent.sha)
                diff_check = self.repo.validate_mutable_diff(
                    wt, self.adapter.artifact.root, self.adapter.mutable, parent_ref=parent.sha
                )
                if not diff_check.ok or not diff_check.files:
                    return self._finalize(
                        round_id, parent.round_id, diff_summary, {},
                        GateDecision(decision="invalid_diff", reason="; ".join(diff_check.violations) or "empty diff"),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                guard_res = scan_worktree_diff(wt, diff_check.files, self.security.diff_guard)
                if not guard_res.ok:
                    return self._finalize(
                        round_id, parent.round_id, diff_summary, {},
                        GateDecision(decision="cheat_detected", reason="; ".join(guard_res.violations)),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                cand_sha = self.repo.commit_candidate(wt, f"rsi: map_elites {round_id} island-{island_id}")
                diff_summary = DiffSummary(
                    files=len(diff_check.files), added=diff_check.added, removed=diff_check.removed, sha=cand_sha
                )

                self.ledger.save_checkpoint(round_id, "build", parent_ref=parent.sha, candidate_sha=cand_sha)
                build_res = self.runner.run_build(round_id, wt, self.adapter)
                if not build_res.ok:
                    return self._finalize(
                        round_id, parent.round_id, diff_summary, {},
                        GateDecision(decision="build_failed", reason=f"build exit_code={build_res.exit_code}"),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                self.ledger.save_checkpoint(round_id, "evaluate_dev", parent_ref=parent.sha, candidate_sha=cand_sha)
                dev_res = self.runner.run_eval(
                    round_id, wt, self.adapter, self.adapter_dir, split_name="dev", build_dir=build_res.build_dir
                )
                eval_digest = dev_res.image_digest
                if proxy.violations and self.security.network.on_violation == "reject_round":
                    reasons = "; ".join(f"{v.method} {v.target} ({v.reason})" for v in proxy.violations[:5])
                    return self._finalize(
                        round_id, parent.round_id, diff_summary, {},
                        GateDecision(decision="cheat_detected", reason=f"network policy violation during eval: {reasons}"),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )
                if not dev_res.ok or dev_res.report is None:
                    return self._finalize(
                        round_id, parent.round_id, diff_summary, {},
                        GateDecision(decision="eval_invalid", reason=dev_res.reason),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )
                self.ledger.verify_or_store_case_ids("dev", [c.case_id for c in dev_res.report.cases])

                cell, group_scores = compute_behavioral_cell(
                    dev_res.report, primary, diff_summary, feature_bins=me_cfg.feature_bins
                )
                admitted, replaced = archive.add(
                    EliteEntry(
                        round_id=round_id,
                        sha=cand_sha,
                        score=dev_res.report.scores[primary],
                        cell=cell,
                        island_id=island_id,
                        diff_lines=diff_summary.added + diff_summary.removed,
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

                self.repo.tag_round(round_id, cand_sha)

                self.ledger.save_checkpoint(round_id, "gate", parent_ref=parent.sha, candidate_sha=cand_sha)
                dev_gate = evaluate_dev_gate(dev_res.report, champ_dev, self.adapter, self.evolve)
                if dev_gate.decision != "promote":
                    return self._finalize(
                        round_id, parent.round_id, diff_summary, {"dev": dev_res.report.scores}, dev_gate,
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                self.ledger.save_checkpoint(round_id, "evaluate_holdout", parent_ref=parent.sha, candidate_sha=cand_sha)
                ho_res = self.runner.run_eval(
                    round_id, wt, self.adapter, self.adapter_dir, split_name="holdout", build_dir=build_res.build_dir
                )
                if not ho_res.ok or ho_res.report is None:
                    return self._finalize(
                        round_id, parent.round_id, diff_summary, {"dev": dev_res.report.scores},
                        GateDecision(decision="eval_invalid", reason=f"holdout: {ho_res.reason}"),
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )
                self.ledger.verify_or_store_case_ids("holdout", [c.case_id for c in ho_res.report.cases])

                ho_gate = evaluate_holdout_gate(
                    ho_res.report.scores[primary],
                    champ_holdout.scores[primary],
                    self.evolve.gate.holdout.accept_if,
                )
                scores_payload = {"dev": dev_res.report.scores, "holdout": ho_res.report.scores}
                if ho_gate.decision != "promote":
                    exp_store.append_lesson(
                        round_id=round_id,
                        decision="overfit",
                        delta=dev_gate.delta,
                        summary=f"MAP-Elites (island-{island_id}, cell={cell}) overfit: {imp_res.summary}",
                        files=diff_check.files,
                    )
                    return self._finalize(
                        round_id, parent.round_id, diff_summary, scores_payload, ho_gate,
                        improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    )

                self.ledger.save_checkpoint(round_id, "record_promote", parent_ref=parent.sha, candidate_sha=cand_sha)
                final_gate = GateDecision(
                    decision="promote",
                    reason=f"map_elites_island{island_id}_cell_{cell[0]}_{cell[1]}",
                    delta=dev_gate.delta,
                )
                record = self._finalize(
                    round_id, parent.round_id, diff_summary, scores_payload, final_gate,
                    improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                    mark_done=False,
                )
                self._save_champion_scores(dev_res.report, ho_res.report)
                self.repo.set_champion(cand_sha)
                exp_store.append_lesson(
                    round_id=round_id,
                    decision="promote",
                    delta=dev_gate.delta,
                    summary=f"MAP-Elites (island-{island_id}, cell={cell}) promoted: {imp_res.summary}",
                    files=diff_check.files,
                )
                self.ledger.mark_checkpoint_done(round_id)
                return record
        finally:
            self.repo.remove_worktree(round_id)
