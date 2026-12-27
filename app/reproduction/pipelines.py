"""Parse a bounded subset of documented launch scripts. Never invoke a shell."""
from __future__ import annotations

import re
import shlex
from pathlib import Path

from app.reproduction.commands import (
    _config_path, _locations, _norm, _options, _task, checked_directory, entry_index,
)
from app.reproduction.models import PipelineSteps, ReproductionPlan

_SCRIPT = re.compile(r"(?:(?:bash|sh)\s+((?:\./)?[\w./-]+\.sh)|(\./[\w./-]+\.sh))")
_LITERAL = re.compile(r"([A-Za-z_]\w*)=([\w./-]+)")
_REFERENCE = re.compile(r"\$(?:\{([a-zA-Z_]\w*)\}|([a-zA-Z_]\w*))")


def _lines(script: str) -> list[str]:
    values = {}
    lines = []
    for raw in re.sub(r"\\\r?\n[ \t]*", " ", script).splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line in {"set -e", "set -eu", "set -euo pipefail"}:
            continue
        if len(line) > 2048 or "#" in line or re.search(r"[|;<>\x60\\*?\[\]~()]", line):
            raise ValueError("不支持重定向、管道、通配符或动态脚本")
        assign = _LITERAL.fullmatch(line)
        if assign:
            key, value = assign.groups()
            if re.search(r"secret|token|key|password|^(PATH|HOME|CUDA.*|PYTHON.*)$", key, re.I):
                raise ValueError("不支持环境设置或敏感变量")
            values[key] = value
            continue
        if "$" in line and "'" in line:
            raise ValueError("变量引号有歧义")
        line = _REFERENCE.sub(lambda m: values.get(m[1] or m[2], "$"), line)
        if "$" in line or len(line) > 2048:
            raise ValueError("无法解析脚本变量或命令过长")
        if "&&" in line and ("'" in line or '"' in line):
            raise ValueError("拒绝带引号的复合命令")
        lines.extend(v.strip() for v in line.split("&&"))
    if not 1 <= len(lines) <= 10:
        raise ValueError("脚本为空或步骤过多")
    return lines


def parse_pipeline(
    command: str, root: Path, plan: ReproductionPlan,
) -> tuple[str, tuple[str, tuple[str, ...]], PipelineSteps] | None:
    """Return a training launch and side steps, or None for ordinary commands."""
    root = root.resolve()
    directory = "."
    cd = re.fullmatch(r"cd\s+([\w./-]+)\s*&&\s*(.+)", command)
    text = command
    if cd:
        directory, text = cd.groups()
    match = _SCRIPT.fullmatch(text)
    if not match and text.startswith(("bash ", "sh ", "./")):
        raise ValueError("只接受无附加参数的仓库内 .sh 文件")
    if not match and not ("&&" in text and text.startswith("python")):
        return None
    cwd = checked_directory(root, directory)
    if match:
        filename = match[1] or match[2]
        if filename.startswith(("/", "-")) or ".." in Path(filename).parts:
            raise ValueError("无效的脚本路径")
        path = checked_directory(root, (Path(directory) / filename).parent.as_posix()) / Path(filename).name
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 65536:
            raise ValueError("脚本不可用或超过 64 KiB")
        text = path.read_text(encoding="utf-8-sig")
    lines = _lines(text)
    if lines[0].startswith("cd "):
        folder = lines.pop(0)[3:].strip()
        if not re.fullmatch(r"[\w./-]+", folder) or folder.startswith("/"):
            raise ValueError("无效的工作目录")
        cwd = checked_directory(root, (Path(directory) / folder).as_posix())
    directory = cwd.relative_to(root).as_posix()
    stages = []
    selected = next((c for c in plan.experiment_candidates
                     if c.candidate_id == plan.selected_experiment_id), None)
    dataset = (selected.dataset if selected else None) or plan.dataset
    for line in lines:
        launch = next(iter(_locations("cd " + directory + " && " + line, root, (), allow_prepare=True)), None)
        if not launch or launch[0] != directory:
            raise ValueError("只接受已有入口的 Python 命令")
        args = launch[1]
        options = _options(args)
        if options is None or any(
            k in {"config", "cfg", "configfile"} and not _config_path(root, directory, v)
            or dataset and k in {"dataset", "datasetname"} and _norm(dataset) != _norm(v)
            for k, v in options.items()
        ):
            raise ValueError("步骤参数冲突或配置文件缺失")
        i = entry_index(args)
        stem = args[i + 1].split(".")[-1] if args[i] == "-m" else Path(args[i]).stem
        prepare = re.search(r"(^|[_-])(prepare|preprocess)([_-]|$)", stem, re.I)
        kinds = {_task(options.get(key, "")) for key in ("mode", "task", "stage")}
        kinds.discard(None)
        if options.get("istraining") in {"0", "false"} or any(
            arg in {"--eval", "--eval-only", "--test-only", "--eval_only"} for arg in args
        ):
            kinds.add("eval")
        if len(kinds) > 1 or (prepare and kinds):
            raise ValueError("步骤中的任务参数不一致")
        kind = next(iter(kinds), None) or _task(stem)
        phase = 0 if prepare else 2 if kind in {"infer", "eval"} else 1
        stages.append((phase, args))
    phases = [phase for phase, _ in stages]
    if len(stages) == 1:
        primary = 0
    elif phases.count(1) == 1 and phases == sorted(phases):
        primary = phases.index(1)
    else:
        raise ValueError("需要明确的预处理、单次训练和评估顺序")
    if primary > 4 or len(stages) - primary > 5:
        raise ValueError("前后置步骤各最多四条")
    main = stages[primary][1]
    if any(args[0] != main[0] for _, args in stages):
        raise ValueError("脚本混用了多个 Python 解释器")
    steps = PipelineSteps(
        source=command, before=[a for _, a in stages[:primary]],
        after=[a for _, a in stages[primary + 1:]],
    )
    return "cd " + directory + " && " + shlex.join(main), (directory, tuple(main)), steps
