from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from rsi.contract import AdapterConfig, ScoreReportModel
from rsi.runner.docker import BuildResult, EvalRunResult


def hash_worktree_contents(worktree: Path) -> str:
    """Deterministic SHA-256 hash of all non-.git files inside a candidate worktree."""
    h = hashlib.sha256()
    root = worktree.resolve()
    files = sorted(
        p for p in root.rglob("*")
        if p.is_file() and ".git" not in p.relative_to(root).parts
    )
    for f in files:
        rel = f.relative_to(root).as_posix()
        h.update(rel.encode("utf-8"))
        h.update(b"\x00")
        h.update(f.read_bytes())
        h.update(b"\x00")
    return h.hexdigest()


class CachedRunner:
    """Content-addressed evaluation cache wrapper for DockerRunner / ExternalHarnessRunner."""

    def __init__(self, inner: Any, state_dir: Path) -> None:
        self.inner = inner
        self.cache_dir = (state_dir / "eval_cache").resolve()
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.hits = 0
        self.misses = 0

    def cleanup_round_containers(self, round_id: str) -> int:
        return self.inner.cleanup_round_containers(round_id)

    def run_build(self, round_id: str, worktree: Path, adapter: AdapterConfig) -> BuildResult:
        return self.inner.run_build(round_id, worktree, adapter)

    def _cache_key(
        self,
        worktree: Path,
        adapter: AdapterConfig,
        split_name: str,
        subset_ids: list[str] | None,
    ) -> str:
        payload = {
            "tree_hash": hash_worktree_contents(worktree),
            "split": split_name,
            "subset_ids": sorted(subset_ids) if subset_ids is not None else None,
            "image": adapter.evaluate.image,
            "command": list(adapter.evaluate.command),
            "repeats": adapter.noise.repeats,
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()

    def run_eval(
        self,
        round_id: str,
        worktree: Path,
        adapter: AdapterConfig,
        adapter_dir: Path,
        *,
        split_name: str,
        build_dir: Path | None = None,
        subset_ids: list[str] | None = None,
    ) -> EvalRunResult:
        key = self._cache_key(worktree, adapter, split_name, subset_ids)
        cache_file = self.cache_dir / f"{key}.json"
        if cache_file.is_file():
            try:
                data = json.loads(cache_file.read_text(encoding="utf-8"))
                report = ScoreReportModel.model_validate(data["report"])
                self.hits += 1
                return EvalRunResult(
                    ok=True,
                    reason="cache_hit",
                    report=report,
                    exit_code=0,
                    image_digest=str(data.get("image_digest", "")),
                    wall_s=0.0,
                    probe_traces=data.get("probe_traces"),
                )
            except Exception:  # noqa: BLE001
                pass

        self.misses += 1
        res: EvalRunResult = self.inner.run_eval(
            round_id,
            worktree,
            adapter,
            adapter_dir,
            split_name=split_name,
            build_dir=build_dir,
            subset_ids=subset_ids,
        )
        if res.ok and res.report is not None:
            tmp = cache_file.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(
                    {
                        "report": res.report.model_dump(),
                        "image_digest": res.image_digest,
                        "probe_traces": res.probe_traces,
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            os.replace(tmp, cache_file)
        return res
