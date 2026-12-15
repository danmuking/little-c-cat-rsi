from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Sequence
from pathlib import Path

from rsi_eval.caseset import JsonlCaseSet
from rsi_eval.loader import Loader
from rsi_eval.sampler import FullSampler, Sampler, SubsetSampler
from rsi_eval.types import Case, CaseResult


def run(
    evaluate: Callable[[Case], CaseResult],
    argv: Sequence[str] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description="rsi-eval runner")
    parser.add_argument("--split", required=True, help="Path to split JSONL file")
    parser.add_argument("--manifest", default=None, help="Optional path to cases.jsonl manifest")
    parser.add_argument("--out", required=True, help="Path to write score.json")
    parser.add_argument("--split-name", default="dev", help="Split name (dev/holdout)")
    parser.add_argument("--repeats", type=int, default=1, help="Number of evaluation repeats")
    parser.add_argument("--concurrency", type=int, default=8, help="Worker thread count")
    parser.add_argument("--timeout", type=float, default=60.0, help="Per-case timeout seconds")
    parser.add_argument("--subset-ids", default=None, help="Optional comma-separated case_ids for minibatch evaluation")
    args = parser.parse_args(argv)

    caseset = JsonlCaseSet(args.split, manifest_path=args.manifest)
    sampler: Sampler
    if args.subset_ids:
        ids = [tok.strip() for tok in args.subset_ids.split(",") if tok.strip()]
        sampler = SubsetSampler(caseset, ids=ids)
    else:
        sampler = FullSampler(caseset)
    loader = Loader(
        caseset,
        sampler,
        evaluate,
        concurrency=args.concurrency,
        timeout=args.timeout,
        repeats=args.repeats,
    )
    report = loader.run(split=args.split_name)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0
