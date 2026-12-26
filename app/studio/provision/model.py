"""Model setup for the local Studio. Only fixed public status leaves this module."""

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

import httpx

from app import config

from .model_support import diagnosis, runtime
from .model_support.runtime import SetupError

_LOCK = threading.Lock()
_DIALOG = Path(__file__).parent / "model_support" / "configure.ps1"


def _root() -> Path:
    local = os.getenv("LOCALAPPDATA") if os.name == "nt" else None
    base = Path(local) if local else Path.home() / ".local" / "share"
    root = base / "Paper2Run" / "Studio" / "model"
    if not root.is_absolute() or root.resolve().is_relative_to(config.PROJECT_ROOT):
        raise SetupError("应用数据目录不可用，请检查本机用户配置。")
    if root.resolve() != root:
        raise SetupError("应用数据目录包含重定向，请使用本机用户的私有目录。")
    return root


def _has_file(home: Path) -> bool:
    try:
        path = home / ".credentials.yaml"
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _portable() -> Path:
    return config.ARTIFACTS_DIR / "model-runtime"


def _select() -> tuple[runtime.Runtime, str, str]:
    """Use an existing compatible installation, even if another pointer is stale."""
    candidates = (
        runtime.active(_root()),
        runtime.active(_portable()),
        runtime.Runtime(config.NODE_BIN, config.DSH_BIN),
    )
    first = None
    for candidate in candidates:
        if candidate is None:
            continue
        node, dsh = runtime.versions(candidate)
        if runtime.compatible(node, dsh):
            return candidate, node, dsh
        if first is None or (not first[1] and node):
            first = (candidate, node, dsh)
    assert first is not None
    return first


def _home() -> Path:
    home = _root() / "home"
    if not _has_file(home) and _has_file(config.DSH_HOME):
        home = config.DSH_HOME
    return home


def agent_kwargs() -> dict[str, Path]:
    """Pass to PaperAnalysisAgent at creation, including immediately after setup."""
    selected, _, _ = _select()
    return {"node_bin": selected.node, "dsh_bin": selected.dsh, "dsh_home": _home()}


def _storage(installed: bool, supported: bool) -> tuple[str, str]:
    if installed:
        return "existing", "已检测到兼容的运行环境，无需重复安装。"
    if not supported:
        return "none", "自动安装需要 64 位 Windows 和 Windows PowerShell。"
    private_dir, portable_dir = _root(), _portable()
    private_free = runtime.available(private_dir)
    # Keep space for Windows servicing when the app can use a different volume.
    separate = private_dir.drive.casefold() != portable_dir.drive.casefold()
    app_free = runtime.available(portable_dir) if separate else 0
    if separate and app_free >= runtime.MIN_FREE and (
        private_free < 2 * runtime.MIN_FREE or app_free > private_free
    ):
        return "portable", (
            f"为保留系统盘空间，运行组件将安装到应用所在磁盘 {portable_dir.drive}，需预留 2 GiB。"
            "密钥仍保存在当前 Windows 账户的私有目录。"
        )
    if private_free >= runtime.MIN_FREE:
        return "private", "运行组件将安装到当前账户的本地应用目录，需预留 2 GiB。"
    if runtime.available(_portable()) >= runtime.MIN_FREE:
        return "portable", (
            "账户目录空间不足或不可写，运行组件将安装到应用所在磁盘，需预留 2 GiB。"
            "密钥仍保存在当前 Windows 账户的私有目录。"
        )
    return "none", (
        "暂无可用安装位置。请在账户目录或应用所在磁盘预留至少 2 GiB，"
        "并确认有写入权限后重新检查。"
    )


def _status() -> dict:
    _, node, dsh = _select()
    installed = runtime.compatible(node, dsh)
    credentials = _has_file(_home())
    private = diagnosis.is_private(_root() / "home")
    supported = os.name == "nt" and runtime.powershell().is_file()
    can_install = supported and bool(runtime.architecture())
    location, note = _storage(installed, can_install)
    actions = []
    if location in ("private", "portable"):
        actions.append("install")
    if supported and config.DSH_PROVIDER == "deepseek-official":
        actions.append("configure")
    actions.append("verify")
    if installed and credentials:
        status = "ready"
        summary = "本机运行环境正常，已检测到凭据文件。未联网验证密钥。"
    elif not installed:
        status = "missing" if can_install else "unsupported"
        summary = (
            "需要安装或修复应用专用的 Node.js 和 DSH。"
            if "install" in actions
            else note
        )
    else:
        status = "needs_credentials"
        summary = (
            "运行环境已就绪，请在本机窗口中配置 DeepSeek API Key。"
            if "configure" in actions
            else "请在本机 DSH 配置目录中完成凭据配置。"
        )
    return {
        "ready": status == "ready",
        "runtime_ready": installed,
        "credentials_ready": credentials,
        "diagnosis_ready": private and config.DSH_PROVIDER == "deepseek-official",
        "status": status,
        "summary": summary,
        "node_version": node,
        "dsh_version": dsh,
        "install_note": note,
        "install_location": location,
        "install_blocked": location == "none",
        "actions": actions,
    }


def probe() -> dict:
    """Offline only. Do not parse stored credentials or start an SDK session."""
    try:
        return _status()
    except (OSError, RuntimeError, ValueError, SetupError):
        return {
            "ready": False,
            "runtime_ready": False,
            "credentials_ready": False,
            "diagnosis_ready": False,
            "status": "error",
            "node_version": "",
            "dsh_version": "",
            "summary": "本机环境检查失败，请检查用户目录权限后重试。",
            "install_note": "请检查用户目录权限后重试。",
            "install_location": "none",
            "install_blocked": True,
            "actions": ["verify"],
        }


def _configure(progress: Callable[[str], None]) -> None:
    root = _root()
    root.mkdir(parents=True, exist_ok=True)
    home = root / "home"
    if home.resolve() != home:
        raise SetupError("本机配置目录发生重定向，已停止保存。")
    progress("请在 Windows 本机窗口中输入并保存 API Key。网页不会接收输入内容。")
    with tempfile.TemporaryDirectory(dir=root, prefix="dialog-") as temp:
        code = runtime.run_script(
            _DIALOG, [str(home)], Path(temp), Path(temp), timeout=600
        )
    if code == 2:
        raise SetupError("已取消密钥配置，原有配置保持不变。")
    if code or not diagnosis.is_private(home):
        raise SetupError("未能保存凭据。请检查 Windows 桌面会话和本机目录权限后重试。")


def perform(action: str, progress: Callable[[str], None]) -> dict:
    """Perform one allowlisted setup operation without accepting paths or secrets."""
    if action not in ("install", "configure", "verify"):
        raise ValueError("未知的模型配置操作。")
    if not _LOCK.acquire(blocking=False):
        return dict(probe(), ok=False, message="已有配置操作正在执行，请稍后重试。")
    try:
        if action == "verify":
            progress("离线检查 Node.js、DSH 版本和凭据文件状态。")
        state = probe()
        if action == "verify":
            return dict(state, ok=state["ready"], message=state["summary"])
        if action == "install" and state["runtime_ready"]:
            return dict(state, ok=True, message="已检测到兼容版本，无需重新安装。")
        if action == "install" and state["install_blocked"]:
            raise SetupError(state["install_note"])
        if action not in state["actions"]:
            raise SetupError("当前平台或模型提供方不支持此操作。")
        if action == "install":
            target = _portable() if state["install_location"] == "portable" else _root()
            progress(state["install_note"])
            runtime.install(target, progress)
        else:
            _configure(progress)
        state = probe()
        ok = state["runtime_ready"] if action == "install" else state["diagnosis_ready"]
        return dict(state, ok=ok, message=state["summary"])
    except SetupError as error:
        message = str(error)
    except subprocess.TimeoutExpired:
        message = "本机配置操作超时，请检查网络或本机窗口后重试。"
    except httpx.HTTPError:
        message = "无法下载官方运行环境，请检查网络后重试。"
    except Exception:  # noqa: BLE001 - do not forward sensitive tool output
        message = "本机配置未完成，请检查磁盘空间和用户目录权限后重试。"
    finally:
        _LOCK.release()
    return dict(probe(), ok=False, message=message)


def diagnose(facts: dict) -> str:
    """One paid, tool-free request. Caller must obtain explicit consent each time."""
    return diagnosis.request(_root() / "home", facts)
