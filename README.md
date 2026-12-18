<div align="center">

# little-c-cat-rsi

Business-agnostic control plane for recursive self-improvement.

[![GitHub stars](https://img.shields.io/github/stars/danmuking/little-c-cat-rsi)](https://github.com/danmuking/little-c-cat-rsi/stargazers)
[![GitHub forks](https://img.shields.io/github/forks/danmuking/little-c-cat-rsi)](https://github.com/danmuking/little-c-cat-rsi/forks)
[![GitHub watchers](https://img.shields.io/github/watchers/danmuking/little-c-cat-rsi)](https://github.com/danmuking/little-c-cat-rsi/watchers)
[![Last commit](https://img.shields.io/github/last-commit/danmuking/little-c-cat-rsi)](https://github.com/danmuking/little-c-cat-rsi/commits/main)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)](https://github.com/danmuking/little-c-cat-rsi/blob/main/pyproject.toml)
[![Repo size](https://img.shields.io/github/repo-size/danmuking/little-c-cat-rsi)](https://github.com/danmuking/little-c-cat-rsi)

<a href="https://www.star-history.com/#danmuking/little-c-cat-rsi&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=danmuking/little-c-cat-rsi&type=Date&theme=dark" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=danmuking/little-c-cat-rsi&type=Date" />
    <img alt="Star history of danmuking/little-c-cat-rsi" src="https://api.star-history.com/svg?repos=danmuking/little-c-cat-rsi&type=Date" />
  </picture>
</a>

</div>

Business-agnostic control plane for **recursive self-improvement (RSI)**. An adapter declares how an artifact runs, which files may change, and how a frozen evaluator scores it. The control plane then versions each candidate, runs it in an isolated sandbox, accepts a change only when the dev gate and the holdout gate both pass, and writes a replayable ledger.

Version **0.1.0** is declared in [`pyproject.toml`](pyproject.toml) and [`packages/rsi-core/pyproject.toml`](packages/rsi-core/pyproject.toml). Install from a checkout with [uv](https://docs.astral.sh/uv/).

## Key features

- **Closed loop.** Each round is checkpointed as `select` → `improve` → `validate` → `build` → `evaluate_dev` → `gate` → `evaluate_holdout` → `record_promote`. Holdout evaluation runs only after the dev gate returns `promote`.
- **Pluggable algorithms.** `hill_climb` (one candidate, strict improvement), `harness2` (propose × K, probe on dev, compose, keep the composed candidate only when its dev score is at least the best probe), `gepa` (Pareto pool, reflective minibatch mutation, complementary crossover), `successive_halving` / `hyperband` (multi-fidelity tournament over nested group-stratified dev subsets, arXiv:1603.06560), and `map_elites` (Quality-Diversity archive with multi-island ring migration, Mouret & Clune 2015). `algo: custom:package.module.Attr` loads another implementation of the same protocol.
- **Low-barrier business onboarding (`rsi onboard`).** Import raw business badcase CSV / JSONL / JSON logs with automatic PII redaction (`rsi.security.pii`), stratified disjoint `train`/`dev`/`holdout` splitting, and zero-code built-in scorers (`exact_match`, `contains`, `token_f1`, `json_schema`, `regex`, `unit_test`, `llm_judge` in `rsi_eval.scorers`).
- **Multi-objective hard constraints & reward-hacking guard.** `gate.constraints` enforces hard floors/ceilings on secondary metrics (e.g. `format_valid: ">= 0.99"`, `safety_pass: ">= 1.0"`, `latency_ms: "<= 1500"`). `diff_guard` blocks hardcoded dev `case_id`s, holdout path references, and stripped Python assertions.
- **Cost & latency governance.** Budget circuit breakers (`max_cost_usd`, `max_tokens`, `max_wall_seconds`), multi-fidelity screening (`hyperband`), and content-addressed evaluation caching (`CachedRunner` in `.rsi/eval_cache/`).
- **Rollout-ready deliverables (`rsi export`).** Generates `artifact/` snapshot, unified `candidate.patch`, case-level `REGRESSION_REPORT.md` (fixed vs regressed cases), `PR_DESCRIPTION.md`, and `manifest.json`.
- **Human-in-the-Loop controls (`rsi intervene` & Dashboard).** Lock critical files (`locked_paths`), inject mid-run business rules (`extra_rules`), inspect per-round unified diffs & case regressions, and manually veto rounds with automatic champion rollback.
- **Pluggable improvers.** `mock` (scripted, no model), `antigravity` (`agy -p … --output-format json`), and `piagent` (`pi --mode json` against an OpenAI-compatible endpoint). `piagent` reads credentials from the environment or the first `.env` it finds (`.env` is gitignored). Trace text is redacted.
- **ACE playbook memory.** Optional `memory.ace` (Agentic Context Engineering, arXiv:2510.04618). When enabled, the improver receives active bullets from `.rsi/ace/playbook.json` (id, section, helpful and harmful counts). After the round, a reflector records success and failure separately, including dev rejects, build and eval failures, and holdout overfit. A curator emits incremental deltas. A deterministic merge applies them, so the playbook is not rewritten as a whole. `enabled` defaults to false, which leaves `.rsi/EXPERIENCE.md` as the only experience file for `harness2` and `gepa`. `reflector: llm` with no configured model uses the offline extractor.
- **Dev and holdout gates.** Dev promotion requires strict improvement (`min_delta`, default `3 * noise.sigma`) and optional per-case regression tolerance. Holdout uses a constrained `accept_if` expression. `gate.holdout.every` must be `1`. `hill_climb` requires `budget.candidates_per_round: 1`.
- **Isolation.** Candidates live in git worktrees of `.rsi/artifact.git`. The diff check rejects paths outside `mutable`, unexpected commits, gitignored files, and symlinks that leave the worktree. The Docker runner forces `network: none`, a read-only root, CPU / memory / PID limits, and `no-new-privileges`. Build and smoke run as UID 65534 with all capabilities dropped. Eval containers stage the split at mode `0600`; `rsi_eval.spawn_unprivileged` drops the candidate process to UID 65534.
- **Host-side score checks.** A non-zero exit or a missing `score.json` fails the round. Schema v1 reports are checked for finite values, declared bounds, repeat counts, weighted-aggregate consistency, and a stable `case_id` fingerprint per split.
- **Ledger and traces.** SQLite (WAL) plus append-only `.rsi/ledger.jsonl`. `rsi status` and `rsi report` replay the champion from the JSONL. On the next `rsi run`, an unfinished round with no ledger record is cleaned up and executed again under the same round id. A round that already has a record is marked done.
- **Security policy.** Optional network allow/deny lists and a diff guard. A global policy passed with `--policy` can only be tightened by the adapter. Violations can record `cheat_detected`.
- **Read-only dashboard.** `rsi serve` exposes a FastAPI + SSE API. `web/` is the React UI.

## Architecture

```mermaid
flowchart TD
  cfg["adapter.yaml + evolve.yaml"] --> sched[Scheduler]
  sched --> select[select parent]
  select --> improve[improve in a worktree]
  improve --> validate[validate diff and policy]
  validate --> build[build / smoke]
  build --> dev[evaluate_dev]
  dev --> gate{dev gate}
  gate -->|promote| holdout[evaluate_holdout]
  gate -->|reject or other| record[record_promote]
  holdout --> hgate{holdout accept_if}
  hgate -->|promote| champ[move champion tag]
  hgate -->|overfit| record
  champ --> record
  record --> ledger[("ledger.db + ledger.jsonl")]

  algo["hill_climb · harness2 · gepa"] -.-> select
  improver["mock · antigravity · piagent"] -.-> improve
  repo[(".rsi/artifact.git")] -.-> improve
  playbook[(".rsi/ace/playbook.json")] -.-> improve
  record -.-> playbook
  runner["DockerRunner or ExternalHarnessRunner"] -.-> build
  runner -.-> dev
  runner -.-> holdout
```

`harness2` inserts a dev-only probe of K candidates and an optional compose step before the dev gate. `gepa` samples a parent from `.rsi/gepa_pool.json` and still withholds holdout until the dev gate promotes. `ExternalHarnessRunner` is for benchmarks that already sandbox each task; it applies the same score checks.

With `memory.ace.enabled: true`, the scheduler loads the playbook before `improve` and, after `record_promote`, reflects on that round's gate outcome. Discarded `harness2` probes are recorded too. The merge writes `.rsi/ace/playbook.json`, appends `.rsi/ace/deltas.jsonl`, and refreshes `.rsi/ace/PLAYBOOK.md`. `harness2` and `gepa` still append promote and overfit lines to `.rsi/EXPERIENCE.md`.

## Quickstart

Needs Linux (including WSL 2), Python 3.12+, uv, git, and Docker. Run commands from the repository root. The checked-in toy adapter uses `improver.kind: mock` with an empty script, so one round records `no_change` and does not call a model. Baseline and eval still need the frozen image.

```bash
uv sync --all-packages

docker build \
  -f examples/toy/log_parse/eval/Dockerfile \
  -t rsi-eval-logparse:2026.12.13 \
  .

uv run rsi validate --adapter examples/toy/log_parse
uv run rsi baseline --adapter examples/toy/log_parse
uv run rsi run --adapter examples/toy/log_parse --rounds 1
uv run rsi status --adapter examples/toy/log_parse
```

The image tag must match `evaluate.image` in [`examples/toy/log_parse/adapter.yaml`](examples/toy/log_parse/adapter.yaml). The toy split is 160 dev cases, 40 holdout cases, and 40 sealed cases. The round loop scores dev and holdout.

`tests/integration/test_m0_acceptance.py` scripts the mock improver through promote, reject, overfit, ledger replay, and a `SIGKILL` resume. That test needs the same image.

### Command reference

| Command | What it does |
| --- | --- |
| `rsi new-adapter <dir>` | Write a skeleton (`adapter.yaml`, `evolve.yaml`, `artifact/`, `eval/`, `data/`). |
| `rsi init --adapter <dir>` | Create `.rsi/artifact.git` and `ledger.db`. `baseline` / `run` initialize state if needed. |
| `rsi validate --adapter <dir> [--policy policy.yaml] [--export-schemas <dir>]` | Load `adapter.yaml` and `evolve.yaml`. Optionally load a global policy and write JSON Schemas. |
| `rsi baseline --adapter <dir>` | Score the seed artifact on dev and holdout. No improver call. |
| `rsi run --adapter <dir> [--rounds N] [--policy policy.yaml]` | Run until `N` rounds, `budget.rounds`, or `budget.max_cost_usd`. Resumes after an interrupt. |
| `rsi status --adapter <dir>` | Round count, promote count, replayed champion, total USD. |
| `rsi promote --adapter <dir> --round <id>` | Append a manual promote record and move the `champion` tag. |
| `rsi report --adapter <dir>` | JSON records plus the champion replayed from `ledger.jsonl`. |
| `rsi overseer --adapter <dir> [--plateau-rounds N] [--json] [--save]` | Report plateau, overfit-streak, and cheat directives. `--save` appends `.rsi/directives.jsonl`. |
| `rsi serve --adapter <dir> [--host 127.0.0.1] [--port 8765]` | Read-only dashboard API. |

`--state-dir` overrides the default `<adapter>/.rsi` on every command that keeps state.

### Optional: WorkBuddy Bench adapter

[`adapters/workbuddy_bench`](adapters/workbuddy_bench) is a separate adapter. It sets `algo: harness2`, `improver.kind: piagent`, and `evaluate.runner: external_harness`. Live runs need:

- a `pi` binary on `PATH` (the image Dockerfile installs `@mariozechner/pi-coding-agent`)
- `WB_BENCH_ROOT` pointing at a checkout of `Tencent/workbuddy-bench` (`eval/run_wb.py` calls `uv run ./scripts/run.sh --job <slug>` there)
- `MODEL_BASE_URL`, `MODEL_API_KEY`, and `MODEL_NAME` (see [`.env.example`](.env.example); `.env` is gitignored)
- task rows produced by the sampler below

```bash
docker build \
  -f adapters/workbuddy_bench/eval/Dockerfile.pi-mount \
  -t pi-agent-mount:local \
  .

uv run python adapters/workbuddy_bench/scripts/prepare_subset.py \
  --tasks-root /path/to/workbuddy-bench/tasks \
  --dev-size 12 \
  --holdout-size 4 \
  --seed 42

export WB_BENCH_ROOT=/path/to/workbuddy-bench
set -a && source .env && set +a

uv run rsi validate --adapter adapters/workbuddy_bench
uv run rsi baseline --adapter adapters/workbuddy_bench
uv run rsi run --adapter adapters/workbuddy_bench --rounds 3
uv run rsi report --adapter adapters/workbuddy_bench
```

`--out-dir` defaults to `adapters/workbuddy_bench/data`. The design note uses `datasets/wb-bench-code-v1.0/tasks` inside the external checkout as `--tasks-root`. The dataset stays in that checkout.

### Dashboard

```bash
uv run rsi serve --adapter examples/toy/log_parse --port 8765
```

The API is `GET /api/overview`, `/api/rounds`, `/api/trends`, `/api/slices`, and SSE `/api/stream`. To serve the UI from the same process, build it first:

```bash
cd web && npm install && npm run build
```

`npm run dev` proxies `/api` to `127.0.0.1:8765`.

## Core concepts and configuration

An adapter directory contains `adapter.yaml` (what is evaluated) and `evolve.yaml` (how it evolves). Both models reject unknown keys.

The toy evolution file is the minimal working example ([`examples/toy/log_parse/evolve.yaml`](examples/toy/log_parse/evolve.yaml)):

```yaml
adapter: log_parse
algo: hill_climb
improver:
  kind: mock
  timeout: 60
budget:
  rounds: 20
  candidates_per_round: 1
  max_cost_usd: 50.0
gate:
  require_strict_improvement: true
  min_delta: 0.015
  no_regression:
    per_sample: true
    tolerance: 0.02
  holdout:
    every: 1
    accept_if: ">= champion - 0.003"
sealed:
  report_only: true
memory:
  ace:
    enabled: true
    max_active_bullets: 48
    max_context_chars: 4000
    dedup_similarity: 0.82
    prune_min_utility: 0.25
    reflector: deterministic
```

`accept_if` accepts only a comparison against `champion` plus or minus a finite offset, or a finite literal (`>=`, `<=`, `>`, `<`).

`improver.kind` is `mock`, `antigravity`, or `piagent`. Model settings for `piagent` are `base_url_env` (default `MODEL_BASE_URL`), `api_key_env` (`MODEL_API_KEY`), `model_env` (`MODEL_NAME`), and `provider` (default `openai-compat`).

Algorithm blocks:

| Key | Used by | Role |
| --- | --- | --- |
| `harness2.probe_concurrency` | `harness2` | Parallel dev probes, 1–8. |
| `harness2.compose` | `harness2` | Contrastive compose when at least two probes survive. |
| `harness2.perspectives` | `harness2` | One prompt focus per candidate. |
| `harness2.experience_max_chars` | `harness2`, `gepa` | Cap for `.rsi/EXPERIENCE.md`. |
| `gepa.minibatch_size` | `gepa` | Cases in the reflection minibatch. |
| `gepa.minibatch_eval` | `gepa` | When true, screen on that minibatch before full dev. Default `false`. |
| `gepa.merge_prob` | `gepa` | Probability of trying a complementary crossover. |
| `gepa.frontier_by` | `gepa` | `case` or `group`. |
| `gepa.seed` | `gepa` | Parent and crossover sampling seed. |
| `memory.ace.enabled` | any | Read and update `.rsi/ace/playbook.json`. Default `false`. |
| `memory.ace.max_active_bullets` | ACE | Keep this many active bullets. Default `48`. Extra bullets are archived by utility, oldest id first on a tie. |
| `memory.ace.max_context_chars` | ACE | Character budget for bullets placed in the improver prompt. Default `4000`. |
| `memory.ace.max_context_bullets` | ACE | Maximum bullets in one prompt. Default `12`. |
| `memory.ace.dedup_similarity` | ACE | Token-overlap / sequence similarity at which a new lesson reinforces an existing bullet in the same section. Default `0.82`. |
| `memory.ace.prune_min_utility` | ACE | Prune when Laplace utility `(helpful + 1) / (helpful + harmful + 2)` falls below this. Default `0.25`. |
| `memory.ace.min_feedback_to_prune` | ACE | `helpful + harmful` observations required before that utility prune. Default `2`. |
| `memory.ace.reflector` | ACE | `deterministic` (default) or `llm`. `llm` uses the deterministic extractor when no reflector is injected or the call raises. |

Bullet sections are `strategy`, `failure_mode`, `overfit_warning`, and `domain_insight`. Status is `active`, `archived`, or `pruned`. A generator may mark a shown bullet with `helpful:<id>` or `harmful:<id>`, or return `bullet_feedback`. Those tags increment counts. They do not replace the bullet text. Near-duplicate lessons update or reinforce the existing id. History stays in `playbook.json` after archive or prune.

Core of the toy adapter ([`examples/toy/log_parse/adapter.yaml`](examples/toy/log_parse/adapter.yaml)). The file also sets `artifact.smoke_command`, `splits.sealed`, and `failure_codes`:

```yaml
name: log_parse
artifact:
  root: artifact/
  entry: artifact/parser.py
mutable:
  - artifact/patterns.yml
  - artifact/parser.py
evaluate:
  image: rsi-eval-logparse:2026.12.13
  command:
    - python3
    - /eval/main.py
    - --split
    - "{split}"
    - --manifest
    - "{manifest}"
    - --out
    - "{out}"
    - --repeats
    - "{repeats}"
    - --split-name
    - "{split_name}"
  network: none
  timeout: 120
splits:
  dev: data/dev.jsonl
  holdout: data/holdout.jsonl
manifest: data/cases.jsonl
score:
  primary: field_f1
  fields: [field_f1, exact_match]
noise:
  repeats: 3
  sigma: 0.005
```

`evaluate.network` is fixed to `none`. `evaluate.image` must carry an explicit tag other than `latest`. `evaluate.runner` is `docker` (default) or `external_harness`. Command placeholders are `{split}`, `{manifest}`, `{out}`, `{candidate}`, `{repeats}`, `{split_name}`, and `{subset_ids}`.

`score.primary` must appear in `score.fields`. Omitted bounds default to `[0.0, 1.0]`. The schema also accepts optional `splits.sealed` and `evolve.sealed.report_only`. Ledger records store `sealed.queried: false` until something fills that field; the round loop itself scores dev and holdout.

Gate decisions include `baseline`, `promote`, `reject`, `overfit`, `no_change`, `out_of_scope`, `build_failed`, `eval_invalid`, `timeout`, and `cheat_detected`.

### Security policy

Network precedence is blocklist, then allowlist, then `default_action`. Merging a global policy with the adapter policy unions blocklists, narrows allowlists, and keeps the stricter `default_action` and `on_violation`.

[`policy.example.yaml`](policy.example.yaml) is a full example. The keys are:

```yaml
security:
  network:
    default_action: deny          # deny | allow
    on_violation: reject_round    # reject_round | block_only
    blocklist: []
    allowlist: []                 # host, methods, paths
  diff_guard:
    enabled: true
    blocked_patterns: []          # regexes scanned against the candidate diff
```

During a round the scheduler starts a local proxy and sets `RSI_POLICY_PROXY_URL`. The proxy checks host, method, and path, refuses `CONNECT` when the default action is deny, injects `Authorization` on the host, and appends `.rsi/runs/<round_id>/proxy_audit.jsonl`. `on_violation: reject_round` records `cheat_detected`. `diff_guard` does the same when a blocked pattern matches the candidate diff.

Pass the same document to a run with `rsi run --adapter <dir> --policy policy.yaml`. The top-level key may be `security` or the policy mapping itself.

## Repository structure

```text
.
├── pyproject.toml                 # uv workspace, members: packages/*
├── .env.example
├── policy.example.yaml
├── packages/
│   ├── rsi-core/src/rsi/          # control plane and `rsi` CLI
│   │   ├── cli.py
│   │   ├── scheduler.py           # round loop and crash resume
│   │   ├── algo/                  # hill_climb, harness2, gepa
│   │   ├── memory/                # ACE playbook: reflect, curate, merge
│   │   ├── contract/              # adapter, evolve, score, ledger, security
│   │   ├── improver/              # mock, antigravity, piagent
│   │   ├── runner/                # docker, external_harness
│   │   ├── gate/
│   │   ├── ledger/
│   │   ├── security/
│   │   ├── versions/              # .rsi/artifact.git worktrees
│   │   ├── roles/                 # overseer
│   │   └── server/                # FastAPI dashboard
│   └── rsi-eval/src/rsi_eval/     # stdlib-only SDK copied into eval images
├── examples/toy/log_parse/        # toy adapter (mock improver, Docker eval)
├── adapters/workbuddy_bench/      # Harness² + Pi Agent external adapter
├── web/                           # Vite + React dashboard
├── docs/superpowers/              # design notes and implementation plans
└── tests/
    ├── unit/
    ├── integration/               # toy loop and SIGKILL resume
    └── security/                  # isolation and bad-score rejection
```

Per-adapter state under `<adapter>/.rsi/` includes `artifact.git`, `ledger.db`, `ledger.jsonl`, `worktrees/`, `runs/<round>/trace.jsonl`, and, when those algorithms run, `EXPERIENCE.md` and `gepa_pool.json`. With ACE enabled, the same directory also holds `ace/playbook.json`, `ace/deltas.jsonl`, and `ace/PLAYBOOK.md`.

## Development and testing

```bash
uv sync --all-packages

# Runners are mocked in this suite.
uv run pytest tests/unit -v

# Docker plus the toy image rsi-eval-logparse:2026.12.13.
uv run pytest tests/integration -v
uv run pytest tests/security -v

uv run pytest tests -v
```

`tests/unit` covers contracts, gates, the ledger, all three algorithms, ACE playbook merge and scheduler wiring, improvers, security policy and proxy, the dashboard API, and the WorkBuddy adapter. `tests/integration` runs the 20-round toy loop (promote, reject, overfit, JSONL replay) and a mid-round `SIGKILL` resume. `tests/security` rejects an out-of-scope edit, checks that build/eval cannot read the rubric or the staged split, and rejects three bad reports: a score outside bounds, a non-zero exit, and a repeat-count mismatch.

Export the Pydantic JSON Schemas with:

```bash
uv run rsi validate --adapter examples/toy/log_parse --export-schemas /tmp/rsi-schemas
```

## Roadmap

The tree implements the closed loop and container isolation, the three algorithms and improvers, ACE playbook memory, the external-harness runner, the WorkBuddy adapter, the overseer, and the read-only dashboard. Design notes and plans live in [`docs/superpowers/specs`](docs/superpowers/specs) and [`docs/superpowers/plans`](docs/superpowers/plans).

Those notes list scope that is still outside this repository: multi-tenant permissions, Kubernetes scheduling, and model training. There is no CI workflow in the tree.

## Contributing

There is no `CONTRIBUTING` file. Open a pull request against `main`.

Keep task-specific adapters under `adapters/` or `examples/`. The control-plane package is the shared loop, contracts, and runners. Run `uv run pytest tests/unit -v` before sending a change, and run the integration and security suites when the change touches the Docker runner, the toy evaluator, or isolation.

## License

This repository has no `LICENSE` file. No open-source license is granted until one is added.
