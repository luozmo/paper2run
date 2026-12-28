"""Present experiment choices from existing plan evidence; never run candidate commands."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from app.reproduction import ReproductionPlan

from .jobs import Job

_TASKS = (
    (r"消融|ablation|w/o\b|移除组件", "组件消融", "比较移除或替换组件后，指标怎样变化"),
    (
        r"鲁棒性|robustness|扰动|噪声敏感",
        "鲁棒性",
        "比较输入条件改变后，模型表现是否稳定",
    ),
    (
        r"泛化|迁移|generalization|domain shift|zero.shot",
        "泛化与迁移",
        "检查模型在新条件或新数据上的表现",
    ),
    (
        r"时延|显存|吞吐|效率|latency|throughput|inference speed",
        "效率与资源",
        "测量完成任务需要的时间或资源",
    ),
    (r"检索|retriev|ranking|排序", "检索与排序", "给定查询，衡量相关结果能否排到前面"),
    (r"分割|segmentat", "分割", "将输入分成区域，与标注的区域比较"),
    (r"分类|classif|辨识", "分类", "根据输入预测类别，与真实标签比较"),
    (
        r"回归|regression|预测|forecast",
        "回归与预测",
        "根据已有观测预测数值，与真实值比较",
    ),
    (r"生成|generation|synthesis", "生成", "根据给定条件生成内容，比较生成质量"),
    (r"问答|question answering", "问答", "根据问题和给定材料预测答案"),
    (r"翻译|translation", "翻译", "将原文译成目标语言，与参考译文比较"),
    (
        r"重建|reconstruction|插值|interpolation",
        "重建与插值",
        "用可见部分还原缺失的信号，再与原始信号比较",
    ),
)

_METRICS = (
    (r"\b(?:rmse|mse|mae)\b|均方误差|绝对误差", "预测误差越小越好"),
    (
        r"\b(?:accuracy|acc|f1|bleu|auc|map|iou|recall|precision|psnr)\b|准确率|精确率|召回率",
        "得分越高越好",
    ),
    (r"perplexity|困惑度|negative log|损失|latency", "数值越低越好"),
)


def dataset_for(plan, item):
    return item.dataset_plan or (
        plan.dataset_plan if item.dataset == plan.dataset else None
    )


def declared(mode):
    if not mode:
        return []
    return list(mode.expected_files) or ([mode.filename] if mode.filename else [])


def _safe_relative(raw):
    if not raw or not isinstance(raw, str):
        return False
    parts = raw.replace("\\", "/").split("/")
    return all(
        p
        and not p.startswith(".")
        and ":" not in p
        and "\x00" not in p
        and not re.search(r"(?i)credential|\.pem$|\.key$|^secrets?$", p)
        for p in parts
    )


def scan_data(repo: Path | None, mode):
    names = declared(mode)
    if not repo:
        return {"state": "unknown", "label": "尚未检查本地仓库", "files": []}
    if not names:
        label = {
            "repository": "确认实验后检查仓库数据",
            "download": "确认实验后核对公开来源",
            "local": "确认实验后核对数据来源",
        }
        return {
            "state": "unknown",
            "label": label.get(getattr(mode, "mode", ""), "计划未指定数据文件"),
            "files": [],
        }
    found = []
    missing = []
    uncertain = False
    for name in names:
        if not _safe_relative(name):
            uncertain = True
            continue
        rel = Path(name.replace("\\", "/"))
        locations = []
        for prefix in ("", "data", "dataset", "datasets"):
            file = repo / prefix / rel
            try:
                if file.resolve() != file.absolute():
                    uncertain = True
                    continue
                if file.is_file():
                    locations.append(file.relative_to(repo).as_posix())
            except (OSError, RuntimeError):
                uncertain = True
        if len(locations) == 1:
            found.append(locations[0])
        elif not locations:
            missing.append(name)
        else:
            uncertain = True
    if uncertain:
        state, label = "unknown", "文件位置不唯一或无法核实"
    elif not missing:
        state, label = "found", f"仓库中已找到 {len(found)} 个文件，内容待验证"
    else:
        state, label = "missing", f"约定位置未找到 {len(missing)} 个文件"
    return {"state": state, "label": label, "files": found, "missing": missing}


def overview(plan: ReproductionPlan, repo: Path | None = None) -> dict:
    result = {}
    scans = {}
    for option in plan.experiment_candidates or [plan]:
        name = option.experiment_name
        metric_names = " ".join(m.name for m in option.targets)
        purpose = name + " " + metric_names
        group, question = next(
            (
                (group, question)
                for pattern, group, question in _TASKS
                if re.search(pattern, purpose, re.IGNORECASE)
            ),
            ("其他实验", "核对论文在该实验设置下报告的指标"),
        )
        metric = next(
            (
                text
                for pattern, text in _METRICS
                if re.search(pattern, metric_names, re.IGNORECASE)
            ),
            "",
        )
        mode = dataset_for(plan, option)
        key = mode.model_dump_json() if mode else ""
        if key not in scans:
            scans[key] = scan_data(repo, mode)
        result[getattr(option, "candidate_id", "default")] = {
            "group": group,
            "question": "",
            "metric_help": metric,
            "data": scans[key],
        }
    return result


def choose_command(job: Job, spec, *, agent=None, repo=None, inspection=None):
    """Ranking supplies hints. The agent can inspect the original repository."""
    candidates = getattr(spec, "command_candidates", []) or []
    if spec.experiment_command:
        return
    if (agent and repo and inspection and job.current and job.current.started
            and job.state.get("consent")
            and job.state["consent"] == getattr(getattr(agent, "_runner", None), "revision", None)):
        from .launch import resolve
        resolve(job, spec, agent, repo, inspection)
        return
    if not candidates:
        return
    directories = spec.candidate_subdirs or ["."] * len(candidates)
    pipelines = spec.candidate_pipelines or [None] * len(candidates)
    if len(directories) != len(candidates) or len(pipelines) != len(candidates):
        raise ValueError("候选命令与工作目录记录不一致，未启动实验。")
    options = [str(i) for i in range(len(candidates))]
    answer = job.ask(
        "实验入口",
        "存在多个同样匹配的入口。请选择与实验一致的命令，下一步还需确认执行。",
        ["entry", "skip_entry"],
        options=options,
        launches=[
            {
                "index": key,
                "args": args,
                "folder": folder,
                "chain": pipeline.source if pipeline else None,
            }
            for key, args, folder, pipeline in zip(
                options, candidates, directories, pipelines
            )
        ],
    )
    if answer["action"] == "entry":
        index = int(answer["value"])
        spec.experiment_command = candidates[index]
        spec.experiment_subdir = directories[index]
        spec.pipeline = pipelines[index]
        spec.warnings = ["已从匹配当前实验的入口中选择命令。"]
    else:
        spec.warnings = ["未选定实验入口，训练不会启动。"]


def reuse_data(repo, workspace, plan, request):
    """Copy only uniquely matched, declared data after authorization; never overwrite."""
    if not request or request.source_url or not plan.dataset_plan:
        return 0
    source = scan_data(repo, plan.dataset_plan)
    if source["state"] != "found":
        return 0
    root = workspace / "dataset"
    target = workspace / request.target_relative_path
    dests = (
        [target / name for name in request.expected_files]
        if request.expected_files
        else [target]
    )
    if len(dests) != len(source["files"]):
        return 0
    pairs = []
    total = 0
    for rel, dest in zip(source["files"], dests):
        path = repo / rel
        if dest.exists():
            continue
        if (
            not dest.is_relative_to(root)
            or dest.resolve() != dest.absolute()
            or path.resolve() != path.absolute()
            or not path.is_file()
        ):
            return 0
        total += path.stat().st_size
        if total > 64 * 1024 * 1024:
            return 0
        if (
            request.expected_sha256
            and hashlib.sha256(path.read_bytes()).hexdigest()
            != request.expected_sha256.lower()
        ):
            return 0
        pairs.append((path, dest))
    for path, dest in pairs:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as out:
            out.write(path.read_bytes())
    return len(pairs)
