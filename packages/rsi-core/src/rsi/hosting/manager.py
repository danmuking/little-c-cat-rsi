from __future__ import annotations

import json
import os
import subprocess
import sys
import tarfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rsi.contract import load_adapter
from rsi.hitl import InterventionStore
from rsi.ledger import LedgerStore


class HostingManager:
    """Hosts verified RSI champion releases with instant rollback and live invocation."""

    def __init__(self, adapter_dir: Path, *, state_dir: Path | None = None) -> None:
        self.adapter_dir = adapter_dir.resolve()
        self.adapter = load_adapter(self.adapter_dir / "adapter.yaml")
        self.state_dir = (state_dir or (self.adapter_dir / ".rsi")).resolve()
        self.hosted_dir = self.state_dir / "hosted"
        self.releases_dir = self.hosted_dir / "releases"
        self.registry_path = self.hosted_dir / "releases.json"

    def _load_registry(self) -> dict[str, Any]:
        if not self.registry_path.is_file():
            return {"active_release": None, "releases": []}
        try:
            data = json.loads(self.registry_path.read_text(encoding="utf-8"))
            return {
                "active_release": data.get("active_release"),
                "releases": list(data.get("releases", [])),
            }
        except json.JSONDecodeError:
            return {"active_release": None, "releases": []}

    def _save_registry(self, data: dict[str, Any]) -> None:
        self.hosted_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.registry_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.registry_path)

    def _extract_snapshot(self, ref: str, dest: Path) -> None:
        bare = self.state_dir / "artifact.git"
        dest.mkdir(parents=True, exist_ok=True)
        tar_path = dest.parent / ".release.tar"
        try:
            subprocess.run(
                ["git", "--git-dir", str(bare), "archive", "--format=tar", "-o", str(tar_path), ref],
                check=True,
                capture_output=True,
            )
            with tarfile.open(tar_path, "r") as tf:
                tf.extractall(dest, filter="data")
        finally:
            if tar_path.exists():
                tar_path.unlink()

    def list_releases(self) -> dict[str, Any]:
        reg = self._load_registry()
        active = reg["active_release"]
        out = []
        for r in reversed(reg["releases"]):
            item = dict(r)
            item["active"] = item.get("release_id") == active
            out.append(item)
        return {"adapter": self.adapter.name, "active_release": active, "releases": out}

    def get_active_release(self) -> dict[str, Any] | None:
        reg = self._load_registry()
        active_id = reg["active_release"]
        if not active_id:
            return None
        return next((r for r in reg["releases"] if r.get("release_id") == active_id), None)

    def publish(
        self,
        *,
        round_id: str | None = None,
        require_holdout: bool = True,
        note: str = "",
    ) -> dict[str, Any]:
        """Publish a verified champion (or specific round) as an immutable hosted release."""
        store = LedgerStore(self.state_dir)
        store.reconcile()
        hitl = InterventionStore(self.state_dir)

        if round_id is not None:
            rec = store.get_record(round_id)
            if rec is None:
                raise ValueError(f"round {round_id!r} not found in ledger")
            target_round = rec.round
            target_sha = rec.diff.sha
        else:
            target_round, target_sha = store.replay_champion(vetoed_rounds=hitl.vetoed_round_ids())
            if not target_round or not target_sha:
                raise RuntimeError("no verified champion found; run 'rsi baseline' or 'rsi run' first")
            rec = store.get_record(target_round)

        primary = self.adapter.score.primary
        ho_score = rec.scores.get("holdout", {}).get(primary) if rec else None
        if require_holdout and (ho_score is None or (rec and rec.gate.decision not in ("promote", "baseline"))):
            raise ValueError(
                f"round {target_round!r} has not passed holdout verification (decision={rec.gate.decision if rec else None})"
            )

        reg = self._load_registry()
        rel_num = len(reg["releases"]) + 1
        release_id = f"rel-{rel_num:03d}"
        art_dest = self.releases_dir / release_id / "artifact"
        self._extract_snapshot(target_sha, art_dest)

        entry_rel = self.adapter.artifact.entry
        root_prefix = self.adapter.artifact.root.rstrip("/") + "/"
        if entry_rel.startswith(root_prefix):
            entry_rel = entry_rel[len(root_prefix) :]

        rel_obj = {
            "release_id": release_id,
            "adapter": self.adapter.name,
            "round_id": target_round,
            "sha": target_sha[:7],
            "full_sha": target_sha,
            "entry_rel": entry_rel,
            "artifact_dir": str(art_dest),
            "scores": rec.scores if rec else {},
            "note": note.strip(),
            "published_at": datetime.now(timezone.utc).isoformat(),
        }
        reg["releases"].append(rel_obj)
        reg["active_release"] = release_id
        self._save_registry(reg)
        return {**rel_obj, "active": True}

    def rollback(self, release_id: str) -> dict[str, Any]:
        """Instantaneously switch active hosted release to a previous release_id."""
        reg = self._load_registry()
        target = next((r for r in reg["releases"] if r.get("release_id") == release_id), None)
        if target is None:
            raise ValueError(f"release {release_id!r} not found")
        reg["active_release"] = release_id
        self._save_registry(reg)
        return {**target, "active": True}

    def invoke(
        self,
        input_data: Any,
        *,
        release_id: str | None = None,
        timeout_s: int = 30,
    ) -> dict[str, Any]:
        """Invoke the active (or specified) hosted release on user input."""
        reg = self._load_registry()
        target_id = release_id or reg["active_release"]
        if not target_id:
            raise RuntimeError("no active hosted release; publish a champion first")
        rel = next((r for r in reg["releases"] if r.get("release_id") == target_id), None)
        if rel is None:
            raise ValueError(f"release {target_id!r} not found")

        art_dir = Path(rel["artifact_dir"])
        entry_path = art_dir / rel["entry_rel"]
        if not entry_path.is_file():
            raise FileNotFoundError(f"hosted entry file missing: {entry_path}")

        t0 = time.monotonic()

        # Mode 1: Executable Python artifact
        if entry_path.suffix == ".py":
            stdin_text = input_data if isinstance(input_data, str) else json.dumps(input_data, ensure_ascii=False)
            proc = subprocess.run(
                [sys.executable, str(entry_path)],
                input=stdin_text,
                capture_output=True,
                text=True,
                cwd=str(art_dir),
                timeout=timeout_s,
                check=False,
            )
            elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
            return {
                "ok": proc.returncode == 0,
                "mode": "code",
                "release_id": rel["release_id"],
                "round_id": rel["round_id"],
                "sha": rel["sha"],
                "output": proc.stdout.strip(),
                "stderr": proc.stderr.strip() if proc.returncode != 0 else "",
                "latency_ms": elapsed_ms,
            }

        # Mode 2: Evolved Prompt / System Instruction artifact (.md / .txt)
        system_prompt = entry_path.read_text(encoding="utf-8")
        user_msg = input_data if isinstance(input_data, str) else json.dumps(input_data, ensure_ascii=False)

        base_url = os.environ.get("MODEL_BASE_URL", "").rstrip("/")
        api_key = os.environ.get("MODEL_API_KEY", "")
        model = os.environ.get("MODEL_NAME", "gpt-4o-mini")

        if base_url and api_key:
            endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
            req_body = json.dumps(
                {
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_msg},
                    ],
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                endpoint,
                data=req_body,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
                method="POST",
            )
            opener = (
                urllib.request.build_opener(urllib.request.ProxyHandler({}))
                if ("127.0.0.1" in endpoint or "localhost" in endpoint)
                else urllib.request.build_opener()
            )
            try:
                with opener.open(req, timeout=timeout_s) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                content = payload["choices"][0]["message"]["content"]
                elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
                return {
                    "ok": True,
                    "mode": "llm_prompt",
                    "release_id": rel["release_id"],
                    "round_id": rel["round_id"],
                    "sha": rel["sha"],
                    "model": model,
                    "output": content,
                    "latency_ms": elapsed_ms,
                }
            except Exception as exc:  # noqa: BLE001
                elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
                return {
                    "ok": False,
                    "mode": "llm_prompt",
                    "release_id": rel["release_id"],
                    "round_id": rel["round_id"],
                    "sha": rel["sha"],
                    "output": "",
                    "stderr": str(exc),
                    "latency_ms": elapsed_ms,
                }

        # Offline preview fallback when MODEL_BASE_URL/MODEL_API_KEY are not set
        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
        return {
            "ok": True,
            "mode": "prompt_preview",
            "release_id": rel["release_id"],
            "round_id": rel["round_id"],
            "sha": rel["sha"],
            "output": f"[Prompt Preview — set MODEL_BASE_URL & MODEL_API_KEY for live LLM inference]\n\n--- System Prompt ({rel['release_id']} / {rel['round_id']}) ---\n{system_prompt.strip()}\n\n--- User Input ---\n{user_msg}",
            "latency_ms": elapsed_ms,
        }
