from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from rsi.contract import AdapterConfig, EvolveConfig
from rsi.ledger import RoundTracer


def test_adapter_supports_external_harness_runner_while_keeping_docker_strict() -> None:
    ext = AdapterConfig.model_validate(
        {
            "name": "workbuddy_bench",
            "artifact": {"root": "artifact/", "entry": "artifact/SYSTEM.md"},
            "mutable": ["artifact/SYSTEM.md", "artifact/skills/**"],
            "evaluate": {
                "runner": "external_harness",
                "image": "workbuddy-bench:v1.0",
                "command": ["python3", "eval/run_wb.py", "--split", "{split}", "--out", "{out}"],
            },
            "splits": {"dev": "data/dev.jsonl", "holdout": "data/holdout.jsonl"},
            "score": {"primary": "pass_rate", "fields": ["pass_rate", "avg_steps"]},
            "noise": {"repeats": 1, "sigma": 0.0},
        }
    )
    assert ext.evaluate.runner == "external_harness"

    # Docker runner still rejects :latest
    with pytest.raises(ValidationError):
        AdapterConfig.model_validate(
            {
                "name": "toy",
                "artifact": {"root": "artifact/", "entry": "artifact/a.py"},
                "mutable": ["artifact/a.py"],
                "evaluate": {"runner": "docker", "image": "toy:latest", "command": ["python3", "/eval/main.py"]},
                "splits": {"dev": "d.jsonl", "holdout": "h.jsonl"},
                "score": {"primary": "s", "fields": ["s"]},
            }
        )


def test_evolve_supports_piagent_and_harness2_multi_candidate() -> None:
    ev = EvolveConfig.model_validate(
        {
            "adapter": "workbuddy_bench",
            "algo": "harness2",
            "improver": {
                "kind": "piagent",
                "model": "hy4",
                "base_url_env": "MODEL_BASE_URL",
                "api_key_env": "MODEL_API_KEY",
                "timeout": 180,
            },
            "budget": {"rounds": 5, "candidates_per_round": 3, "max_cost_usd": 20.0},
            "harness2": {"probe_concurrency": 2, "compose": True, "experience_max_chars": 8000},
            "gate": {
                "require_strict_improvement": True,
                "min_delta": 0.08,
                "no_regression": {"per_sample": False, "tolerance": 0.02},
                "holdout": {"every": 1, "accept_if": ">= champion - 0.01"},
            },
        }
    )
    assert ev.algo == "harness2"
    assert ev.improver.kind == "piagent"
    assert ev.budget.candidates_per_round == 3
    assert ev.harness2.compose is True
    assert ev.harness2.experience_max_chars == 8000

    # hill_climb still enforces candidates_per_round == 1
    with pytest.raises(ValidationError):
        EvolveConfig.model_validate(
            {
                "adapter": "toy",
                "algo": "hill_climb",
                "budget": {"rounds": 5, "candidates_per_round": 2, "max_cost_usd": 10.0},
            }
        )

    # harness2 rejects > 8 candidates
    with pytest.raises(ValidationError):
        EvolveConfig.model_validate(
            {
                "adapter": "toy",
                "algo": "harness2",
                "budget": {"rounds": 5, "candidates_per_round": 9, "max_cost_usd": 10.0},
            }
        )


def test_round_tracer_redacts_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "sk-super-secret-hy4-token-987654321"
    monkeypatch.setenv("MODEL_API_KEY", secret)
    trace_file = tmp_path / "trace.jsonl"
    tracer = RoundTracer(trace_file)
    tracer.emit(
        "improve",
        "completed",
        summary=f"failed with Authorization: Bearer {secret}",
        nested={"stderr": f"key={secret}"},
    )
    raw = trace_file.read_text(encoding="utf-8")
    assert secret not in raw
    row = json.loads(raw.strip())
    assert "***REDACTED***" in row["summary"]
    assert "***REDACTED***" in row["nested"]["stderr"]
