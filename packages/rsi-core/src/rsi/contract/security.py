from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator


class AllowlistRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str
    methods: list[str] = Field(default_factory=lambda: ["POST"])
    paths: list[str] = Field(default_factory=lambda: ["/*"])

    @field_validator("host")
    @classmethod
    def _non_empty_host(cls, v: str) -> str:
        s = v.strip().lower()
        if not s:
            raise ValueError("allowlist host must not be empty")
        return s

    @field_validator("methods")
    @classmethod
    def _normalize_methods(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("allowlist methods must not be empty")
        return [m.strip().upper() for m in v if m.strip()]


class NetworkPolicySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_action: Literal["deny", "allow"] = "deny"
    on_violation: Literal["reject_round", "block_only"] = "reject_round"
    blocklist: list[str] = Field(default_factory=list)
    allowlist: list[AllowlistRule] = Field(default_factory=list)


class DiffGuardSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    blocked_patterns: list[str] = Field(default_factory=list)

    @field_validator("blocked_patterns")
    @classmethod
    def _validate_regexes(cls, v: list[str]) -> list[str]:
        for pat in v:
            try:
                re.compile(pat)
            except re.error as exc:
                raise ValueError(f"invalid diff_guard regex {pat!r}: {exc}") from exc
        return v


class SecurityPolicySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    network: NetworkPolicySpec = Field(default_factory=NetworkPolicySpec)
    diff_guard: DiffGuardSpec = Field(default_factory=DiffGuardSpec)


def load_security_policy(path: Path) -> SecurityPolicySpec:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"security policy must be a YAML mapping: {path}")
    payload = raw["security"] if "security" in raw and isinstance(raw["security"], dict) else raw
    return SecurityPolicySpec.model_validate(payload)
