"""WorkBuddy Bench v3 Harbor agent wrapper for Pi Agent + evolved RSI harness."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import yaml

ALLOWED_HARNESS_KEYS = frozenset({"max_turns", "thinking_level", "tool_timeout_s"})


def validate_harness_yaml(harness_path: Path) -> dict[str, Any]:
    raw = yaml.safe_load(harness_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError("harness.yaml must be a YAML mapping")
    unknown = set(raw.keys()) - ALLOWED_HARNESS_KEYS
    if unknown:
        raise ValueError(f"unsupported keys in harness.yaml: {sorted(unknown)}")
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
    pi_bin: str = "/opt/pi-agent/pi",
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
                "PATH": "/opt/pi-agent:/opt/rsi-harness/tools:/usr/local/bin:/usr/bin:/bin",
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

    def __init__(self, harness_params: dict[str, Any] | None = None, **kwargs: Any) -> None:
        self.harness_params = dict(harness_params or {})
        self.extra = kwargs
        self.candidate_dir = Path(
            self.harness_params.get("candidate_dir") or os.environ.get("RSI_HARNESS_CANDIDATE", ".")
        ).resolve()

    def build_command(self, task_prompt: str, *, model_id: str) -> list[str]:
        return build_pi_container_command(
            task_prompt=task_prompt,
            model_id=model_id,
            candidate_dir=self.candidate_dir,
        )
