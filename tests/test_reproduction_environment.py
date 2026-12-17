from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.dsh_agent import DshAgentError, PaperAnalysisAgent
from app.models import RepoInspectionResult
from app.reproduction.models import ReproductionPlan


def _reproduction_plan() -> ReproductionPlan:
    return ReproductionPlan(
        paper_title="Neural ODE Processes",
        paper_url="https://arxiv.org/abs/2103.12413",
        repository_url="https://github.com/crisbodnar/ndp",
        repository_status="official",
        experiment_name="1D sine regression",
        dataset="sine",
        selection_reason="small synthetic experiment",
        metric={
            "name": "test_mse",
            "paper_value": 0.0209,
            "paper_value_text": "2.09 ± 0.12 ×10^-2",
            "unit": "MSE",
            "evidence": [{"locator": "Table 1", "quote": "NDP 2.09 ± 0.12"}],
        },
        tolerance_relative=0.05,
        tolerance_reason="stochastic training result",
        success_definition="obtain test MSE",
        steps=[{"id": "S1", "goal": "build environment"}],
    )


def test_plan_environment_writes_dockerfile_and_plan(tmp_path: Path) -> None:
    captured: dict[str, str] = {}

    def fake_runner(prompt: str, workspace: Path, session_id: str) -> str:
        captured["prompt"] = prompt
        captured["workspace"] = str(workspace)
        (workspace / "Dockerfile").write_text(
            "FROM python:3.10-slim\nWORKDIR /workspace/repo\n",
            encoding="utf-8",
        )
        return json.dumps(
            {
                "schema_version": "1.0",
                "base_image": "python:3.10-slim",
                "workdir": "/workspace/repo",
                "python_version": "3.10",
                "system_packages": [],
                "python_requirements_file": "requirements.txt",
                "environment_variables": {},
                "build_context": ".",
                "smoke_commands": ["python -m pip check"],
                "risks": [],
                "requires_human_approval": [],
            }
        )

    agent = PaperAnalysisAgent(job_root=tmp_path, runner=fake_runner)
    environment_plan = agent.plan_environment(
        reproduction_plan=_reproduction_plan(),
        repository_path=tmp_path / "repositories" / "crisbodnar--ndp",
        repository_inspection=RepoInspectionResult(
            repo_url="https://github.com/crisbodnar/ndp"
        ),
        output_dir=tmp_path / "environment",
        session_id="env-plan-test",
    )

    assert environment_plan.base_image == "python:3.10-slim"
    assert environment_plan.build_context == (
        "../repositories/crisbodnar--ndp"
    )
    assert (tmp_path / "environment" / "Dockerfile").is_file()
    saved = json.loads(
        (tmp_path / "environment" / "environment_plan.json").read_text(
            encoding="utf-8"
        )
    )
    assert saved["build_context"] == "../repositories/crisbodnar--ndp"
    assert captured["workspace"] == str(tmp_path / "environment")
    assert "当前任务" in captured["prompt"]
    assert "期望的构建上下文" in captured["prompt"]
    assert "../repositories/crisbodnar--ndp" in captured["prompt"]




def test_plan_environment_sets_repository_relative_build_context(
    tmp_path: Path,
) -> None:
    job_root = tmp_path / "job"
    environment_dir = job_root / "workspace" / "environment"
    repository_dir = job_root / "repositories" / "crisbodnar--ndp"

    def fake_runner(prompt: str, workspace: Path, session_id: str) -> str:
        assert "../../repositories/crisbodnar--ndp" in prompt
        (workspace / "Dockerfile").write_text(
            "FROM python:3.8.5-slim\nCOPY requirements.txt ./\n",
            encoding="utf-8",
        )
        return json.dumps(
            {
                "base_image": "python:3.8.5-slim",
                "workdir": "/workspace/ndp",
                "build_context": ".",
                "smoke_commands": ["python -V"],
            }
        )

    agent = PaperAnalysisAgent(job_root=tmp_path, runner=fake_runner)
    environment_plan = agent.plan_environment(
        reproduction_plan=_reproduction_plan(),
        repository_path=repository_dir,
        repository_inspection=RepoInspectionResult(
            repo_url="https://github.com/crisbodnar/ndp"
        ),
        output_dir=environment_dir,
    )

    assert environment_plan.build_context == (
        "../../repositories/crisbodnar--ndp"
    )
    saved = json.loads(
        (environment_dir / "environment_plan.json").read_text(
            encoding="utf-8"
        )
    )
    assert saved["build_context"] == (
        "../../repositories/crisbodnar--ndp"
    )


def test_plan_environment_requires_dockerfile(tmp_path: Path) -> None:
    agent = PaperAnalysisAgent(
        job_root=tmp_path,
        runner=lambda prompt, workspace, session_id: json.dumps(
            {
                "base_image": "python:3.10-slim",
                "workdir": "/workspace/repo",
                "build_context": ".",
                "smoke_commands": ["python -m pip check"],
            }
        ),
    )

    with pytest.raises(DshAgentError, match="Dockerfile"):
        agent.plan_environment(
            reproduction_plan=_reproduction_plan(),
            repository_path=tmp_path / "repo",
            repository_inspection=RepoInspectionResult(
                repo_url="https://github.com/crisbodnar/ndp"
            ),
            output_dir=tmp_path / "environment",
        )
