"""Compare observed metrics against paper targets with a tolerance."""

from __future__ import annotations

from app.reproduction.models import (
    MetricComparison,
    MetricObservation,
    MetricTarget,
    ReproductionVerdict,
)

_STATUS_LABELS = {
    "reproduced": "复现成功",
    "not_reproduced": "复现失败",
    "inconclusive": "无法确定",
    "needs_human": "需要人工判断",
}


class DefaultReproductionEvaluator:
    """Compare local metrics with paper targets and relative tolerance.

    ``tolerance_relative`` is the maximum allowed relative error. The workflow
    protocol only passes targets and observations, so a single default applies
    to every target; it can be overridden at construction time.
    """

    DEFAULT_TOLERANCE_RELATIVE = 0.10

    def __init__(self, tolerance_relative: float = DEFAULT_TOLERANCE_RELATIVE):
        self.tolerance_relative = tolerance_relative

    def evaluate(
        self,
        *,
        targets: list[MetricTarget],
        observations: list[MetricObservation],
    ) -> ReproductionVerdict:
        by_name: dict[str, MetricObservation] = {}
        for observation in observations:
            by_name[observation.name.casefold()] = observation

        comparisons = [
            self._compare(target, by_name.get(target.name.casefold()))
            for target in targets
        ]
        status = _verdict_status(comparisons)
        return ReproductionVerdict(
            status=status,
            comparisons=comparisons,
            summary=_summary(comparisons, status),
        )

    def _compare(
        self,
        target: MetricTarget,
        observation: MetricObservation | None,
    ) -> MetricComparison:
        if observation is None:
            return MetricComparison(
                target=target,
                observation=None,
                relative_error=None,
                within_tolerance=None,
                status="missing",
                reason="运行结果中未提取到该指标",
            )

        paper = target.paper_value
        value = observation.value
        if paper == 0:
            if value == 0:
                return MetricComparison(
                    target=target,
                    observation=observation,
                    relative_error=0.0,
                    within_tolerance=True,
                    status="match",
                    reason="论文目标与本地结果均为 0，判定一致",
                )
            return MetricComparison(
                target=target,
                observation=observation,
                relative_error=None,
                within_tolerance=False,
                status="mismatch",
                reason=f"论文目标为 0，本地结果为 {value}",
            )

        relative_error = abs(value - paper) / abs(paper)
        within = relative_error <= self.tolerance_relative
        return MetricComparison(
            target=target,
            observation=observation,
            relative_error=relative_error,
            within_tolerance=within,
            status="match" if within else "mismatch",
            reason=(
                f"相对误差 {relative_error:.2%}，"
                f"{'在' if within else '超出'}容差 {self.tolerance_relative:.0%}"
            ),
        )


def _verdict_status(comparisons: list[MetricComparison]) -> str:
    if not comparisons:
        return "inconclusive"
    if any(c.status == "mismatch" for c in comparisons):
        return "not_reproduced"
    if any(c.status in {"missing", "inconclusive"} for c in comparisons):
        return "inconclusive"
    return "reproduced"


def _summary(comparisons: list[MetricComparison], status: str) -> str:
    total = len(comparisons)
    matched = sum(1 for c in comparisons if c.status == "match")
    mismatched = sum(1 for c in comparisons if c.status == "mismatch")
    missing = sum(1 for c in comparisons if c.status == "missing")
    parts = [f"{matched}/{total} 项指标匹配"]
    if mismatched:
        parts.append(f"{mismatched} 项不匹配")
    if missing:
        parts.append(f"{missing} 项缺失")
    return f"{_STATUS_LABELS.get(status, status)}：{'，'.join(parts)}"
