from __future__ import annotations

import math
import random
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from rsi.contract import LedgerRecord, ScoreReportModel
from rsi.contract.evolve import HyperbandSpec


@dataclass(frozen=True)
class BracketSpec:
    """One Successive Halving bracket inside Hyperband (Li & Jamieson, 2016)."""

    bracket_index: int
    initial_candidates: int
    rung_fractions: tuple[float, ...]
    rung_survivors: tuple[int, ...]


def build_sh_bracket(spec: HyperbandSpec) -> BracketSpec:
    """Build a single Successive Halving bracket from min_fraction up to 1.0."""
    eta = spec.eta
    n = spec.max_candidates
    fractions: list[float] = []
    f = spec.min_fraction
    while f < 1.0 - 1e-9:
        fractions.append(round(f, 6))
        f *= eta
    fractions.append(1.0)

    survivors: list[int] = []
    cur = n
    for idx in range(len(fractions)):
        if idx == len(fractions) - 1:
            survivors.append(1)
        else:
            cur = max(1, cur // eta)
            survivors.append(cur)

    return BracketSpec(
        bracket_index=len(fractions) - 1,
        initial_candidates=n,
        rung_fractions=tuple(fractions),
        rung_survivors=tuple(survivors),
    )


def build_hyperband_brackets(spec: HyperbandSpec) -> list[BracketSpec]:
    """Generate Hyperband brackets s = s_max, s_max-1, ..., 0 (Li & Jamieson, arXiv:1603.06560)."""
    eta = spec.eta
    f_min = spec.min_fraction
    s_max = max(0, int(math.floor(math.log(1.0 / f_min, eta) + 1e-9)))
    brackets: list[BracketSpec] = []

    for s in range(s_max, -1, -1):
        # Classic Hyperband formula capped by spec.max_candidates for predictable cost
        raw_n = math.ceil(((s_max + 1) / (s + 1)) * (eta**s))
        n = max(1, min(spec.max_candidates, raw_n))
        start_f = min(1.0, f_min * (eta ** (s_max - s)))

        fractions: list[float] = []
        survivors: list[int] = []
        cur = n
        for i in range(s + 1):
            frac = 1.0 if i == s else min(1.0, round(start_f * (eta**i), 6))
            fractions.append(frac)
            if i == s:
                survivors.append(1)
            else:
                cur = max(1, cur // eta)
                survivors.append(cur)

        brackets.append(
            BracketSpec(
                bracket_index=s,
                initial_candidates=n,
                rung_fractions=tuple(fractions),
                rung_survivors=tuple(survivors),
            )
        )
    return brackets


def sample_rung_subsets(
    dev_report: ScoreReportModel,
    rung_fractions: tuple[float, ...],
    *,
    seed: int = 42,
) -> list[list[str] | None]:
    """Produce nested, group-stratified case_id subsets for each rung.

    Rung i is always a strict subset of rung i+1; the final 1.0 rung returns None
    so the runner executes a full, unfiltered dev evaluation.
    """
    by_group: dict[str, list[str]] = defaultdict(list)
    for case in dev_report.cases:
        by_group[case.group].append(case.case_id)

    rng = random.Random(seed)
    interleaved: list[str] = []
    group_queues: list[list[str]] = []
    for grp in sorted(by_group.keys()):
        ids = list(by_group[grp])
        rng.shuffle(ids)
        group_queues.append(ids)

    # Round-robin across groups so every prefix is group-stratified
    max_len = max((len(q) for q in group_queues), default=0)
    for idx in range(max_len):
        for q in group_queues:
            if idx < len(q):
                interleaved.append(q[idx])

    total = len(interleaved)
    subsets: list[list[str] | None] = []
    prev_k = 0
    for frac in rung_fractions:
        if frac >= 1.0 - 1e-9 or total == 0:
            subsets.append(None)
            prev_k = total
            continue
        k = max(1, int(math.ceil(total * frac)))
        k = max(k, prev_k)
        k = min(k, total)
        subsets.append(None if k >= total else interleaved[:k])
        prev_k = k
    return subsets


class SuccessiveHalvingAlgo:
    """Multi-fidelity Successive Halving tournament over dev case subsets."""

    name = "successive_halving"

    def select_parent(self, records: list[LedgerRecord], seed_ref: str) -> str:
        for rec in reversed(records):
            if rec.gate.decision in ("promote", "baseline") and rec.diff.sha:
                return rec.diff.sha
        return seed_ref

    def select_bracket(self, spec: HyperbandSpec, round_index: int) -> BracketSpec:  # noqa: ARG002
        return build_sh_bracket(spec)

    def build_propose_prompt(
        self,
        *,
        round_id: str,
        candidate_label: str,
        perspective: str,
        bracket: BracketSpec,
        mutable_paths: list[str],
        evidence_path: Path,
        experience_path: Path | None,
        dev_data_path: Path | None,
    ) -> str:
        lines = [
            f"You are candidate `{candidate_label}` in a multi-fidelity {self.name} tournament for round `{round_id}`.",
            f"Bracket s={bracket.bracket_index}: {bracket.initial_candidates} candidates compete across dev fractions {list(bracket.rung_fractions)}.",
            f"Focus perspective: {perspective}.",
            "",
            "Rules:",
            f"- Edit ONLY files inside these mutable paths: {', '.join(mutable_paths)}",
            f"- Inspect failure evidence at: {evidence_path}",
        ]
        if experience_path is not None:
            lines.append(f"- Read distilled cross-round lessons at: {experience_path}")
        if dev_data_path is not None:
            lines.append(f"- Dev split reference: {dev_data_path}")
        lines.extend(
            [
                "- Make a focused, distinct improvement aligned with your perspective so you survive early subset screening AND generalize to full dev/holdout.",
                "- Do NOT touch holdout data, test harnesses, or external dataset URLs.",
            ]
        )
        return "\n".join(lines) + "\n"


class HyperbandAlgo(SuccessiveHalvingAlgo):
    """Hyperband (Li & Jamieson, 2016): cycles across Successive Halving brackets s_max -> 0."""

    name = "hyperband"

    def select_bracket(self, spec: HyperbandSpec, round_index: int) -> BracketSpec:
        brackets = build_hyperband_brackets(spec)
        return brackets[round_index % len(brackets)]
