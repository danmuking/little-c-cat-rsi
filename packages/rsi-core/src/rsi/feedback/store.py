from __future__ import annotations

import hashlib
import json
import os
import random
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rsi.contract import load_adapter
from rsi.ledger import LedgerStore
from rsi.security.pii import sanitize_pii_obj


class FeedbackStore:
    """Online badcase feedback inbox & versioned dataset merge (.rsi/feedback_inbox.jsonl)."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir.resolve()
        self.inbox_path = self.state_dir / "feedback_inbox.jsonl"
        self.versions_path = self.state_dir / "dataset_versions.json"

    def _read_all_inbox(self) -> list[dict[str, Any]]:
        if not self.inbox_path.is_file():
            return []
        out: list[dict[str, Any]] = []
        for raw in self.inbox_path.read_text(encoding="utf-8").splitlines():
            s = raw.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
                if isinstance(obj, dict):
                    out.append(obj)
            except json.JSONDecodeError:
                continue
        return out

    def _write_all_inbox(self, items: list[dict[str, Any]]) -> None:
        self.inbox_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.inbox_path.with_suffix(".jsonl.tmp")
        tmp.write_text(
            "\n".join(json.dumps(it, ensure_ascii=False) for it in items) + ("\n" if items else ""),
            encoding="utf-8",
        )
        os.replace(tmp, self.inbox_path)

    def list_versions(self) -> list[dict[str, Any]]:
        if not self.versions_path.is_file():
            return []
        try:
            data = json.loads(self.versions_path.read_text(encoding="utf-8"))
            return list(data.get("versions", [])) if isinstance(data, dict) else []
        except json.JSONDecodeError:
            return []

    def _save_versions(self, versions: list[dict[str, Any]]) -> None:
        self.versions_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.versions_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"versions": versions}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.versions_path)

    def list_inbox(self, *, status: str = "all") -> list[dict[str, Any]]:
        items = self._read_all_inbox()
        if status == "all":
            return items
        return [it for it in items if it.get("status") == status]

    def ingest(
        self,
        *,
        case_input: Any,
        expected: Any,
        actual_output: Any = "",
        group: str = "online",
        reason: str = "",
        source: str = "playground",
        redact_pii: bool = True,
    ) -> dict[str, Any]:
        """Ingest one online badcase with PII redaction and deduplication."""
        payload: dict[str, Any] = {
            "input": case_input,
            "gold": expected,
            "actual_output": actual_output,
            "reason": reason,
        }
        pii_counts: dict[str, int] = {}
        if redact_pii:
            payload, pii_counts = sanitize_pii_obj(payload)

        fp = hashlib.sha256(
            json.dumps({"group": group, "input": payload["input"]}, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()[:16]

        items = self._read_all_inbox()
        for existing in items:
            if existing.get("fingerprint") == fp and existing.get("status") == "pending":
                return {"duplicate": True, "item": existing, "pii_redactions": pii_counts}

        item = {
            "feedback_id": f"fb-{len(items) + 1:04d}",
            "fingerprint": fp,
            "group": group.strip() or "online",
            "input": payload["input"],
            "gold": payload["gold"],
            "actual_output": payload["actual_output"],
            "reason": payload["reason"],
            "source": source,
            "status": "pending",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "pii_redactions": pii_counts,
        }
        items.append(item)
        self._write_all_inbox(items)
        return {"duplicate": False, "item": item, "pii_redactions": pii_counts}

    def merge_into_splits(
        self,
        adapter_dir: Path,
        *,
        dev_ratio: float = 0.7,
        seed: int = 42,
    ) -> dict[str, Any]:
        """Stratified-merge all pending online badcases into dev & holdout splits and bump dataset version."""
        ad_dir = adapter_dir.resolve()
        adapter = load_adapter(ad_dir / "adapter.yaml")
        items = self._read_all_inbox()
        pending = [it for it in items if it.get("status") == "pending"]
        if not pending:
            return {"merged": 0, "dev_added": 0, "holdout_added": 0, "version": None}

        dev_path = (ad_dir / adapter.splits.dev).resolve()
        ho_path = (ad_dir / adapter.splits.holdout).resolve()

        def _load_jsonl(p: Path) -> list[dict[str, Any]]:
            if not p.is_file():
                return []
            return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]

        dev_rows = _load_jsonl(dev_path)
        ho_rows = _load_jsonl(ho_path)
        existing_ids = {str(r.get("case_id", "")) for r in dev_rows + ho_rows}

        # Group-stratified split of pending online badcases into dev & holdout
        by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for it in pending:
            by_group[it["group"]].append(it)

        rng = random.Random(seed + len(existing_ids))
        dev_new: list[dict[str, Any]] = []
        ho_new: list[dict[str, Any]] = []

        for grp in sorted(by_group.keys()):
            grp_items = list(by_group[grp])
            rng.shuffle(grp_items)
            n = len(grp_items)
            if n == 1:
                # Single new case goes to dev so the next round immediately fixes it
                n_dev = 1
            else:
                n_dev = max(1, min(n - 1, round(n * dev_ratio)))

            for idx, it in enumerate(grp_items):
                cid = f"online-{it['feedback_id']}"
                suffix = 1
                while cid in existing_ids:
                    suffix += 1
                    cid = f"online-{it['feedback_id']}-{suffix}"
                existing_ids.add(cid)
                case_obj = {
                    "case_id": cid,
                    "group": it["group"],
                    "weight": 1.0,
                    "input": it["input"],
                    "gold": it["gold"],
                    "meta": {"source": it["source"], "reason": it.get("reason", "")},
                }
                if idx < n_dev:
                    dev_new.append(case_obj)
                else:
                    ho_new.append(case_obj)

        dev_rows.extend(dev_new)
        ho_rows.extend(ho_new)

        def _write_jsonl(p: Path, rows: list[dict[str, Any]]) -> None:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".jsonl.tmp")
            tmp.write_text(
                "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else ""),
                encoding="utf-8",
            )
            os.replace(tmp, p)

        _write_jsonl(dev_path, dev_rows)
        _write_jsonl(ho_path, ho_rows)

        # Also append to manifest if configured
        if adapter.manifest:
            man_path = (ad_dir / adapter.manifest).resolve()
            if man_path.is_file():
                man_rows = _load_jsonl(man_path)
                for r in dev_new + ho_new:
                    man_rows.append({"case_id": r["case_id"], "group": r["group"], "weight": r["weight"]})
                _write_jsonl(man_path, man_rows)

        # Refresh authorized case_id fingerprints in SQLite ledger so next rsi run doesn't fail drift check
        ledger = LedgerStore(self.state_dir)
        ledger.refresh_case_id_fingerprint("dev", [str(r["case_id"]) for r in dev_rows])
        ledger.refresh_case_id_fingerprint("holdout", [str(r["case_id"]) for r in ho_rows])

        records = ledger.list_records()
        after_round = records[-1].round if records else "seed"

        versions = self.list_versions()
        ver_label = f"v{len(versions) + 2}"
        ver_entry = {
            "version": ver_label,
            "merged_count": len(pending),
            "dev_added": len(dev_new),
            "holdout_added": len(ho_new),
            "total_dev": len(dev_rows),
            "total_holdout": len(ho_rows),
            "after_round": after_round,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        versions.append(ver_entry)
        self._save_versions(versions)

        # Mark merged items
        for it in items:
            if it.get("status") == "pending":
                it["status"] = "merged"
                it["merged_version"] = ver_label
        self._write_all_inbox(items)

        return {
            "merged": len(pending),
            "dev_added": len(dev_new),
            "holdout_added": len(ho_new),
            "version": ver_entry,
        }
