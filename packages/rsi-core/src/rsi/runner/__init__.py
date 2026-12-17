from __future__ import annotations

from pathlib import Path

from rsi.contract import AdapterConfig
from rsi.runner.cache import CachedRunner, hash_worktree_contents
from rsi.runner.docker import BuildResult, DockerRunner, EvalRunResult
from rsi.runner.external import ExternalHarnessRunner


def create_runner(adapter: AdapterConfig, state_dir: Path) -> DockerRunner | ExternalHarnessRunner:
    if adapter.evaluate.runner == "external_harness":
        return ExternalHarnessRunner(state_dir=state_dir)
    return DockerRunner(state_dir=state_dir)


__all__ = [
    "BuildResult",
    "CachedRunner",
    "DockerRunner",
    "EvalRunResult",
    "ExternalHarnessRunner",
    "create_runner",
    "hash_worktree_contents",
]
