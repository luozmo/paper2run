from __future__ import annotations

import json
from pathlib import Path

from app.models import Evidence
from app.reproduction.report import DefaultReproductionReportRenderer
from app.reproduction.models import (
    MetricComparison,
    MetricObservation,
    MetricTarget,
    ReproductionResult,
    ReproductionVerdict,
    RunResult,
    StageResult,
)


def _target() -> MetricTarget:
    return MetricTarget(
        name="mse",
        paper_value=0.056,
        paper_value_text="0.056",
        unit="MSE",
        evidence=[{"locator": "Table 9", "quote": "0.056", "page": 11}],
    )


def _observation() -> MetricObservation:
    return MetricObservation(
        name="mse",
        value=0.056,
        unit="MSE",
        raw_text="mse=0.056",
        source=Evidence(kind="run_log", locator="stdout.log", quote="mse=0.056"),
    )


def _result() -> ReproductionResult:
    target = _target()
    observation = _observation()
    verdict = ReproductionVerdict(
        status="reproduced",
        comparisons=[
            MetricComparison(
                target=target,
                observation=observation,
                relative_error=0.0,
                within_tolerance=True,
                status="match",
                reason="在容差内",
            )
        ],
        summary="复现成功：1/1 项指标匹配",
    )
    return ReproductionResult(
        experiment_name="demo",
        status="reproduced",
        stages=[
            StageResult(stage="experiment", status="completed", message="实验执行成功"),
            StageResult(stage="metrics", status="completed", message="已提取 1 项指标"),
        ],
        warnings=["demo warning"],
        experiment_run=RunResult(
            status="success",
            exit_code=0,
            command=["python", "train.py"],
            duration_seconds=1.5,
        ),
        observations=[observation],
        verdict=verdict,
    )


def test_render_writes_three_files(tmp_path: Path) -> None:
    renderer = DefaultReproductionReportRenderer()
    paths = renderer.render(result=_result(), output_dir=tmp_path)

    assert len(paths) == 3
    assert sorted(p.name for p in paths) == [
        "comparison.md",
        "reproduction.json",
        "reproduction_report.md",
    ]
    assert all(p.is_file() for p in paths)


def test_json_contains_full_result(tmp_path: Path) -> None:
    renderer = DefaultReproductionReportRenderer()
    renderer.render(result=_result(), output_dir=tmp_path)

    payload = json.loads((tmp_path / "reproduction.json").read_text(encoding="utf-8"))
    assert payload["status"] == "reproduced"
    assert payload["experiment_name"] == "demo"
    assert payload["verdict"]["status"] == "reproduced"
    assert payload["observations"][0]["value"] == 0.056


def test_markdown_report_contains_sections(tmp_path: Path) -> None:
    renderer = DefaultReproductionReportRenderer()
    renderer.render(result=_result(), output_dir=tmp_path)

    text = (tmp_path / "reproduction_report.md").read_text(encoding="utf-8")
    assert "复现报告：demo" in text
    assert "执行阶段" in text
    assert "实验运行" in text
    assert "python train.py" in text
    assert "指标对比" in text
    assert "demo warning" in text


def test_comparison_report_contains_metric_rows(tmp_path: Path) -> None:
    renderer = DefaultReproductionReportRenderer()
    renderer.render(result=_result(), output_dir=tmp_path)

    text = (tmp_path / "comparison.md").read_text(encoding="utf-8")
    assert "论文/本地结果对比" in text
    assert "mse" in text
    assert "0.056" in text


def test_render_without_verdict(tmp_path: Path) -> None:
    renderer = DefaultReproductionReportRenderer()
    result = ReproductionResult(
        experiment_name="demo",
        status="failed",
        stages=[
            StageResult(stage="experiment", status="failed", message="执行失败"),
        ],
    )
    paths = renderer.render(result=result, output_dir=tmp_path)

    assert len(paths) == 3
    comparison = (tmp_path / "comparison.md").read_text(encoding="utf-8")
    assert "未生成复现判定" in comparison


def test_render_creates_missing_output_dir(tmp_path: Path) -> None:
    renderer = DefaultReproductionReportRenderer()
    output_dir = tmp_path / "nested" / "reproduction"
    paths = renderer.render(result=_result(), output_dir=output_dir)

    assert all(p.is_file() for p in paths)
