from __future__ import annotations

from rsi.contract import LedgerRecord


class HillClimbAlgo:
    name: str = "hill_climb"

    def select_parent(self, records: list[LedgerRecord], seed_ref: str) -> str:
        for rec in reversed(records):
            if rec.gate.decision in ("promote", "baseline") and rec.diff.sha:
                return rec.diff.sha
        return seed_ref
