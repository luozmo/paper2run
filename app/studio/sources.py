"""Obtain public repository snapshots without a system Git installation."""

from __future__ import annotations

import hashlib
import re
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace
from zipfile import BadZipFile

import httpx

from .evaluation.materials import snapshot


def fetch(url: str, file: Path, limit: int = 100_000_000, expected=None):
    file.parent.mkdir(parents=True, exist_ok=True)
    temp = file.with_suffix(".part")
    try:
        with httpx.stream("GET", url, follow_redirects=True, timeout=50) as resp:
            resp.raise_for_status()
            with temp.open("wb") as output:
                for chunk in resp.iter_bytes():
                    if output.tell() + len(chunk) > limit:
                        raise ValueError(
                            "文件超过下载限制。请缩小输入或使用已配置的 Git。"
                        )
                    output.write(chunk)
        if expected and hashlib.sha256(temp.read_bytes()).hexdigest() != expected:
            raise ValueError("下载的论文版本不符，请稍后重新获取。")
        temp.replace(file)
    finally:
        temp.unlink(missing_ok=True)


def archive_source(root, repo_url, *, progress):
    match = re.fullmatch(
        r"https://github\.com/([A-Za-z0-9-]+/[\w.-]+)",
        repo_url.rstrip("/").removesuffix(".git"),
    )
    if not match:
        raise ValueError("请选择公开的 GitHub 仓库。")
    repo = match[1]
    try:
        progress("仓库获取", "正在确认公开仓库的版本")
        response = httpx.get(
            f"https://api.github.com/repos/{repo}/commits/HEAD", timeout=20
        )
        response.raise_for_status()
        commit = response.json().get("sha", "")
        if not re.fullmatch("[0-9a-f]{40}", commit):
            raise ValueError("无法确认仓库版本。")
        root.mkdir(exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            folder = Path(tmp)
            file = folder / "source.zip"
            fetch(f"https://codeload.github.com/{repo}/zip/{commit}", file)
            return materialize(
                root,
                SimpleNamespace(repository=repo, commit=commit, archive=lambda _: file),
                folder,
            )
    except (httpx.HTTPError, BadZipFile) as exc:
        raise RuntimeError("公开仓库下载未完成，请检查网络和仓库地址后重试。") from exc


def materialize(root, case, folder):
    destination = root / f"{case.repository.replace('/', '--')}-{case.commit[:12]}"
    if not destination.is_dir():
        root.mkdir(exist_ok=True, parents=True)
        with snapshot(case, folder) as unpacked:
            shutil.move(str(unpacked), str(destination))
    return destination
