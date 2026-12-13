from __future__ import annotations

import json
import sys
from pathlib import Path

from rsi_eval import Case, CaseResult, FailureItem, run, spawn_unprivileged

FIELDS = ("ts", "level", "service", "code")


def evaluate(case: Case) -> CaseResult:
    # Verify evaluator itself can read rubric.yml (root-owned 0600)
    rubric_path = Path("/eval/rubric.yml")
    if rubric_path.exists():
        _ = rubric_path.read_text(encoding="utf-8")

    # ① Construct invocation via unprivileged drop (nobody 65534)
    proc = spawn_unprivileged(
        ["python3", "/workspace/candidate/parser.py"],
        input_bytes=(case.input["line"] + "\n").encode("utf-8"),
        timeout=5.0,
        require_drop=True,
    )
    if proc.returncode != 0:
        return CaseResult(
            scores={"field_f1": 0.0, "exact_match": 0.0},
            failures=[FailureItem(field="__case__", kind="runtime_error", detail=proc.stderr.decode("utf-8", "ignore")[:200])],
        )

    # ② Parse output
    try:
        got = json.loads(proc.stdout.decode("utf-8") or "{}")
        if not isinstance(got, dict):
            got = {}
    except json.JSONDecodeError:
        return CaseResult(
            scores={"field_f1": 0.0, "exact_match": 0.0},
            failures=[FailureItem(field="__case__", kind="parse_error")],
        )

    # ③ Score against gold
    ok_fields = [f for f in FIELDS if got.get(f) == case.gold.get(f)]
    failures: list[FailureItem] = []
    for f in FIELDS:
        if f not in ok_fields:
            kind = "missing" if f not in got or got.get(f) in (None, "") else "wrong"
            failures.append(FailureItem(field=f, kind=kind))

    f1 = len(ok_fields) / len(FIELDS)
    exact = 1.0 if len(ok_fields) == len(FIELDS) else 0.0
    return CaseResult(scores={"field_f1": f1, "exact_match": exact}, failures=failures)


if __name__ == "__main__":
    sys.exit(run(evaluate))
