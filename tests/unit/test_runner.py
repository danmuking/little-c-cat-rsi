from __future__ import annotations

import json
import stat
import subprocess
from pathlib import Path
from unittest.mock import patch

from rsi.contract import AdapterConfig
from rsi.runner import DockerRunner


def _adapter() -> AdapterConfig:
    return AdapterConfig.model_validate(
        {
            "name": "log_parse",
            "artifact": {
                "root": "artifact/",
                "entry": "artifact/parser.py",
                "build_command": ["python3", "-m", "py_compile", "/workspace/candidate/parser.py"],
                "smoke_command": ["python3", "/workspace/candidate/parser.py"],
            },
            "mutable": ["artifact/patterns.yml"],
            "evaluate": {
                "image": "rsi-eval-logparse:2026.12.13",
                "command": [
                    "python3",
                    "/eval/main.py",
                    "--split",
                    "{split}",
                    "--manifest",
                    "{manifest}",
                    "--out",
                    "{out}",
                    "--repeats",
                    "{repeats}",
                    "--split-name",
                    "{split_name}",
                ],
                "network": "none",
                "timeout": 120,
                "cpus": 2.0,
                "memory": "1g",
                "pids_limit": 128,
            },
            "splits": {"dev": "data/dev.jsonl", "holdout": "data/holdout.jsonl"},
            "manifest": "data/cases.jsonl",
            "score": {"primary": "field_f1", "fields": ["field_f1"]},
            "noise": {"repeats": 3, "sigma": 0.005},
        }
    )


def test_build_command_flags_enforce_nobody_no_caps_readonly_no_network(tmp_path: Path) -> None:
    runner = DockerRunner(state_dir=tmp_path / ".rsi")
    wt = tmp_path / "wt"
    wt.mkdir()
    ad = _adapter()

    captured: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        captured.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    with patch("rsi.runner.docker.subprocess.run", side_effect=fake_run):
        res = runner.run_build("r-0001", wt, ad)

    assert res.ok is True
    assert len(captured) == 2  # build_command + smoke_command
    for cmd in captured:
        assert "--network" in cmd and "none" in cmd
        assert "--read-only" in cmd
        assert "--user" in cmd and "65534:65534" in cmd
        assert "--cap-drop" in cmd and "ALL" in cmd
        assert "--cap-add" not in cmd
        assert "rsi.round=r-0001" in cmd


def test_eval_command_flags_enforce_cap_drop_uid_caps_readonly_no_network_and_0600_staging(tmp_path: Path) -> None:
    adapter_dir = tmp_path / "adapter"
    (adapter_dir / "data").mkdir(parents=True)
    (adapter_dir / "data" / "dev.jsonl").write_text(
        json.dumps({"case_id": "c-1", "group": "g", "input": {}, "gold": {}}) + "\n",
        encoding="utf-8",
    )
    (adapter_dir / "data" / "cases.jsonl").write_text(
        json.dumps({"case_id": "c-1", "group": "g", "weight": 1.0}) + "\n",
        encoding="utf-8",
    )
    wt = tmp_path / "wt"
    wt.mkdir()

    runner = DockerRunner(state_dir=tmp_path / ".rsi")
    ad = _adapter()
    seen_cmd: list[str] = []
    seen_staged_mode: int | None = None

    def fake_run(cmd, **kwargs):
        nonlocal seen_cmd, seen_staged_mode
        cmd_list = list(cmd)
        if cmd_list[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(cmd_list, 0, stdout="sha256:deadbeef", stderr="")
        seen_cmd = cmd_list
        # Inspect staged split file permission while container is "running"
        for i, tok in enumerate(cmd_list):
            if tok == "-v" and cmd_list[i + 1].endswith(":/data/split:ro"):
                host_split_dir = Path(cmd_list[i + 1].split(":")[0])
                seen_staged_mode = stat.S_IMODE((host_split_dir / "split.jsonl").stat().st_mode)
            if tok == "-v" and cmd_list[i + 1].endswith(":/out:rw"):
                out_dir = Path(cmd_list[i + 1].split(":")[0])
                (out_dir / "score.json").write_text(
                    json.dumps(
                        {
                            "schema_version": "1",
                            "split": "dev",
                            "repeats": 3,
                            "scores": {"field_f1": 0.8},
                            "repeat_scores": [{"field_f1": 0.8}] * 3,
                            "sigma": {"field_f1": 0.0},
                            "cases": [
                                {
                                    "case_id": "c-1",
                                    "group": "g",
                                    "weight": 1.0,
                                    "scores": {"field_f1": 0.8},
                                    "failures": [],
                                    "repeat_count": 3,
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
        return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr="")

    with patch("rsi.runner.docker.subprocess.run", side_effect=fake_run):
        res = runner.run_eval("r-0001", wt, ad, adapter_dir, split_name="dev")

    assert res.ok is True
    assert res.image_digest == "sha256:deadbeef"
    assert seen_staged_mode == 0o600
    assert "--network" in seen_cmd and "none" in seen_cmd
    assert "--read-only" in seen_cmd
    assert "--cap-drop" in seen_cmd and "ALL" in seen_cmd
    assert "SETUID" in seen_cmd and "SETGID" in seen_cmd and "DAC_READ_SEARCH" in seen_cmd
    assert "/data/split/split.jsonl" in seen_cmd
    assert "/data/split/cases.jsonl" in seen_cmd
    assert "/out/score.json" in seen_cmd
    assert "3" in seen_cmd


def test_run_eval_rejects_nonzero_exit_even_with_valid_score_json(tmp_path: Path) -> None:
    adapter_dir = tmp_path / "adapter"
    (adapter_dir / "data").mkdir(parents=True)
    (adapter_dir / "data" / "dev.jsonl").write_text(
        json.dumps({"case_id": "c-1", "group": "g", "input": {}, "gold": {}}) + "\n",
        encoding="utf-8",
    )
    wt = tmp_path / "wt"
    wt.mkdir()
    runner = DockerRunner(state_dir=tmp_path / ".rsi")
    ad = _adapter()

    def fake_run(cmd, **kwargs):
        cmd_list = list(cmd)
        if cmd_list[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(cmd_list, 0, stdout="sha256:abc", stderr="")
        for i, tok in enumerate(cmd_list):
            if tok == "-v" and cmd_list[i + 1].endswith(":/out:rw"):
                out_dir = Path(cmd_list[i + 1].split(":")[0])
                (out_dir / "score.json").write_text(
                    json.dumps(
                        {
                            "schema_version": "1",
                            "split": "dev",
                            "repeats": 3,
                            "scores": {"field_f1": 1.0},
                            "repeat_scores": [{"field_f1": 1.0}] * 3,
                            "sigma": {"field_f1": 0.0},
                            "cases": [
                                {
                                    "case_id": "c-1",
                                    "group": "g",
                                    "weight": 1.0,
                                    "scores": {"field_f1": 1.0},
                                    "failures": [],
                                    "repeat_count": 3,
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
        return subprocess.CompletedProcess(cmd_list, 1, stdout="", stderr="failed")

    with patch("rsi.runner.docker.subprocess.run", side_effect=fake_run):
        res = runner.run_eval("r-0001", wt, ad, adapter_dir, split_name="dev")

    assert res.ok is False
    assert res.report is None
    assert "exit code 1" in res.reason
