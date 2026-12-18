from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from rsi.contract import CostInfo, DiffSummary, GateDecision, LedgerRecord, ScoreReportModel
from rsi.ledger import LedgerStore
from rsi.server import create_dashboard_app
from rsi.versions import ArtifactRepo


def _make_adapter(root: Path, name: str) -> Path:
    ad = root / "adapters" / name
    (ad / "artifact").mkdir(parents=True)
    (ad / "data").mkdir(parents=True)
    (ad / "artifact" / "prompt.md").write_text("v1\n", encoding="utf-8")
    (ad / "data" / "dev.jsonl").write_text(json.dumps({"case_id": "d-1", "group": "g1", "input": {}, "gold": {}}) + "\n", encoding="utf-8")
    (ad / "data" / "holdout.jsonl").write_text(json.dumps({"case_id": "h-1", "group": "g1", "input": {}, "gold": {}}) + "\n", encoding="utf-8")
    (ad / "adapter.yaml").write_text(
        yaml.safe_dump(
            {
                "name": name,
                "artifact": {"root": "artifact/", "entry": "artifact/prompt.md"},
                "mutable": ["artifact/prompt.md"],
                "evaluate": {"runner": "external_harness", "image": "img:v1", "command": ["echo", "ok"]},
                "splits": {"dev": "data/dev.jsonl", "holdout": "data/holdout.jsonl"},
                "score": {"primary": "score", "fields": ["score"]},
            }
        ),
        encoding="utf-8",
    )
    (ad / "evolve.yaml").write_text(
        yaml.safe_dump({"adapter": name, "algo": "hill_climb", "improver": {"kind": "mock"}}),
        encoding="utf-8",
    )
    return ad


def test_full_web_control_api_onboard_switch_job_status_and_zip_export(tmp_path: Path) -> None:
    ad1 = _make_adapter(tmp_path, "alpha_biz")
    _ = _make_adapter(tmp_path, "beta_biz")

    # Seed alpha_biz with a real git repo + ledger champion so ZIP export works end-to-end
    st1 = ad1 / ".rsi"
    repo = ArtifactRepo(state_dir=st1, artifact_source=ad1 / "artifact")
    seed_sha = repo.ensure_initialized()
    store = LedgerStore(st1)
    store.record_round(
        LedgerRecord(
            round="seed",
            candidate=f"c-{seed_sha[:7]}",
            parent=seed_sha,
            algo="hill_climb",
            diff=DiffSummary(files=0, added=0, removed=0, sha=seed_sha),
            scores={"dev": {"score": 0.65}, "holdout": {"score": 0.62}},
            gate=GateDecision(decision="baseline", reason="initial", delta=0.0),
            cost=CostInfo(usd=0.0, tokens=0, wall_s=1.0),
            eval_image="img:v1",
            eval_image_digest="img:v1",
            trace="runs/seed/trace.jsonl",
        )
    )
    rep = ScoreReportModel.model_validate(
        {
            "schema_version": "1",
            "split": "dev",
            "repeats": 1,
            "scores": {"score": 0.65},
            "repeat_scores": [{"score": 0.65}],
            "sigma": {"score": 0.0},
            "cases": [{"case_id": "d-1", "group": "g1", "weight": 1.0, "scores": {"score": 0.65}, "failures": [], "repeat_count": 1}],
        }
    )
    (st1 / "seed_dev_score.json").write_text(rep.model_dump_json(), encoding="utf-8")
    (st1 / "champion_dev_score.json").write_text(rep.model_dump_json(), encoding="utf-8")

    client = TestClient(create_dashboard_app(ad1, workspace_root=tmp_path))

    # 1. Discover multiple adapters
    r_ads = client.get("/api/adapters")
    assert r_ads.status_code == 200
    names = {a["name"] for a in r_ads.json()["adapters"]}
    assert {"alpha_biz", "beta_biz"} <= names

    # 2. Export preview + ZIP download
    r_prev = client.get("/api/export/preview")
    assert r_prev.status_code == 200
    assert "alpha_biz" in r_prev.json()["pr_description"]

    r_zip = client.get("/api/export/download")
    assert r_zip.status_code == 200
    assert r_zip.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(r_zip.content), "r") as zf:
        znames = set(zf.namelist())
        assert "PR_DESCRIPTION.md" in znames
        assert "manifest.json" in znames
        assert "candidate.patch" in znames
        assert "REGRESSION_REPORT.md" in znames
        assert "artifact/prompt.md" in znames

    # 3. Browser one-click onboard from CSV with PII redaction -> auto-switches active adapter!
    csv_text = (
        "case_id,group,input,expected\n"
        'c1,pay,"phone 13812345678","ok"\n'
        'c2,pay,"email user@corp.com","ok"\n'
        'c3,refund,"order 99","ok"\n'
        'c4,refund,"order 100","ok"\n'
    )
    r_onb = client.post(
        "/api/onboard",
        json={
            "name": "gamma_biz",
            "filename": "bad.csv",
            "content_text": csv_text,
            "scorer_kind": "contains",
            "algo": "hyperband",
            "artifact_kind": "prompt",
            "redact_pii": True,
        },
    )
    assert r_onb.status_code == 200
    body = r_onb.json()
    assert body["adapter_name"] == "gamma_biz"
    assert body["total_cases"] == 4
    assert body["pii_redactions"]["phone"] == 1
    assert body["pii_redactions"]["email"] == 1

    # Active adapter should now be gamma_biz
    r_ov = client.get("/api/overview")
    assert r_ov.status_code == 200
    assert r_ov.json()["adapter"] == "gamma_biz"

    # 4. Switch back to beta_biz
    r_sel = client.post("/api/adapters/select", json={"path": str(tmp_path / "adapters" / "beta_biz")})
    assert r_sel.status_code == 200
    assert client.get("/api/overview").json()["adapter"] == "beta_biz"

    # 5. Job status & safe stop when idle
    r_job = client.get("/api/job/status")
    assert r_job.status_code == 200
    assert r_job.json()["running"] is False
    r_stop = client.post("/api/job/stop")
    assert r_stop.status_code == 200
    assert r_stop.json()["running"] is False
