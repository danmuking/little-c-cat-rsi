from __future__ import annotations

import contextlib
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rsi.algo import (
    GepaAlgo,
    Harness2Algo,
    HyperbandAlgo,
    MapElitesAlgo,
    SuccessiveHalvingAlgo,
    load_algo,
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
from rsi.engine import (
    execute_gepa_round,
    execute_harness2_round,
    execute_hyperband_round,
    execute_map_elites_round,
    execute_single_round,
)
from rsi.hitl import InterventionStore
from rsi.improver import ImproveResult, Improver, load_improver
from rsi.ledger import LedgerStore, RoundTracer
from rsi.memory import (
    AceMemory,
    BulletFeedback,
    GeneratorView,
    RoundEvidence,
    collect_feedback,
    stage_for_decision,
)
from rsi.runner import CachedRunner, create_runner
from rsi.security import PolicyProxyServer, merge_security_policies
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
        except Exception:  # noqa: BLE001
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
        except Exception as exc:  # noqa: BLE001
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
                rec = execute_harness2_round(self, round_id)
            elif isinstance(self.algo, GepaAlgo):
                rec = execute_gepa_round(self, round_id)
            elif isinstance(self.algo, (SuccessiveHalvingAlgo, HyperbandAlgo)):
                rec = execute_hyperband_round(self, round_id)
            elif isinstance(self.algo, MapElitesAlgo):
                rec = execute_map_elites_round(self, round_id)
            else:
                rec = execute_single_round(self, round_id)
            produced.append(rec)

        return produced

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
