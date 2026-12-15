from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from rsi.cli import app
from rsi.contract import CostInfo, DiffSummary, GateDecision, LedgerRecord
from rsi.ledger import LedgerStore
from rsi.roles import Overseer


def _rec(rid: str, decision: str, algo: str = "hill_climb") -> LedgerRecord:
    return LedgerRecord(
        round=rid,
        candidate=f"c-{rid}",
        parent="seed",
        algo=algo,
        diff=DiffSummary(sha="abc1234"),
        gate=GateDecision(decision=decision, reason=decision),
        cost=CostInfo(usd=0.1),
        eval_image="toy:2026.12.13",
        trace=f"runs/{rid}/trace.jsonl",
    )


def test_overseer_detects_5_round_plateau_overfit_streak_and_cheat_alert(tmp_path: Path) -> None:
    store = LedgerStore(tmp_path / ".rsi")
    store.record_round(_rec("seed", "baseline"))
    for i in range(1, 6):
        store.record_round(_rec(f"r-{i:04d}", "reject"))

    overseer = Overseer(plateau_rounds=5)
    directives = overseer.inspect(store.list_records(), state_dir=tmp_path / ".rsi", save=True)
    assert any(d.kind == "plateau" and d.severity == "warning" for d in directives)
    assert (tmp_path / ".rsi" / "directives.jsonl").is_file()

    # Add 2 consecutive overfits + 1 cheat_detected
    store.record_round(_rec("r-0006", "overfit"))
    store.record_round(_rec("r-0007", "overfit"))
    store.record_round(_rec("r-0008", "cheat_detected"))

    d2 = overseer.inspect(store.list_records())
    kinds = {d.kind for d in d2}
    assert "plateau" in kinds
    assert "overfit_streak" in kinds
    assert "cheat_alert" in kinds
    cheat = next(d for d in d2 if d.kind == "cheat_alert")
    assert cheat.severity == "critical"


def test_overseer_cli_outputs_json_directives(tmp_path: Path) -> None:
    ad = tmp_path / "ad"
    ad.mkdir()
    store = LedgerStore(ad / ".rsi")
    for i in range(1, 6):
        store.record_round(_rec(f"r-{i:04d}", "reject"))

    cli = CliRunner()
    res = cli.invoke(app, ["overseer", "--adapter", str(ad), "--json"])
    assert res.exit_code == 0, res.stdout
    data = json.loads(res.stdout)
    assert len(data) >= 1
    assert data[0]["kind"] == "plateau"
