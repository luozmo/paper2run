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
from .materials import sha256
from ..jobs import save_json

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
