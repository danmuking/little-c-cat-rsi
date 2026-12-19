from __future__ import annotations

import asyncio
import io
import json
import re
import tempfile
import zipfile
from collections import Counter, defaultdict
from dataclasses import asdict
from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from rsi.contract import ScoreReportModel, load_adapter, load_evolve
from rsi.copilot import RsiCopilot
from rsi.deliver import compare_score_reports, export_deliverable, get_round_diff
from rsi.feedback import FeedbackStore
from rsi.hitl import InterventionStore
from rsi.hosting import HostingManager
from rsi.ledger import LedgerStore
from rsi.mcp import RsiToolRegistry
from rsi.onboard import onboard_from_badcases
from rsi.roles import Overseer
from rsi.server.manager import RunJobManager, discover_adapters

_SAFE_NAME_RE = re.compile(r"[^a-zA-Z0-9_-]+")


class _LockPayload(BaseModel):
    path: str
    action: str = "lock"


class _RulePayload(BaseModel):
    text: str


class _VetoPayload(BaseModel):
    round_id: str
    reason: str = "manual human veto"


class _SelectAdapterPayload(BaseModel):
    path: str


class _OnboardPayload(BaseModel):
    name: str
    filename: str = "badcases.jsonl"
    content_text: str
    scorer_kind: str = "exact_match"
    algo: str = "hyperband"
    improver_kind: str = "antigravity"
    artifact_kind: str = "code"
    redact_pii: bool = True


class _RunJobPayload(BaseModel):
    rounds: int = 5
    algo: str | None = None
    max_cost_usd: float | None = None


class _ConfigUpdatePayload(BaseModel):
    algo: str | None = None
    improver_kind: str | None = None
    improver_command: str | None = None
    improver_model: str | None = None
    improver_effort: str | None = None
    improver_timeout: int | None = None
    rounds: int | None = None
    max_cost_usd: float | None = None
    max_tokens: int | None = None
    max_wall_seconds: float | None = None
    eval_cache: bool | None = None


class _FeedbackIngestPayload(BaseModel):
    input: Any
    expected: Any
    actual_output: Any = ""
    group: str = "online"
    reason: str = ""
    source: str = "playground"
    redact_pii: bool = True


class _FeedbackMergePayload(BaseModel):
    dev_ratio: float = 0.7


class _HostPublishPayload(BaseModel):
    round_id: str | None = None
    require_holdout: bool = True
    note: str = ""


class _HostRollbackPayload(BaseModel):
    release_id: str


class _HostInvokePayload(BaseModel):
    input: Any
    release_id: str | None = None


class _OpenAIChatPayload(BaseModel):
    model: str = "champion"
    messages: list[dict[str, Any]]


class _McpCallPayload(BaseModel):
    name: str
    arguments: dict[str, Any] = {}


class _CopilotChatPayload(BaseModel):
    message: str
    history: list[dict[str, str]] = Field(default_factory=list)


class _CopilotExecutePayload(BaseModel):
    tool_name: str
    arguments: dict[str, Any] = {}


def _load_trace(state_dir: Path, trace_rel: str) -> list[dict[str, Any]]:
    p = state_dir / trace_rel
    if not p.is_file():
        return []
    out: list[dict[str, Any]] = []
    for raw in p.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = raw.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                out.append(obj)
        except json.JSONDecodeError:
            continue
    return out


def create_dashboard_app(
    adapter_dir: Path,
    *,
    state_dir: Path | None = None,
    web_dist_dir: Path | None = None,
    workspace_root: Path | None = None,
) -> FastAPI:
    initial_ad = adapter_dir.resolve()
    initial_state_override = state_dir.resolve() if state_dir is not None else None

    # Infer repo/workspace root for adapter discovery & onboarding destination
    inferred_root = workspace_root.resolve() if workspace_root is not None else initial_ad.parent
    for cand_parent in (initial_ad.parent, initial_ad.parent.parent, initial_ad.parent.parent.parent):
        if (cand_parent / "adapters").is_dir() or (cand_parent / "pyproject.toml").is_file():
            inferred_root = cand_parent
            break

    active_ctx: dict[str, Any] = {
        "ad_dir": initial_ad,
        "state_override": initial_state_override,
    }
    job_mgr = RunJobManager()

    def _ctx():
        ad_dir: Path = active_ctx["ad_dir"]
        adapter = load_adapter(ad_dir / "adapter.yaml")
        ev_path = ad_dir / "evolve.yaml"
        ev = load_evolve(ev_path) if ev_path.is_file() else None
        st = active_ctx["state_override"] if (ad_dir == initial_ad and active_ctx["state_override"] is not None) else (ad_dir / ".rsi").resolve()
        return ad_dir, adapter, ev, st

    app = FastAPI(title="RSI Observatory Control Plane", version="0.2.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["*"],
    )

    def _get_records():
        _, _, _, st = _ctx()
        store = LedgerStore(st)
        store.reconcile()
        return store, store.list_records()

    # ------------------------------------------------------------------
    # Multi-Adapter Discovery & Switching
    # ------------------------------------------------------------------
    @app.get("/api/adapters")
    def api_list_adapters() -> dict[str, Any]:
        ad_dir, _, _, _ = _ctx()
        roots = [inferred_root / "adapters", inferred_root / "examples", ad_dir.parent]
        return {"adapters": discover_adapters(roots, ad_dir)}

    @app.post("/api/adapters/select")
    def api_select_adapter(body: _SelectAdapterPayload) -> dict[str, Any]:
        if job_mgr.is_running():
            raise HTTPException(status_code=409, detail="cannot switch adapter while a background job is running")
        target = Path(body.path).resolve()
        if not (target / "adapter.yaml").is_file() or not (target / "evolve.yaml").is_file():
            raise HTTPException(status_code=400, detail=f"invalid adapter directory: {target}")
        load_adapter(target / "adapter.yaml")
        load_evolve(target / "evolve.yaml")
        active_ctx["ad_dir"] = target
        return {"active": str(target)}

    # ------------------------------------------------------------------
    # Browser One-Click Badcase Onboarding
    # ------------------------------------------------------------------
    @app.post("/api/onboard")
    def api_onboard(body: _OnboardPayload) -> dict[str, Any]:
        if job_mgr.is_running():
            raise HTTPException(status_code=409, detail="cannot onboard while a background job is running")
        clean_name = _SAFE_NAME_RE.sub("_", body.name.strip()).strip("_").lower()
        if not clean_name:
            raise HTTPException(status_code=400, detail="adapter name is required")
        if not body.content_text.strip():
            raise HTTPException(status_code=400, detail="badcase file content is empty")

        suffix = Path(body.filename).suffix.lower() or ".jsonl"
        if suffix not in (".csv", ".jsonl", ".json"):
            suffix = ".jsonl"

        out_dir = (inferred_root / "adapters" / clean_name).resolve()
        with tempfile.TemporaryDirectory(prefix="rsi-onboard-") as tmp_s:
            src = Path(tmp_s) / f"upload{suffix}"
            src.write_text(body.content_text, encoding="utf-8")
            try:
                summary = onboard_from_badcases(
                    source_path=src,
                    out_dir=out_dir,
                    adapter_name=clean_name,
                    scorer_kind=body.scorer_kind,
                    algo=body.algo,
                    improver_kind=body.improver_kind,
                    artifact_kind=body.artifact_kind,
                    redact_pii=body.redact_pii,
                )
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        active_ctx["ad_dir"] = out_dir
        return {
            "adapter_dir": str(summary.adapter_dir),
            "adapter_name": summary.adapter_name,
            "total_cases": summary.total_cases,
            "train_count": summary.train_count,
            "dev_count": summary.dev_count,
            "holdout_count": summary.holdout_count,
            "groups": summary.groups,
            "pii_redactions": summary.pii_redactions,
            "scorer_kind": summary.scorer_kind,
        }

    @app.get("/api/improvers")
    def api_list_improvers() -> dict[str, Any]:
        from rsi.improver import detect_available_improvers

        return {"improvers": detect_available_improvers()}

    @app.get("/api/config")
    def api_get_config() -> dict[str, Any]:
        ad_dir, adapter, evolve, _ = _ctx()
        return {
            "adapter": adapter.name,
            "adapter_dir": str(ad_dir),
            "algo": evolve.algo,
            "improver": evolve.improver.model_dump(),
            "budget": evolve.budget.model_dump(),
        }

    @app.put("/api/config")
    def api_update_config(body: _ConfigUpdatePayload) -> dict[str, Any]:
        import yaml
        from rsi.contract import EvolveConfig

        if job_mgr.is_running():
            raise HTTPException(status_code=409, detail="cannot update evolve.yaml while a job is running")
        ad_dir, _, _, _ = _ctx()
        evolve_path = ad_dir / "evolve.yaml"
        raw = yaml.safe_load(evolve_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise HTTPException(status_code=500, detail="invalid evolve.yaml structure")

        if body.algo is not None:
            raw["algo"] = body.algo
        imp = dict(raw.get("improver") or {})
        if body.improver_kind is not None:
            imp["kind"] = body.improver_kind
        if body.improver_command is not None:
            imp["command"] = body.improver_command.strip() or None
        if body.improver_model is not None:
            imp["model"] = body.improver_model.strip() or None
        if body.improver_effort is not None:
            imp["effort"] = body.improver_effort.strip() or None
        if body.improver_timeout is not None:
            imp["timeout"] = int(body.improver_timeout)
        raw["improver"] = imp

        bud = dict(raw.get("budget") or {})
        if body.rounds is not None:
            bud["rounds"] = int(body.rounds)
        if body.max_cost_usd is not None:
            bud["max_cost_usd"] = float(body.max_cost_usd)
        if body.max_tokens is not None:
            bud["max_tokens"] = int(body.max_tokens) if body.max_tokens > 0 else None
        if body.max_wall_seconds is not None:
            bud["max_wall_seconds"] = float(body.max_wall_seconds) if body.max_wall_seconds > 0 else None
        if body.eval_cache is not None:
            bud["eval_cache"] = bool(body.eval_cache)
        if raw.get("algo") == "hill_climb":
            bud["candidates_per_round"] = 1
        raw["budget"] = bud

        try:
            validated = EvolveConfig.model_validate(raw)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        tmp = evolve_path.with_suffix(".yaml.tmp")
        tmp.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8")
        tmp.replace(evolve_path)
        return {
            "ok": True,
            "algo": validated.algo,
            "improver": validated.improver.model_dump(),
            "budget": validated.budget.model_dump(),
        }

    # ------------------------------------------------------------------
    # Background Execution Control (Baseline / Run / Stop / Logs)
    # ------------------------------------------------------------------
    @app.get("/api/job/status")
    def api_job_status() -> dict[str, Any]:
        _, _, ev, _ = _ctx()
        st = job_mgr.status()
        st["config"] = {
            "algo": ev.algo if ev else "hill_climb",
            "rounds": ev.budget.rounds if ev else 10,
            "max_cost_usd": ev.budget.max_cost_usd if ev else 50.0,
        }
        return st

    @app.post("/api/job/baseline")
    def api_job_baseline() -> dict[str, Any]:
        ad_dir, _, _, st = _ctx()
        try:
            return job_mgr.start(kind="baseline", adapter_dir=ad_dir, state_dir=st)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/job/run")
    def api_job_run(body: _RunJobPayload) -> dict[str, Any]:
        ad_dir, _, _, st = _ctx()
        # Apply requested algo / max_cost_usd overrides cleanly to evolve.yaml if changed
        if body.algo is not None or body.max_cost_usd is not None:
            ev_path = ad_dir / "evolve.yaml"
            raw = yaml.safe_load(ev_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if body.algo:
                    raw["algo"] = body.algo
                    if body.algo == "hill_climb":
                        raw.setdefault("budget", {})["candidates_per_round"] = 1
                if body.max_cost_usd is not None:
                    raw.setdefault("budget", {})["max_cost_usd"] = float(body.max_cost_usd)
                # Validate before writing
                from rsi.contract import EvolveConfig

                EvolveConfig.model_validate(raw)
                ev_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")

        try:
            return job_mgr.start(
                kind="run",
                adapter_dir=ad_dir,
                state_dir=st,
                extra_args=["--rounds", str(max(1, body.rounds))],
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/job/stop")
    def api_job_stop() -> dict[str, Any]:
        return job_mgr.stop()

    # ------------------------------------------------------------------
    # Telemetry & Inspection Endpoints
    # ------------------------------------------------------------------
    @app.get("/api/overview")
    def api_overview() -> dict[str, Any]:
        _, adapter, ev, st = _ctx()
        primary = adapter.score.primary
        store, records = _get_records()
        non_base = [r for r in records if r.round != "seed"]
        hitl = InterventionStore(st)
        champ_round, champ_sha = store.replay_champion(vetoed_rounds=hitl.vetoed_round_ids())
        champ_rec = next((r for r in reversed(records) if r.round == champ_round), None)

        dev_score = champ_rec.scores.get("dev", {}).get(primary) if champ_rec else None
        ho_score = champ_rec.scores.get("holdout", {}).get(primary) if champ_rec else None
        sealed_score = None
        if champ_rec and isinstance(champ_rec.sealed, dict) and champ_rec.sealed.get("queried"):
            sealed_score = champ_rec.sealed.get(primary) or champ_rec.sealed.get("score")

        decisions = Counter(r.gate.decision for r in non_base)
        directives = [asdict(d) for d in Overseer().inspect(records)]
        checkpoints = store.list_checkpoints()
        active_cp = next((c for c in reversed(checkpoints) if c["status"] != "done"), None)

        return {
            "adapter": adapter.name,
            "algo": ev.algo if ev else "hill_climb",
            "primary_metric": primary,
            "total_rounds": len(non_base),
            "promotes": decisions.get("promote", 0),
            "champion_round": champ_round,
            "champion_sha": (champ_sha or "")[:7],
            "total_cost_usd": round(store.total_cost_usd(), 6),
            "metrics": {
                "dev": dev_score,
                "holdout": ho_score,
                "sealed": sealed_score,
            },
            "decision_counts": dict(decisions),
            "directives": directives,
            "active_round": active_cp,
        }

    @app.get("/api/rounds")
    def api_rounds() -> dict[str, Any]:
        _, adapter, _, _ = _ctx()
        store, records = _get_records()
        checkpoints = {c["round_id"]: c for c in store.list_checkpoints() if c["round_id"]}
        return {
            "primary_metric": adapter.score.primary,
            "records": [r.model_dump() for r in records],
            "checkpoints": checkpoints,
        }

    @app.get("/api/rounds/{round_id}")
    def api_round_detail(round_id: str) -> dict[str, Any]:
        _, adapter, _, st = _ctx()
        store, _ = _get_records()
        rec = store.get_record(round_id)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"round {round_id} not found")
        diff_text = get_round_diff(st, rec.parent or "seed", rec.diff.sha) if rec.diff.sha else ""
        return {
            "primary_metric": adapter.score.primary,
            "record": rec.model_dump(),
            "trace": _load_trace(st, rec.trace),
            "diff_text": diff_text,
        }

    @app.get("/api/regression")
    def api_regression() -> dict[str, Any]:
        _, adapter, _, st = _ctx()
        primary = adapter.score.primary
        seed_dev_p = st / "seed_dev_score.json"
        champ_dev_p = st / "champion_dev_score.json"
        if not seed_dev_p.is_file() or not champ_dev_p.is_file():
            return {"primary_metric": primary, "dev": None, "holdout": None}
        seed_dev = ScoreReportModel.model_validate_json(seed_dev_p.read_text(encoding="utf-8"))
        champ_dev = ScoreReportModel.model_validate_json(champ_dev_p.read_text(encoding="utf-8"))
        dev_reg = compare_score_reports(seed_dev, champ_dev, primary=primary).to_dict()

        ho_reg = None
        seed_ho_p = st / "seed_holdout_score.json"
        champ_ho_p = st / "champion_holdout_score.json"
        if seed_ho_p.is_file() and champ_ho_p.is_file():
            seed_ho = ScoreReportModel.model_validate_json(seed_ho_p.read_text(encoding="utf-8"))
            champ_ho = ScoreReportModel.model_validate_json(champ_ho_p.read_text(encoding="utf-8"))
            ho_reg = compare_score_reports(seed_ho, champ_ho, primary=primary).to_dict()
        return {"primary_metric": primary, "dev": dev_reg, "holdout": ho_reg}

    # ------------------------------------------------------------------
    # One-Click Deliverable Export (ZIP Download + PR Preview)
    # ------------------------------------------------------------------
    @app.get("/api/export/preview")
    def api_export_preview(round_id: str | None = None) -> dict[str, Any]:
        ad_dir, _, _, st = _ctx()
        with tempfile.TemporaryDirectory(prefix="rsi-export-") as tmp_s:
            try:
                res = export_deliverable(ad_dir, Path(tmp_s), state_dir=st, round_id=round_id)
            except (RuntimeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {
                "round_id": res.round_id,
                "sha": res.sha[:7],
                "pr_description": res.pr_description_path.read_text(encoding="utf-8"),
                "patch": res.patch_path.read_text(encoding="utf-8"),
                "manifest": json.loads(res.manifest_path.read_text(encoding="utf-8")),
                "regression_markdown": res.regression_report_path.read_text(encoding="utf-8")
                if res.regression_report_path and res.regression_report_path.is_file()
                else None,
            }

    @app.get("/api/export/download")
    def api_export_download(round_id: str | None = None) -> Response:
        ad_dir, adapter, _, st = _ctx()
        with tempfile.TemporaryDirectory(prefix="rsi-export-zip-") as tmp_s:
            out_dir = Path(tmp_s) / "bundle"
            try:
                res = export_deliverable(ad_dir, out_dir, state_dir=st, round_id=round_id)
            except (RuntimeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for p in sorted(out_dir.rglob("*")):
                    if p.is_file():
                        zf.write(p, arcname=p.relative_to(out_dir).as_posix())
            filename = f"{adapter.name}-{res.round_id}-{res.sha[:7]}.zip"
            return Response(
                content=buf.getvalue(),
                media_type="application/zip",
                headers={"Content-Disposition": f'attachment; filename="{filename}"'},
            )

    # ------------------------------------------------------------------
    # Human-in-the-Loop Interventions
    # ------------------------------------------------------------------
    @app.get("/api/interventions")
    def api_get_interventions() -> dict[str, Any]:
        _, adapter, _, st = _ctx()
        hitl = InterventionStore(st)
        data = hitl.load()
        data["mutable_paths"] = list(adapter.mutable)
        return data

    @app.post("/api/interventions/locks")
    def api_toggle_lock(body: _LockPayload) -> dict[str, Any]:
        _, adapter, _, st = _ctx()
        hitl = InterventionStore(st)
        data = hitl.unlock_path(body.path) if body.action == "unlock" else hitl.lock_path(body.path)
        data["mutable_paths"] = list(adapter.mutable)
        return data

    @app.post("/api/interventions/rules")
    def api_add_rule(body: _RulePayload) -> dict[str, Any]:
        if not body.text.strip():
            raise HTTPException(status_code=400, detail="rule text cannot be empty")
        _, adapter, _, st = _ctx()
        hitl = InterventionStore(st)
        data = hitl.add_rule(body.text)
        data["mutable_paths"] = list(adapter.mutable)
        return data

    @app.delete("/api/interventions/rules/{rule_id}")
    def api_delete_rule(rule_id: str) -> dict[str, Any]:
        _, adapter, _, st = _ctx()
        hitl = InterventionStore(st)
        data = hitl.remove_rule(rule_id)
        data["mutable_paths"] = list(adapter.mutable)
        return data

    @app.post("/api/interventions/veto")
    def api_veto_round(body: _VetoPayload) -> dict[str, Any]:
        ad_dir, adapter, _, st = _ctx()
        hitl = InterventionStore(st)
        res = hitl.veto_round(
            body.round_id,
            body.reason,
            artifact_source=(ad_dir / adapter.artifact.root).resolve(),
        )
        res["interventions"]["mutable_paths"] = list(adapter.mutable)
        return res

    @app.get("/api/trends")
    def api_trends() -> dict[str, Any]:
        _, adapter, _, st = _ctx()
        primary = adapter.score.primary
        sigma = adapter.noise.sigma
        _, records = _get_records()
        dataset_versions = FeedbackStore(st).list_versions()
        points: list[dict[str, Any]] = []
        image_changes: list[dict[str, Any]] = []
        prev_image: str | None = None

        for r in records:
            dev_v = r.scores.get("dev", {}).get(primary)
            ho_v = r.scores.get("holdout", {}).get(primary)
            sealed_v = r.sealed.get(primary) if isinstance(r.sealed, dict) and r.sealed.get("queried") else None
            points.append(
                {
                    "round": r.round,
                    "decision": r.gate.decision,
                    "dev": dev_v,
                    "holdout": ho_v,
                    "sealed": sealed_v,
                    "eval_image": r.eval_image,
                    "cost_usd": r.cost.usd,
                }
            )
            if prev_image is not None and r.eval_image != prev_image:
                image_changes.append({"round": r.round, "from": prev_image, "to": r.eval_image})
            prev_image = r.eval_image

        return {
            "primary_metric": primary,
            "sigma": sigma,
            "noise_band": round(3.0 * sigma, 6),
            "points": points,
            "image_changes": image_changes,
            "dataset_versions": dataset_versions,
        }

    # ------------------------------------------------------------------
    # Online Badcase Feedback & Dataset Versioning
    # ------------------------------------------------------------------
    @app.get("/api/feedback")
    def api_get_feedback(status: str = "all") -> dict[str, Any]:
        _, _, _, st = _ctx()
        fb = FeedbackStore(st)
        return {"items": fb.list_inbox(status=status), "versions": fb.list_versions()}

    @app.post("/api/feedback/ingest")
    def api_ingest_feedback(body: _FeedbackIngestPayload) -> dict[str, Any]:
        _, _, _, st = _ctx()
        fb = FeedbackStore(st)
        return fb.ingest(
            case_input=body.input,
            expected=body.expected,
            actual_output=body.actual_output,
            group=body.group,
            reason=body.reason,
            source=body.source,
            redact_pii=body.redact_pii,
        )

    @app.post("/api/feedback/merge")
    def api_merge_feedback(body: _FeedbackMergePayload) -> dict[str, Any]:
        if job_mgr.is_running():
            raise HTTPException(status_code=409, detail="cannot merge feedback while a background job is running")
        ad_dir, _, _, st = _ctx()
        fb = FeedbackStore(st)
        return fb.merge_into_splits(ad_dir, dev_ratio=body.dev_ratio)

    # ------------------------------------------------------------------
    # Hosted Champion Serving + OpenAI-Compatible Endpoint
    # ------------------------------------------------------------------
    @app.get("/api/hosted/releases")
    def api_hosted_releases() -> dict[str, Any]:
        ad_dir, _, _, st = _ctx()
        return HostingManager(ad_dir, state_dir=st).list_releases()

    @app.post("/api/hosted/publish")
    def api_hosted_publish(body: _HostPublishPayload) -> dict[str, Any]:
        ad_dir, _, _, st = _ctx()
        try:
            return HostingManager(ad_dir, state_dir=st).publish(
                round_id=body.round_id,
                require_holdout=body.require_holdout,
                note=body.note,
            )
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/hosted/rollback")
    def api_hosted_rollback(body: _HostRollbackPayload) -> dict[str, Any]:
        ad_dir, _, _, st = _ctx()
        try:
            return HostingManager(ad_dir, state_dir=st).rollback(body.release_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/hosted/invoke")
    def api_hosted_invoke(body: _HostInvokePayload) -> dict[str, Any]:
        ad_dir, _, _, st = _ctx()
        try:
            return HostingManager(ad_dir, state_dir=st).invoke(body.input, release_id=body.release_id)
        except (RuntimeError, ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/v1/chat/completions")
    def api_openai_compat(body: _OpenAIChatPayload) -> dict[str, Any]:
        ad_dir, adapter, _, st = _ctx()
        user_msgs = [str(m.get("content", "")) for m in body.messages if m.get("role") == "user"]
        prompt_text = user_msgs[-1] if user_msgs else ""
        try:
            res = HostingManager(ad_dir, state_dir=st).invoke(prompt_text)
        except (RuntimeError, ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "id": f"chatcmpl-rsi-{res['release_id']}",
            "object": "chat.completion",
            "model": f"{adapter.name}:{res['release_id']}",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": res["output"]},
                    "finish_reason": "stop",
                }
            ],
            "rsi_meta": {
                "release_id": res["release_id"],
                "round_id": res["round_id"],
                "sha": res["sha"],
                "mode": res["mode"],
                "latency_ms": res["latency_ms"],
            },
        }

    # ------------------------------------------------------------------
    # Unified MCP Tools over HTTP & Built-in Web Copilot Agent
    # ------------------------------------------------------------------
    @app.get("/api/mcp/tools")
    def api_mcp_tools() -> dict[str, Any]:
        ad_dir, _, _, st = _ctx()
        reg = RsiToolRegistry(ad_dir, state_dir=st, job_manager=job_mgr)
        return {
            "tools": [
                {**t.to_mcp_schema(), "risk": t.risk}
                for t in reg.list_tools()
            ]
        }

    @app.post("/api/mcp/call")
    def api_mcp_call(body: _McpCallPayload) -> dict[str, Any]:
        ad_dir, _, _, st = _ctx()
        reg = RsiToolRegistry(ad_dir, state_dir=st, job_manager=job_mgr)
        try:
            return {"ok": True, "result": reg.call(body.name, body.arguments)}
        except (KeyError, ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/copilot/status")
    def api_copilot_status() -> dict[str, Any]:
        ad_dir, _, _, st = _ctx()
        reg = RsiToolRegistry(ad_dir, state_dir=st, job_manager=job_mgr)
        return RsiCopilot(reg).status()

    @app.post("/api/copilot/chat")
    def api_copilot_chat(body: _CopilotChatPayload) -> dict[str, Any]:
        ad_dir, _, _, st = _ctx()
        reg = RsiToolRegistry(ad_dir, state_dir=st, job_manager=job_mgr)
        return RsiCopilot(reg).chat(body.message, history=body.history)

    @app.post("/api/copilot/execute")
    def api_copilot_execute(body: _CopilotExecutePayload) -> dict[str, Any]:
        ad_dir, _, _, st = _ctx()
        reg = RsiToolRegistry(ad_dir, state_dir=st, job_manager=job_mgr)
        try:
            res = reg.call(body.tool_name, body.arguments)
            return {"ok": True, "tool_name": body.tool_name, "result": res}
        except (KeyError, ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/slices")
    def api_slices() -> dict[str, Any]:
        _, adapter, _, st = _ctx()
        primary = adapter.score.primary
        champ_file = st / "champion_dev_score.json"
        if not champ_file.is_file():
            return {"primary_metric": primary, "groups": []}

        rep = ScoreReportModel.model_validate_json(champ_file.read_text(encoding="utf-8"))
        by_group_w: dict[str, float] = defaultdict(float)
        by_group_s: dict[str, float] = defaultdict(float)
        by_group_n: dict[str, int] = defaultdict(int)
        by_group_fail: dict[str, int] = defaultdict(int)

        for c in rep.cases:
            by_group_w[c.group] += c.weight
            by_group_s[c.group] += c.weight * c.scores[primary]
            by_group_n[c.group] += 1
            if c.failures:
                by_group_fail[c.group] += 1

        groups = [
            {
                "group": g,
                "score": round(by_group_s[g] / by_group_w[g], 6) if by_group_w[g] > 0 else 0.0,
                "count": by_group_n[g],
                "failed_cases": by_group_fail[g],
            }
            for g in sorted(by_group_w.keys())
        ]
        return {"primary_metric": primary, "groups": groups}

    @app.get("/api/stream")
    async def api_stream() -> StreamingResponse:
        async def _event_gen():
            last_sig: tuple[Any, ...] | None = None
            while True:
                ad_dir, _, _, st = _ctx()
                store, records = _get_records()
                cps = store.list_checkpoints()
                active = next((c for c in reversed(cps) if c["status"] != "done"), None)
                jstat = job_mgr.status()
                latest_trace: dict[str, Any] | None = None
                trace_mtime = 0.0
                if active and active.get("round_id"):
                    tpath = st / "runs" / str(active["round_id"]) / "trace.jsonl"
                    if tpath.is_file():
                        trace_mtime = tpath.stat().st_mtime
                        lines = [ln for ln in tpath.read_text(encoding="utf-8").splitlines() if ln.strip()]
                        if lines:
                            try:
                                latest_trace = json.loads(lines[-1])
                            except json.JSONDecodeError:
                                latest_trace = None
                sig = (
                    str(ad_dir),
                    len(records),
                    active["round_id"] if active else None,
                    active["stage"] if active else None,
                    active["status"] if active else None,
                    jstat["running"],
                    len(jstat["logs"]),
                    trace_mtime,
                )
                if sig != last_sig:
                    last_sig = sig
                    payload = json.dumps(
                        {
                            "count": len(records),
                            "latest": records[-1].round if records else None,
                            "active_round": active,
                            "latest_trace": latest_trace,
                            "job_running": jstat["running"],
                            "job_logs_count": len(jstat["logs"]),
                            "job_logs_tail": jstat["logs"][-25:],
                        }
                    )
                    yield f"data: {payload}\n\n"
                await asyncio.sleep(0.4 if jstat["running"] else 1.2)

        return StreamingResponse(_event_gen(), media_type="text/event-stream")

    if web_dist_dir is not None:
        dist = web_dist_dir
    else:
        here = Path(__file__).resolve()
        dist = next(
            (p / "web" / "dist" for p in here.parents if (p / "web" / "dist").is_dir()),
            here.parents[5] / "web" / "dist",
        )
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=str(dist), html=True), name="static")
    else:
        @app.get("/", response_class=HTMLResponse)
        def _index_fallback() -> str:
            return (
                "<html><body style='font-family:system-ui;padding:32px'>"
                "<h2>RSI Observatory API</h2>"
                "<p>Build the React UI with <code>cd web && npm install && npm run build</code>.</p>"
                "</body></html>"
            )

    return app
