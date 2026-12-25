"""Windows volume inventory and per-stage capacity accounting. No writes during preview."""

from __future__ import annotations

import ctypes
import itertools
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

GIB = 1024**3
MIB = 1024**2
PACKAGE_BYTES = 619714480
PINNED_BUILD = "249122"
PINNED_SHA = "f4466956220afa71a3faaba6ee37b695dba9ec5e26f8e59081556f107dd9f81a"
ROLES = ("program", "disk", "scratch")
FOLDERS = {"program": "Desktop", "disk": "LinuxData", "scratch": "Setup"}
# Studio reserves, not vendor requirements. System servicing and Docker installation
# are not simultaneous; expand storage estimates after measuring a real installation.
WINDOWS_HEADROOM = 2 * GIB
APPLICATION = 4 * GIB
EXTRACTION = 3 * GIB
VHD_START = 6 * GIB
EXPERIMENT_MARGIN = 4 * GIB
LABELS = {"program": "程序", "disk": "镜像与容器", "scratch": "下载与临时文件"}


@dataclass(frozen=True)
class Volume:
    drive: str
    free: int
    total: int
    fs: str
    uid: str
    reason: str = ""


def volumes():
    if os.name != "nt":
        return []
    kernel = ctypes.windll.kernel32
    mask = kernel.GetLogicalDrives()
    result = []
    for i in range(26):
        if not mask & (1 << i):
            continue
        letter = chr(65 + i) + ":"
        root = letter + "\\"
        if kernel.GetDriveTypeW(root) != 3:
            continue
        fs = ctypes.create_unicode_buffer(32)
        uid = ctypes.create_unicode_buffer(128)
        flags = ctypes.c_uint()
        if not kernel.GetVolumeInformationW(
            root, None, 0, None, None, ctypes.byref(flags), fs, len(fs)
        ):
            continue
        if not kernel.GetVolumeNameForVolumeMountPointW(root, uid, len(uid)):
            continue
        try:
            usage = shutil.disk_usage(root)
        except OSError:
            continue
        reason = ""
        if flags.value & 0x80000:
            reason = "只读卷"
        elif fs.value.upper() != "NTFS":
            reason = "自动准备仅使用本机 NTFS 卷"
        elif not os.access(root, os.W_OK):
            reason = "当前账户可能无法创建目录"
        if not any(v.uid == uid.value for v in result):
            result.append(
                Volume(letter, usage.free, usage.total, fs.value, uid.value, reason)
            )
    return result


def folder(drive, role):
    if (
        not isinstance(drive, str)
        or not re.fullmatch("[A-Z]:", drive)
        or role not in ROLES
    ):
        raise ValueError("请选择列表中的本地磁盘。")
    return str(PureWindowsPath(drive + "\\", "Paper2RunData", "Docker", FOLDERS[role]))


def _check_path(path, empty):
    try:
        if path.resolve() != path or any(
            p.is_symlink() or getattr(p, "is_junction", lambda: False)()
            for p in (path, *path.parents)
        ):
            return "目标目录包含重定向"
        closest = next(p for p in (path, *path.parents) if p.exists())
        if not closest.is_dir() or not os.access(closest, os.W_OK):
            return "目标目录不可写"
        if empty and path.exists() and next(path.iterdir(), None) is not None:
            return "已有内容，不能覆盖或迁移"
    except (OSError, StopIteration, RuntimeError):
        return "未能核对目录"
    return ""


def _budget(choice, system, vols, package, phase):
    allocations = [(system, "Windows 维护余量", WINDOWS_HEADROOM)]
    if phase == "platform":
        allocations.append((choice["scratch"], "系统组件临时工作区", GIB))
    else:
        allocations.extend(
            [
                (choice["scratch"], "安装包", package),
                (choice["scratch"], "解压与安装缓存", EXTRACTION),
                (choice["program"], "Docker Desktop", APPLICATION),
                (choice["disk"], "虚拟磁盘初始余量", VHD_START),
            ]
        )
    rows = []
    for drive, volume in vols.items():
        parts = [
            {"name": name, "bytes": amount}
            for key, name, amount in allocations
            if key == drive and amount
        ]
        if not parts:
            continue
        needed = sum(p["bytes"] for p in parts)
        rows.append(
            {
                "drive": drive,
                "free": volume.free,
                "needed": needed,
                "shortfall": max(0, needed - volume.free),
                "parts": parts,
            }
        )
    return rows


def plan(
    available,
    system,
    choice=None,
    *,
    package=PACKAGE_BYTES,
    phase="docker",
    check_paths=False,
):
    if phase not in {"platform", "docker"}:
        raise ValueError("未知的安装阶段。")
    vols = {v.drive: v for v in available}
    if system not in vols:
        raise ValueError("未能检查系统盘，请重新检测。")
    usable = [k for k, v in vols.items() if not v.reason]
    if not usable:
        raise ValueError("没有可用的本地 NTFS 卷。")

    def score(c):
        rows = _budget(c, system, vols, package, "docker")
        short = sum(r["shortfall"] for r in rows)
        sys_usage = next(r["needed"] for r in rows if r["drive"] == system)
        space = min(
            (r["free"] - r["needed"] for r in rows if r["drive"] != system), default=0
        )
        return short, sys_usage, len(set(c.values())), -space

    bad = {}
    if check_paths:
        for drive, role in itertools.product(usable, ROLES):
            issue = _check_path(Path(folder(drive, role)), role != "scratch")
            if issue:
                bad[(drive, role)] = issue

    def blocked(c):
        return sum((d, r) in bad for r, d in c.items())

    candidates = (
        dict(zip(ROLES, values)) for values in itertools.product(usable, repeat=3)
    )
    recommended = min(candidates, key=lambda c: (blocked(c), score(c)))
    selected = recommended if choice is None else choice
    if (
        not isinstance(selected, dict)
        or set(selected) != set(ROLES)
        or any(v not in usable for v in selected.values())
    ):
        raise ValueError("所选磁盘不可用。请重新检测或恢复推荐位置。")
    selected = {key: selected[key] for key in ROLES}
    paths = {k: folder(v, k) for k, v in selected.items()}
    reasons = {key: bad[(d, key)] for key, d in selected.items() if (d, key) in bad}
    platform = _budget(selected, system, vols, package, "platform")
    docker = _budget(selected, system, vols, package, "docker")
    current = platform if phase == "platform" else docker
    problems = []
    for row in current:
        if row["shortfall"]:
            diff = row["shortfall"]
            problems.append(f"{row['drive']} 还需至少 {(diff + MIB - 1) // MIB} MiB")
    for role, reason in reasons.items():
        if phase == "docker" or role == "scratch":
            problems.append(f"{LABELS[role]}目录{reason}")
    if vols[system].reason and vols[system].reason == "只读卷":
        problems.append("系统盘只读")
    return {
        "system": system,
        "phase": phase,
        "selected": selected,
        "recommended": recommended,
        "paths": paths,
        "drives": [
            {
                "drive": v.drive,
                "free": v.free,
                "total": v.total,
                "fs": v.fs,
                "reason": v.reason,
            }
            for v in available
        ],
        "platform": platform,
        "docker": docker,
        "shortage": "；".join(problems),
        "remaining": {r["drive"]: r["free"] - r["needed"] for r in docker},
        "margin": EXPERIMENT_MARGIN,
        "volume_ids": {k: vols[k].uid for k in set(selected.values()) | {system}},
    }


def scan(choice=None, *, phase="docker", cached=False):
    return plan(
        volumes(),
        os.getenv("SystemDrive", "C:").upper(),
        choice,
        package=0 if cached else PACKAGE_BYTES,
        phase=phase,
        check_paths=True,
    )


def fingerprint(layout):
    return (layout["selected"], layout["volume_ids"], layout["phase"])


def recheck(layout, *, cached=False):
    current = scan(layout["selected"], phase=layout["phase"], cached=cached)
    if fingerprint(layout) != fingerprint(current) or current["shortage"]:
        raise ValueError(current["shortage"] or "磁盘已变化，请重新确认。")
    return current


def inspection(layout, installed):
    """Only report locations observed on disk. Never move or open a user VHD."""
    actual = {}
    app = Path(layout["paths"]["program"])
    disk = Path(layout["paths"]["disk"])
    if (
        installed
        and installed.parent.resolve() == app.resolve()
        and installed.is_file()
    ):
        actual["program"] = "已核实"
    elif installed:
        actual["program"] = "位置与所选不一致"
    else:
        actual["program"] = "尚未核实"
    actual["disk"] = "等待首次启动后核实"
    for base, label in (
        (disk, "已找到虚拟磁盘"),
        (
            Path(os.getenv("LOCALAPPDATA", "")) / "Docker" / "wsl",
            "默认位置存在虚拟磁盘，需核对",
        ),
    ):
        try:
            if (
                base.is_absolute()
                and base.is_dir()
                and base.resolve() == base
                and any(
                    file.is_file()
                    for pattern in ("*.vhdx", "*/*.vhdx", "*/*/*.vhdx")
                    for file in base.glob(pattern)
                )
            ):
                actual["disk"] = label
                break
        except OSError:
            actual["disk"] = "无法核对虚拟磁盘位置"
    return actual
