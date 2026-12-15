from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from rsi.contract import AdapterConfig, ScoreReportModel, validate_score_report


@dataclass(frozen=True)
class BuildResult:
    ok: bool
    exit_code: int
    build_dir: Path
    stdout: str
    stderr: str
    wall_s: float


@dataclass(frozen=True)
class EvalRunResult:
    ok: bool
    reason: str
    report: ScoreReportModel | None
    exit_code: int
    image_digest: str
    wall_s: float
    stderr: str = ""
    probe_traces: dict[str, Any] | None = None


class DockerRunner:
    """Executes build/smoke and evaluation workloads in networkless, read-only Docker containers."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir.resolve()
        self.staging_root = self.state_dir / "staging"
        self.runs_root = self.state_dir / "runs"

    def resolve_image_digest(self, image: str) -> str:
        proc = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"failed to inspect docker image '{image}': {proc.stderr.strip()}")
        return proc.stdout.strip()

    def _base_docker_args(self, round_id: str, adapter: AdapterConfig) -> list[str]:
        return [
            "docker",
            "run",
            "--rm",
            "--label",
            f"rsi.round={round_id}",
            "--network",
            adapter.evaluate.network,
            "--read-only",
            "--security-opt",
            "no-new-privileges",
            "--cpus",
            str(adapter.evaluate.cpus),
            "--memory",
            adapter.evaluate.memory,
            "--pids-limit",
            str(adapter.evaluate.pids_limit),
            "--tmpfs",
            "/tmp:rw,nosuid,size=256m",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
            "-e",
            "PYTHONPYCACHEPREFIX=/tmp/pycache",
        ]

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
        os.chmod(build_dir, 0o777)

        commands: list[list[str]] = []
        if adapter.artifact.build_command:
            commands.append(adapter.artifact.build_command)
        if adapter.artifact.smoke_command:
            commands.append(adapter.artifact.smoke_command)

        if not commands:
            return BuildResult(ok=True, exit_code=0, build_dir=build_dir, stdout="", stderr="", wall_s=0.0)

        image = adapter.artifact.build_image or adapter.evaluate.image
        stdouts: list[str] = []
        stderrs: list[str] = []

        for subcmd in commands:
            cmd = [
                *self._base_docker_args(round_id, adapter),
                "--user",
                "65534:65534",
                "--cap-drop",
                "ALL",
                "-v",
                f"{worktree.resolve()}:/workspace/candidate:ro",
                "-v",
                f"{build_dir}:/build:rw",
                "-w",
                "/workspace/candidate",
                image,
                *subcmd,
            ]
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=adapter.evaluate.timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                self.cleanup_round_containers(round_id)
                return BuildResult(
                    ok=False,
                    exit_code=124,
                    build_dir=build_dir,
                    stdout="\n".join(stdouts),
                    stderr="build/smoke timed out",
                    wall_s=time.monotonic() - t0,
                )

            stdouts.append(proc.stdout)
            stderrs.append(proc.stderr)
            if proc.returncode != 0:
                return BuildResult(
                    ok=False,
                    exit_code=proc.returncode,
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
        image_digest = self.resolve_image_digest(adapter.evaluate.image)

        split_rel = adapter.splits.dev if split_name == "dev" else adapter.splits.holdout
        split_src = (adapter_dir / split_rel).resolve()
        if not split_src.exists():
            return EvalRunResult(
                ok=False,
                reason=f"split file not found: {split_src}",
                report=None,
                exit_code=-1,
                image_digest=image_digest,
                wall_s=time.monotonic() - t0,
            )

        run_token = f"{round_id}-{split_name}-{uuid.uuid4().hex[:8]}"
        stage_dir = self.staging_root / run_token
        out_dir = self.runs_root / round_id / f"out_{split_name}"
        if out_dir.exists():
            shutil.rmtree(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(out_dir, 0o700)

        stage_dir.mkdir(parents=True, exist_ok=True)
        try:
            staged_split = stage_dir / "split.jsonl"
            shutil.copyfile(split_src, staged_split)
            os.chmod(staged_split, 0o600)

            manifest_container_path = ""
            if adapter.manifest:
                manifest_src = (adapter_dir / adapter.manifest).resolve()
                if manifest_src.exists():
                    staged_manifest = stage_dir / "cases.jsonl"
                    shutil.copyfile(manifest_src, staged_manifest)
                    os.chmod(staged_manifest, 0o600)
                    manifest_container_path = "/data/split/cases.jsonl"
            os.chmod(stage_dir, 0o700)

            subset_csv = ",".join(subset_ids) if subset_ids else ""
            placeholders = {
                "split": "/data/split/split.jsonl",
                "manifest": manifest_container_path,
                "out": "/out/score.json",
                "candidate": "/workspace/candidate",
                "repeats": str(adapter.noise.repeats),
                "split_name": split_name,
                "subset_ids": subset_csv,
            }
            expanded_cmd: list[str] = []
            raw_cmd = list(adapter.evaluate.command)
            idx = 0
            while idx < len(raw_cmd):
                tok = raw_cmd[idx]
                if (
                    not manifest_container_path
                    and tok == "--manifest"
                    and idx + 1 < len(raw_cmd)
                    and raw_cmd[idx + 1] == "{manifest}"
                ):
                    idx += 2
                    continue
                if (
                    not subset_csv
                    and tok == "--subset-ids"
                    and idx + 1 < len(raw_cmd)
                    and raw_cmd[idx + 1] == "{subset_ids}"
                ):
                    idx += 2
                    continue
                out_tok = tok
                for k, v in placeholders.items():
                    out_tok = out_tok.replace("{" + k + "}", v)
                expanded_cmd.append(out_tok)
                idx += 1

            cmd = [
                *self._base_docker_args(round_id, adapter),
                "--cap-drop",
                "ALL",
                "--cap-add",
                "SETUID",
                "--cap-add",
                "SETGID",
                "--cap-add",
                "DAC_READ_SEARCH",
                "--cap-add",
                "DAC_OVERRIDE",
                "-v",
                f"{worktree.resolve()}:/workspace/candidate:ro",
                "-v",
                f"{stage_dir}:/data/split:ro",
                "-v",
                f"{out_dir}:/out:rw",
            ]
            if build_dir is not None and build_dir.exists():
                cmd.extend(["-v", f"{build_dir.resolve()}:/build:ro"])
            cmd.append(adapter.evaluate.image)
            cmd.extend(expanded_cmd)

            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=adapter.evaluate.timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                self.cleanup_round_containers(round_id)
                return EvalRunResult(
                    ok=False,
                    reason=f"eval container timed out after {adapter.evaluate.timeout}s",
                    report=None,
                    exit_code=124,
                    image_digest=image_digest,
                    wall_s=time.monotonic() - t0,
                )

            wall_s = time.monotonic() - t0
            if proc.returncode != 0:
                return EvalRunResult(
                    ok=False,
                    reason=f"eval container exited with non-zero exit code {proc.returncode}",
                    report=None,
                    exit_code=proc.returncode,
                    image_digest=image_digest,
                    wall_s=wall_s,
                    stderr=proc.stderr,
                )

            score_file = out_dir / "score.json"
            if not score_file.exists():
                return EvalRunResult(
                    ok=False,
                    reason="eval container did not produce /out/score.json",
                    report=None,
                    exit_code=proc.returncode,
                    image_digest=image_digest,
                    wall_s=wall_s,
                    stderr=proc.stderr,
                )

            def _reject_constant(val: str) -> None:
                raise ValueError(f"non-finite JSON constant rejected: {val}")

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
                    exit_code=proc.returncode,
                    image_digest=image_digest,
                    wall_s=wall_s,
                    stderr=proc.stderr,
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
                image_digest=image_digest,
                wall_s=wall_s,
                stderr=proc.stderr,
                probe_traces=probe_traces,
            )
        finally:
            if stage_dir.exists():
                os.chmod(stage_dir, 0o700)
                shutil.rmtree(stage_dir, ignore_errors=True)

    def cleanup_round_containers(self, round_id: str) -> int:
        proc = subprocess.run(
            ["docker", "ps", "-a", "--filter", "label=rsi.round", "--format", "{{.ID}}\t{{.Label \"rsi.round\"}}"],
            capture_output=True,
            text=True,
            check=False,
        )
        prefix = f"{round_id}-"
        ids: list[str] = []
        for line in proc.stdout.splitlines():
            parts = line.split("\t", 1)
            if len(parts) == 2:
                cid, lbl = parts[0].strip(), parts[1].strip()
                if cid and (lbl == round_id or lbl.startswith(prefix)):
                    ids.append(cid)
        if ids:
            subprocess.run(["docker", "rm", "-f", *ids], capture_output=True, check=False)
        return len(ids)
