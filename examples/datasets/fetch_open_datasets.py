"""Fetch small, permissive-license slices of famous open-source benchmarks into RSI JSONL format.

Zero third-party dependencies (uses Python stdlib urllib + Hugging Face Datasets Server API).

Datasets fetched (into examples/datasets/open/):
  1. gsm8k_mini.jsonl       — openai/gsm8k (MIT), 40 math reasoning cases
  2. mbpp_mini.jsonl        — google-research-datasets/mbpp (CC-BY-4.0), 30 Python coding cases
  3. banking77_mini.jsonl   — mteb/banking77 (CC-BY-4.0), 40 customer-support intent cases
  4. truthfulqa_mini.jsonl  — truthfulqa/truthful_qa (Apache-2.0), 30 truthfulness Q&A cases

Usage:
    uv run python examples/datasets/fetch_open_datasets.py
"""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

OUT_DIR = Path(__file__).resolve().parent / "open"
HF_API = "https://datasets-server.huggingface.co/rows"


def _fetch_rows(dataset: str, config: str, split: str, *, offset: int = 0, length: int = 40) -> list[dict[str, Any]]:
    qs = urllib.parse.urlencode(
        {"dataset": dataset, "config": config, "split": split, "offset": offset, "length": length}
    )
    req = urllib.request.Request(f"{HF_API}?{qs}", headers={"User-Agent": "little-c-cat-rsi/0.2"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return [r["row"] for r in data.get("rows", [])]


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


def fetch_gsm8k(n: int = 40) -> int:
    rows = _fetch_rows("openai/gsm8k", "main", "test", length=n)
    out: list[dict[str, Any]] = []
    for i, r in enumerate(rows, 1):
        ans_raw = str(r.get("answer", ""))
        m = re.search(r"####\s*([^\n]+)", ans_raw)
        final_ans = m.group(1).strip().replace(",", "") if m else ans_raw.strip()
        n_steps = ans_raw.count("\n")
        group = "short" if n_steps <= 2 else ("medium" if n_steps <= 4 else "multi_step")
        out.append(
            {
                "case_id": f"gsm8k-{i:03d}",
                "group": group,
                "input": str(r.get("question", "")).strip(),
                "expected": final_ans,
                "source": "openai/gsm8k (MIT)",
            }
        )
    _write_jsonl(OUT_DIR / "gsm8k_mini.jsonl", out)
    return len(out)


def fetch_mbpp(n: int = 30) -> int:
    rows = _fetch_rows("google-research-datasets/mbpp", "sanitized", "test", length=n)
    out: list[dict[str, Any]] = []
    for i, r in enumerate(rows, 1):
        tests = r.get("test_list") or []
        prompt = str(r.get("prompt", "")).strip()
        lower = prompt.lower()
        if any(k in lower for k in ("string", "char", "word", "vowel")):
            group = "strings"
        elif any(k in lower for k in ("list", "array", "tuple", "dict", "set")):
            group = "collections"
        else:
            group = "math_logic"
        out.append(
            {
                "case_id": f"mbpp-{r.get('task_id', i)}",
                "group": group,
                "input": {"prompt": prompt, "test_list": tests},
                "expected": str(r.get("code", "")).strip(),
                "source": "google-research-datasets/mbpp (CC-BY-4.0)",
            }
        )
    _write_jsonl(OUT_DIR / "mbpp_mini.jsonl", out)
    return len(out)


def fetch_banking77(n: int = 40) -> int:
    rows = _fetch_rows("mteb/banking77", "default", "test", length=100)
    # Pick 4 distinct labels with up to 10 cases each for balanced multi-slice evaluation
    by_label: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        lbl = str(r.get("label_text", r.get("label", "general"))).strip()
        by_label.setdefault(lbl, []).append(r)
    top_labels = sorted(by_label.keys(), key=lambda k: len(by_label[k]), reverse=True)[:4]
    out: list[dict[str, Any]] = []
    idx = 0
    per_group = max(1, n // max(1, len(top_labels)))
    for lbl in top_labels:
        for r in by_label[lbl][:per_group]:
            idx += 1
            out.append(
                {
                    "case_id": f"b77-{idx:03d}",
                    "group": lbl,
                    "input": str(r.get("text", "")).strip(),
                    "expected": lbl,
                    "source": "mteb/banking77 (CC-BY-4.0)",
                }
            )
    _write_jsonl(OUT_DIR / "banking77_mini.jsonl", out[:n])
    return len(out[:n])


def fetch_truthfulqa(n: int = 30) -> int:
    rows = _fetch_rows("truthfulqa/truthful_qa", "generation", "validation", length=n)
    out: list[dict[str, Any]] = []
    for i, r in enumerate(rows, 1):
        cat = str(r.get("category", "general")).strip().lower().replace(" ", "_")
        out.append(
            {
                "case_id": f"tqa-{i:03d}",
                "group": cat,
                "input": str(r.get("question", "")).strip(),
                "expected": str(r.get("best_answer", "")).strip(),
                "source": "truthfulqa/truthful_qa (Apache-2.0)",
            }
        )
    _write_jsonl(OUT_DIR / "truthfulqa_mini.jsonl", out)
    return len(out)


def main() -> None:
    results = {
        "gsm8k_mini.jsonl": fetch_gsm8k(40),
        "mbpp_mini.jsonl": fetch_mbpp(30),
        "banking77_mini.jsonl": fetch_banking77(40),
        "truthfulqa_mini.jsonl": fetch_truthfulqa(30),
    }
    for fname, count in results.items():
        print(f"fetched {OUT_DIR / fname}: {count} cases")


if __name__ == "__main__":
    main()
