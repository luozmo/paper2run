"""Host-side Docker build tool used by the reproduction workflow."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from contextvars import ContextVar
from pathlib import Path

from app.config import DOCKER_BIN
from app.reproduction.docker_config import prepare_workspace_docker_config
from app.reproduction.models import EnvironmentBuildResult

build_watch = ContextVar("build_watch", default=None)


def _execute_build(args, *, timeout, check, **options):
    watch = build_watch.get()
    if watch is None:
        return subprocess.run(args, timeout=timeout, check=check, **options)
    deadline = time.monotonic() + timeout
    watch()
    with subprocess.Popen(args, **options) as process:
        try:
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise subprocess.TimeoutExpired(args, timeout)
                try:
                    code = process.wait(timeout=min(1, left))
                    return subprocess.CompletedProcess(args, code)
                except subprocess.TimeoutExpired:
                    watch()
        except BaseException:
            if process.poll() is None:
                process.kill()
            raise


def build_docker_image(
    environment_dir: Path,
    image_tag: str,
    *,
    docker_bin: str | None = None,
    timeout_seconds: int = 1800,
) -> EnvironmentBuildResult:
    """Execute one Docker build in a controlled host-side tool."""
    root = Path(environment_dir).resolve()
    dockerfile = root / "Dockerfile"
    if not dockerfile.is_file():
        raise FileNotFoundError(f"Dockerfile not found: {dockerfile}")

    docker_config = prepare_workspace_docker_config(root)
    env = os.environ.copy()
    env["DOCKER_CONFIG"] = str(docker_config)
    executable = docker_bin or DOCKER_BIN
    log_path = root / "build.log"
    started = time.monotonic()

    try:
        context = _resolve_build_context(root)
    except (OSError, ValueError) as exc:
        message = f"Invalid build context: {exc}"
        log_path.write_text(message + "\n", encoding="utf-8")
        return EnvironmentBuildResult(
            status="failed",
            image_tag=image_tag,
            exit_code=2,
            duration_seconds=round(time.monotonic() - started, 3),
            log_path="build.log",
            error_summary=message,
        )

    try:
        with log_path.open("w", encoding="utf-8") as log:
            log.write(f"# Dockerfile: {dockerfile}\n")
            log.write(f"# Build context: {context}\n\n")
            log.flush()
            completed = _execute_build(
                [
                    executable,
                    "build",
                    "--file",
                    str(dockerfile),
                    "-t",
                    image_tag,
                    str(context),
                ],
                cwd=root,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
        duration = round(time.monotonic() - started, 3)
        status = "success" if completed.returncode == 0 else "failed"
        return EnvironmentBuildResult(
            status=status,
            image_tag=image_tag,
            exit_code=completed.returncode,
            duration_seconds=duration,
            log_path="build.log",
            error_summary=(
                None
                if status == "success"
                else _summarize_build_error(log_path)
            ),
        )
    except subprocess.TimeoutExpired:
        duration = round(time.monotonic() - started, 3)
        _append_log(log_path, f"\nBuild timed out after {timeout_seconds}s\n")
        return EnvironmentBuildResult(
            status="failed",
            image_tag=image_tag,
            exit_code=124,
            duration_seconds=duration,
            log_path="build.log",
            error_summary=f"Docker build timed out after {timeout_seconds}s",
        )
    except OSError as exc:
        duration = round(time.monotonic() - started, 3)
        _append_log(log_path, f"\nUnable to run Docker: {exc}\n")
        return EnvironmentBuildResult(
            status="failed",
            image_tag=image_tag,
            exit_code=127,
            duration_seconds=duration,
            log_path="build.log",
            error_summary=f"Unable to run Docker: {exc}",
        )


def _resolve_build_context(root: Path) -> Path:
    plan_path = root / "environment_plan.json"
    if plan_path.is_file():
        payload = json.loads(plan_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("environment_plan.json must contain a JSON object")
        raw_context = payload.get("build_context")
        if not isinstance(raw_context, str) or not raw_context.strip():
            raise ValueError(
                "environment_plan.json requires a non-empty build_context"
            )
    else:
        raw_context = "."

    candidate = Path(raw_context.strip()).expanduser()
    context = (
        candidate if candidate.is_absolute() else root / candidate
    ).resolve()
    if not context.is_dir():
        raise ValueError(f"Build context directory does not exist: {context}")

    inside_environment = context == root or root in context.parents
    workspace = root.parent
    # A queued experiment stores its environment in workspace/runs/<batch>/.
    if workspace.parent.name == "runs" and re.fullmatch(r"[0-9a-f]{12}", workspace.name):
        workspace = workspace.parent.parent
    repositories_root = workspace.parent / "repositories"
    inside_repositories = (
        root.name == "environment"
        and workspace.name == "workspace"
        and repositories_root.resolve() == repositories_root
        and repositories_root in context.parents
    )
    if not (inside_environment or inside_repositories):
        raise ValueError(
            "Build context must stay inside the environment workspace or "
            f"the job's repositories directory: {context}"
        )
    return context


def _append_log(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(text)


def _summarize_build_error(log_path: Path) -> str:
    try:
        lines = [
            line.strip()
            for line in log_path.read_text(
                encoding="utf-8",
                errors="replace",
            ).splitlines()
            if line.strip()
        ]
    except OSError:
        return "Docker build failed; build log is unavailable"
    return " | ".join(lines[-5:])[-1200:] or "Docker build failed"
