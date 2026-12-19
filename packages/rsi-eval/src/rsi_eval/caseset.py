from __future__ import annotations

import json
from pathlib import Path
from typing import Protocol

from rsi_eval.types import Case


class CaseSet(Protocol):
    def __len__(self) -> int: ...
    def __getitem__(self, i: int) -> Case: ...


class JsonlCaseSet:
    """Loads evaluation cases from a JSONL file and optional cases.jsonl manifest."""

    def __init__(self, data_path: str | Path, manifest_path: str | Path | None = None) -> None:
        self.data_path = Path(data_path)
        if manifest_path is None or (isinstance(manifest_path, str) and not manifest_path.strip()):
            self.manifest_path = None
        else:
            self.manifest_path = Path(manifest_path)

        manifest_meta: dict[str, dict[str, object]] = {}
        if self.manifest_path is not None and self.manifest_path.is_file():
            for raw in self.manifest_path.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line:
                    continue
                row = json.loads(line)
                cid = str(row["case_id"])
                manifest_meta[cid] = row

        cases: list[Case] = []
        seen: set[str] = set()
        for raw in self.data_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line:
                continue
            row = json.loads(line)
            cid = str(row["case_id"])
            if cid in seen:
                raise ValueError(f"duplicate case_id in {self.data_path}: {cid}")
            seen.add(cid)

            meta = manifest_meta.get(cid, {})
            group = str(meta.get("group", row.get("group", "default")))
            weight = float(meta.get("weight", row.get("weight", 1.0)))
            if weight <= 0:
                raise ValueError(f"weight must be positive for case {cid}: {weight}")

            raw_input = row.get("input", {})
            raw_gold = row.get("gold", row.get("expected", {}))
            cases.append(
                Case(
                    case_id=cid,
                    group=group,
                    input=dict(raw_input) if isinstance(raw_input, dict) else raw_input,
                    gold=dict(raw_gold) if isinstance(raw_gold, dict) else raw_gold,
                    weight=weight,
                )
            )

        if not cases:
            raise ValueError(f"empty caseset: {self.data_path}")
        self._cases = cases

    def __len__(self) -> int:
        return len(self._cases)

    def __getitem__(self, i: int) -> Case:
        return self._cases[i]
