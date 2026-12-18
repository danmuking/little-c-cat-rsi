from __future__ import annotations

import json
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from rsi.contract import CostInfo, DiffSummary, GateDecision, LedgerRecord, ScoreReportModel
from rsi.feedback import FeedbackStore
from rsi.hosting import HostingManager
from rsi.ledger import LedgerStore
from rsi.mcp import RsiMcpServer
from rsi.server import create_dashboard_app
from rsi.versions import ArtifactRepo


def _seed_hosted_adapter(tmp_path: Path) -> Path:
    ad = tmp_path / "adapters" / "hosted_biz"
    (ad / "artifact").mkdir(parents=True)
    (ad / "data").mkdir(parents=True)
    (ad / "artifact" / "app.py").write_text(
        "import sys\ndata = sys.stdin.read().strip()\nprint(f'v1:{data}')\n", encoding="utf-8"
    )
    (ad / "data" / "dev.jsonl").write_text(
        json.dumps({"case_id": "d-1", "group": "billing", "input": "hi", "gold": "v1:hi"}) + "\n", encoding="utf-8"
    )
    (ad / "data" / "holdout.jsonl").write_text(
        json.dumps({"case_id": "h-1", "group": "billing", "input": "ho", "gold": "v1:ho"}) + "\n", encoding="utf-8"
    )
    (ad / "adapter.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "hosted_biz",
                "artifact": {"root": "artifact/", "entry": "artifact/app.py"},
                "mutable": ["artifact/app.py"],
                "evaluate": {"runner": "external_harness", "image": "img:v1", "command": ["echo", "ok"]},
                "splits": {"dev": "data/dev.jsonl", "holdout": "data/holdout.jsonl"},
                "score": {"primary": "score", "fields": ["score"]},
            }
        ),
        encoding="utf-8",
    )
    (ad / "evolve.yaml").write_text(
        yaml.safe_dump({"adapter": "hosted_biz", "algo": "hyperband", "improver": {"kind": "mock"}}),
        encoding="utf-8",
    )

    st = ad / ".rsi"
    repo = ArtifactRepo(state_dir=st, artifact_source=ad / "artifact")
    seed_sha = repo.ensure_initialized()

    # Create a second promoted commit v2 in artifact.git
    wt = repo.create_worktree("r-0001", seed_sha)
    try:
        (wt / "app.py").write_text(
            "import sys\ndata = sys.stdin.read().strip()\nprint(f'v2-upgraded:{data}')\n", encoding="utf-8"
        )
        v2_sha = repo.commit_candidate(wt, "rsi: r-0001 v2")
        repo.set_champion(v2_sha)
    finally:
        repo.remove_worktree("r-0001")

    store = LedgerStore(st)
    store.verify_or_store_case_ids("dev", ["d-1"])
    store.verify_or_store_case_ids("holdout", ["h-1"])
    store.record_round(
        LedgerRecord(
            round="seed",
            candidate=f"c-{seed_sha[:7]}",
            parent=seed_sha,
            algo="hyperband",
            diff=DiffSummary(files=0, added=0, removed=0, sha=seed_sha),
            scores={"dev": {"score": 0.60}, "holdout": {"score": 0.58}},
            gate=GateDecision(decision="baseline", reason="initial", delta=0.0),
            cost=CostInfo(usd=0.0, tokens=0, wall_s=1.0),
            eval_image="img:v1",
            eval_image_digest="img:v1",
            trace="runs/seed/trace.jsonl",
        )
    )
    store.record_round(
        LedgerRecord(
            round="r-0001",
            candidate=f"c-{v2_sha[:7]}",
            parent=seed_sha,
            algo="hyperband",
            diff=DiffSummary(files=1, added=1, removed=1, sha=v2_sha),
            scores={"dev": {"score": 0.88}, "holdout": {"score": 0.85}},
            gate=GateDecision(decision="promote", reason="improved", delta=0.28),
            cost=CostInfo(usd=0.05, tokens=100, wall_s=2.0),
            eval_image="img:v1",
            eval_image_digest="img:v1",
            trace="runs/r-0001/trace.jsonl",
        )
    )
    rep = ScoreReportModel.model_validate(
        {
            "schema_version": "1",
            "split": "dev",
            "repeats": 1,
            "scores": {"score": 0.88},
            "repeat_scores": [{"score": 0.88}],
            "sigma": {"score": 0.0},
            "cases": [
                {"case_id": "d-1", "group": "billing", "weight": 1.0, "scores": {"score": 0.88}, "failures": [], "repeat_count": 1}
            ],
        }
    )
    (st / "champion_dev_score.json").write_text(rep.model_dump_json(), encoding="utf-8")
    return ad


def test_online_feedback_ingest_pii_redaction_and_versioned_split_merge(tmp_path: Path) -> None:
    ad = _seed_hosted_adapter(tmp_path)
    fb = FeedbackStore(ad / ".rsi")

    # Ingest 4 online badcases with PII
    r1 = fb.ingest(case_input="call 13812345678", expected="ok", group="refund", reason="missed intent")
    assert r1["duplicate"] is False
    assert r1["pii_redactions"]["phone"] == 1
    assert "13812345678" not in r1["item"]["input"]

    # Duplicate input in same group is deduplicated
    r_dup = fb.ingest(case_input="call 13812345678", expected="ok", group="refund")
    assert r_dup["duplicate"] is True

    fb.ingest(case_input="refund order 2", expected="ok", group="refund")
    fb.ingest(case_input="refund order 3", expected="ok", group="refund")
    fb.ingest(case_input="invoice 4", expected="ok", group="billing")

    merged = fb.merge_into_splits(ad, dev_ratio=0.7)
    assert merged["merged"] == 4
    assert merged["dev_added"] >= 2
    assert merged["holdout_added"] >= 1
    assert merged["version"]["version"] == "v2"

    # Case-ID fingerprint was explicitly refreshed so verify_or_store_case_ids succeeds!
    dev_ids = [json.loads(l)["case_id"] for l in (ad / "data" / "dev.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    ho_ids = [json.loads(l)["case_id"] for l in (ad / "data" / "holdout.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    LedgerStore(ad / ".rsi").verify_or_store_case_ids("dev", dev_ids)
    LedgerStore(ad / ".rsi").verify_or_store_case_ids("holdout", ho_ids)
    assert fb.list_inbox(status="pending") == []


def test_hosted_publish_rollback_invoke_and_openai_compat_endpoint(tmp_path: Path) -> None:
    ad = _seed_hosted_adapter(tmp_path)
    hm = HostingManager(ad)

    # Publish seed first as rel-001, then champion r-0001 as rel-002
    rel1 = hm.publish(round_id="seed", note="initial")
    assert rel1["release_id"] == "rel-001"
    out1 = hm.invoke("hello")
    assert out1["ok"] is True and out1["output"] == "v1:hello"

    rel2 = hm.publish(note="champion v2")
    assert rel2["release_id"] == "rel-002" and rel2["round_id"] == "r-0001"
    out2 = hm.invoke("hello")
    assert out2["ok"] is True and out2["output"] == "v2-upgraded:hello"

    # OpenAI-compatible /v1/chat/completions serves active rel-002
    client = TestClient(create_dashboard_app(ad, workspace_root=tmp_path))
    oai = client.post(
        "/v1/chat/completions",
        json={"model": "hosted_biz", "messages": [{"role": "user", "content": "ping"}]},
    )
    assert oai.status_code == 200
    assert oai.json()["choices"][0]["message"]["content"] == "v2-upgraded:ping"

    # Instant rollback to rel-001 via HTTP API
    rb = client.post("/api/hosted/rollback", json={"release_id": "rel-001"})
    assert rb.status_code == 200 and rb.json()["active"] is True
    oai_after = client.post(
        "/v1/chat/completions",
        json={"model": "hosted_biz", "messages": [{"role": "user", "content": "ping"}]},
    )
    assert oai_after.json()["choices"][0]["message"]["content"] == "v1:ping"


def test_mcp_stdio_jsonrpc_and_copilot_agent(tmp_path: Path) -> None:
    ad = _seed_hosted_adapter(tmp_path)
    mcp = RsiMcpServer(ad)

    init_resp = mcp.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_resp is not None and init_resp["result"]["serverInfo"]["name"] == "little-c-cat-rsi"

    list_resp = mcp.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    tool_names = {t["name"] for t in list_resp["result"]["tools"]}
    assert {"rsi_get_overview", "rsi_get_slices", "rsi_host_publish", "rsi_feedback_ingest", "rsi_intervene_add_rule"} <= tool_names

    call_resp = mcp.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "rsi_get_overview", "arguments": {}}})
    assert call_resp["result"]["isError"] is False
    parsed = json.loads(call_resp["result"]["content"][0]["text"])
    assert parsed["champion_round"] == "r-0001"

    # Built-in Web Copilot via FastAPI
    client = TestClient(create_dashboard_app(ad, workspace_root=tmp_path))
    chat = client.post("/api/copilot/chat", json={"message": "请分析当前状态，并帮我发布上线，另外添加约束：禁止修改字段名"})
    assert chat.status_code == 200
    body = chat.json()
    assert "hosted_biz" in body["reply"]
    action_tools = {a["tool_name"] for a in body["proposed_actions"]}
    assert "rsi_host_publish" in action_tools
    assert "rsi_intervene_add_rule" in action_tools

    # Execute user-confirmed action through /api/copilot/execute
    pub_action = next(a for a in body["proposed_actions"] if a["tool_name"] == "rsi_host_publish")
    ex = client.post("/api/copilot/execute", json={"tool_name": pub_action["tool_name"], "arguments": pub_action["arguments"]})
    assert ex.status_code == 200 and ex.json()["ok"] is True
    assert ex.json()["result"]["round_id"] == "r-0001"
