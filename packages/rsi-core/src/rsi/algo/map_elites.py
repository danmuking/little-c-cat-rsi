from __future__ import annotations

import json
import math
import os
import random
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

from rsi.contract import DiffSummary, LedgerRecord, ScoreReportModel


@dataclass
class EliteEntry:
    """One elite occupying a behavioral niche cell on an evolutionary island."""

    round_id: str
    sha: str
    score: float
    cell: tuple[int, int]
    island_id: int
    diff_lines: int
    summary: str
    group_scores: dict[str, float]


def compute_behavioral_cell(
    report: ScoreReportModel,
    primary: str,
    diff: DiffSummary,
    *,
    feature_bins: int = 5,
) -> tuple[tuple[int, int], dict[str, float]]:
    """Compute a 2D Quality-Diversity behavioral niche coordinate (complexity_bin, balance_bin).

    Axis 0 (diff footprint): log-scaled code change magnitude in [0, 1] -> separates surgical
    edits from large structural refactors.
    Axis 1 (slice balance): uniformity across evaluation groups (1 - 2 * std) -> separates
    slice specialists from balanced generalists.
    """
    by_w: dict[str, float] = defaultdict(float)
    by_s: dict[str, float] = defaultdict(float)
    for case in report.cases:
        by_w[case.group] += case.weight
        by_s[case.group] += case.weight * case.scores[primary]

    group_scores = {
        g: round(by_s[g] / by_w[g], 6) if by_w[g] > 0 else 0.0
        for g in sorted(by_w.keys())
    }

    # Axis 0: log-scaled diff lines
    diff_lines = max(0, diff.added + diff.removed)
    norm_diff = min(1.0, math.log1p(diff_lines) / math.log1p(500.0))

    # Axis 1: balance across groups (or across cases if only 1 group)
    vals = list(group_scores.values())
    if len(vals) < 2:
        vals = [c.scores[primary] for c in report.cases]
    if len(vals) >= 2:
        mean = sum(vals) / len(vals)
        var = sum((v - mean) ** 2 for v in vals) / len(vals)
        std = math.sqrt(var)
        norm_balance = max(0.0, min(1.0, 1.0 - 2.0 * std))
    else:
        norm_balance = 0.5

    b0 = min(feature_bins - 1, max(0, int(norm_diff * feature_bins)))
    b1 = min(feature_bins - 1, max(0, int(norm_balance * feature_bins)))
    return (b0, b1), group_scores


class MapElitesArchive:
    """Persistent multi-island MAP-Elites archive (.rsi/map_elites_archive.json)."""

    def __init__(self, path: Path, *, num_islands: int = 3, feature_bins: int = 5) -> None:
        self.path = path
        self.num_islands = num_islands
        self.feature_bins = feature_bins
        self.islands: list[dict[str, EliteEntry]] = [{} for _ in range(num_islands)]
        if self.path.is_file():
            self._load()

    def _cell_key(self, cell: tuple[int, int]) -> str:
        return f"{cell[0]},{cell[1]}"

    def _load(self) -> None:
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        saved_islands = raw.get("islands", [])
        self.islands = [{} for _ in range(self.num_islands)]
        for i, grid in enumerate(saved_islands[: self.num_islands]):
            for key, item in grid.items():
                self.islands[i][key] = EliteEntry(
                    round_id=item["round_id"],
                    sha=item["sha"],
                    score=float(item["score"]),
                    cell=(int(item["cell"][0]), int(item["cell"][1])),
                    island_id=i,
                    diff_lines=int(item.get("diff_lines", 0)),
                    summary=str(item.get("summary", "")),
                    group_scores=dict(item.get("group_scores", {})),
                )

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "num_islands": self.num_islands,
            "feature_bins": self.feature_bins,
            "islands": [
                {k: asdict(v) for k, v in grid.items()}
                for grid in self.islands
            ],
        }
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def ensure_seeded(self, seed_entry: EliteEntry) -> None:
        changed = False
        for i in range(self.num_islands):
            if not self.islands[i]:
                clone = EliteEntry(
                    round_id=seed_entry.round_id,
                    sha=seed_entry.sha,
                    score=seed_entry.score,
                    cell=seed_entry.cell,
                    island_id=i,
                    diff_lines=seed_entry.diff_lines,
                    summary=seed_entry.summary,
                    group_scores=dict(seed_entry.group_scores),
                )
                self.islands[i][self._cell_key(clone.cell)] = clone
                changed = True
        if changed:
            self.save()

    def add(self, entry: EliteEntry, island_id: int) -> tuple[bool, str | None]:
        """Admit entry to its niche on island_id if empty or strictly higher score."""
        idx = island_id % self.num_islands
        key = self._cell_key(entry.cell)
        existing = self.islands[idx].get(key)
        if existing is not None and entry.score <= existing.score:
            return False, None
        replaced = existing.round_id if existing is not None else None
        stored = EliteEntry(
            round_id=entry.round_id,
            sha=entry.sha,
            score=entry.score,
            cell=entry.cell,
            island_id=idx,
            diff_lines=entry.diff_lines,
            summary=entry.summary,
            group_scores=dict(entry.group_scores),
        )
        self.islands[idx][key] = stored
        self.save()
        return True, replaced

    def island_elites(self, island_id: int) -> list[EliteEntry]:
        return list(self.islands[island_id % self.num_islands].values())

    def all_elites(self) -> list[EliteEntry]:
        out: list[EliteEntry] = []
        for grid in self.islands:
            out.extend(grid.values())
        return out

    def total_occupied_niches(self) -> int:
        return sum(len(g) for g in self.islands)

    def select_parent(self, island_id: int, *, exploration_prob: float, seed: int) -> EliteEntry:
        elites = self.island_elites(island_id)
        if not elites:
            raise RuntimeError(f"island {island_id} has no elites; call ensure_seeded first")
        rng = random.Random(seed)
        if len(elites) == 1 or rng.random() < exploration_prob:
            return rng.choice(elites)
        # Fitness-proportional selection shifted to positive weights
        min_s = min(e.score for e in elites)
        weights = [max(0.01, (e.score - min_s) + 0.05) for e in elites]
        return rng.choices(elites, weights=weights, k=1)[0]

    def sample_inspirations(
        self,
        island_id: int,
        *,
        exclude_sha: str,
        k: int,
        seed: int,
    ) -> list[EliteEntry]:
        if k <= 0:
            return []
        rng = random.Random(seed)
        same_island = [e for e in self.island_elites(island_id) if e.sha != exclude_sha]
        other_islands = [
            e
            for idx, grid in enumerate(self.islands)
            if idx != (island_id % self.num_islands)
            for e in grid.values()
            if e.sha != exclude_sha
        ]
        # Prefer unique SHAs across diverse niches
        seen_shas: set[str] = {exclude_sha}
        pool: list[EliteEntry] = []
        for cand in same_island + other_islands:
            if cand.sha not in seen_shas:
                seen_shas.add(cand.sha)
                pool.append(cand)
        if len(pool) <= k:
            return pool
        # Prioritize top-scoring diverse inspirations with slight randomness
        pool.sort(key=lambda e: (-e.score, e.round_id))
        top_half = pool[: max(k, len(pool) // 2 + 1)]
        return rng.sample(top_half, k=min(k, len(top_half)))

    def migrate_ring(self) -> int:
        """Ring migration: copy each island's best elite to island (i + 1) % num_islands."""
        if self.num_islands <= 1:
            return 0
        migrants: list[tuple[int, EliteEntry]] = []
        for i in range(self.num_islands):
            elites = self.island_elites(i)
            if not elites:
                continue
            best = max(elites, key=lambda e: e.score)
            target_island = (i + 1) % self.num_islands
            migrants.append((target_island, best))

        admitted_count = 0
        for target_island, elite in migrants:
            admitted, _ = self.add(elite, target_island)
            if admitted:
                admitted_count += 1
        return admitted_count


class MapElitesAlgo:
    """Quality-Diversity MAP-Elites with Multi-Island ring migration (AlphaEvolve/FunSearch style)."""

    name = "map_elites"

    def select_parent(self, records: list[LedgerRecord], seed_ref: str) -> str:
        for rec in reversed(records):
            if rec.gate.decision in ("promote", "baseline") and rec.diff.sha:
                return rec.diff.sha
        return seed_ref

    def active_island(self, round_index: int, num_islands: int) -> int:
        return round_index % max(1, num_islands)

    def build_propose_prompt(
        self,
        *,
        round_id: str,
        island_id: int,
        parent: EliteEntry,
        inspirations: list[EliteEntry],
        mutable_paths: list[str],
        evidence_path: Path,
        experience_path: Path | None,
        dev_data_path: Path | None,
    ) -> str:
        lines = [
            f"You are evolving an artifact in MAP-Elites Island #{island_id} for round `{round_id}`.",
            f"Selected parent: `{parent.round_id}` (score={parent.score:.4f}, niche={parent.cell}, diff_lines={parent.diff_lines}).",
            f"Parent slice scores: {json.dumps(parent.group_scores, sort_keys=True)}",
            "",
        ]
        if inspirations:
            lines.append("Cross-niche Inspiration Elites (combine their strengths with the parent):")
            for insp in inspirations:
                lines.append(
                    f"- `{insp.round_id}` (island={insp.island_id}, niche={insp.cell}, score={insp.score:.4f}): "
                    f"{insp.summary or 'elite'} | slices={json.dumps(insp.group_scores, sort_keys=True)}"
                )
            lines.append("")

        lines.extend(
            [
                "Rules:",
                f"- Edit ONLY files inside these mutable paths: {', '.join(mutable_paths)}",
                f"- Inspect failure evidence at: {evidence_path}",
            ]
        )
        if experience_path is not None:
            lines.append(f"- Read distilled cross-round lessons at: {experience_path}")
        if dev_data_path is not None:
            lines.append(f"- Dev split reference: {dev_data_path}")
        lines.extend(
            [
                "- Aim either to strictly beat the global champion OR to discover a distinct high-performing strategy that excels on underperforming slices.",
                "- Do NOT touch holdout data, test harnesses, or external dataset URLs.",
            ]
        )
        return "\n".join(lines) + "\n"
