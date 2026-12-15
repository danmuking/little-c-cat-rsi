from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Literal

from rsi.contract import AdapterConfig, validate_score_report
from rsi.runner.docker import BuildResult, EvalRunResult


def _reject_constant(val: str) -> None:
    raise ValueError(f"non-finite JSON constant rejected: {val}")


def _run_with_pg_timeout(
    cmd: list[str], *, cwd: Path, timeout: int, env: dict[str, str] | None = None
) -> tuple[int, str, str, bool]:
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        return proc.returncode, stdout, stderr, False
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        stdout, stderr = proc.communicate()
        return 124, stdout, stderr, True


class ExternalHarnessRunner:
    """Host-side runner for external benchmarks that own their per-task Docker sandboxes (e.g. Harbor/WorkBuddy Bench).

    Still enforces exit_code == 0, score.json schema v1 validation, bounds, repeats,
    aggregate consistency, and optional probe_traces.json sidecar loading.
    """

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir.resolve()
        self.runs_root = self.state_dir / "runs"

    def run_build(
        self,
        round_id: str,
        worktree: Path,
        adapter: AdapterConfig,
    ) -> BuildResult:
        t0 = time.monotonic()
        build_dir = self.runs_root / round_id / "build"
        if build_dir.exists():
            shutil.rmtree(build_dir)
        build_dir.mkdir(parents=True, exist_ok=True)

        commands: list[list[str]] = []
        if adapter.artifact.build_command:
            commands.append(adapter.artifact.build_command)
        if adapter.artifact.smoke_command:
            commands.append(adapter.artifact.smoke_command)
        if not commands:
            return BuildResult(ok=True, exit_code=0, build_dir=build_dir, stdout="", stderr="", wall_s=0.0)

        stdouts: list[str] = []
        stderrs: list[str] = []
        for subcmd in commands:
            rc, out_s, err_s, timed_out = _run_with_pg_timeout(
                subcmd, cwd=worktree.resolve(), timeout=adapter.evaluate.timeout
            )
            stdouts.append(out_s)
            stderrs.append(err_s)
            if timed_out:
                return BuildResult(
                    ok=False,
                    exit_code=124,
                    build_dir=build_dir,
                    stdout="\n".join(stdouts),
                    stderr="external build/smoke timed out",
                    wall_s=time.monotonic() - t0,
                )
            if rc != 0:
                return BuildResult(
                    ok=False,
                    exit_code=rc,
                    build_dir=build_dir,
                    stdout="\n".join(stdouts),
                    stderr="\n".join(stderrs),
                    wall_s=time.monotonic() - t0,
                )
        return BuildResult(
            ok=True,
            exit_code=0,
            build_dir=build_dir,
            stdout="\n".join(stdouts),
            stderr="\n".join(stderrs),
            wall_s=time.monotonic() - t0,
        )

    def run_eval(
        self,
        round_id: str,
        worktree: Path,
        adapter: AdapterConfig,
        adapter_dir: Path,
        *,
        split_name: Literal["dev", "holdout"],
        build_dir: Path | None = None,
        subset_ids: list[str] | None = None,
    ) -> EvalRunResult:
        t0 = time.monotonic()
        split_rel = adapter.splits.dev if split_name == "dev" else adapter.splits.holdout
        split_src = (adapter_dir / split_rel).resolve()
        if not split_src.exists():
            return EvalRunResult(
                ok=False,
                reason=f"split file not found: {split_src}",
                report=None,
                exit_code=-1,
                image_digest=adapter.evaluate.image,
                wall_s=time.monotonic() - t0,
            )

        out_dir = self.runs_root / round_id / f"out_{split_name}"
        if out_dir.exists():
            shutil.rmtree(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        score_file = out_dir / "score.json"

        manifest_path = ""
        if adapter.manifest:
            m_src = (adapter_dir / adapter.manifest).resolve()
            if m_src.is_file():
                manifest_path = str(m_src)

        subset_csv = ",".join(subset_ids) if subset_ids else ""
        placeholders = {
            "split": str(split_src),
            "manifest": manifest_path,
            "out": str(score_file),
            "candidate": str(worktree.resolve()),
            "repeats": str(adapter.noise.repeats),
            "split_name": split_name,
            "subset_ids": subset_csv,
        }

        expanded_cmd: list[str] = []
        raw_cmd = list(adapter.evaluate.command)
        idx = 0
        while idx < len(raw_cmd):
            tok = raw_cmd[idx]
            if not manifest_path and tok == "--manifest" and idx + 1 < len(raw_cmd) and raw_cmd[idx + 1] == "{manifest}":
                idx += 2
                continue
            if not subset_csv and tok == "--subset-ids" and idx + 1 < len(raw_cmd) and raw_cmd[idx + 1] == "{subset_ids}":
                idx += 2
                continue
            out_tok = tok
            for k, v in placeholders.items():
                out_tok = out_tok.replace("{" + k + "}", v)
            expanded_cmd.append(out_tok)
            idx += 1

        rc, _out_s, err_s, timed_out = _run_with_pg_timeout(
            expanded_cmd, cwd=adapter_dir.resolve(), timeout=adapter.evaluate.timeout, env=dict(os.environ)
        )
        if timed_out:
            return EvalRunResult(
                ok=False,
                reason=f"external harness timed out after {adapter.evaluate.timeout}s",
                report=None,
                exit_code=124,
                image_digest=adapter.evaluate.image,
                wall_s=time.monotonic() - t0,
            )

        wall_s = time.monotonic() - t0
        if rc != 0:
            return EvalRunResult(
                ok=False,
                reason=f"external harness exited with non-zero exit code {rc}",
                report=None,
                exit_code=rc,
                image_digest=adapter.evaluate.image,
                wall_s=wall_s,
                stderr=err_s,
            )

        if not score_file.is_file():
            return EvalRunResult(
                ok=False,
                reason="external harness did not produce score.json",
                report=None,
                exit_code=rc,
                image_digest=adapter.evaluate.image,
                wall_s=wall_s,
                stderr=err_s,
            )

        try:
            raw = json.loads(score_file.read_text(encoding="utf-8"), parse_constant=_reject_constant)
            report = validate_score_report(
                raw,
                adapter,
                expected_split=split_name,
                expected_repeats=adapter.noise.repeats,
            )
        except Exception as exc:  # noqa: BLE001
            return EvalRunResult(
                ok=False,
                reason=f"score validation failed: {exc}",
                report=None,
                exit_code=rc,
                image_digest=adapter.evaluate.image,
                wall_s=wall_s,
                stderr=err_s,
            )

        probe_traces: dict[str, Any] | None = None
        traces_file = out_dir / "probe_traces.json"
        if traces_file.is_file():
            try:
                parsed_traces = json.loads(traces_file.read_text(encoding="utf-8"))
                if isinstance(parsed_traces, dict):
                    probe_traces = parsed_traces
            except json.JSONDecodeError:
                pass

        return EvalRunResult(
            ok=True,
            reason="ok",
            report=report,
            exit_code=0,
            image_digest=adapter.evaluate.image,
            wall_s=wall_s,
            stderr=err_s,
            probe_traces=probe_traces,
        )

    def cleanup_round_containers(self, round_id: str) -> int:
        return 0
