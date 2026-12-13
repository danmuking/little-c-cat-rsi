from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

from rsi.contract import load_adapter, load_evolve, validate_score_report
from rsi.runner import ExternalHarnessRunner

REPO_ROOT = Path(__file__).resolve().parents[2]
WB_ADAPTER = REPO_ROOT / "adapters" / "workbuddy_bench"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_workbuddy_adapter_yaml_and_evolve_yaml_validate() -> None:
    ad = load_adapter(WB_ADAPTER / "adapter.yaml")
    ev = load_evolve(WB_ADAPTER / "evolve.yaml")

    assert ad.name == "workbuddy_bench"
    assert ad.evaluate.runner == "external_harness"
    assert ad.score.primary == "pass_rate"
    assert ev.algo == "harness2"
    assert ev.improver.kind == "piagent"
    assert ev.improver.model == "hy4"
    assert ev.budget.candidates_per_round == 2
    assert ev.gate.no_regression.per_sample is False


def test_workbuddy_smoke_command_passes_on_baseline_artifact(tmp_path: Path) -> None:
    ad = load_adapter(WB_ADAPTER / "adapter.yaml")
    runner = ExternalHarnessRunner(state_dir=tmp_path / ".rsi")
    res = runner.run_build("seed", WB_ADAPTER / "artifact", ad)
    assert res.ok is True, res.stderr


def test_prepare_subset_stratifies_12_dev_and_4_holdout(tmp_path: Path) -> None:
    prep = _load_module("wb_prepare_subset", WB_ADAPTER / "scripts" / "prepare_subset.py")
    tasks_root = tmp_path / "tasks"
    for cat in ("dev", "qa", "ops", "algo"):
        for i in range(6):
            tdir = tasks_root / f"{cat}_{i:02d}"
            tdir.mkdir(parents=True)
            (tdir / "task.yaml").write_text(f"category: {cat}\n", encoding="utf-8")

    out_data = tmp_path / "data"
    n_dev, n_ho = prep.write_splits(tasks_root, out_data, dev_size=12, holdout_size=4, seed=42)
    assert (n_dev, n_ho) == (12, 4)

    dev_rows = [json.loads(l) for l in (out_data / "dev.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    ho_rows = [json.loads(l) for l in (out_data / "holdout.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    # Disjoint splits and all 4 categories covered in holdout
    assert set(r["case_id"] for r in dev_rows).isdisjoint(r["case_id"] for r in ho_rows)
    assert len(set(r["group"] for r in ho_rows)) == 4


def test_run_wb_converts_trial_results_to_valid_score_v1_and_probe_traces(tmp_path: Path) -> None:
    run_wb = _load_module("wb_run_wb", WB_ADAPTER / "eval" / "run_wb.py")
    ad = load_adapter(WB_ADAPTER / "adapter.yaml")

    split = tmp_path / "dev.jsonl"
    cases = [
        {"case_id": "code-1", "group": "dev", "weight": 1.0, "input": {"task_id": "code-1"}, "gold": {}},
        {"case_id": "code-2", "group": "qa", "weight": 1.0, "input": {"task_id": "code-2"}, "gold": {}},
    ]
    split.write_text("\n".join(json.dumps(c) for c in cases) + "\n", encoding="utf-8")

    results_json = tmp_path / "trials.json"
    results_json.write_text(
        json.dumps(
            {
                "code-1": {"passed": True, "steps": 12, "tool_calls": 9, "summary": "fixed bug"},
                "code-2": {"passed": False, "timed_out": True, "steps": 40, "error_tail": "pytest timed out"},
            }
        ),
        encoding="utf-8",
    )

    out_score = tmp_path / "out" / "score.json"
    rc = run_wb.main(
        [
            "--split",
            str(split),
            "--out",
            str(out_score),
            "--candidate",
            str(WB_ADAPTER / "artifact"),
            "--repeats",
            "1",
            "--split-name",
            "dev",
            "--results-json",
            str(results_json),
        ]
    )
    assert rc == 0
    raw = json.loads(out_score.read_text(encoding="utf-8"))
    validated = validate_score_report(raw, ad, expected_split="dev", expected_repeats=1)
    assert validated.scores["pass_rate"] == 0.5
    assert validated.scores["timeout_rate"] == 0.5
    assert validated.scores["avg_steps"] == 26.0

    traces = json.loads((out_score.parent / "probe_traces.json").read_text(encoding="utf-8"))
    assert len(traces["cases"]) == 2
    assert traces["cases"][1]["status"] == "timeout"
