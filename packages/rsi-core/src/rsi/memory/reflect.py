"""Reflector: pull concrete lessons out of one round without touching the playbook."""

from __future__ import annotations

from typing import Literal

from rsi.memory.models import SECTIONS, Playbook, Provenance, Reflection, RoundEvidence

_FAILURE_COPY = {
    "overfit": "Holdout rejected a dev-only gain. Do not promote changes that fit the dev split and miss holdout.",
    "reject": "Dev gate rejected the candidate. Do not repeat an edit that fails the dev bar.",
    "build_failed": "Build failed after the edit. Confirm the candidate builds before widening the change.",
    "eval_invalid": "Evaluation failed. Fix the eval or score contract before treating the score as evidence.",
    "cheat_detected": "Security policy rejected the round. Stay inside mutable paths and the network policy.",
    "out_of_scope": "Edit left the mutable paths. Keep the patch inside the adapter mutable globs.",
    "timeout": "Improver timed out. Prefer a smaller, single-focus edit.",
    "no_change": "Improver produced no accepted edit. A round needs a concrete change inside the mutable paths.",
    "discarded": "Probe was not selected. Keep only the change the dev comparison actually supported.",
}


def stage_for_decision(decision: str, reason: str = "") -> str:
    if decision == "eval_invalid" and reason.lower().startswith("holdout"):
        return "holdout"
    return {
        "promote": "holdout",
        "overfit": "holdout",
        "reject": "dev",
        "build_failed": "build",
        "eval_invalid": "evaluate",
        "cheat_detected": "security",
        "out_of_scope": "validate",
        "timeout": "improve",
        "no_change": "improve",
        "discarded": "probe",
    }.get(decision, "round")


def _clip(text: str, limit: int = 360) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1].rstrip() + "…"


def _delta_phrase(delta: float | None) -> str:
    if delta is None:
        return ""
    return f" delta={delta:+.4f}"


def _file_phrase(files: tuple[str, ...]) -> str:
    if not files:
        return ""
    shown = ", ".join(files[:5])
    return f" Files: {shown}."


class DeterministicReflector:
    """Offline reflector. Lessons come from gate evidence, not from an external model."""

    def reflect(self, evidence: RoundEvidence, playbook: Playbook) -> list[Reflection]:
        del playbook
        if evidence.decision in ("", "baseline"):
            return []
        provenance = Provenance(
            round_id=evidence.round_id,
            gate_stage=evidence.gate_stage or stage_for_decision(evidence.decision, evidence.reason),
            decision=evidence.decision,
            files=tuple(evidence.files),
            evidence_refs=tuple(evidence.evidence_refs),
            candidate_label=evidence.candidate_label,
        )
        if evidence.section_hint in SECTIONS:
            polarity: Literal["success", "failure"] = "success" if evidence.polarity_hint == "success" else "failure"
            return [
                Reflection(
                    polarity=polarity,
                    section=evidence.section_hint,
                    content=_clip(_hinted_text(evidence)),
                    provenance=provenance,
                )
            ]
        if evidence.decision == "promote":
            reflections = [
                Reflection(
                    polarity="success",
                    section="strategy",
                    content=_clip(_strategy_text(evidence)),
                    provenance=provenance,
                )
            ]
            if evidence.files:
                reflections.append(
                    Reflection(
                        polarity="success",
                        section="domain_insight",
                        content=_clip(_domain_text(evidence)),
                        provenance=provenance,
                    )
                )
            return reflections
        section = "overfit_warning" if evidence.decision == "overfit" else "failure_mode"
        return [
            Reflection(
                polarity="failure",
                section=section,
                content=_clip(_failure_text(evidence)),
                provenance=provenance,
            )
        ]

    def reflect_split(self, evidence: RoundEvidence, playbook: Playbook) -> tuple[list[Reflection], list[Reflection]]:
        reflections = self.reflect(evidence, playbook)
        return (
            [item for item in reflections if item.polarity == "success"],
            [item for item in reflections if item.polarity == "failure"],
        )


def _label(evidence: RoundEvidence) -> str:
    if evidence.candidate_label:
        return f" ({evidence.candidate_label})"
    return ""


def _strategy_text(evidence: RoundEvidence) -> str:
    detail = evidence.summary or evidence.reason or "the gated change"
    return (
        f"{detail}. Promoted{_label(evidence)} round {evidence.round_id}"
        f"{_delta_phrase(evidence.delta)}.{_file_phrase(evidence.files)}"
    )


def _domain_text(evidence: RoundEvidence) -> str:
    detail = evidence.summary or evidence.reason or "the gated edit"
    touched = ", ".join(evidence.files[:5])
    return f"Touched {touched} in {evidence.round_id}: {detail}."


def _failure_text(evidence: RoundEvidence) -> str:
    detail = evidence.summary or evidence.reason or evidence.decision
    guidance = _FAILURE_COPY.get(evidence.decision, "The exploration failed. Do not repeat it unchanged.")
    scores = ""
    if evidence.decision == "overfit" and evidence.dev_score is not None and evidence.holdout_score is not None:
        scores = f" dev={evidence.dev_score:.4f} holdout={evidence.holdout_score:.4f}."
    return (
        f"{detail}. {guidance}{_label(evidence)} round={evidence.round_id} "
        f"stage={evidence.gate_stage or stage_for_decision(evidence.decision, evidence.reason)} "
        f"reason={evidence.reason}.{_delta_phrase(evidence.delta)}{scores}{_file_phrase(evidence.files)}"
    )


def _hinted_text(evidence: RoundEvidence) -> str:
    detail = evidence.summary or evidence.reason or evidence.decision
    return (
        f"{detail}. round={evidence.round_id} decision={evidence.decision} "
        f"stage={evidence.gate_stage}.{_file_phrase(evidence.files)}"
    )
