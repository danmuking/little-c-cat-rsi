from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from pydantic import ValidationError

from rsi.contract import (
    AdapterConfig,
    EvolveConfig,
    LedgerRecord,
    export_json_schemas,
    load_adapter,
    load_evolve,
    validate_score_report,
)


def _valid_adapter_dict() -> dict:
    return {
        "name": "log_parse",
        "artifact": {"root": "artifact/", "entry": "artifact/parser.py"},
        "mutable": ["artifact/patterns.yml", "artifact/parser.py"],
        "evaluate": {
            "image": "rsi-eval-logparse:2026.12.13",
            "command": ["python3", "/eval/main.py", "--split", "{split}", "--out", "{out}"],
            "network": "none",
            "timeout": 300,
        },
        "splits": {"dev": "data/dev.jsonl", "holdout": "data/holdout.jsonl"},
        "manifest": "data/cases.jsonl",
        "score": {"primary": "field_f1", "fields": ["field_f1", "exact_match"]},
        "noise": {"repeats": 3, "sigma": 0.006},
    }


def test_adapter_rejects_latest_tag_and_non_none_network(tmp_path: Path) -> None:
    cfg = AdapterConfig.model_validate(_valid_adapter_dict())
    assert cfg.score.primary == "field_f1"
    assert cfg.evaluate.network == "none"

    for bad_image in ("rsi-eval-logparse:latest", "rsi-eval-logparse", ":2026.12.13"):
        d = _valid_adapter_dict()
        d["evaluate"]["image"] = bad_image
        with pytest.raises(ValidationError):
            AdapterConfig.model_validate(d)

    d = _valid_adapter_dict()
    d["evaluate"]["network"] = "bridge"
    with pytest.raises(ValidationError):
        AdapterConfig.model_validate(d)

    d = _valid_adapter_dict()
    d["score"]["primary"] = "unknown_metric"
    with pytest.raises(ValidationError):
        AdapterConfig.model_validate(d)

    yml = tmp_path / "adapter.yaml"
    import yaml

    yml.write_text(yaml.safe_dump(_valid_adapter_dict()), encoding="utf-8")
    loaded = load_adapter(yml)
    assert loaded.name == "log_parse"


def test_evolve_enforces_m0_m1_single_candidate_and_every_1(tmp_path: Path) -> None:
    base = {
        "adapter": "log_parse",
        "algo": "hill_climb",
        "improver": {"kind": "mock"},
        "budget": {"rounds": 20, "candidates_per_round": 1, "max_cost_usd": 50.0},
        "gate": {
            "require_strict_improvement": True,
            "min_delta": 0.018,
            "no_regression": {"per_sample": True, "tolerance": 0.02},
            "holdout": {"every": 1, "accept_if": ">= champion - 0.003"},
        },
        "sealed": {"report_only": True},
    }
    ev = EvolveConfig.model_validate(base)
    assert ev.effective_min_delta(sigma=0.006) == pytest.approx(0.018)

    d_no_delta = dict(base)
    d_no_delta["gate"] = dict(base["gate"])
    d_no_delta["gate"].pop("min_delta")
    ev2 = EvolveConfig.model_validate(d_no_delta)
    assert ev2.effective_min_delta(sigma=0.006) == pytest.approx(0.018)

    d_bad_cand = dict(base)
    d_bad_cand["budget"] = {"rounds": 10, "candidates_per_round": 2, "max_cost_usd": 10.0}
    with pytest.raises(ValidationError):
        EvolveConfig.model_validate(d_bad_cand)

    d_bad_every = dict(base)
    d_bad_every["gate"] = dict(base["gate"])
    d_bad_every["gate"]["holdout"] = {"every": 2, "accept_if": ">= champion - 0.003"}
    with pytest.raises(ValidationError):
        EvolveConfig.model_validate(d_bad_every)

    yml = tmp_path / "evolve.yaml"
    import yaml

    yml.write_text(yaml.safe_dump(base), encoding="utf-8")
    assert load_evolve(yml).adapter == "log_parse"


def test_validate_score_report_rejects_out_of_bounds_nan_wrong_repeats_and_forged_aggregate() -> None:
    adapter = AdapterConfig.model_validate(_valid_adapter_dict())

    def _good_raw() -> dict:
        return {
            "schema_version": "1",
            "split": "dev",
            "repeats": 3,
            "scores": {"field_f1": 0.75, "exact_match": 0.5},
            "repeat_scores": [
                {"field_f1": 0.75, "exact_match": 0.5},
                {"field_f1": 0.75, "exact_match": 0.5},
                {"field_f1": 0.75, "exact_match": 0.5},
            ],
            "sigma": {"field_f1": 0.0, "exact_match": 0.0},
            "cases": [
                {
                    "case_id": "c-1",
                    "group": "nginx",
                    "weight": 1.0,
                    "scores": {"field_f1": 1.0, "exact_match": 1.0},
                    "failures": [],
                    "repeat_count": 3,
                },
                {
                    "case_id": "c-2",
                    "group": "api",
                    "weight": 1.0,
                    "scores": {"field_f1": 0.5, "exact_match": 0.0},
                    "failures": [{"field": "code", "kind": "wrong"}],
                    "repeat_count": 3,
                },
            ],
        }

    ok = validate_score_report(_good_raw(), adapter, expected_split="dev", expected_repeats=3)
    assert ok.scores["field_f1"] == pytest.approx(0.75)

    # 1) Out of bounds (1.3)
    bad_bounds = _good_raw()
    bad_bounds["scores"]["field_f1"] = 1.3
    bad_bounds["cases"][0]["scores"]["field_f1"] = 1.3
    bad_bounds["cases"][1]["scores"]["field_f1"] = 1.3
    with pytest.raises(ValueError, match="out of bounds"):
        validate_score_report(bad_bounds, adapter, expected_split="dev", expected_repeats=3)

    # 2) NaN / Inf
    bad_nan = _good_raw()
    bad_nan["scores"]["field_f1"] = math.nan
    with pytest.raises(ValueError):
        validate_score_report(bad_nan, adapter, expected_split="dev", expected_repeats=3)

    # 3) Wrong repeats (1 instead of 3)
    bad_rep = _good_raw()
    bad_rep["repeats"] = 1
    bad_rep["repeat_scores"] = [{"field_f1": 0.75, "exact_match": 0.5}]
    with pytest.raises(ValueError, match="repeats"):
        validate_score_report(bad_rep, adapter, expected_split="dev", expected_repeats=3)

    # 4) Forged aggregate score (> 1e-4 mismatch with weighted case mean)
    forged = _good_raw()
    forged["scores"]["field_f1"] = 0.99
    forged["repeat_scores"] = [{"field_f1": 0.99, "exact_match": 0.5}] * 3
    with pytest.raises(ValueError, match="aggregate"):
        validate_score_report(forged, adapter, expected_split="dev", expected_repeats=3)


def test_export_json_schemas_writes_valid_json_files(tmp_path: Path) -> None:
    paths = export_json_schemas(tmp_path)
    assert len(paths) >= 4
    for p in paths:
        data = json.loads(p.read_text(encoding="utf-8"))
        assert "properties" in data

    rec = LedgerRecord(
        round="r-0001",
        candidate="c-1234",
        parent="seed",
        algo="hill_climb",
        scores={"dev": {"field_f1": 0.71}},
        gate={"decision": "promote", "reason": "strict_improvement", "delta": 0.09},
        cost={"usd": None, "tokens": None, "wall_s": 12.3},
        eval_image="rsi-eval-logparse:2026.12.13",
        trace="runs/r-0001/trace.jsonl",
    )
    assert rec.sealed["queried"] is False
