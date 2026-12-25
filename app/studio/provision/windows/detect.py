"""Read local system inventory without launching WSL or Docker."""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Inventory:
    windows: bool
    cli: Path | None = None
    desktop: Path | None = None
    external: bool = False
    context: tuple = ()
    invalid_cli: bool = False
    registered: bool = False
    arch: str = ""
    wsl: str = ""
    launcher: Path | None = None
    platform: bool | None = None
    restart: bool = False
    blocker: str = ""
    build: int = 0
    wsl1: bool | None = None
    hypervisor: bool | None = None


def _reg(key: str, name: str = "", *, user: bool = False):
    import winreg

    root = winreg.HKEY_CURRENT_USER if user else winreg.HKEY_LOCAL_MACHINE
    try:
        with winreg.OpenKey(
            root, key, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY
        ) as handle:
            return winreg.QueryValueEx(handle, name)[0] if name else True
    except FileNotFoundError:
        return None


def _local(path: Path) -> bool:
    # UNC paths (especially \\wsl$) and mapped drives must not be activated by a probe.
    if not path.is_absolute() or ".." in path.parts:
        return False
    if os.name == "nt":
        return (
            len(path.drive) == 2
            and ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == 3
        )
    return True


def _cli(desktop: Path | None) -> Path | None:
    name = "docker.exe" if os.name == "nt" else "docker"
    configured = os.getenv("PAPER2RUN_DOCKER_BIN", "")
    if configured and configured.lower() not in {"docker", name}:
        paths = [Path(configured)]
    else:
        paths = [Path(item.strip('"')) / name for item in os.get_exec_path() if item]
        if desktop:
            paths.append(desktop.parent / "resources" / "bin" / name)
    for path in paths:
        if path.name.lower() != name or not _local(path) or path.parent == Path.cwd():
            continue
        if path.parent.name.lower() == "windowsapps":
            continue
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None


def _desktop() -> tuple[Path | None, bool]:
    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Docker Desktop"
    registered = False
    locations = []
    for user in (True, False):
        registered |= bool(_reg(key, user=user))
        folder = _reg(key, "InstallLocation", user=user)
        if isinstance(folder, str) and folder:
            locations.append(Path(os.path.expandvars(folder.strip().strip('"'))))
        icon = _reg(key, "DisplayIcon", user=user)
        if isinstance(icon, str) and icon:
            # An icon can contain a quoted path and a resource index. Never
            # interpret arbitrary uninstall commands as application locations.
            icon = re.sub(r",\s*-?\d+\s*$", "", icon).strip().strip('"')
            path = Path(os.path.expandvars(icon))
            if path.name.casefold() == "docker desktop.exe":
                locations.append(path.parent)
    locations.extend(
        [
            Path(os.getenv("LOCALAPPDATA", "")) / "Programs" / "DockerDesktop",
            Path(os.getenv("ProgramW6432") or os.getenv("ProgramFiles", ""))
            / "Docker"
            / "Docker",
        ]
    )
    for root in locations:
        file = root / "Docker Desktop.exe"
        if _local(file) and file.is_file():
            return file, True
    return None, registered


def _adjacent_desktop(cli: Path | None) -> Path | None:
    if cli and tuple(p.lower() for p in cli.parent.parts[-2:]) == ("resources", "bin"):
        adjacent = cli.parents[2] / "Docker Desktop.exe"
        if _local(adjacent) and adjacent.is_file():
            return adjacent
    return None


def docker_bin() -> str:
    """Backend-only executable discovery, including a just-installed per-user copy."""
    try:
        path = _cli(_desktop()[0] if os.name == "nt" else None)
        return str(path) if path else ""
    except (OSError, ValueError, TypeError):
        return ""


def _context(cli: Path | None) -> tuple[bool, tuple]:
    # Only retain the context selector. Never log configuration, names or endpoints.
    name = os.getenv("DOCKER_CONTEXT", "")
    host = os.getenv("DOCKER_HOST", "")
    folder = Path(os.getenv("DOCKER_CONFIG") or Path.home() / ".docker")
    mtime = None
    if not name and not host and _local(folder):
        file = folder / "config.json"
        try:
            info = file.stat()
            mtime = info.st_mtime_ns
            if info.st_size > 1024 * 1024 or not file.is_file():
                raise ValueError()
            payload = json.loads(file.read_text(encoding="utf-8-sig"))
            name = payload.get("currentContext", "")
            if not isinstance(name, str):
                raise ValueError()  # noqa: TRY004 - malformed configuration
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError, RecursionError):
            name = "unknown"
    external = bool(
        host or name not in ("", "default", "desktop-linux", "desktop-windows")
    )
    stamp = (cli, cli.stat().st_mtime_ns if cli else None, host, name, folder, mtime)
    return external, stamp


def system_dir() -> Path:
    buf = ctypes.create_unicode_buffer(32768)
    if not 0 < ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf)) < len(buf):
        raise OSError()
    return Path(buf.value)


def _management_running() -> bool:
    # A WMI connection can activate a stopped Winmgmt service. Only query
    # status here, with SC_MANAGER_CONNECT and SERVICE_QUERY_STATUS access.
    api = ctypes.windll.advapi32
    api.OpenSCManagerW.restype = api.OpenServiceW.restype = ctypes.c_void_p
    manager = ctypes.c_void_p(api.OpenSCManagerW(None, None, 1))
    if not manager:
        return False
    try:
        service = ctypes.c_void_p(api.OpenServiceW(manager, "Winmgmt", 4))
        if not service:
            return False
        try:
            status = (ctypes.c_ulong * 7)()  # SERVICE_STATUS
            return bool(api.QueryServiceStatus(service, status)) and status[1] == 4
        finally:
            api.CloseServiceHandle(service)
    finally:
        api.CloseServiceHandle(manager)


def _powershell_features() -> tuple[str, str, str]:
    # Python versions without _wmi use only the system copy of Windows PowerShell.
    system = system_dir()
    shell = system / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    script = r"""
$ErrorActionPreference = 'Stop'
$vm = CimCmdlets\Get-CimInstance Win32_OptionalFeature -Filter "Name='VirtualMachinePlatform'" -Property InstallState
$one = CimCmdlets\Get-CimInstance Win32_OptionalFeature -Filter "Name='Microsoft-Windows-Subsystem-Linux'" -Property InstallState
$cpu = CimCmdlets\Get-CimInstance Win32_ComputerSystem -Property HypervisorPresent
[Console]::Write("$($vm.InstallState),$($one.InstallState),$($cpu.HypervisorPresent)")
"""
    result = subprocess.run(
        [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        cwd=system,
        env={**os.environ, "PSModulePath": str(shell.parent / "Modules")},
        shell=False,
        check=True,
        timeout=8,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    platform, wsl1, hypervisor = result.stdout.decode("ascii").strip().split(",")
    return platform, wsl1, hypervisor


def _cim_features() -> tuple[str, str, str]:
    try:
        import _wmi
    except ImportError:
        return _powershell_features()

    def read(field: str, source: str) -> str:
        try:
            row = _wmi.exec_query(f"SELECT {field} FROM {source}")
        except (OSError, ValueError):
            return ""
        return row[len(field) + 1 :] if row.startswith(field + "=") else ""

    return (
        read(
            "InstallState", "Win32_OptionalFeature WHERE Name='VirtualMachinePlatform'"
        ),
        read(
            "InstallState",
            "Win32_OptionalFeature WHERE Name='Microsoft-Windows-Subsystem-Linux'",
        ),
        read("HypervisorPresent", "Win32_ComputerSystem"),
    )


def _features() -> tuple[bool | None, bool | None, bool | None]:
    unknown = (None, None, None)
    try:
        if not _management_running():
            return unknown
        platform, wsl1, hypervisor = _cim_features()
    except (OSError, AttributeError, ValueError, subprocess.SubprocessError):
        return unknown
    # InstallState 3 (absent) and 4 (unknown) cannot authorize an enable action.
    states = {"1": True, "2": False}
    flags = {"0": False, "False": False, "1": True, "-1": True, "True": True}
    return states.get(platform), states.get(wsl1), flags.get(hypervisor)


def _store_wsl() -> str:
    # Read the registered package names for this user, without activating the app.
    family = "MicrosoftCorporationII.WindowsSubsystemForLinux_8wekyb3d8bbwe"
    get = ctypes.windll.kernel32.GetPackagesByPackageFamily
    count, length = ctypes.c_uint(), ctypes.c_uint()
    args = (family, ctypes.byref(count))
    code = get(*args, None, ctypes.byref(length), None)
    if code == 0 and not count.value:
        return ""
    if code != 122:  # ERROR_INSUFFICIENT_BUFFER
        return "unknown"
    names = (ctypes.c_wchar_p * count.value)()
    buf = ctypes.create_unicode_buffer(length.value)
    if get(*args, names, ctypes.byref(length), buf) != 0:
        return "unknown"
    versions = {
        match.group(1)
        for name in names
        if name and (match := re.search(r"_(\d+\.\d+\.\d+\.\d+)_", name))
    }
    return versions.pop() if len(versions) == 1 else "unknown"


def _wsl_version(msi: object, store: str) -> tuple[str, str]:
    versions = set()
    for value in (msi, store):
        if value is None or value == "":
            continue
        if not isinstance(value, str) or not re.fullmatch(
            r"[0-9]{1,5}(\.[0-9]{1,5}){2,3}", value
        ):
            return (
                "unknown",
                "无法核实 WSL 版本。请在 Windows 设置的应用列表中核对 WSL 后重新检查。",
            )
        versions.add(value if value.count(".") == 3 else value + ".0")
    if len(versions) > 1:
        return (
            "unknown",
            "WSL 安装记录的版本不一致。请先在 Windows 设置中核对 WSL，完成待处理的更新后重新检查。",
        )
    return (versions.pop() if versions else ""), ""


def _windows() -> dict:
    kernel = ctypes.windll.kernel32
    system_info = ctypes.create_string_buffer(64)
    kernel.GetNativeSystemInfo(system_info)
    arch = {9: "amd64", 12: "arm64"}.get(
        ctypes.c_ushort.from_buffer(system_info).value, ""
    )
    version = sys.getwindowsversion()
    ram_kb = ctypes.c_ulonglong()
    kernel.GetPhysicallyInstalledSystemMemory(ctypes.byref(ram_kb))
    services = "SYSTEM\\CurrentControlSet\\Services\\"
    cbs = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending"
    launcher = system_dir() / "wsl.exe"
    msi = _reg(r"SOFTWARE\Microsoft\Windows\CurrentVersion\Lxss\MSI", "Version")
    wsl, version_issue = _wsl_version(msi, _store_wsl())
    if not wsl and (_reg(services + "WslService") or _reg(services + "LxssManager")):
        wsl = "unknown"
        version_issue = "仅找到 WSL 服务记录。请在 Windows 设置的应用列表中核对 WSL 版本后重新检查。"
    platform, wsl1, hypervisor = _features()
    blocker = ""
    if not arch or sys.maxsize <= 2**32 or version.product_type != 1:
        blocker = "自动安装需要 64 位 Windows 桌面系统和 64 位工作台。已配置的 Docker 仍可单独检查。"
    elif version.build != 19045 and version.build < 22631:
        blocker = "当前 Windows 版本较早。请先查看 Docker 的系统要求并更新 Windows。"
    elif ram_kb.value and ram_kb.value < 8 * 1024**2:
        blocker = (
            "本机内存少于 Docker Desktop 要求的 8 GB。可以改用已配置的其他实验电脑。"
        )
    elif platform is None:
        blocker = "无法确认虚拟机平台的状态。请在“启用或关闭 Windows 功能”中查看“虚拟机平台”，再重新检查。"
    elif version_issue:
        blocker = version_issue
    elif platform and hypervisor is False:
        blocker = "虚拟机平台已启用，但 Windows 未检测到虚拟机监控程序。若刚启用平台，请保存工作并手动重启后重新检查。若仍未运行，请联系管理员。"
    elif (
        not hypervisor
        and not (wsl and platform is False)
        and not kernel.IsProcessorFeaturePresent(21)  # PF_VIRT_FIRMWARE_ENABLED
    ):
        blocker = "无法确认电脑已启用虚拟化。请在任务管理器的“性能 → CPU”中查看“虚拟化”，必要时请管理员协助。"
    elif _reg(services + "LanmanServer", "Start") != 2:
        blocker = "Docker 需要 Windows 的 Server 服务自动启动。请联系管理员核对，工作台不会更改这项设置。"
    return {
        "arch": arch,
        "build": version.build,
        "wsl": str(wsl),
        "wsl1": wsl1,
        "launcher": launcher if launcher.is_file() else None,
        "platform": platform,
        "hypervisor": hypervisor,
        "restart": bool(_reg(cbs)),
        "blocker": blocker,
    }


def inventory() -> Inventory:
    windows = os.name == "nt"
    desktop, registered = _desktop() if windows else (None, False)
    cli = _cli(desktop)
    external, context = _context(cli)
    if windows and (adjacent := _adjacent_desktop(cli)):
        # Respect an explicitly selected CLI even with an older registered copy.
        desktop = adjacent
        registered = True
    return Inventory(
        windows,
        cli=cli,
        desktop=desktop,
        external=external,
        context=context,
        registered=registered,
        invalid_cli=bool(os.getenv("PAPER2RUN_DOCKER_BIN") and not cli),
        **(_windows() if windows else {}),
    )
