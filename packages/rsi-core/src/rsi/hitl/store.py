from __future__ import annotations

import fnmatch
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rsi.algo import ExperienceStore
from rsi.ledger import LedgerStore
from rsi.versions import ArtifactRepo


class InterventionStore:
    """Persistent Human-in-the-Loop (HITL) control store (.rsi/interventions.json).

    Supports:
    - Locking critical business files/paths (enforced structurally by diff validation).
    - Adding/removing mid-run business rules injected into every subsequent Improver prompt.
    - Manually vetoing promoted rounds with automatic champion rollback & EXPERIENCE.md feedback.
    """

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir.resolve()
        self.path = self.state_dir / "interventions.json"

    def load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"locked_paths": [], "extra_rules": [], "vetoed_rounds": {}}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {"locked_paths": [], "extra_rules": [], "vetoed_rounds": {}}
        return {
            "locked_paths": list(data.get("locked_paths", [])),
            "extra_rules": list(data.get("extra_rules", [])),
            "vetoed_rounds": dict(data.get("vetoed_rounds", {})),
        }

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def lock_path(self, pattern: str) -> dict[str, Any]:
        data = self.load()
        p = pattern.strip()
        if p and p not in data["locked_paths"]:
            data["locked_paths"].append(p)
            self._save(data)
        return data

    def unlock_path(self, pattern: str) -> dict[str, Any]:
        data = self.load()
        data["locked_paths"] = [x for x in data["locked_paths"] if x != pattern.strip()]
        self._save(data)
        return data

    def add_rule(self, text: str) -> dict[str, Any]:
        data = self.load()
        rule_id = f"rule-{len(data['extra_rules']) + 1:03d}"
        data["extra_rules"].append(
            {
                "id": rule_id,
                "text": text.strip(),
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        self._save(data)
        return data

    def remove_rule(self, rule_id: str) -> dict[str, Any]:
        data = self.load()
        data["extra_rules"] = [r for r in data["extra_rules"] if r.get("id") != rule_id]
        self._save(data)
        return data

    def veto_round(
        self,
        round_id: str,
        reason: str,
        *,
        artifact_source: Path | None = None,
    ) -> dict[str, Any]:
        data = self.load()
        data["vetoed_rounds"][round_id] = {
            "reason": reason.strip() or "manual human veto",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        self._save(data)

        # Record feedback in EXPERIENCE.md so subsequent rounds avoid the vetoed direction
        exp = ExperienceStore(self.state_dir / "EXPERIENCE.md")
        exp.append_lesson(
            round_id=round_id,
            decision="human_veto",
            delta=None,
            summary=f"HUMAN VETO on {round_id}: {reason.strip() or 'manual veto'}",
            files=[],
        )

        # Roll back git champion pointer to the latest non-vetoed promoted/baseline round
        store = LedgerStore(self.state_dir)
        vetoed_set = set(data["vetoed_rounds"].keys())
        new_champ_round, new_champ_sha = store.replay_champion(vetoed_rounds=vetoed_set)
        if new_champ_sha and (self.state_dir / "artifact.git").exists() and artifact_source is not None:
            repo = ArtifactRepo(state_dir=self.state_dir, artifact_source=artifact_source)
            repo.set_champion(new_champ_sha)

        return {
            "interventions": data,
            "new_champion_round": new_champ_round,
            "new_champion_sha": (new_champ_sha or "")[:7],
        }

    def vetoed_round_ids(self) -> set[str]:
        return set(self.load()["vetoed_rounds"].keys())

    def effective_mutable(self, mutable_paths: list[str]) -> list[str]:
        """Remove any path locked by a human operator from the allowed mutable list."""
        locked = self.load()["locked_paths"]
        if not locked:
            return list(mutable_paths)
        allowed: list[str] = []
        for mp in mutable_paths:
            if any(fnmatch.fnmatch(mp, pat) or mp == pat or mp.endswith("/" + pat) for pat in locked):
                continue
            allowed.append(mp)
        return allowed

    def render_prompt_block(self) -> str:
        data = self.load()
        locked = data["locked_paths"]
        rules = data["extra_rules"]
        vetoed = data["vetoed_rounds"]
        if not locked and not rules and not vetoed:
            return ""
        lines = ["## Human-in-the-Loop Business Constraints (MANDATORY)"]
        if locked:
            lines.append(f"- LOCKED (do NOT modify): {', '.join(locked)}")
        for r in rules:
            lines.append(f"- [{r['id']}] {r['text']}")
        if vetoed:
            lines.append("- Previously VETOED rounds (do NOT repeat these approaches):")
            for rid, info in list(vetoed.items())[-5:]:
                lines.append(f"  - {rid}: {info.get('reason', '')}")
        return "\n".join(lines) + "\n"
