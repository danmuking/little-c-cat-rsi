from __future__ import annotations

from rsi.contract import EvolveConfig
from rsi.improver.antigravity import AntigravityImprover
from rsi.improver.base import Improver
from rsi.improver.mock import MockImprover
from rsi.improver.piagent import PiAgentImprover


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
    if spec.kind == "piagent":
        return PiAgentImprover(
            command=spec.command,
            model=spec.model,
            base_url=spec.base_url,
            base_url_env=spec.base_url_env,
            api_key_env=spec.api_key_env,
            model_env=spec.model_env,
            provider=spec.provider,
        )
    raise ValueError(f"unsupported improver kind: {spec.kind}")
