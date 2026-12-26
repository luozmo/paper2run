"""Single-epoch offline CPU trial for one reviewed NDP example."""

from __future__ import annotations

import tempfile
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

from app.models import PaperReport
from app.reproduction import EnvironmentPlan, ReproductionPlan
from scripts import run_paper as cli

from . import ndp, ndp_wheels
from .evaluation.materials import sha256
from .jobs import save_json

ARCHIVE_HASH = "5a1a07bfa7fe0052ba8891e5384252a3b13ba7f505d3d38aeb92f574cef1890f"
BASE = "python:3.8.20-slim-bookworm@sha256:314bc2fb0714b7807bf5699c98f0c73817e579799f2d91567ab7e9510f5601a5"
COMMAND = (
    "python",
    "-m",
    "main.1d_regression",
    "--model",
    "ndp",
    "--exp_name",
    "ndp_sine_smoke",
    "--data",
    "sine",
    "--epochs",
    "1",
)
TITLE = "一维正弦回归 · 单轮试跑"


def eligible(state):
    return (
        state.get("sample") == "ndp"
        and state.get("source") == "pdf"
        and state.get("commit") == ndp.CASE.commit
        and state.get("repository") == ndp.CASE.repo_url
    )


def verify_inputs(job, root, repo):
    case = ndp.CASE
    archive = case.archive(root)
    if (
        not eligible(job.state)
        or sha256(job.directory / "paper.pdf") != case.pdf_hash
        or sha256(archive) != ARCHIVE_HASH
    ):
        raise ValueError("输入版本与示例不一致。请重新打开 NDP 示例。")
    # Only the exact reviewed source is eligible, including files imported at startup.
    prefix = f"ndp-{case.commit}/"
    with ZipFile(archive) as bundle:
        expected = {
            name.removeprefix(prefix): name
            for name in bundle.namelist()
            if not name.endswith("/")
        }
        files = set()
        for entry in repo.rglob("*"):
            if entry.resolve() != entry.absolute() or entry.is_symlink():
                raise ValueError("示例目录中含有重定向。")
            if entry.is_file():
                key = entry.relative_to(repo).as_posix()
                if key not in expected or entry.read_bytes() != bundle.read(
                    expected[key]
                ):
                    raise ValueError("示例代码发生变化，请新建任务。")
                files.add(key)
        if files != set(expected):
            raise ValueError("示例文件缺失，未执行。")


def trial_plan():
    case = ndp.CASE
    return ReproductionPlan(
        paper_title=case.title,
        paper_url=case.paper_url,
        repository_url=case.repo_url,
        repository_status="official",
        experiment_name=TITLE,
        dataset=case.dataset,
        dataset_plan={"mode": "repository"},
        metric={
            "name": "MSE",
            "paper_value": case.target,
            "paper_value_text": "0.0209 ± 0.0012",
            "evidence": [{"locator": case.locator, "page": 7}],
        },
        selection_reason="作者代码生成 490 条训练曲线和 10 条测试曲线。CPU 训练一轮，共 98 个批次。",
        tolerance_relative=0.1,
        tolerance_reason="试跑不进行容差判定。",
        success_definition="训练正常结束，取得本轮唯一、有效的测试均方误差。",
        steps=[
            {"id": "build", "goal": "检查 CPU 依赖与运行环境"},
            {"id": "fit", "goal": "用作者代码训练一轮，读取测试误差"},
        ],
        risks=[
            "论文使用 5 次独立训练，每次 30 轮。仓库默认测试采样与论文有差异，试跑结果仅验证执行流程。"
        ],
    )


def environment():
    return EnvironmentPlan(
        base_image=BASE,
        build_context="deps",
        workdir="/work",
        python_version="3.8.20",
        smoke_commands=[
            'python -c "import torch, torchvision, torchdiffeq, hickle, pandas, scipy; print(torch.__version__)"'
        ],
    )


def dockerfile():
    return ndp_wheels.dockerfile().replace(
        "FROM python:3.8.20-slim-bookworm", f"FROM {BASE}", 1
    )


def _no_model(*args, **kwargs):
    raise RuntimeError("本地试跑未启用模型服务。")


def build(job, setup, root, tag, env):
    path = job.workspace / "environment"
    path.mkdir(exist_ok=True)
    recipe = dockerfile()
    (path / "Dockerfile").write_text(recipe, encoding="utf8", newline="\n")
    save_json(path / "environment_plan.json", env.model_dump(mode="json"))
    job.update(checkpoint="build", dockerfile=recipe)
    cache = root.parent / "ndp-cpu-wheels"
    info = ndp_wheels.inspect_cache(cache)
    system = setup.view(refresh=True)["system"]
    local_check = getattr(getattr(setup, "engine", None), "check_local", None)
    if not system["ready"] and not (
        system.get("action") == "check_docker"
        and local_check
        and local_check(lambda message: job.log("环境预检", message))
    ):
        job.log("等待准备", "已保存单轮试跑计划，请先检查 Docker 连接。")
        return False
    answer = job.ask(
        "环境计划",
        f"本机已核实 {info['count']}/{info['total']} 个依赖包。将获取缺失的依赖和 Linux 基础镜像，并构建 CPU 环境。不会调用模型。",
        ["build", "finish"],
        dockerfile=recipe,
    )
    if answer["action"] != "build":
        return False
    engine = setup.engine.docker_bin()
    if not engine:
        raise ValueError("未找到本机引擎，请到设置重新检查。")
    job.log("环境预检", "核对 Python 基础镜像")
    check = cli.preflight_base_image(
        base_image=BASE,
        environment_dir=path,
        docker_bin=engine,
        progress=lambda text: job.log("环境预检", text),
    )
    if check.status == "unavailable":
        raise ValueError("基础镜像尚不可用。" + check.detail)
    job.log("环境构建", "正在校验依赖并准备构建目录")
    with tempfile.TemporaryDirectory(prefix="wheels-", dir=path) as scratch:
        env = env.model_copy(update={"build_context": Path(scratch).name})
        ndp_wheels.prepare(cache, Path(scratch), lambda text: job.log("环境构建", text))
        save_json(path / "environment_plan.json", env.model_dump(mode="json"))
        if (path / "Dockerfile").read_text(encoding="utf8") != recipe:
            raise ValueError("构建文件有变动，请重新核对。")
        job.log("环境构建", "使用固定依赖构建试跑镜像")
        build_tool = cli.EnvironmentRepairAgent(reasoner=_no_model).build_tool
        outcome = build_tool(path, tag, docker_bin=engine)
    save_json(path / "build_result.json", outcome.model_dump(mode="json"))
    if outcome.status != "success":
        raise RuntimeError(
            "构建未完成。" + (outcome.error_summary or "请查看构建日志。")
        )
    from .team import _require_image

    _require_image(engine, tag)
    job.log("环境构建", "镜像已构建并核实。")
    return True


def resume(job, root, setup):
    from . import team

    state = job.snapshot()
    if not eligible(state) or state["checkpoint"] not in {
        "analysis",
        "review",
        "build",
        "execution",
    }:
        raise ValueError("只有指定的 NDP 示例可用本地试跑。")
    repo = job.directory / "repositories" / state["folder"]
    if repo.resolve().parent != (job.directory / "repositories").resolve():
        raise ValueError("请重新获取仓库。")
    verify_inputs(job, root, repo)
    job.update(trial=True)
    plan = trial_plan()
    tag = cli._build_image_tag(job.directory.name)
    env = environment()
    planning = job.workspace / "planning"
    planning.mkdir(exist_ok=True)
    if state["checkpoint"] in {"analysis", "review"}:
        job.ask(
            "复现计划",
            "核对 NDP 单轮试跑设置",
            ["approve"],
            options=["default"],
            checkpoint="review",
            plan=plan.model_dump(mode="json"),
        )
        save_json(planning / "reproduction_plan.json", plan.model_dump(mode="json"))
        job.log("复现计划", "已确认 NDP 单轮试跑。")
    if not hasattr(cli, "DockerSandboxRunner"):
        job.log("环境准备", "此版本没有实验执行器，请使用整合版。", checkpoint="build")
        return
    if state["checkpoint"] != "execution" and not build(job, setup, root, tag, env):
        return
    report = PaperReport.model_validate_json(
        (job.workspace / "result.json").read_bytes()
    )
    context = SimpleNamespace(repository_path=repo, report=report)
    saved = (
        team._load_execution(job, plan, tag)
        if state["checkpoint"] == "execution"
        else None
    )
    if saved and (saved.experiment_command != list(COMMAND) or not saved.writable_copy):
        raise ValueError("上次保存的实验命令不一致。")
    job.log("实验执行", "核对临时副本与单轮命令。")
    team._execute(
        job,
        None,
        context,
        plan,
        tag,
        env=env,
        saved_spec=saved,
        setup=setup,
        trial_check=lambda: verify_inputs(job, root, repo),
    )
