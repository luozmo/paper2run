from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from app.models import ExperimentComparison, ExperimentComparisonItem
from app.reproduction import agent as reproduction_agent_module
from app.reproduction.agent import EnvironmentRepairAgent
from app.reproduction.models import (
    BaseImagePreflightResult,
    EnvironmentBuildResult,
    EnvironmentPlan,
)
from app.reproduction.verifier import (
    ReproductionVerificationError,
    verify_environment_build,
)


def _environment_plan() -> EnvironmentPlan:
    return EnvironmentPlan(
        base_image="python:3.10-slim",
        workdir="/workspace",
        python_version="3.10",
        build_context=".",
        smoke_commands=["python -m pip check"],
    )


def test_repair_agent_rewrites_dockerfile_then_builds(
    tmp_path: Path,
    monkeypatch,
) -> None:
    actions = iter(
        [
            json.dumps(
                {
                    "action": "read_file",
                    "path": "repo/requirements.txt",
                    "reason": "read repository dependencies",
                }
            ),
            json.dumps(
                {
                    "action": "write_file",
                    "path": "Dockerfile",
                    "content": "FROM good-image:latest\nWORKDIR /workspace\n",
                    "reason": "replace unavailable base image",
                }
            ),
            json.dumps(
                {
                    "action": "docker_build",
                    "reason": "verify updated Dockerfile",
                }
            ),
        ]
    )
    prompts: list[str] = []

    def fake_reasoner(
        prompt: str,
        workspace: Path,
        session_id: str,
    ) -> str:
        prompts.append(prompt)
        return next(actions)

    def fake_builder(
        environment_dir: Path,
        image_tag: str,
    ) -> EnvironmentBuildResult:
        (environment_dir / "build.log").write_text(
            "#1 DONE\n",
            encoding="utf-8",
        )
        return EnvironmentBuildResult(
            status="success",
            image_tag=image_tag,
            exit_code=0,
            duration_seconds=1.5,
            log_path="build.log",
        )

    environment_dir = tmp_path / "environment"
    environment_dir.mkdir()
    repository_dir = tmp_path / "repository"
    repository_dir.mkdir()
    (repository_dir / "requirements.txt").write_text(
        "torchdiffeq==0.2.1\n",
        encoding="utf-8",
    )
    (environment_dir / "Dockerfile").write_text(
        "FROM unavailable-image:latest\nWORKDIR /workspace\n",
        encoding="utf-8",
    )
    (environment_dir / "build.log").write_text(
        "base image pull timeout\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        reproduction_agent_module,
        "verify_environment_build",
        lambda *args, **kwargs: None,
    )
    messages: list[tuple[str, str]] = []
    agent = EnvironmentRepairAgent(
        reasoner=fake_reasoner,
        max_steps=4,
        max_build_attempts=2,
        build_tool=fake_builder,
        progress=lambda stage, message: messages.append((stage, message)),
    )
    result = agent.run(
        environment_plan=_environment_plan(),
        environment_dir=environment_dir,
        image_tag="paper2run-test:latest",
        repository_path=repository_dir,
    )

    assert result.status == "success"
    assert result.build_attempts == 1
    assert (environment_dir / "Dockerfile").read_text(
        encoding="utf-8"
    ).startswith("FROM good-image:latest")
    assert (tmp_path / "environment" / "build_result.json").is_file()
    assert (tmp_path / "environment" / "build.log").is_file()
    assert (tmp_path / "environment" / "agent_events.jsonl").is_file()
    assert len(prompts) == 3
    assert "base image pull timeout" in prompts[0]
    events = (environment_dir / "agent_events.jsonl").read_text(
        encoding="utf-8"
    )
    assert "torchdiffeq==0.2.1" in events
    agent_messages = [message for stage, message in messages if stage == "环境 Agent"]
    assert any("等待 Agent 决策" in message for message in agent_messages)
    assert any("读取 repo/requirements.txt" in message for message in agent_messages)
    assert any("写入 Dockerfile" in message for message in agent_messages)
    assert any("执行 Docker 构建" in message for message in agent_messages)
    assert any("Docker 构建成功" in message for message in agent_messages)


def test_verify_success_requires_existing_docker_image(
    tmp_path: Path,
    monkeypatch,
) -> None:
    (tmp_path / "build.log").write_text("ok\n", encoding="utf-8")
    result = EnvironmentBuildResult(
        status="success",
        image_tag="paper2run-test:latest",
        exit_code=0,
        duration_seconds=1.0,
        log_path="build.log",
    )

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], 0, stdout="", stderr=""
        ),
    )
    verify_environment_build(tmp_path, result)

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], 1, stdout="", stderr="No such image"
        ),
    )
    with pytest.raises(ReproductionVerificationError, match="image is missing"):
        verify_environment_build(tmp_path, result)


def test_repair_agent_asks_human_and_continues(
    tmp_path: Path,
    monkeypatch,
) -> None:
    question = "论文要求 GPU，但当前只能使用 CPU，是否允许继续最小复现？"
    actions = iter(
        [
            json.dumps(
                {
                    "action": "ask_human",
                    "question": question,
                    "reason": "实验环境无法与论文完全对齐",
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "action": "write_file",
                    "path": "Dockerfile",
                    "content": "FROM python:3.10-slim\nWORKDIR /workspace\n",
                    "reason": "按人工确认修改 Dockerfile",
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "action": "docker_build",
                    "reason": "验证人工确认后的 Dockerfile",
                },
                ensure_ascii=False,
            ),
        ]
    )
    prompts: list[str] = []

    def fake_reasoner(
        prompt: str,
        workspace: Path,
        session_id: str,
    ) -> str:
        prompts.append(prompt)
        return next(actions)

    def fake_builder(
        environment_dir: Path,
        image_tag: str,
    ) -> EnvironmentBuildResult:
        (environment_dir / "build.log").write_text(
            "#1 DONE\n",
            encoding="utf-8",
        )
        return EnvironmentBuildResult(
            status="success",
            image_tag=image_tag,
            exit_code=0,
            duration_seconds=1.0,
            log_path="build.log",
        )

    questions: list[str] = []

    def human_responder(prompt_question: str) -> str:
        questions.append(prompt_question)
        return "允许，按 CPU 最小方案继续"

    environment_dir = tmp_path / "environment"
    environment_dir.mkdir()
    (environment_dir / "Dockerfile").write_text(
        "FROM unavailable-image:latest\nWORKDIR /workspace\n",
        encoding="utf-8",
    )
    messages: list[tuple[str, str]] = []
    monkeypatch.setattr(
        reproduction_agent_module,
        "verify_environment_build",
        lambda *args, **kwargs: None,
    )
    agent = EnvironmentRepairAgent(
        reasoner=fake_reasoner,
        max_steps=5,
        max_build_attempts=2,
        max_human_questions=2,
        build_tool=fake_builder,
        human_responder=human_responder,
        progress=lambda stage, message: messages.append((stage, message)),
    )
    plan = _environment_plan().model_copy(
        update={"requires_human_approval": ["CUDA GPU 不可用"]}
    )
    comparison = ExperimentComparison(
        items=[
            ExperimentComparisonItem(
                name="batch_size",
                paper_value="256",
                repo_value="128",
                status="mismatch",
            )
        ]
    )

    result = agent.run(
        environment_plan=plan,
        environment_dir=environment_dir,
        image_tag="paper2run-test:latest",
        experiment_comparison=comparison,
        base_image_preflight=BaseImagePreflightResult(
            base_image="python:3.8.5-slim",
            status="unavailable",
            detail="拉取基础镜像超时",
        ),
    )

    assert result.status == "success"
    assert result.steps == 3
    assert questions == [question]
    assert "CUDA GPU 不可用" in prompts[0]
    assert "batch_size" in prompts[0]
    assert "base_image_preflight" in prompts[0]
    assert "拉取基础镜像超时" in prompts[0]
    assert '"remaining_human_questions": 2' in prompts[0]
    assert "Human response: 允许，按 CPU 最小方案继续" in prompts[1]
    assert "human_dialogue" in prompts[1]

    messages_text = "\n".join(message for _, message in messages)
    assert "向人工提问" in messages_text
    assert "已收到人工回复" in messages_text

    events = (environment_dir / "agent_events.jsonl").read_text(
        encoding="utf-8"
    )
    assert '"action": "ask_human"' in events
    assert "Human response: 允许，按 CPU 最小方案继续" in events


def test_repair_agent_stops_when_human_input_is_unavailable(
    tmp_path: Path,
) -> None:
    question = "论文与仓库的 batch_size 不一致，应该采用哪个值？"
    agent = EnvironmentRepairAgent(
        reasoner=lambda prompt, workspace, session_id: json.dumps(
            {
                "action": "ask_human",
                "question": question,
                "reason": "实验条件无法自动对齐",
            },
            ensure_ascii=False,
        ),
        max_steps=2,
        human_responder=None,
    )
    environment_dir = tmp_path / "environment"
    environment_dir.mkdir()

    result = agent.run(
        environment_plan=_environment_plan(),
        environment_dir=environment_dir,
        image_tag="paper2run-test:latest",
    )

    assert result.status == "needs_human"
    assert result.steps == 1
    assert result.build_attempts == 0
    assert question in result.summary
    events = (environment_dir / "agent_events.jsonl").read_text(
        encoding="utf-8"
    )
    assert "需要人工回答" in events


def test_repair_agent_stops_when_human_requests_stop(
    tmp_path: Path,
) -> None:
    agent = EnvironmentRepairAgent(
        reasoner=lambda prompt, workspace, session_id: json.dumps(
            {
                "action": "ask_human",
                "question": "是否继续？",
                "reason": "等待人工决定",
            },
            ensure_ascii=False,
        ),
        max_steps=2,
        human_responder=lambda question: "/stop",
    )
    environment_dir = tmp_path / "environment"
    environment_dir.mkdir()

    result = agent.run(
        environment_plan=_environment_plan(),
        environment_dir=environment_dir,
        image_tag="paper2run-test:latest",
    )

    assert result.status == "needs_human"
    assert result.summary == "人工终止了环境修复"


def test_repair_agent_blocks_build_until_preflight_is_discussed(
    tmp_path: Path,
) -> None:
    actions = iter(
        [
            json.dumps(
                {
                    "action": "docker_build",
                    "reason": "尝试直接构建",
                }
            ),
            json.dumps(
                {
                    "action": "ask_human",
                    "question": "基础镜像无法拉取，请选择处理方式。",
                    "reason": "基础镜像预检失败",
                },
                ensure_ascii=False,
            ),
        ]
    )
    prompts: list[str] = []

    def fake_reasoner(
        prompt: str,
        workspace: Path,
        session_id: str,
    ) -> str:
        prompts.append(prompt)
        return next(actions)

    environment_dir = tmp_path / "environment"
    environment_dir.mkdir()
    (environment_dir / "Dockerfile").write_text(
        "FROM python:3.8.5-slim\n",
        encoding="utf-8",
    )
    agent = EnvironmentRepairAgent(
        reasoner=fake_reasoner,
        max_steps=3,
        max_build_attempts=1,
        build_tool=lambda *args: (_ for _ in ()).throw(
            AssertionError("docker build should not be called before asking")
        ),
        human_responder=lambda question: "/stop",
    )

    result = agent.run(
        environment_plan=_environment_plan(),
        environment_dir=environment_dir,
        image_tag="paper2run-test:latest",
        base_image_preflight=BaseImagePreflightResult(
            base_image="python:3.8.5-slim",
            status="unavailable",
            detail="拉取基础镜像超时",
        ),
    )

    assert result.status == "needs_human"
    assert result.summary == "人工终止了环境修复"
    assert result.build_attempts == 0
    assert "must call ask_human" in prompts[1]
    events = (environment_dir / "agent_events.jsonl").read_text(
        encoding="utf-8"
    )
    assert "must call ask_human" in events
    assert "ask_human" in events
