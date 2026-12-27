"""Opt-in, application-local copy of an unfinished paper task. No path API."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .jobs import JOB_ID, Conflict, Job, Jobs, save_json
from .provision.windows.detect import system_dir

_PHASES = {"analysis", "review", "environment", "build", "execution"}
_PICKER = r"""
Add-Type -AssemblyName System.Windows.Forms
$picker = New-Object System.Windows.Forms.FolderBrowserDialog
$picker.Description = 'Paper2Run - 选择旧工作台所在文件夹（包含 Start.cmd）'
$picker.ShowNewFolderButton = $false
try {
    if ($picker.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        [Console]::Write($picker.SelectedPath)
    }
} finally { $picker.Dispose() }
"""


def choose_folder() -> Path | None:
    if os.name != "nt":
        raise ValueError("选择旧版目录需在 Windows 桌面完成。")
    try:
        result = subprocess.run(
            [
                str(system_dir() / "WindowsPowerShell" / "v1.0" / "powershell.exe"),
                "-NoProfile",
                "-STA",
                "-NonInteractive",
                "-Command",
                _PICKER,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=180,
            check=True,
        )
        name = result.stdout.decode("utf-8-sig").strip()
        return Path(name) if name else None
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError("无法打开本机文件夹窗口，或本次选择已超时。") from exc


def _plain(path: Path):
    if path.is_symlink() or path.resolve() != path.absolute():
        raise ValueError("所选目录含重定向，不能安全地复制。")
    return path


def _state(directory: Path):
    path = _plain(directory / "state.json")
    if not path.is_file() or path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("没有有效的进度文件。")
    data = path.read_bytes()
    doc = json.loads(data)
    # An execution confirmation is a stable checkpoint; a running job is not.
    waiting = (
        isinstance(doc, dict)
        and doc.get("checkpoint") == "execution"
        and doc.get("status") == "waiting"
        and isinstance(doc.get("prompt"), dict)
        and isinstance(doc["prompt"].get("actions"), list)
        and set(doc["prompt"]["actions"])
        <= {"run", "recheck", "prepare_data", "finish", "investigate", "free", "search_public", "local_only"}
        and bool(set(doc["prompt"]["actions"]) & {"run", "recheck", "prepare_data", "investigate", "search_public"})
        and isinstance(doc.get("execution"), dict)
    )
    if (
        not isinstance(doc, dict)
        or doc.get("schema") != 1
        or doc.get("id") != directory.name
        or (
            not waiting
            and doc.get("status") not in {"finished", "error", "interrupted", "stopped"}
        )
        or doc.get("source") not in {"pdf", "dsh"}
        or doc.get("checkpoint") not in _PHASES
        or doc.get("result")
        or doc.get("trial")
        or not isinstance(doc.get("version"), int)
        or any(
            not isinstance(doc.get(k), str)
            for k in ("title", "repository", "created", "updated", "stage")
        )
        or not isinstance(doc.get("checkout", {}), dict)
        or not isinstance(doc.get("events"), list)
    ):
        raise ValueError(
            "请选择已保存或正在等待执行确认的任务。不能复制正在运行的实验。"
        )
    return doc, hashlib.sha256(data).digest()


def _rebind_execution(stage, state, source_repo, target):
    """Validate the old receipt before changing the copy's sole read-only input."""
    from app.reproduction import ReproductionPlan
    from . import repository, team

    job = Job(stage, state)
    plan = ReproductionPlan.model_validate_json(
        repository.task_file(job, "planning", "reproduction_plan.json").read_bytes()
    )
    spec = team._load_execution(job, plan, team.cli._build_image_tag(state["id"]))
    if (
        len(spec.mounts) != 1
        or not spec.mounts[0].read_only
        or spec.mounts[0].container_path != spec.workdir
        or Path(spec.mounts[0].host_path) != source_repo
        or repository.project_id(plan.repository_url)
        != repository.project_id(state["repository"])
    ):
        raise ValueError("原实验的仓库挂载与授权记录不一致，未复制。")
    path = repository.task_file(job, "planning", "spec.json")
    spec.mounts[0].host_path = str(target / "repositories" / source_repo.name)
    save_json(path, spec.model_dump(mode="json"))
    state.update(
        prior_spec_digest=state["spec_digest"],
        spec_digest=hashlib.sha256(path.read_bytes()).hexdigest(),
        status="finished",
        error="",
        blocker=None,
        stage="数据核对",
        execution=None,
        investigation={**(state.get("investigation") or {}), "approved": False},
        run_id=None,
        paused_reason=None,
        consent=None,
        service_label=None,
        can_continue=False,
        source_check={},
        provided_data=None,
        needs_human=None,
    )


def _copy(source: Path, target: Path, folder: str):
    owned = {
        "state.json",
        "paper.pdf",
        "cover.png",
        "events.jsonl",
        "workspace",
        "repositories",
    }
    excluded = {
        "docker-config",
        "credentials.json",
        ".credentials.yaml",
        ".env",
        "secrets.json",
        ".ssh",
        ".docker",
    }
    remaining = shutil.disk_usage(target).free - 16 * 1024 * 1024

    def failed(exc):
        raise ValueError("旧任务有无法读取的目录，未写入副本。") from exc

    for directory, folders, files in os.walk(source, followlinks=False, onerror=failed):
        here = Path(directory)
        rel = here.relative_to(source)
        if here == source:
            folders[:] = [x for x in folders if x in owned]
            files = [x for x in files if x in owned]
        if rel == Path("repositories"):
            folders[:] = [x for x in folders if x in {folder, ".snapshots"}]
            files = []
        folders[:] = [x for x in folders if x.lower() not in excluded]
        for sub in folders:
            _plain(here / sub)
        dest = target / rel
        dest.mkdir(parents=True, exist_ok=True)
        for name in files:
            if name.lower() in excluded:
                continue
            path = _plain(here / name)
            if not path.is_file():
                raise ValueError("存在无法复制的特殊文件。")
            remaining -= path.stat().st_size
            if remaining < 0:
                raise ValueError("新版目录所在磁盘空间不足，原任务未修改。")
            stamp = path.stat()
            shutil.copyfile(path, dest / name)
            latest = path.stat()
            if (stamp.st_size, stamp.st_mtime_ns) != (
                latest.st_size,
                latest.st_mtime_ns,
            ):
                raise Conflict("复制期间源文件发生变化，未导入副本，请重新选择。")


class Restore:
    def __init__(self, jobs: Jobs):
        self.jobs = jobs
        self.lock = threading.Lock()
        self.pending = {}

    def choose(self):
        if not self.lock.acquire(blocking=False):
            raise Conflict("请先完成当前目录选择。")
        try:
            self.pending = {}
            source = choose_folder()
            if source is None:
                return {"rows": [], "cancelled": True}
            if not source.is_absolute() or str(source).startswith("\\\\"):
                raise ValueError("请选择本机上的工作台目录。")
            path = _plain(source)
            if (path / "artifacts" / "studio").is_dir():
                path = _plain(path / "artifacts" / "studio")
            elif path.name != "studio" or path.parent.name != "artifacts":
                raise ValueError(
                    "没有找到旧任务目录。请选择包含 Start.cmd 的工作台文件夹。"
                )
            if path == self.jobs.root:
                raise ValueError("这是当前工作台，任务已在本页列出。")
            entries = []
            for directory in path.iterdir():
                if not JOB_ID.fullmatch(directory.name):
                    continue
                try:
                    doc, fingerprint = _state(_plain(directory))
                except (OSError, ValueError, RecursionError, TypeError):
                    continue
                ticket = secrets.token_urlsafe(24)
                self.pending[ticket] = (directory, fingerprint, time.monotonic())
                entries.append(
                    {
                        "title": doc["title"][:300],
                        "ticket": ticket,
                        "checkpoint": doc["checkpoint"],
                        "updated": str(doc.get("updated", ""))[:40],
                        "exists": directory.name in self.jobs.jobs,
                    }
                )
            return {"rows": sorted(entries, key=lambda e: e["updated"], reverse=True)}
        finally:
            self.lock.release()

    def apply(self, ticket):
        with self.lock:
            pending = (
                self.pending.pop(ticket, None) if isinstance(ticket, str) else None
            )
            if not pending or time.monotonic() - pending[2] > 300:
                raise Conflict("选择已过期，请重新选择旧任务。")
            source, fingerprint, _ = pending
            key = source.name
            state, stamp = _state(_plain(source))
            if stamp != fingerprint:
                raise Conflict("原任务进度有变动，请重新选择。")
            target = self.jobs.root / key
            if key in self.jobs.jobs:
                existing = self.jobs.jobs[key].snapshot()
                if existing.get("copy_origin") != str(source) or (
                    state.get("spec_digest")
                    and state["spec_digest"]
                    not in (
                        existing.get("prior_spec_digest"),
                        existing.get("spec_digest"),
                    )
                ):
                    raise Conflict("此编号已有其他版本的任务，请核对来源。")
                return {"id": key, "copied": False}
            if target.exists() or self.jobs.root.is_relative_to(source):
                raise Conflict("目标目录不可用，未覆盖已有任务。")
            from .repository import verify

            repo, original = verify(Job(source, state))
            with tempfile.TemporaryDirectory(
                dir=self.jobs.root, prefix=".transfer-"
            ) as temp:
                stage = Path(temp) / key
                stage.mkdir()
                _copy(source, stage, repo.name)
                if _state(source)[1] != fingerprint:
                    raise Conflict("复制期间原任务发生变化，请重新选择。")
                if not (stage / "workspace" / "result.json").is_file():
                    raise ValueError("旧任务缺少分析文件，未创建不完整的副本。")
                _, receipt = verify(Job(stage, state))
                if receipt != original or verify(Job(source, state))[1] != original:
                    raise Conflict("复制期间仓库版本发生变化，未导入副本。")
                if state["checkpoint"] == "execution":
                    _rebind_execution(stage, state, repo, target)
                state.update(
                    checkout=receipt,
                    folder=repo.name,
                    prompt=None,
                    restored=True,
                    copy_origin=str(source),
                    version=state["version"] + 1,
                )
                save_json(stage / "state.json", state)
                with self.jobs.lock:
                    if target.exists() or key in self.jobs.jobs:
                        raise Conflict("当前工作台已有同一任务，未覆盖。")
                    stage.rename(target)
                    self.jobs.jobs[key] = Job(target, state)
            return {"id": key, "copied": True}
