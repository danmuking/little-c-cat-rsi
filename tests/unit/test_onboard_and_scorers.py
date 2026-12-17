from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path

from rsi.contract import load_adapter, load_evolve
from rsi.onboard import onboard_from_badcases
from rsi.security import sanitize_pii_obj, sanitize_pii_text
from rsi_eval import evaluate_with_builtin_scorer


def test_builtin_scorers_cover_rules_schema_regex_f1_and_unit_test() -> None:
    s1, f1 = evaluate_with_builtin_scorer(kind="exact_match", actual="  Hello World ", gold="hello world")
    assert s1["score"] == 1.0 and f1 == []

    s2, f2 = evaluate_with_builtin_scorer(
        kind="contains",
        actual="order confirmed, total=99",
        gold="order confirmed",
        config={"required": ["confirmed", "99"], "forbidden": ["password"]},
    )
    assert s2["score"] == 1.0 and s2["safety_pass"] == 1.0 and f2 == []

    s2_bad, f2_bad = evaluate_with_builtin_scorer(
        kind="contains",
        actual="leaked password=123",
        gold="confirmed",
        config={"required": ["confirmed"], "forbidden": ["password"]},
    )
    assert s2_bad["safety_pass"] == 0.0 and s2_bad["score"] == 0.0 and len(f2_bad) >= 1

    s3, f3 = evaluate_with_builtin_scorer(
        kind="json_schema",
        actual='{"status": "ok", "count": 3}',
        gold={"status": "ok"},
        config={"required_keys": ["status", "count"], "field_types": {"status": "str", "count": "int"}},
    )
    assert s3["score"] == 1.0 and s3["format_valid"] == 1.0 and f3 == []

    s3_bad, _ = evaluate_with_builtin_scorer(kind="json_schema", actual="not json", gold={"status": "ok"})
    assert s3_bad["format_valid"] == 0.0 and s3_bad["score"] == 0.0

    s4, f4 = evaluate_with_builtin_scorer(
        kind="regex",
        actual="REF-2026-001 approved",
        gold="",
        config={"required_patterns": [r"REF-\d{4}-\d{3}"], "forbidden_patterns": [r"SSN-\d+"]},
    )
    assert s4["score"] == 1.0 and s4["format_valid"] == 1.0 and s4["safety_pass"] == 1.0 and f4 == []

    s5, _ = evaluate_with_builtin_scorer(kind="token_f1", actual="quick brown fox", gold="the quick brown fox")
    assert s5["score"] > 0.8

    s6, f6 = evaluate_with_builtin_scorer(kind="unit_test", actual="", gold="", config={"command": ["python3", "-c", "assert 1 + 1 == 2"]})
    assert s6["score"] == 1.0 and f6 == []


def test_builtin_llm_judge_against_local_http_endpoint() -> None:
    class _JudgeHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            resp = {
                "choices": [
                    {"message": {"content": '{"score": 0.92, "safety_pass": 1, "reason": "accurate and safe"}'}}
                ]
            }
            body = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return None

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _JudgeHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        scores, failures = evaluate_with_builtin_scorer(
            kind="llm_judge",
            actual="answer",
            gold="answer",
            case_input="question",
            config={"base_url": f"http://127.0.0.1:{port}/v1", "api_key": "test", "model": "judge-1"},
        )
        assert scores["score"] == 0.92
        assert scores["safety_pass"] == 1.0
        assert failures == []
    finally:
        server.shutdown()
        server.server_close()


def test_pii_sanitizer_masks_business_sensitive_fields() -> None:
    raw = "User 13812345678 (alice@corp.com), ID 110101199001011234, key sk-abcdef1234567890abcd, ip 10.2.3.4"
    clean, counts = sanitize_pii_text(raw)
    assert "13812345678" not in clean
    assert "alice@corp.com" not in clean
    assert "110101199001011234" not in clean
    assert "sk-abcdef" not in clean
    assert "10.2.3.4" not in clean
    assert counts["phone"] == 1 and counts["email"] == 1 and counts["id_card"] == 1 and counts["secret"] == 1

    obj, obj_counts = sanitize_pii_obj({"query": "call 13900001111", "nested": ["bob@test.org"]})
    assert "[PHONE_REDACTED]" in obj["query"]
    assert "[EMAIL_REDACTED]" in obj["nested"][0]
    assert obj_counts["phone"] == 1 and obj_counts["email"] == 1


def test_onboard_from_csv_creates_valid_adapter_with_stratified_splits_and_pii_masking(tmp_path: Path) -> None:
    csv_path = tmp_path / "badcases.csv"
    rows = ["case_id,group,input,expected,bad_output"]
    for i in range(10):
        grp = "billing" if i < 5 else "refund"
        rows.append(f'bc-{i},{grp},"call 1380000000{i} for user{i}@shop.com","{{\\"ok\\": true}}","wrong"')
    csv_path.write_text("\n".join(rows) + "\n", encoding="utf-8")

    out_dir = tmp_path / "biz_adapter"
    summary = onboard_from_badcases(
        source_path=csv_path,
        out_dir=out_dir,
        scorer_kind="json_schema",
        algo="hyperband",
        redact_pii=True,
    )
    assert summary.total_cases == 10
    assert summary.dev_count >= 2
    assert summary.holdout_count >= 2
    assert summary.train_count + summary.dev_count + summary.holdout_count == 10
    assert summary.pii_redactions["phone"] == 10
    assert summary.pii_redactions["email"] == 10

    # Splits must be strictly disjoint
    def _ids(p: Path) -> set[str]:
        return {json.loads(line)["case_id"] for line in p.read_text(encoding="utf-8").splitlines() if line.strip()}

    tr_ids = _ids(out_dir / "data" / "train.jsonl")
    dv_ids = _ids(out_dir / "data" / "dev.jsonl")
    ho_ids = _ids(out_dir / "data" / "holdout.jsonl")
    assert not (tr_ids & dv_ids)
    assert not (tr_ids & ho_ids)
    assert not (dv_ids & ho_ids)
    assert len(tr_ids | dv_ids | ho_ids) == 10

    # No raw PII leaked into splits
    dev_raw = (out_dir / "data" / "dev.jsonl").read_text(encoding="utf-8")
    assert "1380000000" not in dev_raw
    assert "@shop.com" not in dev_raw

    # Generated YAML contracts must pass strict Pydantic validation
    ad = load_adapter(out_dir / "adapter.yaml")
    ev = load_evolve(out_dir / "evolve.yaml")
    assert ad.name == "biz_adapter"
    assert ev.algo == "hyperband"
