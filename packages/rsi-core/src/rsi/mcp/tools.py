from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from rsi.contract import ScoreReportModel, load_adapter, load_evolve
from rsi.deliver import compare_score_reports, export_deliverable, get_round_diff
from rsi.feedback import FeedbackStore
from rsi.hitl import InterventionStore
from rsi.hosting import HostingManager
from rsi.ledger import LedgerStore
from rsi.roles import Overseer


@dataclass(frozen=True)
class ToolDef:
    name: str
    description: str
    risk: str  # "read" | "write"
    input_schema: dict[str, Any]
    handler: Callable[[dict[str, Any]], dict[str, Any]]

    def to_mcp_schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": f"[{self.risk.upper()}] {self.description}",
            "inputSchema": self.input_schema,
        }


class RsiToolRegistry:
    """Unified capability layer shared by MCP Server, FastAPI HTTP, and built-in Web Copilot."""

    def __init__(
        self,
        adapter_dir: Path,
        *,
        state_dir: Path | None = None,
        job_manager: Any | None = None,
    ) -> None:
        self.adapter_dir = adapter_dir.resolve()
        self.state_dir = (state_dir or (self.adapter_dir / ".rsi")).resolve()
        self.job_manager = job_manager
        self._tools: dict[str, ToolDef] = {}
        self._register_all()

    def _adapter(self):
        return load_adapter(self.adapter_dir / "adapter.yaml")

    def _register(self, tool: ToolDef) -> None:
        self._tools[tool.name] = tool

    def list_tools(self) -> list[ToolDef]:
        return list(self._tools.values())

    def get_tool(self, name: str) -> ToolDef | None:
        return self._tools.get(name)

    def call(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        tool = self._tools.get(name)
        if tool is None:
            raise KeyError(f"unknown RSI tool: {name!r}")
        return tool.handler(arguments or {})

    def _register_all(self) -> None:
        # ---------------- READ TOOLS ----------------
        def _overview(_: dict[str, Any]) -> dict[str, Any]:
            ad = self._adapter()
            primary = ad.score.primary
            store = LedgerStore(self.state_dir)
            store.reconcile()
            recs = store.list_records()
            non_base = [r for r in recs if r.round != "seed"]
            hitl = InterventionStore(self.state_dir)
            champ_round, champ_sha = store.replay_champion(vetoed_rounds=hitl.vetoed_round_ids())
            champ_rec = next((r for r in reversed(recs) if r.round == champ_round), None)
            ev_path = self.adapter_dir / "evolve.yaml"
            algo = load_evolve(ev_path).algo if ev_path.is_file() else "hill_climb"
            return {
                "adapter": ad.name,
                "algo": algo,
                "primary_metric": primary,
                "total_rounds": len(non_base),
                "champion_round": champ_round,
                "champion_sha": (champ_sha or "")[:7],
                "dev_score": champ_rec.scores.get("dev", {}).get(primary) if champ_rec else None,
                "holdout_score": champ_rec.scores.get("holdout", {}).get(primary) if champ_rec else None,
                "total_cost_usd": round(store.total_cost_usd(), 6),
                "decision_counts": dict(Counter(r.gate.decision for r in non_base)),
                "directives": [asdict(d) for d in Overseer().inspect(recs)],
            }

        self._register(
            ToolDef(
                name="rsi_get_overview",
                description="Get current RSI adapter overview: champion score, rounds, cost, decisions, and Overseer alerts.",
                risk="read",
                input_schema={"type": "object", "properties": {}, "additionalProperties": False},
                handler=_overview,
            )
        )

        def _slices(_: dict[str, Any]) -> dict[str, Any]:
            ad = self._adapter()
            primary = ad.score.primary
            champ_file = self.state_dir / "champion_dev_score.json"
            if not champ_file.is_file():
                return {"primary_metric": primary, "groups": []}
            rep = ScoreReportModel.model_validate_json(champ_file.read_text(encoding="utf-8"))
            by_w: dict[str, float] = defaultdict(float)
            by_s: dict[str, float] = defaultdict(float)
            by_n: dict[str, int] = defaultdict(int)
            by_f: dict[str, int] = defaultdict(int)
            for c in rep.cases:
                by_w[c.group] += c.weight
                by_s[c.group] += c.weight * c.scores[primary]
                by_n[c.group] += 1
                if c.failures:
                    by_f[c.group] += 1
            groups = sorted(
                [
                    {
                        "group": g,
                        "score": round(by_s[g] / by_w[g], 6) if by_w[g] > 0 else 0.0,
                        "count": by_n[g],
                        "failed_cases": by_f[g],
                    }
                    for g in by_w
                ],
                key=lambda x: x["score"],
            )
            return {"primary_metric": primary, "groups": groups}

        self._register(
            ToolDef(
                name="rsi_get_slices",
                description="List per-group capability slice scores sorted weakest-first to pinpoint bottlenecks.",
                risk="read",
                input_schema={"type": "object", "properties": {}, "additionalProperties": False},
                handler=_slices,
            )
        )

        def _regression(_: dict[str, Any]) -> dict[str, Any]:
            ad = self._adapter()
            primary = ad.score.primary
            s_p = self.state_dir / "seed_dev_score.json"
            c_p = self.state_dir / "champion_dev_score.json"
            if not s_p.is_file() or not c_p.is_file():
                return {"primary_metric": primary, "dev": None}
            base = ScoreReportModel.model_validate_json(s_p.read_text(encoding="utf-8"))
            cand = ScoreReportModel.model_validate_json(c_p.read_text(encoding="utf-8"))
            return {"primary_metric": primary, "dev": compare_score_reports(base, cand, primary=primary).to_dict()}

        self._register(
            ToolDef(
                name="rsi_get_regression",
                description="Compare baseline vs current champion case-by-case (fixed vs regressed cases).",
                risk="read",
                input_schema={"type": "object", "properties": {}, "additionalProperties": False},
                handler=_regression,
            )
        )

        def _round_diff(args: dict[str, Any]) -> dict[str, Any]:
            rid = str(args["round_id"])
            store = LedgerStore(self.state_dir)
            rec = store.get_record(rid)
            if rec is None:
                raise ValueError(f"round {rid!r} not found")
            diff = get_round_diff(self.state_dir, rec.parent or "seed", rec.diff.sha) if rec.diff.sha else ""
            return {"round_id": rid, "decision": rec.gate.decision, "reason": rec.gate.reason, "diff": diff}

        self._register(
            ToolDef(
                name="rsi_get_round_diff",
                description="Inspect the git diff and gate decision of a specific round.",
                risk="read",
                input_schema={
                    "type": "object",
                    "properties": {"round_id": {"type": "string"}},
                    "required": ["round_id"],
                },
                handler=_round_diff,
            )
        )

        def _list_feedback(args: dict[str, Any]) -> dict[str, Any]:
            fb = FeedbackStore(self.state_dir)
            status = str(args.get("status", "pending"))
            return {"items": fb.list_inbox(status=status), "versions": fb.list_versions()}

        self._register(
            ToolDef(
                name="rsi_list_feedback",
                description="List online badcase feedback inbox items and dataset version history.",
                risk="read",
                input_schema={
                    "type": "object",
                    "properties": {"status": {"type": "string", "enum": ["pending", "merged", "all"]}},
                },
                handler=_list_feedback,
            )
        )

        def _list_releases(_: dict[str, Any]) -> dict[str, Any]:
            return HostingManager(self.adapter_dir, state_dir=self.state_dir).list_releases()

        self._register(
            ToolDef(
                name="rsi_list_hosted_releases",
                description="List published hosted champion releases and the currently active release.",
                risk="read",
                input_schema={"type": "object", "properties": {}, "additionalProperties": False},
                handler=_list_releases,
            )
        )

        # ---------------- WRITE / CONTROL TOOLS ----------------
        def _lock(args: dict[str, Any]) -> dict[str, Any]:
            hitl = InterventionStore(self.state_dir)
            action = str(args.get("action", "lock"))
            path = str(args["path"])
            return hitl.unlock_path(path) if action == "unlock" else hitl.lock_path(path)

        self._register(
            ToolDef(
                name="rsi_intervene_lock",
                description="Lock or unlock a mutable artifact file so the Improver cannot modify critical business logic.",
                risk="write",
                input_schema={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "action": {"type": "string", "enum": ["lock", "unlock"], "default": "lock"},
                    },
                    "required": ["path"],
                },
                handler=_lock,
            )
        )

        def _add_rule(args: dict[str, Any]) -> dict[str, Any]:
            return InterventionStore(self.state_dir).add_rule(str(args["text"]))

        self._register(
            ToolDef(
                name="rsi_intervene_add_rule",
                description="Inject a mandatory business constraint rule into all subsequent Improver prompts.",
                risk="write",
                input_schema={
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                },
                handler=_add_rule,
            )
        )

        def _veto(args: dict[str, Any]) -> dict[str, Any]:
            ad = self._adapter()
            return InterventionStore(self.state_dir).veto_round(
                str(args["round_id"]),
                str(args.get("reason", "vetoed via MCP/Copilot")),
                artifact_source=(self.adapter_dir / ad.artifact.root).resolve(),
            )

        self._register(
            ToolDef(
                name="rsi_intervene_veto",
                description="Manually veto a round, roll back champion to previous valid version, and log to EXPERIENCE.md.",
                risk="write",
                input_schema={
                    "type": "object",
                    "properties": {
                        "round_id": {"type": "string"},
                        "reason": {"type": "string"},
                    },
                    "required": ["round_id"],
                },
                handler=_veto,
            )
        )

        def _fb_ingest(args: dict[str, Any]) -> dict[str, Any]:
            return FeedbackStore(self.state_dir).ingest(
                case_input=args["input"],
                expected=args["expected"],
                actual_output=args.get("actual_output", ""),
                group=str(args.get("group", "online")),
                reason=str(args.get("reason", "")),
                source=str(args.get("source", "mcp")),
                redact_pii=bool(args.get("redact_pii", True)),
            )

        self._register(
            ToolDef(
                name="rsi_feedback_ingest",
                description="Ingest an online production badcase into the PII-redacted feedback inbox for future RSI rounds.",
                risk="write",
                input_schema={
                    "type": "object",
                    "properties": {
                        "input": {},
                        "expected": {},
                        "actual_output": {},
                        "group": {"type": "string"},
                        "reason": {"type": "string"},
                    },
                    "required": ["input", "expected"],
                },
                handler=_fb_ingest,
            )
        )

        def _fb_merge(args: dict[str, Any]) -> dict[str, Any]:
            return FeedbackStore(self.state_dir).merge_into_splits(
                self.adapter_dir,
                dev_ratio=float(args.get("dev_ratio", 0.7)),
            )

        self._register(
            ToolDef(
                name="rsi_feedback_merge",
                description="Stratified-merge pending online badcases into dev/holdout splits and bump dataset version.",
                risk="write",
                input_schema={
                    "type": "object",
                    "properties": {"dev_ratio": {"type": "number", "default": 0.7}},
                },
                handler=_fb_merge,
            )
        )

        def _host_publish(args: dict[str, Any]) -> dict[str, Any]:
            return HostingManager(self.adapter_dir, state_dir=self.state_dir).publish(
                round_id=args.get("round_id"),
                require_holdout=bool(args.get("require_holdout", True)),
                note=str(args.get("note", "")),
            )

        self._register(
            ToolDef(
                name="rsi_host_publish",
                description="Publish the holdout-verified champion (or specified round) as the active hosted release.",
                risk="write",
                input_schema={
                    "type": "object",
                    "properties": {
                        "round_id": {"type": "string"},
                        "note": {"type": "string"},
                    },
                },
                handler=_host_publish,
            )
        )

        def _host_rollback(args: dict[str, Any]) -> dict[str, Any]:
            return HostingManager(self.adapter_dir, state_dir=self.state_dir).rollback(str(args["release_id"]))

        self._register(
            ToolDef(
                name="rsi_host_rollback",
                description="Instantly roll back the active hosted release to a previous release_id.",
                risk="write",
                input_schema={
                    "type": "object",
                    "properties": {"release_id": {"type": "string"}},
                    "required": ["release_id"],
                },
                handler=_host_rollback,
            )
        )

        def _host_invoke(args: dict[str, Any]) -> dict[str, Any]:
            return HostingManager(self.adapter_dir, state_dir=self.state_dir).invoke(
                args["input"],
                release_id=args.get("release_id"),
            )

        self._register(
            ToolDef(
                name="rsi_host_invoke",
                description="Invoke the active hosted RSI champion release on an input payload.",
                risk="read",
                input_schema={
                    "type": "object",
                    "properties": {"input": {}, "release_id": {"type": "string"}},
                    "required": ["input"],
                },
                handler=_host_invoke,
            )
        )

        def _export(args: dict[str, Any]) -> dict[str, Any]:
            out_dir = Path(str(args["out_dir"]))
            res = export_deliverable(self.adapter_dir, out_dir, state_dir=self.state_dir, round_id=args.get("round_id"))
            return {
                "round_id": res.round_id,
                "sha": res.sha[:7],
                "out_dir": str(res.out_dir),
                "pr_description_path": str(res.pr_description_path),
            }

        self._register(
            ToolDef(
                name="rsi_export_bundle",
                description="Export a rollout-ready deliverable bundle (artifact/, patch, regression report, PR description, manifest).",
                risk="write",
                input_schema={
                    "type": "object",
                    "properties": {"out_dir": {"type": "string"}, "round_id": {"type": "string"}},
                    "required": ["out_dir"],
                },
                handler=_export,
            )
        )

        def _list_improvers(_args: dict[str, Any]) -> dict[str, Any]:
            from rsi.improver import detect_available_improvers

            items = detect_available_improvers()
            ready = [i["kind"] for i in items if i["available"]]
            return {"ready": ready, "improvers": items}

        self._register(
            ToolDef(
                name="rsi_list_improvers",
                description="Probe local PATH to list all 10 supported CLI coding agents and which ones are currently installed.",
                risk="read",
                input_schema={"type": "object", "properties": {}, "additionalProperties": False},
                handler=_list_improvers,
            )
        )

        def _update_config(args: dict[str, Any]) -> dict[str, Any]:
            import yaml
            from rsi.contract import EvolveConfig

            evolve_path = self.adapter_dir / "evolve.yaml"
            raw = yaml.safe_load(evolve_path.read_text(encoding="utf-8"))
            if args.get("algo"):
                raw["algo"] = str(args["algo"])
            imp = dict(raw.get("improver") or {})
            if args.get("improver_kind"):
                imp["kind"] = str(args["improver_kind"])
            if args.get("model") is not None:
                imp["model"] = str(args["model"]).strip() or None
            raw["improver"] = imp
            bud = dict(raw.get("budget") or {})
            if args.get("rounds") is not None:
                bud["rounds"] = int(args["rounds"])
            if args.get("max_cost_usd") is not None:
                bud["max_cost_usd"] = float(args["max_cost_usd"])
            if raw.get("algo") == "hill_climb":
                bud["candidates_per_round"] = 1
            raw["budget"] = bud
            validated = EvolveConfig.model_validate(raw)
            tmp = evolve_path.with_suffix(".yaml.tmp")
            tmp.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8")
            tmp.replace(evolve_path)
            return {
                "algo": validated.algo,
                "improver_kind": validated.improver.kind,
                "model": validated.improver.model,
                "rounds": validated.budget.rounds,
                "max_cost_usd": validated.budget.max_cost_usd,
            }

        self._register(
            ToolDef(
                name="rsi_update_config",
                description="Update evolve.yaml settings (algo, improver_kind, model, rounds, max_cost_usd) with schema validation.",
                risk="write",
                input_schema={
                    "type": "object",
                    "properties": {
                        "algo": {"type": "string"},
                        "improver_kind": {"type": "string"},
                        "model": {"type": "string"},
                        "rounds": {"type": "integer"},
                        "max_cost_usd": {"type": "number"},
                    },
                },
                handler=_update_config,
            )
        )

        if self.job_manager is not None:
            def _run_baseline(_args: dict[str, Any]) -> dict[str, Any]:
                return self.job_manager.start(
                    kind="baseline",
                    adapter_dir=self.adapter_dir,
                    state_dir=self.state_dir,
                    extra_args=[],
                )

            self._register(
                ToolDef(
                    name="rsi_run_baseline",
                    description="Run baseline dev and holdout evaluation on the seed artifact.",
                    risk="write",
                    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
                    handler=_run_baseline,
                )
            )

            def _start_run(args: dict[str, Any]) -> dict[str, Any]:
                rounds = max(1, int(args.get("rounds", 3)))
                return self.job_manager.start(
                    kind="run",
                    adapter_dir=self.adapter_dir,
                    state_dir=self.state_dir,
                    extra_args=["--rounds", str(rounds)],
                )

            self._register(
                ToolDef(
                    name="rsi_start_run",
                    description="Start background RSI evolution rounds on the active adapter.",
                    risk="write",
                    input_schema={
                        "type": "object",
                        "properties": {"rounds": {"type": "integer", "default": 3}},
                    },
                    handler=_start_run,
                )
            )

            def _stop_job(_args: dict[str, Any]) -> dict[str, Any]:
                return self.job_manager.stop()

            self._register(
                ToolDef(
                    name="rsi_stop_job",
                    description="Stop the currently running background RSI baseline or evolution job.",
                    risk="write",
                    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
                    handler=_stop_job,
                )
            )
