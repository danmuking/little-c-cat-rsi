from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from rsi.contract import LedgerRecord
from rsi.ledger.trace import collect_secret_values, redact_text

_ROUND_RE = re.compile(r"^r-(\d+)$")


@dataclass(frozen=True)
class Checkpoint:
    round_id: str
    stage: str
    status: str
    parent_ref: str
    candidate_sha: str | None


class LedgerStore:
    """SQLite (WAL) + append-only JSONL ledger with crash-recovery checkpoints and replay."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir.resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.state_dir / "ledger.db"
        self.jsonl_path = self.state_dir / "ledger.jsonl"
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=FULL;")
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    round_id TEXT UNIQUE NOT NULL,
                    decision TEXT NOT NULL,
                    candidate_sha TEXT NOT NULL,
                    cost_usd REAL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS checkpoints (
                    round_id TEXT PRIMARY KEY,
                    stage TEXT NOT NULL,
                    status TEXT NOT NULL,
                    parent_ref TEXT NOT NULL,
                    candidate_sha TEXT,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )

    def save_checkpoint(
        self,
        round_id: str,
        stage: str,
        *,
        status: str = "running",
        parent_ref: str = "",
        candidate_sha: str | None = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO checkpoints (round_id, stage, status, parent_ref, candidate_sha, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(round_id) DO UPDATE SET
                    stage=excluded.stage,
                    status=excluded.status,
                    parent_ref=CASE WHEN excluded.parent_ref != '' THEN excluded.parent_ref ELSE checkpoints.parent_ref END,
                    candidate_sha=COALESCE(excluded.candidate_sha, checkpoints.candidate_sha),
                    updated_at=excluded.updated_at
                """,
                (round_id, stage, status, parent_ref, candidate_sha, now),
            )

    def get_incomplete_round(self) -> Checkpoint | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT round_id, stage, status, parent_ref, candidate_sha FROM checkpoints WHERE status != 'done' ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        return Checkpoint(
            round_id=row["round_id"],
            stage=row["stage"],
            status=row["status"],
            parent_ref=row["parent_ref"],
            candidate_sha=row["candidate_sha"],
        )

    def record_round(self, record: LedgerRecord) -> None:
        secrets = collect_secret_values()
        payload_line = redact_text(record.model_dump_json(), secrets)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO ledger (round_id, decision, candidate_sha, cost_usd, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    record.round,
                    record.gate.decision,
                    record.diff.sha,
                    record.cost.usd,
                    payload_line,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO checkpoints (round_id, stage, status, parent_ref, candidate_sha, updated_at)
                VALUES (?, 'record_promote', 'recorded', ?, ?, ?)
                ON CONFLICT(round_id) DO UPDATE SET
                    stage='record_promote',
                    status='recorded',
                    candidate_sha=excluded.candidate_sha,
                    updated_at=excluded.updated_at
                """,
                (record.round, record.parent, record.diff.sha, now),
            )
        self._append_jsonl(payload_line)

    def mark_checkpoint_done(self, round_id: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "UPDATE checkpoints SET stage='record_promote', status='done', updated_at=? WHERE round_id=?",
                (now, round_id),
            )

    def list_checkpoints(self) -> list[dict[str, str | None]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT round_id, stage, status, parent_ref, candidate_sha, updated_at FROM checkpoints ORDER BY updated_at ASC"
            ).fetchall()
        return [
            {
                "round_id": row["round_id"],
                "stage": row["stage"],
                "status": row["status"],
                "parent_ref": row["parent_ref"],
                "candidate_sha": row["candidate_sha"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]

    def _append_jsonl(self, line: str) -> None:
        with self.jsonl_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def reconcile(self) -> None:
        """Heal truncated trailing JSONL lines and sync any SQLite rows missing from ledger.jsonl."""
        valid_lines: list[str] = []
        present_rounds: set[str] = set()
        needs_rewrite = False

        if self.jsonl_path.exists():
            raw_bytes_lines = self.jsonl_path.read_bytes().splitlines()
            for raw_b in raw_bytes_lines:
                stripped_b = raw_b.strip()
                if not stripped_b:
                    needs_rewrite = True
                    continue
                try:
                    stripped = stripped_b.decode("utf-8")
                    rec = LedgerRecord.model_validate_json(stripped)
                    rid = rec.round
                except Exception:  # noqa: BLE001
                    needs_rewrite = True
                    continue
                if rid in present_rounds:
                    needs_rewrite = True
                    continue
                present_rounds.add(rid)
                valid_lines.append(stripped)

        with self._connect() as conn:
            rows = conn.execute("SELECT round_id, payload_json FROM ledger ORDER BY id ASC").fetchall()

        missing_lines: list[str] = []
        for row in rows:
            if row["round_id"] not in present_rounds:
                missing_lines.append(row["payload_json"])
                present_rounds.add(row["round_id"])

        if needs_rewrite or missing_lines:
            all_lines = valid_lines + missing_lines
            tmp_path = self.jsonl_path.with_suffix(".jsonl.tmp")
            with tmp_path.open("w", encoding="utf-8") as fh:
                for line in all_lines:
                    fh.write(line + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.jsonl_path)

    def list_records(self) -> list[LedgerRecord]:
        with self._connect() as conn:
            rows = conn.execute("SELECT payload_json FROM ledger ORDER BY id ASC").fetchall()
        return [LedgerRecord.model_validate_json(row["payload_json"]) for row in rows]

    def get_record(self, round_id: str) -> LedgerRecord | None:
        with self._connect() as conn:
            row = conn.execute("SELECT payload_json FROM ledger WHERE round_id = ?", (round_id,)).fetchone()
        return LedgerRecord.model_validate_json(row["payload_json"]) if row else None

    def next_round_id(self) -> str:
        max_num = 0
        with self._connect() as conn:
            for row in conn.execute("SELECT round_id FROM ledger").fetchall():
                m = _ROUND_RE.match(row["round_id"])
                if m:
                    max_num = max(max_num, int(m.group(1)))
        return f"r-{max_num + 1:04d}"

    def total_cost_usd(self) -> float:
        with self._connect() as conn:
            row = conn.execute("SELECT COALESCE(SUM(cost_usd), 0.0) AS total FROM ledger").fetchone()
        return float(row["total"]) if row else 0.0

    def total_tokens(self) -> int:
        return sum(int(r.cost.tokens or 0) for r in self.list_records())

    def replay_champion(self, *, vetoed_rounds: set[str] | None = None) -> tuple[str | None, str | None]:
        """Deterministically replay the champion from append-only ledger.jsonl alone (skipping vetoed rounds)."""
        if not self.jsonl_path.exists():
            return None, None
        vetoed = vetoed_rounds or set()
        champ_round: str | None = None
        champ_sha: str | None = None
        for raw in self.jsonl_path.read_text(encoding="utf-8").splitlines():
            stripped = raw.strip()
            if not stripped:
                continue
            rec = LedgerRecord.model_validate_json(stripped)
            if rec.round in vetoed:
                continue
            if rec.gate.decision in ("baseline", "promote"):
                champ_round = rec.round
                champ_sha = rec.diff.sha
        return champ_round, champ_sha

    def verify_or_store_case_ids(self, split: str, case_ids: list[str]) -> None:
        sorted_ids = sorted(set(case_ids))
        digest = hashlib.sha256("\n".join(sorted_ids).encode("utf-8")).hexdigest()
        key = f"case_ids_sha256:{split}"
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            if row is None:
                conn.execute("INSERT INTO meta (key, value) VALUES (?, ?)", (key, digest))
                return
            if row["value"] != digest:
                raise ValueError(
                    f"case_id set drifted for split '{split}': expected fingerprint {row['value'][:12]}, got {digest[:12]}"
                )

    def refresh_case_id_fingerprint(self, split: str, case_ids: list[str]) -> str:
        """Explicitly update stored case_id fingerprint during an authorized dataset version upgrade."""
        sorted_ids = sorted(set(case_ids))
        digest = hashlib.sha256("\n".join(sorted_ids).encode("utf-8")).hexdigest()
        key = f"case_ids_sha256:{split}"
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, digest),
            )
        return digest
