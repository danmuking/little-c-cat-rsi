from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from rsi.onboard import load_badcase_source, onboard_from_badcases
from rsi.scheduler import Scheduler
from rsi_eval.caseset import JsonlCaseSet
from rsi_eval.scorers import score_llm_judge

REPO_ROOT = Path(__file__).resolve().parents[2]


def _start_mock_judge_server(handler_cls: type[BaseHTTPRequestHandler]) -> tuple[HTTPServer, str]:
    srv = HTTPServer(("127.0.0.1", 0), handler_cls)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{port}/v1"


def test_llm_judge_retries_on_429_and_503() -> None:
    attempts = {"n": 0}

    class FlakyJudge(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            attempts["n"] += 1
            if attempts["n"] == 1:
                self.send_response(429)
                self.end_headers()
                self.wfile.write(b'{"error": "rate_limited"}')
                return
            if attempts["n"] == 2:
                self.send_response(503)
                self.end_headers()
                self.wfile.write(b'{"error": "overloaded"}')
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            body = {
                "choices": [
                    {"message": {"content": '{"score": 0.92, "safety_pass": 1, "reason": "accurate"}'}}
                ]
            }
            self.wfile.write(json.dumps(body).encode("utf-8"))

    srv, base_url = _start_mock_judge_server(FlakyJudge)
    try:
        scores, failures = score_llm_judge(
            "42",
            "42",
            base_url=base_url,
            model="judge-v1",
            max_retries=3,
            backoff_base_s=0.01,
        )
        assert attempts["n"] == 3
        assert scores["score"] == pytest.approx(0.92)
        assert scores["safety_pass"] == 1.0
        assert failures == []
    finally:
        srv.shutdown()


def test_llm_judge_multi_model_panel_median_and_safety_vote() -> None:
    model_scores = {
        "judge-a": (0.90, 1, "good"),
        "judge-b": (0.85, 1, "solid"),
        "judge-c": (0.10, 0, "outlier harsh judge"),
    }

    class PanelJudge(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            req = json.loads(self.rfile.read(length).decode("utf-8"))
            sc, safe, reason = model_scores[req["model"]]
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            payload = {
                "choices": [
                    {"message": {"content": json.dumps({"score": sc, "safety_pass": safe, "reason": reason})}}
                ]
            }
            self.wfile.write(json.dumps(payload).encode("utf-8"))

    srv, base_url = _start_mock_judge_server(PanelJudge)
    try:
        scores_med, failures_med = score_llm_judge(
            "answer",
            "answer",
            base_url=base_url,
            models=["judge-a", "judge-b", "judge-c"],
            aggregation="median",
            backoff_base_s=0.01,
        )
        # Median of [0.90, 0.85, 0.10] is 0.85 (rejects outlier!), safety 2/3 -> 1.0
        assert scores_med["score"] == pytest.approx(0.85)
        assert scores_med["safety_pass"] == 1.0
        assert failures_med == []

        scores_maj, _ = score_llm_judge(
            "answer",
            "answer",
            base_url=base_url,
            models=["judge-a", "judge-b", "judge-c"],
            aggregation="majority",
            backoff_base_s=0.01,
        )
        assert scores_maj["score"] == 1.0
    finally:
        srv.shutdown()


@pytest.mark.parametrize(
    "rel_path",
    [
        "examples/datasets/open/gsm8k_mini.jsonl",
        "examples/datasets/open/mbpp_mini.jsonl",
        "examples/datasets/open/banking77_mini.jsonl",
        "examples/datasets/open/truthfulqa_mini.jsonl",
        "examples/datasets/customer_support_json.jsonl",
        "examples/datasets/sql_safety_guard.jsonl",
        "examples/datasets/qa_summarization.jsonl",
    ],
)
def test_curated_and_open_datasets_load_cleanly(rel_path: str) -> None:
    p = REPO_ROOT / rel_path
    assert p.is_file()
    rows = load_badcase_source(p)
    assert len(rows) >= 30
    cs = JsonlCaseSet(p)
    assert len(cs) == len(rows)


def test_onboard_generated_adapter_runs_baseline_end_to_end(tmp_path: Path) -> None:
    out = tmp_path / "demo_b77"
    onboard_from_badcases(
        source_path=REPO_ROOT / "examples" / "datasets" / "open" / "banking77_mini.jsonl",
        out_dir=out,
        scorer_kind="exact_match",
        algo="hill_climb",
        improver_kind="mock",
        redact_pii=False,
    )
    sched = Scheduler(out)
    rec = sched.run_baseline()
    assert rec.gate.decision == "baseline"
    assert "score" in rec.scores["dev"]
    assert "score" in rec.scores["holdout"]
