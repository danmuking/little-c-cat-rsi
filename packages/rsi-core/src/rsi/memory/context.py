"""Render the playbook for humans and for the generator prompt."""

from __future__ import annotations

from rsi.memory.models import Bullet, Playbook

_SECTION_ORDER = ("strategy", "domain_insight", "failure_mode", "overfit_warning")


def append_playbook(lines: list[str], playbook_text: str | None) -> None:
    if not playbook_text:
        return
    lines.append("ACE playbook (active bullets; optional feedback helpful:<id> or harmful:<id>):")
    lines.append(playbook_text)


def render_playbook_markdown(playbook: Playbook) -> str:
    lines = ["# ACE Playbook", "", "## Success lessons", ""]
    _append_group(lines, playbook, "success")
    lines.extend(["## Failure lessons", ""])
    _append_group(lines, playbook, "failure")
    inactive = [bullet for bullet in playbook.bullets if bullet.status != "active"]
    if inactive:
        lines.extend(["## Archived and pruned", ""])
        for bullet in inactive:
            lines.append(_bullet_line(bullet) + f" [{bullet.status}]")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_generator_context(playbook: Playbook, *, max_chars: int, max_bullets: int) -> str:
    """Active bullets only, highest utility first, truncated to the context budget."""
    active = [bullet for bullet in playbook.bullets if bullet.status == "active"]
    active.sort(key=lambda bullet: (bullet.utility(), bullet.id), reverse=True)
    chosen = active[: max(0, max_bullets)]
    if not chosen:
        return ""

    lines: list[str] = ["# ACE playbook", "Feedback tags: helpful:<id> or harmful:<id>."]
    seen_polarity: set[str] = set()
    seen_section: set[tuple[str, str]] = set()
    for bullet in chosen:
        prefix: list[str] = []
        if bullet.polarity not in seen_polarity:
            prefix.append("## Success lessons" if bullet.polarity == "success" else "## Failure lessons")
        if (bullet.polarity, bullet.section) not in seen_section:
            prefix.append(f"### {bullet.section}")
        line = _bullet_line(bullet)
        if not _fits(lines, prefix, line, max_chars):
            room = max_chars - _size(lines + prefix)
            if room < len(f"- [{bullet.id}] ") + 1:
                continue
            line = line[: max(0, room - 2)].rstrip() + "…"
            if not _fits(lines, prefix, line, max_chars):
                continue
        lines.extend(prefix)
        lines.append(line)
        seen_polarity.add(bullet.polarity)
        seen_section.add((bullet.polarity, bullet.section))
    text = "\n".join(lines).rstrip() + "\n"
    if len(text) > max_chars:
        keep = max(0, max_chars - 2)
        text = text[:keep].rstrip() + "…\n"
        text = text[:max_chars]
    return text


def _bullet_line(bullet: Bullet) -> str:
    return f"- [{bullet.id}] helpful={bullet.helpful} harmful={bullet.harmful} :: {bullet.content}"


def _append_group(lines: list[str], playbook: Playbook, polarity: str) -> None:
    wrote = False
    for section in _SECTION_ORDER:
        group = [
            bullet
            for bullet in playbook.bullets
            if bullet.polarity == polarity and bullet.section == section and bullet.status == "active"
        ]
        if not group:
            continue
        wrote = True
        lines.append(f"### {section}")
        lines.append("")
        for bullet in group:
            lines.append(_bullet_line(bullet))
        lines.append("")
    if not wrote:
        lines.append("_none_")
        lines.append("")


def _size(lines: list[str]) -> int:
    if not lines:
        return 0
    return sum(len(line) + 1 for line in lines)


def _fits(lines: list[str], prefix: list[str], line: str, max_chars: int) -> bool:
    return _size(lines + prefix + [line]) <= max_chars
