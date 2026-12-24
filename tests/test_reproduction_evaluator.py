from __future__ import annotations

from app.models import Evidence
from app.reproduction.evaluation import DefaultReproductionEvaluator
from app.reproduction.models import (
    MetricObservation,
    MetricTarget,
)


def _target(name: str = "mse", paper_value: float = 0.1) -> MetricTarget:
    return MetricTarget(
        name=name,
        paper_value=paper_value,
        paper_value_text=str(paper_value),
        evidence=[{"locator": "Table 1", "quote": str(paper_value), "page": 1}],
    )


def _observation(name: str = "mse", value: float = 0.1) -> MetricObservation:
    return MetricObservation(
        name=name,
        value=value,
        raw_text=f"{name}={value}",
        source=Evidence(kind="run_log", locator="stdout.log", quote=f"{name}={value}"),
    )


def test_all_matches_reproduce() -> None:
    evaluator = DefaultReproductionEvaluator(tolerance_relative=0.05)
    verdict = evaluator.evaluate(
        targets=[_target("mse", 0.1), _target("acc", 0.9)],
        observations=[_observation("mse", 0.1), _observation("acc", 0.9)],
    )

    assert verdict.status == "reproduced"
    assert len(verdict.comparisons) == 2
    assert all(c.status == "match" for c in verdict.comparisons)
    assert all(c.within_tolerance for c in verdict.comparisons)


def test_out_of_tolerance_is_mismatch() -> None:
    evaluator = DefaultReproductionEvaluator(tolerance_relative=0.05)
    verdict = evaluator.evaluate(
        targets=[_target("mse", 0.1)],
        observations=[_observation("mse", 0.2)],
    )

    assert verdict.status == "not_reproduced"
    comparison = verdict.comparisons[0]
    assert comparison.status == "mismatch"
    assert comparison.within_tolerance is False
    assert comparison.relative_error == 1.0


def test_missing_observation_is_inconclusive() -> None:
    evaluator = DefaultReproductionEvaluator(tolerance_relative=0.05)
    verdict = evaluator.evaluate(
        targets=[_target("mse", 0.1)],
        observations=[],
    )

    assert verdict.status == "inconclusive"
    comparison = verdict.comparisons[0]
    assert comparison.status == "missing"
    assert comparison.observation is None
    assert comparison.relative_error is None
    assert comparison.within_tolerance is None


def test_partial_match_is_inconclusive() -> None:
    evaluator = DefaultReproductionEvaluator(tolerance_relative=0.05)
    verdict = evaluator.evaluate(
        targets=[_target("mse", 0.1), _target("acc", 0.9)],
        observations=[_observation("mse", 0.1)],
    )

    assert verdict.status == "inconclusive"
    statuses = {c.target.name: c.status for c in verdict.comparisons}
    assert statuses == {"mse": "match", "acc": "missing"}


def test_matches_observation_name_case_insensitively() -> None:
    evaluator = DefaultReproductionEvaluator(tolerance_relative=0.05)
    verdict = evaluator.evaluate(
        targets=[_target("MSE", 0.1)],
        observations=[_observation("mse", 0.1)],
    )

    assert verdict.status == "reproduced"


def test_zero_paper_value_matches_zero_observation() -> None:
    evaluator = DefaultReproductionEvaluator(tolerance_relative=0.05)
    verdict = evaluator.evaluate(
        targets=[_target("mse", 0.0)],
        observations=[_observation("mse", 0.0)],
    )

    assert verdict.status == "reproduced"
    assert verdict.comparisons[0].relative_error == 0.0
    assert verdict.comparisons[0].within_tolerance is True


def test_zero_paper_value_mismatches_nonzero_observation() -> None:
    evaluator = DefaultReproductionEvaluator(tolerance_relative=0.05)
    verdict = evaluator.evaluate(
        targets=[_target("mse", 0.0)],
        observations=[_observation("mse", 1.0)],
    )

    assert verdict.status == "not_reproduced"
    assert verdict.comparisons[0].status == "mismatch"
    assert verdict.comparisons[0].relative_error is None


def test_empty_targets_are_inconclusive() -> None:
    evaluator = DefaultReproductionEvaluator()
    verdict = evaluator.evaluate(targets=[], observations=[])
    assert verdict.status == "inconclusive"
    assert verdict.comparisons == []
    assert verdict.summary


def test_custom_tolerance() -> None:
    loose = DefaultReproductionEvaluator(tolerance_relative=0.5)
    assert loose.evaluate(
        targets=[_target("mse", 0.1)],
        observations=[_observation("mse", 0.14)],
    ).status == "reproduced"

    strict = DefaultReproductionEvaluator(tolerance_relative=0.05)
    assert strict.evaluate(
        targets=[_target("mse", 0.1)],
        observations=[_observation("mse", 0.14)],
    ).status == "not_reproduced"
