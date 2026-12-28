"""Host-selected, per-experiment storage for public files."""

import errno
import hashlib
import shutil
from pathlib import Path

from .jobs import save_json
from .provision.windows import storage

RESERVE = 2 * 1024**3


class StorageBlocked(RuntimeError):
    """Stop the queue before requesting further model work."""


def alternatives():
    disks = sorted(storage.volumes(), key=lambda disk: disk.free, reverse=True)
    return [
        Path(disk.drive + "\\") / "Paper2RunData" / "Datasets"
        for disk in disks
        if not disk.reason
    ]


def room(root):
    return shutil.disk_usage(root).free - RESERVE


def check_location(path):
    if path.resolve() != path or any(
        p.is_symlink() or getattr(p, "is_junction", lambda: False)()
        for p in (path, *path.parents)
    ):
        raise StorageBlocked("实验数据目录已被重定向，请恢复原目录后继续。")


class DatasetStore:
    def __init__(self, workspace, progress):
        self.progress = progress
        self.local = workspace / "dataset" / "public"
        self.marker = self.local.parent / "location.json"
        self.key = hashlib.sha256(str(workspace).encode()).hexdigest()[:24]
        check_location(self.local)
        self.root = self.local
        if self.marker.exists():
            import json

            check_location(self.marker)
            location = json.loads(self.marker.read_bytes())
            for base in alternatives():
                path = base / self.key
                if location == str(path):
                    check_location(path)
                    if path.is_dir():
                        self.root = path
                        return
            raise StorageBlocked("找不到之前保存数据的本机磁盘。请确认磁盘可用后继续。")
        try:
            self.local.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise StorageBlocked(
                "无法写入实验目录，请检查本机磁盘空间和写入权限。"
            ) from exc

    def select(self, required, check, excluded=()):
        required = max(1, required)
        try:
            if self.root not in excluded and room(self.root) >= required:
                return
        except OSError:
            pass
        files = list(self.root.iterdir())
        if any(p.is_symlink() or not p.is_file() for p in files):
            raise StorageBlocked("已有数据目录中包含无法安全迁移的内容，已保留原文件。")
        total = required + sum(p.stat().st_size for p in files)
        for base in alternatives():
            target = base / self.key
            if target == self.root or target in excluded:
                continue
            if target.drive and target.drive == self.root.drive:
                continue
            check()
            try:
                check_location(base)
                if room(next(p for p in (base, *base.parents) if p.exists())) < total:
                    continue
                base.mkdir(parents=True, exist_ok=True)
                check_location(base)
                # Never merge another directory into the set of trusted inputs.
                if target.exists():
                    continue
                import tempfile

                with tempfile.TemporaryDirectory(dir=base) as tmp:
                    staging = Path(tmp) / "files"
                    staging.mkdir()
                    for src in files:
                        check()
                        shutil.copyfile(src, staging / src.name)
                    check()
                    staging.rename(target)
                save_json(self.marker, str(target))
            except (OSError, StorageBlocked):
                continue
            self.root = target
            self.progress(
                f"原磁盘空间不足，实验数据已改存到 {target.drive or '其他本机磁盘'}。"
            )
            return
        raise StorageBlocked(
            "没有可用的本机磁盘能保存实验数据。请腾出空间或检查写入权限后继续，"
            "下载后需保留至少 2 GB 可用空间。已暂停 AI 调用。"
        )


def disk_error(exc):
    return exc.errno in {
        errno.ENOSPC,
        getattr(errno, "EDQUOT", -1),
        errno.EACCES,
        errno.EROFS,
    } or getattr(exc, "winerror", None) in {39, 112}
