# little-c-cat-rsi

Business-agnostic RSI control plane (`rsi-core`) and zero-dependency evaluation SDK (`rsi-eval`).

## Workspace Layout

- `packages/rsi-eval`: Lightweight evaluation SDK installed inside frozen business Docker images.
- `packages/rsi-core`: Control plane CLI (`rsi`), contracts, managed git worktree versioning, Docker hard-isolated runner, gate rules, and SQLite WAL + JSONL ledger.
- `examples/toy/log_parse`: Built-in toy adapter for M0/M1 end-to-end verification.

## Quickstart

```bash
uv sync --all-packages
uv run pytest tests/ -v
```
