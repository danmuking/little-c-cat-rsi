# `little-c-cat-rsi` M2 Implementation Plan (Pi Agent + Harness² + WorkBuddy Bench)

> **For agentic workers:** Execute task-by-task using TDD (RED → GREEN → commit) under `superpowers:executing-plans`.

**Goal:** Add `PiAgentImprover`, `Harness2` (Task-Level Propose-Probe-Compose + Harnessing-Level `EXPERIENCE.md`), `ExternalHarnessRunner` (with `probe_traces.json` sidecar), and the `adapters/workbuddy_bench` adapter targeting `Tencent/workbuddy-bench` (Code 16-task slice) with `hy4` @ `https://tokenlink.woa.com/openapi/v1`, then run real reproduction (if LLM reachable/authorized) or full end-to-end mocked verification, update `README.md`, pass Pro whole-branch code review, and merge into `main`.

**Spec:** `docs/superpowers/specs/2026-12-14-piagent-harness2-workbuddy-design.md`

## Global Constraints
- Never commit, log, or write `MODEL_API_KEY` into git, `trace.jsonl`, or `ledger.jsonl`.
- Keep all 51 existing M0–M1 tests passing and `score.json` schema v1 (`extra="forbid"`) untouched.
- Never evaluate `holdout` before `dev` gate passes (including during Harness² Probe).
- Zero business-specific names in `packages/rsi-core` or `packages/rsi-eval`.

## Tasks

### Task 1: Contract Extensions & Secret Redaction
- Extend `EvaluateSpec` with `runner: Literal["docker", "external_harness"] = "docker"` (keeping `docker` strict tag + `network == "none"` rules).
- Extend `EvolveConfig` with `improver.kind: Literal["mock", "antigravity", "piagent"]`, `base_url` / `base_url_env` / `api_key_env`, `algo == "harness2"` allowing `budget.candidates_per_round` in `1..8`, and `harness2: Harness2Spec` (`probe_concurrency`, `compose`, `experience_max_chars`, `perspectives`).
- Add `rsi.ledger.trace.SecretRedactor` so `RoundTracer.emit()` redacts secret env values from all trace fields.
- Tests: `tests/unit/test_m2_contracts.py`.

### Task 2: `PiAgentImprover` & WSL `pi` CLI Setup
- Install Node.js (if absent in WSL) + `@mariozechner/pi-coding-agent` (`pi` CLI) or verify binary availability.
- Implement `packages/rsi-core/src/rsi/improver/piagent.py` (`PiAgentImprover`):
  - Loads `.env` / environment (`base_url_env`, `api_key_env`, `model`).
  - Stages a `0o700` temp `PI_CODING_AGENT_DIR` with `models.json` (`0o600`) configured for OpenAI-compatible `baseUrl` + `model` + `"apiKey": "MODEL_API_KEY"` (env var reference), cleaned up in `finally`.
  - Runs `pi --mode json --no-session --model <provider>/<model> "<prompt>"` in `cwd=worktree`, `start_new_session=True`, `os.killpg` on timeout.
  - Parses JSONL event stream for summary, token usage, cost, and errors; redacts secrets.
- Register `"piagent"` in `rsi.improver.registry.load_improver()`.
- Tests: `tests/unit/test_piagent_improver.py`.

### Task 3: `ExternalHarnessRunner` & `probe_traces.json` Sidecar
- Implement `packages/rsi-core/src/rsi/runner/external.py` (`ExternalHarnessRunner`):
  - Runs `build_command` / `smoke_command` and `evaluate.command` on host for benchmarks that manage their own per-task Docker sandboxes (e.g., Harbor / WorkBuddy Bench).
  - Enforces exit code == 0, `validate_score_report()` (schema v1), `case_id` validation, and reads optional `probe_traces.json` sidecar from `out_dir`.
  - Add `probe_traces: dict[str, Any] | None = None` to `EvalRunResult` (both `DockerRunner` and `ExternalHarnessRunner`).
- Wire `Scheduler` to pick `DockerRunner` vs `ExternalHarnessRunner` based on `adapter.evaluate.runner`.
- Tests: `tests/unit/test_external_runner.py`.

### Task 4: `Harness2` Algorithm (Propose → Probe → Compose + `EXPERIENCE.md`)
- Implement `packages/rsi-core/src/rsi/algo/harness2.py` (`Harness2Algo`, `ExperienceStore` managing `.rsi/EXPERIENCE.md` with bounded `experience_max_chars`, `build_propose_prompt_hint`, `build_compose_evidence`).
- Extend `Scheduler` for multi-candidate `harness2` rounds:
  - Stage 1–5: Propose $K$ candidates in isolated worktrees (`<round_id>-cand-1..K`) with distinct perspectives (`planning`, `tooling`, `verification`, ...) + read-only `.rsi/EXPERIENCE.md`.
  - Validate & build each candidate; Probe valid candidates on `dev` ONLY (never `holdout`), collecting `score.json` + `probe_traces.json`.
  - Compose: when >= 2 valid probes and `compose=True`, create `<round_id>-composed` worktree, feed contrastive probe diffs/scores/traces to `Improver`, validate/build/evaluate on `dev`; if composed `dev` primary score < best probe `dev` primary score, fall back monotonically to best probe candidate.
  - Stage 6–8: Standard `gate` → `evaluate_holdout` → `record_promote`.
  - Post-round Experience Extraction: append concise evidence-backed lesson to `.rsi/EXPERIENCE.md` on `promote` or `overfit`.
- Tests: `tests/unit/test_harness2.py` (verifying Propose × K, Probe dev-only invariant, Compose synthesis & monotonic fallback, `EXPERIENCE.md` persistence & size bound).

### Task 5: `adapters/workbuddy_bench` Adapter & Split-Mount Pi Harness
- Create `adapters/workbuddy_bench/`:
  - `adapter.yaml` (`runner: external_harness`, `splits: data/dev.jsonl`, `data/holdout.jsonl`, `score.primary: pass_rate`, `fields: [pass_rate, avg_steps, timeout_rate]`)
  - `evolve.yaml` (`algo: harness2`, `candidates_per_round: 2`, `improver: piagent`, `model: hy4`, `base_url_env: MODEL_BASE_URL`, `api_key_env: MODEL_API_KEY`, `per_sample: false`, `min_delta: 0.08`, `holdout.accept_if: ">= champion - 0.01"`)
  - `artifact/` (`SYSTEM.md`, `harness.yaml`, `skills/code_workflow.md`, `tools/repo_overview.py`)
  - `eval/Dockerfile.pi-mount` (Node 22 + `@mariozechner/pi-coding-agent` at `/opt/pi-agent`)
  - `eval/pi_wb_harness.py` (WorkBuddy Bench v3 Harbor agent wrapper injecting candidate `artifact/` + `/opt/pi-agent`)
  - `eval/run_wb.py` (adapter evaluator driving WorkBuddy Bench or dry-run/local execution, converting WorkBuddy `results/` into `score.json` schema v1 + `probe_traces.json`)
  - `scripts/prepare_subset.py` (stratified 12 dev / 4 holdout sampler from `datasets/wb-bench-code-v1.0/tasks`, seed=42)
- Tests: `tests/unit/test_workbuddy_adapter.py` (contract validation, `prepare_subset.py` stratified split, `run_wb.py` result-to-`score.json` + `probe_traces.json` conversion, `artifact/tools/` syntax check).

### Task 6: Live Reproduction Attempt (or Graceful Fallback) + `README.md` + Pro Review + Merge
- Clone `Tencent/workbuddy-bench` if needed and test live `hy4` reproduction if API auth succeeds; if `hy4` returns 401/unavailable, run full end-to-end `Harness2` + `workbuddy_bench` dry-run/mock reproduction and document exact 1-command live run instructions once the API key is refreshed.
- Expand `README.md` with complete Chinese + English quickstart, architecture overview, M0–M2 usage (`log_parse`, `PiAgent`, `Harness2`, `workbuddy_bench`), `.env` setup, and security guarantees.
- Run full test suite (`uv run pytest tests/ -v`), dispatch fresh Pro code reviewer, fix any Critical/Important findings via TDD, merge into `main`, and push to `origin/main`.
