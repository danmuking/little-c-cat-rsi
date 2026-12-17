from __future__ import annotations

import importlib

from rsi.algo.base import Algo
from rsi.algo.gepa import GepaAlgo
from rsi.algo.harness2 import Harness2Algo
from rsi.algo.hill_climb import HillClimbAlgo
from rsi.algo.hyperband import HyperbandAlgo, SuccessiveHalvingAlgo
from rsi.algo.map_elites import MapElitesAlgo


def load_algo(spec: str) -> Algo:
    if spec == "hill_climb":
        return HillClimbAlgo()
    if spec == "harness2":
        return Harness2Algo()
    if spec == "gepa":
        return GepaAlgo()
    if spec == "successive_halving":
        return SuccessiveHalvingAlgo()
    if spec == "hyperband":
        return HyperbandAlgo()
    if spec == "map_elites":
        return MapElitesAlgo()
    if spec.startswith("custom:"):
        target = spec[len("custom:") :]
        module_name, _, attr_name = target.rpartition(".")
        if not module_name or not attr_name:
            raise ValueError(f"invalid custom algo path: {spec}")
        mod = importlib.import_module(module_name)
        cls_or_obj = getattr(mod, attr_name)
        return cls_or_obj() if callable(cls_or_obj) else cls_or_obj
    raise ValueError(f"unknown algo: {spec}")
