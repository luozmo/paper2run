"""Build an application-local runtime using verified files from installed wheels."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import urllib.request
import zipfile
from importlib import metadata
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUT = ROOT / "artifacts" / "portable"
PYTHON = "python-3.12.10-embed-amd64.zip"
URL = "https://www.python.org/ftp/python/3.12.10/" + PYTHON
# SHA2_256 in the official .zip.sigstore messageSignature.messageDigest.
DIGEST = "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"
WHEELS = (
    "annotated-types",
    "anyio",
    "certifi",
    "deepseek-harness-sdk",
    "h11",
    "httpcore",
    "httpx",
    "idna",
    "lxml",
    "pydantic",
    "pydantic-core",
    "pymupdf",
    "python-docx",
    "typing-extensions",
    "typing-inspection",
)


def checked_python(cache: Path) -> bytes:
    if cache.is_file():
        raw = cache.read_bytes()
    else:
        with urllib.request.urlopen(URL, timeout=60) as response:
            raw = response.read(16 * 1024 * 1024)
    if hashlib.sha256(raw).hexdigest() != DIGEST:
        raise ValueError(f"{cache.name} 与官方 SHA-256 不一致，已停止解压。")
    if not cache.exists():
        cache.write_bytes(raw)
    return raw


def wheel_entry(file: PurePosixPath) -> bool:
    if file.is_absolute() or any(
        part.startswith(".") or part in {"test", "tests", "__pycache__"}
        for part in file.parts
    ):
        return False
    if file.parts[0].endswith(".dist-info"):
        return file.name in {"METADATA", "WHEEL"} or (
            "licenses" in file.parts
            or file.name.upper().startswith(("LICENSE", "NOTICE", "COPYING"))
        )
    # Studio only needs the PyMuPDF text/rendering APIs, not document-layout models.
    if file.parts[0].startswith(("pymupdf", "fitz")):
        return (
            file.parts[0] == "pymupdf"
            and len(file.parts) == 2
            and file.suffix.lower() in {".py", ".pyd", ".dll"}
        )
    return (
        file.suffix.lower() in {".py", ".pyd", ".dll"}
        or file.parts[:2] == ("docx", "templates")
        and file.suffix in {".xml", ".docx"}
        or str(file) == "certifi/cacert.pem"
    )


def copy_entry(file: metadata.PackagePath, destination: Path) -> None:
    source = Path(file.locate()).resolve()
    if not source.is_relative_to(Path(sysconfig.get_path("purelib")).resolve()):
        raise ValueError(f"依赖文件超出当前环境的包目录：{file}")
    raw = source.read_bytes()
    digest = base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")
    if not file.hash or file.hash.mode != "sha256" or file.hash.value != digest:
        raise ValueError(f"依赖文件与 wheel RECORD 不一致：{file}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(raw)


def install_runtime(folder: Path, cache: Path) -> dict:
    folder.mkdir()
    with zipfile.ZipFile(io.BytesIO(checked_python(cache))) as archive:
        archive.extractall(folder)
    (folder / "python312._pth").write_text(
        "python312.zip\n.\npackages\n..\n", encoding="ascii"
    )
    versions = {}
    for name in WHEELS:
        dist = metadata.distribution(name)
        versions[name] = dist.version
        for file in dist.files or []:
            if wheel_entry(file):
                copy_entry(file, folder / "packages" / file)

    # PyMuPDF also imports MSVCP140.dll. Use the app-local Microsoft runtime
    # supplied with NumPy, never copy files from Windows/System32.
    numpy = metadata.distribution("numpy")
    versions["numpy (msvcp140.dll only)"] = numpy.version
    for file in numpy.files or []:
        if re.fullmatch(r"numpy\.libs/msvcp140(-[a-fA-F0-9]+)?\.dll", str(file)):
            copy_entry(file, folder / "msvcp140.dll")
        elif file.match("*.dist-info/licenses/LICENSE.txt"):
            copy_entry(file, folder / "numpy-LICENSE.txt")
    if not (folder / "msvcp140.dll").is_file():
        raise ValueError("当前 NumPy wheel 缺少微软 C++ 运行库。")
    return versions


def core_file(name: str) -> bool:
    return bool(
        re.fullmatch(
            r"scripts/(?:run_paper\.py|setup_dsh\.ps1)|app/prompts/(?:base_rules|extract_paper|plan_environment|"
            r"plan_reproduction|repair_runtime|reproduction_agent)\.md|"
            r"app/(?:__init__|approval|cache|config|dsh_agent|interfaces|models|pdf_loader|"
            r"progress|prompt_loader)\.py|"
            r"app/(?:pipeline|repo_discovery|repo_inspection|reporting|reproduction)/(?!test_)\w+\.py",
            name,
        )
    )


def studio_file(name: str) -> bool:
    return bool(
        re.fullmatch(
            r"app/studio/(?:LUCIDE-LICENSE\.txt|"
            r"evaluation/ndp_report\.html|"
            r"web/[\w-]+\.(?:html|css|js|svg|png|woff2)|"
            r"provision/model_support/(?:configure|store)\.ps1|"
            r"(?:evaluation/|provision/(?:(?:model_support|windows)/)?)?"
            r"(?!(?:browser_check|check_reference|quartet|test_\w+)\.py)\w+\.py)",
            name,
        )
    )


def copy_project(folder: Path, ref: str | None) -> str:
    revision = "working-tree"
    if ref:

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=ROOT)

        revision = (
            git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
            .decode()
            .strip()
        )
        data = git("archive", "--format=zip", revision, "--", "app", "scripts")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for name in archive.namelist():
                if core_file(name):
                    archive.extract(name, folder)
    for path in (ROOT / "app", ROOT / "scripts"):
        for file in path.rglob("*"):
            name = file.relative_to(ROOT).as_posix()
            if studio_file(name) or (not ref and core_file(name)):
                if file.is_symlink() or file.resolve() != file:
                    raise ValueError(f"拒绝打包链接：{name}")
                dest = folder / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(file, dest)
    for name in ("Start.cmd", "README.txt", "launch.py"):
        text = (HERE / name).read_text(encoding="utf-8")
        (folder / name).write_text(text, encoding="utf-8", newline="\r\n")
    (folder / "artifacts" / "evaluation").mkdir(parents=True)
    return revision


def pack(archive: Path, ref: str | None, cache: Path) -> None:
    with tempfile.TemporaryDirectory(dir=archive.parent) as staging:
        folder = Path(staging) / archive.stem
        folder.mkdir()
        record = {
            "core": copy_project(folder, ref),
            "python": URL,
            "sha256": DIGEST,
            "components": install_runtime(folder / "runtime", cache),
        }
        (folder / "components.json").write_text(
            json.dumps(record, indent=2) + "\n", encoding="utf-8"
        )
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as package:
            for path in sorted(folder.rglob("*")):
                if path.is_file() or path == folder / "artifacts" / "evaluation":
                    package.write(path, path.relative_to(staging))


def build(label: str, ref: str | None, destination: Path = OUT) -> Path:
    from .verify import verify

    if sys.version_info[:2] != (3, 12) or sysconfig.get_platform() != "win-amd64":
        raise ValueError("请使用 Windows x64 的 Python 3.12 项目环境构建。")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,45}", label) or Path(label).is_reserved():
        raise ValueError("名称仅允许字母、数字、下划线和短横线。")
    destination = destination.resolve()
    target = destination / label
    output = destination / f"{label}.zip"
    if target.exists() or output.exists():
        raise ValueError("目标已存在，为保留原有任务，请通过 --label 指定新名称。")
    destination.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(destination).free < 150 * 1024**2:
        raise ValueError(
            "构建目录剩余空间不足 150 MiB，请用 --output-dir 选择其他目录。"
        )
    cache = OUT / PYTHON
    if not cache.is_file():
        cache = destination / PYTHON
    with tempfile.TemporaryDirectory(dir=destination) as work:
        tmp = Path(work)
        archive = tmp / output.name
        pack(archive, ref, cache)
        with tempfile.TemporaryDirectory(prefix="隔离 验证", dir=tmp) as test:
            verify(archive, Path(test))
        with zipfile.ZipFile(archive) as package:
            package.extractall(tmp)
        (tmp / label).rename(target)
        archive.rename(output)
    return output
