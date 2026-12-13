#!/usr/bin/env python3
"""WorkBuddy Bench evaluator adapter: runs Harbor/WorkBuddy Bench and emits score.json (v1) + probe_traces.json."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from pi_wb_harness import generate_wb_harness_yaml, validate_harness_yaml  # noqa: E402


def load_split_cases(split_path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for raw in split_path.read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if s:
            rows.append(json.loads(s))
    return rows


def convert_wb_results_to_score_report(
    cases: list[dict[str, Any]],
    trial_results: dict[str, dict[str, Any]],
    *,
    split_name: str,
    repeats: int = 1,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Convert WorkBuddy Bench trial outcomes into strict rsi-core score.json (v1) + probe_traces.json."""
    case_rows: list[dict[str, Any]] = []
    trace_rows: list[dict[str, Any]] = []

    total_weight = 0.0
    w_pass = 0.0
    w_steps = 0.0
    w_timeout = 0.0

    for c in cases:
        cid = str(c["case_id"])
        group = str(c.get("group", "code"))
        weight = float(c.get("weight", 1.0))
        res = trial_results.get(cid, {})

        passed = bool(res.get("passed", False))
        timed_out = bool(res.get("timed_out", False))
        steps = min(200.0, max(0.0, float(res.get("steps", 0.0))))
        pass_val = 1.0 if passed else 0.0
        to_val = 1.0 if timed_out else 0.0

        failures: list[dict[str, Any]] = []
        if not passed:
            kind = "timeout" if timed_out else str(res.get("failure_kind", "test_failed"))
            failures.append({"field": "tests", "kind": kind, "detail": str(res.get("error_tail", ""))[:200]})

        case_rows.append(
            {
                "case_id": cid,
                "group": group,
                "weight": weight,
                "scores": {"pass_rate": pass_val, "avg_steps": steps, "timeout_rate": to_val},
                "failures": failures,
                "repeat_count": repeats,
            }
        )
        trace_rows.append(
            {
                "case_id": cid,
                "group": group,
                "status": "pass" if passed else ("timeout" if timed_out else "fail"),
                "tool_calls": int(res.get("tool_calls", steps)),
                "summary": str(res.get("summary", ""))[:300],
                "error_tail": str(res.get("error_tail", ""))[:300],
            }
        )

        total_weight += weight
        w_pass += weight * pass_val
        w_steps += weight * steps
        w_timeout += weight * to_val

    agg = {
        "pass_rate": w_pass / total_weight if total_weight > 0 else 0.0,
        "avg_steps": w_steps / total_weight if total_weight > 0 else 0.0,
        "timeout_rate": w_timeout / total_weight if total_weight > 0 else 0.0,
    }

    score_report = {
        "schema_version": "1",
        "split": split_name,
        "repeats": repeats,
        "scores": agg,
        "repeat_scores": [dict(agg) for _ in range(repeats)],
        "sigma": {"pass_rate": 0.0, "avg_steps": 0.0, "timeout_rate": 0.0},
        "cases": case_rows,
    }
    probe_traces = {"split": split_name, "cases": trace_rows}
    return score_report, probe_traces


def parse_harbor_results(results_dir: Path) -> dict[str, dict[str, Any]]:
    """Parse Harbor / WorkBuddy Bench TrialResult JSON files (handles <task>__<hash>/result.json and null rewards)."""
    parsed: dict[str, dict[str, Any]] = {}
    for summary_file in results_dir.rglob("result.json"):
        data = json.loads(summary_file.read_text(encoding="utf-8"))
        raw_parent = summary_file.parent.name
        tid = str(data.get("task_name") or data.get("task_id") or raw_parent.split("__", 1)[0])

        reward_val: float | None = None
        verifier = data.get("verifier_result")
        if isinstance(verifier, dict):
            rewards = verifier.get("rewards")
            if isinstance(rewards, dict) and isinstance(rewards.get("reward"), (int, float)):
                reward_val = float(rewards["reward"])
        if reward_val is None and isinstance(data.get("reward"), (int, float)):
            reward_val = float(data["reward"])

        passed = bool(data.get("passed")) or (reward_val is not None and reward_val >= 1.0)
        parsed[tid] = {
            "passed": passed,
            "timed_out": bool(data.get("timed_out", False)),
            "steps": float(data.get("steps") or 0),
            "tool_calls": int(data.get("tool_calls") or 0),
            "summary": str(data.get("summary") or ""),
            "error_tail": str(data.get("error") or "")[-300:],
        }
    return parsed


def _run_workbuddy_bench_live(
    *,
    wb_root: Path,
    cases: list[dict[str, Any]],
    candidate_dir: Path,
    out_dir: Path,
) -> dict[str, dict[str, Any]]:
    """Invoke Tencent/workbuddy-bench via its native 4-layer config slugs (`--job <slug>`)."""
    slug = f"rsi_{out_dir.name}_{os.getpid()}"
    model_name = os.environ.get("MODEL_NAME", "hy4")

    model_cfg_path = wb_root / "configs" / "models" / "rsi" / f"{slug}.yaml"
    harness_cfg_path = wb_root / "configs" / "harnesses" / "pi-agent-rsi" / f"{slug}.yaml"
    job_cfg_path = wb_root / "configs" / "jobs" / f"{slug}.yaml"
    results_dir = out_dir / "wb_results"

    try:
        model_cfg_path.parent.mkdir(parents=True, exist_ok=True)
        model_cfg_path.write_text(
            yaml.safe_dump(
                {
                    "model": {
                        "name": model_name,
                        "protocols": ["openai"],
                        "backend_url_env": "MODEL_BASE_URL",
                        "backend_key_env": "MODEL_API_KEY",
                    }
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        generate_wb_harness_yaml(candidate_dir=candidate_dir, out_path=harness_cfg_path)
        job_cfg_path.parent.mkdir(parents=True, exist_ok=True)
        job_cfg_path.write_text(
            yaml.safe_dump(
                {
                    "model": f"rsi/{slug}",
                    "harness": f"pi-agent-rsi/{slug}",
                    "model_connection": "local_proxy",
                    "tasks": [c["input"]["task_path"] for c in cases],
                    "output_dir": str(results_dir),
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )

        env = dict(os.environ)
        env["PYTHONPATH"] = f"{SCRIPT_DIR}:{env.get('PYTHONPATH', '')}".rstrip(":")
        proc = subprocess.run(
            ["uv", "run", "./scripts/run.sh", "--job", slug],
            cwd=str(wb_root),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"workbuddy-bench exited with {proc.returncode}: {proc.stderr[-500:]}")
        return parse_harbor_results(results_dir)
    finally:
        for p in (model_cfg_path, harness_cfg_path, job_cfg_path):
            if p.is_file():
                p.unlink()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WorkBuddy Bench rsi-core adapter evaluator")
    parser.add_argument("--split", required=True)
    parser.add_argument("--manifest", default=None)
    parser.add_argument("--out", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--split-name", default="dev")
    parser.add_argument("--results-json", default=None, help="Optional precomputed trial results JSON for offline replay")
    args = parser.parse_args(argv)

    candidate_dir = Path(args.candidate).resolve()
    if (candidate_dir / "harness.yaml").is_file():
        validate_harness_yaml(candidate_dir / "harness.yaml")

    cases = load_split_cases(Path(args.split))
    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if args.results_json:
        trial_results = json.loads(Path(args.results_json).read_text(encoding="utf-8"))
    else:
        wb_root_env = os.environ.get("WB_BENCH_ROOT", "")
        if not wb_root_env or not Path(wb_root_env).is_dir():
            print(
                "error: set WB_BENCH_ROOT to a checked-out Tencent/workbuddy-bench repo "
                "(or pass --results-json for offline verification)",
                file=sys.stderr,
            )
            return 2
        trial_results = _run_workbuddy_bench_live(
            wb_root=Path(wb_root_env).resolve(),
            cases=cases,
            candidate_dir=candidate_dir,
            out_dir=out_path.parent,
        )

    score_report, probe_traces = convert_wb_results_to_score_report(
        cases,
        trial_results,
        split_name=args.split_name,
        repeats=args.repeats,
    )
    out_path.write_text(json.dumps(score_report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out_path.parent / "probe_traces.json").write_text(
        json.dumps(probe_traces, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
