"""ACE (Agentic Context Engineering) playbook memory."""

from rsi.contract.evolve import AceMemorySpec
from rsi.memory.context import append_playbook, render_generator_context, render_playbook_markdown
from rsi.memory.feedback import collect_feedback
from rsi.memory.merge import merge_deltas, similarity
from rsi.memory.models import Bullet, BulletFeedback, DeltaOp, Playbook, Provenance, Reflection, RoundEvidence
from rsi.memory.reflect import DeterministicReflector, stage_for_decision
from rsi.memory.service import AceMemory, GeneratorView

__all__ = [
    "AceMemory",
    "AceMemorySpec",
    "Bullet",
    "BulletFeedback",
    "DeltaOp",
    "DeterministicReflector",
    "GeneratorView",
    "Playbook",
    "Provenance",
    "Reflection",
    "RoundEvidence",
    "append_playbook",
    "collect_feedback",
    "merge_deltas",
    "render_generator_context",
    "render_playbook_markdown",
    "similarity",
    "stage_for_decision",
]
