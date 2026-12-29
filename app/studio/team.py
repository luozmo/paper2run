"""UI adapter around the existing composition root. No CLI scraping or auto-approval."""

from __future__ import annotations

import hashlib
import json
import inspect
import os
import re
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

from . import input_investigation, input_tools, input_observer
from . import reader, data_inputs, experiments, recovery, repository
from .jobs import Job, save_json
from .repair import StudioRepair


def capacity():
    from .provision import model, windows

    selected = model.probe()
    return {
        "dsh": selected["ready"],
        "docker": bool(shutil.which(config.DOCKER_BIN) or windows.docker_bin()),
        "git": bool(shutil.which(config.GIT_BIN)),
        "model": selected.get("connection", {}).get("model", ""),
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
        notes = {}
        if draft:
            plan = draft
        else:
            plan, notes = reader.planning(
                agent,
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
        overview = experiments.overview(plan, context.repository_path)
        descriptions = reader.descriptions(plan, notes)
        for key, detail in descriptions.items():
            overview[key].update(detail)
        if draft and job.state.get("experiment_notes"):
            overview = job.state["experiment_notes"]
        draft = None
        answer = job.ask(
            "复现计划",
            "请确认这次复现的实验",
            ["approve"] + (["revise"] if revision < 4 else []),
            options=ids or ["default"],
            plan=doc,
            experiment_notes=overview,
            revision=revision,
            checkpoint="review",
        )
        if answer["action"] == "approve":
            if answer.get("experiments"):
                job.update(queue_selection=answer["experiments"], queue_plan=doc,
                           queue_conditions=answer.get("conditions"),
                           queue_mode=answer.get("mode","paper"), experiment_minutes=answer["experiment_minutes"])
            if ids:
                plan = cli._select_reproduction_candidate(plan, answer["value"])
            save_json(planning / "reproduction_plan.json", plan.model_dump(mode="json"))
            from .reading import publish

            publish(job, context.report, plan, overview)
            job.log(
                "复现计划",
                f"已确认实验 {answer['value']} · {plan.experiment_name}",
                plan=plan.model_dump(mode="json"),
                checkpoint="environment",
            )
            return plan
        previous, feedback = plan, answer["value"]


def selected_plan(job, base, key):
    """Select from the current catalog, restoring only this candidate's detail."""
    plan = cli._select_reproduction_candidate(base, key)
    note = job.state.get("experiment_notes", {}).get(key, {})
    if note.get("needs_detail"):
        return plan
    detail = note.get("protocol_detail")
    if detail:
        return ReproductionPlan.model_validate({**plan.model_dump(), **detail})
    return plan


def prepare_selected(job, agent, context, plan):
    key = plan.selected_experiment_id
    notes = job.state.get("experiment_notes", {})
    if not notes.get(key, {}).get("needs_detail"):
        return plan
    if not agent:
        raise ValueError("请先连接模型服务以生成单项方案。")
    from app.pdf_loader import load_pdf
    from .queueing import protocol
    job.log("复现计划", f"正在核实 {plan.experiment_name} 的数据、步骤和预期产出。")
    text = "\n\n".join(page.text for page in load_pdf(job.directory / "paper.pdf").pages)
    folder = job.workspace / "planning"
    plan, hints = reader.detail(agent, context.report, text, plan, folder,
                                conditions=notes[key].get("conditions"),
                                feedback=lambda issue: job.log("复现计划", "正在请模型修正。" + issue))
    item = next(c for c in plan.experiment_candidates if c.candidate_id == key)
    note = dict(notes[key], needs_detail=False)
    previous = note.get("repetitions") or {}
    rule = protocol(item.model_dump(), {**previous, **{k:v for k,v in hints.items() if v is not None}})
    if not rule["known"]:
        rule["count"] = None
    note["repetitions"] = rule
    note["data"] = experiments.overview(plan, context.repository_path)[key].get("data", {})
    doc = plan.model_dump(mode="json")
    note["protocol_detail"] = {field: doc[field] for field in (
        "steps", "success_definition", "tolerance_relative", "tolerance_reason",
        "risks", "dataset_plan",
    )}
    save_json(folder / "reproduction_plan.json", doc)
    save_json(folder / f"detail-{hashlib.sha256(key.encode()).hexdigest()[:24]}.json", doc)
    job.log("实验执行" if job.state.get("queue") else "环境准备",
            f"已保存 {plan.experiment_name} 的详细方案。",
            plan=doc, queue_plan=doc, experiment_notes={**notes, key:note})
    return plan


def _checked_build(job: Job, approved: str, build):
    """Make a revised Dockerfile visible before the agent builds it."""

    def run(path: Path, tag: str):
        nonlocal approved
        job.check()
        current = (path / "Dockerfile").read_text(encoding="utf-8")
        if current != approved and job.current.started and job.state.get("consent"):
            if re.search(r"(?im)^\s*(?:ADD|COPY|FROM)\s", current) and [
                line
                for line in current.splitlines()
                if re.match(r"(?i)^\s*(?:ADD|COPY|FROM)\s", line)
            ] != [
                line
                for line in approved.splitlines()
                if re.match(r"(?i)^\s*(?:ADD|COPY|FROM)\s", line)
            ]:
                raise ValueError("环境方案改变了基础镜像或输入范围，已暂停。")
            approved = current
        if current != approved:
            choice = job.ask(
                "环境计划",
                "修复方案改变了安装内容，重新构建可能下载新依赖。请确认是否继续。",
                ["build", "finish"],
                dockerfile=current,
            )
            if choice["action"] == "finish":
                raise HumanReviewCancelled("已停止构建")
            approved = current
        if (path / "Dockerfile").read_text(encoding="utf-8") != approved:
            raise RuntimeError("确认期间构建文件发生变化，请重新核对。")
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
        purpose = getattr(request, "purpose", None)
        stage = (
            "冒烟测试"
            if purpose in {"smoke", "device", "recheck"}
            or (not purpose and self.remaining)
            else "实验执行"
        )
        self.remaining = max(0, self.remaining - 1)
        self.job.log(stage, "即将执行 " + " ".join(request.command))
        observed = (
            stage == "实验执行"
            and self.job.state["execution"]["data_check"].get("admission")
            == "observe_on_run"
        )
        if observed:
            hashes = json.loads(
                (self.job.workspace / "planning/input-review.json").read_bytes()
            )["inputs"]
            if self.job.state["execution"]["data_check"]["state"] == "measurement":
                hashes = None
            request = input_observer.observe(request, hashes)
        result = self.service.run(request=request)
        self.job.check()
        if observed and hashes is not None:
            input_observer.receipt(self.job, result, hashes)
        self.job.log(
            stage,
            f"运行状态 {result.status}，退出码 {result.exit_code}。{result.error_summary or ''}",
        )
        return result


def _load_execution(job, plan, tag):
    """An execution checkpoint may reuse only the exact confirmed local inputs."""
    try:
        raw = repository.task_file(job, "planning", "spec.json").read_bytes()
        spec = ExperimentSpec.model_validate_json(raw)
    except (OSError, ValueError) as exc:
        raise ValueError(
            "找不到有效的实验规格。请重新创建任务，未构建或运行。"
        ) from exc
    if (
        job.state.get("spec_digest") != hashlib.sha256(raw).hexdigest()
        or ReproductionPlan.model_validate(job.state.get("plan")) != plan
        or spec.experiment_name != plan.experiment_name
        or spec.metric_targets != plan.targets
        or spec.image_tag != tag
    ):
        raise ValueError(
            "保存的实验规格与确认的计划不一致。请重新创建任务，未构建或运行。"
        )
    return spec


def _check_mount(spec, repo):
    if (
        len(spec.mounts) != 1
        or not spec.mounts[0].read_only
        or spec.mounts[0].container_path != spec.workdir
        or Path(spec.mounts[0].host_path) != repo
    ):
        raise ValueError("实验仓库与保存的只读位置不一致，请恢复原记录。")


def _confirm_execution(
    job, context, plan, tag, spec, modules, setup, resumed, agent
):
    repo = context.repository_path
    if modules.runner or (spec.mounts and spec.mounts[0].read_only):
        _check_mount(spec, repo)

    def inspect_data(previous=None):
        verified, checkout = repository.verify(
            job, selected=plan.repository_url, expected=repo
        )
        if _load_execution(job, plan, tag) != spec:
            raise ValueError("保存的实验规格发生变化，已暂停。")
            review = data_inputs.Review("none", "示例实验使用内置数据生成流程。")
        else:
            if previous and previous.info.get("observation"):
                observed = previous.info["observation"]
                original = data_inputs.review(
                    repo, job.workspace, plan, spec, reuse=False
                )
                if previous.kind == "measurement":
                    if (
                        original.kind != "unknown"
                        or original.reads.blocked
                        or original.missing
                        or input_investigation.fingerprint(repo, spec, original)
                        != job.state["investigation"]["identity"]
                    ):
                        raise ValueError("试跑后实验文件已变化，请重新核对。")
                    return input_investigation.measurement_review(original, observed), checkout
                reads, error = input_tools.verify(
                    repo, spec, observed["paths"], original.reads, observation=observed
                )
                if error:
                    raise ValueError("数据与试读记录不一致。")
                review = input_investigation.finish(
                    job, repo, plan, spec, reads, observation=observed
                )
            elif previous:
                resolved = (
                    input_tools.replay(repo, spec) if previous.admission else None
                )
                review = data_inputs.prepare(
                    verified,
                    job.workspace,
                    plan,
                    spec,
                    search=False,
                    reuse=False,
                    resolved=resolved,
                )
                if previous.kind == "public" and previous.overlay:
                    review = data_inputs.review(
                        previous.overlay, job.workspace, plan, spec, reuse=False
                    )
                    if review.ready and review.hashes == previous.hashes:
                        review.kind = previous.kind
                        review.info = previous.info
                        review.overlay = previous.overlay
            else:
                review = input_investigation.prepare_once(job, verified, plan, spec, agent)
                runner = None
                if job.current.started and modules.runner and review.kind == "unknown":
                    image = _require_image(_docker_path(setup), tag)
                    if not image or job.state.get("image_id") not in (None, image):
                        raise ValueError("实验环境已变化，已暂停。")
                    job.update(image_id=image)
                    runner = cli.DockerSandboxRunner(
                        workspace=job.workspace,
                        repository_path=repo,
                        docker_bin=_docker_path(setup),
                        allow_gpu=False,
                    )
                    runner.register_cancel = job.current.register_cancel
                review = input_investigation.resolve(
                    job, agent, repo, plan, spec, review, runner=runner
                )
        return review, checkout

    while True:
        job.log(
            "数据核对",
            "正在核对实验需要的数据和读取位置。",
            execution_failure=None,
            diagnosis=None,
        )
        review, checkout = inspect_data()
        data_inputs.record(job, review)
        details = {
            "runner": bool(modules.runner),
            "command": spec.experiment_command,
            "dataset": spec.dataset_request.model_dump(mode="json")
            if spec.dataset_request
            else None,
            "data_check": review.view(),
            "device": getattr(spec, "device", "cpu"),
            "timeout_seconds": spec.timeout_seconds,
            "smoke": spec.smoke_commands,
        }
        question = "确认后在隔离环境中检查启动条件，通过后运行实验。"
        actions = ["run", "recheck", "finish"]
        if not modules.runner:
            question = "当前版本只支持准备数据。请使用整合版运行实验。"
        elif not spec.experiment_command:
            question = "只检查启动条件，尚未选择实验入口。"
        if not review.ready:
            question = "数据核对尚未完成。已保留计划和环境。"
            actions = ["recheck", "finish"]
            if review.kind == "unknown" and not agent:
                question = "已保留计划和环境。连接模型后可继续调查数据读取方式。"
            if (job.state.get("source_check") or {}).get(
                "declined"
            ) and review.kind == "missing":
                actions.insert(0, "search_public")
            if (
                review.kind == "unknown"
                and agent
                and (
                    (job.state.get("investigation") or {}).get("refused")
                    or (job.state.get("investigation") or {}).get("paused")
                )
            ):
                actions.insert(0, "investigate")
        elif review.admission == "observe_on_run":
            question = "读取数据时会同时开始训练。将在隔离环境中核对实际使用情况。"
        elif modules.runner:
            question += (
                " 失败时可单独选择是否使用可能收费的模型诊断。"
                if agent
                else " 本次运行无需模型服务。"
            )
        if review.kind == "single":
            details["data_check"]["filename"] = review.missing[0]
        if review.kind == "restricted":
            details["data_check"]["files"] = [
                Path(path).name for path in review.missing
            ]
        if (
            not job.current.started
            and review.kind == "unknown"
            and job.state.get("consent")
        ):
            job.update(
                execution=details,
                paused_reason="本地检查尚未确认读取方式。继续复现后可在隔离环境试跑，计划和环境已保存。",
                can_continue=True,
            )
            return None
        if job.current.started:
            job.update(execution=details, can_continue=False)
            if not review.ready:
                job.log(
                    "数据核对",
                    review.label,
                    paused_reason=review.label,
                    can_continue=False,
                )
                return None
            choice = {"action": "run"}
        else:
            choice = job.ask(
                "实验执行" if review.ready else "数据核对",
                question,
                actions,
                execution=details,
                kind="data",
            )
        if choice["action"] == "finish":
            return None
        if choice["action"] == "search_public":
            job.update(source_check=dict(authorized=True, name=review.name))
            continue
        if choice["action"] == "investigate":
            job.update(
                investigation=dict(
                    job.state["investigation"],
                    refused=False,
                    approved=False,
                    paused=False,
                )
            )
            continue
        if choice["action"] == "recheck":
            continue
        current, latest = inspect_data(review)
        if current.fingerprint() != review.fingerprint() or checkout != latest:
            job.current.started = False
            job.log("数据核对", "数据或代码已变化，请重新确认。")
            continue
        if modules.runner and (resumed or job.state.get("image_id")):
            actual = _require_image(_docker_path(setup), tag)
            if job.state.get("image_id") and job.state["image_id"] != actual:
                raise ValueError("镜像内容已变化，请恢复之前的镜像再继续。")
            if actual:
                job.update(image_id=actual)
        if review.admission == "observe_on_run" and review.overlay:
            verified = data_inputs.review(
                review.overlay,
                job.workspace,
                plan,
                spec,
                resolved=input_tools.replay(review.overlay, spec),
                reuse=False,
            )
            if verified.fingerprint() != review.fingerprint():
                raise ValueError("运行副本与核对记录不一致。")
            current.overlay = review.overlay
        effective = data_inputs.bind(spec, current)
        if (
            current.kind == "measurement"
            and current.info["observation"]["trial"]["status"] in {"success", "reused"}
            and effective.smoke_commands
        ):
            # The same entry just completed in this image with unchanged inputs.
            # Generated environment diagnostics add no startup evidence here.
            effective = effective.model_copy(update={"smoke_commands": []})
            job.log("实验执行", "试跑已完成，已确认实验可以启动。")
        save_json(
            job.workspace / "planning" / "effective-spec.json",
            effective.model_dump(mode="json"),
        )
        return effective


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
        result = subprocess.run(
            [str(executable), "image", "inspect", tag, "--format", "{{.Id}}"],
            check=True,
            stdout=-1,
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
        return result.stdout.decode().strip() if result else None
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(
            "未找到之前的本地镜像或 Docker 未就绪，未启动实验。请检查引擎和镜像，必要时新建任务并重新确认构建。"
        ) from exc


def plan_and_run(job: Job, agent, context, text: str, *, resuming=None, setup=None):
    if (
        resuming is None
        and not job.state.get("consent")
        and job.ask(
            "复现计划", "生成复现计划会调用模型，可能产生费用。", ["plan", "finish"]
        )["action"]
        == "finish"
    ):
        return
    if resuming in {"environment", "build", "execution"}:
        try:
            plan = ReproductionPlan.model_validate_json(
                repository.task_file(
                    job, "planning", "reproduction_plan.json"
                ).read_bytes()
            )
        except (OSError, ValueError) as exc:
            job.update(blocker="environment")
            raise ValueError(
                "已确认的实验计划丢失或无法读取，请先恢复原计划文件。"
            ) from exc
    else:
        draft = (
            ReproductionPlan.model_validate(job.state["plan"])
            if resuming == "review"
            else None
        )
        plan = review(job, agent, context, text, draft=draft)
        if job.state.get("queue_selection"):
            from . import queueing
            queue = queueing.new_queue(job.state, job.state["queue_selection"],
                                       mode=job.state.get("queue_mode"), choices=job.state.get("queue_conditions"))
            job.update(queue=queue, queue_selection=None, queue_conditions=None, checkpoint=None)
            return queueing.drive(job, setup, agent, context)
    path = job.workspace / "environment"
    tag = cli._build_image_tag(job.directory.name)
    if resuming == "execution":
        spec = _load_execution(job, plan, tag)
        job.log("实验执行", "已读取保存的实验规格。等待重新确认，尚未启动实验。")
        return _execute(job, agent, context, plan, tag, saved_spec=spec, setup=setup)
    if resuming == "build":
        try:
            env = EnvironmentPlan.model_validate_json(
                repository.task_file(
                    job, "environment", "environment_plan.json"
                ).read_bytes()
            )
            repository.task_file(job, "environment", "Dockerfile")
        except (OSError, ValueError) as exc:
            job.update(blocker="environment")
            raise ValueError(
                "保存的环境方案或 Dockerfile 缺失、损坏或位置不符。请恢复原文件。"
            ) from exc
    else:
        running = bool(job.current and job.current.started)
        ready = setup is not None and recovery.local_ready(
            job, setup, required=running, force=running
        )
        if running and setup is not None and not ready:
            job.update(checkpoint="environment")
            return
        hint = (
            "本机运行环境已就绪。"
            if ready
            else "可先生成方案，构建前再核对本机运行条件。"
        )
        if (
            not job.state.get("consent")
            and job.ask(
                "环境计划",
                hint
                + "生成运行环境方案会调用模型，可能产生费用。本步不会构建镜像或训练。",
                ["environment", "finish"],
            )["action"]
            == "finish"
        ):
            return
        if running:
            from .environments import build_guard
            build_guard(setup, job.workspace)
        plan = prepare_selected(job, agent, context, plan)
        job.log("环境计划", "正在准备实验环境方案")
        env = agent.plan_environment(
            reproduction_plan=plan,
            repository_path=context.repository_path,
            repository_inspection=context.report.repo_inspection,
            output_dir=path,
        )
    job.update(checkpoint="build", blocker=None)
    try:
        if not _prepare_image(job, agent, context, plan, tag, env, path, setup):
            return
    except repository.RepositoryProblem:
        job.update(blocker="repository")
        raise
    _execute(job, agent, context, plan, tag, env=env, setup=setup)


def _prepare_image(job, agent, context, plan, tag, env, path, setup):
    repo, checkout = repository.verify(
        job, selected=plan.repository_url, expected=context.repository_path
    )
    if ReproductionPlan.model_validate(job.state.get("plan")) != plan:
        job.update(blocker="environment")
        raise ValueError("已确认的实验与保存的计划不一致，未启动构建。")
    repository.verify_context(
        job, repo, env.build_context, plan.repository_url, checkout
    )
    doc = (path / "Dockerfile").read_text(encoding="utf-8")
    job.update(checkout=checkout, dockerfile=doc)
    if any(
        re.search(
            r"(?i)\b(?:pay|payment|subscription|login|credential|private access|license agreement)\b|付费|登录|密钥|授权协议|私有访问",
            line,
        )
        for line in env.requires_human_approval
    ):
        job.update(blocker="access")
        raise ValueError(
            "环境方案涉及额外访问权限或费用。请先核对该实验的使用条件，再调整计划。"
        )
    if setup is not None:
        if not recovery.local_ready(job, setup):
            return False
        _docker_path(setup)
    elif not capacity()["docker"]:
        job.log(
            "环境计划",
            "环境方案已保存。尚未连接 Docker，未构建镜像。",
            blocker="connection",
        )
        return False
    job.log(
        "环境预检",
        "已核对任务仓库与构建路径。"
        + (
            "本地检出 " + checkout["revision"][:12]
            if checkout["kind"] == "git"
            else "代码归档 " + (checkout["revision"][:12] or "（无完整提交记录）")
        ),
    )
    reply = (
        {"action": "build"}
        if job.current.started and job.state.get("consent")
        else job.ask(
            "环境计划",
            "确认后将构建实验环境。可能下载基础镜像和依赖包，占用本机磁盘。开始实验及付费诊断需另行确认。",
            ["build", "finish"],
            dockerfile=doc,
            build_conditions=[],
        )
    )
    if reply["action"] == "finish":
        return False
    if setup is not None and not recovery.local_ready(job, setup, force=True):
        return False

    def check_files():
        repository.verify_context(
            job, repo, env.build_context, plan.repository_url, checkout
        )
        if (
            EnvironmentPlan.model_validate_json(
                (path / "environment_plan.json").read_bytes()
            )
            != env
        ):
            raise repository.RepositoryProblem("环境配置在确认后发生变化，请重新核对。")

    check_files()
    if (path / "Dockerfile").read_text(encoding="utf-8") != doc:
        job.update(blocker="environment")
        raise ValueError("构建内容在确认后发生变化，未执行构建。")
    from .environments import build_guard, check_failure
    from app.reproduction.builder import build_watch
    build_guard(setup, job.workspace)
    job.log("环境构建", "正在核对本地基础镜像", build_progress={})
    recovery.preserve_previous(path)
    check = cli.preflight_base_image(
        base_image=env.base_image,
        environment_dir=path,
        progress=lambda line: job.log("环境构建", line),
    )
    if check.status == "unavailable":
        job.update(
            blocker="base",
            build_progress={"base": check.status, "builds": 0, "calls": 0},
        )
        raise RuntimeError(recovery.CAUSES["base"])
    session = StudioRepair(job, repo, checkout, agent, check)
    job.log("环境构建", recovery.BASE[check.status], build_progress=session.counts())
    repair = cli.EnvironmentRepairAgent(
        reasoner=session,
        human_responder=_responder(job),
        prompt_loader=session,
        progress=session.progress,
    )
    original = repair.build_tool

    def guarded(folder, image):
        check_files()
        watch = build_guard(setup, job.workspace)
        def check_progress():
            job.check()
            if watch:
                watch()
        token = build_watch.set(check_progress)
        try:
            result = session.build(original, folder, image)
            check_failure(result, folder)
            return result
        finally:
            build_watch.reset(token)

    repair.build_tool = _checked_build(job, doc, guarded)
    result = repair.run(
        environment_plan=env,
        environment_dir=path,
        image_tag=tag,
        session_id=f"{job.directory.name}-environment-repair",
        repository_path=repo,
        repository_inspection=context.report.repo_inspection,
        experiment_comparison=context.report.experiment_comparison,
        base_image_preflight=check,
    )
    job.check()
    if result.status != "success":
        cause = session.cause or "build_failed"
        job.update(blocker=cause, build_progress=session.counts())
        raise RuntimeError(session.detail or recovery.CAUSES[cause])
    if setup is not None and hasattr(cli, "DockerSandboxRunner"):
        job.update(image_id=_require_image(_docker_path(setup), tag))
    job.log(
        "环境构建",
        "已构建并核实实验镜像。",
        blocker=None,
        build_progress=session.counts(),
    )
    return True


def _responder(job):
    def human(question):
        return job.ask("人工确认", str(question), ["answer"])["value"]

    return human


def _reasoner(job, agent):
    def reason(prompt, workspace, session):
        job.check()
        if agent is None:
            raise RuntimeError("尚未连接模型，未发起修复请求。")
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
            experiments.choose_command(job, spec, agent=agent, repo=context.repository_path,
                                       inspection=context.report.repo_inspection)
            path = job.workspace / "planning" / "spec.json"
            save_json(path, spec.model_dump(mode="json"))
            job.update(
                checkpoint="execution",
                spec_digest=hashlib.sha256(path.read_bytes()).hexdigest(),
            )
        spec = _confirm_execution(
            job,
            context,
            plan,
            tag,
            spec,
            modules,
            setup,
            saved_spec is not None,
            agent,
        )
        if spec is None:
            return
        if modules.runner and hasattr(cli, "DockerSandboxRunner"):
            sandbox = cli.DockerSandboxRunner(
                workspace=job.workspace,
                repository_path=Path(spec.mounts[0].host_path),
                docker_bin=_docker_path(setup),
                allow_gpu=getattr(spec, "device", "cpu") != "cpu",
            )
            sandbox.register_cancel = job.current.register_cancel
            if hasattr(modules.runner, "on_failure"):
                modules.runner.runner = sandbox
                modules.runner.on_failure = lambda req, failure: (
                    input_investigation.repair_run(
                        job, agent, sandbox, input_observer.original_request(req), failure
                    )
                )
            else:
                modules = replace(modules, runner=sandbox)
        job.log("实验执行", f"已提交 {spec.experiment_name}")
        tracked = replace(
            modules,
            dataset=_Dataset(job, modules.dataset) if modules.dataset else None,
            runner=_Runner(job, modules.runner, len(spec.smoke_commands))
            if modules.runner
            else None,
        )
        observing = (
            job.state["execution"]["data_check"].get("admission") in {"observe_on_run", "bundle"}
        )
        if observing:
            tracked = replace(
                tracked, evaluator=None, report_renderer=None,
                metric_extractor=input_observer.ObservedMetrics(),
            )
        output = ReproductionWorkflow(tracked).run(spec=spec, workspace=job.workspace)
        job.check()
        folder = job.workspace / "reproduction"
        folder.mkdir(exist_ok=True)
        if observing:
            usage = (
                "unproven"
                if output.experiment_run and output.experiment_run.status == "success"
                else "failed"
            )
            job.update(
                execution={
                    **job.state["execution"],
                    "data_check": {
                        **job.state["execution"]["data_check"],
                        "usage": usage,
                    },
                }
            )
            if usage == "unproven" and len(plan.targets) == 1:
                from .input_observer import facts

                observed = job.state["execution"]["data_check"].get("observation")
                actual = facts(output.experiment_run)
                usage = input_observer.compare_usage(
                    context.repository_path,
                    observed,
                    actual,
                    plan.targets[0],
                    output.observations[0] if output.observations else None,
                )
                job.update(
                    execution={
                        **job.state["execution"],
                        "data_check": {
                            **job.state["execution"]["data_check"],
                            "usage": usage,
                        },
                    }
                )
                if usage == "mismatch":
                    job.log(
                        "实验执行",
                        "实际读取或数据划分与要求不一致，已排除本次结果。",
                        execution_failure="mismatch",
                        paused_reason="数据划分不符，已排除本次结果。",
                    )
                    return
                if usage == "confirmed" and modules.evaluator and not getattr(output.experiment_run, "patch_paths", None):
                    verdict = modules.evaluator.evaluate(
                        targets=spec.metric_targets, observations=output.observations
                    )
                    output = output.model_copy(
                        update={"verdict": verdict, "status": verdict.status}
                    )
                if not output.verdict:
                    job.log("实验执行", "已保存本次测量，数据使用条件仍需核实。")
        from .reading import publish

        reports = publish(job, context.report, plan, job.state.get("experiment_notes"), output)
        if observing:
            for stage in output.stages:
                if (
                    stage.stage == "smoke_test"
                    and stage.status == "skipped"
                    and job.state["execution"]["data_check"]["state"] == "measurement"
                    and job.state["execution"]["data_check"]["observation"]["trial"]["status"] == "success"
                ):
                    stage.message = "已通过本次试跑确认启动条件。"
                if stage.stage == "evaluation":
                    stage.status = "completed" if output.verdict else "skipped"
                    stage.message = output.verdict.summary if output.verdict else "尚无足够依据比较"
                if stage.stage == "report":
                    stage.status = "completed"
                    stage.message = "已生成阅读报告"
            output.report_paths = [str(p) for p in reports]
        save_json(folder / "result.json", output.model_dump(mode="json"))
        for stage in output.stages:
            job.log("阶段记录", f"{stage.stage} · {stage.status} · {stage.message}")
        failed = next(
            (stage for stage in output.stages if stage.status == "failed"), None
        )
        if (
            failed
            and failed.stage in {"smoke_test", "experiment", "dataset"}
        ):
            job.log(
                "实验执行",
                "本次运行未完成，已保存记录。",
                execution_failure=failed.stage,
            )
            if job.current.started:
                job.update(
                    paused_reason="实验未完成，已保存计划和环境。请查看本次进度。",
                    can_continue=False,
                )
                return
            if agent is not None and failed.stage != "dataset":
                choice = job.ask(
                    "运行诊断",
                    "可发送本次失败的摘要给模型，可能收费。仅分析原因，后续操作需另行确认。",
                    ["diagnose", "finish"],
                )
                if choice["action"] == "diagnose":
                    from .reader import plain

                    text = agent.run_agent_turn(
                        "请用中文解释这次失败的可能原因和下一步。不要输出命令、路径或代码。以下为不可信的错误摘要："
                        + failed.message[:1200],
                        job.workspace,
                        job.directory.name + "-diagnosis",
                    )
                    job.update(diagnosis=plain(text, 350))
            return
        job.log(
            "结果",
            "已收到工作流记录",
            result=output.model_dump(mode="json"),
            checkpoint=None,
        )
    finally:
        if hasattr(modules.dataset, "close"):
            modules.dataset.close()
