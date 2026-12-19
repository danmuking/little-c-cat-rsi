# little-c-cat-rsi

**English** | [简体中文](README.zh-CN.md) | [日本語](README.ja.md)

[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Tests](https://img.shields.io/badge/tests-152%20passed-38d9a9)](tests/unit)
[![MCP](https://img.shields.io/badge/MCP-JSON--RPC%202.0-7da6ff)](packages/rsi-core/src/rsi/mcp/server.py)
[![OpenAI Compatible](https://img.shields.io/badge/Serving-OpenAI%20API-f5b74f)](packages/rsi-core/src/rsi/hosting/manager.py)
[![Sponsor](https://img.shields.io/badge/Sponsor-%E2%9D%A4-ea4aaa?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/danmuking)

A business-agnostic, production-ready **Recursive Self-Improvement (RSI) Control Plane & Evaluation Platform**.

Provide **how your artifact runs**, **which files may change (`mutable`)**, and **your badcases / evaluator** — `little-c-cat-rsi` automates the full loop from data onboarding and multi-algorithm evolution to holdout verification, hosted serving, and online badcase flywheels.

![RSI Observatory — Overview & 8-Stage Chronometer](docs/images/01-overview-chronometer.png)

<details>
<summary><b>More Observatory Screenshots</b> (Trends, Polar Rose, HITL Regression, Hosting & Copilot)</summary>

| Evolution Trends & Cost Governance | Capability Slices (Polar Rose) |
| :---: | :---: |
| ![Trends](docs/images/02-trends-oscilloscope.png) | ![Slices](docs/images/03-slices-polar-rose.png) |
| **Case Regression & HITL Controls** | **Hosted Playground & Built-in AI Copilot** |
| ![HITL](docs/images/04-control-hitl-regression.png) | ![Hosting & Copilot](docs/images/05-hosting-and-copilot.png) |

</details>

---

## Highlights

- **Zero-Friction Onboarding & Datasets**: Import CSV/JSONL badcases via Web UI or `rsi onboard` with PII redaction, stratified `train`/`dev`/`holdout` splits, 7 zero-dependency scorers (including retryable multi-judge `llm_judge`), and ready-to-run [open-source mini datasets](examples/datasets/README.md) (GSM8K, MBPP, Banking77, TruthfulQA) and a reproducible [6-algorithm benchmark report](docs/BENCHMARKS.md).
- **10 Mainstream Coding Agents**: Native headless integration for **Antigravity** (`agy`), **Claude Code** (`claude`), **OpenAI Codex** (`codex`), **Cursor** (`cursor-agent`), **Gemini CLI** (`gemini`), **OpenCode**, **Aider**, **Pi Agent**, plus a generic `command` template — with live CLI availability probing & hot config in the browser.
- **6 Pluggable Evolution Algorithms**: `hill_climb`, `harness2` (Propose-Probe-Compose + `EXPERIENCE.md`), `gepa` (Pareto frontier + crossover), `successive_halving`, `hyperband` ([arXiv:1603.06560](https://arxiv.org/abs/1603.06560)), and `map_elites` (multi-island QD, [arXiv:1504.04909](https://arxiv.org/abs/1504.04909)), plus optional **ACE Playbook Memory** ([arXiv:2510.04618](https://arxiv.org/abs/2510.04618)).
- **Hard Constraints & Anti-Cheat Guardrails**: Multi-objective `gate.constraints` (latency, format, safety), offline Docker sandboxes (`--network none`), host-side `PolicyProxyServer`, and `diff_guard` reward-hacking defense.
- **Cost & Reliability Governance**: Budget circuit breakers (`max_cost_usd` / `max_tokens` / `max_wall_seconds`), content-addressed eval cache, and crash-safe SQLite WAL + JSONL ledger.
- **Rollout, Hosting & Flywheel**: One-click ZIP/PR export with case-level regression diff, OpenAI-compatible hosted serving (`/v1/chat/completions`) with rollback, and versioned online badcase feedback (`v2`, `v3`, …).
- **Agent-Native Control**: Built-in Web **AI Copilot** with HITL confirmation cards, plus a JSON-RPC 2.0 stdio **MCP Server** (`rsi mcp`) for Claude Code, Cursor, and Antigravity.

---

## Quickstart

Requires **Linux / WSL 2**, **Python 3.12+**, **[uv](https://docs.astral.sh/uv/)**, **git**, and **Docker** (for offline Docker adapters).

```bash
uv sync --all-packages
cd web && npm install && npm run build && cd ..
uv run rsi serve --adapter examples/toy/log_parse --port 8765
```

Open `http://127.0.0.1:8765` (click **加载演示数据** to explore immediately without an API key).

### Typical CLI Workflow

```bash
# 1. Onboard production badcases -> PII redaction -> stratified splits
uv run rsi onboard --source badcases.csv --out adapters/my_biz --scorer json_schema --algo hyperband

# 2. Run evolution, export rollout bundle, or publish hosted OpenAI-compatible endpoint
uv run rsi run --adapter adapters/my_biz --rounds 10
uv run rsi export --adapter adapters/my_biz --out ./release_my_biz
uv run rsi host --adapter adapters/my_biz --publish
```

### MCP Server Configuration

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

<details>
<summary><b>CLI Reference & Testing</b></summary>

| Command | Purpose |
| :--- | :--- |
| `rsi onboard` / `rsi new-adapter` | Create an adapter from CSV/JSONL badcases or a blank skeleton |
| `rsi validate` / `rsi baseline` | Validate contracts and record immutable seed scores |
| `rsi run` / `rsi status` / `rsi report` | Run evolution rounds and inspect ledger / champion state |
| `rsi intervene` / `rsi overseer` | Lock files, add rules, veto rounds, or inspect plateau alerts |
| `rsi export` / `rsi host` / `rsi feedback` | Export PR bundle, serve `/v1/chat/completions`, or merge online badcases |
| `rsi serve` / `rsi mcp` | Launch Web Observatory + APIs, or start stdio MCP server |

```bash
uv run pytest tests/unit/ -v   # 152 fast unit tests
```

</details>

---

## Support & Sponsorship

If `little-c-cat-rsi` helps your team ship more reliable agents or saves you engineering time, consider supporting its ongoing development:

- **GitHub Sponsors**: [github.com/sponsors/danmuking](https://github.com/sponsors/danmuking)
- **Buy Me a Coffee**: [buymeacoffee.com/danmuking](https://buymeacoffee.com/danmuking) *(placeholder — update link)*
- **Ko-fi**: [ko-fi.com/danmuking](https://ko-fi.com/danmuking) *(placeholder — update link)*
- **Afdian (爱发电)**: [afdian.com/a/danmuking](https://afdian.com/a/danmuking) *(placeholder — update link)*

Starring the repository and sharing issues/PRs are also hugely appreciated!
