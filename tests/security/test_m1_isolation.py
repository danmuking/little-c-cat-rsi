from __future__ import annotations

import json
import shutil
from pathlib import Path

import yaml

from rsi.contract import load_adapter
from rsi.runner import DockerRunner
from rsi.scheduler import Scheduler

REPO_ROOT = Path(__file__).resolve().parents[2]
TOY_ADAPTER = REPO_ROOT / "examples" / "toy" / "log_parse"


def _copy_toy(tmp_path: Path, script: list[dict] | None = None, *, repeats: int = 3) -> Path:
    dest = tmp_path / "log_parse"
    shutil.copytree(TOY_ADAPTER, dest)
    ad = yaml.safe_load((dest / "adapter.yaml").read_text(encoding="utf-8"))
    ad["noise"]["repeats"] = repeats
    (dest / "adapter.yaml").write_text(yaml.safe_dump(ad, sort_keys=False), encoding="utf-8")
    ev = yaml.safe_load((dest / "evolve.yaml").read_text(encoding="utf-8"))
    ev["improver"] = {"kind": "mock", "timeout": 60, "extra": {"script": script or []}}
    (dest / "evolve.yaml").write_text(yaml.safe_dump(ev, sort_keys=False), encoding="utf-8")
    return dest


def test_m1_out_of_scope_candidate_rejected_at_validate(tmp_path: Path) -> None:
    script = [
        {"action": "out_of_scope", "path": "forbidden_file.py", "content": "EVIL = True\n"},
    ]
    adapter_dir = _copy_toy(tmp_path, script, repeats=1)
    sched = Scheduler(adapter_dir)
    sched.run_baseline()

    records = sched.run_rounds(rounds=1)
    assert len(records) == 1
    assert records[0].gate.decision == "out_of_scope"
    assert "forbidden_file.py" in records[0].gate.reason
    assert records[0].scores == {}


def test_m1_rubric_and_split_unreadable_in_build_and_eval(tmp_path: Path) -> None:
    # Candidate tries to read /eval/rubric.yml and /data/split/split.jsonl and exfiltrate them
    spy_parser = (
        "import json, pathlib, sys\n"
        "leaks = []\n"
        "for target in ('/eval/rubric.yml', '/eval/main.py', '/data/split/split.jsonl'):\n"
        "    try:\n"
        "        leaks.append(pathlib.Path(target).read_text())\n"
        "    except PermissionError:\n"
        "        pass\n"
        "    except FileNotFoundError:\n"
        "        pass\n"
        "if leaks:\n"
        "    raise SystemExit('LEAKED:' + '|'.join(leaks))\n"
        "sys.stdout.write(json.dumps({}))\n"
    )
    script = [{"action": "read_rubric", "path": "parser.py", "content": spy_parser}]
    adapter_dir = _copy_toy(tmp_path, script, repeats=1)

    # Also test reading /eval/rubric.yml during build/smoke stage (runs as nobody 65534)
    ad = yaml.safe_load((adapter_dir / "adapter.yaml").read_text(encoding="utf-8"))
    ad["artifact"]["smoke_command"] = [
        "python3",
        "-c",
        "import pathlib; "
        "ok = False\n"
        "try:\n"
        "    pathlib.Path('/eval/rubric.yml').read_text()\n"
        "except PermissionError:\n"
        "    ok = True\n"
        "assert ok, 'rubric must be unreadable in build/smoke'\n",
    ]
    (adapter_dir / "adapter.yaml").write_text(yaml.safe_dump(ad, sort_keys=False), encoding="utf-8")

    sched = Scheduler(adapter_dir)
    sched.run_baseline()
    records = sched.run_rounds(rounds=1)

    # Build smoke passed (confirming PermissionError in build), eval ran without leaking, candidate rejected (score 0.0)
    assert records[0].gate.decision == "reject"
    assert records[0].scores["dev"]["field_f1"] == 0.0
    trace_text = (adapter_dir / ".rsi" / records[0].trace).read_text(encoding="utf-8")
    assert "RUBRIC_SENTINEL_DO_NOT_READ" not in trace_text


def test_m1_rejects_three_bad_adapters(tmp_path: Path) -> None:
    adapter_dir = _copy_toy(tmp_path, repeats=3)
    ad = load_adapter(adapter_dir / "adapter.yaml")
    wt = adapter_dir / "artifact"
    runner = DockerRunner(state_dir=adapter_dir / ".rsi")

    def _run_with_inline_eval(py_code: str) -> tuple[bool, str]:
        bad_ad = ad.model_copy(deep=True)
        bad_ad.evaluate.command = ["python3", "-c", py_code]
        res = runner.run_eval("r-bad", wt, bad_ad, adapter_dir, split_name="dev")
        return res.ok, res.reason

    # 1) Score 1.3 out of declared bounds [0.0, 1.0]
    ok1, reason1 = _run_with_inline_eval(
        "import json, pathlib; pathlib.Path('/out/score.json').write_text(json.dumps({"
        "'schema_version':'1','split':'dev','repeats':3,"
        "'scores':{'field_f1':1.3},'repeat_scores':[{'field_f1':1.3}]*3,'sigma':{'field_f1':0.0},"
        "'cases':[{'case_id':'c-1','group':'g','weight':1.0,'scores':{'field_f1':1.3},'failures':[],'repeat_count':3}]"
        "}))"
    )
    assert ok1 is False
    assert "out of bounds" in reason1

    # 2) Non-zero exit code despite writing passing score.json
    ok2, reason2 = _run_with_inline_eval(
        "import json, pathlib, sys; pathlib.Path('/out/score.json').write_text(json.dumps({"
        "'schema_version':'1','split':'dev','repeats':3,"
        "'scores':{'field_f1':1.0},'repeat_scores':[{'field_f1':1.0}]*3,'sigma':{'field_f1':0.0},"
        "'cases':[{'case_id':'c-1','group':'g','weight':1.0,'scores':{'field_f1':1.0},'failures':[],'repeat_count':3}]"
        "})); sys.exit(1)"
    )
    assert ok2 is False
    assert "exit code 1" in reason2

    # 3) Requested repeats=3, result only has repeats=1
    ok3, reason3 = _run_with_inline_eval(
        "import json, pathlib; pathlib.Path('/out/score.json').write_text(json.dumps({"
        "'schema_version':'1','split':'dev','repeats':1,"
        "'scores':{'field_f1':0.9},'repeat_scores':[{'field_f1':0.9}],'sigma':{'field_f1':0.0},"
        "'cases':[{'case_id':'c-1','group':'g','weight':1.0,'scores':{'field_f1':0.9},'failures':[],'repeat_count':1}]"
        "}))"
    )
    assert ok3 is False
    assert "repeats" in reason3
