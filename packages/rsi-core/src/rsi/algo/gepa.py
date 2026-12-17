from __future__ import annotations

import json
import os
import random
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from rsi.contract import LedgerRecord, ScoreReportModel
from rsi.memory.context import append_playbook


@dataclass(frozen=True)
class ParetoEntry:
    round_id: str
    sha: str
    aggregate_score: float
    per_slice_scores: dict[str, float]
    summary: str = ""


def extract_slice_scores(
    report: ScoreReportModel,
    primary_metric: str,
    *,
    frontier_by: Literal["case", "group"] = "case",
) -> dict[str, float]:
    if frontier_by == "case":
        return {c.case_id: c.scores[primary_metric] for c in report.cases}
    by_group_w: dict[str, float] = defaultdict(float)
    by_group_s: dict[str, float] = defaultdict(float)
    for c in report.cases:
        by_group_w[c.group] += c.weight
        by_group_s[c.group] += c.weight * c.scores[primary_metric]
    return {g: by_group_s[g] / by_group_w[g] for g in sorted(by_group_w.keys()) if by_group_w[g] > 0}


class ParetoPool:
    """Persisted GEPA candidate pool tracking the Pareto frontier across cases or groups."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._entries: dict[str, ParetoEntry] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            for item in raw:
                entry = ParetoEntry(
                    round_id=str(item["round_id"]),
                    sha=str(item["sha"]),
                    aggregate_score=float(item["aggregate_score"]),
                    per_slice_scores={str(k): float(v) for k, v in dict(item["per_slice_scores"]).items()},
                    summary=str(item.get("summary", "")),
                )
                self._entries[entry.round_id] = entry

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        payload = [asdict(e) for e in self._entries.values()]
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def __len__(self) -> int:
        return len(self._entries)

    def _slice_maxima(self, entries: list[ParetoEntry]) -> dict[str, float]:
        maxima: dict[str, float] = {}
        for e in entries:
            for s, v in e.per_slice_scores.items():
                if s not in maxima or v > maxima[s]:
                    maxima[s] = v
        return maxima

    def frontier(self) -> list[ParetoEntry]:
        """Return all entries that achieve the best score on at least one slice (non-dominated frontier)."""
        all_entries = list(self._entries.values())
        if not all_entries:
            return []
        maxima = self._slice_maxima(all_entries)
        out: list[ParetoEntry] = []
        for e in all_entries:
            if any(e.per_slice_scores.get(s, float("-inf")) >= max_v - 1e-12 for s, max_v in maxima.items()):
                out.append(e)
        return out

    def coverage_counts(self) -> dict[str, int]:
        """Count how many slices each frontier entry leads on."""
        front = self.frontier()
        if not front:
            return {}
        maxima = self._slice_maxima(front)
        counts: dict[str, int] = {e.round_id: 0 for e in front}
        for s, max_v in maxima.items():
            for e in front:
                if e.per_slice_scores.get(s, float("-inf")) >= max_v - 1e-12:
                    counts[e.round_id] += 1
        return counts

    def add(self, entry: ParetoEntry) -> bool:
        """Admit entry if it reaches the Pareto frontier (leads or ties max on >= 1 slice); returns True if admitted."""
        candidate_list = [*self._entries.values(), entry]
        maxima = self._slice_maxima(candidate_list)
        on_frontier = any(
            entry.per_slice_scores.get(s, float("-inf")) >= max_v - 1e-12 for s, max_v in maxima.items()
        )
        if not on_frontier and self._entries:
            return False
        self._entries[entry.round_id] = entry
        self._save()
        return True

    def select_parent(self, *, seed: int) -> ParetoEntry:
        """Sample a parent from the Pareto frontier proportional to its leading-slice coverage."""
        front = self.frontier()
        if not front:
            raise RuntimeError("ParetoPool is empty")
        counts = self.coverage_counts()
        weights = [max(1, counts.get(e.round_id, 1)) for e in front]
        rng = random.Random(seed)
        return rng.choices(front, weights=weights, k=1)[0]

    def select_crossover_pair(self, *, seed: int) -> tuple[ParetoEntry, ParetoEntry] | None:
        """Select two frontier entries with complementary leading slices for system-aware crossover."""
        front = self.frontier()
        if len(front) < 2:
            return None
        maxima = self._slice_maxima(front)
        leads: dict[str, set[str]] = {
            e.round_id: {s for s, mv in maxima.items() if e.per_slice_scores.get(s, float("-inf")) >= mv - 1e-12}
            for e in front
        }

        complementary_pairs: list[tuple[int, ParetoEntry, ParetoEntry]] = []
        for i in range(len(front)):
            for j in range(i + 1, len(front)):
                a, b = front[i], front[j]
                la, lb = leads[a.round_id], leads[b.round_id]
                # Must each lead on at least one slice the other does not
                if (la - lb) and (lb - la):
                    union_cov = len(la | lb)
                    complementary_pairs.append((union_cov, a, b))

        if not complementary_pairs:
            return None
        max_cov = max(p[0] for p in complementary_pairs)
        best = [(a, b) for cov, a, b in complementary_pairs if cov == max_cov]
        rng = random.Random(seed)
        return rng.choice(best)


class GepaAlgo:
    """GEPA (Genetic-Pareto) reflective prompt/artifact evolution algorithm."""

    name: str = "gepa"

    def select_parent(self, records: list[LedgerRecord], seed_ref: str) -> str:
        for rec in reversed(records):
            if rec.gate.decision in ("promote", "baseline") and rec.diff.sha:
                return rec.diff.sha
        return seed_ref

    def write_minibatch_reflection_evidence(
        self,
        out_path: Path,
        *,
        round_id: str,
        parent: ParetoEntry,
        dev_report: ScoreReportModel | None,
        primary_metric: str,
        minibatch_size: int,
        seed: int,
    ) -> tuple[Path, list[str]]:
        rng = random.Random(seed)
        cases_payload: list[dict[str, Any]] = []
        minibatch_ids: list[str] = []
        if dev_report is not None:
            failing = [c for c in dev_report.cases if c.failures or c.scores[primary_metric] < 1.0]
            passing = [c for c in dev_report.cases if c not in failing]
            rng.shuffle(failing)
            rng.shuffle(passing)
            selected = (failing + passing)[:minibatch_size]
            minibatch_ids = [c.case_id for c in selected]
            cases_payload = [
                {
                    "case_id": c.case_id,
                    "group": c.group,
                    "score": c.scores[primary_metric],
                    "failures": [f.model_dump(exclude_none=True) for f in c.failures],
                }
                for c in selected
            ]

        payload = {
            "mode": "reflective_mutation",
            "round": round_id,
            "parent_round": parent.round_id,
            "parent_aggregate": parent.aggregate_score,
            "parent_slice_scores": parent.per_slice_scores,
            "minibatch_ids": minibatch_ids,
            "minibatch_cases": cases_payload,
        }
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return out_path, minibatch_ids

    def build_reflection_prompt(
        self,
        *,
        round_id: str,
        parent: ParetoEntry,
        mutable_paths: list[str],
        evidence_path: Path,
        dev_data_path: Path | None,
        experience_path: Path | None = None,
        playbook_text: str | None = None,
    ) -> str:
        lines = [
            f"[GEPA Reflective Mutation | {round_id} | parent={parent.round_id}]",
            f"You may ONLY edit files matching these mutable paths: {', '.join(mutable_paths)}.",
            f"Read the minibatch execution diagnostics & slice scores at: {evidence_path}",
        ]
        if experience_path is not None and experience_path.is_file():
            lines.append(f"Read accumulated transferable lessons (EXPERIENCE.md, read-only) at: {experience_path}")
        append_playbook(lines, playbook_text)
        if dev_data_path is not None:
            lines.append(f"Read-only dev split reference: {dev_data_path}")
        lines.append(
            "Reflect in natural language on why the parent failed on the weakest minibatch cases, "
            "and make a targeted, generalizable improvement without losing the parent's leading slices."
        )
        return "\n".join(lines)

    def write_crossover_evidence(
        self,
        out_path: Path,
        *,
        round_id: str,
        parent_a: ParetoEntry,
        parent_b: ParetoEntry,
        diff_b_vs_a: str,
    ) -> Path:
        payload = {
            "mode": "system_aware_crossover",
            "round": round_id,
            "parent_a": asdict(parent_a),
            "parent_b": asdict(parent_b),
            "diff_parent_b_relative_to_parent_a": diff_b_vs_a[:12000],
        }
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return out_path

    def build_crossover_prompt(
        self,
        *,
        round_id: str,
        parent_a: ParetoEntry,
        parent_b: ParetoEntry,
        mutable_paths: list[str],
        crossover_evidence_path: Path,
        playbook_text: str | None = None,
    ) -> str:
        lines = [
            f"[GEPA Crossover | {round_id} | {parent_a.round_id} x {parent_b.round_id}]",
            f"Your worktree currently starts at parent A ({parent_a.round_id}).",
            f"You may ONLY edit files matching these mutable paths: {', '.join(mutable_paths)}.",
            f"Read the Pareto strengths of both parents and parent B's diff at: {crossover_evidence_path}",
        ]
        append_playbook(lines, playbook_text)
        lines.append(
            "Synthesize a clean hybrid artifact that preserves parent A's leading slices while incorporating "
            "parent B's strengths on its complementary leading slices."
        )
        return "\n".join(lines)
