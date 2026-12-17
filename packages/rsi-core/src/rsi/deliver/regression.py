from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass
from typing import Any

from rsi.contract import ScoreReportModel


@dataclass(frozen=True)
class CaseDiffEntry:
    case_id: str
    group: str
    baseline_score: float
    candidate_score: float
    delta: float
    status: str  # fixed | regressed | improved | degraded | unchanged
    baseline_failed: bool
    candidate_failed: bool


@dataclass(frozen=True)
class RegressionReport:
    primary_metric: str
    split: str
    baseline_score: float
    candidate_score: float
    delta: float
    total_cases: int
    fixed: int
    regressed: int
    improved: int
    degraded: int
    unchanged: int
    by_group: dict[str, dict[str, Any]]
    cases: list[CaseDiffEntry]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compare_score_reports(
    baseline: ScoreReportModel,
    candidate: ScoreReportModel,
    *,
    primary: str,
    pass_threshold: float = 0.8,
    eps: float = 1e-6,
) -> RegressionReport:
    """Compare baseline vs candidate ScoreReportModel case-by-case."""
    base_by_id = {c.case_id: c for c in baseline.cases}
    cand_by_id = {c.case_id: c for c in candidate.cases}
    all_ids = sorted(set(base_by_id.keys()) | set(cand_by_id.keys()))

    entries: list[CaseDiffEntry] = []
    counts = {"fixed": 0, "regressed": 0, "improved": 0, "degraded": 0, "unchanged": 0}
    grp_acc: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "baseline_sum": 0.0, "candidate_sum": 0.0, "fixed": 0, "regressed": 0}
    )

    for cid in all_ids:
        b = base_by_id.get(cid)
        c = cand_by_id.get(cid)
        if b is None or c is None:
            continue
        b_s = float(b.scores.get(primary, 0.0))
        c_s = float(c.scores.get(primary, 0.0))
        delta = round(c_s - b_s, 6)
        b_fail = bool(b.failures) or b_s < pass_threshold
        c_fail = bool(c.failures) or c_s < pass_threshold

        if b_fail and not c_fail and delta > eps:
            status = "fixed"
        elif not b_fail and c_fail and delta < -eps:
            status = "regressed"
        elif delta > eps:
            status = "improved"
        elif delta < -eps:
            status = "degraded"
        else:
            status = "unchanged"

        counts[status] += 1
        g = grp_acc[c.group]
        g["count"] += 1
        g["baseline_sum"] += b_s
        g["candidate_sum"] += c_s
        if status == "fixed":
            g["fixed"] += 1
        elif status == "regressed":
            g["regressed"] += 1

        entries.append(
            CaseDiffEntry(
                case_id=cid,
                group=c.group,
                baseline_score=b_s,
                candidate_score=c_s,
                delta=delta,
                status=status,
                baseline_failed=b_fail,
                candidate_failed=c_fail,
            )
        )

    by_group: dict[str, dict[str, Any]] = {}
    for gname, g in sorted(grp_acc.items()):
        n = g["count"] or 1
        b_avg = g["baseline_sum"] / n
        c_avg = g["candidate_sum"] / n
        by_group[gname] = {
            "count": g["count"],
            "baseline": round(b_avg, 6),
            "candidate": round(c_avg, 6),
            "delta": round(c_avg - b_avg, 6),
            "fixed": g["fixed"],
            "regressed": g["regressed"],
        }

    b_agg = float(baseline.scores.get(primary, 0.0))
    c_agg = float(candidate.scores.get(primary, 0.0))
    return RegressionReport(
        primary_metric=primary,
        split=candidate.split,
        baseline_score=b_agg,
        candidate_score=c_agg,
        delta=round(c_agg - b_agg, 6),
        total_cases=len(entries),
        fixed=counts["fixed"],
        regressed=counts["regressed"],
        improved=counts["improved"],
        degraded=counts["degraded"],
        unchanged=counts["unchanged"],
        by_group=by_group,
        cases=entries,
    )


def render_regression_markdown(
    dev_report: RegressionReport,
    holdout_report: RegressionReport | None = None,
) -> str:
    lines = [
        "# Case-Level Regression Report",
        "",
        "## Summary",
        "",
        "| Split | Primary Metric | Baseline | Candidate | Delta | Fixed | Regressed | Improved | Degraded |",
        "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        f"| `{dev_report.split}` | `{dev_report.primary_metric}` | {dev_report.baseline_score:.4f} | {dev_report.candidate_score:.4f} | {dev_report.delta:+.4f} | {dev_report.fixed} | {dev_report.regressed} | {dev_report.improved} | {dev_report.degraded} |",
    ]
    if holdout_report is not None:
        lines.append(
            f"| `{holdout_report.split}` | `{holdout_report.primary_metric}` | {holdout_report.baseline_score:.4f} | {holdout_report.candidate_score:.4f} | {holdout_report.delta:+.4f} | {holdout_report.fixed} | {holdout_report.regressed} | {holdout_report.improved} | {holdout_report.degraded} |"
        )

    lines.extend(["", "## By Slice (Dev)", "", "| Group | Cases | Baseline | Candidate | Delta | Fixed | Regressed |", "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |"])
    for gname, g in dev_report.by_group.items():
        lines.append(
            f"| `{gname}` | {g['count']} | {g['baseline']:.4f} | {g['candidate']:.4f} | {g['delta']:+.4f} | {g['fixed']} | {g['regressed']} |"
        )

    fixed_cases = [c for c in dev_report.cases if c.status == "fixed"]
    regressed_cases = [c for c in dev_report.cases if c.status == "regressed"]

    lines.extend(["", f"## Fixed Cases ({len(fixed_cases)})", ""])
    if not fixed_cases:
        lines.append("_None._")
    else:
        lines.append("| Case ID | Group | Baseline | Candidate | Delta |")
        lines.append("| :--- | :--- | ---: | ---: | ---: |")
        for c in fixed_cases[:50]:
            lines.append(f"| `{c.case_id}` | `{c.group}` | {c.baseline_score:.4f} | {c.candidate_score:.4f} | {c.delta:+.4f} |")

    lines.extend(["", f"## Regressed Cases ({len(regressed_cases)})", ""])
    if not regressed_cases:
        lines.append("_Zero regressions detected._")
    else:
        lines.append("| Case ID | Group | Baseline | Candidate | Delta |")
        lines.append("| :--- | :--- | ---: | ---: | ---: |")
        for c in regressed_cases[:50]:
            lines.append(f"| `{c.case_id}` | `{c.group}` | {c.baseline_score:.4f} | {c.candidate_score:.4f} | {c.delta:+.4f} |")

    return "\n".join(lines) + "\n"
