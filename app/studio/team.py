"""UI adapter around the existing composition root. No CLI scraping or auto-approval."""

from __future__ import annotations

import inspect
import shutil
from dataclasses import replace
from pathlib import Path

from app import config
from app.approval import HumanReviewCancelled
from app.reproduction import ReproductionWorkflow
from scripts import run_paper as cli

from .jobs import Job, public, save_json


def capacity():
    return {
        "dsh": config.DSH_BIN.is_file(),
        "docker": bool(shutil.which(config.DOCKER_BIN)),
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


def review(job: Job, agent, context, text: str):
    planning = job.workspace / "planning"
    planning.mkdir(exist_ok=True)
    previous, feedback = None, None
    for revision in range(1, 5):
        job.log("复现计划", f"正在生成第 {revision} 版计划")
        # The agent writes its own default choice eagerly. Keep that draft out of
        # the downloadable plan until the person actually chooses an experiment.
        plan = agent.plan_reproduction(
            paper_report=context.report,
            paper_text=text,
            repository_path=context.repository_path,
            repository_inspection=context.report.repo_inspection,
            output_dir=planning / f"draft-{revision}",
            human_feedback=feedback,
            previous_plan=previous,
        )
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
        )
        if answer["action"] == "approve":
            if ids:
                plan = cli._select_reproduction_candidate(plan, answer["value"])
            save_json(planning / "reproduction_plan.json", plan.model_dump(mode="json"))
            job.log(
                "复现计划",
                f"已确认实验 {answer['value']} · {plan.experiment_name}",
                plan=plan.model_dump(mode="json"),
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


def plan_and_run(job: Job, agent, context, text: str):
    if (
        job.ask("复现计划", "继续调用模型生成复现计划？", ["plan", "finish"])["action"]
        == "finish"
    ):
        return
    plan = review(job, agent, context, text)
    if (
        job.ask("环境计划", "继续调用模型生成环境配置？", ["environment", "finish"])[
            "action"
        ]
        == "finish"
    ):
        return
    path = job.workspace / "environment"
    job.log("环境计划", "正在生成环境与 Dockerfile")
    env = agent.plan_environment(
        reproduction_plan=plan,
        repository_path=context.repository_path,
        repository_inspection=context.report.repo_inspection,
        output_dir=path,
    )
    doc = (path / "Dockerfile").read_text(encoding="utf-8")
    available = capacity()
    if not available["docker"]:
        job.log(
            "环境计划", "配置已保存。当前未检测到 Docker，未构建镜像。", dockerfile=doc
        )
        return
    reply = job.ask(
        "环境计划",
        "构建将拉取镜像并运行 Dockerfile，请先检查内容。",
        ["build", "finish"],
        dockerfile=doc,
    )
    if reply["action"] == "finish":
        return

    def human(question):
        return job.ask("人工确认", str(question), ["answer"])["value"]

    job.log("环境构建", "检查基础镜像")
    check = cli.preflight_base_image(
        base_image=env.base_image,
        environment_dir=path,
        progress=lambda line: job.log("环境构建", line),
    )

    def reason(prompt, workspace, session):
        job.check()
        return agent.run_agent_turn(prompt, workspace, session)

    repair = cli.EnvironmentRepairAgent(
        reasoner=reason, human_responder=human, progress=job.log
    )
    repair.build_tool = _checked_build(job, doc, repair.build_tool)
    tag = cli._build_image_tag(job.directory.name)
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
    args = (
        {
            "workspace": job.workspace,
            "repository_path": context.repository_path,
            "reasoner": reason,
            "confirm": human,
        }
        if available["runner"]
        else {}
    )
    modules = cli._build_reproduction_modules(**args)
    try:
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
        workflow = ReproductionWorkflow(modules)
        spec = workflow.build_experiment_spec(
            reproduction_plan=plan,
            repository_inspection=context.report.repo_inspection,
            environment_plan=env,
            image_tag=tag,
            repository_path=context.repository_path,
        )
        if not spec:
            raise RuntimeError("当前版本未提供实验规格。")
        if hasattr(cli, "_review_command"):
            cli._review_command(
                spec, minimal=False, confirm=human, agent=agent, workspace=job.workspace
            )
        save_json(
            job.workspace / "planning" / "spec.json", spec.model_dump(mode="json")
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
        question = "核对数据、冒烟测试和实验命令"
        if modules.runner is None:
            question = "当前版本未接入实验执行器，继续仅准备数据并记录阶段状态。"
        elif not spec.experiment_command:
            question = "没有可执行的实验命令，继续仅准备数据和运行冒烟测试。"
        decision = job.ask("实验执行", question, ["run", "finish"], execution=details)
        if decision["action"] == "finish":
            return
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
        save_json(folder / "result.json", output.model_dump(mode="json"))
        for stage in output.stages:
            job.log("阶段记录", f"{stage.stage} · {stage.status} · {stage.message}")
        job.log("结果", "已收到工作流记录", result=output.model_dump(mode="json"))
    finally:
        if hasattr(modules.dataset, "close"):
            modules.dataset.close()
