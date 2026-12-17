from __future__ import annotations

import asyncio
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from rsi.contract import ScoreReportModel, load_adapter
from rsi.deliver import compare_score_reports, get_round_diff
from rsi.hitl import InterventionStore
from rsi.ledger import LedgerStore
from rsi.roles import Overseer


class _LockPayload(BaseModel):
    path: str
    action: str = "lock"


class _RulePayload(BaseModel):
    text: str


class _VetoPayload(BaseModel):
    round_id: str
    reason: str = "manual human veto"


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
) -> FastAPI:
    ad_dir = adapter_dir.resolve()
    adapter = load_adapter(ad_dir / "adapter.yaml")
    st = (state_dir or (ad_dir / ".rsi")).resolve()
    primary = adapter.score.primary
    sigma = adapter.noise.sigma

    app = FastAPI(title=f"RSI Dashboard — {adapter.name}", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["*"],
    )

    def _get_records():
        store = LedgerStore(st)
        store.reconcile()
        return store, store.list_records()

    @app.get("/api/overview")
    def api_overview() -> dict[str, Any]:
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
        store, records = _get_records()
        checkpoints = {c["round_id"]: c for c in store.list_checkpoints() if c["round_id"]}
        return {
            "primary_metric": primary,
            "records": [r.model_dump() for r in records],
            "checkpoints": checkpoints,
        }

    @app.get("/api/rounds/{round_id}")
    def api_round_detail(round_id: str) -> dict[str, Any]:
        store, _ = _get_records()
        rec = store.get_record(round_id)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"round {round_id} not found")
        diff_text = get_round_diff(st, rec.parent or "seed", rec.diff.sha) if rec.diff.sha else ""
        return {
            "primary_metric": primary,
            "record": rec.model_dump(),
            "trace": _load_trace(st, rec.trace),
            "diff_text": diff_text,
        }

    @app.get("/api/regression")
    def api_regression() -> dict[str, Any]:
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

    @app.get("/api/interventions")
    def api_get_interventions() -> dict[str, Any]:
        hitl = InterventionStore(st)
        data = hitl.load()
        data["mutable_paths"] = list(adapter.mutable)
        return data

    @app.post("/api/interventions/locks")
    def api_toggle_lock(body: _LockPayload) -> dict[str, Any]:
        hitl = InterventionStore(st)
        data = hitl.unlock_path(body.path) if body.action == "unlock" else hitl.lock_path(body.path)
        data["mutable_paths"] = list(adapter.mutable)
        return data

    @app.post("/api/interventions/rules")
    def api_add_rule(body: _RulePayload) -> dict[str, Any]:
        if not body.text.strip():
            raise HTTPException(status_code=400, detail="rule text cannot be empty")
        hitl = InterventionStore(st)
        data = hitl.add_rule(body.text)
        data["mutable_paths"] = list(adapter.mutable)
        return data

    @app.delete("/api/interventions/rules/{rule_id}")
    def api_delete_rule(rule_id: str) -> dict[str, Any]:
        hitl = InterventionStore(st)
        data = hitl.remove_rule(rule_id)
        data["mutable_paths"] = list(adapter.mutable)
        return data

    @app.post("/api/interventions/veto")
    def api_veto_round(body: _VetoPayload) -> dict[str, Any]:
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
        _, records = _get_records()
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
        }

    @app.get("/api/slices")
    def api_slices() -> dict[str, Any]:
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
            last_sig: tuple[int, str | None, str | None, str | None] | None = None
            while True:
                store, records = _get_records()
                cps = store.list_checkpoints()
                active = next((c for c in reversed(cps) if c["status"] != "done"), None)
                sig = (
                    len(records),
                    active["round_id"] if active else None,
                    active["stage"] if active else None,
                    active["status"] if active else None,
                )
                if sig != last_sig:
                    last_sig = sig
                    payload = json.dumps(
                        {
                            "count": len(records),
                            "latest": records[-1].round if records else None,
                            "active_round": active,
                        }
                    )
                    yield f"data: {payload}\n\n"
                await asyncio.sleep(0.8)

        return StreamingResponse(_event_gen(), media_type="text/event-stream")

    dist = web_dist_dir or (Path(__file__).resolve().parents[4] / "web" / "dist")
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=str(dist), html=True), name="static")
    else:
        @app.get("/", response_class=HTMLResponse)
        def _index_fallback() -> str:
            return (
                "<html><body style='font-family:system-ui;padding:32px'>"
                f"<h2>RSI Dashboard API ({adapter.name})</h2>"
                "<p>Read-only API is running at <code>/api/overview</code>, <code>/api/rounds</code>, "
                "<code>/api/trends</code>, <code>/api/slices</code>, <code>/api/stream</code>.</p>"
                "<p>Build the React UI with <code>cd web && npm install && npm run build</code>.</p>"
                "</body></html>"
            )

    return app
