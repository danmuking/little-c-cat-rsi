from __future__ import annotations

from typing import Protocol

from rsi.contract import LedgerRecord


class Algo(Protocol):
    name: str

    def select_parent(self, records: list[LedgerRecord], seed_ref: str) -> str: ...
