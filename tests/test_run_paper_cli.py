from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from app.dsh_agent import PaperAnalysisRun
from app.models import (
    Evidence,
    PdfDocument,
    PdfPage,
    EvidenceKind,
    ExperimentCategory,
    ExperimentParameter,
    PaperMetadata,
    PaperReport,
    RepoCandidate,
    RepoInspectionResult,
)
from app.reproduction.models import (
    BaseImagePreflightResult,
    ExperimentCandidate,
    EnvironmentBuildResult,
    EnvironmentPlan,
    ExperimentSpec,
    ReproductionPlan,
    RunResult,
)
from app.prompt_loader import PromptLoader
from app.reproduction import agent as reproduction_agent_module
from scripts import run_paper as run_paper_module


class FakeAgent:
    def __init__(
        self,
        analysis: PaperAnalysisRun,
        agent_actions: list[dict] | None = None,
    ) -> None:
        self.analysis = analysis
        self.model = "test-model"
        self.provider = "test-provider"
        self.max_tokens = 1024
        self.prompt_loader = PromptLoader()
        self.analyze_calls = 0
        self.plan_calls = 0
        self.environment_plan_calls = 0
        self.plan_feedback_calls: list[str | None] = []
        self.previous_plan_calls: list[ReproductionPlan | None] = []
        self.agent_actions = iter(
            agent_actions
            or [
                {
                    "action": "docker_build",
                    "reason": "verify generated Dockerfile",
                }
            ]
        )

    def resolve_job_id(self, job_id: str | None = None) -> str:
        return job_id or "cli-job"

    def create_workspace(self, job_id: str | None = None) -> tuple[str, Path]:
        job = job_id or "cli-job"
        workspace = self.analysis.workspace
        workspace.mkdir(parents=True, exist_ok=True)
        return job, workspace

    def analyze_pdf_with_context(
        self,
        pdf_path: Path,
        *,
        job_id: str,
    ) -> PaperAnalysisRun:
        assert pdf_path.is_file()
        assert job_id == "cli-job"
        self.analyze_calls += 1
        return self.analysis

    def plan_reproduction(
        self,
        *,
        paper_report: PaperReport,
        paper_text: str,
        repository_path: Path,
        repository_inspection: RepoInspectionResult,
        output_dir: Path,
        human_feedback: str | None = None,
        previous_plan: ReproductionPlan | None = None,
        session_id: str | None = None,
    ) -> ReproductionPlan:
        self.plan_calls += 1
        self.plan_feedback_calls.append(human_feedback)
        self.previous_plan_calls.append(previous_plan)
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        plan = ReproductionPlan(
            paper_title="CLI Integration Paper",
            repository_url="https://github.com/example/local-repo",
            repository_status="likely_official",
            experiment_name="minimal local experiment",
            dataset="tiny",
            dataset_plan={
                "mode": "download",
                "source_url": "https://example.test/tiny.csv",
                "filename": "tiny.csv",
            },
            selection_reason="local test",
            metric={
                "name": "test_mse",
                "paper_value": 0.1,
                "paper_value_text": "0.1",
                "evidence": [
                    {
                        "locator": "test",
                        "quote": "0.1",
                    }
                ],
            },
            tolerance_relative=0.05,
            tolerance_reason="test tolerance",
            success_definition="obtain metric",
            steps=[{"id": "S1", "goal": "build environment"}],
        )
        (output_dir / "reproduction_plan.json").write_text(
            plan.model_dump_json(indent=2),
            encoding="utf-8",
        )
        return plan

    def plan_environment(
        self,
        *,
        reproduction_plan: ReproductionPlan,
        repository_path: Path,
        repository_inspection: RepoInspectionResult,
        output_dir: Path,
        device: str = "cpu",
    ) -> EnvironmentPlan:
        self.environment_plan_calls += 1
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        plan = EnvironmentPlan(
            base_image="python:3.10-slim",
            workdir="/workspace",
            python_version="3.10",
            python_requirements_file="requirements.txt",
            build_context=".",
            smoke_commands=["python -m pip check"],
        )
        (output_dir / "environment_plan.json").write_text(
            plan.model_dump_json(indent=2),
            encoding="utf-8",
        )
        (output_dir / "Dockerfile").write_text(
            "FROM python:3.10-slim\nWORKDIR /workspace\n",
            encoding="utf-8",
        )
        return plan

    def run_agent_turn(
        self,
        prompt: str,
        workspace: Path,
        session_id: str,
    ) -> str:
        return json.dumps(next(self.agent_actions), ensure_ascii=False)


class LocalDiscovery:
    def __init__(self, repository_path: Path) -> None:
        self.repository_path = repository_path

    def discover(self, *, paper: PaperMetadata, paper_text: str):
        assert "https://github.com/example/local-repo" in paper_text
        return [
            RepoCandidate(
                url="https://github.com/example/local-repo",
                owner="example",
                name="local-repo",
                confidence=0.9,
            )
        ]

    def acquire(self, *, repo_url: str) -> Path:
        assert repo_url == "https://github.com/example/local-repo"
        return self.repository_path


def _prepare_cli_case(
    tmp_path: Path,
    monkeypatch,
    *,
    agent_actions: list[dict] | None = None,
    preflight_status: str = "local",
    agent_holder: list[FakeAgent] | None = None,
    preselected_repo_url: str | None = None,
) -> tuple[Path, Path]:
    monkeypatch.setenv("PAPER2RUN_CACHE_DIR", str(tmp_path / "cache"))
    repository = tmp_path / "repository"
    repository.mkdir()
    (repository / "requirements.txt").write_text(
        "torch==2.1.0\n",
        encoding="utf-8",
    )
    (repository / "train.py").write_text(
        "if __name__ == '__main__':\n    pass\n",
        encoding="utf-8",
    )
    (repository / "README.md").write_text(
        "python train.py --batch_size 128\n",
        encoding="utf-8",
    )

    workspace = tmp_path / "jobs" / "cli-job" / "workspace"
    workspace.mkdir(parents=True)
    paper_evidence = Evidence(
        kind=EvidenceKind.PAPER,
        locator="Experimental Setup",
        page=3,
        quote="We train with batch size 256.",
    )
    report = PaperReport(
        paper=PaperMetadata(
            title="CLI Integration Paper",
            evidence=[paper_evidence],
        ),
        experiment_parameters=[
            ExperimentParameter(
                name="batch_size",
                value="256",
                category=ExperimentCategory.TRAINING,
                evidence=[paper_evidence],
            )
        ],
        selected_repo_url=preselected_repo_url,
    )
    analysis = PaperAnalysisRun(
        report=report,
        paper_text=(
            "We train with batch size 256.\n"
            "Code: https://github.com/example/local-repo"
        ),
        workspace=workspace,
    )

    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"%PDF-1.4")

    fake_agent = FakeAgent(analysis, agent_actions)
    if agent_holder is not None:
        agent_holder.append(fake_agent)
    monkeypatch.setattr(
        run_paper_module,
        "PaperAnalysisAgent",
        lambda *, model: fake_agent,
    )
    monkeypatch.setattr(
        run_paper_module,
        "GitHubRepoDiscovery",
        lambda *, repository_root, suggested_url=None: LocalDiscovery(repository),
    )

    def fake_preflight(
        *,
        base_image: str,
        environment_dir: Path,
        progress=None,
    ) -> BaseImagePreflightResult:
        environment_dir = Path(environment_dir)
        environment_dir.mkdir(parents=True, exist_ok=True)
        details = {
            "local": "本地已存在基础镜像",
            "pulled": "已成功从镜像仓库拉取基础镜像",
            "unavailable": "拉取基础镜像失败：模拟网络超时",
        }
        result = BaseImagePreflightResult(
            base_image=base_image,
            status=preflight_status,
            detail=details[preflight_status],
            log_path=(
                None if preflight_status == "local" else "preflight_pull.log"
            ),
        )
        (environment_dir / "preflight.json").write_text(
            result.model_dump_json(indent=2),
            encoding="utf-8",
        )
        if result.log_path:
            (environment_dir / result.log_path).write_text(
                "simulated preflight log\n",
                encoding="utf-8",
            )
        return result

    monkeypatch.setattr(
        run_paper_module,
        "preflight_base_image",
        fake_preflight,
    )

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

    monkeypatch.setattr(
        reproduction_agent_module,
        "build_docker_image",
        fake_builder,
    )
    monkeypatch.setattr(
        reproduction_agent_module,
        "verify_environment_build",
        lambda *args, **kwargs: None,
    )
    return pdf_path, workspace


def _assert_generated_files(workspace: Path) -> None:
    assert (workspace / "result.json").is_file()
    assert (workspace / "report" / "report.md").is_file()
    assert (workspace / "report" / "report.docx").is_file()
    assert (workspace / "planning" / "reproduction_plan.json").is_file()
    assert (workspace / "environment" / "environment_plan.json").is_file()
    assert (workspace / "environment" / "Dockerfile").is_file()
    assert (workspace / "environment" / "preflight.json").is_file()
    assert (workspace / "environment" / "build.log").is_file()
    assert (workspace / "environment" / "build_result.json").is_file()
    assert (workspace / "environment" / "agent_events.jsonl").is_file()
    assert (workspace / "logs" / "cli.log").is_file()


def test_main_confirms_repo_url_even_when_dsh_suggests_one(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.setattr(sys, "stdin", FakeTTY("y\n"))
    pdf_path, workspace = _prepare_cli_case(
        tmp_path,
        monkeypatch,
        preselected_repo_url="https://github.com/example/local-repo",
    )

    assert run_paper_module.main(
        [str(pdf_path), "--job-id", "cli-job"]
    ) == 0

    captured = capsys.readouterr()
    assert "[仓库确认]" in captured.err
    assert "使用指定仓库" not in captured.err
    log_text = (workspace / "logs" / "cli.log").read_text(
        encoding="utf-8"
    )
    assert "DSH 从论文中识别到仓库建议" in log_text


@pytest.mark.parametrize(("reply", "choice"), [("y", 0), ("2", 1), ("n", None)])
def test_repo_selector_explains_priority_and_preserves_controls(monkeypatch, capsys, reply, choice):
    candidates = [
        RepoCandidate(url="https://github.com/team/code", confidence=0.75, notes="排序分 1.100｜论文代码"),
        RepoCandidate(url="https://github.com/team/fork", confidence=0.82, official_status="third_party"),
    ]
    monkeypatch.setattr(sys, "stdin", FakeTTY(reply + "\n"))
    reporter = run_paper_module.ProgressReporter(stream=io.StringIO())
    result = run_paper_module._make_repo_selector(reporter)(candidates, candidates[0].url)
    assert result == (None if choice is None else candidates[choice].url)
    output = capsys.readouterr().err
    assert "排序分 1.100" in output and "判定置信度" in output
    assert "team/code（推荐）" in output




def test_main_reuses_paper_cache_without_calling_dsh_again(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    holder: list[FakeAgent] = []
    pdf_path, workspace = _prepare_cli_case(
        tmp_path,
        monkeypatch,
        agent_holder=holder,
    )
    monkeypatch.setattr(sys, "stdin", FakeTTY(""))
    args = [
        str(pdf_path),
        "--job-id",
        "cli-job",
        "--repo-url",
        "https://github.com/example/local-repo",
    ]

    assert run_paper_module.main(args) == 0
    agent = holder[0]
    assert agent.analyze_calls == 1

    shutil.rmtree(workspace / "report")
    capsys.readouterr()
    assert run_paper_module.main(args) == 0

    captured = capsys.readouterr()
    assert agent.analyze_calls == 1
    assert "复用论文分析缓存" in captured.err



def test_main_reuses_cached_plan_and_environment_without_dsh(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    holder: list[FakeAgent] = []
    pdf_path, workspace = _prepare_cli_case(
        tmp_path,
        monkeypatch,
        agent_holder=holder,
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.setattr(
        run_paper_module,
        "repository_commit",
        lambda _: "commit-test-1",
    )
    args = [
        str(pdf_path),
        "--job-id",
        "cli-job",
        "--repo-url",
        "https://github.com/example/local-repo",
        "--plan-reproduction",
    ]

    assert run_paper_module.main(args) == 0
    agent = holder[0]
    assert agent.plan_calls == 1
    assert agent.environment_plan_calls == 1

    for name in ("report", "planning", "environment"):
        shutil.rmtree(workspace / name)
    capsys.readouterr()
    assert run_paper_module.main(args) == 0

    captured = capsys.readouterr()
    assert agent.plan_calls == 1
    assert agent.environment_plan_calls == 1
    assert "复用论文分析缓存" in captured.err
    assert "复用缓存的 planning/reproduction_plan.json" in captured.err
    assert "复用缓存的环境方案和 Dockerfile" in captured.err


def test_main_explicit_repo_url_skips_confirmation(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.setattr(sys, "stdin", FakeTTY(""))
    pdf_path, workspace = _prepare_cli_case(tmp_path, monkeypatch)

    assert run_paper_module.main(
        [
            str(pdf_path),
            "--job-id",
            "cli-job",
            "--repo-url",
            "https://github.com/example/local-repo",
        ]
    ) == 0

    captured = capsys.readouterr()
    assert "[仓库确认]" not in captured.err
    log_text = (workspace / "logs" / "cli.log").read_text(
        encoding="utf-8"
    )
    assert "使用指定仓库" in log_text

def test_main_defaults_to_concise_progress_and_summary(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    pdf_path, workspace = _prepare_cli_case(tmp_path, monkeypatch)

    assert run_paper_module.main(
        [str(pdf_path), "--job-id", "cli-job", "--build-environment"]
    ) == 0

    captured = capsys.readouterr()
    assert "paper2run 完成" in captured.out
    assert "运行日志：" in captured.out
    assert '"experiment_parameters"' not in captured.out
    assert '"experiment_comparison"' not in captured.out
    assert "[论文]" in captured.err
    assert "[仓库发现]" in captured.err
    assert "[仓库检查]" in captured.err
    assert "[环境 Agent]" in captured.err
    assert "Docker 构建成功" in captured.err

    _assert_generated_files(workspace)
    log_text = (workspace / "logs" / "cli.log").read_text(
        encoding="utf-8"
    )
    assert "[论文]" in log_text
    assert "[仓库发现]" in log_text
    assert "[仓库检查]" in log_text
    assert "[环境 Agent]" in log_text
    assert str(workspace / "result.json") in log_text


def test_main_json_keeps_machine_readable_stdout(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    pdf_path, workspace = _prepare_cli_case(tmp_path, monkeypatch)

    assert run_paper_module.main(
        [
            str(pdf_path),
            "--job-id",
            "cli-job",
            "--build-environment",
            "--json",
        ]
    ) == 0

    captured = capsys.readouterr()
    final_report = json.loads(captured.out)

    assert final_report["selected_repo_url"] == (
        "https://github.com/example/local-repo"
    )
    assert final_report["experiment_comparison"]["items"][0]["status"] == (
        "mismatch"
    )
    assert "paper2run 完成" not in captured.out
    assert "[论文]" in captured.err
    assert "output:" not in captured.err
    _assert_generated_files(workspace)


class FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_main_agent_dialogue_keeps_json_stdout_clean(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    question = "论文要求 GPU，但当前只能使用 CPU，是否允许继续最小复现？"
    actions = [
        {
            "action": "ask_human",
            "question": question,
            "reason": "实验环境无法与论文完全对齐",
        },
        {
            "action": "docker_build",
            "reason": "按用户确认继续构建",
        },
    ]
    monkeypatch.setattr(
        sys,
        "stdin",
        FakeTTY("y\ny\n允许，按 CPU 最小方案继续\n"),
    )
    pdf_path, workspace = _prepare_cli_case(
        tmp_path,
        monkeypatch,
        agent_actions=actions,
        preflight_status="unavailable",
    )

    assert run_paper_module.main(
        [
            str(pdf_path),
            "--job-id",
            "cli-job",
            "--build-environment",
            "--json",
        ]
    ) == 0

    captured = capsys.readouterr()
    final_report = json.loads(captured.out)

    assert final_report["selected_repo_url"] == (
        "https://github.com/example/local-repo"
    )
    assert "[环境预检]" in captured.err
    assert "基础镜像不可用" in captured.err
    assert "[仓库确认]" in captured.err
    assert "[复现计划确认]" in captured.err
    assert "[人工提问]" in captured.err
    assert question in captured.err
    assert "你的回复" in captured.err
    assert "已收到人工回复" in captured.err

    first_prompt = (
        workspace / "environment" / "agent_prompt_01.md"
    ).read_text(encoding="utf-8")
    assert "base_image_preflight" in first_prompt
    assert "unavailable" in first_prompt
    assert "拉取基础镜像失败" in first_prompt

    events = (
        workspace / "environment" / "agent_events.jsonl"
    ).read_text(encoding="utf-8")
    assert '"action": "ask_human"' in events
    assert "Human response: 允许，按 CPU 最小方案继续" in events

    log_text = (workspace / "logs" / "cli.log").read_text(
        encoding="utf-8"
    )
    assert "人工对话" in log_text
    assert f"DSH 问题：{question}" in log_text
    assert "用户回复：允许，按 CPU 最小方案继续" in log_text


def test_main_reproduction_plan_can_be_revised_by_human(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    agent_holder: list[FakeAgent] = []
    monkeypatch.setattr(
        sys,
        "stdin",
        FakeTTY("y\n把实验改为 ETTh1 和 DLinear\ny\n"),
    )
    pdf_path, workspace = _prepare_cli_case(
        tmp_path,
        monkeypatch,
        agent_holder=agent_holder,
    )

    assert run_paper_module.main(
        [str(pdf_path), "--job-id", "cli-job", "--build-environment"]
    ) == 0

    captured = capsys.readouterr()
    assert "[仓库确认]" in captured.err
    assert "[复现计划确认]" in captured.err
    assert "收到修改意见，正在让 DSH 重新生成" in captured.err
    assert len(agent_holder) == 1
    fake_agent = agent_holder[0]
    assert fake_agent.plan_feedback_calls[0] is None
    assert fake_agent.plan_feedback_calls[1] == "把实验改为 ETTh1 和 DLinear"
    assert fake_agent.previous_plan_calls[1] is not None
    log_text = (workspace / "logs" / "cli.log").read_text(
        encoding="utf-8"
    )
    assert "用户要求修改复现计划：把实验改为 ETTh1 和 DLinear" in log_text
    assert "已确认复现计划" in log_text


def test_initial_plan_allows_three_revisions(tmp_path, monkeypatch):
    agents = []
    monkeypatch.setattr(sys, "stdin", FakeTTY("y\nrev1\nrev2\nrev3\ny\n"))
    pdf, _ = _prepare_cli_case(tmp_path, monkeypatch, agent_holder=agents)
    assert run_paper_module.main([str(pdf), "--job-id", "cli-job", "--plan-reproduction"]) == 0
    assert agents[0].plan_feedback_calls == [None, "rev1", "rev2", "rev3"]


def test_main_stops_when_reproduction_plan_is_not_confirmed(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.setattr(sys, "stdin", FakeTTY("y\nn\n"))
    pdf_path, workspace = _prepare_cli_case(tmp_path, monkeypatch)

    assert run_paper_module.main(
        [str(pdf_path), "--job-id", "cli-job", "--build-environment"]
    ) == 1

    captured = capsys.readouterr()
    assert "用户未确认复现计划" in captured.err
    assert not (workspace / "environment" / "environment_plan.json").exists()

def test_main_run_experiment_wires_reproduction_workflow(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    pdf_path, workspace = _prepare_cli_case(tmp_path, monkeypatch)
    calls = []

    def fake_run(self, *, request):
        calls.append(request)
        stdout = self.workspace / "reproduction" / "runs" / "fake" / "stdout.log"
        stdout.parent.mkdir(parents=True, exist_ok=True)
        stdout.write_text("test_mse=0.1\n", encoding="utf-8")
        return RunResult(status="success", exit_code=0, stdout_path=str(stdout))

    monkeypatch.setattr(run_paper_module.DockerSandboxRunner, "run", fake_run)
    dataset_path = workspace / "dataset" / "tiny.csv"
    dataset_path.parent.mkdir(parents=True)
    dataset_path.write_bytes(b"x,y\n1,2\n")

    assert run_paper_module.main(
        [
            str(pdf_path),
            "--job-id",
            "cli-job",
            "--run-experiment",
        ]
    ) == 0

    captured = capsys.readouterr()
    assert "[实验执行]" in captured.err
    assert "主流程返回状态：reproduced" in captured.err

    result_path = workspace / "reproduction" / "result.json"
    assert result_path.is_file()
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    assert payload["status"] == "reproduced"
    statuses = {stage["stage"]: stage["status"] for stage in payload["stages"]}
    assert statuses == {
        "dataset": "completed",
        "smoke_test": "completed",
        "experiment": "completed",
        "metrics": "completed",
        "evaluation": "completed",
        "report": "completed",
    }
    assert payload["verdict"]["status"] == "reproduced"
    assert payload["observations"][0]["value"] == 0.1
    assert (workspace / "reproduction" / "reproduction.json").is_file()
    assert (workspace / "reproduction" / "reproduction_report.md").is_file()
    assert (workspace / "reproduction" / "comparison.md").is_file()
    assert payload["dataset"]["status"] == "available"
    assert [call.timeout_seconds for call in calls] == [60, 1800]
    assert calls[1].command == ["python", "train.py", "--batch_size", "128"]
    assert calls[1].mounts[1].container_path == "/datasets/tiny.csv"
    assert all(m.read_only for m in calls[1].mounts)
    assert payload["dataset"]["source"] == "local"
    assert payload["dataset"]["sha256"] == hashlib.sha256(
        b"x,y\n1,2\n"
    ).hexdigest()
    assert Path(payload["dataset"]["local_path"]).name == "tiny.csv"
    saved_plan = json.loads(
        (workspace / "planning" / "reproduction_plan.json").read_text(
            encoding="utf-8"
        )
    )
    assert saved_plan["dataset_plan"]["mode"] == "download"
    assert saved_plan["dataset_plan"]["filename"] == "tiny.csv"

@pytest.mark.skipif(
    os.getenv("PAPER2RUN_TEST_DOCKER") != "1", reason="requires local python:3.11-slim",
)
def test_cli_runs_one_epoch_in_docker(tmp_path, monkeypatch):
    """Stub the paper, retrieval and image build, run the actual execution chain."""
    pdf, workspace = _prepare_cli_case(tmp_path, monkeypatch)
    monkeypatch.setattr(run_paper_module, "_build_image_tag", lambda _: "python:3.11-slim")
    repo = tmp_path / "repository"
    (repo / "README.md").write_text(
        "python train.py --epochs 50 --data-path tiny.csv --output-dir results\n",
        encoding="utf-8",
    )
    (repo / "train.py").write_text(
        """import csv, sys
from pathlib import Path
epochs = int(sys.argv[2])
with open(sys.argv[4]) as stream:
    samples = list(csv.DictReader(stream))
weight = 0.0
for _ in range(epochs):
    for row in samples:
        x, y = float(row['x']), float(row['y'])
        weight -= 0.1 * (weight*x - y) * x
Path(sys.argv[6], 'weight.txt').write_text(str(weight))
""", encoding="utf-8")
    (workspace / "dataset").mkdir()
    (workspace / "dataset/tiny.csv").write_text("x,y\n1,2\n2,4\n", encoding="utf-8")
    assert run_paper_module.main([
        str(pdf), "--job-id", "cli-job", "--run-experiment", "--minimal",
    ]) == 0
    result = json.loads((workspace / "reproduction/result.json").read_text(encoding="utf-8"))
    run = result["experiment_run"]
    assert run["command"][3] == "1"
    assert float((Path(run["output_dir"]) / "weight.txt").read_text()) == pytest.approx(0.92)
    # train.py 不输出任何指标，指标提取阶段失败，整体判定为 failed。
    assert result["status"] == "failed"
    statuses = {stage["stage"]: stage["status"] for stage in result["stages"]}
    assert statuses["metrics"] == "failed"


def test_cli_selects_script_and_falls_back_without_rewriting_training_input(tmp_path, monkeypatch):
    pdf, workspace = _prepare_cli_case(tmp_path, monkeypatch)
    repository = tmp_path / "repository"
    (repository / "prepare.py").touch()
    (repository / "evaluate.py").touch()
    (repository / "run.sh").write_text(
        "python prepare.py --data-path raw.csv\n"
        "python train.py --epochs 25 --device cuda --data-path intermediate.csv\n"
        "python evaluate.py --device cuda\n", encoding="utf-8",
    )
    (workspace / "dataset").mkdir()
    (workspace / "dataset/tiny.csv").write_bytes(b"x,y\n1,2\n")
    calls = []
    def capture(self, *, request):
        calls.append(request)
        if request.probing:
            assert self.allow_gpu
            return RunResult(status="failed", exit_code=125, error_summary="missing GPU")
        return RunResult(status="success", exit_code=0)

    monkeypatch.setattr(run_paper_module.DockerSandboxRunner, "run", capture)
    assert run_paper_module.main([
        str(pdf), "--job-id", "cli-job", "--run-experiment", "--device", "auto",
        "--pipeline-script", "run.sh", "--minimal",
    ]) == 0
    assert len(calls) == 3 and calls[1].pipeline is None
    req = calls[-1]
    assert req.device == "cpu" and req.writable_copy
    assert req.pipeline.before[0][-1] == "/datasets/tiny.csv"
    assert req.pipeline.after[0][-1] == "cpu"
    assert req.command == ["python", "train.py", "--epochs", "1", "--device", "cpu",
                           "--data-path", "intermediate.csv"]


def test_cli_auto_rebuild_retains_logs_and_blocks_unchanged_build(tmp_path, monkeypatch):
    actions = [
        {"action": "docker_build", "reason": "initial"},
        {"action": "docker_build", "reason": "unchanged"},
        {"action": "write_file", "path": "other", "content": "not allowed", "reason": "test"},
        {"action": "write_file", "path": "Dockerfile", "content": "FROM mock-corrected\n", "reason": "dependency"},
        {"action": "docker_build", "reason": "new image"},
    ]
    pdf, workspace = _prepare_cli_case(tmp_path, monkeypatch, agent_actions=actions)
    (workspace / "dataset").mkdir()
    (workspace / "dataset/tiny.csv").write_bytes(b"x,y\n1,2\n")
    commands = []
    def capture(self, *, request):
        commands.append(request.command)
        if len(commands) == 2:
            return RunResult(status="failed", exit_code=1, error_summary="ModuleNotFoundError: No module named 'pkg'")
        return RunResult(status="success", exit_code=0)

    monkeypatch.setattr(run_paper_module.DockerSandboxRunner, "run", capture)
    assert run_paper_module.main([
        str(pdf), "--job-id", "cli-job", "--run-experiment", "--auto-rebuild",
    ]) == 0
    assert len(commands) == 4 and commands[:2] == commands[2:]
    env = workspace / "environment"
    assert not (env / "other").exists()
    assert (env / "Dockerfile").read_text().startswith("FROM mock-corrected")
    saved = next(env.glob("runtime-*/Dockerfile.before"))
    assert "python:3.10" in saved.read_text()


def test_command_review_constrains_suggestions_and_epoch_count(tmp_path):
    class Suggestion:
        def run_agent_turn(self, *args):
            return "1"

    choices = [
        ["python", "train.py", "--epochs", "3"],
        ["python", "train.py", "--epochs=80"],
    ]
    spec = ExperimentSpec(
        experiment_name="example", image_tag="local", command_candidates=choices,
        candidate_subdirs=["a", "b"],
    )
    run_paper_module._review_command(
        spec, minimal=True, confirm=lambda _: "2", agent=Suggestion(), workspace=tmp_path,
    )
    assert spec.experiment_command == ["python", "train.py", "--epochs=1"]
    assert spec.experiment_subdir == "b"
    assert choices[1][-1] == "--epochs=80"
    assert "80" in spec.warnings[-1]


def test_cli_writable_copy_only_applies_to_experiment(tmp_path, monkeypatch):
    pdf_path, workspace = _prepare_cli_case(tmp_path, monkeypatch)
    data = workspace / "dataset/tiny.csv"
    data.parent.mkdir()
    data.write_bytes(b"x,y\n1,2\n")
    calls = []

    def fake_run(self, *, request):
        calls.append(request)
        return RunResult(status="success", exit_code=0)

    monkeypatch.setattr(run_paper_module.DockerSandboxRunner, "run", fake_run)
    assert run_paper_module.main([
        str(pdf_path), "--job-id", "cli-job", "--run-experiment", "--writable-copy",
    ]) == 0
    assert [call.writable_copy for call in calls] == [False, True]


def test_cli_refuses_unbounded_minimal_experiment(tmp_path, monkeypatch):
    pdf_path, workspace = _prepare_cli_case(tmp_path, monkeypatch)
    dataset_path = workspace / "dataset/tiny.csv"
    dataset_path.parent.mkdir()
    dataset_path.write_bytes(b"x,y\n1,2\n")
    calls = []

    def fake_run(self, *, request):
        calls.append(request)
        return RunResult(status="success", exit_code=0)

    monkeypatch.setattr(run_paper_module.DockerSandboxRunner, "run", fake_run)
    assert run_paper_module.main([
        str(pdf_path), "--job-id", "cli-job", "--run-experiment", "--minimal",
    ]) == 1
    result = json.loads((workspace / "reproduction/result.json").read_text(encoding="utf-8"))
    assert result["stages"][2]["status"] == "skipped"
    assert result["warnings"] and not result["experiment_run"]
    assert [call.command for call in calls] == [["python", "-m", "pip", "check"]]


def test_plan_reviewer_lists_candidates_and_confirms_viewed_by_number(
    monkeypatch,
    capsys,
) -> None:
    metric_a = {
        "name": "MSE",
        "paper_value": 0.082,
        "paper_value_text": "0.082",
        "evidence": [{"locator": "Table 2", "quote": "0.082"}],
    }
    metric_b = {
        "name": "MSE",
        "paper_value": 0.056,
        "paper_value_text": "0.056",
        "evidence": [{"locator": "Table 9", "quote": "0.056"}],
    }
    plan = ReproductionPlan(
        paper_title="Test Paper",
        repository_url="https://github.com/example/repo",
        repository_status="likely_official",
        experiment_name="Exchange-Rate Linear T=96",
        dataset="Exchange-Rate",
        selection_reason="smallest reliable experiment",
        metric=metric_a,
        experiment_candidates=[
            ExperimentCandidate(
                candidate_id="E1",
                experiment_name="Exchange-Rate Linear T=96",
                dataset="Exchange-Rate",
                dataset_plan={
                    "mode": "download",
                    "source_url": "https://example.test/exchange.csv",
                    "filename": "exchange.csv",
                },
                model="Linear",
                configuration="seq_len=336, pred_len=96",
                metric=metric_a,
                recommendation_score=0.9,
                recommendation_reason="small and reliable",
            ),
            ExperimentCandidate(
                candidate_id="E2",
                experiment_name="ETTh1 DLinear T=96",
                dataset="ETTh1",
                dataset_plan={
                    "mode": "download",
                    "source_url": "https://example.test/etth1.csv",
                    "filename": "etth1.csv",
                },
                model="DLinear",
                configuration="seq_len=336, pred_len=96",
                metric=metric_b,
                recommendation_score=0.6,
                recommendation_reason="larger dataset",
                risks=["candidate risk"],
            ),
        ],
        selected_experiment_id="E1",
        tolerance_relative=0.1,
        tolerance_reason="test tolerance",
        success_definition="obtain metric",
        steps=[{"id": "S1", "goal": "run experiment"}],
        risks=["base risk"],
    )
    monkeypatch.setattr(sys, "stdin", FakeTTY("2\ny\n"))
    reporter = run_paper_module.ProgressReporter(stream=io.StringIO())

    decision = run_paper_module._make_plan_reviewer(reporter)(plan)

    captured = capsys.readouterr()
    assert "候选实验（按推荐度排序）" in captured.err
    assert "1. [0.90]" in captured.err
    assert "2. [0.60]" in captured.err
    assert "输入编号查看详情" in captured.err
    assert "[候选 E2 详情]" in captured.err
    assert "ETTh1 DLinear T=96" in captured.err
    assert (
        "数据准备：下载 https://example.test/etth1.csv → etth1.csv"
        in captured.err
    )
    assert captured.err.count("数据准备：下载") == 1
    assert "输入 y 确认此实验" in captured.err
    assert decision.action == "approve"
    assert decision.selected_experiment_id == "E2"

    selected = run_paper_module._select_reproduction_candidate(plan, "E2")
    assert selected.selected_experiment_id == "E2"
    assert selected.experiment_name == "ETTh1 DLinear T=96"
    assert selected.dataset == "ETTh1"
    assert selected.dataset_plan is not None
    assert selected.dataset_plan.source_url == (
        "https://example.test/etth1.csv"
    )
    assert selected.metric.paper_value == 0.056
    assert selected.risks == ["candidate risk", "base risk"]



def test_plan_reviewer_returns_to_list_and_confirms_recommended(
    monkeypatch,
    capsys,
) -> None:
    metric = {
        "name": "MSE",
        "paper_value": 0.1,
        "paper_value_text": "0.1",
        "evidence": [
            {"locator": "Table 1", "quote": "0.1", "page": 1}
        ],
    }
    plan = ReproductionPlan(
        paper_title="Test Paper",
        repository_url="https://github.com/example/repo",
        repository_status="likely_official",
        experiment_name="Demo experiment",
        dataset="Demo",
        selection_reason="smallest experiment",
        metric=metric,
        experiment_candidates=[
            ExperimentCandidate(
                candidate_id="E1",
                experiment_name="Demo experiment",
                dataset="Demo",
                model="DemoModel",
                configuration="demo config",
                metric=metric,
                recommendation_score=0.9,
                recommendation_reason="easy to run",
            )
        ],
        selected_experiment_id="E1",
        tolerance_relative=0.1,
        tolerance_reason="test tolerance",
        success_definition="obtain metric",
        steps=[{"id": "S1", "goal": "run experiment"}],
    )
    lower = plan.experiment_candidates[0].model_copy(
        update={"candidate_id": "E2", "recommendation_score": 0.1},
    )
    plan.experiment_candidates.insert(0, lower)
    plan.selected_experiment_id = "E2"
    monkeypatch.setattr(sys, "stdin", FakeTTY("1\nb\ny\n"))
    reporter = run_paper_module.ProgressReporter(stream=io.StringIO())

    decision = run_paper_module._make_plan_reviewer(reporter)(plan)

    captured = capsys.readouterr()
    assert "[候选 E1 详情]" in captured.err
    assert captured.err.count("候选实验（按推荐度排序）") >= 2
    assert "输入 y 确认第 1 个推荐实验" in captured.err
    assert decision.action == "approve"
    assert decision.selected_experiment_id == "E1"


def test_reproduction_modules_register_spec_builder_and_dataset_provider(tmp_path: Path) -> None:
    modules = run_paper_module._build_reproduction_modules(
        workspace=tmp_path, repository_path=tmp_path / "repo",
        reasoner=lambda *_: "",
    )
    assert isinstance(modules.runner, run_paper_module.RuntimeRepairAgent)

    assert isinstance(
        modules.spec_builder,
        run_paper_module.DefaultExperimentSpecBuilder,
    )
    assert isinstance(
        modules.dataset,
        run_paper_module.DefaultDatasetProvider,
    )
    assert modules.dataset is not None
    modules.dataset.close()
