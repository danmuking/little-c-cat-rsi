from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from rsi.contract import EvolveConfig
from rsi.improver import AntigravityImprover, ImproveContext, MockImprover, load_improver


def _ctx(tmp_path: Path, round_id: str = "r-0001", timeout_s: int = 10) -> ImproveContext:
    wt = tmp_path / "wt"
    wt.mkdir(parents=True, exist_ok=True)
    (wt / "patterns.yml").write_text("groups: []\n", encoding="utf-8")
    ev = tmp_path / "evidence.json"
    ev.write_text(json.dumps({"parent_round": "seed"}), encoding="utf-8")
    return ImproveContext(
        round_id=round_id,
        worktree=wt,
        mutable_paths=["patterns.yml"],
        evidence_path=ev,
        dev_data_path=None,
        timeout_s=timeout_s,
    )


def test_mock_improver_executes_scripted_actions(tmp_path: Path) -> None:
    script = [
        {"action": "write", "path": "patterns.yml", "content": "groups: [nginx]\n"},
        {"action": "no_change"},
        {"action": "out_of_scope", "path": "locked.py", "content": "HACKED = True\n"},
    ]
    imp = MockImprover(script=script)

    ctx1 = _ctx(tmp_path / "r1", "r-0001")
    res1 = imp.improve(ctx1)
    assert res1.status == "ok"
    assert (ctx1.worktree / "patterns.yml").read_text(encoding="utf-8") == "groups: [nginx]\n"

    ctx2 = _ctx(tmp_path / "r2", "r-0002")
    res2 = imp.improve(ctx2)
    assert res2.status == "no_change"

    ctx3 = _ctx(tmp_path / "r3", "r-0003")
    res3 = imp.improve(ctx3)
    assert res3.status == "ok"
    assert (ctx3.worktree / "locked.py").exists()


def test_antigravity_improver_invokes_agy_and_parses_json_defensively(tmp_path: Path) -> None:
    stub = tmp_path / "fake_agy.py"
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib\n"
        "pathlib.Path('patterns.yml').write_text('groups: [nginx, api]\\n')\n"
        "print(json.dumps({'response': 'updated patterns', 'usage': {'total_tokens': 420}, 'cost_usd': 0.12}))\n",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)

    imp = AntigravityImprover(command=str(stub), model="gemini-4-neon", effort="medium")
    ctx = _ctx(tmp_path / "run1")
    res = imp.improve(ctx)
    assert res.status == "ok"
    assert res.tokens == 420
    assert res.usd == 0.12
    assert res.raw_output is not None
    assert "api" in (ctx.worktree / "patterns.yml").read_text(encoding="utf-8")

    # Minimal JSON without cost fields
    stub2 = tmp_path / "fake_agy_minimal.py"
    stub2.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "print(json.dumps({'text': 'done'}))\n",
        encoding="utf-8",
    )
    stub2.chmod(stub2.stat().st_mode | stat.S_IEXEC)
    imp2 = AntigravityImprover(command=str(stub2))
    res2 = imp2.improve(_ctx(tmp_path / "run2"))
    assert res2.status == "ok"
    assert res2.usd is None
    assert res2.raw_output == {"text": "done"}


def test_antigravity_improver_kills_process_group_on_timeout(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    stub = tmp_path / "slow_agy.py"
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import subprocess, time, pathlib\n"
        "p = subprocess.Popen(['sleep', '30'])\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(p.pid))\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)

    imp = AntigravityImprover(command=str(stub))
    res = imp.improve(_ctx(tmp_path / "run_to", timeout_s=1))
    assert res.status == "timeout"

    if pid_file.exists():
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())
        # Verify child process is no longer alive
        try:
            os.kill(child_pid, 0)
            alive = True
        except ProcessLookupError:
            alive = False
        assert alive is False


def test_load_improver_registry() -> None:
    ev = EvolveConfig.model_validate({"adapter": "toy", "improver": {"kind": "mock"}})
    assert isinstance(load_improver(ev), MockImprover)
    ev2 = EvolveConfig.model_validate({"adapter": "toy", "improver": {"kind": "antigravity"}})
    assert isinstance(load_improver(ev2), AntigravityImprover)
