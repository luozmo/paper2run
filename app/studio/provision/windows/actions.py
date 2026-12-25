"""Fixed operations, called only after the Studio service has confirmed one step."""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

import httpx

from .detect import Inventory, _local, system_dir

_DOWNLOADS = {
    arch: f"https://desktop.docker.com/win/main/{arch}/Docker%20Desktop%20Installer.exe"
    for arch in ("amd64", "arm64")
}
_LIMIT = 2 * 1024**3
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
Progress = Callable[[str], None]


class StepError(Exception):
    """Only locally authored explanations may reach the browser."""


def require_space(*, docker: bool, downloaded: bool = False) -> None:
    """Studio's working-space budgets in GiB, added when locations share a volume."""
    try:
        locations = [
            (system_dir(), "系统盘", 2),
            (
                Path(tempfile.gettempdir()),
                "临时文件夹",
                3 if docker and not downloaded else 1,
            ),
        ]
        if docker:
            locations.append((Path(os.getenv("LOCALAPPDATA", "")), "安装目录", 4))
        volumes = {}
        for path, label, budget in locations:
            if not _local(path):
                raise OSError()
            volume = path.stat().st_dev
            labels, total, _ = volumes.get(volume, ([], 0, path))
            volumes[volume] = (labels + [label], total + budget, path)
        for labels, budget, path in volumes.values():
            free = shutil.disk_usage(path).free
            if free < budget * 1024**3:
                where = "、".join(labels)
                raise StepError(
                    f"磁盘空间不足，{where}所在磁盘可用 {free // 1024**2} MB。"
                    f"本次操作需预留 {budget} GB，已停止。请腾出空间后重试。"
                )
    except OSError as exc:
        raise StepError(
            "无法确认系统盘、临时文件夹或安装目录的可用空间。请核对磁盘和权限后重试。"
        ) from exc


def _powershell(script: str, timeout: int, **extra: str) -> subprocess.CompletedProcess:
    system = system_dir()
    shell = system / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    env = {**os.environ, "PSModulePath": str(shell.parent / "Modules"), **extra}
    return subprocess.run(
        [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        check=False,
        shell=False,
        cwd=system,
        env=env,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=_NO_WINDOW,
    )


def _publisher(path: Path) -> str:
    # Never interpolate a path or user data in a PowerShell command.
    result = _powershell(
        r"""
$ErrorActionPreference = 'Stop'
$s = Microsoft.PowerShell.Security\Get-AuthenticodeSignature -LiteralPath $env:P2R_SIGNED_FILE
if ($s.Status -ne 'Valid' -or $null -eq $s.SignerCertificate) { exit 2 }
[Console]::Write($s.SignerCertificate.GetNameInfo('SimpleName', $false))
""",
        90,
        P2R_SIGNED_FILE=str(path),
    )
    return (
        result.stdout.decode("ascii", errors="replace").strip()
        if not result.returncode
        else ""
    )


@contextmanager
def _verified(path: Path, *, microsoft: bool = False):
    # Deny writes/deletion between signature verification and process creation.
    kernel = ctypes.windll.kernel32
    create = kernel.CreateFileW
    create.restype = ctypes.c_void_p
    handle = create(str(path), 0x80000000, 1, None, 3, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        raise StepError("程序文件无法读取，可能正在更新。请稍后再检查。")
    try:
        trusted = (
            {"Microsoft Windows", "Microsoft Corporation"}
            if microsoft
            else {
                "Docker Inc",
                "Docker Inc.",
                "Docker, Inc.",
                "Docker, Inc",
            }
        )
        if _publisher(path) not in trusted:
            raise StepError(
                "无法核实程序的数字签名和发布者，已停止。请检查网络与系统时间，或从官网重新获取。"
            )
        yield
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def wsl(item: Inventory, update: bool, progress: Progress) -> int:
    if not item.launcher:
        raise StepError("缺少 Windows 自带的安装工具。请更新 Windows 后重新检查。")
    exe = item.launcher
    if update:
        flags = "'--update'"
    elif item.wsl and not item.platform:
        exe = system_dir() / "dism.exe"
        flags = "'/Online','/Enable-Feature','/FeatureName:VirtualMachinePlatform','/All','/NoRestart'"
    else:
        flags = "'--install','--no-distribution'"
    progress("正在核实 Windows 自带工具的数字签名。")
    with _verified(exe, microsoft=True):
        progress("请在 Windows 弹窗中决定是否允许更改。完成后由你决定何时重启。")
        result = _powershell(
            r"""
$ErrorActionPreference = 'Stop'
try {
    $p = Microsoft.PowerShell.Management\Start-Process -FilePath $env:P2R_SYSTEM_TOOL -ArgumentList @("""
            + flags
            + r""") -Verb RunAs -WindowStyle Hidden -PassThru
    $p.WaitForExit()
    exit $p.ExitCode
} catch {
    if ($_.Exception.NativeErrorCode -eq 1223 -or $_.Exception.InnerException.NativeErrorCode -eq 1223) { exit 1223 }
    exit 1
}
""",
            1800,
            P2R_SYSTEM_TOOL=str(exe),
        )
    return result.returncode


def _download(arch: str, dest: Path, progress: Progress) -> None:
    progress("正在从 Docker 官网下载安装程序。")
    started = time.monotonic()
    try:
        with httpx.stream(
            "GET",
            _DOWNLOADS[arch],
            headers={"Accept-Encoding": "identity"},
            timeout=45,
            follow_redirects=False,
        ) as response:
            response.raise_for_status()
            length = int(response.headers.get("content-length", "0"))
            if not 0 <= length <= _LIMIT:
                raise ValueError()
            size = 0
            with dest.open("xb") as file:
                for block in response.iter_raw(chunk_size=1024**2):
                    size += len(block)
                    if size > _LIMIT or time.monotonic() - started > 1800:
                        raise ValueError()
                    file.write(block)
                    if size % (64 * 1024**2) == 0:
                        progress(f"已下载 {size // 1024**2} MB。")
            if not size or (length and size != length):
                raise ValueError()
    except (httpx.HTTPError, ValueError, OSError) as exc:
        raise StepError(
            "下载未完成。请检查网络和磁盘空间后重试，也可以从 Docker 官网安装。"
        ) from exc


def install(item: Inventory, progress: Progress) -> int:
    with tempfile.TemporaryDirectory(
        prefix="paper2run-docker-", ignore_cleanup_errors=True
    ) as folder:
        path = Path(folder) / "Docker Desktop Installer.exe"
        _download(item.arch, path, progress)
        require_space(docker=True, downloaded=True)
        progress("正在核对安装包的数字签名和发布者。")
        with _verified(path):
            progress("请按 Docker 安装窗口的提示完成操作。安装范围仅限当前用户。")
            process = subprocess.Popen(
                [str(path), "install", "--user", "--backend=wsl-2"],
                cwd=folder,
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_NO_WINDOW,
            )
        # A timeout must leave an in-progress installer alone.
        return process.wait(timeout=1800)


def start(item: Inventory, progress: Progress) -> None:
    path = item.desktop
    if not path:
        raise StepError("未找到 Docker Desktop。请重新检查。")
    progress("正在核对 Docker Desktop 的数字签名。")
    with _verified(path):
        progress("正在打开 Docker Desktop。首次使用请自行阅读并决定是否接受许可。")
        subprocess.Popen(
            [str(path)],
            cwd=path.parent,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_NO_WINDOW,
        )


def check(item: Inventory, progress: Progress) -> str:
    if not item.cli:
        raise StepError("未找到 Docker 客户端，无法检查连接。")

    def query() -> str:
        try:
            result = subprocess.run(
                [str(item.cli), "version", "--format", "{{.Server.Os}}"],
                check=False,
                cwd=item.cli.parent,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                shell=False,
                timeout=20,
                creationflags=_NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            return "unavailable"
        if not result.returncode:
            if result.stdout.strip() == b"linux":
                return "ready"
            if result.stdout.strip() == b"windows":
                return "windows"
        return "unavailable"

    progress("正在检查当前 Docker 连接。不会下载镜像或运行实验。")
    if item.windows:
        with _verified(item.cli):
            return query()
    return query()
