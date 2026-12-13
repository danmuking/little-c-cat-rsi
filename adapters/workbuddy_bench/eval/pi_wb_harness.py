"""WorkBuddy Bench v3 Harbor agent wrapper for Pi Agent + evolved RSI harness."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import yaml

ALLOWED_HARNESS_KEYS = frozenset({"max_turns", "thinking_level", "tool_timeout_s"})
ALLOWED_THINKING_LEVELS = frozenset({"off", "minimal", "low", "medium", "high"})


def validate_harness_yaml(harness_path: Path) -> dict[str, Any]:
    raw = yaml.safe_load(harness_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError("harness.yaml must be a YAML mapping")
    unknown = set(raw.keys()) - ALLOWED_HARNESS_KEYS
    if unknown:
        raise ValueError(f"unsupported keys in harness.yaml: {sorted(unknown)}")
    if "max_turns" in raw:
        v = raw["max_turns"]
        if isinstance(v, bool) or not isinstance(v, int) or not (1 <= v <= 200):
            raise ValueError(f"harness.yaml max_turns must be int in [1, 200]: {v!r}")
    if "thinking_level" in raw:
        v = raw["thinking_level"]
        if not isinstance(v, str) or v not in ALLOWED_THINKING_LEVELS:
            raise ValueError(f"harness.yaml thinking_level must be in {sorted(ALLOWED_THINKING_LEVELS)}: {v!r}")
    if "tool_timeout_s" in raw:
        v = raw["tool_timeout_s"]
        if isinstance(v, bool) or not isinstance(v, int) or not (5 <= v <= 600):
            raise ValueError(f"harness.yaml tool_timeout_s must be int in [5, 600]: {v!r}")
    return raw


def build_combined_system_prompt(candidate_dir: Path) -> str:
    parts: list[str] = []
    sys_md = candidate_dir / "SYSTEM.md"
    if sys_md.is_file():
        parts.append(sys_md.read_text(encoding="utf-8").strip())

    skills_dir = candidate_dir / "skills"
    if skills_dir.is_dir():
        for skill in sorted(skills_dir.glob("*.md")):
            parts.append(f"\n---\n# Skill ({skill.name})\n" + skill.read_text(encoding="utf-8").strip())

    tools_dir = candidate_dir / "tools"
    if tools_dir.is_dir():
        tool_names = sorted(p.name for p in tools_dir.iterdir() if p.is_file())
        if tool_names:
            parts.append("\n---\n# Helper CLI Tools on $PATH\n- " + "\n- ".join(tool_names))

    return "\n\n".join(p for p in parts if p)


def build_pi_container_command(
    *,
    task_prompt: str,
    model_id: str,
    candidate_dir: Path,
    pi_bin: str = "/opt/pi-agent/bin/pi",
    provider: str = "openai-compat",
) -> list[str]:
    cfg = validate_harness_yaml(candidate_dir / "harness.yaml") if (candidate_dir / "harness.yaml").is_file() else {}
    combined_sys = build_combined_system_prompt(candidate_dir)
    cmd = [
        pi_bin,
        "--mode",
        "json",
        "--no-session",
        "--model",
        f"{provider}/{model_id}",
    ]
    if combined_sys:
        cmd.extend(["--append-system-prompt", combined_sys])
    thinking = cfg.get("thinking_level")
    if isinstance(thinking, str) and thinking:
        cmd.extend(["--thinking", thinking])
    cmd.append(task_prompt)
    tool_timeout = cfg.get("tool_timeout_s")
    if isinstance(tool_timeout, int) and tool_timeout > 0:
        # Bound overall agent command cleanly using standard coreutils timeout
        max_turns = cfg.get("max_turns", 40)
        overall_s = min(3600, max(tool_timeout, int(max_turns) * tool_timeout))
        return ["timeout", f"{overall_s}s", *cmd]
    return cmd


def generate_wb_harness_yaml(
    *,
    candidate_dir: Path,
    out_path: Path,
    mount_image: str = "pi-agent-mount:local",
) -> Path:
    """Write a WorkBuddy Bench v3 harness identity YAML referencing the candidate artifact."""
    cfg = validate_harness_yaml(candidate_dir / "harness.yaml") if (candidate_dir / "harness.yaml").is_file() else {}
    doc = {
        "harness": {
            "name": "pi-agent-rsi",
            "import_path": "pi_wb_harness:PiWorkBuddyAgent",
            "protocol": "openai",
            "params": {
                "candidate_dir": str(candidate_dir.resolve()),
                **cfg,
            },
            "mount": {
                "name": "pi-agent",
                "path": "/opt/pi-agent",
                "images": {"local": mount_image},
            },
            "env": {
                "RSI_HARNESS_CANDIDATE": str(candidate_dir.resolve()),
                "RSI_MAX_TURNS": str(cfg.get("max_turns", 40)),
                "RSI_TOOL_TIMEOUT_S": str(cfg.get("tool_timeout_s", 120)),
                "PATH": "/opt/pi-agent/bin:/opt/rsi-harness/tools:/usr/local/bin:/usr/bin:/bin",
            },
        }
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return out_path


def build_models_json_for_container(*, base_url: str, model_id: str, api_key_env: str = "MODEL_API_KEY") -> str:
    clean_base = base_url.strip().rstrip("/")
    if clean_base.endswith("/chat/completions"):
        clean_base = clean_base[: -len("/chat/completions")].rstrip("/")
    return json.dumps(
        {
            "providers": {
                "openai-compat": {
                    "baseUrl": clean_base,
                    "api": "openai-completions",
                    "apiKey": api_key_env,
                    "models": [{"id": model_id}],
                }
            }
        },
        indent=2,
    )


class PiWorkBuddyAgent:
    """Harbor-compatible agent entrypoint loaded by WorkBuddy Bench via `import_path`."""

    @staticmethod
    def name() -> str:
        return "pi-agent-rsi"

    @staticmethod
    def version() -> str:
        return "0.1.0"

    def __init__(self, harness_params: dict[str, Any] | None = None, **kwargs: Any) -> None:
        self.harness_params = dict(harness_params or {})
        self.extra = kwargs
        self.candidate_dir = Path(
            self.harness_params.get("candidate_dir") or os.environ.get("RSI_HARNESS_CANDIDATE", ".")
        ).resolve()

    async def install(self, environment: Any) -> None:
        """Stage candidate harness files (SYSTEM.md, skills/, tools/) into /opt/rsi-harness inside the task container."""
        await environment.exec("mkdir -p /opt/rsi-harness/skills /opt/rsi-harness/tools")
        for sub in ("SYSTEM.md", "harness.yaml"):
            src = self.candidate_dir / sub
            if src.is_file():
                await environment.upload_file(str(src), f"/opt/rsi-harness/{sub}")
        for folder in ("skills", "tools"):
            src_dir = self.candidate_dir / folder
            if src_dir.is_dir():
                for f in sorted(src_dir.iterdir()):
                    if f.is_file():
                        await environment.upload_file(str(f), f"/opt/rsi-harness/{folder}/{f.name}")
        await environment.exec("chmod +x /opt/rsi-harness/tools/* 2>/dev/null || true")

    def build_command(self, task_prompt: str, *, model_id: str) -> list[str]:
        return build_pi_container_command(
            task_prompt=task_prompt,
            model_id=model_id,
            candidate_dir=self.candidate_dir,
        )
