from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
from typing import Optional

import typer
import yaml

from rsi.contract import CostInfo, GateDecision, LedgerRecord, export_json_schemas, load_adapter, load_evolve, load_security_policy
from rsi.deliver import export_deliverable
from rsi.feedback import FeedbackStore
from rsi.hitl import InterventionStore
from rsi.hosting import HostingManager
from rsi.ledger import LedgerStore
from rsi.mcp import RsiMcpServer
from rsi.onboard import onboard_from_badcases
from rsi.roles import Overseer
from rsi.scheduler import Scheduler
from rsi.versions import ArtifactRepo

app = typer.Typer(name="rsi", help="Business-agnostic RSI control plane CLI.", no_args_is_help=True)


@app.command("new-adapter")
def new_adapter(
    path: Path = typer.Argument(..., help="Directory to create the adapter skeleton in"),
) -> None:
    """Create a minimal adapter skeleton (adapter.yaml, evolve.yaml, artifact/, eval/, data/)."""
    name = path.name.lower().replace("-", "_")
    (path / "artifact").mkdir(parents=True, exist_ok=True)
    (path / "eval").mkdir(parents=True, exist_ok=True)
    (path / "data" / "sealed").mkdir(parents=True, exist_ok=True)

    (path / "artifact" / "main.py").write_text("print('{}')\n", encoding="utf-8")
    (path / "data" / "dev.jsonl").write_text(
        json.dumps({"case_id": "c-001", "group": "default", "input": {}, "gold": {}}) + "\n",
        encoding="utf-8",
    )
    (path / "data" / "holdout.jsonl").write_text(
        json.dumps({"case_id": "h-001", "group": "default", "input": {}, "gold": {}}) + "\n",
        encoding="utf-8",
    )
    (path / "data" / "cases.jsonl").write_text(
        json.dumps({"case_id": "c-001", "group": "default", "weight": 1.0}) + "\n",
        encoding="utf-8",
    )
    (path / "adapter.yaml").write_text(
        yaml.safe_dump(
            {
                "name": name,
                "artifact": {"root": "artifact/", "entry": "artifact/main.py"},
                "mutable": ["artifact/main.py"],
                "evaluate": {
                    "image": f"rsi-eval-{name}:2026.12.13",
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
                    "timeout": 300,
                },
                "splits": {"dev": "data/dev.jsonl", "holdout": "data/holdout.jsonl"},
                "manifest": "data/cases.jsonl",
                "score": {"primary": "score", "fields": ["score"]},
                "noise": {"repeats": 1, "sigma": 0.005},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (path / "evolve.yaml").write_text(
        yaml.safe_dump(
            {
                "adapter": name,
                "algo": "hill_climb",
                "improver": {"kind": "antigravity", "timeout": 300},
                "budget": {"rounds": 20, "candidates_per_round": 1, "max_cost_usd": 50.0},
                "gate": {
                    "require_strict_improvement": True,
                    "min_delta": 0.015,
                    "no_regression": {"per_sample": True, "tolerance": 0.02},
                    "holdout": {"every": 1, "accept_if": ">= champion - 0.003"},
                },
                "sealed": {"report_only": True},
                "memory": {
                    "ace": {
                        "enabled": True,
                        "max_active_bullets": 48,
                        "max_context_chars": 4000,
                        "dedup_similarity": 0.82,
                        "prune_min_utility": 0.25,
                        "reflector": "deterministic",
                    }
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    typer.echo(f"created adapter skeleton at {path}")


@app.command("init")
def init_cmd(
    adapter: Path = typer.Option(..., "--adapter", help="Path to adapter directory"),
    state_dir: Optional[Path] = typer.Option(None, "--state-dir", help="Optional state directory"),
) -> None:
    """Initialize managed artifact git repo and ledger for an adapter."""
    cfg = load_adapter(adapter / "adapter.yaml")
    st = (state_dir or (adapter / ".rsi")).resolve()
    repo = ArtifactRepo(state_dir=st, artifact_source=(adapter / cfg.artifact.root).resolve())
    seed_sha = repo.ensure_initialized()
    LedgerStore(st)
    typer.echo(f"initialized {cfg.name} (seed={seed_sha[:7]}, state={st})")


@app.command("validate")
def validate_cmd(
    adapter: Path = typer.Option(..., "--adapter", help="Path to adapter directory"),
    policy: Optional[Path] = typer.Option(None, "--policy", help="Optional global security policy YAML"),
    export_schemas: Optional[Path] = typer.Option(None, "--export-schemas", help="Optional dir to write JSON Schemas"),
) -> None:
    """Validate adapter.yaml, evolve.yaml, and optional global policy.yaml contracts."""
    ad = load_adapter(adapter / "adapter.yaml")
    ev = load_evolve(adapter / "evolve.yaml")
    if policy is not None:
        load_security_policy(policy)
    if export_schemas is not None:
        export_json_schemas(export_schemas)
    typer.echo(f"ok  adapter={ad.name}  algo={ev.algo}  primary={ad.score.primary}")


@app.command("baseline")
def baseline_cmd(
    adapter: Path = typer.Option(..., "--adapter", help="Path to adapter directory"),
    state_dir: Optional[Path] = typer.Option(None, "--state-dir", help="Optional state directory"),
) -> None:
    """Run baseline evaluation without invoking the improver."""
    sched = Scheduler(adapter, state_dir=state_dir)
    rec = sched.run_baseline()
    primary = sched.adapter.score.primary
    dev_s = rec.scores.get("dev", {}).get(primary, 0.0)
    ho_s = rec.scores.get("holdout", {}).get(primary, 0.0)
    typer.echo(f"baseline  dev {dev_s:.4f}  holdout {ho_s:.4f}  repeats {sched.adapter.noise.repeats}")


@app.command("run")
def run_cmd(
    adapter: Path = typer.Option(..., "--adapter", help="Path to adapter directory"),
    rounds: Optional[int] = typer.Option(None, "--rounds", help="Target total rounds"),
    state_dir: Optional[Path] = typer.Option(None, "--state-dir", help="Optional state directory"),
    policy: Optional[Path] = typer.Option(None, "--policy", help="Optional global security policy YAML"),
) -> None:
    """Execute RSI improvement rounds (resumes cleanly after interruption)."""
    sched = Scheduler(adapter, state_dir=state_dir, global_policy_path=policy)
    recs = sched.run_rounds(rounds=rounds)
    primary = sched.adapter.score.primary
    for r in recs:
        dev_s = r.scores.get("dev", {}).get(primary)
        ho_s = r.scores.get("holdout", {}).get(primary)
        dev_str = f"{dev_s:.4f}" if dev_s is not None else "-"
        ho_str = f"{ho_s:.4f}" if ho_s is not None else "-"
        typer.echo(f"{r.round}  files={r.diff.files}  dev={dev_str}  holdout={ho_str}  {r.gate.decision}")


@app.command("status")
def status_cmd(
    adapter: Path = typer.Option(..., "--adapter", help="Path to adapter directory"),
    state_dir: Optional[Path] = typer.Option(None, "--state-dir", help="Optional state directory"),
) -> None:
    """Show current champion, round count, and cost summary."""
    st = (state_dir or (adapter / ".rsi")).resolve()
    ledger = LedgerStore(st)
    ledger.reconcile()
    recs = ledger.list_records()
    champ_round, champ_sha = ledger.replay_champion()
    promotes = sum(1 for r in recs if r.gate.decision == "promote")
    typer.echo(
        f"rounds={len([r for r in recs if r.round != 'seed'])}  "
        f"promotes={promotes}  champion={champ_round} ({(champ_sha or '')[:7]})  "
        f"cost_usd={ledger.total_cost_usd():.4f}"
    )


@app.command("promote")
def promote_cmd(
    adapter: Path = typer.Option(..., "--adapter", help="Path to adapter directory"),
    round_id: str = typer.Option(..., "--round", help="Round ID to manually promote as champion"),
    state_dir: Optional[Path] = typer.Option(None, "--state-dir", help="Optional state directory"),
) -> None:
    """Manually point champion tag to a recorded round's commit."""
    cfg = load_adapter(adapter / "adapter.yaml")
    st = (state_dir or (adapter / ".rsi")).resolve()
    ledger = LedgerStore(st)
    ledger.reconcile()
    rec = ledger.get_record(round_id)
    if rec is None or not rec.diff.sha:
        typer.echo(f"error: round {round_id} not found or has no commit sha", err=True)
        raise typer.Exit(code=1)
    repo = ArtifactRepo(state_dir=st, artifact_source=(adapter / cfg.artifact.root).resolve())
    manual_id = f"manual-promote-{round_id}-{len(ledger.list_records()) + 1}"
    manual_rec = LedgerRecord(
        round=manual_id,
        candidate=rec.candidate,
        parent=rec.round,
        algo=rec.algo,
        diff=rec.diff,
        scores=rec.scores,
        gate=GateDecision(decision="promote", reason=f"manual_promote:{round_id}", delta=None),
        cost=CostInfo(),
        eval_image=rec.eval_image,
        eval_image_digest=rec.eval_image_digest,
        trace=rec.trace,
    )
    ledger.record_round(manual_rec)
    for split_name, dst_name in (("dev", "champion_dev_score.json"), ("holdout", "champion_holdout_score.json")):
        src_score = st / "runs" / round_id / f"out_{split_name}" / "score.json"
        if src_score.exists():
            dst_score = st / dst_name
            tmp_score = dst_score.with_suffix(".json.tmp")
            tmp_score.write_text(src_score.read_text(encoding="utf-8"), encoding="utf-8")
            tmp_score.replace(dst_score)
    repo.set_champion(rec.diff.sha)
    ledger.mark_checkpoint_done(manual_id)
    typer.echo(f"promoted {round_id} ({rec.diff.sha[:7]})")


@app.command("report")
def report_cmd(
    adapter: Path = typer.Option(..., "--adapter", help="Path to adapter directory"),
    state_dir: Optional[Path] = typer.Option(None, "--state-dir", help="Optional state directory"),
) -> None:
    """Print JSON summary of all ledger records and replayed champion."""
    st = (state_dir or (adapter / ".rsi")).resolve()
    ledger = LedgerStore(st)
    ledger.reconcile()
    champ_round, champ_sha = ledger.replay_champion()
    payload = {
        "champion_round": champ_round,
        "champion_sha": champ_sha,
        "total_cost_usd": ledger.total_cost_usd(),
        "records": [r.model_dump() for r in ledger.list_records()],
    }
    typer.echo(json.dumps(payload, indent=2, ensure_ascii=False))


@app.command("overseer")
def overseer_cmd(
    adapter: Path = typer.Option(..., "--adapter", help="Path to adapter directory"),
    state_dir: Optional[Path] = typer.Option(None, "--state-dir", help="Optional state directory"),
    plateau_rounds: int = typer.Option(5, "--plateau-rounds", help="Consecutive non-promote rounds before plateau directive"),
    as_json: bool = typer.Option(False, "--json", help="Emit directives as JSON"),
    save: bool = typer.Option(False, "--save", help="Append emitted directives to .rsi/directives.jsonl"),
) -> None:
    """Inspect ledger for plateaus, overfit streaks, and cheat alerts (outer loop)."""
    st = (state_dir or (adapter / ".rsi")).resolve()
    ledger = LedgerStore(st)
    ledger.reconcile()
    directives = Overseer(plateau_rounds=plateau_rounds).inspect(ledger.list_records(), state_dir=st, save=save)
    if as_json:
        typer.echo(json.dumps([asdict(d) for d in directives], indent=2, ensure_ascii=False))
        return
    if not directives:
        typer.echo("ok  no active overseer directives")
        return
    for d in directives:
        typer.echo(f"[{d.severity.upper()}] {d.kind}: {d.message} -> {d.suggestion}")


@app.command("serve")
def serve_cmd(
    adapter: Path = typer.Option(..., "--adapter", help="Path to adapter directory"),
    state_dir: Optional[Path] = typer.Option(None, "--state-dir", help="Optional state directory"),
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host"),
    port: int = typer.Option(8765, "--port", help="Bind port"),
) -> None:
    """Start read-only FastAPI + SSE dashboard server."""
    import uvicorn
    from rsi.server import create_dashboard_app

    api_app = create_dashboard_app(adapter, state_dir=state_dir)
    uvicorn.run(api_app, host=host, port=port)


@app.command("onboard")
def onboard_cmd(
    source: Path = typer.Option(..., "--source", help="Path to business badcase CSV, JSONL, or JSON file"),
    out: Path = typer.Option(..., "--out", help="Output directory for the generated adapter"),
    name: Optional[str] = typer.Option(None, "--name", help="Optional adapter name"),
    scorer: str = typer.Option("exact_match", "--scorer", help="Built-in scorer: exact_match|contains|token_f1|json_schema|regex|unit_test|llm_judge"),
    algo: str = typer.Option("hyperband", "--algo", help="Evolution algorithm: hyperband|successive_halving|map_elites|gepa|harness2|hill_climb"),
    improver: str = typer.Option("antigravity", "--improver", help="Coding agent: antigravity|claude_code|codex|cursor|gemini_cli|opencode|aider|piagent|command|mock"),
    artifact_kind: str = typer.Option("code", "--artifact-kind", help="Starter artifact kind: code|prompt"),
    redact_pii: bool = typer.Option(True, "--redact-pii/--no-redact-pii", help="Automatically redact business PII from imported logs"),
    seed: int = typer.Option(42, "--seed", help="Random seed for stratified train/dev/holdout split"),
) -> None:
    """One-command business onboarding from raw badcase CSV/JSONL with PII redaction and stratified splits."""
    summary = onboard_from_badcases(
        source_path=source,
        out_dir=out,
        adapter_name=name,
        scorer_kind=scorer,
        algo=algo,
        improver_kind=improver,
        artifact_kind=artifact_kind,
        redact_pii=redact_pii,
        seed=seed,
    )
    typer.echo(
        f"onboarded {summary.adapter_name} at {summary.adapter_dir} "
        f"(total={summary.total_cases}, train={summary.train_count}, dev={summary.dev_count}, holdout={summary.holdout_count}, "
        f"scorer={summary.scorer_kind}, pii_redacted={sum(summary.pii_redactions.values())})"
    )


@app.command("export")
def export_cmd(
    adapter: Path = typer.Option(..., "--adapter", help="Path to adapter directory"),
    out: Path = typer.Option(..., "--out", help="Output directory for rollout bundle (artifact/, patch, regression report, PR description)"),
    round_id: Optional[str] = typer.Option(None, "--round", help="Specific round to export (defaults to current champion)"),
    state_dir: Optional[Path] = typer.Option(None, "--state-dir", help="Optional state directory"),
) -> None:
    """Export rollout-ready deliverable bundle: artifact snapshot, candidate.patch, REGRESSION_REPORT.md, PR_DESCRIPTION.md, manifest.json."""
    res = export_deliverable(adapter, out, state_dir=state_dir, round_id=round_id)
    typer.echo(
        f"exported {res.round_id} ({res.sha[:7]}) -> {res.out_dir} "
        f"[patch={res.patch_path.name}, pr={res.pr_description_path.name}, manifest={res.manifest_path.name}]"
    )


@app.command("intervene")
def intervene_cmd(
    adapter: Path = typer.Option(..., "--adapter", help="Path to adapter directory"),
    state_dir: Optional[Path] = typer.Option(None, "--state-dir", help="Optional state directory"),
    lock: Optional[str] = typer.Option(None, "--lock", help="Lock a mutable file/path so Improver cannot touch it"),
    unlock: Optional[str] = typer.Option(None, "--unlock", help="Unlock a previously locked file/path"),
    add_rule: Optional[str] = typer.Option(None, "--add-rule", help="Add a mandatory business rule injected into Improver prompts"),
    veto: Optional[str] = typer.Option(None, "--veto", help="Manually veto a round and roll back champion if needed"),
    reason: str = typer.Option("manual human veto", "--reason", help="Reason for vetoing the round"),
) -> None:
    """Human-in-the-Loop controls: lock files, inject business rules, or veto a round."""
    ad = load_adapter(adapter / "adapter.yaml")
    st = (state_dir or (adapter / ".rsi")).resolve()
    store = InterventionStore(st)
    if lock:
        data = store.lock_path(lock)
        typer.echo(json.dumps(data, indent=2, ensure_ascii=False))
        return
    if unlock:
        data = store.unlock_path(unlock)
        typer.echo(json.dumps(data, indent=2, ensure_ascii=False))
        return
    if add_rule:
        data = store.add_rule(add_rule)
        typer.echo(json.dumps(data, indent=2, ensure_ascii=False))
        return
    if veto:
        res = store.veto_round(veto, reason, artifact_source=(adapter / ad.artifact.root).resolve())
        typer.echo(json.dumps(res, indent=2, ensure_ascii=False))
        return
    typer.echo(json.dumps(store.load(), indent=2, ensure_ascii=False))


@app.command("mcp")
def mcp_cmd(
    adapter: Path = typer.Option(..., "--adapter", help="Path to adapter directory"),
    state_dir: Optional[Path] = typer.Option(None, "--state-dir", help="Optional state directory"),
) -> None:
    """Start JSON-RPC 2.0 MCP server over stdio for external AI agents (Claude Code, Cursor, Antigravity)."""
    RsiMcpServer(adapter, state_dir=state_dir).serve_stdio()


@app.command("feedback")
def feedback_cmd(
    adapter: Path = typer.Option(..., "--adapter", help="Path to adapter directory"),
    state_dir: Optional[Path] = typer.Option(None, "--state-dir", help="Optional state directory"),
    ingest_json: Optional[str] = typer.Option(None, "--ingest-json", help="JSON object with input, expected, optional group/reason"),
    merge: bool = typer.Option(False, "--merge", help="Stratified-merge pending online badcases into dev/holdout and bump dataset version"),
    dev_ratio: float = typer.Option(0.7, "--dev-ratio", help="Fraction of merged badcases routed to dev split"),
) -> None:
    """Manage online badcase feedback inbox and versioned dataset merges."""
    st = (state_dir or (adapter / ".rsi")).resolve()
    fb = FeedbackStore(st)
    if ingest_json:
        obj = json.loads(ingest_json)
        res = fb.ingest(
            case_input=obj.get("input", ""),
            expected=obj.get("expected", obj.get("gold", "")),
            actual_output=obj.get("actual_output", ""),
            group=str(obj.get("group", "online")),
            reason=str(obj.get("reason", "")),
            source="cli",
        )
        typer.echo(json.dumps(res, indent=2, ensure_ascii=False))
        return
    if merge:
        res = fb.merge_into_splits(adapter, dev_ratio=dev_ratio)
        typer.echo(json.dumps(res, indent=2, ensure_ascii=False))
        return
    typer.echo(json.dumps({"items": fb.list_inbox(status="all"), "versions": fb.list_versions()}, indent=2, ensure_ascii=False))


@app.command("host")
def host_cmd(
    adapter: Path = typer.Option(..., "--adapter", help="Path to adapter directory"),
    state_dir: Optional[Path] = typer.Option(None, "--state-dir", help="Optional state directory"),
    publish: bool = typer.Option(False, "--publish", help="Publish holdout-verified champion as active hosted release"),
    round_id: Optional[str] = typer.Option(None, "--round", help="Optional specific round to publish"),
    rollback: Optional[str] = typer.Option(None, "--rollback", help="Roll back active hosted release to release_id"),
    invoke: Optional[str] = typer.Option(None, "--invoke", help="Invoke the active hosted release on input text"),
) -> None:
    """Publish, roll back, or invoke hosted RSI champion releases."""
    hm = HostingManager(adapter, state_dir=state_dir)
    if publish:
        typer.echo(json.dumps(hm.publish(round_id=round_id), indent=2, ensure_ascii=False))
        return
    if rollback:
        typer.echo(json.dumps(hm.rollback(rollback), indent=2, ensure_ascii=False))
        return
    if invoke is not None:
        typer.echo(json.dumps(hm.invoke(invoke), indent=2, ensure_ascii=False))
        return
    typer.echo(json.dumps(hm.list_releases(), indent=2, ensure_ascii=False))
