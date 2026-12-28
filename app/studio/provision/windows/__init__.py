"""Windows setup. Only the service may call perform(), after confirming this action."""

from __future__ import annotations

import re
import subprocess
import threading
import time
from pathlib import Path

from . import actions, storage
from .detect import Inventory, docker_bin, inventory

__all__ = ["check_local", "ensure_local", "docker_bin", "perform", "probe"]

_DOCKER = "https://docs.docker.com/desktop/setup/install/windows-install/"
_WSL = "https://learn.microsoft.com/zh-cn/windows/wsl/install"
_ENGINE = "https://docs.docker.com/engine/manage-resources/contexts/"
_ACTIONS = {
    "install_wsl": (
        "启用 Windows 运行组件",
        (
            "将申请管理员权限，通过 Windows 启用虚拟机平台，必要时安装微软的 WSL。"
            "不会安装 Ubuntu 或自动重启。请先保存工作，系统可能要求你稍后重启。"
        ),
    ),
    "update_wsl": (
        "更新 Windows 运行组件",
        "将申请管理员权限，通过微软更新 WSL。请先保存工作，完成后可能需要你手动重启。",
    ),
    "install_docker": (
        "安装 Docker Desktop",
        (
            "将从 Docker 官网下载安装包并核对数字签名，使用全用户安装以指定程序和虚拟磁盘位置，需管理员权限。"
            "首次使用时需自行决定是否接受许可，部分用途可能需要付费。工作台不会代为同意或购买。"
        ),
    ),
    "start_docker": (
        "打开 Docker Desktop",
        (
            "将打开已安装的 Docker Desktop，可能启动后台服务。请在弹窗中自行决定是否接受许可。"
            "工作台不会代为同意或购买。"
        ),
    ),
    "check_docker": (
        "检查 Docker 连接",
        "将通过现有 Docker 配置查询服务类型，可能连接其他电脑。不会下载镜像、上传论文或运行实验。",
    ),
}
_REBOOT = "请先保存工作，方便时手动重启电脑，再打开工作台重新检查。"
_LOCK = threading.Lock()
_last: tuple[tuple, float, str] | None = None
_restart_required = False


def _engine(item: Inventory) -> str:
    last = _last
    if last and last[0] == item.context and last[1] > time.monotonic() and item.cli:
        return last[2]
    return "unknown"


def _version(item: Inventory) -> tuple[int, ...]:
    if re.fullmatch(r"\d{1,5}(\.\d{1,5}){2,3}", item.wsl):
        return tuple(map(int, item.wsl.split(".")))
    return ()


def _plan(item: Inventory) -> dict:
    engine = _engine(item)

    def state(status: str, message: str, action: str = "", url: str = _DOCKER) -> dict:
        label, detail = _ACTIONS.get(action, ("", ""))
        return {
            "supported": item.windows or bool(item.cli),
            "status": status,
            "message": message,
            "action": action,
            "label": label,
            "detail": detail,
            "url": url,
            "ready": status == "ready",
            "engine": "unknown" if engine == "installed" else engine,
            "cli": bool(item.cli),
            "wsl": item.wsl
            if _version(item)
            else ("unknown" if item.wsl else "missing"),
            "docker": "desktop" if item.desktop else "cli" if item.cli else "missing",
            "restart_required": status == "restart",
            "platform": item.platform,
            "hypervisor": item.hypervisor,
            "build": item.build,
            "arch": item.arch,
            "older_windows": item.build == 19045,
        }

    if engine == "ready":
        return state(
            "ready", "刚刚已连接到可运行 Linux 实验的 Docker。", "check_docker"
        )
    if item.invalid_cli:
        return state(
            "bad_path",
            "原来指定的 Docker 程序已找不到。请核对工作台的 Docker 位置后重新打开。",
        )
    if engine == "windows":
        return state(
            "wrong_engine",
            "当前 Docker 运行 Windows 容器。请切换到 Linux 容器后再检查。",
            "check_docker",
        )
    if item.cli and (item.external or not item.windows or engine == "unknown"):
        note = (
            "检测到现有 Docker 配置，可能连接其他电脑。"
            if item.external
            else "已找到 Docker，尚未验证能否运行实验。"
        )
        if engine == "unavailable":
            note = "暂时连不上现有 Docker。请确认服务已启动、网络可用，再检查连接。"
        return state(
            "check", note, "check_docker", _ENGINE if item.external else _DOCKER
        )
    if item.external:
        return state(
            "need_cli",
            "已检测到其他 Docker 连接设置。请先准备 Docker 客户端，再打开工作台。",
            url=_ENGINE,
        )
    if not item.windows:
        return state(
            "unsupported",
            "自动安装仅适用于 Windows。其他系统可以先安装 Docker，再重新检查。",
            url="https://docs.docker.com/get-started/get-docker/",
        )
    if (item.registered and not item.desktop) or (item.desktop and not item.cli):
        return state(
            "incomplete",
            "已找到 Docker Desktop 的安装记录，但组件不完整。请从官网修复安装后重试。",
        )
    if item.restart or _restart_required:
        return state("restart", "Windows 有待完成的更改。" + _REBOOT)
    if item.platform and item.hypervisor is False:
        return state(
            "hypervisor",
            "虚拟机平台已启用，监控程序还未运行。请先保存工作，重启后复查。若仍不可用，请联系管理员核对启动策略。",
            url=_WSL,
        )
    if item.desktop and engine == "installed":
        return state(
            "start", "安装完成。请打开 Docker Desktop 完成首次设置。", "start_docker"
        )
    if item.desktop and not item.wsl:
        return state(
            "start",
            "未连上 Docker。可以先打开本机已有的 Docker Desktop。",
            "start_docker",
        )
    if item.blocker:
        if item.desktop:
            return state(
                "start",
                "未连上 Docker。可以先打开本机已有的 Docker Desktop。",
                "start_docker",
            )
        return state("blocked", item.blocker)
    if not item.wsl or not item.platform or _version(item) < (2, 1, 5):
        if not item.launcher:
            return state(
                "missing_tool",
                "Windows 缺少安装组件。请先更新系统并查看微软的安装说明。",
                url=_WSL,
            )
        if not item.wsl or not item.platform:
            return state(
                "need_wsl",
                "需要启用 Windows 运行组件，才能在本机准备实验。",
                "install_wsl",
                _WSL,
            )
        return state(
            "old_wsl",
            "Windows 运行组件需要更新，Docker 要求 WSL 2.1.5 或更新版本。",
            "update_wsl",
            _WSL,
        )
    if item.desktop:
        return state(
            "start",
            "未连上 Docker。请打开 Docker Desktop 并等待启动完成。",
            "start_docker",
        )
    return state(
        "need_docker",
        "Windows 运行组件已找到，还需安装 Docker Desktop 来运行实验。",
        "install_docker",
    )


def probe() -> dict:
    """Read-only Windows inventory, no installation or activation."""
    try:
        return _plan(inventory())
    except (OSError, ValueError, AttributeError, TypeError):
        snapshot = _plan(Inventory(windows=False))
        snapshot.update(
            status="unknown", message="暂时读不到本机安装信息。请稍后重新检查。"
        )
        return snapshot


def check_local(progress: actions.Progress) -> bool:
    """Probe only, without activating Desktop."""
    return not ensure_local(progress)


def ensure_local(progress: actions.Progress, *, check_cancel=None) -> str:
    """Return an empty message on success. Only an active run supplies check_cancel."""
    global _last
    if not _LOCK.acquire(blocking=False):
        return "本机正在准备运行环境，请稍后继续。"
    try:
        item = inventory()
        if not actions.local_endpoint(item):
            return "无法确认连接的是本机 Docker。请在设置中检查运行环境。"
        if check_cancel:
            check_cancel()
        status = actions.check(item, progress)
        _last = (item.context, time.monotonic() + 120, status)
        if status == "unavailable" and check_cancel:
            plan = _plan(item)
            if not item.windows or not item.desktop or plan["action"] != "start_docker":
                return plan["message"]
            check_cancel()
            actions.start(item, progress)
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                check_cancel()
                time.sleep(1)
                check_cancel()
                # Desktop can switch contexts during startup. Never follow a remote one.
                current = inventory()
                if current.cli != item.cli or not actions.local_endpoint(current):
                    return "启动期间 Docker 连接发生变化，请在设置中检查本机运行环境。"
                check_cancel()
                status = actions.check(current, lambda _: None, timeout=3)
                _last = (current.context, time.monotonic() + 120, status)
                if status != "unavailable":
                    break
            else:
                return "等待了 2 分钟，Docker 仍未就绪。请打开 Docker Desktop 查看启动提示。"
        if status == "windows":
            return "请将 Docker Desktop 切换到 Linux 容器后继续。"
        return "" if status == "ready" else "暂时无法连接 Docker，请在设置中检查运行环境。"
    except actions.StepError as exc:
        return str(exc) or "无法验证本机 Docker，请检查安装。"
    except (OSError, ValueError, subprocess.SubprocessError):
        return "无法打开或连接 Docker Desktop。请检查它能否正常启动。"
    finally:
        _LOCK.release()


def _result(status: str, message: str, ok: bool = False) -> dict:
    return {
        "ok": ok,
        "status": status,
        "message": message,
        "restart_required": status == "restart",
        "ready": status == "ready",
    }


def _perform(
    item: Inventory, action: str, progress: actions.Progress, layout=None
) -> dict:
    global _last, _restart_required
    if _plan(item)["action"] != action:
        return _result("changed", "当前需要的步骤已变化。请重新检查后确认。")
    _last = None
    if action == "check_docker":
        engine = actions.check(item, progress)
        _last = (item.context, time.monotonic() + 120, engine)
        if engine == "ready":
            return _result("ready", "已连接到可运行 Linux 实验的 Docker。", True)
        if engine == "windows":
            return _result("wrong_engine", "请将 Docker 切换到 Linux 容器后再检查。")
        return _result(
            "unavailable",
            "暂时无法连接 Docker。请确认服务已启动并完成首次设置，再检查连接。",
        )
    if action == "start_docker":
        actions.start(item, progress)
        return _result(
            "starting",
            "已请求打开 Docker Desktop。请完成首次设置，等待启动后再检查连接。",
            True,
        )
    progress("正在检查系统盘和临时文件夹的可用空间。")
    if layout:
        current = storage.recheck(layout, cached=bool(layout.get("package_ready")))
        current["package_ready"] = layout.get("package_ready", False)
        current["alternate"] = layout.get("alternate", False)
        if action == "install_docker":
            code = actions.install_planned(item, progress, current)
        else:
            scratch = Path(current["paths"]["scratch"]) / "Windows"
            scratch.mkdir(parents=True, exist_ok=True)
            if scratch.resolve() != scratch:
                raise actions.StepError("临时工作区位置改变，请重新选择。")
            code = actions.wsl(item, action == "update_wsl", progress, scratch=scratch)
    elif action == "install_docker":
        actions.require_space(docker=True)
        code = actions.install(item, progress)
    else:
        actions.require_space(docker=False)
        code = actions.wsl(item, action == "update_wsl", progress)
    if code in (1223, 1602, 0x800704C7):
        return _result("cancelled", "系统操作已取消。可以稍后重新检查并继续。")
    if code in (60001, 1460):
        return _result(
            "authorization_incomplete",
            f"未能确认安装程序启动（{code}）。若管理员窗口已关闭，请在电脑前重试；如安装器已打开，请先查看该窗口。",
        )
    if code not in (0, 3010):
        return _result(
            "failed",
            f"安装未成功（退出码 {code}）。请检查安装窗口、磁盘和管理员权限，再重新检查。",
        )
    after = inventory()
    if (
        code == 3010
        or after.restart
        or (not item.platform and after.platform and after.hypervisor is False)
    ):
        _restart_required = True
        return _result("restart", "系统已接受更改。" + _REBOOT, True)
    if action == "install_docker":
        if after.desktop and after.cli:
            if (
                layout
                and after.desktop.parent.resolve()
                != Path(layout["paths"]["program"]).resolve()
            ):
                return _result(
                    "unverified",
                    "找到了 Docker，但程序实际位置与选定位置不一致。请核对后再启动。",
                )
            _last = (after.context, time.monotonic() + 900, "installed")
            return _result(
                "installed",
                "已找到 Docker Desktop 和客户端。请打开它并完成首次设置。",
                True,
            )
    elif after.blocker:
        return _result("unverified", after.blocker)
    elif _version(after) >= (2, 1, 5) and after.platform:
        return _result("installed", "已找到 Windows 运行组件，可以继续准备实验。", True)
    elif after.platform and not item.platform and after.wsl:
        return _result("installed", "已找到虚拟机平台。请重新检查剩余组件。", True)
    return _result(
        "unverified",
        "安装程序已结束，暂时无法确认结果。请按系统提示完成设置，再重新检查。",
    )


def perform(action: str, progress: actions.Progress, *, layout=None) -> dict:
    """Perform one allowlisted, currently applicable step. Caller owns user confirmation."""
    if not isinstance(action, str) or action not in _ACTIONS:
        return _result("invalid", "不支持这个操作。请重新检查。")
    if not _LOCK.acquire(blocking=False):
        return _result("busy", "已有一项操作正在进行，请等待它结束。")
    try:
        return _perform(inventory(), action, progress, layout)
    except actions.StepError as exc:
        return _result("failed", str(exc))
    except subprocess.TimeoutExpired:
        return _result(
            "timeout", "等待超时。请先查看系统或 Docker 窗口，确认操作结束后再检查。"
        )
    except (OSError, ValueError, AttributeError, TypeError, subprocess.SubprocessError):
        return _result("failed", "操作未能完成。请查看系统窗口和权限，再检查当前状态。")
    finally:
        _LOCK.release()
