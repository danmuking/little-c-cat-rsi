from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from typing import Any

from rsi.improver.base import ImproveContext, ImproveResult
from rsi.ledger.trace import collect_secret_values, redact_obj, redact_text
from rsi.memory.context import append_playbook


def build_improve_prompt(ctx: ImproveContext) -> str:
    """Build the canonical headless improvement prompt shared across CLI coding agents."""
    if ctx.prompt_override:
        return ctx.prompt_override
    mutable_list = ", ".join(ctx.mutable_paths)
    lines = [
        f"You are improving an RSI artifact in round {ctx.round_id}.",
        f"You may ONLY edit files matching these mutable paths: {mutable_list}.",
        f"Read the failure evidence bundle at: {ctx.evidence_path}",
    ]
    if ctx.experience_path is not None and ctx.experience_path.exists():
        lines.append(f"Read accumulated lessons (read-only) at: {ctx.experience_path}")
    if ctx.playbook_text:
        append_playbook(lines, ctx.playbook_text)
    elif ctx.playbook_path is not None and ctx.playbook_path.exists():
        lines.append(f"Read the ACE playbook (read-only) at: {ctx.playbook_path}")
    if ctx.dev_data_path is not None:
        lines.append(f"You may inspect dev split examples (read-only) at: {ctx.dev_data_path}")
    lines.append(
        "Make one focused, generalizable improvement to address the top failure modes. "
        "Do not touch files outside the mutable paths."
    )
    return "\n".join(lines)


def parse_cli_output(
    stdout: str,
    secrets: list[str],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Parse either a single JSON object or a JSONL event stream from headless CLI stdout."""
    stripped = stdout.strip()
    if not stripped:
        return None, []
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return redact_obj(parsed, secrets), []
        if isinstance(parsed, list):
            events = [redact_obj(item, secrets) for item in parsed if isinstance(item, dict)]
            return ({"events": events} if events else None), events
    except json.JSONDecodeError:
        pass

    events: list[dict[str, Any]] = []
    for line in stripped.splitlines():
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            events.append(redact_obj(obj, secrets))
    if events:
        return {"events": events}, events
    return {"raw_stdout": redact_text(stripped[:4000], secrets)}, []


def _tokens_from_usage(usage: dict[str, Any]) -> int | None:
    for key in ("total_tokens", "totalTokens", "total"):
        val = usage.get(key)
        if isinstance(val, int):
            return int(val)
    inp = usage.get("input_tokens", usage.get("inputTokens", usage.get("prompt")))
    out = usage.get("output_tokens", usage.get("outputTokens", usage.get("candidates")))
    if isinstance(inp, int) and isinstance(out, int):
        total = inp + out
        for extra_k in ("cache_read_input_tokens", "cache_creation_input_tokens"):
            ev = usage.get(extra_k)
            if isinstance(ev, int):
                total += ev
        return total
    return None


def extract_tokens(data: dict[str, Any] | None, events: list[dict[str, Any]] | None = None) -> int | None:
    """Extract total token usage across Antigravity, Claude Code, Codex, Cursor, Gemini CLI & OpenCode."""
    if isinstance(data, dict):
        usage = data.get("usage")
        if isinstance(usage, dict):
            tok = _tokens_from_usage(usage)
            if tok is not None:
                return tok
        if isinstance(data.get("tokens"), int):
            return int(data["tokens"])
        # Gemini CLI: stats.models.<model>.tokens.{total, prompt, candidates}
        stats = data.get("stats")
        if isinstance(stats, dict) and isinstance(stats.get("models"), dict):
            total = 0
            found = False
            for m_info in stats["models"].values():
                if isinstance(m_info, dict) and isinstance(m_info.get("tokens"), dict):
                    t = _tokens_from_usage(m_info["tokens"])
                    if t is not None:
                        total += t
                        found = True
            if found:
                return total

    if events:
        total = 0
        found = False
        for ev in events:
            usage = ev.get("usage")
            if isinstance(usage, dict):
                t = _tokens_from_usage(usage)
                if t is not None:
                    total += t
                    found = True
        if found:
            return total
    return None


def extract_cost_usd(data: dict[str, Any] | None, events: list[dict[str, Any]] | None = None) -> float | None:
    """Extract USD cost across JSON and JSONL CLI outputs."""
    if isinstance(data, dict):
        for key in ("total_cost_usd", "cost_usd", "usd"):
            val = data.get(key)
            if isinstance(val, (int, float)):
                return float(val)
        cost = data.get("cost")
        if isinstance(cost, dict) and isinstance(cost.get("usd"), (int, float)):
            return float(cost["usd"])
    if events:
        total = 0.0
        found = False
        for ev in events:
            for key in ("total_cost_usd", "cost_usd", "usd"):
                val = ev.get(key)
                if isinstance(val, (int, float)):
                    total += float(val)
                    found = True
                    break
        if found:
            return total
    return None


def extract_summary(
    data: dict[str, Any] | None,
    events: list[dict[str, Any]] | None = None,
    *,
    default: str = "completed",
) -> str:
    """Extract human-readable agent summary from JSON or JSONL events."""
    if isinstance(data, dict):
        for key in ("result", "response", "text", "summary", "message"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()[:400]
        raw_stdout = data.get("raw_stdout")
        if isinstance(raw_stdout, str) and raw_stdout.strip():
            last_line = [ln.strip() for ln in raw_stdout.splitlines() if ln.strip()][-1]
            return last_line[:400]

    if events:
        last_text = ""
        for ev in events:
            # Codex CLI JSONL: {"type": "item.completed", "item": {"type": "agent_message", "text": "..."}}
            item = ev.get("item")
            if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip():
                last_text = item["text"].strip()
            # OpenCode / Claude stream-json / generic JSONL
            for key in ("result", "text", "response", "content", "summary"):
                val = ev.get(key)
                if isinstance(val, str) and val.strip():
                    last_text = val.strip()
            part = ev.get("part")
            if isinstance(part, dict) and isinstance(part.get("text"), str) and part["text"].strip():
                last_text = part["text"].strip()
        if last_text:
            return last_text[:400]
    return default


class HeadlessCliImprover:
    """Base class for headless CLI coding agents running inside an isolated candidate worktree."""

    name: str = "cli"
    version: str = "cli"
    default_command: str = ""
    install_hint: str = ""

    def __init__(
        self,
        *,
        command: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        self.command = command or self.default_command
        self.model = model
        self.effort = effort
        self.extra: dict[str, Any] = dict(extra or {})

    def build_command(self, ctx: ImproveContext, prompt: str) -> list[str]:
        raise NotImplementedError

    def stdin_input(self, ctx: ImproveContext, prompt: str) -> str | None:
        return None

    def build_env(self, ctx: ImproveContext) -> dict[str, str]:
        env = os.environ.copy()
        extra_env = self.extra.get("env")
        if isinstance(extra_env, dict):
            for k, v in extra_env.items():
                env[str(k)] = str(v)
        return env

    def _append_extra_args(self, cmd: list[str]) -> list[str]:
        extra_args = self.extra.get("args")
        if isinstance(extra_args, list):
            cmd.extend(str(a) for a in extra_args)
        return cmd

    def improve(self, ctx: ImproveContext) -> ImproveResult:
        t0 = time.monotonic()
        prompt = build_improve_prompt(ctx)
        cmd = self.build_command(ctx, prompt)
        stdin_payload = self.stdin_input(ctx, prompt)
        env = self.build_env(ctx)

        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(ctx.worktree),
                stdin=subprocess.PIPE if stdin_payload is not None else None,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
                start_new_session=True,
            )
        except FileNotFoundError:
            hint = f" ({self.install_hint})" if self.install_hint else ""
            return ImproveResult(
                status="error",
                agent=self.name,
                version=self.version,
                summary=f"{self.name} CLI not found: {self.command!r}{hint}",
                wall_s=time.monotonic() - t0,
            )

        try:
            stdout, stderr = proc.communicate(input=stdin_payload, timeout=ctx.timeout_s)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
            return ImproveResult(
                status="timeout",
                agent=self.name,
                version=self.version,
                summary=f"{self.name} timed out after {ctx.timeout_s}s",
                wall_s=time.monotonic() - t0,
            )

        wall_s = time.monotonic() - t0
        secrets = collect_secret_values()
        safe_stderr = redact_text(stderr.strip(), secrets)
        raw_output, events = parse_cli_output(stdout, secrets)

        is_json_error = bool(isinstance(raw_output, dict) and raw_output.get("is_error") is True)
        if proc.returncode != 0 or is_json_error:
            detail = safe_stderr[:300] or extract_summary(raw_output, events, default="unknown error")
            return ImproveResult(
                status="error",
                agent=self.name,
                version=self.version,
                summary=f"{self.name} exited with {proc.returncode}: {detail}",
                wall_s=wall_s,
                tokens=extract_tokens(raw_output, events),
                usd=extract_cost_usd(raw_output, events),
                raw_output=raw_output,
            )

        return ImproveResult(
            status="ok",
            agent=self.name,
            version=self.version,
            summary=redact_text(
                extract_summary(raw_output, events, default=f"{self.name} completed"),
                secrets,
            ),
            wall_s=wall_s,
            tokens=extract_tokens(raw_output, events),
            usd=extract_cost_usd(raw_output, events),
            raw_output=raw_output,
        )
