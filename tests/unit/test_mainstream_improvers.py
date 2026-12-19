from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

from rsi.contract import EvolveConfig
from rsi.improver import (
    AiderImprover,
    ClaudeCodeImprover,
    CodexImprover,
    CommandImprover,
    CursorImprover,
    GeminiCliImprover,
    ImproveContext,
    OpenCodeImprover,
    SUPPORTED_IMPROVERS,
    load_improver,
)
from rsi.onboard import onboard_from_badcases


def _make_ctx(tmp_path: Path) -> ImproveContext:
    wt = tmp_path / "wt"
    (wt / "artifact").mkdir(parents=True, exist_ok=True)
    (wt / "artifact" / "parser.py").write_text("def parse(x): return x\n", encoding="utf-8")
    ev = tmp_path / "evidence.json"
    ev.write_text('{"failures": []}\n', encoding="utf-8")
    return ImproveContext(
        round_id="r-0001",
        worktree=wt,
        mutable_paths=["artifact/parser.py"],
        evidence_path=ev,
        dev_data_path=None,
        timeout_s=15,
    )


def _write_fake_cli(tmp_path: Path, name: str, python_body: str) -> Path:
    script = tmp_path / name
    script.write_text(f"#!{sys.executable}\n{python_body}\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


@pytest.mark.parametrize(
    ("kind", "expected_cls"),
    [
        ("claude_code", ClaudeCodeImprover),
        ("claude", ClaudeCodeImprover),
        ("codex", CodexImprover),
        ("cursor", CursorImprover),
        ("gemini_cli", GeminiCliImprover),
        ("gemini", GeminiCliImprover),
        ("opencode", OpenCodeImprover),
        ("aider", AiderImprover),
    ],
)
def test_registry_loads_all_mainstream_improvers(kind: str, expected_cls: type) -> None:
    cfg = EvolveConfig.model_validate(
        {"adapter": "demo", "improver": {"kind": kind, "model": "test-model", "effort": "high"}}
    )
    imp = load_improver(cfg)
    assert isinstance(imp, expected_cls)
    assert imp.model == "test-model"
    assert imp.effort == "high"


def test_command_building_for_each_agent(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)

    claude_cmd = ClaudeCodeImprover(
        model="claude-sonnet-4-6",
        extra={"max_turns": 8, "allowed_tools": ["Read", "Edit"]},
    ).build_command(ctx, "fix bug")
    assert claude_cmd[:5] == ["claude", "-p", "fix bug", "--output-format", "json"]
    assert "--permission-mode" in claude_cmd and "acceptEdits" in claude_cmd
    assert "--model" in claude_cmd and "claude-sonnet-4-6" in claude_cmd
    assert "--max-turns" in claude_cmd and "8" in claude_cmd
    assert "--allowedTools" in claude_cmd and "Read,Edit" in claude_cmd

    codex_cmd = CodexImprover(model="o3", effort="high").build_command(ctx, "fix bug")
    assert codex_cmd[:5] == ["codex", "exec", "--json", "-C", str(ctx.worktree)]
    assert "--full-auto" in codex_cmd
    assert "--model" in codex_cmd and "o3" in codex_cmd
    assert "model_reasoning_effort=high" in codex_cmd
    assert codex_cmd[-1] == "fix bug"

    cursor_cmd = CursorImprover(model="sonnet-4").build_command(ctx, "fix bug")
    assert cursor_cmd[:6] == ["cursor-agent", "-p", "fix bug", "--output-format", "json", "--force"]
    assert "--model" in cursor_cmd and "sonnet-4" in cursor_cmd

    gemini_cmd = GeminiCliImprover(model="gemini-2.5-pro").build_command(ctx, "fix bug")
    assert gemini_cmd[:6] == ["gemini", "-p", "fix bug", "--output-format", "json", "--yolo"]
    assert "--model" in gemini_cmd and "gemini-2.5-pro" in gemini_cmd

    opencode_cmd = OpenCodeImprover(model="anthropic/claude-sonnet-4").build_command(ctx, "fix bug")
    assert opencode_cmd[:4] == ["opencode", "run", "--format", "json"]
    assert opencode_cmd[-1] == "fix bug"

    aider_cmd = AiderImprover(model="gpt-4.1").build_command(ctx, "fix bug")
    assert "--no-auto-commits" in aider_cmd
    assert "--yes-always" in aider_cmd
    assert "artifact/parser.py" in aider_cmd

    custom_cmd = CommandImprover(
        command="my-agent",
        model="m1",
        extra={"args": ["--work", "{worktree}", "--model", "{model}", "--prompt", "{prompt}"]},
    ).build_command(ctx, "fix bug")
    assert custom_cmd == ["my-agent", "--work", str(ctx.worktree), "--model", "m1", "--prompt", "fix bug"]


def test_codex_jsonl_stream_parsing(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)
    fake = _write_fake_cli(
        tmp_path,
        "fake-codex",
        """
import json
print(json.dumps({"type": "thread.started", "thread_id": "t1"}))
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "Patched edge case in parser.py"}}))
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1200, "output_tokens": 300}}))
""",
    )
    res = CodexImprover(command=str(fake)).improve(ctx)
    assert res.status == "ok"
    assert res.agent == "codex"
    assert res.tokens == 1500
    assert "Patched edge case" in res.summary


def test_claude_code_json_and_error_flag(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)
    fake_ok = _write_fake_cli(
        tmp_path,
        "fake-claude-ok",
        """
import json
print(json.dumps({
    "result": "Refactored regex matcher",
    "total_cost_usd": 0.042,
    "usage": {"input_tokens": 800, "output_tokens": 200, "cache_read_input_tokens": 100},
    "is_error": False,
}))
""",
    )
    res = ClaudeCodeImprover(command=str(fake_ok)).improve(ctx)
    assert res.status == "ok"
    assert res.tokens == 1100
    assert res.usd == pytest.approx(0.042)
    assert "Refactored regex matcher" in res.summary

    fake_err = _write_fake_cli(
        tmp_path,
        "fake-claude-err",
        """
import json
print(json.dumps({"result": "permission denied", "is_error": True}))
""",
    )
    err_res = ClaudeCodeImprover(command=str(fake_err)).improve(ctx)
    assert err_res.status == "error"
    assert "permission denied" in err_res.summary


def test_cursor_and_gemini_cli_execution(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)
    fake_cursor = _write_fake_cli(
        tmp_path,
        "fake-cursor",
        """
import json
print(json.dumps({"result": "Cursor updated parser.py", "cost_usd": 0.015, "usage": {"total_tokens": 640}}))
""",
    )
    c_res = CursorImprover(command=str(fake_cursor)).improve(ctx)
    assert c_res.status == "ok"
    assert c_res.agent == "cursor"
    assert c_res.tokens == 640
    assert c_res.usd == pytest.approx(0.015)

    fake_gemini = _write_fake_cli(
        tmp_path,
        "fake-gemini",
        """
import json
print(json.dumps({
    "response": "Gemini fixed fallback branch",
    "stats": {"models": {"gemini-2.5-pro": {"tokens": {"prompt": 500, "candidates": 250, "total": 750}}}},
}))
""",
    )
    g_res = GeminiCliImprover(command=str(fake_gemini)).improve(ctx)
    assert g_res.status == "ok"
    assert g_res.agent == "gemini_cli"
    assert g_res.tokens == 750
    assert "Gemini fixed fallback branch" in g_res.summary


def test_command_improver_stdin_and_missing_binary(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)
    fake_stdin = _write_fake_cli(
        tmp_path,
        "fake-stdin",
        """
import json, sys
data = sys.stdin.read()
print(json.dumps({"summary": f"received {len(data)} chars"}))
""",
    )
    cfg = EvolveConfig.model_validate(
        {
            "adapter": "demo",
            "improver": {"kind": "command", "command": str(fake_stdin), "extra": {"stdin_prompt": True}},
        }
    )
    res = load_improver(cfg).improve(ctx)
    assert res.status == "ok"
    assert "received" in res.summary

    missing = CursorImprover(command=str(tmp_path / "does-not-exist-cli")).improve(ctx)
    assert missing.status == "error"
    assert "not found" in missing.summary


def test_onboard_writes_selected_improver_kind(tmp_path: Path) -> None:
    src = tmp_path / "cases.jsonl"
    src.write_text(
        "\n".join(
            json.dumps({"case_id": f"c-{i}", "group": "g1", "input": f"in {i}", "expected": f"out {i}"})
            for i in range(6)
        )
        + "\n",
        encoding="utf-8",
    )
    out = tmp_path / "my_adapter"
    onboard_from_badcases(source_path=src, out_dir=out, improver_kind="codex")
    evolve_cfg = EvolveConfig.model_validate(
        __import__("yaml").safe_load((out / "evolve.yaml").read_text(encoding="utf-8"))
    )
    assert evolve_cfg.improver.kind == "codex"
    assert any(item["kind"] == "cursor" for item in SUPPORTED_IMPROVERS)
    assert any(item["kind"] == "codex" for item in SUPPORTED_IMPROVERS)


def test_detect_available_improvers_and_config_api(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from rsi.improver import detect_available_improvers
    from rsi.server import create_dashboard_app

    probed = detect_available_improvers()
    kinds = {item["kind"]: item for item in probed}
    assert "cursor" in kinds and "codex" in kinds and "claude_code" in kinds
    assert kinds["mock"]["available"] is True
    assert kinds["command"]["available"] is True

    src = tmp_path / "cases.jsonl"
    src.write_text(
        "\n".join(
            json.dumps({"case_id": f"c-{i}", "group": "g1", "input": f"in {i}", "expected": f"out {i}"})
            for i in range(6)
        )
        + "\n",
        encoding="utf-8",
    )
    ad = tmp_path / "biz"
    onboard_from_badcases(source_path=src, out_dir=ad, improver_kind="antigravity")

    app = create_dashboard_app(ad)
    client = TestClient(app)

    imp_resp = client.get("/api/improvers")
    assert imp_resp.status_code == 200
    assert any(i["kind"] == "cursor" and "available" in i for i in imp_resp.json()["improvers"])

    cfg_resp = client.get("/api/config")
    assert cfg_resp.status_code == 200
    assert cfg_resp.json()["improver"]["kind"] == "antigravity"

    upd_resp = client.put(
        "/api/config",
        json={
            "algo": "gepa",
            "improver_kind": "cursor",
            "improver_model": "sonnet-4",
            "rounds": 8,
            "max_cost_usd": 12.5,
            "max_tokens": 50000,
        },
    )
    assert upd_resp.status_code == 200
    body = upd_resp.json()
    assert body["algo"] == "gepa"
    assert body["improver"]["kind"] == "cursor"
    assert body["improver"]["model"] == "sonnet-4"
    assert body["budget"]["rounds"] == 8
    assert body["budget"]["max_tokens"] == 50000

    # Invalid improver_kind should be rejected cleanly with HTTP 400
    bad_resp = client.put("/api/config", json={"improver_kind": "nonexistent_agent"})
    assert bad_resp.status_code == 400
