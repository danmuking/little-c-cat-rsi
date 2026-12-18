from __future__ import annotations

from rsi.improver.base import ImproveContext
from rsi.improver.cli_base import (
    HeadlessCliImprover,
    build_improve_prompt as _build_prompt,
    extract_cost_usd as _extract_cost_usd,
    extract_summary as _extract_summary,
    extract_tokens as _extract_tokens,
)


class AntigravityImprover(HeadlessCliImprover):
    """Invokes the Antigravity CLI (`agy`) in headless JSON mode inside the candidate worktree."""

    name: str = "antigravity"
    version: str = "cli"
    default_command: str = "agy"
    install_hint: str = "ensure the Antigravity CLI (`agy`) is on PATH"

    def build_command(self, ctx: ImproveContext, prompt: str) -> list[str]:
        cmd = [
            self.command,
            "-p",
            prompt,
            "--output-format",
            "json",
            "--mode",
            "accept-edits",
            "--disable-slash-commands",
            "--print-timeout",
            f"{ctx.timeout_s}s",
        ]
        if self.model:
            cmd.extend(["--model", self.model])
        if self.effort:
            cmd.extend(["--effort", self.effort])
        return self._append_extra_args(cmd)


__all__ = [
    "AntigravityImprover",
    "_build_prompt",
    "_extract_cost_usd",
    "_extract_summary",
    "_extract_tokens",
]
