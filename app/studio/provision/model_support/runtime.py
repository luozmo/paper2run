"""Windows runtime installation and offline checks for Studio."""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import tempfile
import uuid
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

from app import config
from app.studio.evaluation.materials import sha256
from app.studio.sources import BadDownload, download_checked

DSH_VERSION = "0.2.1-rc.5"
NODE_VERSION = "24.24.0"
# https://nodejs.org/en/blog/release/v24.24.0
NODE_SHA256 = {
    "x64": "97cde0e6f2bfc44422cdb37ea507ca06f257b8bd70852ee532d44684e46561fc",
    "arm64": "e182bd1026a6811c5ef22d8380dcc0bbb78006f752ee911f830f9b418e0da22f",
}
SETUP = config.PROJECT_ROOT / "scripts" / "setup_dsh.ps1"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MIN_FREE = 2 * 1024**3


class SetupError(Exception):
    """Only fixed, user-facing messages may cross the Studio boundary."""


class _DependencyConflict(SetupError):
    pass


class _RegistryUnavailable(SetupError):
    pass


@dataclass(frozen=True)
class Runtime:
    node: Path
    dsh: Path

    @classmethod
    def under(cls, directory: Path) -> Runtime:
        return cls(
            directory / "node" / "node.exe",
            directory / "node_modules" / ".bin" / "dsh.cmd",
        )


def architecture() -> str:
    return {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(
        platform.machine().lower(), ""
    )


def powershell() -> Path:
    return (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32"
        / "WindowsPowerShell"
        / "v1.0"
        / "powershell.exe"
    )


def private_env(base: Path, node_dir: Path) -> dict[str, str]:
    """Allow only OS essentials. Keep caches, profile and tools out of user scope."""
    system = powershell().parents[2]
    home = base / "profile"
    temp = base / "tmp"
    return {
        "SystemRoot": str(system.parent),
        "WINDIR": str(system.parent),
        "COMSPEC": str(system / "cmd.exe"),
        "PATH": os.pathsep.join(
            map(str, (node_dir, system, system.parent, powershell().parent))
        ),
        "PATHEXT": ".COM;.EXE;.BAT;.CMD",
        "TEMP": str(temp),
        "TMP": str(temp),
        "HOME": str(home),
        "USERPROFILE": str(home),
        "APPDATA": str(home / "Roaming"),
        "LOCALAPPDATA": str(home / "Local"),
        "COREPACK_HOME": str(base / "corepack"),
        "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0",
        "COREPACK_ENABLE_PROJECT_SPEC": "0",
        "PNPM_HOME": str(base / "pnpm"),
        "PNPM_CONFIG_STORE_DIR": str(base / "store"),
        "PNPM_CONFIG_CONFIG_DIR": str(base / "config"),
        "PNPM_CONFIG_CACHE_DIR": str(base / "cache"),
        "PNPM_CONFIG_STATE_DIR": str(base / "state"),
        "PNPM_CONFIG_USERCONFIG": str(base / "empty.npmrc"),
        "XDG_CACHE_HOME": str(base / "cache"),
        "XDG_CONFIG_HOME": str(base / "config"),
        "XDG_DATA_HOME": str(base / "data"),
        "XDG_STATE_HOME": str(base / "state"),
        "NPM_CONFIG_CACHE": str(base / "npm"),
        "NPM_CONFIG_USERCONFIG": str(base / "empty.npmrc"),
        "NPM_CONFIG_REGISTRY": "https://registry.npmjs.org/",
        "DSH_HOME": str(base / "dsh"),
        "CI": "true",
        "NO_COLOR": "1",
    }


def run_script(
    script: Path, args: list[str], base: Path, node_dir: Path, timeout: int
) -> int:
    for name in ("tmp", "profile", "profile/Local", "profile/Roaming"):
        (base / name).mkdir(parents=True, exist_ok=True)
    setup = script == SETUP
    env = private_env(base, node_dir)
    if setup and base.name == "compatibility":
        # Keep the approved package versions and build allowlist. A flat layout
        # avoids junctions and resolves dependencies expecting a shared tree.
        env.update(
            PNPM_CONFIG_NODE_LINKER="hoisted",
            PNPM_CONFIG_PACKAGE_IMPORT_METHOD="copy",
            PNPM_CONFIG_AUTO_INSTALL_PEERS="true",
        )
    result = subprocess.run(
        [
            str(powershell()),
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "RemoteSigned",
            "-STA",
            "-File",
            str(script),
            *args,
        ],
        env=env,
        cwd=base,
        timeout=timeout,
        creationflags=HIDDEN,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if setup else subprocess.DEVNULL,
        stderr=subprocess.STDOUT if setup else subprocess.DEVNULL,
        check=False,
    )
    if setup and result.returncode:
        _classify_setup_failure(result.stdout or b"")
    return result.returncode


def _classify_setup_failure(output: bytes) -> None:
    """Match known installer diagnostics in memory. Never log or forward CLI text."""
    output = output.lower()
    if re.search(rb"enospc|no space left", output):
        raise SetupError("模型组件安装空间不足，请预留至少 2 GiB 后重试。")
    if re.search(rb"eacces|access is denied|unauthorizedaccess", output):
        raise SetupError(
            "模型组件目录或脚本权限不足，请检查应用目录写入和脚本权限后重试。"
        )
    if re.search(
        rb"econnreset|econnrefused|etimedout|enotfound|eai_again|fetch failed|"
        rb"err_pnpm_meta_fetch_fail|err_pnpm_fetch_5\d\d|socket hang up",
        output,
    ):
        raise _RegistryUnavailable(
            "npm 官方源连接中断。请确认可访问 registry.npmjs.org 后重新准备模型组件。"
            "已保留校验通过的 Node.js 下载包和原运行环境。"
        )
    if re.search(
        rb"err_pnpm_peer_dep_issues|eresolve|cannot find module|err_module_not_found|"
        rb"err_pnpm_unsupported_engine|unexpected dsh version|junction",
        output,
    ):
        raise _DependencyConflict(
            "DSH 依赖版本仍有冲突。原运行环境已保留，请更新应用安装包后重新准备组件。"
        )


def _version(binary: Path, base: Path, node_dir: Path) -> str:
    if not binary.is_file():
        return ""
    try:
        result = subprocess.run(
            [str(binary), "--version"],
            env=private_env(base, node_dir),
            cwd=node_dir,
            timeout=10,
            creationflags=HIDDEN,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    version = result.stdout.strip()
    if result.returncode or not re.fullmatch(
        rb"v?\d{1,4}\.\d{1,4}\.\d{1,4}(?:-rc\.\d{1,4})?", version
    ):
        return ""
    return version.decode("ascii").removeprefix("v")


def versions(runtime: Runtime) -> tuple[str, str]:
    if not runtime.node.is_file():
        return "", ""
    # --version needs no profile. Do not create any folders during a probe.
    base = runtime.node.parent / (".probe-" + uuid.uuid4().hex)
    node = _version(runtime.node, base, runtime.node.parent)
    dsh = _version(runtime.dsh, base, runtime.node.parent) if node else ""
    return node, dsh


def compatible(node: str, dsh: str) -> bool:
    return bool(
        re.fullmatch(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}", node)
        and tuple(map(int, node.split("."))) >= (24, 9, 0)
        and dsh == DSH_VERSION
    )


def verify_sdk(selected: Runtime) -> bool:
    """Compose the built-in SDK profile in an empty home without booting an agent."""
    with tempfile.TemporaryDirectory(
        dir=selected.node.parent.parent, prefix="p2r-sdk-"
    ) as scratch:
        base = Path(scratch)
        for folder in ("tmp", "profile", "dsh"):
            (base / folder).mkdir()
        result = subprocess.run(
            [str(selected.dsh), "--profile", "sdk", "--dump-default-config"],
            env=private_env(base, selected.node.parent),
            cwd=base,
            timeout=25,
            creationflags=HIDDEN,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    return result.returncode == 0


def active(root: Path) -> Runtime | None:
    try:
        marker = root / "runtime.txt"
        if marker.resolve() != marker or marker.stat().st_size > 64:
            return None
        name = marker.read_text(encoding="ascii").strip()
        if not re.fullmatch(r"runtime-[0-9a-f]{12}", name):
            return None
        directory = root / name
        if directory.resolve() != directory:
            return None
    except (OSError, UnicodeError, RuntimeError):
        return None
    return Runtime.under(directory)


def available(root: Path) -> int:
    """Inspect the target volume without creating a directory or write probe."""
    try:
        if (
            not root.is_absolute()
            or root.resolve() != root
            or root.drive.startswith("\\\\")
        ):
            return 0
        parent = next(p for p in (root, *root.parents) if p.exists())
        if parent.is_dir() and os.access(parent, os.W_OK):
            return shutil.disk_usage(parent).free
    except (OSError, RuntimeError, StopIteration):
        pass
    return 0


def _node(directory: Path, base: Path) -> None:
    arch = architecture()
    name = f"node-v{NODE_VERSION}-win-{arch}"
    url = f"https://nodejs.org/dist/v{NODE_VERSION}/{name}.zip"
    archive = base / f"{name}.zip"
    limit = 100_000_000

    def verify(path):
        if sha256(path) != NODE_SHA256[arch]:
            raise BadDownload("Node.js 下载包校验失败，请检查官方源连接后重试。")

    if archive.resolve() != archive.absolute():
        raise SetupError("组件缓存目录发生重定向，请检查应用目录后重试。")
    try:
        if (
            not archive.is_file()
            or archive.stat().st_size > limit
            or sha256(archive) != NODE_SHA256[arch]
        ):
            download_checked(url, archive, limit, verify, official_runtime=True)
        with tempfile.TemporaryDirectory(
            dir=directory.parent, prefix="extract-"
        ) as tmp:
            with zipfile.ZipFile(archive) as source:
                source.extractall(tmp)
            extracted = Path(tmp) / name
            if not (extracted / "node.exe").is_file():
                raise zipfile.BadZipFile
            extracted.rename(directory)
    except httpx.HTTPError:
        raise SetupError(
            "Node.js 官方源连接失败。请恢复对 nodejs.org 的访问后重试，原运行环境已保留。"
        ) from None
    except BadDownload as exc:
        raise SetupError(str(exc)) from None
    except (ValueError, zipfile.BadZipFile):
        raise SetupError(
            "Node.js 下载包不完整或过大，请更新应用安装包后重试。"
        ) from None


def install(root: Path, progress: Callable[[str], None]) -> None:
    if os.name != "nt" or not architecture() or not powershell().is_file():
        raise SetupError("自动安装需要 Windows 64 位和 Windows PowerShell。")
    if not SETUP.is_file():
        raise SetupError("缺少项目脚本 scripts/setup_dsh.ps1，请修复安装包后重试。")
    if available(root) < MIN_FREE:
        raise SetupError(
            "安装位置不可用。请确保有写入权限和至少 2 GiB 可用空间，然后重试。"
        )
    root.mkdir(parents=True, exist_ok=True)
    compatibility = False
    for attempt in range(2):
        try:
            _install_once(root, progress, compatibility=compatibility)
            return
        except (_DependencyConflict, _RegistryUnavailable) as exc:
            if attempt:
                raise
            if isinstance(exc, _DependencyConflict):
                compatibility = True
                progress(
                    "检测到依赖冲突，保留指定版本，改用独立的平铺依赖目录重试一次。"
                )
            else:
                progress("npm 官方源连接中断，正在复用已校验的 Node.js 包重试一次。")


def _install_once(root, progress, *, compatibility):
    # pnpm uses Windows junctions. Publish a pointer, never move its package tree.
    target = root / ("runtime-" + uuid.uuid4().hex[:12])
    target.mkdir()
    try:
        with tempfile.TemporaryDirectory(dir=root, prefix="setup-") as scratch:
            base = Path(scratch) / "compatibility" if compatibility else Path(scratch)
            base.mkdir(exist_ok=True)
            progress(
                f"检查 Node.js {NODE_VERSION} 缓存，缺失或损坏时从官方源重新下载。"
            )
            _node(target / "node", root)
            progress(f"安装 DSH {DSH_VERSION} 及其依赖，首次安装可能需要几分钟。")
            code = run_script(
                SETUP,
                [
                    "-InstallDir",
                    str(target),
                    "-DshHome",
                    str(base / "dsh"),
                    "-WorkspaceDir",
                    str(base / "workspace"),
                    "-Version",
                    DSH_VERSION,
                    "-NodeVersion",
                    NODE_VERSION,
                ],
                base,
                target / "node",
                timeout=1200,
            )
            if code:
                raise SetupError(
                    "DSH 安装失败。请检查 npm 官方源连接、磁盘空间及脚本权限后重试。"
                )
            progress("在空白目录中核对 Node.js 和 DSH 版本，加载 SDK 默认配置。")
            selected = Runtime.under(target)
            if not compatible(*versions(selected)):
                raise _DependencyConflict(
                    f"安装结果未通过版本检查，需要 Node.js 24.9 以上和 DSH {DSH_VERSION}。"
                    "已保留原运行环境，请更新应用安装包后重试。"
                )
            if not verify_sdk(selected):
                raise SetupError("DSH 默认配置未通过离线检查，已保留原运行环境。")
            pointer = base / "runtime.txt"
            pointer.write_text(target.name, encoding="ascii")
            pointer.replace(root / "runtime.txt")
    finally:
        if active(root) != Runtime.under(target):
            shutil.rmtree(target, ignore_errors=True)
