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


def _build_prompt(ctx: ImproveContext) -> str:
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


def _extract_tokens(data: dict[str, Any]) -> int | None:
    usage = data.get("usage")
    if isinstance(usage, dict):
        for k in ("total_tokens", "totalTokens"):
            if isinstance(usage.get(k), int):
                return int(usage[k])
        inp = usage.get("input_tokens", usage.get("inputTokens"))
        out = usage.get("output_tokens", usage.get("outputTokens"))
        if isinstance(inp, int) and isinstance(out, int):
            return inp + out
    if isinstance(data.get("tokens"), int):
        return int(data["tokens"])
    return None


def _extract_cost_usd(data: dict[str, Any]) -> float | None:
    for k in ("cost_usd", "total_cost_usd", "usd"):
        val = data.get(k)
        if isinstance(val, (int, float)):
            return float(val)
    cost = data.get("cost")
    if isinstance(cost, dict) and isinstance(cost.get("usd"), (int, float)):
        return float(cost["usd"])
    return None


def _extract_summary(data: dict[str, Any]) -> str:
    for k in ("response", "result", "text", "summary"):
        val = data.get(k)
        if isinstance(val, str) and val.strip():
            return val.strip()[:400]
    return "antigravity completed"


class AntigravityImprover:
    """Invokes the Antigravity CLI (`agy`) in headless JSON mode inside the candidate worktree."""

    name: str = "antigravity"
    version: str = "cli"

    def __init__(
        self,
        *,
        command: str | None = None,
        model: str | None = None,
        effort: str | None = None,
    ) -> None:
        self.command = command or "agy"
        self.model = model
        self.effort = effort

    def improve(self, ctx: ImproveContext) -> ImproveResult:
        t0 = time.monotonic()
        prompt = _build_prompt(ctx)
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

        proc = subprocess.Popen(
            cmd,
            cwd=str(ctx.worktree),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            stdout, stderr = proc.communicate(timeout=ctx.timeout_s)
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
                summary=f"agy timed out after {ctx.timeout_s}s",
                wall_s=time.monotonic() - t0,
            )

        wall_s = time.monotonic() - t0
        secrets = collect_secret_values()
        safe_stderr = redact_text(stderr.strip(), secrets)
        raw_output: dict[str, Any] | None = None
        if stdout.strip():
            try:
                parsed = json.loads(stdout)
                if isinstance(parsed, dict):
                    raw_output = redact_obj(parsed, secrets)
            except json.JSONDecodeError:
                raw_output = {"raw_stdout": redact_text(stdout[:4000], secrets)}

        if proc.returncode != 0:
            return ImproveResult(
                status="error",
                agent=self.name,
                version=self.version,
                summary=f"agy exited with {proc.returncode}: {safe_stderr[:300]}",
                wall_s=wall_s,
                raw_output=raw_output,
            )

        return ImproveResult(
            status="ok",
            agent=self.name,
            version=self.version,
            summary=redact_text(_extract_summary(raw_output) if raw_output else "agy ok", secrets),
            wall_s=wall_s,
            tokens=_extract_tokens(raw_output) if raw_output else None,
            usd=_extract_cost_usd(raw_output) if raw_output else None,
            raw_output=raw_output,
        )
