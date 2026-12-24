"""A narrow, reproducible offline reference case, independent of the team's runner."""

from __future__ import annotations

import csv
import statistics
import time

from app.models import RepoInspectionResult
from app.reproduction import (
    EnvironmentPlan,
    ReproductionPlan,
    ReproductionResult,
    StageResult,
)
from scripts import run_paper

from .jobs import Job, save_json

TITLE = "Graphs in Statistical Analysis"
PAPER = "https://www.sjsu.edu/faculty/gerstman/StatPrimer/anscombe1973.pdf#page=4"
DATA = "https://stat.ethz.ch/R-manual/R-devel/library/datasets/html/anscombe.html"

# Anscombe (1973), p. 19. Use the printed precision, including the value 19 for x4[7].
X = [10, 8, 13, 9, 11, 14, 6, 4, 12, 7, 5]
SERIES = {
    "A": (X, [8.04, 6.95, 7.58, 8.81, 8.33, 9.96, 7.24, 4.26, 10.84, 4.82, 5.68]),
    "B": (X, [9.14, 8.14, 8.74, 8.77, 9.26, 8.10, 6.13, 3.10, 9.13, 7.26, 4.74]),
    "C": (X, [7.46, 6.77, 12.74, 7.11, 7.81, 8.84, 6.08, 5.39, 8.15, 6.42, 5.73]),
    "D": (
        [8, 8, 8, 8, 8, 8, 8, 19, 8, 8, 8],
        [6.58, 5.76, 7.71, 8.84, 8.47, 7.04, 5.25, 12.50, 5.56, 7.91, 6.89],
    ),
}
NAMES = ["线性分布", "曲线分布", "离群观测", "高杠杆点"]
NOTES = [
    "点分布在直线两侧，适合作为比较基准。",
    "点沿曲线排列，直线无法说明整体趋势。",
    "一个观测值偏离了其余点所在的直线。",
    "十个点的横坐标相同，斜率取决于另一个点。",
]


def plan_for(metric="slope", tolerance=0.001) -> ReproductionPlan:
    if metric not in {"slope", "r2"} or not 0.00001 <= tolerance <= 0.25:
        raise ValueError("请选择斜率或决定系数，容差范围为 0.001% 至 25%。")
    name, value = ("回归斜率", 0.5) if metric == "slope" else ("决定系数 R²", 0.667)
    target = {
        "name": name,
        "paper_value": value,
        "paper_value_text": str(value),
        "evidence": [{"locator": "原刊第 19 页 · 第 3 节表格下方", "page": 4}],
    }
    options = [
        {
            "candidate_id": key,
            "experiment_name": NAMES[i],
            "dataset": f"第 {i + 1} 组 · 11 对观测值",
            "dataset_plan": {"mode": "repository"},
            "model": "一元线性回归",
            "configuration": "普通最小二乘法，保留截距",
            "metric": target,
            "recommendation_score": 1 - i * 0.1,
            "recommendation_reason": NOTES[i],
            "risks": ["输入保留原表精度，计算结果与印刷值可能有舍入差异。"],
        }
        for i, key in enumerate(SERIES)
    ]
    return ReproductionPlan(
        paper_title=TITLE,
        paper_url=PAPER,
        repository_url=DATA,
        repository_status="unknown",
        experiment_name=NAMES[0],
        dataset=options[0]["dataset"],
        dataset_plan={"mode": "repository"},
        selection_reason=NOTES[0],
        metric=target,
        experiment_candidates=options,
        tolerance_relative=tolerance,
        tolerance_reason="本地评测约定，可调整。原文未设容差。",
        success_definition="相对误差不超过所选容差。",
        steps=[
            {"id": "fit", "goal": "拟合回归直线"},
            {"id": "compare", "goal": "与原表结果比较"},
        ],
    )


def series_data() -> dict:
    return {k: list(zip(*v)) for k, v in SERIES.items()}


def crosscheck(job, plan, result, output):
    """Evaluate the measured fit independently with the team's optional components."""
    if not all(
        hasattr(run_paper, name)
        for name in (
            "DefaultMetricExtractor",
            "DefaultReproductionEvaluator",
            "DefaultReproductionReportRenderer",
        )
    ):
        return result
    run = result.experiment_run.model_copy(
        update={"log_path": str(output / "fit.json")}
    )
    observed = run_paper.DefaultMetricExtractor().extract(target=plan.metric, run=run)
    if not observed or observed.value != result.observations[0].value:
        raise RuntimeError("指标提取结果与本地计算值不一致，请核对 fit.json。")
    verdict = run_paper.DefaultReproductionEvaluator(
        tolerance_relative=plan.tolerance_relative
    ).evaluate(targets=[plan.metric], observations=[observed])
    if verdict.status != result.verdict.status:
        raise RuntimeError("团队判定和独立计算不一致，请核对容差。")
    result.observations = [observed]
    result.verdict = verdict
    result.experiment_run = run
    result.stages[2].message = "团队提取器读取 fit.json"
    result.stages[3].message = "团队判定器使用本次容差，已与独立计算核对"
    paths = run_paper.DefaultReproductionReportRenderer().render(
        result=result, output_dir=output
    )
    result.stages.append(
        StageResult(
            stage="report", status="completed", message="已生成指标对照和复现报告"
        )
    )
    result.report_paths = [str(p) for p in paths]
    job.log("复现判定", "团队模块与独立计算一致，已导出报告。", verified_by_team=True)
    return result


def run_reference(job: Job, plan: ReproductionPlan) -> None:
    key = plan.selected_experiment_id
    x, y = SERIES[key]
    output = job.workspace / "reproduction"
    output.mkdir(exist_ok=True)
    job.log("数据准备", f"读取原表第 {list(SERIES).index(key) + 1} 组观测值")
    with (output / "points.csv").open("w", encoding="utf-8", newline="") as out:
        csv.writer(out).writerows([("x", "y"), *zip(x, y)])
    job.log("实验执行", "在本机 CPU 上拟合回归直线")
    start = time.monotonic()
    fit = statistics.linear_regression(x, y)
    r2 = statistics.correlation(x, y) ** 2
    elapsed = time.monotonic() - start
    values = {"回归斜率": fit.slope, "截距": fit.intercept, "决定系数 R²": r2}
    save_json(output / "fit.json", values)
    target = plan.metric
    value = values[target.name]
    error = abs(value - target.paper_value) / abs(target.paper_value)
    match = error <= plan.tolerance_relative
    summary = f"{target.name}的相对误差为 {error:.5%}，{'未超过' if match else '超过'}本次设定的容差。"
    observation = {
        "name": target.name,
        "value": value,
        "raw_text": str(value),
        "source": {"kind": "run_log", "locator": "reproduction/fit.json"},
        "confidence": 1.0,
    }
    result = ReproductionResult(
        experiment_name=plan.experiment_name,
        status="reproduced" if match else "not_reproduced",
        stages=[
            {"stage": s, "status": "completed", "message": m}
            for s, m in [
                ("dataset", "原文表格，共 11 对观测值"),
                ("experiment", "本地最小二乘拟合"),
                ("metrics", "直接读取拟合结果"),
                ("evaluation", "按本次容差复核"),
            ]
        ],
        experiment_run={
            "status": "success",
            "exit_code": 0,
            "duration_seconds": elapsed,
        },
        observations=[observation],
        verdict={
            "status": "reproduced" if match else "not_reproduced",
            "summary": summary,
            "comparisons": [
                {
                    "target": target,
                    "observation": observation,
                    "relative_error": error,
                    "within_tolerance": match,
                    "status": "match" if match else "mismatch",
                    "reason": summary,
                }
            ],
        },
    )
    result = crosscheck(job, plan, result, output)
    save_json(output / "result.json", result.model_dump(mode="json"))
    job.log("结果", summary, result=result.model_dump(mode="json"), fit=values)


def start(job: Job) -> None:
    job.log(
        "论文",
        "Anscombe (1973) · 第 19 页，原表数据已内置",
        series=series_data(),
        url=PAPER,
    )
    metric, tolerance = "slope", 0.001
    folder = job.workspace / "planning"
    folder.mkdir(exist_ok=True)
    revision = 1
    while True:
        plan = plan_for(metric, tolerance)
        save_json(folder / f"revision-{revision}.json", plan.model_dump(mode="json"))
        answer = job.ask(
            "复现计划",
            "请选择一组观测值",
            ["approve", "revise"],
            options=list(SERIES),
            plan=plan.model_dump(mode="json"),
            revision=revision,
        )
        if answer["action"] == "approve":
            break
        metric, percent = answer["value"].split("/")
        tolerance = float(percent) / 100
        revision += 1
    plan = run_paper._select_reproduction_candidate(plan, answer["value"])
    save_json(folder / "reproduction_plan.json", plan.model_dump(mode="json"))
    # Exercise the same contract as a team run. Never pass this reference to Docker.
    env = EnvironmentPlan(
        base_image="local-reference",
        workdir="/reference",
        build_context=".",
        smoke_commands=["python --version"],
    )
    spec = run_paper.DefaultExperimentSpecBuilder().build(
        reproduction_plan=plan,
        repository_inspection=RepoInspectionResult(repo_url=DATA),
        environment_plan=env,
        image_tag="local-reference",
        repository_path=job.workspace,
    )
    save_json(folder / "spec.json", spec.model_dump(mode="json"))
    job.log(
        "复现计划",
        f"已确认实验 {answer['value']} · {spec.experiment_name}",
        plan=plan.model_dump(mode="json"),
    )
    run_reference(job, plan)
