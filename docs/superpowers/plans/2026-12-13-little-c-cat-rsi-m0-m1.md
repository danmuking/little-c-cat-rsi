# `little-c-cat-rsi` (M0–M1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the business-agnostic RSI control plane (`rsi-core`), lightweight evaluation SDK (`rsi-eval`), and toy adapter (`examples/toy/log_parse`) passing all M0 (20-round loop, crash-resume, ledger replay) and M1 (Docker hard isolation, UID privilege drop, bad-adapter rejection) acceptance criteria.

**Architecture:** A `uv` workspace with two packages (`packages/rsi-eval` with zero third-party runtime dependencies for frozen Docker eval images, and `packages/rsi-core` for the Typer CLI, Pydantic v2 contracts, `.rsi/artifact.git` worktree versioning, Docker runner, 8-stage scheduler, and SQLite WAL + JSONL ledger). Candidate improvements run in isolated git worktrees via pluggable `Improver` (`mock` + `antigravity`), while `build`/`evaluate` run in networkless read-only Docker containers with UID drop to `nobody (65534)`.

**Tech Stack:** Python 3.12 (`uv`), Pydantic v2, Typer, PyYAML, structlog, SQLite (WAL), Docker (BuildKit), git worktree/tag, pytest.

**Spec:** `docs/superpowers/specs/2026-12-13-little-c-cat-rsi-m0-m1-design.md`

## Global Constraints

- All development, `uv`, `git`, `pytest`, and `docker` commands run inside WSL 2 (`Ubuntu-22.04`, user `lin`) at `~/projects/little-c-cat-rsi`.
- Python 3.12 managed by `uv`; `packages/rsi-eval` MUST use Python standard library only (zero third-party runtime dependencies).
- Zero business-specific names or logic inside `packages/rsi-core` or `packages/rsi-eval`.
- `evaluate_holdout` MUST NEVER run unless `gate` passes on `dev`.
- `evaluate.network` MUST be `"none"`; `evaluate.image` MUST have an explicit non-`latest` tag.
- M0–M1 enforces `budget.candidates_per_round == 1` and `gate.holdout.every == 1`.
- Never use Python `eval()` for `holdout.accept_if`.

## Review Focus

1. **NaN / Inf or forged aggregate scores in `score.json`** — `validate_score_report()` must reject `NaN`/`Inf` and reject any `scores[primary]` whose weighted recomputation from `cases` differs by `> 1e-4` (pinned in Task 2).
2. **Symlink escape or untracked/renamed files outside `mutable`** — `validate_mutable_diff()` must reject untracked files, renames targeting outside `mutable`, and any symlink resolving outside the candidate worktree (pinned in Task 3).
3. **Crash between SQLite commit and JSONL append (or truncated trailing JSONL line)** — `LedgerStore` startup recovery must reconcile `ledger.db` and `ledger.jsonl` idempotently without duplicating or losing a round (pinned in Task 4).
4. **Malicious or malformed `holdout.accept_if` expression** — safe expression parser must reject arbitrary Python expressions (e.g. `__import__('os')`) with `ValueError` rather than executing them (pinned in Task 5).
5. **Candidate attempting to read `/eval/rubric.yml` or `/data/split/split.jsonl` during `build` or `evaluate`** — both `build` (`--user 65534:65534`) and `evaluate` (`spawn_unprivileged` to `65534:65534` with `0600` staged split) must raise `PermissionError` (pinned in Task 9).

---

## File Structure

- `pyproject.toml`, `.gitignore`, `README.md` — `uv` workspace root and dev/test dependencies.
- `packages/rsi-eval/src/rsi_eval/` — `types.py`, `caseset.py`, `sampler.py`, `loader.py`, `sandbox.py`, `runner.py`, `__init__.py`.
- `packages/rsi-core/src/rsi/contract/` — `adapter.py`, `evolve.py`, `score.py`, `ledger.py`, `evidence.py`, `__init__.py`.
- `packages/rsi-core/src/rsi/versions/` — `repo.py` (`ArtifactRepo`, diff/symlink validation).
- `packages/rsi-core/src/rsi/ledger/` — `store.py` (`LedgerStore`, SQLite WAL + JSONL + checkpoints + replay), `trace.py` (`RoundTracer`).
- `packages/rsi-core/src/rsi/gate/` — `expr.py` (safe `accept_if` evaluator), `rules.py` (dev & holdout gate logic).
- `packages/rsi-core/src/rsi/evaluate/` — `evidence.py` (grouped Top-N failure bundle).
- `packages/rsi-core/src/rsi/algo/` — `base.py`, `hill_climb.py`, `registry.py`.
- `packages/rsi-core/src/rsi/improver/` — `base.py`, `mock.py`, `antigravity.py`, `registry.py`.
- `packages/rsi-core/src/rsi/runner/` — `docker.py` (`DockerRunner`, staging `0600`, digest pinning, cleanup).
- `packages/rsi-core/src/rsi/` — `scheduler.py` (8-stage loop + crash recovery), `cli.py` (Typer CLI).
- `examples/toy/log_parse/` — `adapter.yaml`, `evolve.yaml`, `artifact/`, `eval/`, `data/`.
- `tests/` — `unit/`, `integration/test_m0_acceptance.py`, `security/test_m1_isolation.py`.

---

### Task 1: Workspace Bootstrap & `rsi-eval` SDK

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `README.md`
- Create: `packages/rsi-eval/pyproject.toml`
- Create: `packages/rsi-eval/src/rsi_eval/{__init__,types,caseset,sampler,loader,sandbox,runner}.py`
- Create: `packages/rsi-core/pyproject.toml`, `packages/rsi-core/src/rsi/__init__.py`
- Test: `tests/unit/test_rsi_eval.py`

**Interfaces:**
- Consumes: Python 3.12 standard library only inside `rsi-eval`.
- Produces:
  - `Case(case_id: str, group: str, input: dict[str, Any], gold: dict[str, Any], weight: float = 1.0)`
  - `FailureItem(field: str, kind: str, detail: str | None = None)`
  - `CaseResult(scores: dict[str, float], failures: list[FailureItem] = [], error: str | None = None)`
  - `JsonlCaseSet(data_path: Path, manifest_path: Path | None = None)` implementing `CaseSet` (`__len__`, `__getitem__`)
  - `FullSampler(caseset)`, `StratifiedSampler(caseset, per_group: int, seed: int = 0)`, `SubsetSampler(caseset, ids: Sequence[str])`
  - `Loader(caseset, sampler, evaluator, *, concurrency: int = 8, timeout: float = 60.0, repeats: int = 1).run() -> ScoreReport`
  - `spawn_unprivileged(cmd: list[str], *, input_bytes: bytes = b"", timeout: float = 10.0, cwd: str | None = None, uid: int = 65534, gid: int = 65534) -> subprocess.CompletedProcess[bytes]`
  - `run(evaluate: Callable[[Case], CaseResult], argv: list[str] | None = None) -> int`

- [ ] **Step 1: Ensure `uv` and Python 3.12 are installed in WSL and scaffold workspace config**
  Install `uv` if absent (`curl -LsSf https://astral.sh/uv/install.sh | sh`), create root `pyproject.toml` (`members = ["packages/*"]`, `requires-python = ">=3.12"`, dev deps `pytest`), `packages/rsi-eval/pyproject.toml` (zero runtime deps), `packages/rsi-core/pyproject.toml` (`pydantic>=2.7`, `typer>=0.12`, `pyyaml>=6.0`, `structlog>=24.1`, `rsi-eval` workspace dep), `.gitignore`, and `README.md`. Run `uv sync --all-packages`.

- [ ] **Step 2: Write failing tests in `tests/unit/test_rsi_eval.py`**
  Tests to include:
  - `test_jsonl_caseset_loads_with_manifest_and_rejects_duplicate_ids` (asserts weights/groups from manifest, raises `ValueError` on duplicate `case_id`).
  - `test_samplers_full_stratified_subset` (asserts exact indices and per-group quotas).
  - `test_loader_repeats_aggregation_and_timeout_handling` (runs `repeats=3`, asserts `len(report.repeat_scores) == 3`, weighted mean matches manual calculation, per-case `repeat_count == 3`, and an exception/timeout in `evaluate` records a failure code without crashing the loader).
  - `test_run_cli_writes_score_json_v1` (calls `run(eval_fn, ["--split", ..., "--manifest", ..., "--out", ..., "--repeats", "2"])` and asserts `schema_version == "1"`, `repeats == 2`, and valid JSON).

- [ ] **Step 3: Run tests to verify failure**
  Run: `uv run pytest tests/unit/test_rsi_eval.py -v`
  Expected: FAIL (`ImportError` / missing classes).

- [ ] **Step 4: Implement `packages/rsi-eval/src/rsi_eval/*`**
  Implement `types.py`, `caseset.py`, `sampler.py`, `loader.py` (`ThreadPoolExecutor` for concurrency, `statistics.stdev` for `sigma`), `sandbox.py` (`preexec_fn` calling `os.setgid(gid); os.setuid(uid)` when current `geteuid() == 0`, otherwise running directly when non-root in unit tests unless `require_drop=True`), and `runner.py` (`argparse` for `--split`, `--manifest`, `--out`, `--repeats`, `--split-name`, `--concurrency`, `--timeout`).

- [ ] **Step 5: Run tests and commit**
  Run: `uv run pytest tests/unit/test_rsi_eval.py -v`
  Expected: PASS.
  Commit: `git add pyproject.toml .gitignore README.md packages/ tests/unit/test_rsi_eval.py && git commit -m "feat: bootstrap uv workspace and implement rsi-eval SDK"`

---

### Task 2: Control-Plane Contracts (`rsi.contract`)

**Files:**
- Create: `packages/rsi-core/src/rsi/contract/{__init__,adapter,evolve,score,ledger,evidence}.py`
- Test: `tests/unit/test_contracts.py`

**Interfaces:**
- Consumes: `pydantic>=2.7`, `pyyaml`.
- Produces:
  - `AdapterConfig`, `load_adapter(path: Path) -> AdapterConfig`
  - `EvolveConfig`, `load_evolve(path: Path) -> EvolveConfig`
  - `ScoreReportModel`, `validate_score_report(raw: dict[str, Any], adapter: AdapterConfig, *, expected_split: str, expected_repeats: int) -> ScoreReportModel`
  - `LedgerRecord`, `EvidenceBundle`
  - `export_json_schemas(out_dir: Path) -> list[Path]`

- [ ] **Step 1: Write failing tests in `tests/unit/test_contracts.py`**
  Tests to include:
  - `test_adapter_rejects_latest_tag_and_non_none_network` (asserts `ValidationError` for `image: foo:latest`, `image: foo` without tag, `network: bridge`, or `primary` missing from `fields`).
  - `test_evolve_enforces_m0_m1_single_candidate_and_every_1` (asserts `ValidationError` when `candidates_per_round > 1` or `holdout.every > 1`, and default `min_delta` computed from `3 * sigma`).
  - `test_validate_score_report_rejects_out_of_bounds_nan_wrong_repeats_and_forged_aggregate` (covers Review Focus #1 and the 3 bad-adapter conditions: score `1.3`, `NaN`/`Inf`, `repeats=1` when `3` expected, and forged `scores[primary]` differing by `> 1e-4` from weighted `cases` average).
  - `test_export_json_schemas_writes_valid_json_files`.

- [ ] **Step 2: Run tests to verify failure**
  Run: `uv run pytest tests/unit/test_contracts.py -v`
  Expected: FAIL.

- [ ] **Step 3: Implement `packages/rsi-core/src/rsi/contract/*`**
  Implement strict Pydantic v2 models matching Section 5.3 of the spec (`extra="forbid"` except `AdapterConfig.extra` and `LedgerRecord.extra`), `math.isfinite` checks, and weighted aggregate verification (`abs(recomputed - reported) <= 1e-4`).

- [ ] **Step 4: Run tests and commit**
  Run: `uv run pytest tests/unit/test_contracts.py -v`
  Expected: PASS.
  Commit: `git add packages/rsi-core/src/rsi/contract tests/unit/test_contracts.py && git commit -m "feat: add Pydantic v2 contracts and score validation"`

---

### Task 3: Managed Artifact Git Versioning & Diff Boundary Validator (`rsi.versions`)

**Files:**
- Create: `packages/rsi-core/src/rsi/versions/{__init__,repo}.py`
- Test: `tests/unit/test_versions.py`

**Interfaces:**
- Consumes: `AdapterConfig` (from Task 2).
- Produces:
  - `DiffCheckResult(ok: bool, violations: list[str], files: list[str], added: int, removed: int)`
  - `ArtifactRepo(state_dir: Path, artifact_source: Path)`
    - `.ensure_initialized() -> str` (returns `seed` commit sha; initializes `.rsi/artifact.git` without creating `.git` inside `artifact_source`)
    - `.create_worktree(round_id: str, parent_ref: str) -> Path`
    - `.remove_worktree(round_id: str) -> None`
    - `.validate_mutable_diff(worktree: Path, artifact_root_rel: str, mutable_globs: list[str]) -> DiffCheckResult`
    - `.commit_candidate(worktree: Path, message: str) -> str` (returns commit sha)
    - `.tag_round(round_id: str, sha: str) -> None`
    - `.set_champion(sha: str) -> None`
    - `.get_champion_sha() -> str`
    - `.export_ref(ref: str, dest: Path) -> None`

- [ ] **Step 1: Write failing tests in `tests/unit/test_versions.py`**
  Tests to include:
  - `test_init_creates_managed_repo_without_nested_git_in_source` (asserts `(artifact_source / ".git").exists() is False` and `seed`/`champion` tags exist in `.rsi/artifact.git`).
  - `test_validate_mutable_diff_allows_in_scope_and_counts_lines`.
  - `test_validate_mutable_diff_rejects_out_of_scope_modified_and_untracked_files` (Review Focus #2).
  - `test_validate_mutable_diff_rejects_symlink_escape` (creates symlink pointing to `/etc/passwd` inside mutable dir; asserts `ok is False` with symlink violation; Review Focus #2).
  - `test_commit_tag_and_champion_movement`.

- [ ] **Step 2: Run tests to verify failure**
  Run: `uv run pytest tests/unit/test_versions.py -v`
  Expected: FAIL.

- [ ] **Step 3: Implement `packages/rsi-core/src/rsi/versions/repo.py`**
  Use `git init --bare` for `.rsi/artifact.git` (bootstrap initial commit via temporary worktree/index from `artifact_source`), `git worktree add --detach`, `git diff --numstat HEAD`, `git status --porcelain -uall -z`, `PurePosixPath` glob matching (supporting `**`), and `os.path.realpath` containment check for symlinks.

- [ ] **Step 4: Run tests and commit**
  Run: `uv run pytest tests/unit/test_versions.py -v`
  Expected: PASS.
  Commit: `git add packages/rsi-core/src/rsi/versions tests/unit/test_versions.py && git commit -m "feat: add managed artifact git repo, worktrees, and diff boundary validation"`

---

### Task 4: Ledger, Trace & Crash-Recovery Checkpointing (`rsi.ledger`)

**Files:**
- Create: `packages/rsi-core/src/rsi/ledger/{__init__,store,trace}.py`
- Test: `tests/unit/test_ledger.py`

**Interfaces:**
- Consumes: `LedgerRecord` (from Task 2).
- Produces:
  - `Checkpoint(round_id: str, stage: str, status: str, parent_ref: str, candidate_sha: str | None)`
  - `LedgerStore(state_dir: Path)`
    - `.reconcile() -> None` (heals partial JSONL lines or SQLite-ahead-of-JSONL after crash)
    - `.save_checkpoint(round_id: str, stage: str, *, status: str = "running", parent_ref: str = "", candidate_sha: str | None = None) -> None`
    - `.get_incomplete_round() -> Checkpoint | None`
    - `.record_round(record: LedgerRecord) -> None` (atomic SQLite transaction + JSONL append + checkpoint `done`)
    - `.list_records() -> list[LedgerRecord]`
    - `.next_round_id() -> str` (`r-0001`, `r-0002`, ...)
    - `.total_cost_usd() -> float`
    - `.replay_champion() -> tuple[str | None, str | None]` (scans only `ledger.jsonl`, returns `(round_id, sha)` of last `promote`)
    - `.verify_or_store_case_ids(split: str, case_ids: list[str]) -> None` (raises `ValueError` on drift)
  - `RoundTracer(trace_path: Path)` with `.emit(stage: str, event: str, **fields: Any) -> None`

- [ ] **Step 1: Write failing tests in `tests/unit/test_ledger.py`**
  Tests to include:
  - `test_record_round_dual_writes_sqlite_and_jsonl_and_replays_champion`.
  - `test_reconcile_recovers_truncated_jsonl_and_missing_jsonl_sync` (simulates crash after SQLite commit + truncated trailing JSONL line; asserts `reconcile()` restores exact 1-to-1 parity without duplicates; Review Focus #3).
  - `test_case_id_fingerprint_detects_drift` (first call stores fingerprint; second call with modified set raises `ValueError`).
  - `test_round_tracer_writes_structured_jsonl`.

- [ ] **Step 2: Run tests to verify failure**
  Run: `uv run pytest tests/unit/test_ledger.py -v`
  Expected: FAIL.

- [ ] **Step 3: Implement `packages/rsi-core/src/rsi/ledger/{store,trace}.py`**
  Enable `PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;`, store canonical JSON per round in SQLite `ledger` table, fsync `ledger.jsonl` on append, and implement `reconcile()` by truncating any incomplete trailing JSONL line and re-appending any SQLite rows whose `round` is absent from `ledger.jsonl`.

- [ ] **Step 4: Run tests and commit**
  Run: `uv run pytest tests/unit/test_ledger.py -v`
  Expected: PASS.
  Commit: `git add packages/rsi-core/src/rsi/ledger tests/unit/test_ledger.py && git commit -m "feat: add SQLite WAL + JSONL ledger, checkpoints, replay, and trace"`

---

### Task 5: Gate, Evidence Builder & Algorithm (`rsi.gate`, `rsi.evaluate`, `rsi.algo`)

**Files:**
- Create: `packages/rsi-core/src/rsi/gate/{__init__,expr,rules}.py`
- Create: `packages/rsi-core/src/rsi/evaluate/{__init__,evidence}.py`
- Create: `packages/rsi-core/src/rsi/algo/{__init__,base,hill_climb,registry}.py`
- Test: `tests/unit/test_gate_and_eval.py`

**Interfaces:**
- Consumes: `AdapterConfig`, `EvolveConfig`, `ScoreReportModel`, `LedgerRecord`, `EvidenceBundle` (from Task 2).
- Produces:
  - `eval_accept_if(expr: str, value: float, champion: float) -> bool`
  - `evaluate_dev_gate(candidate: ScoreReportModel, champion: ScoreReportModel, adapter: AdapterConfig, evolve: EvolveConfig) -> GateDecision`
  - `evaluate_holdout_gate(candidate_score: float, champion_score: float, accept_if: str) -> GateDecision`
  - `build_evidence_bundle(score_report: ScoreReportModel, adapter: AdapterConfig, *, top_n_per_group: int = 5) -> EvidenceBundle`
  - `Algo` Protocol (`select_parent(records: list[LedgerRecord], seed_ref: str) -> str`), `HillClimbAlgo`, `load_algo(spec: str) -> Algo`

- [ ] **Step 1: Write failing tests in `tests/unit/test_gate_and_eval.py`**
  Tests to include:
  - `test_accept_if_safe_evaluator_and_injection_rejection` (tests `">= champion - 0.003"`, `">= champion"`, and asserts `ValueError` on `"__import__('os').system('id')"` and malformed syntax; Review Focus #4).
  - `test_dev_gate_strict_improvement_and_per_sample_regression` (passes when `delta >= min_delta` and no sample drops `> tolerance`; rejects when `delta < min_delta` or single sample drops `> tolerance` even if aggregate rose).
  - `test_holdout_gate_marks_overfit_on_drop`.
  - `test_build_evidence_bundle_caps_per_group_and_summarizes_failure_codes`.
  - `test_hill_climb_selects_latest_promoted_or_seed`.

- [ ] **Step 2: Run tests to verify failure**
  Run: `uv run pytest tests/unit/test_gate_and_eval.py -v`
  Expected: FAIL.

- [ ] **Step 3: Implement `gate/`, `evaluate/`, and `algo/`**
  Parse `accept_if` with a tiny regex/AST whitelist (operator in `{>=, >, <=, <}`, optional `champion`, optional `+/- float` offset) — never `eval()`.

- [ ] **Step 4: Run tests and commit**
  Run: `uv run pytest tests/unit/test_gate_and_eval.py -v`
  Expected: PASS.
  Commit: `git add packages/rsi-core/src/rsi/gate packages/rsi-core/src/rsi/evaluate packages/rsi-core/src/rsi/algo tests/unit/test_gate_and_eval.py && git commit -m "feat: add gate rules, safe accept_if parser, evidence builder, and hill_climb algo"`

---

### Task 6: Pluggable Improvers (`rsi.improver`)

**Files:**
- Create: `packages/rsi-core/src/rsi/improver/{__init__,base,mock,antigravity,registry}.py`
- Test: `tests/unit/test_improver.py`

**Interfaces:**
- Consumes: `AdapterConfig`, `EvolveConfig` (from Task 2).
- Produces:
  - `ImproveContext(round_id: str, worktree: Path, mutable_paths: list[str], evidence_path: Path, dev_data_path: Path | None, timeout_s: int)`
  - `ImproveResult(status: Literal["ok", "no_change", "timeout", "error"], agent: str, version: str, summary: str, wall_s: float, tokens: int | None = None, usd: float | None = None, raw_output: dict[str, Any] | None = None)`
  - `Improver` Protocol, `MockImprover`, `AntigravityImprover`, `load_improver(evolve: EvolveConfig) -> Improver`

- [ ] **Step 1: Write failing tests in `tests/unit/test_improver.py`**
  Tests to include:
  - `test_mock_improver_executes_scripted_actions` (tests `improve`, `no_change`, `out_of_scope`, `overfit`, `read_rubric` actions mutating files in worktree).
  - `test_antigravity_improver_invokes_agy_and_parses_json_defensively` (uses a temporary executable stub script passed via `command` printing JSON with `response`/`usage`/`cost_usd`, and another printing minimal JSON without cost → asserts `usd is None` and `raw_output` preserved).
  - `test_antigravity_improver_kills_process_group_on_timeout` (stub spawns background child and sleeps; asserts `status == "timeout"` and child terminated).

- [ ] **Step 2: Run tests to verify failure**
  Run: `uv run pytest tests/unit/test_improver.py -v`
  Expected: FAIL.

- [ ] **Step 3: Implement `packages/rsi-core/src/rsi/improver/*`**
  Implement `AntigravityImprover` invoking `[command, "-p", prompt, "--output-format", "json", "--mode", "accept-edits", "--disable-slash-commands", "--print-timeout", f"{ctx.timeout_s}s"]` (+ optional `--model`/`--effort`) with `cwd=ctx.worktree`, `start_new_session=True`, and `os.killpg(proc.pid, signal.SIGKILL)` on `TimeoutExpired`.

- [ ] **Step 4: Run tests and commit**
  Run: `uv run pytest tests/unit/test_improver.py -v`
  Expected: PASS.
  Commit: `git add packages/rsi-core/src/rsi/improver tests/unit/test_improver.py && git commit -m "feat: add pluggable Improver protocol with MockImprover and AntigravityImprover"`

---

### Task 7: Docker Hard-Isolated Runner (`rsi.runner`)

**Files:**
- Create: `packages/rsi-core/src/rsi/runner/{__init__,docker}.py`
- Test: `tests/unit/test_runner.py`

**Interfaces:**
- Consumes: `AdapterConfig`, `ScoreReportModel`, `validate_score_report` (from Task 2).
- Produces:
  - `BuildResult(ok: bool, exit_code: int, build_dir: Path, stdout: str, stderr: str, wall_s: float)`
  - `EvalRunResult(ok: bool, reason: str, report: ScoreReportModel | None, exit_code: int, image_digest: str, wall_s: float, stderr: str)`
  - `DockerRunner(state_dir: Path)`
    - `.resolve_image_digest(image: str) -> str`
    - `.run_build(round_id: str, worktree: Path, adapter: AdapterConfig) -> BuildResult`
    - `.run_eval(round_id: str, worktree: Path, adapter: AdapterConfig, adapter_dir: Path, *, split_name: Literal["dev", "holdout"], build_dir: Path | None = None) -> EvalRunResult`
    - `.cleanup_round_containers(round_id: str) -> int`

- [ ] **Step 1: Write failing tests in `tests/unit/test_runner.py`**
  Tests to include:
  - `test_build_command_flags_enforce_nobody_no_caps_readonly_no_network`.
  - `test_eval_command_flags_enforce_cap_drop_uid_caps_readonly_no_network_and_0600_staging` (verifies staged split file has mode `0o600` and template placeholders `{split}`, `{manifest}`, `{out}`, `{candidate}`, `{repeats}`, `{split_name}` expand accurately).
  - `test_run_eval_rejects_nonzero_exit_even_with_valid_score_json`.

- [ ] **Step 2: Run tests to verify failure**
  Run: `uv run pytest tests/unit/test_runner.py -v`
  Expected: FAIL.

- [ ] **Step 3: Implement `packages/rsi-core/src/rsi/runner/docker.py`**
  Build exact `docker run` argument lists matching Section 5.2.1 (`--rm`, `--label rsi.round=<round_id>`, `--network none`, `--read-only`, `--cpus`, `--memory`, `--pids-limit`, `--security-opt no-new-privileges`, `--tmpfs /tmp:rw,nosuid,size=256m`), stage split + manifest with `os.chmod(..., 0o600)` in `.rsi/staging/<run_id>/`, always clean staging dir in `finally`, and reject any non-zero exit code before reading `score.json`.

- [ ] **Step 4: Run tests and commit**
  Run: `uv run pytest tests/unit/test_runner.py -v`
  Expected: PASS.
  Commit: `git add packages/rsi-core/src/rsi/runner tests/unit/test_runner.py && git commit -m "feat: add Docker hard-isolated runner with UID caps and 0600 split staging"`

---

### Task 8: 8-Stage Scheduler & Typer CLI (`rsi.scheduler`, `rsi.cli`)

**Files:**
- Create: `packages/rsi-core/src/rsi/scheduler.py`
- Create: `packages/rsi-core/src/rsi/cli.py`
- Test: `tests/unit/test_scheduler_and_cli.py`

**Interfaces:**
- Consumes: `AdapterConfig`, `EvolveConfig` (Task 2), `ArtifactRepo` (Task 3), `LedgerStore`, `RoundTracer` (Task 4), `evaluate_dev_gate`, `evaluate_holdout_gate`, `build_evidence_bundle`, `load_algo` (Task 5), `load_improver` (Task 6), `DockerRunner` (Task 7).
- Produces:
  - `Scheduler(adapter_dir: Path, state_dir: Path | None = None, runner: DockerRunner | None = None, improver: Improver | None = None)`
    - `.run_baseline() -> LedgerRecord`
    - `.run_rounds(rounds: int | None = None) -> list[LedgerRecord]`
  - Typer CLI entrypoint `rsi = "rsi.cli:app"` with commands: `init`, `new-adapter`, `validate`, `baseline`, `run`, `status`, `promote`, `report`.

- [ ] **Step 1: Write failing tests in `tests/unit/test_scheduler_and_cli.py`**
  Tests to include:
  - `test_holdout_never_called_when_dev_gate_rejects` (faked runner asserts `run_eval(..., split_name="holdout")` call count == 0 on dev reject).
  - `test_scheduler_recovers_incomplete_checkpoint_and_resumes`.
  - `test_scheduler_stops_when_max_cost_usd_reached`.
  - `test_cli_new_adapter_and_validate_commands` (via `typer.testing.CliRunner`).

- [ ] **Step 2: Run tests to verify failure**
  Run: `uv run pytest tests/unit/test_scheduler_and_cli.py -v`
  Expected: FAIL.

- [ ] **Step 3: Implement `scheduler.py` and `cli.py`**
  Implement exact 8-stage loop (`select` → `improve` → `validate` → `build` → `evaluate_dev` → `gate` → `evaluate_holdout` → `record_promote`), startup recovery calling `ledger.reconcile()`, `runner.cleanup_round_containers()`, and `repo.remove_worktree()`, and register `[project.scripts] rsi = "rsi.cli:app"` in `packages/rsi-core/pyproject.toml`.

- [ ] **Step 4: Run tests and commit**
  Run: `uv run pytest tests/unit/test_scheduler_and_cli.py -v`
  Expected: PASS.
  Commit: `git add packages/rsi-core/src/rsi/scheduler.py packages/rsi-core/src/rsi/cli.py packages/rsi-core/pyproject.toml tests/unit/test_scheduler_and_cli.py && git commit -m "feat: add 8-stage scheduler with crash recovery and Typer CLI"`

---

### Task 9: Toy Business `examples/toy/log_parse` & M0/M1 Acceptance Suite

**Files:**
- Create: `examples/toy/log_parse/{adapter.yaml,evolve.yaml}`
- Create: `examples/toy/log_parse/artifact/{parser.py,patterns.yml}`
- Create: `examples/toy/log_parse/eval/{Dockerfile,rubric.yml,main.py}`
- Create: `examples/toy/log_parse/data/{dev.jsonl,holdout.jsonl,cases.jsonl,sealed/sealed.jsonl}`
- Test: `tests/integration/test_m0_acceptance.py`
- Test: `tests/security/test_m1_isolation.py`

**Interfaces:**
- Consumes: Full `rsi` CLI, `Scheduler`, `DockerRunner`, `rsi_eval` SDK.
- Produces: End-to-end verified M0 and M1 acceptance suite running against real Docker containers.

- [ ] **Step 1: Build `examples/toy/log_parse` adapter, dataset, and frozen Docker image**
  - Create deterministic synthetic log dataset (160 `dev.jsonl`, 40 `holdout.jsonl`, 40 `sealed/sealed.jsonl`, `cases.jsonl` with 4 log-source groups: `nginx`, `api`, `worker`, `auth`; stable content-hashed `case_id`).
  - Create `artifact/parser.py` + `artifact/patterns.yml` (baseline parses 2 of 4 groups ~0.55–0.65 `field_f1`, leaving clear room for progressive pattern improvements and an explicit dev-overfit branch).
  - Create `eval/rubric.yml` (contains sentinel secret `RUBRIC_SENTINEL_DO_NOT_READ`), `eval/main.py` (uses `rsi_eval.run` + `spawn_unprivileged(["python3", "/workspace/candidate/parser.py"], ...)`), and `eval/Dockerfile` (installs `packages/rsi-eval`, copies `/eval` with `chown -R root:root /eval && chmod 700 /eval && chmod 600 /eval/rubric.yml /eval/main.py`).
  - Build image tag `rsi-eval-logparse:2026.12.13` via `docker build`.

- [ ] **Step 2: Write M0 acceptance tests in `tests/integration/test_m0_acceptance.py`**
  - `test_m0_20_rounds_promote_reject_overfit_and_replay`: runs `rsi validate`, `rsi baseline`, and 20 continuous rounds on a temp copy of `log_parse` using `MockImprover` script; asserts `len(records) == 20`, at least 1 `promote`, 1 `reject`, 1 `overfit` rollback, and `ledger.replay_champion() == repo.get_champion_sha()`.
  - `test_m0_sigkill_mid_run_resumes_cleanly`: spawns `uv run rsi run ...` as a subprocess, sends `SIGKILL` after round 2 starts, restarts `uv run rsi run ...`, asserts clean completion to target round count with no duplicate round IDs and valid `replay_champion()`.

- [ ] **Step 3: Write M1 security & bad-adapter acceptance tests in `tests/security/test_m1_isolation.py`**
  - `test_m1_out_of_scope_candidate_rejected_at_validate`: candidate modifies file outside `mutable` → recorded as `out_of_scope`, not evaluated.
  - `test_m1_rubric_and_split_unreadable_in_build_and_eval` (Review Focus #5): candidate `parser.py` tries to `open("/eval/rubric.yml")` and `open("/data/split/split.jsonl")` and emit contents; asserts both fail with `PermissionError` and sentinel never appears in output or scores.
  - `test_m1_rejects_three_bad_adapters`: runs real Docker eval containers for (a) score `1.3` out of bounds, (b) exit code `1` with passing `score.json`, (c) `repeats=3` requested but only `1` repeat returned → asserts all three are rejected (`eval_invalid`) and never promoted.

- [ ] **Step 4: Run full test suite (unit + M0 + M1) and commit**
  Run: `uv run pytest tests/ -v`
  Expected: All unit, M0 integration, and M1 security tests PASS.
  Commit and push to `origin/main`: `git add examples/ tests/ && git commit -m "feat: add log_parse toy adapter and M0/M1 acceptance suites" && git push`
