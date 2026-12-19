# Small Datasets (`examples/datasets/`)

Ready-to-run small datasets for instant onboarding, local experimentation, and reproducible multi-algorithm benchmarking.

## Open-Source Benchmark Mini Slices (`examples/datasets/open/`)

Fetched from Hugging Face Datasets Server via [`fetch_open_datasets.py`](fetch_open_datasets.py) (zero third-party dependencies):

| Dataset | Upstream Source & License | Cases | Slices (`group`) | Recommended Scorer |
| :--- | :--- | :---: | :--- | :--- |
| `open/gsm8k_mini.jsonl` | [`openai/gsm8k`](https://huggingface.co/datasets/openai/gsm8k) (MIT) | 40 | `short`, `medium`, `multi_step` | `exact_match` |
| `open/mbpp_mini.jsonl` | [`google-research-datasets/mbpp`](https://huggingface.co/datasets/google-research-datasets/mbpp) (CC-BY-4.0) | 30 | `strings`, `collections`, `math_logic` | `unit_test` |
| `open/banking77_mini.jsonl` | [`mteb/banking77`](https://huggingface.co/datasets/mteb/banking77) (CC-BY-4.0) | 39 | 4 real banking intent slices | `exact_match` |
| `open/truthfulqa_mini.jsonl` | [`truthfulqa/truthful_qa`](https://huggingface.co/datasets/truthfulqa/truthful_qa) (Apache-2.0) | 30 | truthfulness categories | `token_f1` / `llm_judge` |

Re-fetch or resize slices anytime:
```bash
uv run python examples/datasets/fetch_open_datasets.py
```

## Synthetic Business Task Datasets (`examples/datasets/`)

| Dataset | Cases | Slices (`group`) | Recommended Scorer | Best For |
| :--- | :---: | :--- | :--- | :--- |
| `customer_support_json.jsonl` | 40 | `billing`, `refund`, `shipping`, `account` | `json_schema` | Multi-slice JSON triage, GEPA & MAP-Elites |
| `sql_safety_guard.jsonl` | 32 | `select`, `aggregation`, `join`, `injection_guard` | `regex` / `contains` | Hard `safety_pass` constraints & redline guardrails |
| `qa_summarization.jsonl` | 30 | `factual`, `numeric`, `refusal` | `token_f1` / `llm_judge` | Multi-judge voting & hallucination refusal |

## Quick Onboard Examples

```bash
# Open-source Banking77 intent classification (CC-BY-4.0)
uv run rsi onboard --source examples/datasets/open/banking77_mini.jsonl --out adapters/demo_banking77 --scorer exact_match --algo hyperband --improver codex

# Open-source GSM8K math reasoning (MIT)
uv run rsi onboard --source examples/datasets/open/gsm8k_mini.jsonl --out adapters/demo_gsm8k --scorer exact_match --algo gepa --improver claude_code

# Open-source TruthfulQA with multi-judge voting (Apache-2.0)
uv run rsi onboard --source examples/datasets/open/truthfulqa_mini.jsonl --out adapters/demo_truthfulqa --scorer llm_judge --algo map_elites --improver cursor
```
