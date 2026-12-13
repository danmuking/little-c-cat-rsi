from __future__ import annotations

from rsi.contract import EvolveConfig
from rsi.improver.antigravity import AntigravityImprover
from rsi.improver.base import Improver
from rsi.improver.mock import MockImprover


def load_improver(evolve: EvolveConfig) -> Improver:
    spec = evolve.improver
    if spec.kind == "mock":
        script = spec.extra.get("script")
        return MockImprover(script=script if isinstance(script, list) else None)
    if spec.kind == "antigravity":
        return AntigravityImprover(
            command=spec.command,
            model=spec.model,
            effort=spec.effort,
        )
    raise ValueError(f"unsupported improver kind: {spec.kind}")
