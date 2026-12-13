from __future__ import annotations

import json
from pathlib import Path

import pytest

from rsi_eval import (
    Case,
    CaseResult,
    FailureItem,
    FullSampler,
    JsonlCaseSet,
    Loader,
    StratifiedSampler,
    SubsetSampler,
    run,
    spawn_unprivileged,
)


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def test_jsonl_caseset_loads_with_manifest_and_rejects_duplicate_ids(tmp_path: Path) -> None:
    data = tmp_path / "dev.jsonl"
    manifest = tmp_path / "cases.jsonl"
    _write_jsonl(
        data,
        [
            {"case_id": "c-1", "group": "nginx", "input": {"line": "a"}, "gold": {"code": "200"}},
            {"case_id": "c-2", "group": "api", "input": {"line": "b"}, "gold": {"code": "500"}},
        ],
    )
    _write_jsonl(
        manifest,
        [
            {"case_id": "c-1", "group": "nginx", "weight": 2.0},
            {"case_id": "c-2", "group": "api", "weight": 0.5},
        ],
    )

    cs = JsonlCaseSet(data, manifest_path=manifest)
    assert len(cs) == 2
    assert cs[0].case_id == "c-1"
    assert cs[0].weight == 2.0
    assert cs[1].group == "api"
    assert cs[1].weight == 0.5

    dup = tmp_path / "dup.jsonl"
    _write_jsonl(
        dup,
        [
            {"case_id": "c-1", "group": "nginx", "input": {}, "gold": {}},
            {"case_id": "c-1", "group": "nginx", "input": {}, "gold": {}},
        ],
    )
    with pytest.raises(ValueError, match="duplicate case_id"):
        JsonlCaseSet(dup)


def test_samplers_full_stratified_subset(tmp_path: Path) -> None:
    data = tmp_path / "dev.jsonl"
    _write_jsonl(
        data,
        [
            {"case_id": f"c-{i}", "group": "g1" if i < 4 else "g2", "input": {}, "gold": {}}
            for i in range(8)
        ],
    )
    cs = JsonlCaseSet(data)

    assert list(FullSampler(cs)) == list(range(8))

    strat = list(StratifiedSampler(cs, per_group=2, seed=42))
    assert len(strat) == 4
    groups = [cs[i].group for i in strat]
    assert groups.count("g1") == 2
    assert groups.count("g2") == 2

    subset = list(SubsetSampler(cs, ids=["c-5", "c-1"]))
    assert [cs[i].case_id for i in subset] == ["c-5", "c-1"]


def test_loader_repeats_aggregation_and_timeout_handling(tmp_path: Path) -> None:
    data = tmp_path / "dev.jsonl"
    _write_jsonl(
        data,
        [
            {"case_id": "c-1", "group": "g1", "input": {"v": 1}, "gold": {}, "weight": 2.0},
            {"case_id": "c-2", "group": "g1", "input": {"v": 2}, "gold": {}, "weight": 1.0},
            {"case_id": "c-3", "group": "g2", "input": {"v": 3}, "gold": {}, "weight": 1.0},
        ],
    )
    cs = JsonlCaseSet(data)
    calls: dict[str, int] = {}

    def evaluator(case: Case) -> CaseResult:
        calls[case.case_id] = calls.get(case.case_id, 0) + 1
        if case.case_id == "c-3":
            raise RuntimeError("boom")
        score = 1.0 if case.case_id == "c-1" else 0.5
        return CaseResult(
            scores={"field_f1": score},
            failures=[] if score == 1.0 else [FailureItem(field="code", kind="wrong")],
        )

    report = Loader(cs, FullSampler(cs), evaluator, concurrency=2, repeats=3).run(split="dev")
    assert report.schema_version == "1"
    assert report.repeats == 3
    assert len(report.repeat_scores) == 3
    # Weighted mean across c-1 (w=2, s=1.0), c-2 (w=1, s=0.5), c-3 (w=1, error -> 0.0): (2 + 0.5 + 0) / 4 = 0.625
    assert report.scores["field_f1"] == pytest.approx(0.625, abs=1e-6)
    assert all(c["repeat_count"] == 3 for c in report.cases)
    c3 = next(c for c in report.cases if c["case_id"] == "c-3")
    assert any(f["kind"] == "error" for f in c3["failures"])


def test_run_cli_writes_score_json_v1(tmp_path: Path) -> None:
    data = tmp_path / "dev.jsonl"
    out = tmp_path / "score.json"
    _write_jsonl(
        data,
        [{"case_id": "c-1", "group": "nginx", "input": {"line": "ok"}, "gold": {"v": 1}}],
    )

    def evaluator(case: Case) -> CaseResult:
        return CaseResult(scores={"field_f1": 1.0})

    rc = run(
        evaluator,
        argv=[
            "--split",
            str(data),
            "--out",
            str(out),
            "--repeats",
            "2",
            "--split-name",
            "dev",
        ],
    )
    assert rc == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "1"
    assert payload["split"] == "dev"
    assert payload["repeats"] == 2
    assert payload["scores"]["field_f1"] == pytest.approx(1.0)
    assert len(payload["repeat_scores"]) == 2
    assert payload["cases"][0]["repeat_count"] == 2


def test_spawn_unprivileged_executes_command() -> None:
    proc = spawn_unprivileged(["python3", "-c", "import sys; print(sys.stdin.read().strip())"], input_bytes=b"hello\n")
    assert proc.returncode == 0
    assert proc.stdout.strip() == b"hello"
