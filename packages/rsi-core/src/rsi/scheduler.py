from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from rsi.algo import load_algo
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
)
from rsi.evaluate import build_evidence_bundle
from rsi.gate import evaluate_dev_gate, evaluate_holdout_gate
from rsi.improver import ImproveContext, Improver, load_improver
from rsi.ledger import LedgerStore, RoundTracer
from rsi.runner import create_runner
from rsi.versions import ArtifactRepo


class Scheduler:
    """Orchestrates the 8-stage RSI round lifecycle with checkpointed crash recovery."""

    def __init__(
        self,
        adapter_dir: Path,
        *,
        state_dir: Path | None = None,
        runner: Any | None = None,
        improver: Improver | None = None,
    ) -> None:
        self.adapter_dir = adapter_dir.resolve()
        self.adapter: AdapterConfig = load_adapter(self.adapter_dir / "adapter.yaml")
        self.evolve: EvolveConfig = load_evolve(self.adapter_dir / "evolve.yaml")
        self.state_dir = (state_dir or (self.adapter_dir / ".rsi")).resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)

        self.artifact_source = (self.adapter_dir / self.adapter.artifact.root).resolve()
        self.repo = ArtifactRepo(state_dir=self.state_dir, artifact_source=self.artifact_source)
        self.ledger = LedgerStore(state_dir=self.state_dir)
        self.runner = runner if runner is not None else create_runner(self.adapter, self.state_dir)
        self.improver = improver if improver is not None else load_improver(self.evolve)
        self.algo = load_algo(self.evolve.algo)

        self._champ_dev_path = self.state_dir / "champion_dev_score.json"
        self._champ_holdout_path = self.state_dir / "champion_holdout_score.json"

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
        self.repo.remove_worktree(rid)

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

        produced: list[LedgerRecord] = []
        while True:
            non_baseline = [r for r in self.ledger.list_records() if r.round != "seed"]
            if len(non_baseline) >= target_rounds:
                break
            if self.evolve.budget.max_cost_usd > 0 and self.ledger.total_cost_usd() >= self.evolve.budget.max_cost_usd:
                break

            round_id = resumed_round_id or self.ledger.next_round_id()
            resumed_round_id = None
            rec = self._execute_round(round_id)
            produced.append(rec)

        return produced

    def _execute_round(self, round_id: str) -> LedgerRecord:
        t0 = time.monotonic()
        trace_rel = f"runs/{round_id}/trace.jsonl"
        tracer = RoundTracer(self.state_dir / trace_rel)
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
            # Stage 2: improve
            self.ledger.save_checkpoint(round_id, "improve", parent_ref=parent_sha)
            champ_dev, champ_holdout = self._load_champion_scores()
            evidence = build_evidence_bundle(champ_dev, self.adapter, parent_round=parent_round)
            evidence_path = self.state_dir / "runs" / round_id / "evidence.json"
            evidence_path.parent.mkdir(parents=True, exist_ok=True)
            evidence_path.write_text(evidence.model_dump_json(indent=2) + "\n", encoding="utf-8")

            dev_data_path = (self.adapter_dir / self.adapter.splits.dev).resolve()
            ctx = ImproveContext(
                round_id=round_id,
                worktree=wt,
                mutable_paths=list(self.adapter.mutable),
                evidence_path=evidence_path,
                dev_data_path=dev_data_path if dev_data_path.exists() else None,
                timeout_s=self.evolve.improver.timeout,
            )
            imp_res = self.improver.improve(ctx)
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

            if imp_res.status in ("no_change", "timeout", "error"):
                decision = "timeout" if imp_res.status == "timeout" else "no_change"
                return self._finalize(
                    round_id, parent_round, diff_summary, {}, GateDecision(decision=decision, reason=imp_res.summary),
                    improver_info, cost_usd, cost_tokens, time.monotonic() - t0, eval_digest, trace_rel, tracer,
                )

            # Stage 3: validate
            self.ledger.save_checkpoint(round_id, "validate", parent_ref=parent_sha)
            diff_check = self.repo.validate_mutable_diff(
                wt, self.adapter.artifact.root, self.adapter.mutable, parent_ref=parent_sha
            )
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
        return record
