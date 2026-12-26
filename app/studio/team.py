"""UI adapter around the existing composition root. No CLI scraping or auto-approval."""

from __future__ import annotations

import hashlib
import inspect
import os
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

from app import config
from app.approval import HumanReviewCancelled
from app.reproduction import (
    EnvironmentPlan,
    ExperimentSpec,
    ReproductionPlan,
    ReproductionWorkflow,
)
from scripts import run_paper as cli

from . import ndp
from .jobs import Job, public, save_json


def capacity():
    from .provision import model, windows

    try:
        model_path = model.agent_kwargs()["dsh_bin"]
    except (model.SetupError, OSError):
        model_path = config.DSH_BIN
    return {
        "dsh": model_path.is_file(),
        "docker": bool(shutil.which(config.DOCKER_BIN) or windows.docker_bin()),
        "git": bool(shutil.which(config.GIT_BIN)),
        "model": config.DSH_MODEL,
        "runner": "workspace"
        in inspect.signature(cli._build_reproduction_modules).parameters,
        "metrics": all(
            hasattr(cli, name)
            for name in (
                "DefaultMetricExtractor",
                "DefaultReproductionEvaluator",
                "DefaultReproductionReportRenderer",
            )
        ),
    }


def review(job: Job, agent, context, text: str, *, draft=None):
    planning = job.workspace / "planning"
    planning.mkdir(exist_ok=True)
    previous, feedback = None, None
    for revision in range(job.state.get("revision", 1) if draft else 1, 5):
        job.log(
            "复现计划",
            f"正在读取第 {revision} 版计划"
            if draft
            else f"正在生成第 {revision} 版计划",
        )
        # The agent writes its own default choice eagerly. Keep that draft out of
        # the downloadable plan until the person actually chooses an experiment.
        plan = draft or agent.plan_reproduction(
            paper_report=context.report,
            paper_text=text,
            repository_path=context.repository_path,
            repository_inspection=context.report.repo_inspection,
            output_dir=planning / f"draft-{revision}",
            human_feedback=feedback,
            previous_plan=previous,
        )
        draft = None
        job.check()
        selected = context.report.selected_repo_url or ""
        if plan.repository_url.lower().rstrip("/").removesuffix(
            ".git"
        ) != selected.lower().rstrip("/").removesuffix(".git"):
            raise ValueError("计划中的仓库与已确认的仓库不一致，已停止。")
        doc = plan.model_dump(mode="json")
        save_json(planning / f"revision-{revision}.json", doc)
        ids = [c.candidate_id for c in plan.experiment_candidates]
        if len(set(ids)) != len(ids) or any(
            not key.strip() or key != key.strip() for key in ids
        ):
            raise ValueError("实验编号无效或重复，无法确认实验。")
        answer = job.ask(
            "复现计划",
            "请确认这次复现的实验",
            ["approve"] + (["revise"] if revision < 4 else []),
            options=ids or ["default"],
            plan=doc,
            revision=revision,
            checkpoint="review",
        )
        if answer["action"] == "approve":
            if ids:
                plan = cli._select_reproduction_candidate(plan, answer["value"])
            save_json(planning / "reproduction_plan.json", plan.model_dump(mode="json"))
            job.log(
                "复现计划",
                f"已确认实验 {answer['value']} · {plan.experiment_name}",
                plan=plan.model_dump(mode="json"),
                checkpoint="environment",
            )
            return plan
        previous, feedback = plan, answer["value"]


def _checked_build(job: Job, approved: str, build):
    """Make a revised Dockerfile visible before the agent builds it."""

    def run(path: Path, tag: str):
        nonlocal approved
        job.check()
        current = (path / "Dockerfile").read_text(encoding="utf-8")
        if current != approved:
            choice = job.ask(
                "环境计划",
                "环境修复已更新 Dockerfile，请重新检查构建内容。",
                ["build", "finish"],
                dockerfile=current,
            )
            if choice["action"] == "finish":
                raise HumanReviewCancelled("已停止构建")
            approved = current
        job.log("环境构建", "正在构建镜像，请等待本次 Docker 操作结束。")
        return build(path, tag)

    return run


class _Dataset:
    def __init__(self, job, service):
        self.job = job
        self.service = service

    def prepare(self, *, request, workspace):
        self.job.log(
            "数据准备",
            f"正在准备 {request.name}，目标位置 {request.target_relative_path}",
        )
        result = self.service.prepare(request=request, workspace=workspace)
        message = f"{request.name} 已就绪"
        if result.status == "failed":
            message = result.error_summary or f"{request.name} 准备失败"
        self.job.log("数据准备", message)
        return result


class _Runner:
    def __init__(self, job, service, smoke_count):
        self.job = job
        self.service = service
        self.remaining = smoke_count

    def run(self, *, request):
        stage = "冒烟测试" if self.remaining else "实验执行"
        self.remaining = max(0, self.remaining - 1)
        self.job.log(stage, "即将执行 " + " ".join(request.command))
        result = self.service.run(request=request)
        self.job.log(
            stage,
            f"运行状态 {result.status}，退出码 {result.exit_code}。{result.error_summary or ''}",
        )
        return result


def _load_execution(job, plan, tag):
    """An execution checkpoint may reuse only the exact confirmed local inputs."""
    try:
        raw = (job.workspace / "planning" / "spec.json").read_bytes()
        spec = ExperimentSpec.model_validate_json(raw)
    except (OSError, ValueError) as exc:
        raise ValueError(
            "找不到有效的实验规格。请重新创建任务，未构建或运行。"
        ) from exc
    if (
        job.state.get("spec_digest") != hashlib.sha256(raw).hexdigest()
        or job.state.get("plan") != plan.model_dump(mode="json")
        or spec.experiment_name != plan.experiment_name
        or spec.metric_targets != [plan.metric]
        or spec.image_tag != tag
    ):
        raise ValueError(
            "保存的实验规格与确认的计划不一致。请重新创建任务，未构建或运行。"
        )
    return spec


def _docker_path(setup):
    executable = setup.engine.docker_bin() if setup else None
    if (
        executable
        and Path(executable).is_absolute()
        and Path(executable).parent.is_dir()
    ):
        folder = str(Path(executable).parent)
        if folder not in os.environ.get("PATH", "").split(os.pathsep):
            os.environ["PATH"] = folder + os.pathsep + os.environ.get("PATH", "")
    return executable or config.DOCKER_BIN


def _require_image(executable, tag):
    """Inspect a local tag only. Never pull or rebuild on a resumed run."""
    try:
        subprocess.run(
            [str(executable), "image", "inspect", tag],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(
            "未找到之前的本地镜像或 Docker 未就绪，未启动实验。请检查引擎和镜像，必要时新建任务并重新确认构建。"
        ) from exc


def plan_and_run(job: Job, agent, context, text: str, *, resuming=None, setup=None):
    if (
        resuming is None
        and job.ask(
            "复现计划", "生成复现计划会调用模型，可能产生费用。", ["plan", "finish"]
        )["action"]
        == "finish"
    ):
        return
    if resuming in {"environment", "build", "execution"}:
        try:
            plan = ReproductionPlan.model_validate_json(
                (job.workspace / "planning/reproduction_plan.json").read_bytes()
            )
        except (OSError, ValueError) as exc:
            raise ValueError("已确认的计划丢失或无法读取，请重新创建任务。") from exc
    else:
        draft = (
            ReproductionPlan.model_validate(job.state["plan"])
            if resuming == "review"
            else None
        )
        plan = review(job, agent, context, text, draft=draft)
    path = job.workspace / "environment"
    tag = cli._build_image_tag(job.directory.name)
    if resuming == "execution":
        spec = _load_execution(job, plan, tag)
        job.log("实验执行", "已读取保存的实验规格。等待重新确认，尚未启动实验。")
        return _execute(job, agent, context, plan, tag, saved_spec=spec, setup=setup)
    if resuming == "build":
        env = EnvironmentPlan.model_validate_json(
            (path / "environment_plan.json").read_bytes()
        )
    else:
        if (
            job.ask(
                "环境计划",
                "生成运行环境方案会调用模型，可能产生费用。",
                ["environment", "finish"],
            )["action"]
            == "finish"
        ):
            return
        job.log("环境计划", "正在准备实验环境方案")
        env = agent.plan_environment(
            reproduction_plan=plan,
            repository_path=context.repository_path,
            repository_inspection=context.report.repo_inspection,
            output_dir=path,
        )
    job.update(checkpoint="build")
    doc = (path / "Dockerfile").read_text(encoding="utf-8")
    available = capacity()
    if setup is not None:
        if not setup.view(refresh=True)["system"]["ready"]:
            job.log("等待准备", "环境方案已保存，请准备实验运行环境。", dockerfile=doc)
            return
        _docker_path(setup)
    elif not available["docker"]:
        job.log(
            "环境计划", "配置已保存。当前未检测到 Docker，未构建镜像。", dockerfile=doc
        )
        return
    reply = job.ask(
        "环境计划",
        "准备实验环境会下载镜像、执行构建并可能调用付费模型。请先确认来源和配置。",
        ["build", "finish"],
        dockerfile=doc,
    )
    if reply["action"] == "finish":
        return

    job.log("环境构建", "检查基础镜像")
    check = cli.preflight_base_image(
        base_image=env.base_image,
        environment_dir=path,
        progress=lambda line: job.log("环境构建", line),
    )

    repair = cli.EnvironmentRepairAgent(
        reasoner=_reasoner(job, agent),
        human_responder=_responder(job),
        progress=job.log,
    )
    repair.build_tool = _checked_build(job, doc, repair.build_tool)
    result = repair.run(
        environment_plan=env,
        environment_dir=path,
        image_tag=tag,
        session_id=f"{job.directory.name}-environment-repair",
        repository_path=context.repository_path,
        repository_inspection=context.report.repo_inspection,
        experiment_comparison=context.report.experiment_comparison,
        base_image_preflight=check,
    )
    job.check()
    if result.status == "needs_human":
        job.log(
            "人工确认",
            f"环境未就绪，需人工处理。{result.summary}",
            needs_human=public(result.summary),
        )
        return
    if result.status != "success":
        raise RuntimeError(f"环境构建未完成。{result.summary}")
    job.log("环境构建", "已构建镜像 " + tag)
    _execute(job, agent, context, plan, tag, env=env, setup=setup)


def _responder(job):
    def human(question):
        return job.ask("人工确认", str(question), ["answer"])["value"]

    return human


def _reasoner(job, agent):
    def reason(prompt, workspace, session):
        job.check()
        return agent.run_agent_turn(prompt, workspace, session)

    return reason


def _execute(
    job,
    agent,
    context,
    plan,
    tag,
    *,
    env=None,
    saved_spec=None,
    setup=None,
    trial_check=None,
):
    available = capacity()
    human = _responder(job)
    args = (
        {
            "workspace": job.workspace,
            "repository_path": context.repository_path,
            "reasoner": _reasoner(job, agent),
            "confirm": human,
        }
        if available["runner"]
        else {}
    )
    modules = cli._build_reproduction_modules(**args)
    try:
        if trial_check:
            from .ndp_trial import COMMAND

            modules = replace(
                modules,
                runner=cli.DockerSandboxRunner(
                    workspace=job.workspace,
                    repository_path=context.repository_path,
                    docker_bin=_docker_path(setup),
                    allow_gpu=False,
                ),
                metric_extractor=None,
                evaluator=None,
                report_renderer=None,
            )
        # c94cf8f defaults to 10% unless the composition root passes a tolerance.
        # The shared workflow does not carry this value in its ExperimentSpec.
        if isinstance(
            modules.evaluator, getattr(cli, "DefaultReproductionEvaluator", ())
        ):
            modules = replace(
                modules,
                evaluator=cli.DefaultReproductionEvaluator(
                    tolerance_relative=plan.tolerance_relative
                ),
            )
            job.log(
                "复现计划",
                f"已采用本次计划的相对容差 {plan.tolerance_relative * 100:.6g}%",
            )
        if saved_spec is not None:
            spec = saved_spec
        else:
            spec = ReproductionWorkflow(modules).build_experiment_spec(
                reproduction_plan=plan,
                repository_inspection=context.report.repo_inspection,
                environment_plan=env,
                image_tag=tag,
                repository_path=context.repository_path,
            )
            if not spec:
                raise RuntimeError("当前版本未提供实验规格。")
            if trial_check:
                spec.experiment_command = list(COMMAND)
                spec.experiment_subdir = "."
                spec.pipeline = None
                spec.command_candidates = []
                spec.candidate_pipelines = []
                spec.candidate_subdirs = []
                spec.warnings = []
                spec.device = "cpu"
            elif hasattr(cli, "_review_command"):
                cli._review_command(
                    spec,
                    minimal=False,
                    confirm=human,
                    agent=agent,
                    workspace=job.workspace,
                )
            if ndp.epochs(job, spec.experiment_command) and hasattr(
                spec, "writable_copy"
            ):
                spec.writable_copy = True
                spec.warnings.append(
                    "NDP 将在容器内副本中写入测试记录。单次运行不能替代论文的多次实验。"
                )
            path = job.workspace / "planning" / "spec.json"
            save_json(path, spec.model_dump(mode="json"))
            job.update(
                checkpoint="execution",
                spec_digest=hashlib.sha256(path.read_bytes()).hexdigest(),
            )
        pipeline = getattr(spec, "pipeline", None)
        details = {
            "command": spec.experiment_command,
            "smoke": spec.smoke_commands,
            "dataset": spec.dataset_request.model_dump(mode="json")
            if spec.dataset_request
            else None,
            "subdir": getattr(spec, "experiment_subdir", "."),
            "before": pipeline.before if pipeline else [],
            "after": pipeline.after if pipeline else [],
            "timeout_seconds": spec.timeout_seconds,
            "warnings": getattr(spec, "warnings", []),
            "runner": modules.runner is not None,
        }
        question = "确认后将准备数据、运行冒烟测试及实验命令。"
        if modules.runner is None:
            question = "当前版本未接入实验执行器，继续仅准备数据并记录阶段状态。"
        elif not spec.experiment_command:
            question = "没有可执行的实验命令，继续仅准备数据和运行冒烟测试。"
        if trial_check:
            question = (
                "运行作者的 1D Sines 实验，CPU 训练 1 轮。容器不联网，不调用模型。"
            )
        elif modules.runner:
            question += "失败诊断可能调用付费模型。请确认实验内容及费用。"
        decision = job.ask("实验执行", question, ["run", "finish"], execution=details)
        if decision["action"] == "finish":
            return
        if trial_check:
            trial_check()
        if saved_spec is not None and modules.runner:
            job.log("实验执行", "核对本地镜像 " + tag)
            _require_image(_docker_path(setup), tag)
        job.log("实验执行", f"已提交 {spec.experiment_name}")
        tracked = replace(
            modules,
            dataset=_Dataset(job, modules.dataset) if modules.dataset else None,
            runner=_Runner(job, modules.runner, len(spec.smoke_commands))
            if modules.runner
            else None,
        )
        output = ReproductionWorkflow(tracked).run(spec=spec, workspace=job.workspace)
        job.check()
        folder = job.workspace / "reproduction"
        folder.mkdir(exist_ok=True)
        measured = ndp.evidence(job, spec.experiment_command, output.experiment_run)
        if measured:
            save_json(folder / "ndp-check.json", measured)
            job.update(ndp_check=measured)
        save_json(folder / "result.json", output.model_dump(mode="json"))
        for stage in output.stages:
            job.log("阶段记录", f"{stage.stage} · {stage.status} · {stage.message}")
        job.log(
            "结果",
            "已收到工作流记录",
            result=output.model_dump(mode="json"),
            checkpoint=None,
        )
    finally:
        if hasattr(modules.dataset, "close"):
            modules.dataset.close()
