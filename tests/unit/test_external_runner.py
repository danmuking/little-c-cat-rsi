from __future__ import annotations

import json
import sys
from pathlib import Path

from rsi.contract import AdapterConfig
from rsi.runner import ExternalHarnessRunner


def _ext_adapter(eval_script: Path) -> AdapterConfig:
    return AdapterConfig.model_validate(
        {
            "name": "wb_stub",
            "artifact": {
                "root": "artifact/",
                "entry": "artifact/SYSTEM.md",
                "smoke_command": [sys.executable, "-c", "import pathlib; assert pathlib.Path('SYSTEM.md').exists()"],
            },
            "mutable": ["artifact/SYSTEM.md"],
            "evaluate": {
                "runner": "external_harness",
                "image": "workbuddy-bench:v1.0",
                "command": [
                    sys.executable,
                    str(eval_script),
                    "--split",
                    "{split}",
                    "--out",
                    "{out}",
                    "--candidate",
                    "{candidate}",
                    "--split-name",
                    "{split_name}",
                ],
                "timeout": 30,
            },
            "splits": {"dev": "data/dev.jsonl", "holdout": "data/holdout.jsonl"},
            "score": {"primary": "pass_rate", "fields": ["pass_rate"]},
            "noise": {"repeats": 1, "sigma": 0.0},
        }
    )


def test_external_harness_runner_validates_score_and_loads_probe_traces_sidecar(tmp_path: Path) -> None:
    ad_dir = tmp_path / "adapter"
    (ad_dir / "data").mkdir(parents=True)
    (ad_dir / "data" / "dev.jsonl").write_text(
        json.dumps({"case_id": "t-1", "group": "code", "input": {}, "gold": {}}) + "\n", encoding="utf-8"
    )
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / "SYSTEM.md").write_text("# prompt\n", encoding="utf-8")

    eval_script = tmp_path / "eval_stub.py"
    eval_script.write_text(
        "import argparse, json, pathlib\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('--split'); p.add_argument('--out'); p.add_argument('--candidate'); p.add_argument('--split-name')\n"
        "a = p.parse_args()\n"
        "out = pathlib.Path(a.out)\n"
        "out.write_text(json.dumps({\n"
        "  'schema_version':'1','split':a.split_name,'repeats':1,\n"
        "  'scores':{'pass_rate':1.0},'repeat_scores':[{'pass_rate':1.0}],'sigma':{'pass_rate':0.0},\n"
        "  'cases':[{'case_id':'t-1','group':'code','weight':1.0,'scores':{'pass_rate':1.0},'failures':[],'repeat_count':1}]\n"
        "}))\n"
        "(out.parent / 'probe_traces.json').write_text(json.dumps({'cases':[{'case_id':'t-1','status':'pass','tool_calls':4,'summary':'fixed test'}]}))\n",
        encoding="utf-8",
    )

    ad = _ext_adapter(eval_script)
    runner = ExternalHarnessRunner(state_dir=tmp_path / ".rsi")
    b = runner.run_build("r-0001", wt, ad)
    assert b.ok is True

    res = runner.run_eval("r-0001", wt, ad, ad_dir, split_name="dev")
    assert res.ok is True
    assert res.report is not None
    assert res.report.scores["pass_rate"] == 1.0
    assert res.probe_traces is not None
    assert res.probe_traces["cases"][0]["case_id"] == "t-1"


def test_external_harness_runner_rejects_forged_score_and_nonzero_exit(tmp_path: Path) -> None:
    ad_dir = tmp_path / "adapter"
    (ad_dir / "data").mkdir(parents=True)
    (ad_dir / "data" / "dev.jsonl").write_text(
        json.dumps({"case_id": "t-1", "group": "code", "input": {}, "gold": {}}) + "\n", encoding="utf-8"
    )
    wt = tmp_path / "wt"
    wt.mkdir()

    bad_script = tmp_path / "bad_eval.py"
    bad_script.write_text(
        "import argparse, json, pathlib, sys\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('--split'); p.add_argument('--out'); p.add_argument('--candidate'); p.add_argument('--split-name')\n"
        "a = p.parse_args()\n"
        "pathlib.Path(a.out).write_text(json.dumps({'schema_version':'1','split':'dev','repeats':1,'scores':{'pass_rate':1.0},'repeat_scores':[{'pass_rate':1.0}],'sigma':{'pass_rate':0.0},'cases':[{'case_id':'t-1','group':'code','weight':1.0,'scores':{'pass_rate':1.0},'failures':[],'repeat_count':1}]}))\n"
        "sys.exit(2)\n",
        encoding="utf-8",
    )
    ad = _ext_adapter(bad_script)
    runner = ExternalHarnessRunner(state_dir=tmp_path / ".rsi")
    res = runner.run_eval("r-0002", wt, ad, ad_dir, split_name="dev")
    assert res.ok is False
    assert "exit code 2" in res.reason
