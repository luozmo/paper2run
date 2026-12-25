"""Evidence for the pinned Neural ODE Processes sample only, not a general evaluator."""

from __future__ import annotations

import ast
import math
import re
import struct
from pathlib import Path

from .evaluation.cases import CASES

CASE = next(item for item in CASES if item.id == "ndp")


def epochs(job, command):
    """Require the NDP sine task from the inspected official example."""
    if (
        not command
        or job.state.get("commit") != CASE.commit
        or job.state.get("repository", "").casefold() != CASE.repo_url.casefold()
    ):
        return None
    if list(command[1:3]) != ["-m", "main.1d_regression"]:
        return None
    args = list(command[3:])
    options = {}
    for i, arg in enumerate(args):
        field, sep, value = arg.partition("=")
        if field in {"--data", "--model", "--epochs"}:
            if field in options or (not sep and i + 1 >= len(args)):
                return None
            options[field] = value if sep else args[i + 1]
    if options.get("--model") != "ndp" or options.get("--data", "sine") != "sine":
        return None
    value = options.get("--epochs", "30")
    return int(value) if re.fullmatch("[1-9][0-9]{0,3}", value) else None


def values(file: Path, count: int):
    """Accept only the author's one-dimensional numeric test history. Never unpickle."""
    if file.stat().st_size > 100_000:
        raise ValueError("文件大小超出核对范围")
    with file.open("rb") as source:
        kind = source.read(8)
        if kind not in (b"\x93NUMPY\x01\x00", b"\x93NUMPY\x02\x00"):
            raise ValueError("无法识别结果格式")
        size = int.from_bytes(source.read(2 if kind[6] == 1 else 4), "little")
        if not 1 <= size <= 1024:
            raise ValueError("结果头信息异常")
        header = ast.literal_eval(source.read(size).decode("ascii").strip())
        if not isinstance(header, dict) or header.get("shape") != (count,):
            raise ValueError("实际记录数和实验轮数不一致")
        dtype = {"<f4": "f", "<f8": "d"}.get(header.get("descr"))
        if dtype is None:
            raise ValueError("只读取浮点形式的测试误差")
        items = struct.unpack(f"<{count}{dtype}", source.read(100_001))
        if not all(math.isfinite(v) and v >= 0 for v in items):
            raise ValueError("测试误差中有无效值")
        return items


def evidence(job, command, run):
    count = epochs(job, command)
    if not count:
        return None
    result = {"epochs": count, "note": "单次运行无法核对表 1 的五次实验统计值。"}
    if not run or run.status != "success" or run.exit_code != 0:
        return {**result, "issue": "没有成功的本次运行记录。"}
    try:
        base = Path(getattr(run, "output_dir", "") or ".")
        if not base.is_absolute() or not base.resolve().is_relative_to(
            job.workspace.resolve()
        ):
            raise ValueError
        files = [
            f
            for f in base.glob("*test_mse_history.npy")
            if re.fullmatch(r"(?:copy-\d{3}-)?test_mse_history\.npy", f.name)
        ]
        if len(files) != 1 or files[0].resolve() != files[0].absolute():
            raise ValueError
        history = values(files[0], count)
        return {
            **result,
            "mse": history[-1],
            "file": files[0].name,
            "target": CASE.target,
        }
    except (OSError, ValueError, SyntaxError, TypeError, struct.error, RecursionError):
        return {
            **result,
            "issue": "未找到唯一有效的本次测试误差，请核对文件、格式和训练轮数。",
        }
