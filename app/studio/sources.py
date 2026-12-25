"""Obtain public repository snapshots without a system Git installation."""

from __future__ import annotations

import hashlib
import re
import shutil
import stat
import tempfile
import time
import zlib
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from zipfile import BadZipFile, ZipFile

import httpx

from .evaluation.materials import sha256, snapshot

_REPOSITORY = r"[A-Za-z0-9-]+/[\w.-]+"
_COMMIT = r"[0-9a-f]{40}"
_MAX_ARCHIVE = 100_000_000


class BadDownload(ValueError):
    """A partial or invalid response that may succeed on a fresh request."""


def _read_with_retry(read):
    """Only repeat public, idempotent reads. Honour longer server cooldowns."""
    for attempt in range(3):
        delay = 0.3 * 2**attempt
        try:
            return read()
        except httpx.HTTPStatusError as exc:
            if attempt == 2 or exc.response.status_code not in {
                408,
                425,
                429,
                500,
                502,
                503,
                504,
            }:
                raise
            wait = exc.response.headers.get("Retry-After")
            if wait:
                if not re.fullmatch(r"[0-2]", wait):
                    raise
                delay = max(delay, int(wait))
        except (httpx.TransportError, httpx.DecodingError, BadDownload):
            if attempt == 2:
                raise
        time.sleep(delay)


def download_checked(url, file, limit, validate, *, official_runtime=False):
    """Validate in the destination directory before publishing a new cache entry."""
    file.parent.mkdir(parents=True, exist_ok=True)

    def transfer():
        with tempfile.TemporaryDirectory(dir=file.parent, prefix="download-") as tmp:
            temp = Path(tmp) / "download.part"
            with httpx.stream(
                "GET",
                url,
                follow_redirects=not official_runtime,
                trust_env=not official_runtime,
                timeout=httpx.Timeout(50, connect=8),
            ) as resp:
                resp.raise_for_status()
                with temp.open("xb") as output:
                    for chunk in resp.iter_bytes():
                        if output.tell() + len(chunk) > limit:
                            raise ValueError("文件超过下载限制，请缩小输入或更换仓库。")
                        output.write(chunk)
            validate(temp)
            temp.replace(file)

    _read_with_retry(transfer)


def _archive_version(file, repo, commit=None):
    """Check the pinned GitHub root, expansion limits and CRC before replacing a ZIP."""
    try:
        if file.stat().st_size > _MAX_ARCHIVE:
            raise ValueError("仓库下载包过大，请选择较小的公开仓库。")
        with ZipFile(file) as bundle:
            entries = bundle.infolist()
            if len(entries) > 20_000 or sum(i.file_size for i in entries) > 300_000_000:
                raise ValueError("代码快照过大，请选择较小的公开仓库。")
            name = repo.split("/")[1]
            prefix = entries[0].filename.partition("/")[0] if entries else ""
            version = prefix.removeprefix(name + "-")
            if (
                prefix != f"{name}-{version}"
                or not re.fullmatch(_COMMIT, version)
                or (commit is not None and version != commit)
            ):
                raise BadDownload("仓库下载包版本不符，请核对仓库地址后重试。")
            files = 0
            for entry in entries:
                path = PurePosixPath(entry.filename)
                if (
                    not entry.filename.startswith(prefix + "/")
                    or not path.parts
                    or path.parts[0] != prefix
                    or ".." in path.parts
                    or "\\" in entry.filename
                    or ":" in entry.filename
                    or entry.flag_bits & 1
                ):
                    raise BadDownload("仓库下载包目录异常，请核对仓库地址后重试。")
                if not entry.is_dir() and not stat.S_ISLNK(entry.external_attr >> 16):
                    files += 1
            if not files or bundle.testzip() is not None:
                raise BadZipFile
            return version
    except (BadZipFile, EOFError, zlib.error, RuntimeError, UnicodeError):
        raise BadDownload("仓库下载包损坏，请恢复网络后重试或选择其他仓库。") from None


def fetch(url: str, file: Path, limit: int = 100_000_000, expected=None):
    pinned = re.fullmatch(
        rf"https://codeload\.github\.com/({_REPOSITORY})/zip/({_COMMIT})", url
    )

    def validate(path):
        if expected and sha256(path) != expected:
            raise BadDownload("下载的论文版本不符，请稍后重试或上传自己的 PDF。")
        if pinned:
            _archive_version(path, *pinned.groups())

    if file.resolve() != file.absolute():
        raise ValueError("下载缓存路径发生重定向，请检查工作目录后重试。")
    if file.is_file() and (pinned or expected) and file.stat().st_size <= limit:
        try:
            validate(file)
            return
        except BadDownload:
            pass
    try:
        download_checked(url, file, limit, validate)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (403, 429):
            raise ValueError(
                "下载服务限制了访问，请稍后重试或先使用本地资料。"
            ) from None
        if exc.response.status_code == 404:
            raise ValueError("公开版本已不可用，请核对来源或选择其他资料。") from None
        raise
    except OSError:
        raise ValueError(
            "下载无法保存，请检查工作目录的写入权限和可用空间后重试。"
        ) from None


def archive_source(root, repo_url, *, progress):
    match = re.fullmatch(
        rf"https://github\.com/({_REPOSITORY})",
        repo_url.rstrip("/").removesuffix(".git"),
    )
    if not match or match[1].split("/")[1] in (".", ".."):
        raise ValueError("请选择公开的 GitHub 仓库。")
    repo = match[1]
    key = hashlib.sha256(repo.encode()).hexdigest()
    archive = root / ".snapshots" / f"{key}.zip"
    if archive.resolve() != archive.absolute():
        raise ValueError("仓库缓存路径发生重定向，请检查工作目录后重试。")

    def latest():
        response = httpx.get(
            f"https://api.github.com/repos/{repo}/commits/HEAD", timeout=20
        )
        response.raise_for_status()
        try:
            data = response.json()
        except ValueError:
            data = None
        sha = data.get("sha") if isinstance(data, dict) else None
        if not isinstance(sha, str) or not re.fullmatch(_COMMIT, sha):
            raise BadDownload("无法确认公开仓库版本，请稍后重试。")
        return sha

    progress("仓库获取", "正在确认公开仓库的版本")
    try:
        commit = _read_with_retry(latest)
    except (httpx.HTTPError, BadDownload) as exc:
        status = (
            exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else 0
        )
        if status in (401, 404):
            raise ValueError(
                "公开仓库不存在或无法访问，请核对地址或更换候选。"
            ) from None
        if not archive.is_file():
            reason = "GitHub 限制了访问" if status in (403, 429) else "无法确认仓库版本"
            raise RuntimeError(
                f"{reason}，本任务还没有可复用的快照。请稍后重试或仅保留论文分析。"
            ) from None
        commit = _archive_version(archive, repo)
        progress("仓库获取", f"无法确认最新版本，复用已校验的本地快照 {commit[:12]}。")
    else:
        progress("仓库获取", f"正在核对固定版本 {commit[:12]} 的代码快照。")
    case = SimpleNamespace(repository=repo, commit=commit, archive=lambda _: archive)
    return materialize(root, case, root)


def materialize(root, case, folder):
    if not re.fullmatch(_REPOSITORY, case.repository) or not re.fullmatch(
        _COMMIT, case.commit
    ):
        raise ValueError("仓库版本不完整，请重新选择公开仓库。")
    destination = root / f"{case.repository.replace('/', '--')}-{case.commit[:12]}"
    try:
        root.mkdir(exist_ok=True, parents=True)
        for candidate in (
            destination,
            destination.with_name(destination.name + "-restored"),
        ):
            if candidate.resolve() != candidate.absolute():
                raise ValueError("仓库目录发生重定向，请检查工作目录后重试。")
            if not candidate.exists():
                destination = candidate
                break
            if candidate.is_dir() and any(candidate.iterdir()):
                return candidate
        else:
            raise ValueError("仓库目录已被占用，请新建任务后重试。")
        fetch(
            f"https://codeload.github.com/{case.repository}/zip/{case.commit}",
            case.archive(folder),
        )
        with snapshot(case, folder) as unpacked:
            shutil.move(str(unpacked), str(destination))
    except httpx.HTTPError:
        raise RuntimeError(
            "没有可用的本地快照，仓库下载也未完成。请恢复网络后重试或仅保留论文分析。"
        ) from None
    except (BadZipFile, EOFError, zlib.error):
        raise ValueError("代码快照解压失败，请恢复网络后重试。") from None
    except OSError:
        raise ValueError("代码快照无法保存，请检查目录权限和可用空间后重试。") from None
    return destination
