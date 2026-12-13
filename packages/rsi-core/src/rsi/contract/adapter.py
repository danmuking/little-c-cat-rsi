from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


class ArtifactSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root: str
    entry: str
    build_command: list[str] | None = None
    smoke_command: list[str] | None = None
    build_image: str | None = None


class EvaluateSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    runner: Literal["docker", "external_harness"] = "docker"
    image: str
    command: list[str]
    network: Literal["none"] = "none"
    timeout: int = Field(default=600, gt=0)
    cpus: float = Field(default=2.0, gt=0)
    memory: str = "2g"
    pids_limit: int = Field(default=256, gt=0)

    @field_validator("image")
    @classmethod
    def _require_explicit_non_latest_tag(cls, v: str) -> str:
        if ":" not in v:
            raise ValueError("evaluate.image must include an explicit tag (e.g. :2026.12.13)")
        name, tag = v.rsplit(":", 1)
        if not name.strip() or not tag.strip():
            raise ValueError("evaluate.image must have non-empty image name and tag")
        if tag.strip().lower() == "latest":
            raise ValueError("evaluate.image tag must not be 'latest'")
        return v

    @field_validator("command")
    @classmethod
    def _non_empty_command(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("evaluate.command must not be empty")
        return v


class SplitsSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dev: str
    holdout: str
    sealed: str | None = None


class ScoreSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    primary: str
    fields: list[str]
    bounds: dict[str, tuple[float, float]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_primary_and_bounds(self) -> ScoreSpec:
        if not self.fields:
            raise ValueError("score.fields must not be empty")
        if self.primary not in self.fields:
            raise ValueError(f"score.primary '{self.primary}' must be listed in score.fields")
        for field_name, (lo, hi) in self.bounds.items():
            if lo >= hi:
                raise ValueError(f"invalid bounds for '{field_name}': ({lo}, {hi})")
        return self

    def bounds_for(self, field_name: str) -> tuple[float, float]:
        return self.bounds.get(field_name, (0.0, 1.0))


class NoiseSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repeats: int = Field(default=1, ge=1)
    sigma: float = Field(default=0.0, ge=0.0)


class AdapterConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    artifact: ArtifactSpec
    mutable: list[str]
    evaluate: EvaluateSpec
    splits: SplitsSpec
    manifest: str | None = None
    score: ScoreSpec
    failure_codes: list[str] | None = None
    noise: NoiseSpec = Field(default_factory=NoiseSpec)
    extra: dict[str, Any] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        if not _NAME_RE.match(v):
            raise ValueError(f"adapter name must match [a-z0-9_-]+: {v}")
        return v

    @field_validator("mutable")
    @classmethod
    def _non_empty_mutable(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("mutable must contain at least one glob pattern")
        return v


def load_adapter(path: Path) -> AdapterConfig:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"adapter config must be a YAML mapping: {path}")
    return AdapterConfig.model_validate(raw)
