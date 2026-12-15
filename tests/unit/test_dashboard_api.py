from __future__ import annotations

import json
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from rsi.contract import CostInfo, DiffSummary, GateDecision, LedgerRecord, ScoreReportModel
from rsi.ledger import LedgerStore, RoundTracer
from rsi.server import create_dashboard_app


def _seed_dashboard_adapter(tmp_path: Path) -> Path:
    ad = tmp_path / "dash_ad"
    (ad / "artifact").mkdir(parents=True)
    (ad / "data").mkdir(parents=True)
    (ad / "adapter.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "dash_ad",
                "artifact": {"root": "artifact/", "entry": "artifact/a.py"},
                "mutable": ["artifact/a.py"],
                "evaluate": {"image": "toy:2026.12.13", "command": ["python3", "/eval/main.py"]},
                "splits": {"dev": "data/dev.jsonl", "holdout": "data/holdout.jsonl"},
                "score": {"primary": "field_f1", "fields": ["field_f1"]},
                "noise": {"repeats": 3, "sigma": 0.005},
            }
        ),
        encoding="utf-8",
    )
    st = ad / ".rsi"
    store = LedgerStore(st)
    store.record_round(
        LedgerRecord(
            round="seed",
            candidate="c-seed",
            parent="seed",
            algo="hill_climb",
            diff=DiffSummary(sha="aaa0000"),
            scores={"dev": {"field_f1": 0.50}, "holdout": {"field_f1": 0.48}},
            gate=GateDecision(decision="baseline", reason="initial"),
            cost=CostInfo(usd=0.0, wall_s=1.0),
            eval_image="toy:2026.12.13",
            trace="runs/seed/trace.jsonl",
        )
    )
    store.record_round(
        LedgerRecord(
            round="r-0001",
            candidate="c-111",
            parent="seed",
            algo="hill_climb",
            diff=DiffSummary(files=2, added=12, removed=3, sha="bbb1111"),
            scores={"dev": {"field_f1": 0.72}, "holdout": {"field_f1": 0.70}},
            gate=GateDecision(decision="promote", reason="strict_improvement", delta=0.22),
            cost=CostInfo(usd=0.45, tokens=1200, wall_s=15.0),
            eval_image="toy:2026.12.14",
            trace="runs/r-0001/trace.jsonl",
        )
    )
    RoundTracer(st / "runs" / "r-0001" / "trace.jsonl").emit("gate", "dev_decision", decision="promote")

    champ_dev = ScoreReportModel.model_validate(
        {
            "schema_version": "1",
            "split": "dev",
            "repeats": 3,
            "scores": {"field_f1": 0.72},
            "repeat_scores": [{"field_f1": 0.72}] * 3,
            "sigma": {"field_f1": 0.005},
            "cases": [
                {"case_id": "c-1", "group": "nginx", "weight": 1.0, "scores": {"field_f1": 0.90}, "failures": [], "repeat_count": 3},
                {"case_id": "c-2", "group": "worker", "weight": 1.0, "scores": {"field_f1": 0.54}, "failures": [{"field": "code", "kind": "wrong"}], "repeat_count": 3},
            ],
        }
    )
    (st / "champion_dev_score.json").write_text(champ_dev.model_dump_json(), encoding="utf-8")
    return ad


def test_dashboard_four_screen_endpoints(tmp_path: Path) -> None:
    ad = _seed_dashboard_adapter(tmp_path)
    app = create_dashboard_app(ad)
    client = TestClient(app)

    # Screen 1: Overview (运转) — 3-metric simultaneous readout
    ov = client.get("/api/overview").json()
    assert ov["adapter"] == "dash_ad"
    assert ov["total_rounds"] == 1
    assert ov["promotes"] == 1
    assert ov["champion_round"] == "r-0001"
    assert ov["metrics"]["dev"] == 0.72
    assert ov["metrics"]["holdout"] == 0.70
    assert ov["metrics"]["sealed"] is None

    # Screen 2: Round Inspector (一轮)
    rounds = client.get("/api/rounds").json()
    assert len(rounds["records"]) == 2
    r1 = client.get("/api/rounds/r-0001").json()
    assert r1["record"]["round"] == "r-0001"
    assert len(r1["trace"]) == 1

    # Screen 3: Trends (趋势) with ±3σ band & image version change marker
    tr = client.get("/api/trends").json()
    assert tr["sigma"] == 0.005
    assert tr["noise_band"] == 0.015
    assert len(tr["points"]) == 2
    assert len(tr["image_changes"]) == 1
    assert tr["image_changes"][0]["round"] == "r-0001"

    # Screen 4: Slices (切片)
    sl = client.get("/api/slices").json()
    by_group = {g["group"]: g["score"] for g in sl["groups"]}
    assert by_group["nginx"] == 0.90
    assert by_group["worker"] == 0.54
