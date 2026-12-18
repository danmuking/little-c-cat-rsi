from __future__ import annotations

from typing import Any

from rsi.improver.base import ImproveContext
from rsi.improver.cli_base import HeadlessCliImprover


class ClaudeCodeImprover(HeadlessCliImprover):
    """Anthropic Claude Code CLI (`claude -p ... --output-format json`)."""

    name: str = "claude_code"
    version: str = "cli"
    default_command: str = "claude"
    install_hint: str = "install via: npm install -g @anthropic-ai/claude-code"

    def build_command(self, ctx: ImproveContext, prompt: str) -> list[str]:
        cmd = [
            self.command,
            "-p",
            prompt,
            "--output-format",
            "json",
        ]
        if self.extra.get("dangerously_skip_permissions"):
            cmd.append("--dangerously-skip-permissions")
        else:
            perm_mode = str(self.extra.get("permission_mode", "acceptEdits"))
            cmd.extend(["--permission-mode", perm_mode])
        if self.model:
            cmd.extend(["--model", self.model])
        max_turns = self.extra.get("max_turns")
        if max_turns is not None:
            cmd.extend(["--max-turns", str(max_turns)])
        allowed_tools = self.extra.get("allowed_tools")
        if isinstance(allowed_tools, list) and allowed_tools:
            cmd.extend(["--allowedTools", ",".join(str(t) for t in allowed_tools)])
        elif isinstance(allowed_tools, str) and allowed_tools.strip():
            cmd.extend(["--allowedTools", allowed_tools.strip()])
        return self._append_extra_args(cmd)


class CodexImprover(HeadlessCliImprover):
    """OpenAI Codex CLI (`codex exec --json --full-auto -C <worktree> <prompt>`)."""

    name: str = "codex"
    version: str = "cli"
    default_command: str = "codex"
    install_hint: str = "install via: npm install -g @openai/codex"

    def build_command(self, ctx: ImproveContext, prompt: str) -> list[str]:
        cmd = [
            self.command,
            "exec",
            "--json",
            "-C",
            str(ctx.worktree),
        ]
        sandbox = self.extra.get("sandbox")
        if sandbox:
            cmd.extend(["--sandbox", str(sandbox)])
        else:
            cmd.append("--full-auto")
        if self.model:
            cmd.extend(["--model", self.model])
        if self.effort:
            cmd.extend(["-c", f"model_reasoning_effort={self.effort}"])
        self._append_extra_args(cmd)
        cmd.append(prompt)
        return cmd


class CursorImprover(HeadlessCliImprover):
    """Cursor Agent CLI (`cursor-agent -p <prompt> --output-format json --force`)."""

    name: str = "cursor"
    version: str = "cli"
    default_command: str = "cursor-agent"
    install_hint: str = "install via: curl https://cursor.com/install -fsS | bash"

    def build_command(self, ctx: ImproveContext, prompt: str) -> list[str]:
        cmd = [
            self.command,
            "-p",
            prompt,
            "--output-format",
            "json",
        ]
        if self.extra.get("force", True):
            cmd.append("--force")
        if self.model:
            cmd.extend(["--model", self.model])
        return self._append_extra_args(cmd)


class GeminiCliImprover(HeadlessCliImprover):
    """Google Gemini CLI (`gemini -p <prompt> --output-format json --yolo`)."""

    name: str = "gemini_cli"
    version: str = "cli"
    default_command: str = "gemini"
    install_hint: str = "install via: npm install -g @google/gemini-cli"

    def build_command(self, ctx: ImproveContext, prompt: str) -> list[str]:
        cmd = [
            self.command,
            "-p",
            prompt,
            "--output-format",
            "json",
        ]
        approval_mode = self.extra.get("approval_mode")
        if approval_mode:
            cmd.extend(["--approval-mode", str(approval_mode)])
        else:
            cmd.append("--yolo")
        if self.model:
            cmd.extend(["--model", self.model])
        return self._append_extra_args(cmd)


class OpenCodeImprover(HeadlessCliImprover):
    """OpenCode CLI (`opencode run --format json [--model <model>] <prompt>`)."""

    name: str = "opencode"
    version: str = "cli"
    default_command: str = "opencode"
    install_hint: str = "install via: curl -fsSL https://opencode.ai/install | bash"

    def build_command(self, ctx: ImproveContext, prompt: str) -> list[str]:
        cmd = [
            self.command,
            "run",
            "--format",
            "json",
        ]
        if self.model:
            cmd.extend(["--model", self.model])
        self._append_extra_args(cmd)
        cmd.append(prompt)
        return cmd


class AiderImprover(HeadlessCliImprover):
    """Aider CLI (`aider --message <prompt> --yes-always --no-auto-commits --no-git`)."""

    name: str = "aider"
    version: str = "cli"
    default_command: str = "aider"
    install_hint: str = "install via: uv tool install aider-chat"

    def build_command(self, ctx: ImproveContext, prompt: str) -> list[str]:
        cmd = [
            self.command,
            "--message",
            prompt,
            "--yes-always",
            "--no-auto-commits",
            "--no-git",
        ]
        if self.model:
            cmd.extend(["--model", self.model])
        self._append_extra_args(cmd)
        # Attach concrete mutable files that exist inside the worktree
        for pattern in ctx.mutable_paths:
            if any(ch in pattern for ch in "*?["):
                for match in sorted(ctx.worktree.glob(pattern)):
                    if match.is_file():
                        cmd.append(str(match.relative_to(ctx.worktree)))
            else:
                candidate = ctx.worktree / pattern
                if candidate.is_file():
                    cmd.append(pattern)
        return cmd


class CommandImprover(HeadlessCliImprover):
    """Generic template-based CLI improver for any custom or future coding agent."""

    name: str = "command"
    version: str = "custom"
    default_command: str = ""
    install_hint: str = "set improver.command in evolve.yaml"

    def __init__(
        self,
        *,
        command: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        if not command:
            raise ValueError("improver.kind='command' requires improver.command to be set")
        super().__init__(command=command, model=model, effort=effort, extra=extra)

    def build_command(self, ctx: ImproveContext, prompt: str) -> list[str]:
        mapping = {
            "prompt": prompt,
            "worktree": str(ctx.worktree),
            "evidence": str(ctx.evidence_path),
            "mutable": ",".join(ctx.mutable_paths),
            "round_id": ctx.round_id,
            "model": self.model or "",
            "effort": self.effort or "",
            "timeout": str(ctx.timeout_s),
        }
        raw_args = self.extra.get("args")
        if isinstance(raw_args, list):
            rendered = [str(arg).format(**mapping) for arg in raw_args]
        elif self.extra.get("stdin_prompt"):
            rendered = []
        else:
            rendered = [prompt]
        return [self.command, *rendered]

    def stdin_input(self, ctx: ImproveContext, prompt: str) -> str | None:
        if self.extra.get("stdin_prompt"):
            return prompt
        return None
