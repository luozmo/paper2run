from __future__ import annotations

import json
from pathlib import Path

from app.dsh_agent import PaperAnalysisAgent
from app.reproduction.models import ReproductionPlan
from app.models import (
    PaperMetadata,
    PaperReport,
    RepoInspectionResult,
)


def _plan_payload() -> dict:
    return {
        "schema_version": "1.0",
        "paper_title": "Neural ODE Processes",
        "paper_url": "https://arxiv.org/abs/2103.12413",
        "repository_url": "https://github.com/crisbodnar/ndp",
        "repository_status": "official",
        "experiment_name": "1D sine regression",
        "dataset": "sine",
        "selection_reason": "论文给出了明确数值指标，仓库提供可运行入口",
        "metric": {
            "name": "test_mse",
            "paper_value": 0.0209,
            "paper_value_text": "2.09 ± 0.12 ×10^-2",
            "unit": "MSE",
            "evidence": [
                {
                    "locator": "Table 1",
                    "quote": "NDP 2.09 ± 0.12",
                    "page": 6,
                }
            ],
        },
        "tolerance_relative": 0.05,
        "tolerance_reason": "随机训练存在波动",
        "success_definition": "在 1D sine 数据上完成训练并得到 MSE",
        "steps": [
            {
                "id": "inspect_environment",
                "goal": "确认仓库依赖与运行方式",
                "status": "pending",
            }
        ],
        "risks": ["torchdiffeq 版本兼容性"],
        "requires_human_approval": [],
    }


def test_plan_reproduction_writes_valid_plan(tmp_path: Path) -> None:
    captured: dict[str, str] = {}

    def fake_runner(prompt: str, workspace: Path, session_id: str) -> str:
        captured["prompt"] = prompt
        captured["workspace"] = str(workspace)
        captured["session_id"] = session_id
        return json.dumps(_plan_payload(), ensure_ascii=False)

    agent = PaperAnalysisAgent(
        job_root=tmp_path,
        runner=fake_runner,
    )
    plan = agent.plan_reproduction(
        paper_report=PaperReport(
            paper=PaperMetadata(title="Neural ODE Processes"),
        ),
        paper_text="Neural ODE Processes paper text",
        repository_path=tmp_path / "repositories" / "crisbodnar--ndp",
        repository_inspection=RepoInspectionResult(
            repo_url="https://github.com/crisbodnar/ndp",
        ),
        output_dir=tmp_path / "planning",
        session_id="plan-test",
    )

    assert plan.experiment_name == "1D sine regression"
    assert plan.metric.name == "test_mse"
    assert plan.metric.paper_value == 0.0209
    assert plan.metric.evidence[0].locator == "Table 1"
    assert captured["workspace"] == str(tmp_path / "planning")
    assert captured["session_id"] == "plan-test"
    assert "当前任务" in captured["prompt"]
    assert "上一版复现计划" in captured["prompt"]
    assert "用户修改意见" in captured["prompt"]


def test_plan_reproduction_includes_human_feedback_and_previous_plan(
    tmp_path: Path,
) -> None:
    captured: dict[str, str] = {}

    def fake_runner(prompt: str, workspace: Path, session_id: str) -> str:
        captured["prompt"] = prompt
        return json.dumps(_plan_payload(), ensure_ascii=False)

    previous = ReproductionPlan.model_validate(_plan_payload())
    agent = PaperAnalysisAgent(job_root=tmp_path, runner=fake_runner)
    agent.plan_reproduction(
        paper_report=PaperReport(
            paper=PaperMetadata(title="Neural ODE Processes"),
        ),
        paper_text="paper text",
        repository_path=tmp_path / "repo",
        repository_inspection=RepoInspectionResult(repo_url="https://github.com/x/y"),
        output_dir=tmp_path / "planning",
        human_feedback="改用 ETTh1 和 DLinear，预测长度 96",
        previous_plan=previous,
    )

    assert "改用 ETTh1 和 DLinear，预测长度 96" in captured["prompt"]
    assert "1D sine regression" in captured["prompt"]
