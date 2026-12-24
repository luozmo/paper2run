"""Opt-in public downloads. Only unpack regular files for static inspection."""

from __future__ import annotations

import hashlib
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

import httpx

from .cases import CASES, ROOT, Case


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download(url: str, destination: Path, expected: str = "") -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        if expected and sha256(destination) != expected:
            raise ValueError(f"{destination.name} 的哈希不匹配，请核对版本。")
        return
    temp = destination.with_suffix(".part")
    try:
        with httpx.stream("GET", url, timeout=45, follow_redirects=True) as source:
            source.raise_for_status()
            with temp.open("wb") as stream:
                for chunk in source.iter_bytes():
                    if stream.tell() + len(chunk) > 100_000_000:
                        raise ValueError("下载文件超过 100 MB")
                    stream.write(chunk)
        if expected and sha256(temp) != expected:
            raise ValueError(f"{destination.name} 的哈希不匹配，请检查公开版本。")
        temp.replace(destination)
    finally:
        temp.unlink(missing_ok=True)


def fetch(root: Path = ROOT) -> None:
    for case in CASES:
        print(f"{case.id} · {case.arxiv} · {case.commit[:8]}", flush=True)
        _download(case.paper_url, case.pdf(root), case.pdf_hash)
        archive_url = f"https://codeload.github.com/{case.repository}/zip/{case.commit}"
        _download(archive_url, case.archive(root))


@contextmanager
def snapshot(case: Case, root: Path) -> Iterator[Path]:
    """Keep source separate from exported analysis and never execute repository code."""
    prefix = f"{case.repository.split('/')[1]}-{case.commit}"
    with tempfile.TemporaryDirectory(dir=root, prefix="snapshot-") as tmp:
        with ZipFile(case.archive(root)) as bundle:
            if (
                len(bundle.filelist) > 20_000
                or sum(i.file_size for i in bundle.filelist) > 300_000_000
            ):
                raise ValueError("代码快照过大")
            for member in bundle.infolist():
                path = PurePosixPath(member.filename)
                if (
                    not path.parts
                    or path.parts[0] != prefix
                    or ".." in path.parts
                    or "\\" in member.filename
                    or ":" in member.filename
                ):
                    raise ValueError("代码快照目录与参考版本不一致")
                if not stat.S_ISLNK(member.external_attr >> 16):
                    bundle.extract(member, tmp)
        yield Path(tmp) / prefix
