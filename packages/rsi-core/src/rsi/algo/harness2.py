from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rsi.contract import DiffSummary, LedgerRecord, ScoreReportModel
from rsi.memory.context import append_playbook


@dataclass(frozen=True)
class ProbeCandidate:
    label: str
    perspective: str
    sha: str
    diff: DiffSummary
    summary: str
    dev_report: ScoreReportModel
    probe_traces: dict[str, Any] | None
    build_dir: Path | None
    image_digest: str
    bullet_feedback: tuple[tuple[str, str], ...] = ()


class ExperienceStore:
    """Manages Harness²'s persistent EXPERIENCE.md continual improvement memory with a hard char budget."""

    HEADER = "# Harness² Continual Improvement Experience\n\n"

    def __init__(self, path: Path, *, max_chars: int = 12000) -> None:
        self.path = path
        self.max_chars = max_chars

    def read(self) -> str:
        if not self.path.is_file():
            return ""
        return self.path.read_text(encoding="utf-8")

    def append_lesson(
        self,
        *,
        round_id: str,
        decision: str,
        delta: float | None,
        summary: str,
        files: list[str] | None = None,
    ) -> None:
        delta_str = f"{delta:+.4f}" if delta is not None else "n/a"
        files_str = ", ".join(files) if files else "n/a"
        entry = (
            f"## {round_id} [{decision} | delta={delta_str}]\n"
            f"- Files: {files_str}\n"
            f"- Takeaway: {summary.strip()[:300]}\n\n"
        )

        existing = self.read()
        if existing.startswith(self.HEADER):
            body = existing[len(self.HEADER) :]
        else:
            body = existing

        sections = [s.strip() for s in body.split("\n## ") if s.strip()]
        normalized: list[str] = []
        for idx, sec in enumerate(sections):
            if idx == 0 and sec.startswith("## "):
                normalized.append(sec + "\n\n")
            else:
                normalized.append(("## " + sec if not sec.startswith("## ") else sec) + "\n\n")
        normalized.append(entry)

        # Keep newest entries within max_chars
        kept: list[str] = []
        used = len(self.HEADER)
        for sec in reversed(normalized):
            if used + len(sec) <= self.max_chars or not kept:
                kept.append(sec)
                used += len(sec)
            else:
                break
        kept.reverse()

        final = self.HEADER + "".join(kept)
        if len(final) > self.max_chars:
            final = final[: self.max_chars]

        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".md.tmp")
        tmp.write_text(final, encoding="utf-8")
        tmp.replace(self.path)


class Harness2Algo:
    """Harness² two-level recursive algorithm: Task-Level Propose-Probe-Compose + Harnessing-Level EXPERIENCE.md."""

    name: str = "harness2"

    def select_parent(self, records: list[LedgerRecord], seed_ref: str) -> str:
        for rec in reversed(records):
            if rec.gate.decision in ("promote", "baseline") and rec.diff.sha:
                return rec.diff.sha
        return seed_ref

    def build_propose_prompt(
        self,
        *,
        round_id: str,
        candidate_label: str,
        perspective: str,
        mutable_paths: list[str],
        evidence_path: Path,
        experience_path: Path | None,
        dev_data_path: Path | None,
        playbook_text: str | None = None,
    ) -> str:
        lines = [
            f"[Harness² Propose | {round_id} / {candidate_label}]",
            f"Focus perspective: {perspective}.",
            f"You may ONLY edit files matching these mutable paths: {', '.join(mutable_paths)}.",
            f"Read failure evidence at: {evidence_path}",
        ]
        if experience_path is not None and experience_path.is_file():
            lines.append(f"Read prior transferable lessons (EXPERIENCE.md, read-only) at: {experience_path}")
        append_playbook(lines, playbook_text)
        if dev_data_path is not None:
            lines.append(f"Read-only dev split reference: {dev_data_path}")
        lines.append(
            "Propose one crisp, generalizable harness improvement from your assigned perspective. "
            "Avoid bloating instructions; keep edits targeted and verifiable."
        )
        return "\n".join(lines)

    def write_compose_evidence(
        self,
        out_path: Path,
        *,
        round_id: str,
        primary_metric: str,
        champion_score: float,
        probes: list[ProbeCandidate],
    ) -> Path:
        payload = {
            "round": round_id,
            "primary_metric": primary_metric,
            "champion_dev_score": champion_score,
            "probes": [
                {
                    "label": p.label,
                    "perspective": p.perspective,
                    "dev_scores": p.dev_report.scores,
                    "delta_vs_champion": p.dev_report.scores[primary_metric] - champion_score,
                    "diff": p.diff.model_dump(),
                    "summary": p.summary,
                    "probe_traces": p.probe_traces,
                }
                for p in probes
            ],
        }
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return out_path

    def build_compose_prompt(
        self,
        *,
        round_id: str,
        mutable_paths: list[str],
        compose_evidence_path: Path,
        experience_path: Path | None,
        playbook_text: str | None = None,
    ) -> str:
        lines = [
            f"[Harness² Compose | {round_id}]",
            f"You may ONLY edit files matching these mutable paths: {', '.join(mutable_paths)}.",
            f"Read the contrastive probe results (diffs, dev scores, and behavioral traces) at: {compose_evidence_path}",
        ]
        if experience_path is not None and experience_path.is_file():
            lines.append(f"Read prior transferable lessons (EXPERIENCE.md, read-only) at: {experience_path}")
        append_playbook(lines, playbook_text)
        lines.append(
            "Synthesize a single clean successor harness that combines the strongest evidence-backed improvements "
            "from the probes while discarding changes that regressed or added context bloat."
        )
        return "\n".join(lines)
