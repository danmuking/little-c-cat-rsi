from __future__ import annotations

import json
import os
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from rsi.improver.base import ImproveContext, ImproveResult
from rsi.memory.context import append_playbook
from rsi.ledger.trace import collect_secret_values, redact_obj, redact_text


def load_dotenv_into(env: dict[str, str], search_dirs: list[Path]) -> None:
    """Load key=value pairs from the first existing .env file without overriding existing env vars."""
    for d in search_dirs:
        p = d / ".env"
        if not p.is_file():
            continue
        for raw in p.read_text(encoding="utf-8-sig").splitlines():
            s = raw.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            k = k.strip()
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                v = v[1:-1]
            if k and k not in env:
                env[k] = v
        break


def normalize_openai_base_url(url: str) -> str:
    clean = url.strip().rstrip("/")
    if clean.endswith("/chat/completions"):
        clean = clean[: -len("/chat/completions")].rstrip("/")
    return clean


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


def _parse_pi_jsonl(stdout: str) -> tuple[str, int | None, float | None, list[dict[str, Any]]]:
    events: list[dict[str, Any]] = []
    last_text = ""
    total_tokens = 0
    saw_tokens = False
    total_cost = 0.0
    saw_cost = False

    def _accumulate(ev_list: list[dict[str, Any]]) -> tuple[str, int | None, float | None]:
        l_text = ""
        t_tok = 0
        s_tok = False
        t_cost = 0.0
        s_cost = False
        for ev in ev_list:
            msg = ev.get("message")
            if not (isinstance(msg, dict) and msg.get("role") == "assistant"):
                continue
            content = msg.get("content")
            if isinstance(content, list):
                texts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
                joined = "\n".join(t for t in texts if t).strip()
                if joined:
                    l_text = joined
            elif isinstance(content, str) and content.strip():
                l_text = content.strip()
            usage = msg.get("usage")
            if isinstance(usage, dict):
                inp = usage.get("input", usage.get("input_tokens"))
                out = usage.get("output", usage.get("output_tokens"))
                tot = usage.get("totalTokens", usage.get("total_tokens"))
                if isinstance(tot, int) and not isinstance(tot, bool):
                    t_tok += tot
                    s_tok = True
                elif (
                    isinstance(inp, int)
                    and not isinstance(inp, bool)
                    and isinstance(out, int)
                    and not isinstance(out, bool)
                ):
                    t_tok += inp + out
                    s_tok = True
                cost = usage.get("cost")
                if isinstance(cost, dict) and isinstance(cost.get("total"), (int, float)) and not isinstance(cost.get("total"), bool):
                    t_cost += float(cost["total"])
                    s_cost = True
        return l_text, (t_tok if s_tok else None), (t_cost if s_cost else None)

    for raw in stdout.splitlines():
        s = raw.strip()
        if not s:
            continue
        try:
            ev = json.loads(s)
        except json.JSONDecodeError:
            continue
        if isinstance(ev, dict):
            events.append(ev)

    # Prefer message_end events to avoid double-counting streaming message_update / turn_end
    end_events = [e for e in events if e.get("type") == "message_end"]
    if not end_events:
        end_events = [e for e in events if e.get("type") == "turn_end"]
    if not end_events:
        end_events = events
    last_text, tok_res, cost_res = _accumulate(end_events)

    summary = last_text[:400] if last_text else "piagent completed"
    return summary, tok_res, cost_res, events


class PiAgentImprover:
    """Invokes Pi coding agent (`pi --mode json`) with OpenAI-compatible provider config."""

    name: str = "piagent"
    version: str = "cli"

    def __init__(
        self,
        *,
        command: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        base_url_env: str = "MODEL_BASE_URL",
        api_key_env: str = "MODEL_API_KEY",
        model_env: str = "MODEL_NAME",
        provider: str = "openai-compat",
        dotenv_dirs: list[Path] | None = None,
    ) -> None:
        self.command = command or "pi"
        self.model = model
        self.base_url = base_url
        self.base_url_env = base_url_env
        self.api_key_env = api_key_env
        self.model_env = model_env
        self.provider = provider
        self.dotenv_dirs = list(dotenv_dirs or [Path.cwd()])

    def improve(self, ctx: ImproveContext) -> ImproveResult:
        t0 = time.monotonic()
        env = dict(os.environ)
        load_dotenv_into(env, [*self.dotenv_dirs, ctx.worktree.parent])

        raw_base = self.base_url or env.get(self.base_url_env, "")
        base_url = normalize_openai_base_url(raw_base) if raw_base else ""
        model_id = self.model or env.get(self.model_env, "")
        api_key = env.get(self.api_key_env, "")

        if not model_id:
            return ImproveResult(
                status="error",
                agent=self.name,
                version=self.version,
                summary=f"missing model id (set improver.model or {self.model_env})",
                wall_s=time.monotonic() - t0,
            )

        extra_secrets = [api_key] if api_key else []
        for k, v in env.items():
            if v and len(v) >= 8 and any(h in k.upper() for h in ("API_KEY", "SECRET", "TOKEN", "PASSWORD")):
                extra_secrets.append(v)
        secrets = collect_secret_values(extra_secrets)
        prompt = _build_prompt(ctx)

        with tempfile.TemporaryDirectory(prefix="rsi-pi-cfg-") as cfg_tmp:
            cfg_dir = Path(cfg_tmp)
            os.chmod(cfg_dir, 0o700)

            if base_url:
                models_cfg = {
                    "providers": {
                        self.provider: {
                            "baseUrl": base_url,
                            "api": "openai-completions",
                            # Store env var name reference only — never plaintext key on disk
                            "apiKey": self.api_key_env,
                            "models": [{"id": model_id}],
                        }
                    }
                }
                models_path = cfg_dir / "models.json"
                models_path.write_text(json.dumps(models_cfg, indent=2) + "\n", encoding="utf-8")
                os.chmod(models_path, 0o600)

            env["PI_CODING_AGENT_DIR"] = str(cfg_dir)
            if api_key and "OPENAI_API_KEY" not in env:
                env["OPENAI_API_KEY"] = api_key
            if base_url and "OPENAI_BASE_URL" not in env:
                env["OPENAI_BASE_URL"] = base_url

            model_arg = f"{self.provider}/{model_id}" if base_url else model_id
            cmd = [
                self.command,
                "--mode",
                "json",
                "--no-session",
                "--model",
                model_arg,
                prompt,
            ]

            proc = subprocess.Popen(
                cmd,
                cwd=str(ctx.worktree),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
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
                    summary=f"piagent timed out after {ctx.timeout_s}s",
                    wall_s=time.monotonic() - t0,
                )

        wall_s = time.monotonic() - t0
        safe_stderr = redact_text(stderr.strip(), secrets)
        summary, tokens, usd, events = _parse_pi_jsonl(stdout)
        safe_summary = redact_text(summary, secrets)
        raw_out = redact_obj({"events_count": len(events), "tail": events[-5:]}, secrets)

        if proc.returncode != 0:
            return ImproveResult(
                status="error",
                agent=self.name,
                version=self.version,
                summary=f"piagent exited with {proc.returncode}: {safe_stderr[:300]}",
                wall_s=wall_s,
                tokens=tokens,
                usd=usd,
                raw_output=raw_out,
            )

        return ImproveResult(
            status="ok",
            agent=self.name,
            version=self.version,
            summary=safe_summary,
            wall_s=wall_s,
            tokens=tokens,
            usd=usd,
            raw_output=raw_out,
        )
