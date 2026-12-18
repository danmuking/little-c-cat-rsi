# little-c-cat-rsi

[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Tests](https://img.shields.io/badge/unit%20tests-127%20passed-38d9a9)](tests/unit)
[![MCP](https://img.shields.io/badge/MCP-JSON--RPC%202.0-7da6ff)](packages/rsi-core/src/rsi/mcp/server.py)
[![OpenAI Compatible](https://img.shields.io/badge/Serving-OpenAI%20Compatible-f5b74f)](packages/rsi-core/src/rsi/hosting/manager.py)
[![Version](https://img.shields.io/badge/version-0.2.0-555555)](pyproject.toml)

A business-agnostic, production-ready **Recursive Self-Improvement (RSI) Control Plane & Evaluation Platform**.

Deliver three things — **how your artifact runs**, **which files may change (`mutable`)**, and **your badcases / evaluator** — and `little-c-cat-rsi` handles the entire closed loop: PII-sanitized stratified onboarding, multi-algorithm evolution, isolated sandboxed scoring, multi-objective hard constraints, reward-hacking defense, human-in-the-loop controls, one-click PR/bundle export, hosted champion serving, external MCP integration, and online badcase feedback flywheels.

![RSI Observatory — Overview & 8-Stage Chronometer](docs/images/01-overview-chronometer.png)

---

## Web Observatory Showcase

Launch the browser-native control plane with `uv run rsi serve --adapter <dir>` (no CLI required for daily business operation; click **加载演示数据** to explore immediately):

### Evolution Trends & Cost Governance (`±3σ` noise band, image & dataset version markers)
![Evolution Trends Oscilloscope](docs/images/02-trends-oscilloscope.png)

### Capability Slice Diagnostics (Polar Rose Radar & Bottleneck Ranking)
![Capability Slices Polar Rose](docs/images/03-slices-polar-rose.png)

### Case-Level Regression & Human-in-the-Loop Intervention Console
![Delivery Regression & HITL](docs/images/04-control-hitl-regression.png)

### Hosted Champion Playground, Online Badcase Flywheel & Built-in AI Copilot
![Hosted Playground & Built-in MCP Copilot](docs/images/05-hosting-and-copilot.png)

---

## Key Capabilities

### 1. Low-Barrier Business Onboarding (`rsi onboard` & Web Upload)
- Import raw production **CSV / JSONL / JSON** badcase logs in one command or directly in the browser (**新建评测**).
- Automatic **PII redaction** (`rsi.security.pii`) masks phone numbers, emails, ID cards, bank cards, Bearer/API keys, and IP addresses before data enters splits or prompts.
- Automatic **group-stratified disjoint `train` / `dev` / `holdout` splitting** prevents test-set leakage.
- **Zero-code built-in scorers** (`rsi_eval.scorers`, zero third-party dependencies): `exact_match`, `contains`, `token_f1`, `json_schema`, `regex`, `unit_test`, and OpenAI-compatible `llm_judge`.

### 2. Six Pluggable Evolution Algorithms
| Algorithm | `evolve.yaml` Key | Reference / Idea | Best For |
| :--- | :--- | :--- | :--- |
| **Hill Climb** | `algo: hill_climb` | Strict single-candidate monotonic improvement | Fast deterministic baselines |
| **Harness²** | `algo: harness2` | Parallel Propose × K → Probe(dev) → Contrastive Compose + `EXPERIENCE.md` | Agent harness & prompt synthesis |
| **GEPA** | `algo: gepa` | Pareto frontier pool + reflective minibatch mutation + complementary crossover | Multi-slice specialist balancing |
| **Successive Halving** | `algo: successive_halving` | Multi-fidelity tournament over nested stratified `dev` subsets ([arXiv:1603.06560](https://arxiv.org/abs/1603.06560)) | Expensive LLM/Agent evals |
| **Hyperband** | `algo: hyperband` | Cycles brackets $s_{\max} \to 0$ automatically across rounds ([arXiv:1603.06560](https://arxiv.org/abs/1603.06560)) | Unknown exploration-vs-budget trade-off |
| **MAP-Elites** | `algo: map_elites` | 2D Quality-Diversity archive + multi-island ring migration ([arXiv:1504.04909](https://arxiv.org/abs/1504.04909)) | Long-horizon diversity & escaping plateaus |

Custom algorithms can be loaded via `algo: custom:package.module.Attr`. Optional **ACE Playbook Memory** (`memory.ace`, [arXiv:2510.04618](https://arxiv.org/abs/2510.04618)) maintains structured helpful/harmful bullets across rounds.

### 3. Multi-Objective Hard Constraints & Anti-Cheat Guardrails
- **Hard constraints (`gate.constraints`)**: Enforce strict ceilings/floors on secondary metrics such as `format_valid: ">= 0.99"`, `safety_pass: ">= 1.0"`, and `latency_ms: "<= 1500"`.
- **Structural isolation**: Managed `.rsi/artifact.git` worktrees, strict `mutable` diff validation (rejecting symlinks, gitignored files, and stray commits), offline Docker sandboxes (`--network none`, `--read-only`, UID `nobody:65534`), and host-side `PolicyProxyServer` (strict tightening-only blocklist/allowlist merge, host-side `Authorization` injection, blocks `CONNECT`).
- **Reward-hacking defense (`diff_guard`)**: Blocks hardcoded `dev` `case_id`s, `holdout`/`sealed` path references, stripped Python assertions, and blacklisted URLs.

### 4. Cost & Latency Governance
- **Three-dimensional budget circuit breakers**: `max_cost_usd`, `max_tokens`, and `max_wall_seconds`.
- **Content-addressed evaluation cache (`CachedRunner`)**: Caches deterministic evaluations in `.rsi/eval_cache/` keyed by candidate tree hash, split, subset, image, and command.
- **Crash-safe checkpointing**: SQLite WAL + append-only `ledger.jsonl` support `SIGKILL` resume and deterministic champion replay.

### 5. Rollout Deliverables, Hosted Serving & Online Feedback Flywheel
- **One-click export (`rsi export` / ZIP download)**: Produces `artifact/` snapshot, unified `candidate.patch`, case-level `REGRESSION_REPORT.md` (fixed vs regressed cases), `PR_DESCRIPTION.md`, and `manifest.json`.
- **Hosted champion serving (`rsi host` & `/v1/chat/completions`)**: Publishes holdout-verified champions as immutable releases with instant rollback, OpenAI-compatible inference API, and an in-browser **Playground**.
- **Online badcase feedback flywheel (`rsi feedback` & `/api/feedback/*`)**: Ingests production badcases (with PII redaction and deduplication), stratified-merges into `dev`/`holdout`, explicitly bumps dataset versions (`v2`, `v3`, …) with refreshed `case_id` fingerprints, and annotates upgrades on the Trends chart.

### 6. External MCP Server & Built-in Web Copilot
- **`rsi mcp`**: Spec-compliant JSON-RPC 2.0 stdio MCP server exposing the unified read/write tool registry to external agents (Claude Code, Cursor, Antigravity).
- **Web AI Copilot (`AI 副驾驶`)**: Built into the browser Observatory, automatically runs read-only diagnostic tools and renders Human-in-the-Loop confirmation cards for write/control actions (locking files, adding rules, vetoing rounds, merging feedback, publishing releases, starting runs).

---

## Architecture

```mermaid
flowchart TD
  user["Browser Observatory / External MCP Agent / CLI"] --> ctrl["Unified Control Plane (FastAPI + RsiToolRegistry + MCP)"]
  ctrl --> sched["8-Stage Checkpointed Scheduler"]
  sched --> select["1. select"]
  select --> improve["2. improve (git worktree + PolicyProxy)"]
  improve --> validate["3. validate + diff_guard + HITL locks"]
  validate --> build["4. build"]
  build --> dev["5. evaluate_dev (Docker --network none / ExternalHarness + EvalCache)"]
  dev --> gate{"6. dev gate + hard constraints"}
  gate -->|promote| holdout["7. evaluate_holdout (isolated blind check)"]
  gate -->|reject / cheat| record["8. record_promote"]
  holdout --> hgate{"holdout accept_if"}
  hgate -->|promote| champ["promote champion"]
  hgate -->|overfit| record
  champ --> record
  record --> ledger[("SQLite WAL + ledger.jsonl + artifact.git")]

  champ --> host["Hosted Champion Serving (/v1/chat/completions & Playground)"]
  host -->|"Mark Badcase (PII redacted)"| fb["Feedback Inbox -> Stratified Dataset v2+"]
  fb --> sched
```

---

## Quickstart

Requires **Linux / WSL 2**, **Python 3.12+**, **[uv](https://docs.astral.sh/uv/)**, **git**, and **Docker** (for offline Docker adapters).

```bash
# 1. Install Python workspace dependencies
uv sync --all-packages

# 2. Build the React Observatory UI (Node 22+)
cd web && npm install && npm run build && cd ..

# 3. Launch the browser control plane (includes Demo Mode, Onboard, Run/Stop, HITL, Hosting & Copilot)
uv run rsi serve --adapter examples/toy/log_parse --port 8765
```

Open `http://127.0.0.1:8765` in your browser.

### One-Command Business Onboarding (CLI)

```bash
# Import production badcases (CSV/JSONL) -> auto PII redaction -> stratified train/dev/holdout -> built-in scorer
uv run rsi onboard \
  --source badcases.csv \
  --out adapters/my_biz \
  --scorer json_schema \
  --algo hyperband \
  --artifact-kind prompt

# Run evolution, intervene if needed, and export a rollout bundle
uv run rsi run --adapter adapters/my_biz --rounds 10
uv run rsi intervene --adapter adapters/my_biz --lock artifact/core_rules.py
uv run rsi export --adapter adapters/my_biz --out ./release_my_biz
```

### Hosted OpenAI-Compatible Serving & Feedback Loop

```bash
# Publish holdout-verified champion as active hosted release
uv run rsi host --adapter adapters/my_biz --publish

# Call via standard OpenAI Chat Completions API (while `rsi serve` is running)
curl -s http://127.0.0.1:8765/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"my_biz","messages":[{"role":"user","content":"test input"}]}'

# Feed an online badcase back and bump dataset version
uv run rsi feedback --adapter adapters/my_biz \
  --ingest-json '{"input":"edge case","expected":"correct","group":"billing"}'
uv run rsi feedback --adapter adapters/my_biz --merge
```

### Connect External AI Agents via MCP

Add to your MCP client configuration (Claude Code, Cursor, Antigravity):

```json
{
  "mcpServers": {
    "little-c-cat-rsi": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/little-c-cat-rsi", "rsi", "mcp", "--adapter", "examples/toy/log_parse"]
    }
  }
}
```

---

## CLI Command Reference

| Command | Description |
| :--- | :--- |
| `rsi onboard --source <csv\|jsonl> --out <dir>` | One-command business onboarding with PII redaction, stratified splits, and built-in scorers. |
| `rsi new-adapter <dir>` | Create a blank adapter skeleton (`adapter.yaml`, `evolve.yaml`, `artifact/`, `eval/`, `data/`). |
| `rsi validate --adapter <dir> [--policy p.yaml]` | Validate adapter, evolve, and optional global security policy contracts. |
| `rsi baseline --adapter <dir>` | Score the seed artifact on `dev` and `holdout` (saves immutable baseline snapshots for regression diffs). |
| `rsi run --adapter <dir> [--rounds N]` | Execute RSI rounds with budget circuit breakers, eval cache, and crash recovery. |
| `rsi status / report --adapter <dir>` | Replay champion status or dump full JSON ledger. |
| `rsi overseer --adapter <dir>` | Detect plateaus, overfit streaks, and cheat alerts (outer-loop directives). |
| `rsi intervene --adapter <dir>` | Human-in-the-Loop controls: `--lock`, `--unlock`, `--add-rule`, `--veto <round>`. |
| `rsi export --adapter <dir> --out <dir>` | Export `artifact/`, `candidate.patch`, `REGRESSION_REPORT.md`, `PR_DESCRIPTION.md`, and `manifest.json`. |
| `rsi host --adapter <dir>` | `--publish`, `--rollback <rel-id>`, or `--invoke <input>` on hosted champion releases. |
| `rsi feedback --adapter <dir>` | `--ingest-json` online badcases or `--merge` into versioned `dev`/`holdout` splits. |
| `rsi mcp --adapter <dir>` | Start JSON-RPC 2.0 stdio MCP server for external AI agents. |
| `rsi serve --adapter <dir> [--port 8765]` | Start full Web Observatory, control APIs, OpenAI-compatible serving, and Copilot backend. |

---

## Running Tests

```bash
# Fast unit test suite (127 tests covering contracts, all 6 algorithms, security, onboard, export, HITL, hosting, feedback, MCP & Copilot)
uv run pytest tests/unit/ -v

# Full suite including Docker M0 acceptance & M1 security isolation (requires built log_parse image)
docker build -f examples/toy/log_parse/eval/Dockerfile -t rsi-eval-logparse:2026.12.13 .
uv run pytest tests/ -v
```

## Repository Layout

```text
little-c-cat-rsi/
├── packages/
│   ├── rsi-eval/        # Zero-dependency evaluation SDK + built-in scorers
│   └── rsi-core/        # Control plane: CLI, Scheduler, 6 Algos, Security/PII, Onboard, Deliver, HITL, Hosting, Feedback, MCP, Copilot, FastAPI
├── web/                 # React 19 + TypeScript + Vite 6-screen Observatory UI
├── examples/toy/        # Built-in log_parse toy adapter (M0/M1 verification)
├── adapters/            # WorkBuddy Bench adapter (Pi Agent + Harness²)
├── docs/images/         # High-DPI Observatory UI screenshots
└── tests/               # Unit (127), integration, and security test suites
```
