from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import yaml

from rsi.ledger import LedgerStore
from rsi.scheduler import Scheduler
from rsi.versions import ArtifactRepo

REPO_ROOT = Path(__file__).resolve().parents[2]
TOY_ADAPTER = REPO_ROOT / "examples" / "toy" / "log_parse"

BASELINE_PATTERNS = (TOY_ADAPTER / "artifact" / "patterns.yml").read_text(encoding="utf-8")

WORKER_PATTERN = (
    BASELINE_PATTERNS
    + "  - '^ts=(?P<ts>\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}Z)\\s+\\|\\s+(?P<level>[A-Z]+)\\s+\\|\\s+worker/(?P<service>[a-z0-9_-]+)\\s+\\|\\s+err=(?P<code>[A-Z0-9_-]+)'\n"
)

# Overfit: matches auth ONLY on dev (and breaks nginx on holdout via req=dev- filter) -> dev 1.0, holdout 0.50!
OVERFIT_PATTERNS = (
    "patterns:\n"
    "  - '^(?P<ts>\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}Z)\\s+\\[(?P<level>[A-Z]+)\\]\\s+nginx:(?P<service>[a-z0-9_-]+)\\s+status=(?P<code>\\d{3})\\s+req=dev-'\n"
    "  - '^(?P<ts>\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}Z)\\s+level=(?P<level>[A-Z]+)\\s+svc=(?P<service>[a-z0-9_-]+)\\s+code=(?P<code>[A-Z0-9_-]+)'\n"
    "  - '^ts=(?P<ts>\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}Z)\\s+\\|\\s+(?P<level>[A-Z]+)\\s+\\|\\s+worker/(?P<service>[a-z0-9_-]+)\\s+\\|\\s+err=(?P<code>[A-Z0-9_-]+)'\n"
    "  - '^<(?P<level>[A-Z]+)>\\s+(?P<ts>\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}Z)\\s+auth::(?P<service>[a-z0-9_-]+)\\s+->\\s+(?P<code>[A-Z0-9_-]+)\\s+\\(dev-'\n"
)

FULL_PATTERNS = (
    WORKER_PATTERN
    + "  - '^<(?P<level>[A-Z]+)>\\s+(?P<ts>\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}Z)\\s+auth::(?P<service>[a-z0-9_-]+)\\s+->\\s+(?P<code>[A-Z0-9_-]+)'\n"
)


def _copy_toy(tmp_path: Path, script: list[dict], *, repeats: int = 1) -> Path:
    dest = tmp_path / "log_parse"
    shutil.copytree(TOY_ADAPTER, dest)
    ad = yaml.safe_load((dest / "adapter.yaml").read_text(encoding="utf-8"))
    ad["noise"]["repeats"] = repeats
    (dest / "adapter.yaml").write_text(yaml.safe_dump(ad, sort_keys=False), encoding="utf-8")

    ev = yaml.safe_load((dest / "evolve.yaml").read_text(encoding="utf-8"))
    ev["improver"] = {"kind": "mock", "timeout": 60, "extra": {"script": script}}
    (dest / "evolve.yaml").write_text(yaml.safe_dump(ev, sort_keys=False), encoding="utf-8")
    return dest


def test_m0_20_rounds_promote_reject_overfit_and_replay(tmp_path: Path) -> None:
    script: list[dict] = [
        {"action": "write", "path": "patterns.yml", "content": WORKER_PATTERN, "summary": "add worker group"},
        {"action": "write", "path": "patterns.yml", "content": WORKER_PATTERN + "# comment only\n", "summary": "noop comment"},
        {"action": "write", "path": "patterns.yml", "content": OVERFIT_PATTERNS, "summary": "dev-only overfit"},
        {"action": "write", "path": "patterns.yml", "content": FULL_PATTERNS, "summary": "add general auth group"},
    ]
    # Pad up to 20 rounds with realistic mix of no_change and rejected tweaks
    for i in range(5, 21):
        if i % 3 == 0:
            script.append({"action": "no_change"})
        else:
            script.append({"action": "write", "path": "patterns.yml", "content": FULL_PATTERNS + f"# tweak {i}\n"})

    adapter_dir = _copy_toy(tmp_path, script, repeats=1)
    sched = Scheduler(adapter_dir)

    base = sched.run_baseline()
    assert base.scores["dev"]["field_f1"] == 0.5
    assert base.scores["holdout"]["field_f1"] == 0.5

    records = sched.run_rounds(rounds=20)
    assert len(records) == 20

    decisions = [r.gate.decision for r in records]
    assert decisions[0] == "promote"   # 0.50 -> 0.75
    assert decisions[1] == "reject"    # 0.75 -> 0.75 (below min_delta)
    assert decisions[2] == "overfit"   # dev 1.00, holdout 0.50 -> rollback
    assert decisions[3] == "promote"   # 0.75 -> 1.00 on both dev & holdout

    assert "promote" in decisions
    assert "reject" in decisions
    assert "overfit" in decisions

    # Replay from ledger.jsonl must match git champion tag identically
    champ_round, champ_sha = sched.ledger.replay_champion()
    assert champ_round == "r-0004"
    assert champ_sha == sched.repo.get_champion_sha()


def test_m0_sigkill_mid_run_resumes_cleanly(tmp_path: Path) -> None:
    script = [
        {"action": "write", "path": "patterns.yml", "content": WORKER_PATTERN},
        {"action": "write", "path": "patterns.yml", "content": FULL_PATTERNS, "sleep_s": 4.0},
        {"action": "no_change"},
        {"action": "no_change"},
    ]
    adapter_dir = _copy_toy(tmp_path, script, repeats=1)
    uv_bin = shutil.which("uv") or "/home/lin/.local/bin/uv"

    # Run baseline first
    base_proc = subprocess.run(
        [uv_bin, "run", "rsi", "baseline", "--adapter", str(adapter_dir)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    assert "baseline" in base_proc.stdout

    # Start rsi run in subprocess (new session so SIGKILL kills both uv and child rsi cleanly)
    proc = subprocess.Popen(
        [uv_bin, "run", "rsi", "run", "--adapter", str(adapter_dir), "--rounds", "4"],
        cwd=str(REPO_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    store = LedgerStore(adapter_dir / ".rsi")
    deadline = time.monotonic() + 30.0
    killed = False
    while time.monotonic() < deadline:
        cp = store.get_incomplete_round()
        if cp is not None and cp.round_id == "r-0002" and cp.stage == "improve":
            os.killpg(proc.pid, signal.SIGKILL)
            killed = True
            break
        time.sleep(0.2)
    proc.wait(timeout=10)
    assert killed is True, "expected to catch r-0002 mid-improve before SIGKILL"

    # Resume with same command (remove sleep so resume finishes fast)
    ev = yaml.safe_load((adapter_dir / "evolve.yaml").read_text(encoding="utf-8"))
    ev["improver"]["extra"]["script"][1].pop("sleep_s", None)
    (adapter_dir / "evolve.yaml").write_text(yaml.safe_dump(ev, sort_keys=False), encoding="utf-8")

    resume_proc = subprocess.run(
        [uv_bin, "run", "rsi", "run", "--adapter", str(adapter_dir), "--rounds", "4"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert resume_proc.returncode == 0, f"resume failed:\nSTDOUT:\n{resume_proc.stdout}\nSTDERR:\n{resume_proc.stderr}"
    assert "r-0002" in resume_proc.stdout
    assert "r-0004" in resume_proc.stdout

    final_records = [r for r in store.list_records() if r.round != "seed"]
    assert [r.round for r in final_records] == ["r-0001", "r-0002", "r-0003", "r-0004"]
    champ_round, champ_sha = store.replay_champion()
    repo = ArtifactRepo(adapter_dir / ".rsi", adapter_dir / "artifact")
    assert champ_round == "r-0002"
    assert champ_sha == repo.get_champion_sha()
