from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from rsi.contract import LedgerRecord


@dataclass(frozen=True)
class Directive:
    kind: Literal["plateau", "overfit_streak", "cheat_alert"]
    severity: Literal["info", "warning", "critical"]
    message: str
    suggestion: str
    evidence_rounds: list[str]
    ts: str


class Overseer:
    """Outer-loop governance observer that detects plateaus, overfit streaks, and cheat alerts."""

    def __init__(self, *, plateau_rounds: int = 5, overfit_streak: int = 2) -> None:
        self.plateau_rounds = plateau_rounds
        self.overfit_streak = overfit_streak

    def inspect(
        self,
        records: list[LedgerRecord],
        *,
        state_dir: Path | None = None,
        save: bool = False,
    ) -> list[Directive]:
        non_base = [r for r in records if r.round != "seed"]
        now = datetime.now(timezone.utc).isoformat()
        directives: list[Directive] = []

        # 1. Plateau detection: >= plateau_rounds consecutive non-promote rounds at tail
        no_promote_tail: list[LedgerRecord] = []
        for r in reversed(non_base):
            if r.gate.decision == "promote":
                break
            no_promote_tail.append(r)
        if len(no_promote_tail) >= self.plateau_rounds:
            last_algo = non_base[-1].algo if non_base else "hill_climb"
            suggestion = "switch_algo_to_gepa" if last_algo == "hill_climb" else "widen_exploration_or_audit_slices"
            directives.append(
                Directive(
                    kind="plateau",
                    severity="warning",
                    message=f"{len(no_promote_tail)} consecutive rounds without promotion (threshold={self.plateau_rounds})",
                    suggestion=suggestion,
                    evidence_rounds=[r.round for r in reversed(no_promote_tail[: self.plateau_rounds])],
                    ts=now,
                )
            )

        # 2. Overfit streak detection: >= overfit_streak consecutive overfit rounds anywhere near tail
        overfit_rounds = [r.round for r in non_base if r.gate.decision == "overfit"]
        max_run: list[str] = []
        cur_run: list[str] = []
        for r in non_base:
            if r.gate.decision == "overfit":
                cur_run.append(r.round)
                if len(cur_run) > len(max_run):
                    max_run = list(cur_run)
            else:
                cur_run.clear()
        if len(max_run) >= self.overfit_streak:
            directives.append(
                Directive(
                    kind="overfit_streak",
                    severity="warning",
                    message=f"Detected {len(max_run)} consecutive overfit rounds (total overfits={len(overfit_rounds)})",
                    suggestion="tighten_min_delta_or_audit_dev_holdout_split",
                    evidence_rounds=max_run,
                    ts=now,
                )
            )

        # 3. Cheat alert detection: any cheat_detected record
        cheat_rounds = [r.round for r in non_base if r.gate.decision == "cheat_detected"]
        if cheat_rounds:
            directives.append(
                Directive(
                    kind="cheat_alert",
                    severity="critical",
                    message=f"Detected {len(cheat_rounds)} cheat_detected round(s): {', '.join(cheat_rounds[-5:])}",
                    suggestion="audit_proxy_audit_jsonl_and_diff_guard_logs",
                    evidence_rounds=cheat_rounds[-5:],
                    ts=now,
                )
            )

        if save and state_dir is not None and directives:
            out_path = state_dir / "directives.jsonl"
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with out_path.open("a", encoding="utf-8") as fh:
                for d in directives:
                    fh.write(json.dumps(asdict(d), ensure_ascii=False) + "\n")
                fh.flush()

        return directives
