from __future__ import annotations

from collections import Counter, defaultdict

from rsi.contract import AdapterConfig, EvidenceBundle, EvidenceCase, ScoreReportModel


def build_evidence_bundle(
    score_report: ScoreReportModel,
    adapter: AdapterConfig,
    *,
    parent_round: str = "seed",
    top_n_per_group: int = 5,
) -> EvidenceBundle:
    primary = adapter.score.primary
    dist: Counter[str] = Counter()
    by_group: dict[str, list[EvidenceCase]] = defaultdict(list)

    for case in score_report.cases:
        for f in case.failures:
            dist[f"{f.field}:{f.kind}"] += 1
        if case.failures or case.scores[primary] < 1.0:
            by_group[case.group].append(
                EvidenceCase(
                    case_id=case.case_id,
                    group=case.group,
                    primary_score=case.scores[primary],
                    failures=[f.model_dump(exclude_none=True) for f in case.failures],
                )
            )

    top_by_group: dict[str, list[EvidenceCase]] = {}
    for group in sorted(by_group.keys()):
        ranked = sorted(by_group[group], key=lambda c: (c.primary_score, c.case_id))
        top_by_group[group] = ranked[:top_n_per_group]

    return EvidenceBundle(
        parent_round=parent_round,
        primary_metric=primary,
        parent_primary_score=score_report.scores[primary],
        total_cases=len(score_report.cases),
        failure_code_distribution=dict(dist.most_common()),
        top_failures_by_group=top_by_group,
    )
