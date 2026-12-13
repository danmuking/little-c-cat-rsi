from __future__ import annotations

import json
from pathlib import Path

import pytest

from rsi.contract import CostInfo, DiffSummary, GateDecision, LedgerRecord
from rsi.ledger import LedgerStore, RoundTracer


def _make_record(round_id: str, decision: str, sha: str, dev_score: float, usd: float = 0.5) -> LedgerRecord:
    return LedgerRecord(
        round=round_id,
        candidate=f"c-{round_id}",
        parent="seed",
        algo="hill_climb",
        diff=DiffSummary(files=1, added=5, removed=2, sha=sha),
        scores={"dev": {"field_f1": dev_score}},
        gate=GateDecision(decision=decision, reason="test", delta=0.05),
        cost=CostInfo(usd=usd, tokens=1000, wall_s=1.2),
        eval_image="rsi-eval-logparse:2026.12.13",
        trace=f"runs/{round_id}/trace.jsonl",
    )


def test_record_round_dual_writes_sqlite_and_jsonl_and_replays_champion(tmp_path: Path) -> None:
    store = LedgerStore(tmp_path / ".rsi")
    assert store.next_round_id() == "r-0001"
    assert store.replay_champion() == (None, None)

    store.save_checkpoint("r-0001", "select", parent_ref="seed")
    assert store.get_incomplete_round() is not None
    store.record_round(_make_record("r-0001", "promote", "aaa1111", 0.70, usd=1.2))
    store.mark_checkpoint_done("r-0001")
    assert store.get_incomplete_round() is None

    store.record_round(_make_record("r-0002", "reject", "bbb2222", 0.69, usd=0.8))
    store.record_round(_make_record("r-0003", "promote", "ccc3333", 0.78, usd=1.5))

    assert store.next_round_id() == "r-0004"
    assert store.total_cost_usd() == pytest.approx(3.5)
    assert len(store.list_records()) == 3
    assert store.replay_champion() == ("r-0003", "ccc3333")


def test_reconcile_recovers_truncated_jsonl_and_missing_jsonl_sync(tmp_path: Path) -> None:
    state_dir = tmp_path / ".rsi"
    store = LedgerStore(state_dir)
    store.record_round(_make_record("r-0001", "promote", "aaa1111", 0.70))
    store.record_round(_make_record("r-0002", "promote", "bbb2222", 0.75))

    # Simulate crash: drop second line and leave a corrupted truncated JSON line
    jsonl = state_dir / "ledger.jsonl"
    first_line = jsonl.read_text(encoding="utf-8").splitlines()[0]
    jsonl.write_text(first_line + "\n{\"round\":\"r-0002\",\"broken\":", encoding="utf-8")

    store.reconcile()
    lines = [l for l in jsonl.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(lines) == 2
    assert json.loads(lines[0])["round"] == "r-0001"
    assert json.loads(lines[1])["round"] == "r-0002"
    assert store.replay_champion() == ("r-0002", "bbb2222")


def test_case_id_fingerprint_detects_drift(tmp_path: Path) -> None:
    store = LedgerStore(tmp_path / ".rsi")
    store.verify_or_store_case_ids("dev", ["c-1", "c-2", "c-3"])
    store.verify_or_store_case_ids("dev", ["c-3", "c-1", "c-2"])  # same set, order-independent

    with pytest.raises(ValueError, match="case_id"):
        store.verify_or_store_case_ids("dev", ["c-1", "c-2", "c-999"])


def test_round_tracer_writes_structured_jsonl(tmp_path: Path) -> None:
    trace_file = tmp_path / "runs" / "r-0001" / "trace.jsonl"
    tracer = RoundTracer(trace_file)
    tracer.emit("select", "parent_selected", parent="seed")
    tracer.emit("gate", "decision", decision="promote", delta=0.05)

    lines = [json.loads(l) for l in trace_file.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(lines) == 2
    assert lines[0]["stage"] == "select"
    assert lines[0]["event"] == "parent_selected"
    assert lines[1]["decision"] == "promote"
