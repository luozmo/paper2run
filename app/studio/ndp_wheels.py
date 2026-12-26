"""Pinned Linux amd64 wheels for the NDP CPU example (CPython 3.8)."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

import httpx

from .evaluation.materials import sha256
from .sources import BadDownload, download_checked


@dataclass(frozen=True)
class _Wheel:
    requirement: str
    size: int
    digest: str
    url: str

    @property
    def filename(self) -> str:
        return unquote(self.url.rsplit("/", 1)[1])

    def matches(self, path: Path) -> bool:
        return (
            path.is_file()
            and path.stat().st_size == self.size
            and sha256(path) == self.digest
        )

    def verify(self, path: Path) -> None:
        if not _direct(path) or not self.matches(path):
            raise BadDownload(f"{self.requirement} 文件校验失败，请稍后重试。")


_PYPI = "https://files.pythonhosted.org/packages/"
_TORCH = "https://download.pytorch.org/whl/cpu/"
# The online resolution and the offline --require-hashes check agreed on these files.
_WHEELS = (
    _Wheel(
        "h5py==3.7.0",
        4_503_588,
        "0a047fddbe6951bce40e9cde63373c838a978c5e05a011a682db9ba6334b8e85",
        _PYPI + "4b/ad/67136179798bef7f49eebac34024f9dc3052f4c4a5d1372fcfd5dd9aca5f/"
        "h5py-3.7.0-cp38-cp38-manylinux_2_12_x86_64.manylinux2010_x86_64.whl",
    ),
    _Wheel(
        "hickle==5.0.3",
        107_970,
        "3b87613de35e644d94541b8c79ffced5e62332e001b4f62c53ff11bd3fa87dad",
        _PYPI + "78/71/d765d1406e2ca52b81f7ff4be6ce99413cb76d831edabf772c667789ff7b/"
        "hickle-5.0.3-py3-none-any.whl",
    ),
    _Wheel(
        "numpy==1.23.5",
        17_091_210,
        "d208a0f8729f3fb790ed18a003f3a57895b989b40ea4dce4717e9cf4af62c6bb",
        _PYPI + "c6/4f/63f6f16d3f44a764a3b66c6233e133baf912e198a93e14c39ee991f587d0/"
        "numpy-1.23.5-cp38-cp38-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
    ),
    _Wheel(
        "pandas==1.5.3",
        12_189_084,
        "565fa34a5434d38e9d250af3c12ff931abaf88050551d9fbcdfafca50d62babf",
        _PYPI + "54/a0/c62d63c5c69be9aae07836e4d7e25e7a6f5590be3d8f2d53f43eeec5c475/"
        "pandas-1.5.3-cp38-cp38-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
    ),
    _Wheel(
        "Pillow==9.0.1",
        4_314_281,
        "14d4b1341ac07ae07eb2cc682f459bec932a380c3b122f5540432d8977e64eae",
        _PYPI + "18/7f/58f056f31358956f8aaaf042982693d96f3d35d5a9df94acecdabb1db6f8/"
        "Pillow-9.0.1-cp38-cp38-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
    ),
    _Wheel(
        "python-dateutil==2.8.2",
        247_702,
        "961d03dc3453ebbc59dbdea9e4e11c5651520a876d0f4db161e8674aae935da9",
        _PYPI + "36/7a/87837f39d0296e723bb9b62bbb257d0355c7f6128853c78955f57342a56d/"
        "python_dateutil-2.8.2-py2.py3-none-any.whl",
    ),
    _Wheel(
        "pytz==2024.2",
        508_002,
        "31c7c1817eb7fae7ca4b8c7ee50c72f93aa2dd863de768e1ef4245d426aa0725",
        _PYPI + "11/c3/005fcca25ce078d2cc29fd559379817424e94885510568bc1bc53d7d5846/"
        "pytz-2024.2-py2.py3-none-any.whl",
    ),
    _Wheel(
        "scipy==1.10.1",
        34_540_352,
        "07c3457ce0b3ad5124f98a86533106b643dd811dd61b548e78cf4c8786652f6f",
        _PYPI + "69/f0/fb07a9548e48b687b8bf2fa81d71aba9cfc548d365046ca1c791e24db99d/"
        "scipy-1.10.1-cp38-cp38-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
    ),
    _Wheel(
        "six==1.15.0",
        10_963,
        "8b74bedcbbbaca38ff6d7491d76f2b06b3592611af620f8426e82dddb04a5ced",
        _PYPI + "ee/ff/48bde5c0f013094d729fe4b0316ba2a24774b3ff1c52d924a8a4cb04078a/"
        "six-1.15.0-py2.py3-none-any.whl",
    ),
    _Wheel(
        "torch==1.8.1+cpu",
        169_114_456,
        "8e9b003a1e528f474cc1905a66364a1a59ee7ddf2997a3d83cf6ac8e2e252877",
        _TORCH + "torch-1.8.1%2Bcpu-cp38-cp38-linux_x86_64.whl",
    ),
    _Wheel(
        "torchdiffeq==0.2.1",
        31_195,
        "59eda4adafd52adc04480c9e24498a350feeb42fca357deb630f3e1a2d1d43f0",
        _PYPI + "63/c2/daf5cc6c548f789d0f5222a6daecb8a76d72ad2fa96d958d46cb85f7ae3a/"
        "torchdiffeq-0.2.1-py3-none-any.whl",
    ),
    _Wheel(
        "torchvision==0.9.1+cpu",
        13_344_862,
        "c3cc044b67f9c2c943bf31fe45ec6267fafff476f0517f381d5dc4e1bb77e5ae",
        _TORCH + "torchvision-0.9.1%2Bcpu-cp38-cp38-linux_x86_64.whl",
    ),
    _Wheel(
        "tqdm==4.59.0",
        74_101,
        "9fdf349068d047d4cfbe24862c425883af1db29bcddf4b0eeb2524f6fbdb23c7",
        _PYPI + "f8/3e/2730d0effc282960dbff3cf91599ad0d8f3faedc8e75720fdf224b31ab24/"
        "tqdm-4.59.0-py2.py3-none-any.whl",
    ),
    _Wheel(
        "typing_extensions==4.12.2",
        37_438,
        "04e5ca0351e0f3f85c6853954072df659d0d13fac324d0072316b67d7794700d",
        _PYPI + "26/9f/ad63fc0248c5379346306f8668cda6e2e2e9c95e01216d2b8ffd9ff037d0/"
        "typing_extensions-4.12.2-py3-none-any.whl",
    ),
)


def dockerfile() -> str:
    """Bind the wheelhouse only for the install step. Keep code out of the image."""
    return r"""FROM python:3.8.20-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 \
    HOME=/tmp
COPY requirements.lock /opt/ndp/requirements.lock
RUN --mount=type=bind,source=wheelhouse,target=/wheels,readonly \
    python -m pip --disable-pip-version-check install --no-cache-dir \
    --no-index --find-links=/wheels --only-binary=:all: --require-hashes \
    -r /opt/ndp/requirements.lock && python -m pip check
WORKDIR /work
USER 10001:10001
"""


def _direct(path: Path) -> bool:
    try:
        return not path.drive.startswith("\\\\") and path.resolve() == path.absolute()
    except (OSError, RuntimeError):
        return False


def inspect_cache(cache: Path) -> dict[str, int]:
    """Count verified files without creating anything. 'bytes' is the full size."""
    count = present = 0
    total = sum(wheel.size for wheel in _WHEELS)
    for wheel in _WHEELS:
        path = cache / wheel.filename
        try:
            if _direct(path) and wheel.matches(path):
                count += 1
                present += wheel.size
        except OSError:
            continue
    return {
        "count": count,
        "total": len(_WHEELS),
        "bytes": total,
        "missing_bytes": total - present,
    }


def _download(wheel: _Wheel, path: Path) -> None:
    try:
        download_checked(
            wheel.url, path, wheel.size, wheel.verify, official_runtime=True
        )
    except httpx.HTTPError:
        raise ValueError(
            f"{wheel.requirement} 下载失败，请确认可访问 PyPI 和 PyTorch 官方源后重试。"
        ) from None
    except BadDownload:
        raise
    except ValueError:
        raise ValueError(f"{wheel.requirement} 下载大小异常，请稍后重试。") from None


def prepare(cache: Path, context: Path, progress: Callable[[str], None]) -> None:
    """Prepare a fresh, task-specific build context from the shared wheel cache."""
    house = context / "wheelhouse"
    lock = context / "requirements.lock"
    try:
        if not _direct(cache) or not _direct(context):
            raise ValueError("依赖缓存或构建目录发生重定向，请检查应用目录。")
        if any(path.exists() or not _direct(path) for path in (house, lock)):
            raise ValueError("构建目录已被占用，请使用新的任务目录。")
        for index, wheel in enumerate(_WHEELS, 1):
            path = cache / wheel.filename
            if not _direct(path) or (path.exists() and not path.is_file()):
                raise ValueError("依赖缓存路径异常，请检查应用目录。")
            label = f"{index}/{len(_WHEELS)} · {wheel.requirement}"
            if wheel.matches(path):
                progress(f"复用已校验的依赖包 {label}")
            else:
                progress(f"从官方源下载并校验依赖包 {label}")
                _download(wheel, path)

        house.mkdir(parents=True)
        for wheel in _WHEELS:
            source = cache / wheel.filename
            target = house / wheel.filename
            if not _direct(source) or not _direct(target):
                raise ValueError("依赖包路径发生重定向，请检查应用目录。")
            try:
                target.hardlink_to(source)
            except OSError:
                with source.open("rb") as src, target.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
            # Another job may replace a cache entry between the probe and the link.
            wheel.verify(target)
        with lock.open("x", encoding="ascii", newline="\n") as output:
            for wheel in _WHEELS:
                output.write(f"{wheel.requirement} --hash=sha256:{wheel.digest}\n")
    except OSError:
        raise ValueError("依赖包无法保存，请检查目录权限和磁盘剩余空间。") from None
