"""Default dataset preparation and validation module."""

from __future__ import annotations

import csv
import hashlib
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app.reproduction.models import DatasetRequest, DatasetResult


class DatasetPreparationError(RuntimeError):
    """Raised when a dataset request cannot be prepared safely."""


class DefaultDatasetProvider:
    """Resolve local datasets or download and validate HTTP(S) datasets."""

    def __init__(
        self,
        *,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 120.0,
        max_download_bytes: int = 512 * 1024 * 1024,
    ) -> None:
        if timeout_seconds <= 0 or max_download_bytes < 1:
            raise ValueError("dataset timeout and size limit must be positive")
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            timeout=httpx.Timeout(timeout_seconds),
            follow_redirects=True,
            headers={"User-Agent": "paper2run-dataset/0.1"},
        )
        self.max_download_bytes = max_download_bytes

    def __enter__(self) -> DefaultDatasetProvider:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the owned HTTP client."""
        if self._owns_client:
            self._client.close()

    def prepare(
        self,
        *,
        request: DatasetRequest,
        workspace: Path,
    ) -> DatasetResult:
        """Resolve, download and validate one dataset request."""
        try:
            target = _safe_relative_path(workspace, request.target_relative_path)
            if request.expected_files:
                return self._prepare_directory(request, target)
            return self._prepare_file(request, target)
        except DatasetPreparationError as exc:
            return _failed(request, str(exc))
        except httpx.HTTPError as exc:
            return _failed(request, f"数据集下载失败：{exc}")
        except (OSError, ValueError) as exc:
            return _failed(request, f"数据集准备失败：{exc}")

    def _prepare_directory(
        self,
        request: DatasetRequest,
        target: Path,
    ) -> DatasetResult:
        expected_paths: list[Path] = []
        missing: list[str] = []
        for relative in request.expected_files:
            path = _safe_relative_path(target, relative)
            expected_paths.append(path)
            if not path.is_file():
                missing.append(relative)

        if missing:
            message = "数据集目录缺少预期文件：" + "、".join(missing)
            if request.source_url:
                message += (
                    "；目录型数据集暂不自动下载，"
                    "请先准备本地文件"
                )
            return _failed(request, message)

        warnings: list[str] = []
        if request.expected_sha256:
            warnings.append(
                "多文件数据集不支持单一 expected_sha256 校验"
            )
        if request.source_url:
            warnings.append(
                "目录型数据集使用本地文件，source_url 未参与下载"
            )
        rows: int | None = None
        columns: list[str] = []
        csv_files = [
            path
            for path in expected_paths
            if path.suffix.lower() in {".csv", ".tsv"}
        ]
        if len(csv_files) == 1:
            rows, columns, table_warnings = inspect_table(csv_files[0])
            warnings.extend(table_warnings)

        return DatasetResult(
            status="available",
            name=request.name,
            local_path=str(target),
            source="local",
            rows=rows,
            columns=columns,
            warnings=warnings,
        )

    def _prepare_file(
        self,
        request: DatasetRequest,
        target: Path,
    ) -> DatasetResult:
        if target.exists():
            if not target.is_file():
                return _failed(request, f"目标路径不是文件：{target}")
            return self._validate_local_file(request, target)

        if not request.source_url:
            return _failed(
                request,
                f"数据集文件不存在且未提供 source_url：{target}",
            )

        _validate_source_url(request.source_url)
        self._download(request.source_url, target)
        actual_sha256 = _sha256(target)
        checksum_error = _checksum_error(
            actual_sha256,
            request.expected_sha256,
        )
        if checksum_error:
            target.unlink(missing_ok=True)
            return DatasetResult(
                status="failed",
                name=request.name,
                local_path=None,
                source=request.source_url,
                sha256=actual_sha256,
                error_summary=checksum_error,
            )

        warnings = [] if request.expected_sha256 else [
            "未提供 expected_sha256，无法校验下载内容"
        ]
        rows, columns, table_warnings = inspect_table(target)
        return DatasetResult(
            status="downloaded",
            name=request.name,
            local_path=str(target),
            source=request.source_url,
            sha256=actual_sha256,
            rows=rows,
            columns=columns,
            warnings=[*warnings, *table_warnings],
        )

    def _validate_local_file(
        self,
        request: DatasetRequest,
        target: Path,
    ) -> DatasetResult:
        actual_sha256 = _sha256(target)
        checksum_error = _checksum_error(
            actual_sha256,
            request.expected_sha256,
        )
        if checksum_error:
            return DatasetResult(
                status="failed",
                name=request.name,
                local_path=str(target),
                source="local",
                sha256=actual_sha256,
                error_summary=checksum_error,
            )
        warnings = [] if request.expected_sha256 else [
            "未提供 expected_sha256，仅完成本地文件存在性检查"
        ]
        rows, columns, table_warnings = inspect_table(target)
        return DatasetResult(
            status="available",
            name=request.name,
            local_path=str(target),
            source="local",
            sha256=actual_sha256,
            rows=rows,
            columns=columns,
            warnings=[*warnings, *table_warnings],
        )

    def _download(self, url: str, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=target.name + ".",
            suffix=".part",
            dir=target.parent,
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            with self._client.stream("GET", url) as response:
                response.raise_for_status()
                declared_size = _content_length(response)
                if (
                    declared_size is not None
                    and declared_size > self.max_download_bytes
                ):
                    raise DatasetPreparationError(
                        "下载文件超过大小限制："
                        f"{self.max_download_bytes} bytes"
                    )
                total = 0
                with temporary.open("wb") as stream:
                    for chunk in response.iter_bytes():
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > self.max_download_bytes:
                            raise DatasetPreparationError(
                                "下载文件超过大小限制："
                                f"{self.max_download_bytes} bytes"
                            )
                        stream.write(chunk)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)


def _failed(request: DatasetRequest, message: str) -> DatasetResult:
    return DatasetResult(
        status="failed",
        name=request.name,
        error_summary=message,
    )


def _safe_relative_path(base: Path, relative: str) -> Path:
    if not relative or not relative.strip():
        raise DatasetPreparationError("相对路径不能为空")
    path = Path(relative)
    if path.is_absolute():
        raise DatasetPreparationError("相对路径不能是绝对路径")
    root = Path(base).resolve()
    target = (root / path).resolve()
    if target == root or root not in target.parents:
        raise DatasetPreparationError(f"路径超出工作区：{relative}")
    return target


def _validate_source_url(url: str) -> None:
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise DatasetPreparationError(
            "source_url 必须是有效的 HTTP/HTTPS 地址"
        )


def _content_length(response: httpx.Response) -> int | None:
    raw_value = response.headers.get("content-length")
    if raw_value is None:
        return None
    try:
        value = int(raw_value)
    except ValueError:
        return None
    return value if value >= 0 else None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _checksum_error(
    actual: str,
    expected: str | None,
) -> str | None:
    if not expected:
        return None
    if actual.lower() == expected.strip().lower():
        return None
    return f"SHA256 不匹配：期望 {expected}，实际 {actual}"


def inspect_table(
    path: Path,
) -> tuple[int | None, list[str], list[str]]:
    """Return data row count, columns and warnings for a CSV/TSV file."""
    suffix = path.suffix.lower()
    if suffix not in {".csv", ".tsv"}:
        return None, [], []
    delimiter = "\t" if suffix == ".tsv" else ","
    try:
        with path.open(
            "r",
            encoding="utf-8-sig",
            errors="replace",
            newline="",
        ) as stream:
            reader = csv.reader(stream, delimiter=delimiter, strict=True)
            header = next(reader, None)
            if header is None:
                return 0, [], ["表格文件为空"]
            rows = sum(
                1
                for row in reader
                if any(cell.strip() for cell in row)
            )
            columns = [column.strip() for column in header]
            warnings = [] if any(columns) else ["表格表头为空"]
            return rows, columns, warnings
    except (OSError, csv.Error) as exc:
        return None, [], [f"无法解析表格文件：{exc}"]
