"""Fixed operations, called only after the Studio service has confirmed one step."""

from __future__ import annotations

import ctypes
import hashlib
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

import httpx

from . import storage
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


def _powershell(
    script: str, timeout: int, *, on_start=None, **extra: str
) -> subprocess.CompletedProcess:
    system = system_dir()
    shell = system / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    env = {**os.environ, "PSModulePath": str(shell.parent / "Modules"), **extra}
    args = [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script]
    if on_start is not None:
        # Wait for Start-Process to return an actual installer handle after elevation.
        with tempfile.TemporaryDirectory(
            dir=extra["P2R_WORK"], prefix="launch-"
        ) as work:
            marker = Path(work) / "started"
            env["P2R_LAUNCHED"] = str(marker)
            started = False
            deadline = time.monotonic() + timeout
            with subprocess.Popen(
                args,
                shell=False,
                cwd=system,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_NO_WINDOW,
            ) as process:
                while process.poll() is None:
                    if not started and marker.exists():
                        started = True
                        on_start()
                    if time.monotonic() >= deadline:
                        # Stop only our waiter; never terminate an elevated installer.
                        process.kill()
                        raise subprocess.TimeoutExpired(args, timeout)
                    time.sleep(0.3)
                if not started and marker.exists():
                    on_start()
                return subprocess.CompletedProcess(args, process.returncode)
    return subprocess.run(
        args,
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


def wsl(
    item: Inventory, update: bool, progress: Progress, *, scratch: Path | None = None
) -> int:
    if not item.launcher:
        raise StepError("缺少 Windows 自带的安装工具。请更新 Windows 后重新检查。")
    exe = item.launcher
    if update:
        flags = "'--update'"
    elif item.wsl and not item.platform:
        exe = system_dir() / "dism.exe"
        flags = "'/Online','/Enable-Feature','/FeatureName:VirtualMachinePlatform','/All','/NoRestart'"
        if scratch:
            flags += ",('/ScratchDir:'+$env:P2R_WORK)"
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
            **(
                {"P2R_WORK": str(scratch), "TMP": str(scratch), "TEMP": str(scratch)}
                if scratch
                else {}
            ),
        )
    return result.returncode


def _download(arch: str, dest: Path, progress: Progress, *, url=None) -> None:
    progress("正在从 Docker 官网下载安装程序。")
    started = time.monotonic()
    try:
        with httpx.stream(
            "GET",
            url or _DOWNLOADS[arch],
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


def _matches(path: Path) -> bool:
    if (
        path.resolve() != path
        or not path.is_file()
        or path.stat().st_size != storage.PACKAGE_BYTES
    ):
        return False
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest() == storage.PINNED_SHA


def cache_file(layout):
    slot = storage.PINNED_BUILD + ("-alternate" if layout.get("alternate") else "")
    return Path(layout["paths"]["scratch"]) / slot / "Docker Desktop Installer.exe"


def import_package(layout, stream, length):
    if length != storage.PACKAGE_BYTES:
        raise ValueError("请选择 Docker Desktop 4.103.0 官方 Windows x64 安装包。")
    target = cache_file(layout)
    if target.resolve() != target:
        raise ValueError("文件夹含重定向，请重新选择临时盘。")
    if target.exists():
        raise ValueError("此位置已有安装包，请重新检查或改用其他盘。")
    if layout["selected"]["scratch"] == layout["system"] and layout["shortage"]:
        raise ValueError("系统盘空间不足，请改用其他临时盘。")
    target.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(target.parent).free < length + storage.GIB:
        raise ValueError("临时盘可用空间不足。")
    with tempfile.TemporaryDirectory(dir=target.parent, prefix="import-") as folder:
        temp = Path(folder) / target.name
        digest = hashlib.sha256()
        left = length
        with temp.open("xb") as staging:
            while left:
                chunk = stream.read(min(left, 1024 * 1024))
                if not chunk:
                    raise ValueError("文件传输中断，请重新选择。")
                staging.write(chunk)
                digest.update(chunk)
                left -= len(chunk)
        if digest.hexdigest() != storage.PINNED_SHA:
            raise ValueError("与官方文件校验值不一致，未加入安装缓存。")
        with _verified(temp):
            if not _matches(temp):
                raise ValueError("文件已改变，未加入安装缓存。")
        temp.rename(target)
    return target


def _source(item, base, progress, *, alternate=False):
    pinned = item.arch == "amd64"
    dest = (
        base
        / (
            storage.PINNED_BUILD + ("-alternate" if alternate else "")
            if pinned
            else "arm64"
        )
        / "Docker Desktop Installer.exe"
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        if not pinned or _matches(dest):
            progress("已匹配本地安装包，准备核验数字签名。")
            return dest
        raise StepError("安装包校验不符，未运行。请改选临时盘或核对已有文件。")
    for attempt in range(2):
        if shutil.disk_usage(base).free < storage.PACKAGE_BYTES + storage.GIB:
            raise StepError("临时工作区可用空间不足，未继续下载。")
        try:
            with tempfile.TemporaryDirectory(dir=base, prefix="download-") as folder:
                candidate = Path(folder) / dest.name
                _download(
                    item.arch,
                    candidate,
                    progress,
                    url=_DOWNLOADS[item.arch].replace(
                        "/Docker%", f"/{storage.PINNED_BUILD}/Docker%"
                    )
                    if pinned
                    else None,
                )
                if pinned and not _matches(candidate):
                    raise StepError("下载内容不符合官方校验值，已停止。")
                with _verified(candidate):
                    pass
                candidate.rename(dest)
            return dest
        except StepError as exc:
            if attempt or not isinstance(exc.__cause__, httpx.TransportError):
                raise
            progress("网络中断，正在重试一次。")
    raise StepError("未能取得完整安装包。")


def install_planned(item, progress, layout):
    storage.recheck(layout, cached=bool(layout.get("package_ready")))
    base = Path(layout["paths"]["scratch"])
    base.mkdir(parents=True, exist_ok=True)
    path = (
        _source(item, base, progress, alternate=True)
        if layout.get("alternate")
        else _source(item, base, progress)
    )
    storage.recheck(layout, cached=True)
    progress("正在核验安装包签名和发布者。")
    with _verified(path):
        if item.arch == "amd64" and not _matches(path):
            raise StepError("安装包内容已变化，未运行。")
        progress("等待 Windows 管理员确认。请核对 Docker Inc 发布者和安装包来源。")
        result = _powershell(
            r"""
$ErrorActionPreference='Stop'
try {
    $argsList=@('install','--backend=wsl-2','--no-windows-containers',('--installation-dir='+$env:P2R_APP),('--wsl-default-data-root='+$env:P2R_DISK))
    $p = Microsoft.PowerShell.Management\Start-Process -FilePath $env:P2R_SIGNED_FILE -ArgumentList $argsList -WorkingDirectory $env:P2R_WORK -Verb RunAs -WindowStyle Normal -PassThru
    if ($null -eq $p) { exit 60001 }
    try { [IO.File]::WriteAllText($env:P2R_LAUNCHED, "1") } catch {}
    $p.WaitForExit()
    exit $p.ExitCode
} catch {
    $e = $_.Exception
    while ($null -ne $e) {
        if ($e.NativeErrorCode -eq 1223 -or ($e.HResult -band 65535) -eq 1223) { exit 1223 }
        if ($e.NativeErrorCode -eq 1460) { exit 1460 }
        $e = $e.InnerException
    }
    exit 60001
}
""",
            1800,
            on_start=lambda: progress(
                "Docker 安装程序已启动。请查看安装窗口，完成前请勿重复启动。"
            ),
            P2R_SIGNED_FILE=str(path),
            P2R_APP=layout["paths"]["program"],
            P2R_DISK=layout["paths"]["disk"],
            P2R_WORK=str(base),
            TEMP=str(base),
            TMP=str(base),
        )
    return result.returncode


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


def local_endpoint(item: Inventory) -> bool:
    """Only inspect context metadata. Never send an engine request here."""
    if not item.cli or item.external or item.invalid_cli:
        return False

    def inspect() -> bool:
        result = subprocess.run(
            [
                str(item.cli),
                "context",
                "inspect",
                "--format",
                "{{.Endpoints.docker.Host}}",
            ],
            cwd=item.cli.parent,
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=8,
            creationflags=_NO_WINDOW,
        )
        allowed = (
            {
                b"npipe:////./pipe/dockerDesktopLinuxEngine",
                b"npipe:////./pipe/docker_engine",
            }
            if item.windows
            else {b"unix:///var/run/docker.sock"}
        )
        return result.returncode == 0 and result.stdout.strip() in allowed

    if item.windows:
        with _verified(item.cli):
            return inspect()
    return inspect()


def check(item: Inventory, progress: Progress, *, timeout: float = 20) -> str:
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
                timeout=timeout,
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
