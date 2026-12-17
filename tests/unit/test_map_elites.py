from __future__ import annotations

import json
from pathlib import Path

import yaml

from rsi.algo import (
    EliteEntry,
    MapElitesAlgo,
    MapElitesArchive,
    load_algo,
)
from rsi.contract import AdapterConfig, EvolveConfig, ScoreReportModel
from rsi.improver import ImproveContext, ImproveResult
from rsi.runner import BuildResult, EvalRunResult
from rsi.scheduler import Scheduler


def test_map_elites_archive_elitism_persistence_and_ring_migration(tmp_path: Path) -> None:
    arch_path = tmp_path / "map_elites_archive.json"
    arch = MapElitesArchive(arch_path, num_islands=2, feature_bins=5)

    e_seed = EliteEntry("seed", "sha0", 0.40, (0, 2), 0, 0, "seed", {"g1": 0.4, "g2": 0.4})
    arch.ensure_seeded(e_seed)
    assert arch.total_occupied_niches() == 2

    # Same niche (0, 2), higher score -> replaces seed on island 0
    admitted, replaced = arch.add(EliteEntry("r-1", "sha1", 0.65, (0, 2), 0, 2, "better", {"g1": 0.65, "g2": 0.65}), 0)
    assert admitted is True and replaced == "seed"

    # Same niche (0, 2), lower score -> rejected
    admitted2, _ = arch.add(EliteEntry("r-2", "sha2", 0.50, (0, 2), 0, 2, "worse", {"g1": 0.5, "g2": 0.5}), 0)
    assert admitted2 is False

    # Different niche (3, 1), lower than global best -> STILL admitted for diversity!
    admitted3, replaced3 = arch.add(EliteEntry("r-3", "sha3", 0.58, (3, 1), 0, 80, "specialist", {"g1": 0.9, "g2": 0.26}), 0)
    assert admitted3 is True and replaced3 is None
    assert len(arch.island_elites(0)) == 2

    # Ring migration copies island 0's best (0.65 at cell (0,2)) to island 1 (beats 0.40!)
    migrated = arch.migrate_ring()
    assert migrated >= 1
    assert any(e.sha == "sha1" for e in arch.island_elites(1))

    # Reload from disk preserves archive
    reloaded = MapElitesArchive(arch_path, num_islands=2, feature_bins=5)
    assert reloaded.total_occupied_niches() == arch.total_occupied_niches()
    assert isinstance(load_algo("map_elites"), MapElitesAlgo)
    cfg = EvolveConfig.model_validate({"adapter": "toy", "algo": "map_elites", "map_elites": {"num_islands": 4}})
    assert cfg.map_elites.num_islands == 4


def test_map_elites_end_to_end_islands_inspirations_and_promotion(tmp_path: Path) -> None:
    ad = tmp_path / "me_ad"
    (ad / "artifact").mkdir(parents=True)
    (ad / "data").mkdir(parents=True)
    (ad / "artifact" / "SYSTEM.md").write_text("g1: 0.40\ng2: 0.40\n", encoding="utf-8")
    (ad / "data" / "dev.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"case_id": "c-1", "group": "g1", "input": {}, "gold": {}}),
                json.dumps({"case_id": "c-2", "group": "g2", "input": {}, "gold": {}}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (ad / "data" / "holdout.jsonl").write_text(
        json.dumps({"case_id": "h-1", "group": "g1", "input": {}, "gold": {}}) + "\n", encoding="utf-8"
    )
    (ad / "adapter.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "me_ad",
                "artifact": {"root": "artifact/", "entry": "artifact/SYSTEM.md"},
                "mutable": ["artifact/SYSTEM.md"],
                "evaluate": {"runner": "external_harness", "image": "wb:v1.0", "command": ["echo", "stub"]},
                "splits": {"dev": "data/dev.jsonl", "holdout": "data/holdout.jsonl"},
                "score": {"primary": "pass_rate", "fields": ["pass_rate"]},
            }
        ),
        encoding="utf-8",
    )
    (ad / "evolve.yaml").write_text(
        yaml.safe_dump(
            {
                "adapter": "me_ad",
                "algo": "map_elites",
                "improver": {"kind": "mock"},
                "budget": {"rounds": 3, "candidates_per_round": 1},
                "map_elites": {"num_islands": 2, "feature_bins": 5, "inspirations": 2, "migration_every": 2, "seed": 7},
                "gate": {
                    "require_strict_improvement": True,
                    "min_delta": 0.05,
                    "no_regression": {"per_sample": False, "tolerance": 0.05},
                    "holdout": {"every": 1, "accept_if": ">= champion - 0.01"},
                },
            }
        ),
        encoding="utf-8",
    )

    prompts_seen: list[str] = []

    class _MapElitesImprover:
        def improve(self, ctx: ImproveContext) -> ImproveResult:
            prompts_seen.append(ctx.prompt_override or "")
            if ctx.round_id == "r-0001":
                # Island 0: promotes globally to 0.70
                (ctx.worktree / "SYSTEM.md").write_text("g1: 0.70\ng2: 0.70\n", encoding="utf-8")
            elif ctx.round_id == "r-0002":
                # Island 1: specialist (0.95 / 0.25 -> avg 0.60, below global 0.70, admitted to its own niche!)
                (ctx.worktree / "SYSTEM.md").write_text("g1: 0.95\ng2: 0.25\n# extra lines\n" * 12, encoding="utf-8")
            else:
                # Island 0 again: combines inspirations to reach 0.90
                (ctx.worktree / "SYSTEM.md").write_text("g1: 0.90\ng2: 0.90\n", encoding="utf-8")
            return ImproveResult(status="ok", summary=f"step {ctx.round_id}", agent="mock", version="1", usd=0.01, tokens=30, wall_s=0.01)

    class _Runner:
        def cleanup_round_containers(self, round_id: str) -> int:
            return 0

        def run_build(self, round_id: str, worktree: Path, adapter: AdapterConfig) -> BuildResult:
            return BuildResult(ok=True, exit_code=0, build_dir=None, stdout="", stderr="", wall_s=0.01)

        def run_eval(self, round_id: str, worktree: Path, adapter: AdapterConfig, adapter_dir: Path, *, split_name: str, build_dir=None, subset_ids=None) -> EvalRunResult:
            g1, g2 = 0.4, 0.4
            for line in (worktree / "SYSTEM.md").read_text(encoding="utf-8").splitlines():
                if line.startswith("g1:"):
                    g1 = float(line.split(":", 1)[1].strip())
                elif line.startswith("g2:"):
                    g2 = float(line.split(":", 1)[1].strip())
            avg = (g1 + g2) / 2.0
            if split_name == "dev":
                cases = [
                    {"case_id": "c-1", "group": "g1", "weight": 1.0, "scores": {"pass_rate": g1}, "failures": [], "repeat_count": 1},
                    {"case_id": "c-2", "group": "g2", "weight": 1.0, "scores": {"pass_rate": g2}, "failures": [], "repeat_count": 1},
                ]
            else:
                cases = [{"case_id": "h-1", "group": "g1", "weight": 1.0, "scores": {"pass_rate": avg}, "failures": [], "repeat_count": 1}]
            rep = ScoreReportModel.model_validate(
                {"schema_version": "1", "split": split_name, "repeats": 1, "scores": {"pass_rate": avg}, "repeat_scores": [{"pass_rate": avg}], "sigma": {"pass_rate": 0.0}, "cases": cases}
            )
            return EvalRunResult(ok=True, exit_code=0, report=rep, reason="ok", image_digest="wb:v1.0", wall_s=0.01)

    sched = Scheduler(ad, runner=_Runner(), improver=_MapElitesImprover())
    recs = sched.run_rounds(rounds=3)
    assert [r.gate.decision for r in recs] == ["promote", "reject", "promote"]
    assert recs[2].scores["dev"]["pass_rate"] == 0.90
    # Round 3 prompt must include cross-niche inspiration elites!
    assert "Inspiration Elites" in prompts_seen[2]
    assert (ad / ".rsi" / "map_elites_archive.json").is_file()
