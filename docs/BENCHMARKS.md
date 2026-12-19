# Multi-Algorithm RSI Benchmark Report

Reproducible side-by-side comparison of all **6 built-in evolution algorithms** running through the real `Scheduler`, isolated git worktrees, `rsi_eval` `json_schema` scorer, and blind `holdout` gate.

## Setup

- **Dataset**: [`examples/datasets/customer_support_json.jsonl`](../examples/datasets/customer_support_json.jsonl) (40 cases across 4 balanced slices: `billing`, `refund`, `shipping`, `account` → stratified `dev` + `holdout` splits)
- **Scorer**: `json_schema` (primary `score` + `format_valid` + `safety_pass`)
- **Budget**: `6` rounds per algorithm, identical deterministic stochastic proposer (`seed=42`), `eval_cache: false` (to measure raw algorithmic evaluation cost)

## Measured Results

| Algorithm | Seed Dev → Final Dev (`Δ`) | Seed Holdout → Final Holdout (`Δ`) | Promotes / Rounds | Dev Case Evals | Holdout Case Evals | Est. Tokens | Wall (s) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`hill_climb`** | `0.717` → **`0.908`** (`+0.192`) | `0.764` → **`0.944`** (`+0.181`) | 4 / 6 | 80 | 48 | 6,238 | 3.29s |
| **`harness2`** | `0.717` → **`0.992`** (`+0.275`) | `0.764` → **`1.000`** (`+0.236`) | 3 / 6 | 360 | 36 | 23,784 | 4.29s |
| **`gepa`** | `0.717` → **`0.875`** (`+0.158`) | `0.764` → **`0.903`** (`+0.139`) | 3 / 6 | 104 | 36 | 6,238 | 3.28s |
| **`successive_halving`** | `0.717` → **`0.992`** (`+0.275`) | `0.764` → **`1.000`** (`+0.236`) | 5 / 6 | 350 | 60 | 24,859 | 5.79s |
| **`hyperband`** | `0.717` → **`0.992`** (`+0.275`) | `0.764` → **`1.000`** (`+0.236`) | 5 / 6 | 330 | 60 | 20,372 | 3.78s |
| **`map_elites`** | `0.717` → **`0.842`** (`+0.125`) | `0.764` → **`0.861`** (`+0.097`) | 3 / 6 | 80 | 36 | 6,238 | 3.29s |

## Key Takeaways

- **`hill_climb`**: Lowest per-round evaluation cost, clean deterministic baseline, but converges more slowly when proposals have noisy regressions.
- **`harness2`**: Parallel Propose × K + Contrastive Compose reaches peak Dev & Holdout scores in the fewest rounds by synthesizing complementary improvements across probes.
- **`gepa`**: Two-stage minibatch screening rejects weak mutations before full `dev` evaluation, while its group-level Pareto frontier preserves slice specialists for crossover.
- **`successive_halving` & `hyperband`**: Multi-fidelity tournaments screen 4 candidates starting at 25% of `dev`, saving significant evaluation budget compared to full-split K-candidate evaluation.
- **`map_elites`**: Maintains a 2D Quality-Diversity archive across islands with periodic ring migration, resisting local optima over long horizons.

## Reproduce Locally

```bash
uv run python benchmarks/run_algo_benchmark.py --write-doc docs/BENCHMARKS.md
```
