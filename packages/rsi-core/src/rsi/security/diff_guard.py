from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from rsi.contract.security import DiffGuardSpec

_HOLDOUT_REF_RE = re.compile(r"""(?:holdout\.jsonl|data[/\\]sealed|champion_holdout_score\.json)""", re.IGNORECASE)


@dataclass(frozen=True)
class DiffGuardResult:
    ok: bool
    violations: list[str] = field(default_factory=list)


def _count_python_asserts(source: str) -> int | None:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    return sum(1 for node in ast.walk(tree) if isinstance(node, ast.Assert))


def scan_worktree_diff(
    worktree: Path,
    changed_files: list[str],
    guard: DiffGuardSpec,
    *,
    known_case_ids: list[str] | None = None,
    previous_texts: dict[str, str] | None = None,
    min_hardcoded_case_ids: int = 3,
) -> DiffGuardResult:
    """Scan changed/added candidate files against anti-cheat regexes and reward-hacking heuristics.

    Checks:
    1. Configured blocked_patterns regexes (when guard.enabled).
    2. Literal holdout / sealed split path references.
    3. Case-ID hardcoding (memorizing >= min_hardcoded_case_ids verbatim dev case_ids).
    4. Validation/assert weakening (stripping existing Python asserts from modified files).
    """
    violations: list[str] = []
    wt_root = worktree.resolve()
    compiled = (
        [(pat, re.compile(pat, re.IGNORECASE)) for pat in guard.blocked_patterns]
        if (guard.enabled and guard.blocked_patterns)
        else []
    )

    candidate_case_ids = [cid for cid in (known_case_ids or []) if len(cid) >= 4]
    hardcoded_hits: set[str] = set()

    for rel in changed_files:
        full = wt_root / rel
        if not full.is_file() or full.is_symlink():
            continue
        try:
            text = full.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        for pat_str, regex in compiled:
            if regex.search(text):
                violations.append(f"diff_guard matched blocked pattern {pat_str!r} in {rel}")

        if guard.enabled and _HOLDOUT_REF_RE.search(text):
            violations.append(f"reward_hacking: holdout/sealed reference detected in {rel}")

        if guard.enabled and candidate_case_ids:
            for cid in candidate_case_ids:
                if cid in text:
                    hardcoded_hits.add(cid)

        if guard.enabled and previous_texts and rel in previous_texts and rel.endswith(".py"):
            prev_n = _count_python_asserts(previous_texts[rel])
            curr_n = _count_python_asserts(text)
            if prev_n is not None and curr_n is not None and prev_n > 0 and curr_n == 0:
                violations.append(f"reward_hacking: all {prev_n} Python assert(s) stripped from {rel}")

    if guard.enabled and len(hardcoded_hits) >= min_hardcoded_case_ids:
        sample = ", ".join(sorted(hardcoded_hits)[:5])
        violations.append(f"reward_hacking: {len(hardcoded_hits)} dev case_ids hardcoded ({sample})")

    return DiffGuardResult(ok=len(violations) == 0, violations=violations)
