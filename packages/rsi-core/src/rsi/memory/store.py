"""Atomic JSON playbook plus an append-only delta log and a Markdown view."""

from __future__ import annotations

import json
import os
from pathlib import Path

from rsi.memory.context import render_playbook_markdown
from rsi.memory.models import DeltaOp, Playbook


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class AceStore:
    def __init__(self, state_dir: Path) -> None:
        self.root = state_dir / "ace"
        self.playbook_path = self.root / "playbook.json"
        self.delta_log_path = self.root / "deltas.jsonl"
        self.markdown_path = self.root / "PLAYBOOK.md"

    def load(self) -> Playbook:
        if not self.playbook_path.is_file():
            return Playbook()
        raw = json.loads(self.playbook_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"ACE playbook must be a JSON object: {self.playbook_path}")
        return Playbook.from_dict(raw)

    def save(self, playbook: Playbook) -> None:
        _atomic_write(self.playbook_path, json.dumps(playbook.to_dict(), indent=2, ensure_ascii=False) + "\n")
        _atomic_write(self.markdown_path, render_playbook_markdown(playbook))

    def append_deltas(self, ops: list[DeltaOp]) -> None:
        if not ops:
            return
        existing = self.delta_log_path.read_text(encoding="utf-8") if self.delta_log_path.is_file() else ""
        lines = [json.dumps(op.to_dict(), ensure_ascii=False) for op in ops]
        _atomic_write(self.delta_log_path, existing + "\n".join(lines) + "\n")
