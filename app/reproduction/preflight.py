"""Preflight Docker base-image availability before the build agent loop."""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from app.config import DOCKER_BIN
from app.reproduction.docker_config import prepare_workspace_docker_config
from app.reproduction.models import BaseImagePreflightResult

ProgressCallback = Callable[[str], None]


def preflight_base_image(
    *,
    base_image: str,
    environment_dir: Path,
    docker_bin: str | None = None,
    pull_timeout_seconds: int = 300,
    progress: ProgressCallback | None = None,
) -> BaseImagePreflightResult:
    """Check local presence, then try pulling a missing base image."""
    root = Path(environment_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    image = base_image.strip()
    started = time.monotonic()

    if not image:
        return _finish(
            root,
            BaseImagePreflightResult(
                base_image="(empty)",
                status="unavailable",
                detail="基础镜像名称为空",
                duration_seconds=_elapsed(started),
            ),
        )

    if image == "scratch":
        return _finish(
            root,
            BaseImagePreflightResult(
                base_image=image,
                status="local",
                detail="scratch 是 Docker 内置的特殊镜像名，无需拉取",
                duration_seconds=_elapsed(started),
            ),
        )

    docker_config = prepare_workspace_docker_config(root)
    env = os.environ.copy()
    env["DOCKER_CONFIG"] = str(docker_config)
    executable = docker_bin or DOCKER_BIN

    try:
        inspected = subprocess.run(
            [executable, "image", "inspect", image],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return _finish(
            root,
            BaseImagePreflightResult(
                base_image=image,
                status="unavailable",
                detail=f"无法检查本地镜像：{_brief_error(exc)}",
                duration_seconds=_elapsed(started),
            ),
        )

    if inspected.returncode == 0:
        return _finish(
            root,
            BaseImagePreflightResult(
                base_image=image,
                status="local",
                detail="本地已存在基础镜像",
                duration_seconds=_elapsed(started),
            ),
        )

    if progress is not None:
        progress(f"本地未找到基础镜像 {image}，正在尝试 docker pull...")

    pull_log = root / "preflight_pull.log"
    try:
        with pull_log.open("w", encoding="utf-8") as log:
            completed = subprocess.run(
                [executable, "pull", image],
                cwd=root,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=pull_timeout_seconds,
                check=False,
            )
        if completed.returncode == 0:
            return _finish(
                root,
                BaseImagePreflightResult(
                    base_image=image,
                    status="pulled",
                    detail="已成功从镜像仓库拉取基础镜像",
                    duration_seconds=_elapsed(started),
                    log_path="preflight_pull.log",
                ),
            )
        return _finish(
            root,
            BaseImagePreflightResult(
                base_image=image,
                status="unavailable",
                detail=(
                    "无法拉取基础镜像："
                    f"{_summarize_pull_log(pull_log, completed.returncode)}"
                ),
                duration_seconds=_elapsed(started),
                log_path="preflight_pull.log",
            ),
        )
    except subprocess.TimeoutExpired:
        _append_log(
            pull_log,
            f"\n拉取基础镜像超时（{pull_timeout_seconds} 秒）\n",
        )
        return _finish(
            root,
            BaseImagePreflightResult(
                base_image=image,
                status="unavailable",
                detail=(
                    f"拉取基础镜像超时（{pull_timeout_seconds} 秒），"
                    "请检查 Docker 代理或镜像源配置"
                ),
                duration_seconds=_elapsed(started),
                log_path="preflight_pull.log",
            ),
        )
    except OSError as exc:
        _append_log(pull_log, f"无法执行 docker pull：{exc}\n")
        return _finish(
            root,
            BaseImagePreflightResult(
                base_image=image,
                status="unavailable",
                detail=f"无法执行 docker pull：{_brief_error(exc)}",
                duration_seconds=_elapsed(started),
                log_path="preflight_pull.log",
            ),
        )


def _finish(
    root: Path,
    result: BaseImagePreflightResult,
) -> BaseImagePreflightResult:
    (root / "preflight.json").write_text(
        result.model_dump_json(indent=2),
        encoding="utf-8",
    )
    return result


def _elapsed(started: float) -> float:
    return round(time.monotonic() - started, 3)


def _append_log(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(text)


def _brief_error(value: object, limit: int = 600) -> str:
    text = " ".join(str(value).split())
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def _summarize_pull_log(
    path: Path,
    returncode: int,
    limit: int = 800,
) -> str:
    try:
        lines = [
            line.strip()
            for line in path.read_text(
                encoding="utf-8",
                errors="replace",
            ).splitlines()
            if line.strip()
        ]
    except OSError:
        return f"docker pull 退出码 {returncode}，日志不可用"
    detail = " | ".join(lines[-5:])[-limit:]
    return detail or f"docker pull 退出码 {returncode}"