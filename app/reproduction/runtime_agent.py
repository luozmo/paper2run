"""Bounded runtime diagnosis. The model can only select host-defined actions."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from app.interfaces import SandboxRunner
from app.prompt_loader import PromptLoader
from app.reproduction.commands import replace_option
from app.reproduction.models import RunRequest, RunResult, SmokeCheck, SourceEdit
from app.reproduction.source_repair import propose_edit


_MISSING_ATTRIBUTE = re.compile(
    r"""AttributeError:\s*module ['"]([a-zA-Z_][\w.]{0,99})['"] has no attribute ['"](\w{1,100})['"]""",
    re.I,
)
_PIP_CONFLICT = re.compile(
    r"(?mi)^([\w.-]{1,80}) ([\w.+-]{1,60}) has requirement "
    r"([\w.><=!,~+-]{1,150}), but you have ([\w.-]{1,80}) ([\w.+-]{1,60})"
)
_IMPORT_NAME = re.compile(r"""cannot import name ['"](\w{1,100})['"] from ['"]([\w.]{1,100})['"]""")
_PIP_MISSING = re.compile(
    r"(?mi)^([\w.-]{1,80}) ([\w.+-]{1,60}) requires ([\w.-]{1,80}), which is not installed"
)
_HINTS = {
    "source_syntax": "请核对报错文件、行号和解释器版本，执行器不会自动改写仓库源码",
    "dependency_api": "模块接口可能与依赖版本不兼容，请核对调用方和被调用方的版本",
    "dependency_conflict": "依赖版本或二进制接口不兼容，请检查镜像内的包版本",
    "gpu_unavailable": "请检查容器设备、框架版本和代码中的 CUDA 调用",
}


def dependency_failure_hint(error: str) -> str:
    """Pass bounded identifiers to the build agent instead of the raw log."""
    unmet = _PIP_MISSING.search(error)
    if unmet:
        return f"{unmet[1]} {unmet[2]} 缺少依赖 {unmet[3]}，修复镜像后执行 pip check。"
    conflict = _PIP_CONFLICT.search(error)
    if conflict:
        return (f"{conflict[1]} {conflict[2]} 需要 {conflict[3]}，"
                f"当前 {conflict[4]} {conflict[5].rstrip('.')}。调整版本并执行 pip check。")
    imported = _IMPORT_NAME.search(error)
    if imported:
        return f"无法从 {imported[2]} 导入 {imported[1]}，核对该模块版本和接口。"
    if re.search(r"numpy\.(?:dtype|ndarray) size changed|numpy\.core\.multiarray failed to import", error, re.I):
        return "NumPy 二进制接口不兼容，检查 NumPy 与已安装扩展的编译版本。"
    mismatch = _MISSING_ATTRIBUTE.search(error)
    if mismatch:
        callers = re.findall(r"/site-packages/([a-zA-Z_]\w{0,79})/", error)
        return (f"模块 {mismatch[1]} 缺少属性 {mismatch[2]}，请检查依赖之间的版本兼容性。"
                + (f"调用模块 {callers[-1]}。" if callers else ""))
    missing = re.search(r"""No module named ['"]([\w.]{1,100})['"]""", error)
    return f"运行时导入失败，缺失模块 {missing[1]}。" if missing else "运行时依赖导入失败。"


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str
    reason: str = Field(min_length=1, max_length=400)


def _choices(request: RunRequest, result: RunResult) -> tuple[str, dict[str, list[str]]]:
    """Never use a log fragment as a command or as a host path."""
    message = (result.error_summary or "").lower()
    args = request.command
    options = {}
    category = "unknown"
    if result.exit_code == 137 or "out of memory" in message or "memoryerror" in message:
        category = "out_of_memory"
        match = re.search(r" --batch[-_]size[ =](\d{1,9})(?: |$)", " ".join(args))
        if match and int(match[1]) > 1:
            options["halve_batch"] = replace_option(
                args, {"--batch-size", "--batch_size"}, str(int(match[1]) // 2),
            )
    elif re.search(r"(?m)^(syntaxerror|indentationerror|taberror):", message):
        category = "source_syntax"
    elif (_PIP_CONFLICT.search(message) or _PIP_MISSING.search(message)
          or "numpy.dtype size changed" in message or "numpy.ndarray size changed" in message):
        category = "dependency_conflict"
        options["rebuild"] = args
    elif _MISSING_ATTRIBUTE.search(message) or "cannot import name" in message:
        category = "dependency_api"
        options["rebuild"] = args
    elif "modulenotfounderror" in message or "importerror" in message:
        category = "missing_dependency"
        options["rebuild"] = args
    elif "cuda" in message or "no nvidia driver" in message:
        category = "gpu_unavailable"
        options["cpu"] = replace_option(args, {"--device"}, "cpu")
    elif "filenotfounderror" in message or "no such file or directory" in message:
        category = "missing_path"
        dataset = request.environment.get("PAPER2RUN_DATASET")
        if dataset and any(m.container_path == dataset and m.read_only for m in request.mounts):
            changed = replace_option(
                args, {"--input", "--data-file", "--data_file", "--input-file"}, dataset,
            )
            if changed and changed != args:
                missing = next(a for a, b in zip(args, changed) if a != b).split("=", 1)[-1]
                if repr(missing.lower()) in message:
                    options["use_dataset"] = changed
    elif any(s in message for s in ("permissionerror", "permission denied", "read-only file system")):
        category = "read_only_path"
        options["use_outputs"] = replace_option(
            args, {"--save-dir", "--save_dir", "--log-dir", "--log_dir"}, "/outputs",
        )
        if not request.writable_copy:
            options["temporary_copy"] = args
    elif "unrecognized arguments" in message:
        usage, _, rejected = message.partition("unrecognized arguments")
        category = "invalid_arguments"
        names = [a.partition("=")[0] for a in args]
        for flag in ("--batch-size", "--batch_size", "--data-path", "--data_path"):
            alternate = "--" + flag[2:].translate(str.maketrans("-_", "_-"))
            if (names.count(flag) == 1 and alternate not in names
                    and re.search(rf"(?<![\w-]){flag}(?![\w-])", rejected)
                    and re.search(rf"(?<![\w-]){alternate}(?![\w-])", usage)):
                changed = list(args)
                i = names.index(flag)
                changed[i] = alternate + args[i][len(flag):]
                options["use_documented_flag"] = changed
                break
    elif "temporarily unavailable" in message:
        category = "transient"
        options["retry"] = args
    return category, {
        k: v for k, v in options.items()
        if v and (v != args or k in {"retry", "rebuild", "temporary_copy"})
    }


class RuntimeRepairAgent:
    """Decorate a runner with a job-wide repair budget and separate run logs."""

    def __init__(
        self, runner: SandboxRunner, *, workspace: Path,
        reasoner: Callable[[str, Path, str], str],
        confirm: Callable[[str], str | None] | None = None,
        rebuild: Callable[[str], bool] | None = None,
        max_repairs: int = 3,
        auto_repair: bool = False, auto_rebuild: bool = False,
    ) -> None:
        self.runner = runner
        self.on_failure: Callable[[RunRequest, RunResult], RunRequest | None] | None = None
        self.workspace = workspace / "reproduction" / "diagnostics"
        self.reasoner = reasoner
        self.confirm = confirm
        self.rebuild = rebuild
        self.remaining = max_repairs
        self.auto_repair = auto_repair
        self.auto_rebuild = auto_rebuild
        self.patches: list[SourceEdit] = []
        self.patch_paths: list[str] = []
        self.rebuilt: set[str] = set()

    def _recheck_image(self, request: RunRequest) -> list[RunResult]:
        """Replay successful checks without recursively invoking the agent."""
        results = []
        checks = list(request.previous_checks)
        pip_check = [request.command[0], "-m", "pip", "check"]
        if (self.auto_rebuild and request.command != pip_check
                and all(check.command != pip_check for check in checks)):
            checks.append(SmokeCheck(command=pip_check))
        for check in checks:
            rerun = request.model_copy(update={
                "command": check.command, "subdir": ".",
                "writable_copy": check.writable_copy or bool(self.patches), "previous_checks": [],
                "pipeline": None,
                "timeout_seconds": min(60, request.timeout_seconds),
            })
            try:
                verified = self.runner.run(request=rerun)
                verified.command = list(check.command)
            except Exception as exc:
                verified = RunResult(
                    command=check.command, status="failed",
                    error_summary=f"复查异常 ({type(exc).__name__})",
                )
            results.append(verified)
            if verified.status != "success":
                break
        return results

    def run(self, *, request: RunRequest) -> RunResult:
        if request.probing:
            return self.runner.run(request=request)
        if self.patches:
            request = request.model_copy(update={"writable_copy": True, "patches": list(self.patches)})
        history: list[str] = []
        rechecks: list[RunResult] = []
        attempted = set()
        while True:
            attempted.add((tuple(request.command), request.writable_copy))
            result = self.runner.run(request=request)
            result.command = list(request.command)
            result.writable_copy = request.writable_copy
            result.subdir = request.subdir
            if result.status != "failed" or result.exit_code in {None, 125, 126, 127}:
                break
            if self.remaining <= 0:
                history.append("已达到任务修复次数上限")
                break
            if self.on_failure is not None:
                # The caller owns the decision, even when no built-in suggestion matches.
                revised = self.on_failure(request, result)
                if revised is None:
                    break
                if revised == request:
                    history.append("未发现有效变化，停止重复运行")
                    break
                self.remaining -= 1
                history.append("在隔离副本内应用修正并重新检查")
                request = revised
                continue
            category, choices = _choices(request, result)
            if request.pipeline and result.failed_step != len(request.pipeline.before) + 1:
                # The command field is the training argv. Never change it to fix a side step.
                choices = {k: v for k, v in choices.items() if k in {"rebuild", "retry"}}
            if request.device != "cpu":
                choices.pop("cpu", None)
            choices = {
                action: argv for action, argv in choices.items()
                if action in {"retry", "rebuild", "temporary_copy"}
                or (tuple(argv), request.writable_copy) not in attempted
            }
            if (category in {"source_syntax", "gpu_unavailable"} and "cpu" not in choices
                    and (self.auto_repair or self.confirm) and hasattr(self.runner, "repository")):
                proposed_edit = propose_edit(self.runner.repository, request, result.error_summary or "", category)
                if proposed_edit:
                    edit, diff = proposed_edit
                    if not self.auto_repair and (self.confirm(
                            f"仅在临时副本应用以下补丁并重试？\n{diff} [y/N]") or "").lower() != "y":
                        history.append(f"故障类别 {category}，未确认临时补丁")
                        break
                    self.workspace.mkdir(parents=True, exist_ok=True)
                    path = self.workspace / ("repair-" + uuid.uuid4().hex + ".patch")
                    path.write_text(diff, encoding="utf-8")
                    self.patches.append(edit)
                    self.patch_paths.append(str(path))
                    self.remaining -= 1
                    history.append(f"{category} 临时补丁 {path}，原始日志 {result.log_path}")
                    request = request.model_copy(update={"writable_copy": True, "patches": list(self.patches)})
                    continue
            hint_key = dependency_failure_hint(result.error_summary or "")
            if hint_key in self.rebuilt and "rebuild" in choices:
                history.append("重建后同一依赖错误再次出现，停止重复构建")
                break
            if not self.rebuild or hint_key in self.rebuilt:
                choices.pop("rebuild", None)
            if not choices:
                hint = _HINTS.get(category, "没有可用的修复动作")
                history.append(f"故障类别 {category}，{hint}")
                break
            state = dict(category=category, exit_code=result.exit_code,
                         allowed=["stop", *choices], remaining=self.remaining,
                         missing_input_matches_argument="use_dataset" in choices,
                         prepared_dataset_mounted_readonly="use_dataset" in choices)
            self.workspace.mkdir(parents=True, exist_ok=True)
            prompt = PromptLoader().render_task("repair_runtime", state=state)
            try:
                if self.auto_rebuild and "rebuild" in choices:
                    decision = Decision(action="rebuild", reason=hint_key[:400])
                elif self.auto_repair and "temporary_copy" in choices and "use_outputs" not in choices:
                    decision = Decision(action="temporary_copy", reason="仓库只读，在临时副本重试")
                elif self.auto_repair and "cpu" in choices:
                    decision = Decision(action="cpu", reason="切换到 CPU")
                else:
                    response = self.reasoner(prompt, self.workspace, "runtime-" + uuid.uuid4().hex)
                    decision = Decision.model_validate_json(response)
            except Exception as exc:
                history.append(f"运行诊断未完成 ({type(exc).__name__})")
                break
            action = decision.action
            if action not in choices:
                history.append(f"停止自动修复：{decision.reason}")
                break
            proposed = choices[action]
            approved = ((self.auto_rebuild and action == "rebuild")
                        or (self.auto_repair and action in {"cpu", "temporary_copy"}))
            if not approved and action not in {"retry", "use_outputs", "use_dataset"}:
                description = {
                    "temporary_copy": "在临时副本运行并导出新增的日志与结果，退出后丢弃副本",
                    "rebuild": "重新交给环境 Agent 修改 Dockerfile 并构建镜像",
                    "cpu": "改用 CPU",
                    "halve_batch": "减半批量大小",
                    "use_documented_flag": "采用帮助信息列出的参数名",
                }[action]
                question = f"允许{description}？{json.dumps(proposed)} [y/N]"
                if not self.confirm or (self.confirm(question) or "").lower() != "y":
                    hint = "。可使用 --writable-copy 在临时副本执行" if action == "temporary_copy" else ""
                    history.append(f"未确认 {action}，停止修复{hint}")
                    break
            self.remaining -= 1
            history.append(f"{action}：{decision.reason.rstrip('。')}，原始日志 {result.log_path}")
            if action == "rebuild":
                self.rebuilt.add(hint_key)
                try:
                    rebuilt = self.rebuild and self.rebuild(result.error_summary or "")
                except (OSError, RuntimeError, ValueError) as exc:
                    history.append(f"重新构建异常 ({type(exc).__name__})，保留原始失败记录")
                    break
                if not rebuilt:
                    history.append("重新构建失败，停止实验")
                    break
                checks = self._recheck_image(request)
                rechecks.extend(checks)
                if checks and checks[-1].status != "success":
                    failure = checks[-1].error_summary or checks[-1].status
                    result.error_summary = f"重建后环境复查未通过，停止重试。{failure}"
                    history.append(result.error_summary)
                    break
                continue
            request = request.model_copy(update={
                "command": proposed,
                "writable_copy": request.writable_copy or action == "temporary_copy",
            })
        result.repairs = history
        result.rechecks = rechecks
        result.patch_paths = list(self.patch_paths)
        return result
