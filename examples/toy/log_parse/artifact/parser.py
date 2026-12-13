from __future__ import annotations

import json
import re
import sys
from pathlib import Path


def _load_patterns(path: Path) -> list[re.Pattern[str]]:
    patterns: list[re.Pattern[str]] = []
    if not path.exists():
        return patterns
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line == "patterns:":
            continue
        if line.startswith("- "):
            expr = line[2:].strip()
            if (expr.startswith("'") and expr.endswith("'")) or (expr.startswith('"') and expr.endswith('"')):
                expr = expr[1:-1]
            patterns.append(re.compile(expr))
    return patterns


def parse_line(line: str, patterns: list[re.Pattern[str]]) -> dict[str, str]:
    for pat in patterns:
        m = pat.search(line)
        if m:
            return {k: v for k, v in m.groupdict().items() if v is not None}
    return {}


def main() -> None:
    patterns = _load_patterns(Path(__file__).resolve().parent / "patterns.yml")
    line = sys.stdin.read().strip()
    result = parse_line(line, patterns)
    sys.stdout.write(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
