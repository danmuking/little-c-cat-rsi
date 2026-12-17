"""ACE memory facade: generator view, reflect, curate, and deterministic merge."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from rsi.contract.evolve import AceMemorySpec
from rsi.memory.curator import Curator
from rsi.memory.merge import merge_deltas
from rsi.memory.models import BulletFeedback, Playbook, Reflection, RoundEvidence
from rsi.memory.reflect import DeterministicReflector
from rsi.memory.store import AceStore
from rsi.memory.context import render_generator_context


class Reflector(Protocol):
    def reflect(self, evidence: RoundEvidence, playbook: Playbook) -> list[Reflection]: ...


@dataclass(frozen=True)
class GeneratorView:
    text: str
    path: Path | None


class AceMemory:
    """Evolving playbook. Disabled mode is a no-op so existing configs stay unchanged."""

    def __init__(self, state_dir: Path, config: AceMemorySpec, reflector: Reflector | None = None) -> None:
        self.state_dir = state_dir
        self.config = config
        self.store = AceStore(state_dir)
        self._reflector = reflector
        self._fallback = DeterministicReflector()
        self.curator = Curator(
            dedup_similarity=config.dedup_similarity,
            max_active_bullets=config.max_active_bullets,
            prune_min_utility=config.prune_min_utility,
            min_feedback_to_prune=config.min_feedback_to_prune,
        )
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    def generator_context(self) -> GeneratorView:
        if not self.enabled:
            return GeneratorView("", None)
        playbook = self.store.load()
        text = render_generator_context(
            playbook,
            max_chars=self.config.max_context_chars,
            max_bullets=self.config.max_context_bullets,
        )
        path = self.store.markdown_path if self.store.markdown_path.is_file() else None
        return GeneratorView(text, path)

    def ingest(self, evidence: RoundEvidence, feedback: list[BulletFeedback] | None = None) -> Playbook:
        if not self.enabled or evidence.decision in ("", "baseline"):
            return Playbook()
        with self._lock:
            playbook = self.store.load()
            reflections = self._safe_reflect(evidence, playbook)
            ops = self.curator.curate(
                reflections,
                list(feedback or []),
                playbook,
                round_id=evidence.round_id,
                candidate_label=evidence.candidate_label,
                decision=evidence.decision,
            )
            simulated, _applied_preview = merge_deltas(playbook, ops, dedup_similarity=self.config.dedup_similarity)
            ops.extend(self.curator.prune_ops(simulated))
            updated, applied = merge_deltas(playbook, ops, dedup_similarity=self.config.dedup_similarity)
            if applied:
                self.store.save(updated)
                self.store.append_deltas(applied)
            return updated

    def _safe_reflect(self, evidence: RoundEvidence, playbook: Playbook) -> list[Reflection]:
        if self.config.reflector == "llm" and self._reflector is None:
            return self._fallback.reflect(evidence, playbook)
        active: Reflector = self._reflector or self._fallback
        try:
            return list(active.reflect(evidence, playbook) or [])
        except Exception:
            return self._fallback.reflect(evidence, playbook)
