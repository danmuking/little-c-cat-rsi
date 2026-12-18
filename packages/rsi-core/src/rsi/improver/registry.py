from __future__ import annotations

from rsi.contract import EvolveConfig
from rsi.improver.agents import (
    AiderImprover,
    ClaudeCodeImprover,
    CodexImprover,
    CommandImprover,
    CursorImprover,
    GeminiCliImprover,
    OpenCodeImprover,
)
from rsi.improver.antigravity import AntigravityImprover
from rsi.improver.base import Improver
from rsi.improver.cli_base import HeadlessCliImprover
from rsi.improver.mock import MockImprover
from rsi.improver.piagent import PiAgentImprover

_CLI_IMPROVERS: dict[str, type[HeadlessCliImprover]] = {
    "antigravity": AntigravityImprover,
    "claude_code": ClaudeCodeImprover,
    "claude": ClaudeCodeImprover,
    "codex": CodexImprover,
    "cursor": CursorImprover,
    "gemini_cli": GeminiCliImprover,
    "gemini": GeminiCliImprover,
    "opencode": OpenCodeImprover,
    "aider": AiderImprover,
    "command": CommandImprover,
}

SUPPORTED_IMPROVERS: list[dict[str, str]] = [
    {"kind": "antigravity", "label": "Antigravity CLI (agy)", "default_command": "agy"},
    {"kind": "claude_code", "label": "Claude Code (claude)", "default_command": "claude"},
    {"kind": "codex", "label": "OpenAI Codex CLI (codex)", "default_command": "codex"},
    {"kind": "cursor", "label": "Cursor Agent CLI (cursor-agent)", "default_command": "cursor-agent"},
    {"kind": "gemini_cli", "label": "Google Gemini CLI (gemini)", "default_command": "gemini"},
    {"kind": "opencode", "label": "OpenCode CLI (opencode)", "default_command": "opencode"},
    {"kind": "aider", "label": "Aider CLI (aider)", "default_command": "aider"},
    {"kind": "piagent", "label": "Pi Agent (OpenAI-compat)", "default_command": "pi"},
    {"kind": "command", "label": "Custom CLI Command", "default_command": ""},
    {"kind": "mock", "label": "Mock Improver (testing)", "default_command": ""},
]


def load_improver(evolve: EvolveConfig) -> Improver:
    spec = evolve.improver
    if spec.kind == "mock":
        script = spec.extra.get("script")
        return MockImprover(script=script if isinstance(script, list) else None)
    if spec.kind == "piagent":
        return PiAgentImprover(
            command=spec.command,
            model=spec.model,
            base_url=spec.base_url,
            base_url_env=spec.base_url_env,
            api_key_env=spec.api_key_env,
            model_env=spec.model_env,
            provider=spec.provider,
        )
    cls = _CLI_IMPROVERS.get(spec.kind)
    if cls is not None:
        return cls(
            command=spec.command,
            model=spec.model,
            effort=spec.effort,
            extra=spec.extra,
        )
    raise ValueError(f"unsupported improver kind: {spec.kind}")
