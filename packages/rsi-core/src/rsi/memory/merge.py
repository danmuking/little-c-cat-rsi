"""Deterministic incremental playbook merge.

Operations never replace the playbook. Re-applying an op_id is a no-op, which
keeps curation idempotent and prevents context collapse from a full rewrite.
"""

from __future__ import annotations

import copy
import re
from difflib import SequenceMatcher

from rsi.memory.models import SECTIONS, Bullet, DeltaOp, Playbook

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def similarity(left: str, right: str) -> float:
    """Lexical similarity: max of token Jaccard and sequence ratio."""
    a = " ".join(left.casefold().split())
    b = " ".join(right.casefold().split())
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ta = set(_TOKEN_RE.findall(a))
    tb = set(_TOKEN_RE.findall(b))
    jaccard = (len(ta & tb) / len(ta | tb)) if ta and tb else 0.0
    sequence = SequenceMatcher(None, a, b).ratio()
    return max(jaccard, sequence)


def more_specific(new: str, old: str) -> bool:
    new_n = " ".join(new.split())
    old_n = " ".join(old.split())
    if new_n.casefold() == old_n.casefold():
        return False
    return len(new_n) >= len(old_n) + 20


def _by_id(bullets: list[Bullet], bullet_id: str | None) -> Bullet | None:
    if not bullet_id:
        return None
    for bullet in bullets:
        if bullet.id == bullet_id:
            return bullet
    return None


def _best_match(bullets: list[Bullet], op: DeltaOp, threshold: float) -> Bullet | None:
    if not op.content or op.section not in SECTIONS:
        return None
    best: Bullet | None = None
    best_score = threshold
    for bullet in bullets:
        if bullet.status != "active" or bullet.section != op.section:
            continue
        score = similarity(bullet.content, op.content)
        if score >= best_score:
            best = bullet
            best_score = score
    return best


def _reinforce(bullet: Bullet, op: DeltaOp) -> None:
    bullet.helpful += 1
    if op.content and more_specific(op.content, bullet.content):
        bullet.content = op.content.strip()
        if op.provenance is not None and op.provenance.round_id:
            bullet.updated_round = op.provenance.round_id


def merge_deltas(
    playbook: Playbook,
    ops: list[DeltaOp],
    *,
    dedup_similarity: float,
) -> tuple[Playbook, list[DeltaOp]]:
    """Apply delta ops onto a copy of ``playbook``. Existing bullet text is kept unless an update/refine says so."""
    bullets = [copy.copy(bullet) for bullet in playbook.bullets]
    applied_ids = set(playbook.applied_op_ids)
    next_id = playbook.next_id
    applied: list[DeltaOp] = []

    for op in ops:
        if not op.op_id or op.op_id in applied_ids:
            continue
        if op.op == "add":
            match = _best_match(bullets, op, dedup_similarity)
            if match is not None:
                _reinforce(match, op)
            else:
                section = op.section if op.section in SECTIONS else None
                content = (op.content or "").strip()
                if section is None or not content:
                    applied_ids.add(op.op_id)
                    applied.append(op)
                    continue
                polarity = op.polarity if op.polarity in ("success", "failure") else "failure"
                provenance = op.provenance
                bullet_id = f"b-{next_id:04d}"
                next_id += 1
                bullets.append(
                    Bullet(
                        id=bullet_id,
                        section=section,
                        content=content,
                        helpful=max(0, op.helpful_delta),
                        harmful=max(0, op.harmful_delta),
                        status="active",
                        polarity=polarity,
                        provenance=provenance if provenance is not None else Bullet().provenance,
                        updated_round=provenance.round_id if provenance is not None else "",
                    )
                )
        elif op.op == "increment":
            bullet = _by_id(bullets, op.bullet_id)
            if bullet is not None and bullet.status == "active":
                bullet.helpful += max(0, op.helpful_delta)
                bullet.harmful += max(0, op.harmful_delta)
                if op.provenance is not None and op.provenance.round_id:
                    bullet.updated_round = op.provenance.round_id
        elif op.op == "update":
            bullet = _by_id(bullets, op.bullet_id)
            if bullet is not None and op.content and op.content.strip():
                bullet.content = op.content.strip()
                if op.provenance is not None and op.provenance.round_id:
                    bullet.updated_round = op.provenance.round_id
                bullet.helpful += max(0, op.helpful_delta)
                bullet.harmful += max(0, op.harmful_delta)
        elif op.op == "archive":
            bullet = _by_id(bullets, op.bullet_id)
            if bullet is not None and bullet.status == "active":
                bullet.status = "pruned" if op.archive_as == "pruned" else "archived"
        else:
            continue
        applied_ids.add(op.op_id)
        applied.append(op)

    return Playbook(bullets=bullets, next_id=next_id, applied_op_ids=applied_ids), applied
