from __future__ import annotations

import json
from pathlib import Path

from rsi.contract.adapter import AdapterConfig, load_adapter
from rsi.contract.evidence import EvidenceBundle, EvidenceCase
from rsi.contract.evolve import AceMemorySpec, EvolveConfig, MemorySpec, load_evolve
from rsi.contract.ledger import CostInfo, DiffSummary, GateDecision, ImproverInfo, LedgerRecord
from rsi.contract.score import CaseScoreModel, FailureItemModel, ScoreReportModel, validate_score_report
from rsi.contract.security import (
    AllowlistRule,
    DiffGuardSpec,
    NetworkPolicySpec,
    SecurityPolicySpec,
    load_security_policy,
)


def export_json_schemas(out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    models = {
        "adapter.schema.json": AdapterConfig,
        "evolve.schema.json": EvolveConfig,
        "score.schema.json": ScoreReportModel,
        "ledger.schema.json": LedgerRecord,
        "evidence.schema.json": EvidenceBundle,
    }
    written: list[Path] = []
    for filename, model in models.items():
        target = out_dir / filename
        target.write_text(
            json.dumps(model.model_json_schema(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        written.append(target)
    return written


__all__ = [
    "AceMemorySpec",
    "AdapterConfig",
    "AllowlistRule",
    "CaseScoreModel",
    "CostInfo",
    "DiffGuardSpec",
    "DiffSummary",
    "EvidenceBundle",
    "EvidenceCase",
    "EvolveConfig",
    "FailureItemModel",
    "GateDecision",
    "ImproverInfo",
    "LedgerRecord",
    "MemorySpec",
    "NetworkPolicySpec",
    "ScoreReportModel",
    "SecurityPolicySpec",
    "export_json_schemas",
    "load_adapter",
    "load_evolve",
    "load_security_policy",
    "validate_score_report",
]
