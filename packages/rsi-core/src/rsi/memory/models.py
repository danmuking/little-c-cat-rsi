"""Structured ACE playbook items and incremental delta operations."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

SECTIONS: frozenset[str] = frozenset({"strategy", "failure_mode", "overfit_warning", "domain_insight"})
STATUSES: frozenset[str] = frozenset({"active", "archived", "pruned"})
POLARITIES: frozenset[str] = frozenset({"success", "failure"})
DeltaKind = Literal["add", "increment", "update", "archive"]


@dataclass(frozen=True)
class Provenance:
    round_id: str
    gate_stage: str
    decision: str
    files: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    candidate_label: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "round_id": self.round_id,
            "gate_stage": self.gate_stage,
            "decision": self.decision,
            "files": list(self.files),
            "evidence_refs": list(self.evidence_refs),
            "candidate_label": self.candidate_label,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, object] | None) -> Provenance:
        data = raw or {}
        return cls(
            round_id=str(data.get("round_id", "")),
            gate_stage=str(data.get("gate_stage", "")),
            decision=str(data.get("decision", "")),
            files=tuple(str(item) for item in data.get("files", []) or []),
            evidence_refs=tuple(str(item) for item in data.get("evidence_refs", []) or []),
            candidate_label=str(data.get("candidate_label", "")),
        )


@dataclass
class Bullet:
    id: str
    section: str
    content: str
    helpful: int = 0
    harmful: int = 0
    status: str = "active"
    polarity: str = "success"
    provenance: Provenance = field(default_factory=lambda: Provenance("", "", ""))
    updated_round: str = ""

    def utility(self) -> float:
        """Laplace-smoothed helpful rate. Fresh bullets sit at 0.5; harmful-heavy bullets fall below it."""
        return (self.helpful + 1.0) / (self.helpful + self.harmful + 2.0)

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "section": self.section,
            "content": self.content,
            "helpful": self.helpful,
            "harmful": self.harmful,
            "status": self.status,
            "polarity": self.polarity,
            "provenance": self.provenance.to_dict(),
            "updated_round": self.updated_round,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> Bullet:
        return cls(
            id=str(raw["id"]),
            section=str(raw["section"]),
            content=str(raw["content"]),
            helpful=int(raw.get("helpful", 0) or 0),
            harmful=int(raw.get("harmful", 0) or 0),
            status=str(raw.get("status", "active")),
            polarity=str(raw.get("polarity", "success")),
            provenance=Provenance.from_dict(raw.get("provenance") if isinstance(raw.get("provenance"), dict) else None),
            updated_round=str(raw.get("updated_round", "")),
        )


@dataclass
class Playbook:
    bullets: list[Bullet] = field(default_factory=list)
    next_id: int = 1
    applied_op_ids: set[str] = field(default_factory=set)

    def to_dict(self) -> dict[str, object]:
        return {
            "version": 1,
            "next_id": self.next_id,
            "applied_op_ids": sorted(self.applied_op_ids),
            "bullets": [bullet.to_dict() for bullet in self.bullets],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> Playbook:
        version = int(raw.get("version", 1) or 1)
        if version != 1:
            raise ValueError(f"unsupported ACE playbook version: {version}")
        bullets_raw = raw.get("bullets") or []
        if not isinstance(bullets_raw, list):
            raise ValueError("playbook bullets must be a list")
        applied = raw.get("applied_op_ids") or []
        return cls(
            bullets=[Bullet.from_dict(item) for item in bullets_raw if isinstance(item, dict)],
            next_id=int(raw.get("next_id", 1) or 1),
            applied_op_ids={str(item) for item in applied} if isinstance(applied, list) else set(),
        )


@dataclass(frozen=True)
class DeltaOp:
    op_id: str
    op: DeltaKind
    section: str | None = None
    content: str | None = None
    bullet_id: str | None = None
    helpful_delta: int = 0
    harmful_delta: int = 0
    polarity: str | None = None
    provenance: Provenance | None = None
    archive_as: Literal["archived", "pruned"] = "archived"

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "op_id": self.op_id,
            "op": self.op,
            "section": self.section,
            "content": self.content,
            "bullet_id": self.bullet_id,
            "helpful_delta": self.helpful_delta,
            "harmful_delta": self.harmful_delta,
            "polarity": self.polarity,
            "archive_as": self.archive_as,
        }
        if self.provenance is not None:
            payload["provenance"] = self.provenance.to_dict()
        return payload


@dataclass(frozen=True)
class RoundEvidence:
    """One exploration outcome fed to the reflector. Success and failure stay explicit."""

    round_id: str
    decision: str
    reason: str
    gate_stage: str
    summary: str = ""
    delta: float | None = None
    files: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    candidate_label: str = ""
    dev_score: float | None = None
    holdout_score: float | None = None
    algo: str = ""
    section_hint: str = ""
    polarity_hint: str = ""


@dataclass(frozen=True)
class Reflection:
    polarity: Literal["success", "failure"]
    section: str
    content: str
    provenance: Provenance


@dataclass(frozen=True)
class BulletFeedback:
    bullet_id: str
    tag: Literal["helpful", "harmful"]
