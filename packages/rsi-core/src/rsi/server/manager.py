from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rsi.contract import load_adapter, load_evolve


def discover_adapters(search_roots: list[Path], current: Path) -> list[dict[str, Any]]:
    """Find all valid adapter directories (containing adapter.yaml and evolve.yaml)."""
    found: dict[Path, dict[str, Any]] = {}
    candidates: list[Path] = [current.resolve()]
    for root in search_roots:
        if not root.is_dir():
            continue
        for ad_yaml in root.rglob("adapter.yaml"):
            # Skip hidden .rsi or node_modules or .git directories
            parts = ad_yaml.parts
            if any(p.startswith(".") or p in ("node_modules", "__pycache__", "dist") for p in parts):
                continue
            parent = ad_yaml.parent.resolve()
            if (parent / "evolve.yaml").is_file():
                candidates.append(parent)

    for ad_dir in candidates:
        if ad_dir in found:
            continue
        try:
            ad = load_adapter(ad_dir / "adapter.yaml")
            ev = load_evolve(ad_dir / "evolve.yaml")
        except Exception:  # noqa: BLE001
            continue
        found[ad_dir] = {
            "name": ad.name,
            "path": str(ad_dir),
            "algo": ev.algo,
            "primary_metric": ad.score.primary,
            "active": ad_dir == current.resolve(),
        }

    return sorted(found.values(), key=lambda x: (not x["active"], x["name"]))


@dataclass
class JobSnapshot:
    running: bool
    kind: str | None
    adapter: str | None
    pid: int | None
    started_at: str | None
    finished_at: str | None
    exit_code: int | None
    logs: list[str]


class RunJobManager:
    """Manages at most one active background rsi CLI job (baseline or run) per server."""

    def __init__(self, max_log_lines: int = 200) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._kind: str | None = None
        self._adapter: str | None = None
        self._started_at: str | None = None
        self._finished_at: str | None = None
        self._exit_code: int | None = None
        self._logs: deque[str] = deque(maxlen=max_log_lines)

    def _is_running_unlocked(self) -> bool:
        if self._proc is None:
            return False
        rc = self._proc.poll()
        if rc is not None:
            if self._exit_code is None:
                self._exit_code = rc
                self._finished_at = datetime.now(timezone.utc).isoformat()
            return False
        return True

    def is_running(self) -> bool:
        with self._lock:
            return self._is_running_unlocked()

    def _status_unlocked(self) -> dict[str, Any]:
        running = self._is_running_unlocked()
        return {
            "running": running,
            "kind": self._kind,
            "adapter": self._adapter,
            "pid": self._proc.pid if (self._proc and running) else None,
            "started_at": self._started_at,
            "finished_at": self._finished_at,
            "exit_code": self._exit_code,
            "logs": list(self._logs),
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return self._status_unlocked()

    def start(
        self,
        *,
        kind: str,
        adapter_dir: Path,
        state_dir: Path | None = None,
        extra_args: list[str] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if self._is_running_unlocked():
                raise RuntimeError(f"a job ({self._kind}) is already running (pid={self._proc.pid if self._proc else None})")

            cmd = [
                sys.executable,
                "-c",
                "from rsi.cli import app; app()",
                kind,
                "--adapter",
                str(adapter_dir.resolve()),
            ]
            if state_dir is not None:
                cmd.extend(["--state-dir", str(state_dir.resolve())])
            if extra_args:
                cmd.extend(extra_args)

            self._logs.clear()
            self._kind = kind
            self._adapter = adapter_dir.name
            self._started_at = datetime.now(timezone.utc).isoformat()
            self._finished_at = None
            self._exit_code = None

            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                start_new_session=True,
                env=os.environ.copy(),
            )
            self._proc = proc

            def _reader(p: subprocess.Popen[str]) -> None:
                assert p.stdout is not None
                for raw in p.stdout:
                    line = raw.rstrip("\r\n")
                    if line:
                        with self._lock:
                            self._logs.append(line)
                rc = p.wait()
                with self._lock:
                    if self._proc is p:
                        self._exit_code = rc
                        self._finished_at = datetime.now(timezone.utc).isoformat()

            threading.Thread(target=_reader, args=(proc,), daemon=True).start()
            return {
                "running": True,
                "kind": self._kind,
                "adapter": self._adapter,
                "pid": proc.pid,
                "started_at": self._started_at,
                "finished_at": None,
                "exit_code": None,
                "logs": list(self._logs),
            }

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if not self._is_running_unlocked() or self._proc is None:
                return self._status_unlocked()
            proc = self._proc
            self._logs.append("[web-control] stopping background job...")

        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.1)
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=2.0)

        with self._lock:
            self._exit_code = proc.returncode
            self._finished_at = datetime.now(timezone.utc).isoformat()
        return self.status()
