from __future__ import annotations

import json
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rsi.contract import ScoreReportModel, load_adapter
from rsi.deliver.regression import RegressionReport, compare_score_reports, render_regression_markdown
from rsi.ledger import LedgerStore


@dataclass(frozen=True)
class ExportResult:
    out_dir: Path
    round_id: str
    sha: str
    patch_path: Path
    artifact_dir: Path
    pr_description_path: Path
    manifest_path: Path
    regression_report_path: Path | None


def get_round_diff(state_dir: Path, from_ref: str, to_ref: str) -> str:
    """Return unified git diff between two refs in .rsi/artifact.git."""
    bare = (state_dir / "artifact.git").resolve()
    if not bare.exists():
        return ""
    proc = subprocess.run(
        ["git", "--git-dir", str(bare), "diff", f"{from_ref}..{to_ref}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout if proc.returncode == 0 else ""


def _extract_git_snapshot(bare_repo: Path, ref: str, dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    tar_path = dest_dir.parent / ".snapshot.tar"
    try:
        subprocess.run(
            ["git", "--git-dir", str(bare_repo), "archive", "--format=tar", "-o", str(tar_path), ref],
            check=True,
            capture_output=True,
        )
        with tarfile.open(tar_path, "r") as tf:
            tf.extractall(dest_dir, filter="data")
    finally:
        if tar_path.exists():
            tar_path.unlink()


def export_deliverable(
    adapter_dir: Path,
    out_dir: Path,
    *,
    state_dir: Path | None = None,
    round_id: str | None = None,
) -> ExportResult:
    """Export a rollout-ready deliverable bundle: artifact/, candidate.patch, REGRESSION_REPORT.md, PR_DESCRIPTION.md, manifest.json."""
    ad_dir = adapter_dir.resolve()
    adapter = load_adapter(ad_dir / "adapter.yaml")
    st = (state_dir or (ad_dir / ".rsi")).resolve()
    store = LedgerStore(st)
    store.reconcile()

    if round_id is not None:
        rec = store.get_record(round_id)
        if rec is None:
            raise ValueError(f"round {round_id!r} not found in ledger")
        target_round = rec.round
        target_sha = rec.diff.sha
    else:
        target_round, target_sha = store.replay_champion()
        if not target_round or not target_sha:
            raise RuntimeError("no champion found in ledger; run 'rsi baseline' / 'rsi run' first")
        rec = store.get_record(target_round)

    out = out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    bare_repo = st / "artifact.git"

    # 1. Artifact snapshot
    art_out = out / "artifact"
    if bare_repo.exists() and target_sha:
        _extract_git_snapshot(bare_repo, target_sha, art_out)

    # 2. Unified patch (seed..target)
    patch_text = get_round_diff(st, "seed", target_sha) if target_sha else ""
    patch_path = out / "candidate.patch"
    patch_path.write_text(patch_text, encoding="utf-8")

    # 3. Case-level regression report (if seed & champion reports exist)
    primary = adapter.score.primary
    seed_dev_p = st / "seed_dev_score.json"
    champ_dev_p = st / "champion_dev_score.json"
    seed_ho_p = st / "seed_holdout_score.json"
    champ_ho_p = st / "champion_holdout_score.json"

    dev_reg: RegressionReport | None = None
    ho_reg: RegressionReport | None = None
    reg_md_path: Path | None = None

    if seed_dev_p.is_file() and champ_dev_p.is_file():
        seed_dev = ScoreReportModel.model_validate_json(seed_dev_p.read_text(encoding="utf-8"))
        champ_dev = ScoreReportModel.model_validate_json(champ_dev_p.read_text(encoding="utf-8"))
        dev_reg = compare_score_reports(seed_dev, champ_dev, primary=primary)
        if seed_ho_p.is_file() and champ_ho_p.is_file():
            seed_ho = ScoreReportModel.model_validate_json(seed_ho_p.read_text(encoding="utf-8"))
            champ_ho = ScoreReportModel.model_validate_json(champ_ho_p.read_text(encoding="utf-8"))
            ho_reg = compare_score_reports(seed_ho, champ_ho, primary=primary)
        reg_md_path = out / "REGRESSION_REPORT.md"
        reg_md_path.write_text(render_regression_markdown(dev_reg, ho_reg), encoding="utf-8")
        (out / "regression.json").write_text(
            json.dumps(
                {"dev": dev_reg.to_dict(), "holdout": ho_reg.to_dict() if ho_reg else None},
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )

    # 4. PR description (ready for gh pr create --body-file PR_DESCRIPTION.md)
    dev_score = rec.scores.get("dev", {}).get(primary) if rec else None
    ho_score = rec.scores.get("holdout", {}).get(primary) if rec else None
    holdout_verified = ho_score is not None and (rec is not None and rec.gate.decision in ("promote", "baseline"))

    pr_lines = [
        f"# RSI Rollout: `{adapter.name}` ({target_round} @ `{target_sha[:7]}`)",
        "",
        "## Metrics & Verification",
        "",
        f"- **Adapter**: `{adapter.name}` (primary metric: `{primary}`)",
        f"- **Champion Round**: `{target_round}` (`{target_sha[:7]}`)",
        f"- **Dev Score**: `{dev_score:.4f}`" if dev_score is not None else "- **Dev Score**: `—`",
        f"- **Holdout Score**: `{ho_score:.4f}` ({'VERIFIED' if holdout_verified else 'UNVERIFIED'})" if ho_score is not None else "- **Holdout Score**: `—`",
        f"- **Total Spend**: `${store.total_cost_usd():.4f}` USD",
    ]
    if dev_reg is not None:
        pr_lines.extend(
            [
                "",
                "## Case-Level Impact (vs Baseline)",
                "",
                f"- **Fixed cases**: `{dev_reg.fixed}`",
                f"- **Regressed cases**: `{dev_reg.regressed}`",
                f"- **Delta ({primary})**: `{dev_reg.delta:+.4f}`",
                "- Full breakdown attached in `REGRESSION_REPORT.md`.",
            ]
        )
    pr_lines.extend(
        [
            "",
            "## Rollout Checklist",
            "",
            "- [x] Passed dev strict improvement & hard constraints gate",
            f"- [{'x' if holdout_verified else ' '}] Passed isolated holdout generalization check",
            "- [ ] Review `candidate.patch` and `REGRESSION_REPORT.md`",
            "- [ ] Deploy to canary / A/B traffic slice",
        ]
    )
    pr_path = out / "PR_DESCRIPTION.md"
    pr_path.write_text("\n".join(pr_lines) + "\n", encoding="utf-8")

    # 5. Machine-readable manifest for CI/CD / canary pipelines
    manifest: dict[str, Any] = {
        "adapter": adapter.name,
        "primary_metric": primary,
        "round": target_round,
        "sha": target_sha,
        "decision": rec.gate.decision if rec else None,
        "holdout_verified": holdout_verified,
        "scores": rec.scores if rec else {},
        "eval_image": rec.eval_image if rec else adapter.evaluate.image,
        "eval_image_digest": rec.eval_image_digest if rec else "",
        "total_cost_usd": round(store.total_cost_usd(), 6),
        "regression_summary": {
            "dev_fixed": dev_reg.fixed,
            "dev_regressed": dev_reg.regressed,
            "dev_delta": dev_reg.delta,
        }
        if dev_reg
        else None,
    }
    manifest_path = out / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return ExportResult(
        out_dir=out,
        round_id=target_round,
        sha=target_sha,
        patch_path=patch_path,
        artifact_dir=art_out,
        pr_description_path=pr_path,
        manifest_path=manifest_path,
        regression_report_path=reg_md_path,
    )
