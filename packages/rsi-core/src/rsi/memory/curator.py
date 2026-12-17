"""Curator: turn reflections and bullet feedback into incremental delta ops."""

from __future__ import annotations

import hashlib

from rsi.memory.merge import more_specific, similarity
from rsi.memory.models import SECTIONS, BulletFeedback, DeltaOp, Playbook, Reflection


def _digest(text: str) -> str:
    norm = " ".join(text.casefold().split())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:12]


def _find_similar(playbook: Playbook, reflection: Reflection, threshold: float) -> str | None:
    best_id: str | None = None
    best_score = threshold
    for bullet in playbook.bullets:
        if bullet.status != "active" or bullet.section != reflection.section:
            continue
        score = similarity(bullet.content, reflection.content)
        if score >= best_score:
            best_id = bullet.id
            best_score = score
    return best_id


class Curator:
    def __init__(
        self,
        *,
        dedup_similarity: float,
        max_active_bullets: int,
        prune_min_utility: float,
        min_feedback_to_prune: int,
    ) -> None:
        self.dedup_similarity = dedup_similarity
        self.max_active_bullets = max_active_bullets
        self.prune_min_utility = prune_min_utility
        self.min_feedback_to_prune = min_feedback_to_prune

    def curate(
        self,
        reflections: list[Reflection],
        feedback: list[BulletFeedback],
        playbook: Playbook,
        *,
        round_id: str,
        candidate_label: str,
        decision: str,
    ) -> list[DeltaOp]:
        ops: list[DeltaOp] = []
        for item in feedback:
            if item.tag not in ("helpful", "harmful") or not item.bullet_id:
                continue
            ops.append(
                DeltaOp(
                    op_id=f"fb:{round_id}:{candidate_label}:{item.bullet_id}:{item.tag}",
                    op="increment",
                    bullet_id=item.bullet_id,
                    helpful_delta=1 if item.tag == "helpful" else 0,
                    harmful_delta=1 if item.tag == "harmful" else 0,
                )
            )
        for reflection in reflections:
            if reflection.section not in SECTIONS or not reflection.content.strip():
                continue
            match_id = _find_similar(playbook, reflection, self.dedup_similarity)
            if match_id is None:
                ops.append(
                    DeltaOp(
                        op_id=f"add:{round_id}:{candidate_label}:{decision}:{reflection.section}:{_digest(reflection.content)}",
                        op="add",
                        section=reflection.section,
                        content=reflection.content,
                        polarity=reflection.polarity,
                        provenance=reflection.provenance,
                        helpful_delta=1 if reflection.polarity == "success" else 0,
                    )
                )
                continue
            matched = next(bullet for bullet in playbook.bullets if bullet.id == match_id)
            if more_specific(reflection.content, matched.content):
                ops.append(
                    DeltaOp(
                        op_id=f"upd:{round_id}:{candidate_label}:{match_id}:{_digest(reflection.content)}",
                        op="update",
                        bullet_id=match_id,
                        content=reflection.content,
                        provenance=reflection.provenance,
                    )
                )
            ops.append(
                DeltaOp(
                    op_id=f"reinforce:{round_id}:{candidate_label}:{decision}:{match_id}",
                    op="increment",
                    bullet_id=match_id,
                    helpful_delta=1,
                    provenance=reflection.provenance,
                )
            )
        return ops

    def prune_ops(self, playbook: Playbook) -> list[DeltaOp]:
        """Archive or prune by utility. History stays in the store; only status changes."""
        ops: list[DeltaOp] = []
        active = [bullet for bullet in playbook.bullets if bullet.status == "active"]
        doomed: set[str] = set()
        for bullet in active:
            observations = bullet.helpful + bullet.harmful
            if observations >= self.min_feedback_to_prune and bullet.utility() < self.prune_min_utility:
                doomed.add(bullet.id)
                ops.append(
                    DeltaOp(
                        op_id=f"prune:{bullet.id}:{bullet.helpful}:{bullet.harmful}",
                        op="archive",
                        bullet_id=bullet.id,
                        archive_as="pruned",
                    )
                )
        remaining = [bullet for bullet in active if bullet.id not in doomed]
        overflow = len(remaining) - self.max_active_bullets
        if overflow > 0:
            ranked = sorted(remaining, key=lambda bullet: (bullet.utility(), bullet.id))
            for bullet in ranked[:overflow]:
                ops.append(
                    DeltaOp(
                        op_id=f"budget:{bullet.id}:{bullet.helpful}:{bullet.harmful}:{self.max_active_bullets}",
                        op="archive",
                        bullet_id=bullet.id,
                        archive_as="archived",
                    )
                )
        return ops
