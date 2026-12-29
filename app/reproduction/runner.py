"""Execute a single command in a disposable, offline Linux container."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from app.config import DOCKER_BIN
from app.reproduction.commands import checked_directory
from app.reproduction.docker_config import prepare_workspace_docker_config
from app.reproduction.models import RunRequest, RunResult

_IMAGE = re.compile(r"[a-z0-9][a-z0-9._/-]*(?::[A-Za-z0-9_][\w.-]*)?")
_WORKDIR = re.compile(r"/(?:workspace|app|project|repo|work|opt|src)(?:/[\w-]+)*")
_ENV_KEY = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_PRIVATE = re.compile(r"key|password|passwd|token|secret|credential|auth|proxy|cookie", re.I)

# Only the container sees the copy. Arguments remain separate, never interpolated.
_COPY_AND_RUN = r"""
import filecmp, hashlib, json, os, re, shutil, subprocess, sys
from pathlib import Path

original = Path.cwd()
target = Path('/tmp/paper2run-repo')
shutil.copytree(str(original), str(target), symlinks=True, ignore=shutil.ignore_patterns('.git'))
cwd = target / sys.argv[1]
payload = json.loads(sys.argv[2])
for edit in payload['patches']:
    path = target / edit['path']
    if (target not in path.parents or path.resolve() != path
            or not path.is_file() or path.suffix != '.py'):
        raise ValueError('Invalid patch path')
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != edit['digest']:
        raise ValueError('Source changed after diagnosis')
    for start, end, replacement in edit['replacements']:
        data = data[:start] + replacement.encode() + data[end:]
    compile(data, str(path), 'exec')
    path.write_bytes(data)

def candidates():
    # A later step may need an earlier step's exact output path.
    for argv in commands:
        for i, token in enumerate(argv):
            flag, sep, value = token.partition('=')
            if not re.fullmatch(r'--(?:log|output)(?:[-_](?:path|file))?', flag):
                continue
            if not sep and i + 1 < len(argv):
                value = argv[i+1]
            if value and not value.startswith(('-', '/')) and '..' not in Path(value).parts:
                yield cwd / value
    for base in dict.fromkeys((target, cwd)):
        if base.resolve() != base or not base.is_dir():
            continue
        for path in base.iterdir():
            if path.suffix.lower() in ('.ckpt', '.pt', '.pth', '.pkl', '.npz'):
                yield path
        for name in ('log', 'logs', 'result', 'results', 'output', 'outputs'):
            folder = base / name
            if not folder.is_dir() or folder.resolve() != folder:
                continue
            for directory, _, files in os.walk(str(folder), followlinks=False):
                for filename in sorted(files):
                    yield Path(directory) / filename

def artifacts():
    seen = set()
    for path in candidates():
        if path in seen or path.is_symlink() or not path.is_file() or path.resolve() != path:
            continue
        old = original / path.relative_to(target)
        # Compare bytes against the original read-only mount, not timestamps.
        if old.is_file() and old.resolve() == old and filecmp.cmp(str(old), str(path), shallow=False):
            continue
        seen.add(path)
        yield path

commands = payload['commands']
for step, argv in enumerate(commands, 1):
    if len(commands) > 1:
        print('[paper2run] step {}/{} start'.format(step, len(commands)), flush=True)
    code = subprocess.call([sys.executable] + argv[1:], cwd=str(cwd))
    if len(commands) > 1:
        print('\n[paper2run] step {} exit {}'.format(step, code), flush=True)
    if code:
        break
# Keep Linux timestamps portable on Windows. Never overwrite direct outputs.
for index, path in enumerate(artifacts()):
    if index >= 256:
        print("Artifact export limited to 256 files", file=sys.stderr)
        break
    name = re.sub(r'[^a-zA-Z0-9_.-]', '_', path.name).rstrip('.')[-64:]
    dest = '/outputs/copy-{:03d}-{}'.format(index, name)
    for suffix in ('', '.1', '.2'):
        try:
            with path.open('rb') as src, open(dest + suffix, 'xb') as dst:
                shutil.copyfileobj(src, dst)
            break
        except FileExistsError:
            continue
    else:
        raise FileExistsError(dest)
sys.exit(code if code >= 0 else 128 - code)
"""


def _mount(source: Path, target: str, *, writable: bool = False) -> str:
    if any(c in str(source) + target for c in ',\r\n"\x00'):
        raise ValueError("无法安全挂载此路径")
    return f"type=bind,src={source},dst={target}" + ("" if writable else ",readonly")


def _tail(path: Path) -> str:
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - 1600))
        return stream.read().decode("utf-8", errors="replace").strip()


_TRUNCATED = b"\n[paper2run: log truncated; final output follows]\n"


def _drain(source: BinaryIO, target: BinaryIO, limit: int) -> None:
    """Drain even after reaching the quota so a noisy process cannot block."""
    keep = min(64 * 1024, limit // 2)
    tail = bytearray()
    with source:
        while chunk := source.read(64 * 1024):
            left = limit - target.tell()
            if left:
                target.write(chunk[:left])
            if len(chunk) > left:
                tail.extend(chunk[left:])
                del tail[:-keep]
        if tail:
            # Preserve the end of the first full block for small overflows.
            target.seek(limit - len(_TRUNCATED) - len(tail))
            target.write(_TRUNCATED)
            target.write(tail)


@contextmanager
def _capture(path: Path, limit: int) -> Iterator[BinaryIO]:
    with path.open("wb", buffering=0) as target, ThreadPoolExecutor(max_workers=1) as pool:
        read_fd, write_fd = os.pipe()
        with os.fdopen(write_fd, "wb", buffering=0) as writer:
            task = pool.submit(_drain, os.fdopen(read_fd, "rb", buffering=0), target, limit)
            yield writer
        task.result()


class DockerSandboxRunner:
    """Bind authority comes from the host job, never from a model's RunRequest."""

    def __init__(
        self, *, workspace: Path, repository_path: Path,
        docker_bin: str = DOCKER_BIN, cpus: int = 4, memory_mb: int = 4096,
        pids: int = 256, log_limit_bytes: int = 8 * 1024 * 1024,
        allow_gpu: bool = False,
    ) -> None:
        self.workspace = workspace.resolve()
        self.repository = repository_path.resolve()
        self.public_dataset: Path | None = None
        self.docker = docker_bin
        self.register_cancel = None
        self.allow_gpu = allow_gpu
        if log_limit_bytes < 1024:
            raise ValueError("单个日志文件上限至少为 1024 字节")
        self.log_limit_bytes = log_limit_bytes
        if min(cpus, memory_mb, pids) < 1:
            raise ValueError("资源限制必须大于零")
        self.memory_mb = memory_mb
        self.tmp_mb = 256
        self.limits = ["--cpus", str(cpus), "--memory", f"{memory_mb}m",
                       "--memory-swap", f"{memory_mb}m", "--pids-limit", str(pids)]

    def _arguments(self, request: RunRequest, name: str, output: Path) -> list[str]:
        if request.network_enabled:
            raise ValueError("实验禁止联网")
        if not _IMAGE.fullmatch(request.image_tag) or not _WORKDIR.fullmatch(request.workdir):
            raise ValueError("镜像标签或工作目录无效")
        executable, *rest = request.command
        if not re.fullmatch(r"python(?:3(?:\.\d+)?)?", executable):
            raise ValueError("仅支持 Python 命令")
        if any("\x00" in part for part in rest):
            raise ValueError("命令包含非法字符")
        relative = checked_directory(self.repository, request.subdir).relative_to(self.repository)
        workdir = request.workdir
        if request.device == "cuda" and not self.allow_gpu:
            raise ValueError("未授权 GPU 访问")
        if request.patches or request.pipeline:
            if not request.writable_copy:
                raise ValueError("补丁与多阶段执行必须使用临时副本")
        if request.writable_copy:
            commands = [request.command]
            if request.pipeline:
                commands = request.pipeline.before + commands + request.pipeline.after
                if any(not c or c[0] != executable or len(c) < 2 or "-c" in c for c in commands):
                    raise ValueError("多阶段任务只支持同一个 Python 解释器的脚本和模块")
            payload = json.dumps(dict(commands=commands, patches=[p.model_dump() for p in request.patches]))
            rest = ["-I", "-c", _COPY_AND_RUN, relative.as_posix(), payload]
        elif relative.parts:
            workdir += "/" + relative.as_posix()
        args = [
            self.docker, "run", "--rm", "--name", name, "--pull=never",
            "--network=none", "--read-only", "--cap-drop=ALL", "--log-driver=none",
            "--security-opt=no-new-privileges", "--user=65534:65534",
            "--tmpfs", f"/tmp:rw,nosuid,nodev,size={self.tmp_mb}m,mode=1777",
            "--no-healthcheck", "--init", *self.limits, "--workdir", workdir,
        ]
        seen = set()
        if request.device == "cuda":
            args.extend(["--gpus", "device=0", "--env", "NVIDIA_DRIVER_CAPABILITIES=compute,utility",
                         "--env", "CUDA_VISIBLE_DEVICES=0"])
        else:
            args.extend(["--env", "NVIDIA_VISIBLE_DEVICES=void", "--env", "CUDA_VISIBLE_DEVICES="])
        data_root = self.workspace / "dataset"
        for mount in request.mounts:
            source = Path(mount.host_path).resolve(strict=True)
            dest = mount.container_path
            if not mount.read_only or dest in seen:
                raise ValueError("禁止重复挂载或可写输入")
            if dest == request.workdir:
                if source != self.repository or not source.is_dir():
                    raise ValueError("仓库挂载超出授权范围")
            elif dest == "/datasets" and self.public_dataset is not None:
                if source != self.public_dataset or not source.is_dir():
                    raise ValueError("实验数据目录与本次分配的位置不符")
            elif dest == "/datasets" or dest == f"/datasets/{source.name}":
                if (not source.is_relative_to(data_root) or source == data_root
                        or (dest == "/datasets") != source.is_dir()
                        or (not source.is_file() and not source.is_dir())):
                    raise ValueError("数据挂载超出授权范围")
            else:
                raise ValueError("禁止挂载此路径")
            seen.add(dest)
            args.extend(["--mount", _mount(source, dest)])
        if request.workdir not in seen:
            raise ValueError("缺少仓库只读挂载")
        args.extend(["--mount", _mount(output, "/outputs", writable=True)])
        for key, value in request.environment.items():
            if key.upper().startswith("NVIDIA_") or key.upper() == "CUDA_VISIBLE_DEVICES":
                continue  # Only the host controls device visibility.
            if not _ENV_KEY.fullmatch(key) or _PRIVATE.search(key) or "\x00" in value:
                raise ValueError("环境变量包含受限字段")
            args.extend(["--env", f"{key}={value}"])
        args.extend(["--env", "HOME=/tmp", "--env", "PYTHONDONTWRITEBYTECODE=1",
                     "--env", "PAPER2RUN_OUTPUT=/outputs", "--entrypoint", executable,
                     request.image_tag, *rest])
        return args

    def run(self, *, request: RunRequest) -> RunResult:
        # Context metadata includes 64-character paths. Keep this off deep
        # Windows job paths and out of all container mounts.
        with tempfile.TemporaryDirectory(prefix="p2r-") as config_root:
            return self._run(request, Path(config_root))

    def _run(self, request: RunRequest, config_root: Path) -> RunResult:
        started = time.monotonic()
        name = "paper2run-" + uuid.uuid4().hex
        run_dir = self.workspace / "reproduction" / "runs" / name
        output = run_dir / "outputs"
        stdout, stderr = run_dir / "stdout.log", run_dir / "stderr.log"
        log = run_dir / "run.json"
        result = RunResult(
            status="failed", command=request.command, writable_copy=request.writable_copy,
            subdir=request.subdir, device=request.device, pipeline=request.pipeline,
        )
        try:
            if not run_dir.resolve().is_relative_to(self.workspace):
                raise ValueError("输出目录越界")
            # Docker Desktop's Windows mount can fail with EIO on deep run paths.
            # Only expose the empty staging directory, never the CLI config.
            staging = config_root / "out" if os.name == "nt" else output
            args = self._arguments(request, name, staging)
            run_dir.mkdir(parents=True)
            staging.mkdir()
            if os.name != "nt":
                run_dir.chmod(0o700)
                output.chmod(0o777)  # Unprivileged container uid inside private parent.
            config = prepare_workspace_docker_config(config_root)
            env = {"DOCKER_CONFIG": str(config)}
            for key in ("PATH", "SystemRoot", "TEMP", "TMP", "USERPROFILE", "HOME"):
                if key in os.environ:
                    env[key] = os.environ[key]
            result.stdout_path, result.stderr_path = str(stdout), str(stderr)
            result.output_dir, result.log_path = str(output), str(log)
            with _capture(stdout, self.log_limit_bytes) as out, _capture(stderr, self.log_limit_bytes) as err:
                try:
                    launch = self._interruptible if self.register_cancel else subprocess.run
                    completed = launch(
                        args, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                        cwd=run_dir, env=env, timeout=request.timeout_seconds,
                        check=False, shell=False,
                    )
                    result.exit_code = completed.returncode
                except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
                    result.status = "timeout" if isinstance(exc, subprocess.TimeoutExpired) else "cancelled"
                    result.error_summary = f"容器 {name} {result.status}"
                    cleanup = subprocess.run(
                        [self.docker, "rm", "--force", name], env=env,
                        cwd=run_dir, capture_output=True, timeout=15, check=False,
                    )
                    if cleanup.returncode and b"No such container" not in cleanup.stderr:
                        result.error_summary += "，清理失败，请检查容器"
                finally:
                    if staging != output:
                        shutil.move(staging, output)
            if result.exit_code == 0:
                result.status = "success"
            elif result.exit_code is not None:
                result.error_summary = _tail(stderr) or _tail(stdout) or f"exit {result.exit_code}"
                if request.pipeline:
                    last = _tail(stdout).splitlines()
                    step = last and re.fullmatch(r"\[paper2run\] step ([1-9]) exit (-?\d{1,3})", last[-1])
                    if step and int(step[2]) != 0:
                        result.failed_step = int(step[1])
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            result.error_summary = f"{result.error_summary or ''} {exc}".strip()
        result.duration_seconds = round(time.monotonic() - started, 3)
        if result.log_path:
            log.write_text(result.model_dump_json(indent=2), encoding="utf-8")
        return result

    def _interruptible(self, args, **options):
        timeout = options.pop("timeout")
        options.pop("check")
        with subprocess.Popen(args, **options) as process:
            def cancel():
                if process.poll() is None:
                    process.kill()

            try:
                self.register_cancel(cancel)
                process.wait(timeout=timeout)
                if self.register_cancel(None):
                    raise KeyboardInterrupt
                return process
            except BaseException:
                cancel()
                self.register_cancel(None)
                raise
