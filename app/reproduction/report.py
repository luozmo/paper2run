"""Export reproduction results as JSON, Markdown and comparison reports."""

from __future__ import annotations

from pathlib import Path

from app.reproduction.models import (
    MetricComparison,
    ReproductionResult,
    ReproductionVerdict,
    StageResult,
)

_STAGE_LABELS = {
    "completed": "完成",
    "skipped": "跳过",
    "not_configured": "未配置",
    "failed": "失败",
}

_STATUS_LABELS = {
    "reproduced": "复现成功",
    "not_reproduced": "复现失败",
    "incomplete": "未完成",
    "failed": "失败",
}

_VERDICT_LABELS = {
    "reproduced": "复现成功",
    "not_reproduced": "复现失败",
    "inconclusive": "无法确定",
    "needs_human": "需要人工判断",
}

_COMPARISON_LABELS = {
    "match": "匹配",
    "mismatch": "不匹配",
    "missing": "缺失",
    "inconclusive": "无法确定",
}


class DefaultReproductionReportRenderer:
    """Render a reproduction result into JSON and Markdown files.

    Produces three files inside ``output_dir``:

    - ``reproduction.json``: the complete structured result;
    - ``reproduction_report.md``: a human-readable report with stages,
      experiment run, metric comparison and warnings;
    - ``comparison.md``: the paper-versus-local metric comparison.
    """

    def render(
        self,
        *,
        result: ReproductionResult,
        output_dir: Path,
    ) -> list[Path]:
        root = Path(output_dir)
        root.mkdir(parents=True, exist_ok=True)
        paths: list[Path] = []

        json_path = root / "reproduction.json"
        json_path.write_text(result.model_dump_json(indent=2), encoding="utf-8")
        paths.append(json_path)

        report_path = root / "reproduction_report.md"
        report_path.write_text(self._render_report(result), encoding="utf-8")
        paths.append(report_path)

        comparison_path = root / "comparison.md"
        comparison_path.write_text(
            self._render_comparison(result), encoding="utf-8"
        )
        paths.append(comparison_path)

        return paths

    def _render_report(self, result: ReproductionResult) -> str:
        lines = [
            f"# 复现报告：{result.experiment_name}",
            "",
            f"- 总体状态：**{_STATUS_LABELS.get(result.status, result.status)}**",
        ]
        if result.verdict is not None:
            lines.append(
                f"- 复现判定：**"
                f"{_VERDICT_LABELS.get(result.verdict.status, result.verdict.status)}**"
            )
            lines.append(f"- 判定说明：{result.verdict.summary}")
        lines.extend(["", "## 执行阶段", "", _stages_table(result.stages)])

        if result.experiment_run is not None:
            lines.extend(["", "## 实验运行", ""])
            run = result.experiment_run
            lines.append(f"- 命令：`{' '.join(run.command) or '-'}`")
            lines.append(f"- 退出码：{run.exit_code if run.exit_code is not None else '-'}")
            lines.append(
                f"- 耗时：{run.duration_seconds if run.duration_seconds is not None else '-'} 秒"
            )
            if run.log_path:
                lines.append(f"- 运行记录：`{run.log_path}`")

        if result.dataset is not None:
            lines.extend(["", "## 数据集", ""])
            lines.append(
                f"- {result.dataset.name}：{result.dataset.status}"
                + (f"（{result.dataset.local_path}）" if result.dataset.local_path else "")
            )

        if result.verdict is not None and result.verdict.comparisons:
            lines.extend(["", "## 指标对比", "", _comparison_table(result.verdict)])

        if result.warnings:
            lines.extend(["", "## 警告", ""])
            lines.extend(f"- {warning}" for warning in result.warnings)

        lines.append("")
        return "\n".join(lines)

    def _render_comparison(self, result: ReproductionResult) -> str:
        lines = [
            f"# 论文/本地结果对比",
            "",
            f"实验：**{result.experiment_name}**",
            "",
        ]
        if result.verdict is None:
            lines.append("_未生成复现判定。_")
        elif not result.verdict.comparisons:
            lines.append("_无可比较的指标。_")
        else:
            lines.append(
                f"判定：**{_VERDICT_LABELS.get(result.verdict.status, result.verdict.status)}**"
            )
            lines.extend(["", _comparison_table(result.verdict)])
        lines.append("")
        return "\n".join(lines)


def _stages_table(stages: list[StageResult]) -> str:
    header = "| 阶段 | 状态 | 说明 | 耗时(秒) |"
    divider = "| --- | --- | --- | --- |"
    rows = [
        header,
        divider,
    ]
    for stage in stages:
        rows.append(
            f"| {stage.stage} | {_STAGE_LABELS.get(stage.status, stage.status)} "
            f"| {_escape(stage.message)} "
            f"| {stage.duration_seconds if stage.duration_seconds is not None else '-'} |"
        )
    return "\n".join(rows)


def _comparison_table(verdict: ReproductionVerdict) -> str:
    header = "| 指标 | 论文目标 | 本地结果 | 相对误差 | 容差内 | 状态 | 说明 |"
    divider = "| --- | --- | --- | --- | --- | --- | --- |"
    rows = [header, divider]
    for comparison in verdict.comparisons:
        rows.append(_comparison_row(comparison))
    return "\n".join(rows)


def _comparison_row(comparison: MetricComparison) -> str:
    target = comparison.target
    paper = target.paper_value_text or f"{target.paper_value}"
    if comparison.observation is None:
        local = "-"
        error = "-"
        within = "-"
    else:
        local = _format_number(comparison.observation.value)
        error = (
            f"{comparison.relative_error:.2%}"
            if comparison.relative_error is not None
            else "-"
        )
        within = "是" if comparison.within_tolerance else "否"
    return (
        f"| {_escape(target.name)} | {_escape(paper)} | {local} | {error} "
        f"| {within} | {_COMPARISON_LABELS.get(comparison.status, comparison.status)} "
        f"| {_escape(comparison.reason)} |"
    )


def _format_number(value: float) -> str:
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return f"{value:.6g}"


def _escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")
