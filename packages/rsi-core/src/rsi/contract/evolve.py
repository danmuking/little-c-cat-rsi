from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from rsi.contract.security import SecurityPolicySpec

_ACCEPT_IF_RE = re.compile(
    r"^\s*(>=|<=|>|<)\s*"
    r"(?:(champion)(?:\s*([+-])\s*(\d+(?:\.\d+)?))?|(-?\d+(?:\.\d+)?))\s*$"
)


class ImproverSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal[
        "mock",
        "antigravity",
        "piagent",
        "claude_code",
        "claude",
        "codex",
        "cursor",
        "gemini_cli",
        "gemini",
        "opencode",
        "aider",
        "command",
    ] = "antigravity"
    command: str | None = None
    model: str | None = None
    effort: str | None = None
    base_url: str | None = None
    base_url_env: str = "MODEL_BASE_URL"
    api_key_env: str = "MODEL_API_KEY"
    model_env: str = "MODEL_NAME"
    provider: str = "openai-compat"
    timeout: int = Field(default=300, gt=0)
    extra: dict[str, Any] = Field(default_factory=dict)


class BudgetSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rounds: int = Field(default=20, ge=1)
    candidates_per_round: int = Field(default=1, ge=1, le=8)
    max_cost_usd: float = Field(default=100.0, ge=0.0)
    max_tokens: int | None = Field(default=None, ge=1)
    max_wall_seconds: float | None = Field(default=None, gt=0.0)
    eval_cache: bool = True


class Harness2Spec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    probe_concurrency: int = Field(default=1, ge=1, le=8)
    compose: bool = True
    experience_max_chars: int = Field(default=12000, ge=500)
    perspectives: list[str] = Field(
        default_factory=lambda: [
            "planning_and_decomposition",
            "tooling_and_verification",
            "error_recovery_and_guardrails",
        ]
    )


class NoRegressionSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    per_sample: bool = True
    tolerance: float = Field(default=0.02, ge=0.0)


class HoldoutGateSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    every: int = Field(default=1, ge=1)
    accept_if: str = ">= champion - 0.003"

    @field_validator("every")
    @classmethod
    def _m0_m1_every_one(cls, v: int) -> int:
        if v != 1:
            raise ValueError("M0-M1 enforces gate.holdout.every == 1")
        return v

    @field_validator("accept_if")
    @classmethod
    def _validate_accept_if(cls, v: str) -> str:
        m = _ACCEPT_IF_RE.match(v)
        if not m:
            raise ValueError(f"unsupported or unsafe holdout.accept_if expression: {v!r}")
        for grp in (m.group(4), m.group(5)):
            if grp is not None and not math.isfinite(float(grp)):
                raise ValueError(f"non-finite numeric literal in holdout.accept_if: {v!r}")
        return v


class GateSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    require_strict_improvement: bool = True
    min_delta: float | None = Field(default=None, ge=0.0)
    no_regression: NoRegressionSpec = Field(default_factory=NoRegressionSpec)
    holdout: HoldoutGateSpec = Field(default_factory=HoldoutGateSpec)
    constraints: dict[str, str] = Field(default_factory=dict)

    @field_validator("constraints")
    @classmethod
    def _validate_constraints(cls, v: dict[str, str]) -> dict[str, str]:
        for metric, expr in v.items():
            m = _ACCEPT_IF_RE.match(expr)
            if not m:
                raise ValueError(f"unsupported or unsafe constraint for {metric!r}: {expr!r}")
            for grp in (m.group(4), m.group(5)):
                if grp is not None and not math.isfinite(float(grp)):
                    raise ValueError(f"non-finite numeric literal in constraint {metric!r}: {expr!r}")
        return v


class SealedSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_only: bool = True


class GepaSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    minibatch_size: int = Field(default=8, ge=1)
    minibatch_eval: bool = False
    merge_prob: float = Field(default=0.25, ge=0.0, le=1.0)
    seed: int = 42
    frontier_by: Literal["case", "group"] = "case"


class AceMemorySpec(BaseModel):
    """ACE playbook memory. ``enabled`` defaults off so existing evolve.yaml files keep the legacy path."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    max_active_bullets: int = Field(default=48, ge=1)
    max_context_chars: int = Field(default=4000, ge=200)
    max_context_bullets: int = Field(default=12, ge=1)
    dedup_similarity: float = Field(default=0.82, ge=0.5, le=1.0)
    prune_min_utility: float = Field(default=0.25, ge=0.0, le=1.0)
    min_feedback_to_prune: int = Field(default=2, ge=1)
    reflector: Literal["deterministic", "llm"] = "deterministic"


class MemorySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ace: AceMemorySpec = Field(default_factory=AceMemorySpec)


class HyperbandSpec(BaseModel):
    """Configuration for Successive Halving and Hyperband (Li & Jamieson, arXiv:1603.06560)."""

    model_config = ConfigDict(extra="forbid")

    eta: int = Field(default=2, ge=2, le=8)
    min_fraction: float = Field(default=0.25, gt=0.0, le=1.0)
    max_candidates: int = Field(default=4, ge=2, le=16)
    concurrency: int = Field(default=1, ge=1, le=8)
    seed: int = 42
    perspectives: list[str] = Field(
        default_factory=lambda: [
            "edge_cases_and_parsing",
            "algorithmic_accuracy",
            "error_recovery_and_guardrails",
            "simplification_and_generalization",
        ]
    )


class MapElitesSpec(BaseModel):
    """Configuration for MAP-Elites + Multi-Island Evolution (Mouret & Clune 2015; FunSearch/AlphaEvolve)."""

    model_config = ConfigDict(extra="forbid")

    num_islands: int = Field(default=3, ge=1, le=12)
    feature_bins: int = Field(default=5, ge=2, le=20)
    inspirations: int = Field(default=2, ge=0, le=6)
    migration_every: int = Field(default=4, ge=1)
    exploration_prob: float = Field(default=0.25, ge=0.0, le=1.0)
    seed: int = 42


class EvolveConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    adapter: str
    algo: str = "hill_climb"
    improver: ImproverSpec = Field(default_factory=ImproverSpec)
    budget: BudgetSpec = Field(default_factory=BudgetSpec)
    harness2: Harness2Spec = Field(default_factory=Harness2Spec)
    gepa: GepaSpec = Field(default_factory=GepaSpec)
    memory: MemorySpec = Field(default_factory=MemorySpec)
    hyperband: HyperbandSpec = Field(default_factory=HyperbandSpec)
    map_elites: MapElitesSpec = Field(default_factory=MapElitesSpec)
    gate: GateSpec = Field(default_factory=GateSpec)
    sealed: SealedSpec = Field(default_factory=SealedSpec)
    security: SecurityPolicySpec = Field(default_factory=SecurityPolicySpec)

    @model_validator(mode="after")
    def _validate_algo_budget(self) -> EvolveConfig:
        if self.algo == "hill_climb" and self.budget.candidates_per_round != 1:
            raise ValueError("hill_climb enforces budget.candidates_per_round == 1; use algo: harness2 for multi-candidate rounds")
        return self

    def effective_min_delta(self, *, sigma: float) -> float:
        if self.gate.min_delta is not None:
            return self.gate.min_delta
        return 3.0 * sigma


def load_evolve(path: Path) -> EvolveConfig:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"evolve config must be a YAML mapping: {path}")
    return EvolveConfig.model_validate(raw)
