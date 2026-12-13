#!/usr/bin/env python3
"""Stratified deterministic sampler creating dev.jsonl (12) + holdout.jsonl (4) + cases.jsonl from WorkBuddy Bench."""
from __future__ import annotations

import argparse
import json
import random
from collections import defaultdict
from pathlib import Path
from typing import Any


def discover_tasks(tasks_root: Path) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    for entry in sorted(tasks_root.iterdir()):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        group = "code"
        meta_file = entry / "task.yaml"
        if meta_file.is_file():
            for line in meta_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.strip().startswith("category:"):
                    group = line.split(":", 1)[1].strip().strip("'\"") or "code"
                    break
        elif "_" in entry.name:
            group = entry.name.split("_", 1)[0]
        tasks.append(
            {
                "case_id": entry.name,
                "group": group,
                "weight": 1.0,
                "input": {"task_id": entry.name, "task_path": str(entry.resolve())},
                "gold": {},
            }
        )
    return tasks


def stratified_split(
    tasks: list[dict[str, Any]],
    *,
    dev_size: int = 12,
    holdout_size: int = 4,
    seed: int = 42,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    total_needed = dev_size + holdout_size
    if len(tasks) < total_needed:
        raise ValueError(f"need at least {total_needed} tasks, found {len(tasks)}")

    by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in tasks:
        by_group[str(t["group"])].append(t)

    rng = random.Random(seed)
    ordered_groups = sorted(by_group.keys())
    for g in ordered_groups:
        rng.shuffle(by_group[g])

    # Round-robin across groups for balanced coverage
    selected: list[dict[str, Any]] = []
    while len(selected) < total_needed:
        progressed = False
        for g in ordered_groups:
            if by_group[g] and len(selected) < total_needed:
                selected.append(by_group[g].pop(0))
                progressed = True
        if not progressed:
            break

    holdout = selected[:holdout_size]
    dev = selected[holdout_size : holdout_size + dev_size]
    return dev, holdout


def write_splits(tasks_root: Path, out_data_dir: Path, *, dev_size: int = 12, holdout_size: int = 4, seed: int = 42) -> tuple[int, int]:
    tasks = discover_tasks(tasks_root)
    dev, holdout = stratified_split(tasks, dev_size=dev_size, holdout_size=holdout_size, seed=seed)
    out_data_dir.mkdir(parents=True, exist_ok=True)

    def _dump(p: Path, rows: list[dict[str, Any]]) -> None:
        p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")

    _dump(out_data_dir / "dev.jsonl", dev)
    _dump(out_data_dir / "holdout.jsonl", holdout)
    manifest = [{"case_id": r["case_id"], "group": r["group"], "weight": r["weight"]} for r in dev + holdout]
    _dump(out_data_dir / "cases.jsonl", manifest)
    return len(dev), len(holdout)


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare stratified WorkBuddy Bench dev/holdout slice")
    parser.add_argument("--tasks-root", required=True, type=Path, help="Path to datasets/wb-bench-code-v1.0/tasks")
    parser.add_argument("--out-dir", type=Path, default=Path(__file__).resolve().parents[1] / "data")
    parser.add_argument("--dev-size", type=int, default=12)
    parser.add_argument("--holdout-size", type=int, default=4)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    n_dev, n_ho = write_splits(
        args.tasks_root,
        args.out_dir,
        dev_size=args.dev_size,
        holdout_size=args.holdout_size,
        seed=args.seed,
    )
    print(f"prepared workbuddy_bench slice: dev={n_dev} holdout={n_ho} -> {args.out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
