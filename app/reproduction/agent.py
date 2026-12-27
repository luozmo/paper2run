"""Minimal tool-calling loop for repairing a Docker environment."""

from __future__ import annotations

import json
import subprocess
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.prompt_loader import PromptLoader
from app.progress import ProgressCallback
from app.models import ExperimentComparison, RepoInspectionResult
from app.reproduction.builder import build_docker_image
from app.reproduction.models import (
    BaseImagePreflightResult,
    EnvironmentBuildResult,
    EnvironmentPlan,
    EnvironmentRepairResult,
    ReproductionAction,
)
from app.reproduction.verifier import (
    ReproductionVerificationError,
    verify_environment_build,
)

Reasoner = Callable[[str, Path, str], str]
BuildTool = Callable[[Path, str], EnvironmentBuildResult]
HumanResponder = Callable[[str], str | None]

RESERVED_WRITE_NAMES = {
    "build.log",
    "build_result.json",
    "agent_events.jsonl",
}
RESERVED_WRITE_DIRS = {"docker-config"}


class EnvironmentRepairAgent:
    """Run a bounded DSH action loop over safe environment tools."""

    def __init__(
        self,
        *,
        reasoner: Reasoner,
        max_steps: int = 12,
        max_build_attempts: int = 3,
        max_human_questions: int = 3,
        prompt_loader: PromptLoader | None = None,
        build_tool: BuildTool | None = None,
        human_responder: HumanResponder | None = None,
        progress: ProgressCallback | None = None,
    ) -> None:
        if (
            max_steps < 1
            or max_build_attempts < 1
            or max_human_questions < 0
        ):
            raise ValueError(
                "step/build limits must be positive and human limit non-negative"
            )
        self.reasoner = reasoner
        self.max_steps = max_steps
        self.max_build_attempts = max_build_attempts
        self.max_human_questions = max_human_questions
        self.prompt_loader = prompt_loader or PromptLoader()
        self.build_tool = build_tool or build_docker_image
        self.human_responder = human_responder
        self._progress = progress

    def run(
        self,
        *,
        environment_plan: EnvironmentPlan,
        environment_dir: Path,
        image_tag: str,
        session_id: str | None = None,
        repository_path: Path | None = None,
        repository_inspection: RepoInspectionResult | None = None,
        experiment_comparison: ExperimentComparison | None = None,
        base_image_preflight: BaseImagePreflightResult | None = None,
        runtime_failure: str | None = None,
    ) -> EnvironmentRepairResult:
        root = Path(environment_dir).resolve()
        root.mkdir(parents=True, exist_ok=True)
        events_path = root / "agent_events.jsonl"
        attempt_dir = root
        original_recipe = None
        if runtime_failure:
            # Keep earlier successful builds available for auditing a runtime fix.
            attempt_dir = root / ("runtime-" + uuid.uuid4().hex)
            attempt_dir.mkdir()
            session_id = session_id or attempt_dir.name
            original_recipe = (root / "Dockerfile").read_bytes()
            (attempt_dir / "Dockerfile.before").write_bytes(original_recipe)
            for filename in ("build_result.json", "build.log"):
                previous = root / filename
                if previous.is_file() and not previous.is_symlink():
                    with previous.open("rb") as src:
                        src.seek(max(0, previous.stat().st_size - 65536))
                        (attempt_dir / (filename + ".before")).write_bytes(src.read())
        if not runtime_failure:
            events_path.write_text("", encoding="utf-8")

        last_build: EnvironmentBuildResult | None = None
        build_attempts = 0
        seen_reads: set[str] = set()
        last_observation = runtime_failure or (
            "No build has been attempted in this loop yet. "
            "Inspect current files and choose the next action."
        )
        human_questions = 0
        human_dialogue: list[dict[str, str]] = []

        for step in range(1, self.max_steps + 1):
            self._emit(
                f"第 {step}/{self.max_steps} 步：等待 Agent 决策..."
            )
            prompt = self.prompt_loader.render_task(
                "reproduction_agent",
                state=self._state(
                    root=root,
                    runtime_failure=runtime_failure,
                    environment_plan=environment_plan,
                    last_build=last_build,
                    last_observation=last_observation,
                    remaining_build_attempts=(
                        self.max_build_attempts - build_attempts
                    ),
                    repository_path=repository_path,
                    repository_inspection=repository_inspection,
                    experiment_comparison=experiment_comparison,
                    base_image_preflight=base_image_preflight,
                    human_dialogue=human_dialogue,
                    remaining_human_questions=max(
                        0, self.max_human_questions - human_questions
                    ),
                ),
                output_schema=ReproductionAction.model_json_schema(),
            )
            (attempt_dir / f"agent_prompt_{step:02d}.md").write_text(
                prompt,
                encoding="utf-8",
            )
            try:
                response = self.reasoner(
                    prompt,
                    root,
                    f"{session_id or 'repair'}-{step}",
                )
            except Exception as exc:
                last_observation = f"Agent turn failed: {exc}"
                self._append_event(
                    events_path,
                    step,
                    None,
                    last_observation,
                )
                self._emit(
                    f"第 {step}/{self.max_steps} 步：Agent 调用失败，"
                    f"继续下一步（{_brief(exc)}）"
                )
                continue
            try:
                action = ReproductionAction.model_validate(
                    _extract_json_object(response)
                )
            except Exception as exc:
                last_observation = f"Invalid action JSON: {exc}"
                self._append_event(events_path, step, None, last_observation)
                self._emit(
                    f"第 {step}/{self.max_steps} 步：Agent 动作无法解析，"
                    "继续下一步"
                )
                continue

            if (
                base_image_preflight is not None
                and base_image_preflight.status == "unavailable"
                and human_questions == 0
                and action.action not in {"ask_human", "finish"}
            ):
                last_observation = (
                    "Base image preflight failed. You must call ask_human "
                    "before reading, writing, or building."
                )
                self._append_event(
                    events_path,
                    step,
                    action,
                    last_observation,
                    last_build,
                )
                self._emit(
                    f"第 {step}/{self.max_steps} 步：基础镜像预检未通过，"
                    "要求 Agent 先向用户确认"
                )
                continue

            if action.action == "ask_human":
                question = (
                    action.question or action.summary or action.reason
                ).strip()
                if not question:
                    last_observation = "ask_human requires a non-empty question"
                    self._append_event(
                        events_path,
                        step,
                        action,
                        last_observation,
                        last_build,
                    )
                    self._emit(
                        f"第 {step}/{self.max_steps} 步：提问为空，继续下一步"
                    )
                    continue

                if human_questions >= self.max_human_questions:
                    summary = f"人工提问次数已达上限：{question}"
                    self._emit(
                        f"第 {step}/{self.max_steps} 步：人工提问次数已达上限"
                    )
                    self._append_event(
                        events_path,
                        step,
                        action,
                        summary,
                        last_build,
                    )
                    return EnvironmentRepairResult(
                        status="needs_human",
                        steps=step,
                        build_attempts=build_attempts,
                        summary=summary,
                        final_build=last_build,
                    )

                if self.human_responder is None:
                    summary = f"需要人工回答：{question}"
                    self._emit(
                        f"第 {step}/{self.max_steps} 步：需要人工回答，"
                        "当前终端不可交互"
                    )
                    self._append_event(
                        events_path,
                        step,
                        action,
                        summary,
                        last_build,
                    )
                    return EnvironmentRepairResult(
                        status="needs_human",
                        steps=step,
                        build_attempts=build_attempts,
                        summary=summary,
                        final_build=last_build,
                    )

                human_questions += 1
                self._emit(
                    f"第 {step}/{self.max_steps} 步：向人工提问："
                    f"{_brief(question)}"
                )
                try:
                    response = self.human_responder(question)
                except (EOFError, KeyboardInterrupt):
                    response = None
                except Exception as exc:
                    summary = f"人工输入失败：{_brief(exc)}"
                    self._append_event(
                        events_path,
                        step,
                        action,
                        summary,
                        last_build,
                    )
                    self._emit(
                        f"第 {step}/{self.max_steps} 步：人工输入失败"
                    )
                    return EnvironmentRepairResult(
                        status="needs_human",
                        steps=step,
                        build_attempts=build_attempts,
                        summary=summary,
                        final_build=last_build,
                    )

                response_text = (response or "").strip()
                if not response_text or response_text.casefold() in {
                    "/stop",
                    "stop",
                }:
                    summary = "人工终止了环境修复"
                    self._emit("已按用户要求终止环境修复")
                    self._append_event(
                        events_path,
                        step,
                        action,
                        "Human stopped the environment repair",
                        last_build,
                    )
                    return EnvironmentRepairResult(
                        status="needs_human",
                        steps=step,
                        build_attempts=build_attempts,
                        summary=summary,
                        final_build=last_build,
                    )

                human_dialogue.append(
                    {"question": question, "response": response_text}
                )
                last_observation = f"Human response: {response_text}"
                self._append_event(
                    events_path,
                    step,
                    action,
                    last_observation,
                    last_build,
                )
                self._emit(
                    f"第 {step}/{self.max_steps} 步：已收到人工回复，继续..."
                )
                continue

            if action.action == "finish":
                status = action.status or "failed"
                if status == "success":
                    status = "needs_human"
                summary = action.summary or action.reason
                if status == "needs_human" and last_build is None:
                    summary = (
                        "Agent requested human input before a verified build"
                    )
                self._emit(
                    f"第 {step}/{self.max_steps} 步：Agent 请求结束"
                    f"（{status}）：{_brief(summary)}"
                )
                self._append_event(
                    events_path,
                    step,
                    action,
                    summary,
                    last_build,
                )
                return EnvironmentRepairResult(
                    status=status,
                    steps=step,
                    build_attempts=build_attempts,
                    summary=summary,
                    final_build=last_build,
                )

            if action.action == "docker_build":
                if runtime_failure:
                    recipe = (root / "Dockerfile").read_bytes()
                    if recipe == original_recipe:
                        last_observation = "运行时依赖修复尚未修改 Dockerfile，拒绝原样重建。"
                        self._append_event(events_path, step, action, last_observation, last_build)
                        continue
                    (attempt_dir / f"Dockerfile.{step:02d}").write_bytes(recipe)
                if build_attempts >= self.max_build_attempts:
                    last_observation = "Build attempt limit reached"
                    self._emit(
                        f"第 {step}/{self.max_steps} 步：已达到构建次数上限"
                    )
                    self._append_event(
                        events_path,
                        step,
                        action,
                        last_observation,
                        last_build,
                    )
                    continue
                build_attempts += 1
                self._emit(
                    f"第 {step}/{self.max_steps} 步：执行 Docker 构建"
                    f"（第 {build_attempts}/{self.max_build_attempts} 次），"
                    "日志写入 build.log..."
                )
                result = self.build_tool(root, image_tag)
                try:
                    verify_environment_build(root, result)
                except ReproductionVerificationError as exc:
                    result = result.model_copy(
                        update={
                            "status": "failed",
                            "error_summary": (
                                f"Independent verification failed: {exc}"
                            ),
                        }
                    )
                last_build = result
                (root / "build_result.json").write_text(
                    result.model_dump_json(indent=2),
                    encoding="utf-8",
                )
                if result.status == "success":
                    summary = "Docker build succeeded and image was verified"
                    self._emit(
                        f"第 {step}/{self.max_steps} 步：Docker 构建成功，"
                        "镜像校验通过"
                    )
                    self._append_event(
                        events_path,
                        step,
                        action,
                        summary,
                        result,
                    )
                    return EnvironmentRepairResult(
                        status="success",
                        steps=step,
                        build_attempts=build_attempts,
                        summary=summary,
                        final_build=result,
                    )
                self._emit(
                    f"第 {step}/{self.max_steps} 步：Docker 构建失败"
                    f"（{_brief(result.error_summary or '未知错误')}），"
                    "交回 Agent 修复"
                )
                last_observation = (
                    f"Docker build failed: {result.error_summary}\n"
                    f"Build log tail:\n{_tail(root / 'build.log')}"
                )
                self._append_event(
                    events_path,
                    step,
                    action,
                    last_observation,
                    result,
                )
                continue

            if action.action == "read_file":
                read_key = (action.path or "").replace("\\", "/")
                if read_key in seen_reads:
                    last_observation = (
                        f"File already read: {read_key}. Use the existing "
                        "observation and choose a different action."
                    )
                    self._emit(
                        f"第 {step}/{self.max_steps} 步：跳过重复读取 {read_key}"
                    )
                    self._append_event(
                        events_path,
                        step,
                        action,
                        last_observation,
                        last_build,
                    )
                    continue
                seen_reads.add(read_key)

            action_path = action.path or "(未指定路径)"
            action_label = "读取" if action.action == "read_file" else "写入"
            self._emit(
                f"第 {step}/{self.max_steps} 步：{action_label} {action_path}"
            )
            try:
                if action.action == "read_file":
                    observation = self._read_file(
                        root,
                        action.path,
                        repository_path=repository_path,
                    )
                else:
                    if runtime_failure and action.path != "Dockerfile":
                        raise ValueError("运行时依赖修复只允许修改环境目录中的 Dockerfile")
                    observation = self._write_file(
                        root,
                        action.path,
                        action.content,
                    )
            except (OSError, ValueError) as exc:
                observation = f"Tool error: {exc}"
                self._emit(
                    f"第 {step}/{self.max_steps} 步：操作失败（{_brief(exc)}）"
                )
            last_observation = observation
            self._append_event(
                events_path,
                step,
                action,
                observation,
                last_build,
            )

        self._emit(
            f"已达到最大步数 {self.max_steps}，环境修复未完成"
        )
        return EnvironmentRepairResult(
            status="failed",
            steps=self.max_steps,
            build_attempts=build_attempts,
            summary="Environment repair agent exceeded max steps",
            final_build=last_build,
        )

    def _emit(self, message: str) -> None:
        if self._progress is not None:
            self._progress("环境 Agent", message)

    def _state(
        self,
        *,
        root: Path,
        environment_plan: EnvironmentPlan,
        last_build: EnvironmentBuildResult | None,
        last_observation: str,
        remaining_build_attempts: int,
        repository_path: Path | None,
        repository_inspection: RepoInspectionResult | None,
        experiment_comparison: ExperimentComparison | None,
        base_image_preflight: BaseImagePreflightResult | None,
        human_dialogue: list[dict[str, str]],
        remaining_human_questions: int,
        runtime_failure: str | None = None,
    ) -> dict[str, Any]:
        dockerfile = root / "Dockerfile"
        compact_plan = environment_plan.model_dump(mode="json")
        repo_summary = None
        if repository_inspection is not None:
            repo_summary = {
                "repo_url": repository_inspection.repo_url,
                "readme_path": repository_inspection.readme_path,
                "structure_summary": repository_inspection.structure_summary,
                "dependencies": [
                    {
                        "name": dependency.name,
                        "version": dependency.version,
                    }
                    for dependency in repository_inspection.dependencies[:50]
                ],
                "run_commands": repository_inspection.run_commands[:20],
                "parameters": [
                    {
                        "name": parameter.name,
                        "value": parameter.value,
                        "origin": parameter.origin,
                        "source": parameter.source.locator,
                    }
                    for parameter in repository_inspection.parameters[:80]
                ],
            }
        return {
            "runtime_failure": runtime_failure,
            "environment_plan": compact_plan,
            "dockerfile": (
                dockerfile.read_text(encoding="utf-8")
                if dockerfile.is_file()
                else None
            ),
            "repository_path": (
                str(repository_path.resolve()) if repository_path else None
            ),
            "repository_inspection": repo_summary,
            "experiment_comparison": _comparison_summary(
                experiment_comparison
            ),
            "base_image_preflight": (
                base_image_preflight.model_dump(mode="json")
                if base_image_preflight is not None
                else None
            ),
            "human_dialogue": human_dialogue[-5:],
            "remaining_human_questions": remaining_human_questions,
            "last_build_result": (
                last_build.model_dump(mode="json") if last_build else None
            ),
            "build_log_tail": _tail(root / "build.log"),
            "local_docker_images": _local_docker_images(),
            "last_observation": last_observation,
            "remaining_build_attempts": remaining_build_attempts,
            "environment_files": _environment_files(root),
        }

    @staticmethod
    def _read_file(
        root: Path,
        path: str | None,
        *,
        repository_path: Path | None,
    ) -> str:
        if not path:
            raise ValueError("path is required")
        normalized = path.replace("\\", "/")
        if normalized.startswith("repo/"):
            if repository_path is None:
                raise ValueError("repository path is not available")
            target = _safe_path(repository_path, normalized.removeprefix("repo/"))
        else:
            target = _safe_path(root, path)
        if not target.is_file():
            raise ValueError(f"File does not exist: {target.name}")
        text = target.read_text(encoding="utf-8", errors="replace")
        return text[:12000]

    @staticmethod
    def _write_file(
        root: Path,
        path: str | None,
        content: str | None,
    ) -> str:
        if content is None:
            raise ValueError("write_file requires content")
        if path and path.replace("\\", "/").startswith("repo/"):
            raise ValueError("repository files are read-only")
        target = _safe_path(root, path)
        relative = target.relative_to(root)
        if relative.parts and relative.parts[0] in RESERVED_WRITE_DIRS:
            raise ValueError("Cannot write into docker-config")
        if target.name in RESERVED_WRITE_NAMES:
            raise ValueError(f"Cannot overwrite reserved file: {target.name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} characters to {relative.as_posix()}"

    @staticmethod
    def _append_event(
        events_path: Path,
        step: int,
        action: ReproductionAction | None,
        observation: str,
        build_result: EnvironmentBuildResult | None = None,
    ) -> None:
        record = {
            "step": step,
            "action": action.model_dump(mode="json") if action else None,
            "observation": observation[:12000],
            "build_result": (
                build_result.model_dump(mode="json")
                if build_result
                else None
            ),
        }
        with events_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")


def _comparison_summary(
    comparison: ExperimentComparison | None,
) -> dict[str, Any] | None:
    if comparison is None:
        return None
    non_matching: list[dict[str, Any]] = []
    for item in comparison.items:
        status = item.status.value if hasattr(item.status, "value") else item.status
        if status == "match":
            continue
        non_matching.append(
            {
                "name": item.name,
                "paper_value": item.paper_value,
                "repo_value": item.repo_value,
                "status": status,
                "notes": item.notes,
            }
        )
        if len(non_matching) >= 20:
            break
    return {
        "total_items": len(comparison.items),
        "non_matching_items": non_matching,
        "missing_items": [
            item.description for item in comparison.missing_items[:20]
        ],
        "warnings": comparison.warnings[:10],
    }


def _brief(value: object, limit: int = 180) -> str:
    text = " ".join(str(value).split())
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def _safe_path(root: Path, path: str | None) -> Path:
    if not path:
        raise ValueError("path is required")
    root = Path(root).resolve()
    candidate = Path(path)
    if candidate.is_absolute():
        raise ValueError("absolute paths are not allowed")
    target = (root / candidate).resolve()
    if target != root and root not in target.parents:
        raise ValueError("path escapes environment workspace")
    return target


def _tail(path: Path, limit: int = 4000) -> str:
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace")
    return text[-limit:]


def _local_docker_images() -> list[str]:
    try:
        completed = subprocess.run(
            [
                "docker",
                "image",
                "ls",
                "--format",
                "{{.Repository}}:{{.Tag}}",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if completed.returncode != 0:
        return []
    return [
        line.strip()
        for line in completed.stdout.splitlines()
        if line.strip()
    ][:50]


def _environment_files(root: Path, limit: int = 80) -> list[str]:
    files: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if relative.parts and relative.parts[0] in RESERVED_WRITE_DIRS:
            continue
        files.append(relative.as_posix())
        if len(files) >= limit:
            break
    return files


def _extract_json_object(text: str) -> dict[str, Any]:
    start = text.find("{")
    if start < 0:
        raise ValueError("No JSON object found in agent response")
    value, _ = json.JSONDecoder().raw_decode(text[start:])
    if not isinstance(value, dict):
        raise ValueError("Agent response must be a JSON object")
    return value
