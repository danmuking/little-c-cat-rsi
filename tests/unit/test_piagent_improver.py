from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from rsi.contract import EvolveConfig
from rsi.improver import ImproveContext, PiAgentImprover, load_improver


def _ctx(tmp_path: Path, *, timeout_s: int = 10, prompt_override: str | None = None) -> ImproveContext:
    wt = tmp_path / "wt"
    wt.mkdir(parents=True, exist_ok=True)
    (wt / "SYSTEM.md").write_text("# v0\n", encoding="utf-8")
    ev = tmp_path / "evidence.json"
    ev.write_text(json.dumps({"parent_round": "seed"}), encoding="utf-8")
    return ImproveContext(
        round_id="r-0001",
        worktree=wt,
        mutable_paths=["SYSTEM.md"],
        evidence_path=ev,
        dev_data_path=None,
        timeout_s=timeout_s,
        prompt_override=prompt_override,
    )


def test_piagent_improver_configures_openai_compat_models_json_and_parses_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "sk-test-piagent-secret-9999"
    monkeypatch.setenv("MODEL_API_KEY", secret)
    monkeypatch.setenv("MODEL_BASE_URL", "https://tokenlink.woa.com/openapi/v1/chat/completions")
    monkeypatch.setenv("MODEL_NAME", "hy4")

    inspected = tmp_path / "inspected.json"
    stub = tmp_path / "fake_pi.py"
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, sys\n"
        "cfg_dir = pathlib.Path(os.environ['PI_CODING_AGENT_DIR'])\n"
        "models_json = json.loads((cfg_dir / 'models.json').read_text())\n"
        f"pathlib.Path({str(inspected)!r}).write_text(json.dumps({{'argv': sys.argv[1:], 'models': models_json, 'has_key': 'MODEL_API_KEY' in os.environ}}))\n"
        "pathlib.Path('SYSTEM.md').write_text('# v1 improved\\n')\n"
        "print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'improved SYSTEM.md'}], 'usage': {'input': 120, 'output': 80, 'cost': {'total': 0.02}}}}))\n",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)

    imp = PiAgentImprover(command=str(stub), provider="openai-compat")
    ctx = _ctx(tmp_path / "run1")
    res = imp.improve(ctx)

    assert res.status == "ok"
    assert res.tokens == 200
    assert res.usd == pytest.approx(0.02)
    assert "improved SYSTEM.md" in res.summary
    assert secret not in json.dumps(res.raw_output)

    info = json.loads(inspected.read_text(encoding="utf-8"))
    assert "--mode" in info["argv"] and "json" in info["argv"]
    assert info["has_key"] is True
    prov = info["models"]["providers"]["openai-compat"]
    # Base URL normalized to strip /chat/completions
    assert prov["baseUrl"] == "https://tokenlink.woa.com/openapi/v1"
    # models.json stores env var reference, NEVER plaintext key!
    assert prov["apiKey"] == "MODEL_API_KEY"
    assert secret not in json.dumps(info["models"])
    assert prov["models"][0]["id"] == "hy4"


def test_piagent_improver_kills_process_group_on_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MODEL_API_KEY", "sk-test-timeout-12345678")
    monkeypatch.setenv("MODEL_BASE_URL", "https://tokenlink.woa.com/openapi/v1")
    pid_file = tmp_path / "child.pid"
    stub = tmp_path / "slow_pi.py"
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import subprocess, time, pathlib\n"
        "p = subprocess.Popen(['sleep', '30'])\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(p.pid))\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)

    imp = PiAgentImprover(command=str(stub), model="hy4")
    res = imp.improve(_ctx(tmp_path / "run_to", timeout_s=1))
    assert res.status == "timeout"

    if pid_file.exists():
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())
        try:
            os.kill(child_pid, 0)
            alive = True
        except ProcessLookupError:
            alive = False
        assert alive is False


def test_load_improver_piagent_from_evolve_config() -> None:
    ev = EvolveConfig.model_validate(
        {
            "adapter": "wb",
            "algo": "harness2",
            "improver": {
                "kind": "piagent",
                "model": "hy4",
                "base_url_env": "MODEL_BASE_URL",
                "api_key_env": "MODEL_API_KEY",
            },
        }
    )
    imp = load_improver(ev)
    assert isinstance(imp, PiAgentImprover)
    assert imp.model == "hy4"
