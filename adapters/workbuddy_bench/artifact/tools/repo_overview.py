#!/usr/bin/env python3
"""Helper CLI placed on $PATH inside WorkBuddy Bench task containers."""
from __future__ import annotations

import os
from pathlib import Path


def main() -> None:
    root = Path.cwd()
    entries = sorted(p.name for p in root.iterdir() if not p.name.startswith(".git"))
    print("TOP_LEVEL:", ", ".join(entries[:40]))
    tests = sorted(str(p.relative_to(root)) for p in root.rglob("test_*.py"))
    print("PYTEST_FILES:", ", ".join(tests[:30]))
    print("CWD:", os.getcwd())


if __name__ == "__main__":
    main()
