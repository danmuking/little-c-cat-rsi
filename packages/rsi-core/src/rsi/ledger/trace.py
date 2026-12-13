from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import structlog

_SECRET_ENV_HINTS = ("API_KEY", "SECRET", "TOKEN", "PASSWORD")


def collect_secret_values(extra_secrets: list[str] | None = None) -> list[str]:
    secrets: list[str] = []
    for k, v in os.environ.items():
        if v and len(v) >= 8 and any(h in k.upper() for h in _SECRET_ENV_HINTS):
            secrets.append(v)
    if extra_secrets:
        for s in extra_secrets:
            if s and len(s) >= 8:
                secrets.append(s)
    # Longest first to avoid partial masking
    return sorted(set(secrets), key=len, reverse=True)


def redact_text(text: str, secrets: list[str]) -> str:
    out = text
    for s in secrets:
        if s in out:
            out = out.replace(s, "***REDACTED***")
    return out


def redact_obj(obj: Any, secrets: list[str]) -> Any:
    if not secrets:
        return obj
    if isinstance(obj, str):
        return redact_text(obj, secrets)
    if isinstance(obj, list):
        return [redact_obj(x, secrets) for x in obj]
    if isinstance(obj, dict):
        return {k: redact_obj(v, secrets) for k, v in obj.items()}
    return obj


class RoundTracer:
    """Writes per-round structured JSONL trace events with automatic secret redaction."""

    def __init__(self, trace_path: Path, *, extra_secrets: list[str] | None = None) -> None:
        self.trace_path = trace_path
        self.trace_path.parent.mkdir(parents=True, exist_ok=True)
        self._extra_secrets = list(extra_secrets or [])
        self._logger = structlog.wrap_logger(
            self,
            processors=[structlog.processors.JSONRenderer()],
        )

    def emit(self, stage: str, event: str, **fields: Any) -> None:
        secrets = collect_secret_values(self._extra_secrets)
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "stage": stage,
            "event": event,
            **redact_obj(fields, secrets),
        }
        line = json.dumps(payload, ensure_ascii=False, default=str)
        line = redact_text(line, secrets)
        with self.trace_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()
