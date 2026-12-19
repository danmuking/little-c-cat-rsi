from __future__ import annotations

import csv
import json
import random
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from rsi.security.pii import sanitize_pii_obj


@dataclass(frozen=True)
class OnboardSummary:
    adapter_dir: Path
    adapter_name: str
    total_cases: int
    train_count: int
    dev_count: int
    holdout_count: int
    groups: dict[str, int]
    pii_redactions: dict[str, int]
    scorer_kind: str


def _parse_maybe_json(val: Any) -> Any:
    if not isinstance(val, str):
        return val
    s = val.strip()
    if (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
        try:
            return json.loads(s)
        except json.JSONDecodeError:
            return val
    return val


def load_badcase_source(source_path: Path) -> list[dict[str, Any]]:
    """Load raw business badcases from CSV, JSONL, or JSON array."""
    suffix = source_path.suffix.lower()
    raw_rows: list[dict[str, Any]] = []
    if suffix == ".csv":
        with source_path.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                raw_rows.append(dict(row))
    elif suffix == ".json":
        data = json.loads(source_path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            raw_rows = [r for r in data if isinstance(r, dict)]
        elif isinstance(data, dict) and isinstance(data.get("cases"), list):
            raw_rows = [r for r in data["cases"] if isinstance(r, dict)]
        else:
            raise ValueError(f"JSON source must be a list of case objects: {source_path}")
    else:
        for line in source_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s:
                continue
            obj = json.loads(s)
            if isinstance(obj, dict):
                raw_rows.append(obj)

    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, row in enumerate(raw_rows, start=1):
        cid = str(row.get("case_id") or row.get("id") or f"case-{idx:04d}").strip()
        if cid in seen_ids:
            cid = f"{cid}-{idx:04d}"
        seen_ids.add(cid)

        group = str(row.get("group") or row.get("category") or row.get("slice") or "default").strip() or "default"
        inp = _parse_maybe_json(row.get("input", row.get("query", row.get("prompt", ""))))
        gold = _parse_maybe_json(row.get("gold", row.get("expected", row.get("label", ""))))
        weight = float(row.get("weight", 1.0) or 1.0)
        entry: dict[str, Any] = {
            "case_id": cid,
            "group": group,
            "weight": weight,
            "input": inp,
            "gold": gold,
        }
        if row.get("bad_output") or row.get("failure_reason"):
            entry["meta"] = {
                "bad_output": row.get("bad_output", ""),
                "failure_reason": row.get("failure_reason", ""),
            }
        normalized.append(entry)
    return normalized


def split_stratified(
    cases: list[dict[str, Any]],
    *,
    train_ratio: float = 0.2,
    dev_ratio: float = 0.5,
    holdout_ratio: float = 0.3,
    seed: int = 42,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Deterministically split cases into disjoint train/dev/holdout preserving group balance.

    Guarantees at least 1 dev and 1 holdout sample whenever len(cases) >= 2 so holdout
    verification is never silently bypassed.
    """
    if len(cases) < 2:
        raise ValueError("onboard requires at least 2 cases to create non-empty dev and holdout splits")

    total_r = train_ratio + dev_ratio + holdout_ratio
    tr_r = train_ratio / total_r
    dv_r = dev_ratio / total_r

    by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in cases:
        by_group[c["group"]].append(c)

    rng = random.Random(seed)
    train: list[dict[str, Any]] = []
    dev: list[dict[str, Any]] = []
    holdout: list[dict[str, Any]] = []

    for grp in sorted(by_group.keys()):
        items = list(by_group[grp])
        rng.shuffle(items)
        n = len(items)
        if n == 1:
            # Balance singletons across dev/holdout
            if len(holdout) < len(dev):
                holdout.append(items[0])
            else:
                dev.append(items[0])
            continue
        if n == 2:
            dev.append(items[0])
            holdout.append(items[1])
            continue

        n_holdout = max(1, round(n * (1.0 - tr_r - dv_r)))
        n_train = int(round(n * tr_r)) if tr_r > 0 else 0
        if n_train + n_holdout >= n:
            n_train = max(0, n - n_holdout - 1)
        n_dev = n - n_train - n_holdout
        if n_dev < 1:
            n_dev = 1
            n_holdout = max(1, n - n_train - n_dev)

        train.extend(items[:n_train])
        dev.extend(items[n_train : n_train + n_dev])
        holdout.extend(items[n_train + n_dev :])

    # Final safety invariant: both dev and holdout must be non-empty
    if not holdout and len(dev) >= 2:
        holdout.append(dev.pop())
    if not dev and len(holdout) >= 2:
        dev.append(holdout.pop())

    return train, dev, holdout


_BUILTIN_EVAL_SCRIPT = '''#!/usr/bin/env python3
"""Auto-generated zero-code evaluator powered by rsi_eval.scorers."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from rsi_eval import Case, CaseResult, FailureItem, evaluate_with_builtin_scorer, run


def main() -> None:
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--candidate", required=True)
    known, remaining = pre.parse_known_args()
    candidate_dir = Path(known.candidate).resolve()

    scorer_cfg = json.loads((Path(__file__).resolve().parent / "scorer.json").read_text(encoding="utf-8"))
    kind = scorer_cfg["kind"]
    cfg = scorer_cfg.get("config", {})
    entry_rel = scorer_cfg.get("entry_file", "solution.py")

    def evaluator(case: Case) -> CaseResult:
        entry = candidate_dir / entry_rel
        if not entry.is_file():
            entry = candidate_dir / "artifact" / entry_rel
        t0 = time.monotonic()
        if entry.suffix == ".py":
            proc = subprocess.run(
                [sys.executable, str(entry)],
                input=json.dumps(case.input, ensure_ascii=False),
                capture_output=True,
                text=True,
                timeout=int(cfg.get("timeout_s", 15)),
                check=False,
            )
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            if proc.returncode != 0:
                return CaseResult(
                    scores={"score": 0.0, "format_valid": 0.0, "safety_pass": 1.0, "latency_ms": round(elapsed_ms, 2)},
                    failures=[FailureItem(field="runtime", kind="nonzero_exit", detail=proc.stderr[:200])],
                )
            actual = proc.stdout.strip()
        else:
            actual = entry.read_text(encoding="utf-8")
            elapsed_ms = (time.monotonic() - t0) * 1000.0

        scores, failures = evaluate_with_builtin_scorer(
            kind=kind, actual=actual, gold=case.gold, case_input=case.input, config=cfg
        )
        scores.setdefault("latency_ms", round(elapsed_ms, 2))
        return CaseResult(
            scores=scores,
            failures=failures,
        )

    run(evaluator, argv=remaining)


if __name__ == "__main__":
    main()
'''


def onboard_from_badcases(
    *,
    source_path: Path,
    out_dir: Path,
    adapter_name: str | None = None,
    scorer_kind: str = "exact_match",
    scorer_config: dict[str, Any] | None = None,
    algo: str = "hyperband",
    improver_kind: str = "antigravity",
    artifact_kind: str = "code",
    redact_pii: bool = True,
    train_ratio: float = 0.2,
    dev_ratio: float = 0.5,
    holdout_ratio: float = 0.3,
    seed: int = 42,
) -> OnboardSummary:
    """One-command business onboarding: Badcase CSV/JSONL -> PII redaction -> stratified splits -> runnable adapter."""
    cases = load_badcase_source(source_path)
    pii_counts: Counter[str] = Counter()
    if redact_pii:
        sanitized_cases: list[dict[str, Any]] = []
        for c in cases:
            clean_c, counts = sanitize_pii_obj(c)
            pii_counts.update(counts)
            sanitized_cases.append(clean_c)
        cases = sanitized_cases

    train, dev, holdout = split_stratified(
        cases,
        train_ratio=train_ratio,
        dev_ratio=dev_ratio,
        holdout_ratio=holdout_ratio,
        seed=seed,
    )

    name = (adapter_name or out_dir.name).lower().replace("-", "_")
    (out_dir / "artifact").mkdir(parents=True, exist_ok=True)
    (out_dir / "eval").mkdir(parents=True, exist_ok=True)
    (out_dir / "data" / "sealed").mkdir(parents=True, exist_ok=True)

    def _write_jsonl(p: Path, rows: list[dict[str, Any]]) -> None:
        p.write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else ""),
            encoding="utf-8",
        )

    _write_jsonl(out_dir / "data" / "train.jsonl", train)
    _write_jsonl(out_dir / "data" / "dev.jsonl", dev)
    _write_jsonl(out_dir / "data" / "holdout.jsonl", holdout)
    _write_jsonl(
        out_dir / "data" / "cases.jsonl",
        [{"case_id": c["case_id"], "group": c["group"], "weight": c["weight"]} for c in cases],
    )

    if artifact_kind == "prompt":
        entry_file = "PROMPT.md"
        (out_dir / "artifact" / entry_file).write_text(
            "# Business System Prompt\n\nFollow all output format and safety rules strictly.\n",
            encoding="utf-8",
        )
    else:
        entry_file = "solution.py"
        (out_dir / "artifact" / entry_file).write_text(
            "import json, sys\n\ndata = json.loads(sys.stdin.read() or 'null')\nprint(json.dumps(data, ensure_ascii=False))\n",
            encoding="utf-8",
        )

    (out_dir / "eval" / "scorer.json").write_text(
        json.dumps({"kind": scorer_kind, "entry_file": entry_file, "config": scorer_config or {}}, indent=2) + "\n",
        encoding="utf-8",
    )
    eval_script = out_dir / "eval" / "run_builtin.py"
    eval_script.write_text(_BUILTIN_EVAL_SCRIPT, encoding="utf-8")

    (out_dir / "adapter.yaml").write_text(
        yaml.safe_dump(
            {
                "name": name,
                "artifact": {"root": "artifact/", "entry": f"artifact/{entry_file}"},
                "mutable": [f"artifact/{entry_file}"],
                "evaluate": {
                    "runner": "external_harness",
                    "image": f"rsi-eval-{name}:2026.12.18",
                    "command": [
                        sys.executable,
                        str(eval_script.resolve()),
                        "--candidate",
                        "{candidate}",
                        "--split",
                        "{split}",
                        "--out",
                        "{out}",
                        "--repeats",
                        "{repeats}",
                        "--split-name",
                        "{split_name}",
                        "--subset-ids",
                        "{subset_ids}",
                    ],
                    "timeout": 180,
                },
                "splits": {"dev": "data/dev.jsonl", "holdout": "data/holdout.jsonl"},
                "manifest": "data/cases.jsonl",
                "score": {
                    "primary": "score",
                    "fields": ["score", "format_valid", "safety_pass", "latency_ms"],
                    "bounds": {
                        "score": [0.0, 1.0],
                        "format_valid": [0.0, 1.0],
                        "safety_pass": [0.0, 1.0],
                        "latency_ms": [0.0, 600000.0],
                    },
                },
                "noise": {"repeats": 1, "sigma": 0.005},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    (out_dir / "evolve.yaml").write_text(
        yaml.safe_dump(
            {
                "adapter": name,
                "algo": algo,
                "improver": {"kind": improver_kind, "timeout": 300},
                "budget": {
                    "rounds": 15,
                    "candidates_per_round": 1 if algo == "hill_climb" else 4,
                    "max_cost_usd": 30.0,
                },
                "gate": {
                    "require_strict_improvement": True,
                    "min_delta": 0.015,
                    "no_regression": {"per_sample": True, "tolerance": 0.02},
                    "holdout": {"every": 1, "accept_if": ">= champion - 0.005"},
                },
                "sealed": {"report_only": True},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    group_counts = Counter(c["group"] for c in cases)
    return OnboardSummary(
        adapter_dir=out_dir.resolve(),
        adapter_name=name,
        total_cases=len(cases),
        train_count=len(train),
        dev_count=len(dev),
        holdout_count=len(holdout),
        groups=dict(group_counts),
        pii_redactions=dict(pii_counts),
        scorer_kind=scorer_kind,
    )
