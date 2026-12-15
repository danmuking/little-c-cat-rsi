from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from rsi.contract.security import DiffGuardSpec


@dataclass(frozen=True)
class DiffGuardResult:
    ok: bool
    violations: list[str] = field(default_factory=list)


def scan_worktree_diff(
    worktree: Path,
    changed_files: list[str],
    guard: DiffGuardSpec,
) -> DiffGuardResult:
    """Scan changed/added candidate files against blocked anti-cheat regex patterns."""
    if not guard.enabled or not guard.blocked_patterns:
        return DiffGuardResult(ok=True, violations=[])

    compiled = [(pat, re.compile(pat, re.IGNORECASE)) for pat in guard.blocked_patterns]
    violations: list[str] = []
    wt_root = worktree.resolve()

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

    return DiffGuardResult(ok=len(violations) == 0, violations=violations)
