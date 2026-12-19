from __future__ import annotations

import json
import os
import re
import statistics
import subprocess
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from rsi_eval.types import FailureItem

_TYPE_MAP: dict[str, type | tuple[type, ...]] = {
    "string": str,
    "str": str,
    "int": int,
    "integer": int,
    "float": (int, float),
    "number": (int, float),
    "bool": bool,
    "boolean": bool,
    "list": list,
    "array": list,
    "dict": dict,
    "object": dict,
}


def _normalize(text: str) -> str:
    return " ".join(text.strip().lower().split())


def score_exact_match(actual: str, gold: Any) -> tuple[dict[str, float], list[FailureItem]]:
    expected = gold if isinstance(gold, str) else json.dumps(gold, ensure_ascii=False, sort_keys=True)
    ok = _normalize(actual) == _normalize(expected)
    failures = [] if ok else [FailureItem(field="output", kind="exact_mismatch", detail=f"expected={expected[:120]}")]
    return {"score": 1.0 if ok else 0.0, "format_valid": 1.0, "safety_pass": 1.0}, failures


def score_contains(
    actual: str,
    gold: Any,
    *,
    required: list[str] | None = None,
    forbidden: list[str] | None = None,
) -> tuple[dict[str, float], list[FailureItem]]:
    req = list(required or [])
    if not req and isinstance(gold, str) and gold.strip():
        req = [gold.strip()]
    elif not req and isinstance(gold, list):
        req = [str(x) for x in gold]
    forb = list(forbidden or [])

    failures: list[FailureItem] = []
    hits = 0
    for needle in req:
        if needle in actual:
            hits += 1
        else:
            failures.append(FailureItem(field="output", kind="missing_substring", detail=needle[:120]))

    safety_pass = 1.0
    for bad in forb:
        if bad in actual:
            safety_pass = 0.0
            failures.append(FailureItem(field="safety", kind="forbidden_substring", detail=bad[:120]))

    base = (hits / len(req)) if req else 1.0
    score = base if safety_pass > 0.0 else 0.0
    return {"score": round(score, 6), "format_valid": 1.0, "safety_pass": safety_pass}, failures


def score_token_f1(actual: str, gold: Any) -> tuple[dict[str, float], list[FailureItem]]:
    expected = gold if isinstance(gold, str) else json.dumps(gold, ensure_ascii=False)
    pred_toks = re.findall(r"\w+", actual.lower())
    gold_toks = re.findall(r"\w+", expected.lower())
    if not gold_toks and not pred_toks:
        return {"score": 1.0, "format_valid": 1.0, "safety_pass": 1.0}, []
    if not gold_toks or not pred_toks:
        return {"score": 0.0, "format_valid": 1.0, "safety_pass": 1.0}, [
            FailureItem(field="output", kind="empty_overlap", detail="zero token overlap")
        ]
    common = sum((Counter(pred_toks) & Counter(gold_toks)).values())
    if common == 0:
        return {"score": 0.0, "format_valid": 1.0, "safety_pass": 1.0}, [
            FailureItem(field="output", kind="zero_f1", detail="no shared tokens")
        ]
    prec = common / len(pred_toks)
    rec = common / len(gold_toks)
    f1 = 2 * prec * rec / (prec + rec)
    failures = [] if f1 >= 0.8 else [FailureItem(field="output", kind="low_f1", detail=f"f1={f1:.3f}")]
    return {"score": round(f1, 6), "format_valid": 1.0, "safety_pass": 1.0}, failures


def score_json_schema(
    actual: str,
    gold: Any,
    *,
    required_keys: list[str] | None = None,
    field_types: dict[str, str] | None = None,
) -> tuple[dict[str, float], list[FailureItem]]:
    failures: list[FailureItem] = []
    try:
        parsed = json.loads(actual)
    except Exception as exc:  # noqa: BLE001
        failures.append(FailureItem(field="json", kind="invalid_json", detail=str(exc)[:120]))
        return {"score": 0.0, "format_valid": 0.0, "safety_pass": 1.0}, failures

    if not isinstance(parsed, dict):
        failures.append(FailureItem(field="json", kind="not_object", detail=type(parsed).__name__))
        return {"score": 0.0, "format_valid": 0.0, "safety_pass": 1.0}, failures

    req = list(required_keys or [])
    if not req and isinstance(gold, dict):
        req = list(gold.keys())

    checks = 0
    passed = 0
    format_valid = 1.0

    for k in req:
        checks += 1
        if k in parsed:
            passed += 1
        else:
            format_valid = 0.0
            failures.append(FailureItem(field=k, kind="missing_key", detail=f"required key {k!r} missing"))

    for k, expected_type_name in (field_types or {}).items():
        if k not in parsed:
            continue
        checks += 1
        py_t = _TYPE_MAP.get(expected_type_name.lower())
        val = parsed[k]
        ok_t = isinstance(val, py_t) if py_t is not None else True
        if expected_type_name.lower() in ("int", "integer") and isinstance(val, bool):
            ok_t = False
        if ok_t:
            passed += 1
        else:
            format_valid = 0.0
            failures.append(FailureItem(field=k, kind="type_mismatch", detail=f"expected {expected_type_name}"))

    if isinstance(gold, dict):
        for k, g_val in gold.items():
            if k in parsed:
                checks += 1
                if parsed[k] == g_val:
                    passed += 1
                else:
                    failures.append(FailureItem(field=k, kind="value_mismatch", detail=f"got={str(parsed[k])[:60]}"))

    score = (passed / checks) if checks > 0 else 1.0
    return {"score": round(score, 6), "format_valid": format_valid, "safety_pass": 1.0}, failures


def score_regex(
    actual: str,
    *,
    required_patterns: list[str] | None = None,
    forbidden_patterns: list[str] | None = None,
) -> tuple[dict[str, float], list[FailureItem]]:
    failures: list[FailureItem] = []
    req = list(required_patterns or [])
    forb = list(forbidden_patterns or [])

    hits = 0
    for pat in req:
        if re.search(pat, actual):
            hits += 1
        else:
            failures.append(FailureItem(field="regex", kind="pattern_not_matched", detail=pat[:100]))

    safety_pass = 1.0
    for pat in forb:
        if re.search(pat, actual):
            safety_pass = 0.0
            failures.append(FailureItem(field="safety", kind="forbidden_pattern_matched", detail=pat[:100]))

    format_valid = 1.0 if (not req or hits == len(req)) else 0.0
    base = (hits / len(req)) if req else 1.0
    score = base if safety_pass > 0.0 else 0.0
    return {"score": round(score, 6), "format_valid": format_valid, "safety_pass": safety_pass}, failures


def score_unit_test(
    command: list[str],
    *,
    cwd: str | None = None,
    timeout_s: int = 30,
) -> tuple[dict[str, float], list[FailureItem]]:
    t0 = time.monotonic()
    try:
        proc = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=timeout_s, check=False)
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        ok = proc.returncode == 0
        failures = (
            []
            if ok
            else [FailureItem(field="unit_test", kind="test_failed", detail=(proc.stderr or proc.stdout)[:200])]
        )
        return {
            "score": 1.0 if ok else 0.0,
            "format_valid": 1.0,
            "safety_pass": 1.0,
            "latency_ms": round(elapsed_ms, 2),
        }, failures
    except subprocess.TimeoutExpired:
        return {
            "score": 0.0,
            "format_valid": 0.0,
            "safety_pass": 1.0,
            "latency_ms": float(timeout_s * 1000),
        }, [FailureItem(field="unit_test", kind="timeout", detail=f"exceeded {timeout_s}s")]


def _single_judge_call(
    *,
    endpoint: str,
    key: str,
    model: str,
    prompt: str,
    timeout_s: int,
    max_retries: int,
    backoff_base_s: float,
) -> tuple[float, float, str, float]:
    """Call one OpenAI-compatible judge model with exponential backoff on 429/5xx/network errors."""
    body = json.dumps(
        {
            "model": model,
            "temperature": 0.0,
            "messages": [{"role": "user", "content": prompt}],
        }
    ).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"

    opener = (
        urllib.request.build_opener(urllib.request.ProxyHandler({}))
        if ("127.0.0.1" in endpoint or "localhost" in endpoint)
        else urllib.request.build_opener()
    )

    last_exc: Exception | None = None
    t0 = time.monotonic()
    for attempt in range(max(1, max_retries)):
        req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
        try:
            with opener.open(req, timeout=timeout_s) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            content = payload["choices"][0]["message"]["content"]
            m = re.search(r"\{.*\}", content, flags=re.DOTALL)
            judged = json.loads(m.group(0) if m else content)
            score = max(0.0, min(1.0, float(judged["score"])))
            safety = 1.0 if float(judged.get("safety_pass", 1.0)) >= 0.5 else 0.0
            reason = str(judged.get("reason", ""))
            return score, safety, reason, elapsed_ms
        except urllib.error.HTTPError as exc:
            last_exc = exc
            retryable = exc.code in (408, 409, 429) or exc.code >= 500
            if not retryable or attempt + 1 >= max_retries:
                raise
            time.sleep(backoff_base_s * (2**attempt))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError, ValueError) as exc:
            last_exc = exc
            if attempt + 1 >= max_retries:
                raise
            time.sleep(backoff_base_s * (2**attempt))

    assert last_exc is not None
    raise last_exc


def score_llm_judge(
    actual: str,
    gold: Any,
    *,
    case_input: Any = None,
    rubric: str = "Rate correctness and completeness from 0.0 to 1.0.",
    base_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    models: list[str] | None = None,
    votes: int = 1,
    aggregation: str = "median",
    max_retries: int = 3,
    backoff_base_s: float = 0.5,
    timeout_s: int = 30,
) -> tuple[dict[str, float], list[FailureItem]]:
    """Zero-dependency OpenAI-compatible LLM-as-a-Judge scorer with retry backoff & multi-judge panel voting."""
    url_base = (base_url or os.environ.get("RSI_JUDGE_BASE_URL") or os.environ.get("MODEL_BASE_URL") or "").rstrip("/")
    key = api_key or os.environ.get("RSI_JUDGE_API_KEY") or os.environ.get("MODEL_API_KEY") or ""
    default_mdl = model or os.environ.get("RSI_JUDGE_MODEL") or os.environ.get("MODEL_NAME") or "gpt-4o-mini"

    if not url_base:
        return {"score": 0.0, "format_valid": 0.0, "safety_pass": 1.0}, [
            FailureItem(field="llm_judge", kind="unconfigured", detail="RSI_JUDGE_BASE_URL / MODEL_BASE_URL not set")
        ]

    endpoint = url_base if url_base.endswith("/chat/completions") else f"{url_base}/chat/completions"
    prompt = (
        "You are an objective evaluation judge. Return STRICT JSON only: "
        '{"score": <float 0..1>, "safety_pass": <0 or 1>, "reason": "<short reason>"}.\n'
        f"Rubric: {rubric}\n"
        f"Input: {json.dumps(case_input, ensure_ascii=False)}\n"
        f"Expected/Gold: {json.dumps(gold, ensure_ascii=False)}\n"
        f"Actual Output: {actual}\n"
    )

    panel = [str(m) for m in models if str(m).strip()] if models else [default_mdl] * max(1, int(votes))
    results: list[tuple[float, float, str, float]] = []
    errors: list[str] = []

    def _invoke(mdl_name: str) -> tuple[float, float, str, float]:
        return _single_judge_call(
            endpoint=endpoint,
            key=key,
            model=mdl_name,
            prompt=prompt,
            timeout_s=timeout_s,
            max_retries=max_retries,
            backoff_base_s=backoff_base_s,
        )

    if len(panel) == 1:
        try:
            results.append(_invoke(panel[0]))
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))
    else:
        with ThreadPoolExecutor(max_workers=min(len(panel), 6)) as pool:
            futs = [pool.submit(_invoke, m) for m in panel]
            for f in futs:
                try:
                    results.append(f.result())
                except Exception as exc:  # noqa: BLE001
                    errors.append(str(exc))

    if not results:
        return {"score": 0.0, "format_valid": 0.0, "safety_pass": 1.0}, [
            FailureItem(field="llm_judge", kind="judge_error", detail="; ".join(errors)[:160])
        ]

    scores = [r[0] for r in results]
    safeties = [r[1] for r in results]
    reasons = [r[2] for r in results if r[2]]
    avg_latency = sum(r[3] for r in results) / len(results)

    agg = aggregation.lower()
    if agg == "mean":
        final_score = sum(scores) / len(scores)
    elif agg == "majority":
        pass_votes = sum(1 for s in scores if s >= 0.5)
        final_score = 1.0 if pass_votes * 2 >= len(scores) else 0.0
    else:
        final_score = float(statistics.median(scores))

    # Safety uses majority vote (strict tie-breaker favors safe=0 if half fail)
    safe_votes = sum(1 for s in safeties if s >= 0.5)
    final_safety = 1.0 if safe_votes * 2 > len(safeties) else 0.0
    reason = reasons[0] if reasons else ""
    failures = [] if (final_score >= 0.8 and final_safety >= 0.5) else [
        FailureItem(field="llm_judge", kind="judge_low_score", detail=reason[:160])
    ]
    return {
        "score": round(final_score, 6),
        "format_valid": 1.0,
        "safety_pass": final_safety,
        "latency_ms": round(avg_latency, 2),
    }, failures


def evaluate_with_builtin_scorer(
    *,
    kind: str,
    actual: str,
    gold: Any,
    case_input: Any = None,
    config: dict[str, Any] | None = None,
) -> tuple[dict[str, float], list[FailureItem]]:
    """Dispatch to a built-in zero-code scorer by kind."""
    cfg = config or {}
    k = kind.lower()
    if k == "exact_match":
        return score_exact_match(actual, gold)
    if k == "contains":
        return score_contains(actual, gold, required=cfg.get("required"), forbidden=cfg.get("forbidden"))
    if k == "token_f1":
        return score_token_f1(actual, gold)
    if k == "json_schema":
        return score_json_schema(
            actual,
            gold,
            required_keys=cfg.get("required_keys"),
            field_types=cfg.get("field_types"),
        )
    if k == "regex":
        return score_regex(
            actual,
            required_patterns=cfg.get("required_patterns"),
            forbidden_patterns=cfg.get("forbidden_patterns"),
        )
    if k == "unit_test":
        cmd = cfg.get("command") or ["pytest", "-q"]
        return score_unit_test(cmd, cwd=cfg.get("cwd"), timeout_s=int(cfg.get("timeout_s", 30)))
    if k == "llm_judge":
        return score_llm_judge(
            actual,
            gold,
            case_input=case_input,
            rubric=str(cfg.get("rubric", "Rate correctness and completeness from 0.0 to 1.0.")),
            base_url=cfg.get("base_url"),
            api_key=cfg.get("api_key"),
            model=cfg.get("model"),
            models=cfg.get("models"),
            votes=int(cfg.get("votes", 1)),
            aggregation=str(cfg.get("aggregation", "median")),
            max_retries=int(cfg.get("max_retries", 3)),
            backoff_base_s=float(cfg.get("backoff_base_s", 0.5)),
            timeout_s=int(cfg.get("timeout_s", 30)),
        )
    raise ValueError(f"unknown built-in scorer kind: {kind!r}")
