from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Iterator, Sequence
from typing import Protocol

from rsi_eval.caseset import CaseSet


class Sampler(Protocol):
    def __iter__(self) -> Iterator[int]: ...


class FullSampler:
    def __init__(self, caseset: CaseSet) -> None:
        self._length = len(caseset)

    def __iter__(self) -> Iterator[int]:
        return iter(range(self._length))


class StratifiedSampler:
    def __init__(self, caseset: CaseSet, *, per_group: int, seed: int = 0) -> None:
        if per_group <= 0:
            raise ValueError("per_group must be positive")
        by_group: dict[str, list[int]] = defaultdict(list)
        for idx in range(len(caseset)):
            by_group[caseset[idx].group].append(idx)
        rng = random.Random(seed)
        selected: list[int] = []
        for group in sorted(by_group.keys()):
            pool = list(by_group[group])
            rng.shuffle(pool)
            selected.extend(pool[:per_group])
        self._indices = selected

    def __iter__(self) -> Iterator[int]:
        return iter(self._indices)


class SubsetSampler:
    def __init__(self, caseset: CaseSet, *, ids: Sequence[str]) -> None:
        index_by_id = {caseset[i].case_id: i for i in range(len(caseset))}
        selected: list[int] = []
        for cid in ids:
            if cid not in index_by_id:
                raise KeyError(f"case_id not found in caseset: {cid}")
            selected.append(index_by_id[cid])
        self._indices = selected

    def __iter__(self) -> Iterator[int]:
        return iter(self._indices)
