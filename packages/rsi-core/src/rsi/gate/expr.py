from __future__ import annotations

import re

_EXPR_RE = re.compile(
    r"^\s*(>=|<=|>|<)\s*"
    r"(?:(champion)(?:\s*([+-])\s*(\d+(?:\.\d+)?))?|(-?\d+(?:\.\d+)?))\s*$"
)


def eval_accept_if(expr: str, value: float, champion: float) -> bool:
    """Safely evaluate a holdout accept_if comparison without eval().

    Supported grammar:
      - ``>= champion - 0.003``
      - ``> champion + 0.01``
      - ``>= champion``
      - ``>= 0.75``
    """
    m = _EXPR_RE.match(expr)
    if not m:
        raise ValueError(f"unsupported or unsafe accept_if expression: {expr!r}")

    op, champ_tok, sign, offset_str, literal_str = m.groups()
    if champ_tok is not None:
        threshold = champion
        if sign is not None and offset_str is not None:
            offset = float(offset_str)
            threshold = champion + offset if sign == "+" else champion - offset
    else:
        assert literal_str is not None
        threshold = float(literal_str)

    if op == ">=":
        return value >= threshold
    if op == ">":
        return value > threshold
    if op == "<=":
        return value <= threshold
    if op == "<":
        return value < threshold
    raise ValueError(f"unknown operator: {op}")
