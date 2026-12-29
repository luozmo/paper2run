"""Shared environments are confined to one paper and one repository revision."""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

from .dataset_storage import StorageBlocked
from .provision.windows import storage

GIB = 1024**3
# Application reserves, not a prediction of image size.
BUILD_ROOM = 8 * GIB
MIN_ROOM = 2 * GIB


class EnvironmentBlocked(StorageBlocked):
    pass


def docker_disks():
    bases = [Path(os.environ.get("LOCALAPPDATA","")) / "Docker" / "wsl"]
    for disk in storage.volumes():
        bases.append(Path(storage.folder(disk.drive,"disk")))
    settings = Path(os.environ.get("APPDATA","")) / "Docker" / "settings-store.json"
    try:
        options = json.loads(settings.read_bytes())
        for key in ("dataFolder","DataFolder","diskImageLocation","DiskImageLocation",
                    "wslEngineDataRoot","WslEngineDataRoot"):
            value = options.get(key)
            if isinstance(value,str) and re.match(r"^[a-zA-Z]:[\\/]",value):
                bases.append(Path(value))
    except (OSError,ValueError,AttributeError):
        pass
    found = set()
    for base in bases:
        if base.is_absolute():
            for path in (base,base/"disk",base/"data",base/"wsl"/"disk"):
                if any((path/name).is_file() for name in ("docker_data.vhdx","ext4.vhdx")) or (
                    path.suffix.lower()==".vhdx" and path.is_file()
                ):
                    found.add(Path(path.resolve().anchor))
    return sorted(found)


def inspect_space(workspace, disks, *, building=False):
    limits = {}
    for root in (workspace, Path(os.environ.get("TEMP","")),Path(os.environ.get("SystemRoot",""))):
        if root.is_absolute():
            limits[Path(root.anchor)] = MIN_ROOM
    for disk in disks:
        limits[disk] = BUILD_ROOM if building else MIN_ROOM
    issues = []
    for path,required in limits.items():
        try:
            free = shutil.disk_usage(path).free
        except OSError as error:
            raise EnvironmentBlocked(f"无法核对 {path.drive} 可用空间。已暂停环境准备。") from error
        if free < required:
            issues.append(f"{path.drive.rstrip(':')} 盘剩余 {free/GIB:.2f} GB，需至少 {required/GIB:g} GB")
    if issues:
        raise EnvironmentBlocked("磁盘空间不足。" + "。".join(issues) + "。请释放空间后继续，实验进度已保留。")


def build_guard(setup, workspace):
    from .provision import windows
    if os.name != "nt" or getattr(setup, "engine", None) is not windows:
        return None
    disks = docker_disks()
    if not disks:
        # Cover custom installations whose data path is not observable.
        disks = [Path(workspace.anchor)]
        binary = windows.docker_bin()
        if binary:
            disks.append(Path(Path(binary).anchor))
    inspect_space(workspace,disks,building=True)
    return lambda: inspect_space(workspace,disks)


def check_failure(result, folder):
    if result.status=="success":
        return
    message = str(result.error_summary or "")
    try:
        with (folder/"build.log").open("rb") as log:
            log.seek(max(0,log.seek(0,2)-8192))
            message += log.read().decode("utf8","replace")
    except OSError:
        pass
    if re.search(r"no space left on device|disk full|not enough space on the disk|磁盘空间不足",message,re.I):
        raise EnvironmentBlocked("Docker 存储空间不足，环境构建已暂停。请释放空间后继续。")
    if re.search(r"read-only file system|input/output error|I/O error|bus error",message,re.I):
        raise EnvironmentBlocked("Docker 无法写入实验环境，已停止构建。请检查磁盘空间和 Docker 状态后继续。")


def build_summary(workspace, batch):
    """Read only public build evidence from this experiment's own directory."""
    if not re.fullmatch(r"[0-9a-f]{32}", str(batch)):
        return None
    folder = workspace / "runs" / batch[:12] / "environment"

    def read(name):
        file = folder / name
        if file.resolve() != file.absolute() or not file.is_file() or file.stat().st_size > 128 * 1024:
            return ""
        return file.read_text(encoding="utf8")

    try:
        receipt = json.loads(read("build_result.json"))
        if not isinstance(receipt, dict):
            return None
        tag = receipt.get("image_tag")
        if not isinstance(tag, str) or not re.fullmatch(r"paper2run-[a-f0-9]{16}:latest", tag):
            return None
        record = {"tag": tag, "success": receipt.get("status") == "success"}
        duration = receipt.get("duration_seconds")
        if isinstance(duration, (float, int)) and 0 <= duration < 10**7:
            record["seconds"] = round(duration, 1)
        # Never send raw commands, build arguments, package URLs or logs to the UI.
        dockerfile = read("Dockerfile").replace("\\\n", " ")
        base = re.search(r"^FROM\s+([\w./:+@-]+)", dockerfile, re.M | re.I)
        if base:
            record["base"] = base[1]
        pins = []
        for line in dockerfile.splitlines():
            if re.match(r"^RUN\s+", line, re.I) and "pip install" in line:
                for word in line.split():
                    pin = word.strip("'\"")
                    if re.fullmatch(r"[\w.-]+==[0-9][\w.+-]*", pin) and pin not in pins:
                        pins.append(pin)
        record["pins"] = pins
        return record
    except (ValueError, OSError, RuntimeError, RecursionError):
        return None


def candidates(parent, row, inspect):
    """Only reuse a verified local image, never pull here or copy other inputs."""
    queue=parent.state.get("queue") or {}
    prior=[*queue.get("history",[]),*queue.get("rows",{}).values()]
    seen=set()
    options=[]
    for previous in reversed(prior):
        if (not row.get("revision") or previous.get("revision")!=row["revision"]
                or not previous.get("runs") or not previous.get("managed")):
            continue
        spec=previous.get("spec") or {}
        tag=spec.get("image_tag","")
        image=previous.get("image")
        if not image or image in seen or not re.fullmatch(r"paper2run-[a-f0-9]{16}:latest",tag):
            continue
        try:
            if inspect(tag)!=image:
                continue
        except (OSError,RuntimeError):
            continue
        seen.add(image)
        options.append(dict(tag=tag,image=image,experiment=spec.get("experiment_name",""),
                            folder=(previous.get("recipe") or {}).get("cwd",".")))
    return options
