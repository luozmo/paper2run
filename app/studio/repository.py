"""Check the selected local checkout, without fetching or asking a model."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

from .jobs import Job
from .sources import _archive_version


class RepositoryProblem(ValueError):
    """The local repository is missing or no longer matches the selected one."""


def task_file(job: Job, *parts: str) -> Path:
    path = job.workspace.joinpath(*parts)
    if (
        not path.is_relative_to(job.workspace)
        or path.resolve() != path.absolute()
        or not path.is_file()
    ):
        raise RepositoryProblem(f"任务文件 {path.name} 缺失或位置不符，未继续读取。")
    return path


def project_id(url: str | None) -> str:
    match = re.fullmatch(
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
        r"([a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+)",
        (url or "").rstrip("/"),
        re.IGNORECASE,
    )
    return match[1].lower().removesuffix(".git") if match else ""


def _inside(parent: Path, name: str) -> Path | None:
    if (
        not isinstance(name, str)
        or not name
        or name in (".", "..", ".snapshots")
        or any(c in name for c in "\\/:")
        or name.endswith((".", " "))
    ):
        return None
    target = parent / name
    try:
        if target.is_dir() and target.resolve(strict=True) == target.absolute():
            return target
    except (OSError, RuntimeError):
        pass
    return None


def _git(repo: Path, *args: str) -> str:
    git = shutil.which("git")
    if not git:
        return ""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_TERMINAL_PROMPT="0",
        GIT_OPTIONAL_LOCKS="0",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
    )
    try:
        result = subprocess.run(
            [git, "-C", str(repo), *args],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=6,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return (
            result.stdout.decode("utf-8", "replace").strip()
            if result.returncode == 0
            else ""
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""


def verify(
    job: Job, *, selected: str | None = None, expected: Path | None = None
) -> tuple[Path, dict]:
    state = job.snapshot()
    parent = job.directory / "repositories"
    if (
        parent.resolve() != parent.absolute()
        or job.workspace.resolve() != job.workspace.absolute()
        or job.directory.resolve() != job.directory.absolute()
    ):
        raise RepositoryProblem(
            "任务目录指向了其他位置。已停止读取，请恢复原任务目录。"
        )
    url = state.get("repository") or selected or ""
    ident = project_id(url)
    if not ident or (selected and ident != project_id(selected)):
        raise RepositoryProblem(
            "保存的仓库与已确认的论文仓库不一致。请先恢复原任务记录。"
        )
    receipt = state.get("checkout") or {}
    if receipt and receipt.get("project") != ident:
        raise RepositoryProblem("仓库来源与任务记录不符，已停止读取。")
    name = receipt.get("folder") or state.get("folder")
    if not name and expected is not None:
        name = expected.name
    repo = _inside(parent, name)
    if repo is None:
        raise RepositoryProblem(
            "找不到已确认的任务仓库，或目录已被重定向。请在原位置恢复代码文件。"
        )
    if expected is not None and expected.absolute() != repo.absolute():
        raise RepositoryProblem("当前目录与任务授权的仓库不一致，未读取其他目录。")
    kind, revision = "snapshot", ""
    gitdir = repo / ".git"
    if gitdir.is_symlink() or (
        gitdir.exists() and (gitdir.resolve() != gitdir or not gitdir.is_dir())
    ):
        raise RepositoryProblem("仓库版本目录指向了任务外部，已停止读取。")
    if gitdir.is_dir():
        kind = "git"
        if not shutil.which("git"):
            raise RepositoryProblem(
                "此任务来自 Git 检出，当前未找到 Git，无法核对本地版本。"
            )
        top = _git(repo, "rev-parse", "--show-toplevel")
        revision = _git(repo, "rev-parse", "--verify", "HEAD")
        origin = _git(repo, "config", "--local", "--get", "remote.origin.url")
        if (
            not top
            or Path(top).absolute() != repo.absolute()
            or not re.fullmatch(r"[a-f0-9]{40,64}", revision)
        ):
            raise RepositoryProblem(
                "本地 Git 检出不完整，无法核实当前提交，请恢复原仓库。"
            )
        if origin and project_id(origin) != ident:
            raise RepositoryProblem(
                "本机仓库的来源与任务中选择的地址不同，已停止构建。"
            )
    else:
        if receipt.get("kind") == "git":
            raise RepositoryProblem("原任务的 Git 版本目录缺失，无法确认本地检出。")
        pinned = state.get("commit") or ""
        if re.fullmatch("[0-9a-f]{40}", pinned) and repo.name.endswith(
            "-" + pinned[:12]
        ):
            revision = pinned
        else:
            repo_id = (
                url.removeprefix("https://github.com/").strip("/").removesuffix(".git")
            )
            archive = (
                parent
                / ".snapshots"
                / (hashlib.sha256(repo_id.encode()).hexdigest() + ".zip")
            )
            if archive.resolve() == archive and archive.is_file():
                try:
                    sha = _archive_version(archive, repo_id)
                    if repo.name.endswith("-" + sha[:12]):
                        revision = sha
                except (OSError, ValueError, RuntimeError):
                    pass
    if receipt.get("revision") and revision != receipt["revision"]:
        raise RepositoryProblem(
            "代码版本与任务记录不一致。请恢复原检出后再继续，原计划已保留。"
        )
    return repo, {
        "folder": repo.name,
        "project": ident,
        "kind": kind,
        "revision": revision,
    }


def verify_context(
    job: Job, repo: Path, context: str, selected: str, checkout: dict
) -> None:
    """Revalidate at each build, including after edits or a delayed approval."""
    found, current = verify(job, selected=selected, expected=repo)
    if current != checkout:
        raise RepositoryProblem("检查后仓库版本发生变化，已停止构建。")
    root = job.workspace / "environment"
    rel = Path(context.replace("\\", "/"))
    if (
        root.resolve() != root.absolute()
        or rel.drive
        or rel.root
        or ":" in context
        or (root / rel).resolve() != found
        or Path(os.path.abspath(root / rel)) != found
    ):
        raise RepositoryProblem(
            "构建路径与本任务授权仓库不一致。请恢复原环境方案，未读取外部文件。"
        )
    for name in ("Dockerfile", "environment_plan.json"):
        path = root / name
        if path.resolve() != path.absolute() or not path.is_file():
            raise RepositoryProblem("环境方案缺失或位置不符，请重新准备环境方案。")
