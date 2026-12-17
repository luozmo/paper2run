from __future__ import annotations

import hashlib
from pathlib import Path

import httpx

from app.reproduction.dataset import DefaultDatasetProvider, inspect_table
from app.reproduction.models import (
    DatasetRequest,
    ExperimentSpec,
    ReproductionResult,
)
from app.reproduction.workflow import ReproductionModules, ReproductionWorkflow


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_prepare_existing_csv_reports_metadata(tmp_path: Path) -> None:
    content = b"date,value\n2020-01-01,1.5\n2020-01-02,2.5\n"
    target = tmp_path / "dataset" / "etth1.csv"
    target.parent.mkdir(parents=True)
    target.write_bytes(content)

    with DefaultDatasetProvider() as provider:
        result = provider.prepare(
            request=DatasetRequest(
                name="ETTh1",
                target_relative_path="dataset/etth1.csv",
            ),
            workspace=tmp_path,
        )

    assert result.status == "available"
    assert result.local_path is not None
    assert Path(result.local_path).resolve() == target.resolve()
    assert result.source == "local"
    assert result.sha256 == _sha256(content)
    assert result.rows == 2
    assert result.columns == ["date", "value"]
    assert result.warnings == [
        "未提供 expected_sha256，仅完成本地文件存在性检查"
    ]


def test_prepare_local_tsv_accepts_matching_sha256(tmp_path: Path) -> None:
    content = b"a\tb\n1\t2\n3\t4\n"
    target = tmp_path / "dataset" / "tiny.tsv"
    target.parent.mkdir(parents=True)
    target.write_bytes(content)

    with DefaultDatasetProvider() as provider:
        result = provider.prepare(
            request=DatasetRequest(
                name="tiny",
                target_relative_path="dataset/tiny.tsv",
                expected_sha256=_sha256(content).upper(),
            ),
            workspace=tmp_path,
        )

    assert result.status == "available"
    assert result.sha256 == _sha256(content)
    assert result.rows == 2
    assert result.columns == ["a", "b"]
    assert result.warnings == []


def test_prepare_local_file_rejects_checksum_mismatch(
    tmp_path: Path,
) -> None:
    content = b"x,y\n1,2\n"
    target = tmp_path / "dataset" / "tiny.csv"
    target.parent.mkdir(parents=True)
    target.write_bytes(content)

    with DefaultDatasetProvider() as provider:
        result = provider.prepare(
            request=DatasetRequest(
                name="tiny",
                target_relative_path="dataset/tiny.csv",
                expected_sha256="0" * 64,
            ),
            workspace=tmp_path,
        )

    assert result.status == "failed"
    assert result.local_path is not None
    assert result.sha256 == _sha256(content)
    assert result.error_summary is not None
    assert "SHA256 不匹配" in result.error_summary


def test_prepare_missing_local_file_without_source_fails(
    tmp_path: Path,
) -> None:
    with DefaultDatasetProvider() as provider:
        result = provider.prepare(
            request=DatasetRequest(
                name="missing",
                target_relative_path="dataset/missing.csv",
            ),
            workspace=tmp_path,
        )

    assert result.status == "failed"
    assert result.local_path is None
    assert result.error_summary is not None
    assert "source_url" in result.error_summary


def test_prepare_rejects_non_http_source_url(tmp_path: Path) -> None:
    with DefaultDatasetProvider() as provider:
        result = provider.prepare(
            request=DatasetRequest(
                name="secret",
                source_url="file:///C:/secret.csv",
                target_relative_path="dataset/secret.csv",
            ),
            workspace=tmp_path,
        )

    assert result.status == "failed"
    assert result.error_summary is not None
    assert "HTTP/HTTPS" in result.error_summary


def test_prepare_downloads_csv_with_mock_http_client(
    tmp_path: Path,
) -> None:
    content = b"x,y\n1,2\n3,4\n"
    source_url = "https://example.test/data/tiny.csv"
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url)))
        return httpx.Response(
            200,
            content=content,
            headers={"content-length": str(len(content))},
        )

    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
    ) as client:
        with DefaultDatasetProvider(http_client=client) as provider:
            result = provider.prepare(
                request=DatasetRequest(
                    name="tiny",
                    source_url=source_url,
                    target_relative_path="dataset/tiny.csv",
                    expected_sha256=_sha256(content),
                ),
                workspace=tmp_path,
            )

    target = tmp_path / "dataset" / "tiny.csv"
    assert seen == [("GET", source_url)]
    assert result.status == "downloaded"
    assert result.source == source_url
    assert result.local_path is not None
    assert Path(result.local_path).resolve() == target.resolve()
    assert result.sha256 == _sha256(content)
    assert result.rows == 2
    assert result.columns == ["x", "y"]
    assert result.warnings == []
    assert target.read_bytes() == content
    assert list(target.parent.glob("*.part")) == []


def test_prepare_download_http_error_cleans_temporary_file(
    tmp_path: Path,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, content=b"service unavailable")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with DefaultDatasetProvider(http_client=client) as provider:
            result = provider.prepare(
                request=DatasetRequest(
                    name="tiny",
                    source_url="https://example.test/unavailable.csv",
                    target_relative_path="dataset/tiny.csv",
                ),
                workspace=tmp_path,
            )

    target = tmp_path / "dataset" / "tiny.csv"
    assert result.status == "failed"
    assert result.error_summary is not None
    assert "数据集下载失败" in result.error_summary
    assert not target.exists()
    assert list(target.parent.glob("*.part")) == []


def test_prepare_download_removes_file_on_checksum_mismatch(
    tmp_path: Path,
) -> None:
    content = b"x,y\n1,2\n"
    source_url = "https://example.test/tiny.csv"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=content)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with DefaultDatasetProvider(http_client=client) as provider:
            result = provider.prepare(
                request=DatasetRequest(
                    name="tiny",
                    source_url=source_url,
                    target_relative_path="dataset/tiny.csv",
                    expected_sha256="0" * 64,
                ),
                workspace=tmp_path,
            )

    target = tmp_path / "dataset" / "tiny.csv"
    assert result.status == "failed"
    assert result.local_path is None
    assert result.source == source_url
    assert result.sha256 == _sha256(content)
    assert result.error_summary is not None
    assert "SHA256 不匹配" in result.error_summary
    assert not target.exists()
    assert list(target.parent.glob("*.part")) == []

def test_prepare_download_enforces_size_limit(tmp_path: Path) -> None:
    content = b"x,y\n1,2\n3,4\n"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=content)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with DefaultDatasetProvider(
            http_client=client,
            max_download_bytes=8,
        ) as provider:
            result = provider.prepare(
                request=DatasetRequest(
                    name="tiny",
                    source_url="https://example.test/large.csv",
                    target_relative_path="dataset/tiny.csv",
                ),
                workspace=tmp_path,
            )

    target = tmp_path / "dataset" / "tiny.csv"
    assert result.status == "failed"
    assert result.error_summary is not None
    assert "大小限制" in result.error_summary
    assert not target.exists()
    assert list(target.parent.glob("*.part")) == []


def test_prepare_blocks_path_traversal_and_absolute_paths(
    tmp_path: Path,
) -> None:
    outside_name = tmp_path.name + "-outside.csv"
    outside = tmp_path.parent / outside_name
    outside.unlink(missing_ok=True)

    with DefaultDatasetProvider() as provider:
        traversal = provider.prepare(
            request=DatasetRequest(
                name="outside",
                target_relative_path=f"../{outside_name}",
            ),
            workspace=tmp_path,
        )
        absolute = provider.prepare(
            request=DatasetRequest(
                name="outside",
                target_relative_path=str(outside),
            ),
            workspace=tmp_path,
        )

    assert traversal.status == "failed"
    assert traversal.error_summary is not None
    assert "超出工作区" in traversal.error_summary
    assert absolute.status == "failed"
    assert absolute.error_summary is not None
    assert "绝对路径" in absolute.error_summary
    assert not outside.exists()


def test_prepare_directory_checks_expected_files(tmp_path: Path) -> None:
    target = tmp_path / "dataset" / "tiny"
    target.mkdir(parents=True)
    (target / "train.csv").write_text(
        "x,y\n1,2\n3,4\n",
        encoding="utf-8",
    )
    (target / "val.txt").write_text("val\n", encoding="utf-8")

    with DefaultDatasetProvider() as provider:
        result = provider.prepare(
            request=DatasetRequest(
                name="tiny-directory",
                target_relative_path="dataset/tiny",
                expected_files=["train.csv", "val.txt"],
            ),
            workspace=tmp_path,
        )

    assert result.status == "available"
    assert result.source == "local"
    assert result.rows == 2
    assert result.columns == ["x", "y"]
    assert result.warnings == []


def test_prepare_directory_reports_missing_expected_files(
    tmp_path: Path,
) -> None:
    target = tmp_path / "dataset" / "tiny"
    target.mkdir(parents=True)
    (target / "train.csv").write_text("x,y\n1,2\n", encoding="utf-8")

    with DefaultDatasetProvider() as provider:
        result = provider.prepare(
            request=DatasetRequest(
                name="tiny-directory",
                target_relative_path="dataset/tiny",
                expected_files=["train.csv", "val.csv"],
            ),
            workspace=tmp_path,
        )

    assert result.status == "failed"
    assert result.error_summary is not None
    assert "val.csv" in result.error_summary


def test_prepare_directory_rejects_unsafe_expected_path(
    tmp_path: Path,
) -> None:
    target = tmp_path / "dataset" / "tiny"
    target.mkdir(parents=True)

    with DefaultDatasetProvider() as provider:
        result = provider.prepare(
            request=DatasetRequest(
                name="tiny-directory",
                target_relative_path="dataset/tiny",
                expected_files=["../outside.csv"],
            ),
            workspace=tmp_path,
        )

    assert result.status == "failed"
    assert result.error_summary is not None
    assert "超出工作区" in result.error_summary


def test_prepare_non_table_file_returns_without_table_metadata(
    tmp_path: Path,
) -> None:
    target = tmp_path / "dataset" / "weights.bin"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"\x00\x01\x02")

    with DefaultDatasetProvider() as provider:
        result = provider.prepare(
            request=DatasetRequest(
                name="weights",
                target_relative_path="dataset/weights.bin",
            ),
            workspace=tmp_path,
        )

    assert result.status == "available"
    assert result.rows is None
    assert result.columns == []


def test_inspect_table_handles_empty_csv(tmp_path: Path) -> None:
    path = tmp_path / "empty.csv"
    path.write_text("", encoding="utf-8")

    assert inspect_table(path) == (0, [], ["表格文件为空"])


def test_local_dataset_integrates_with_reproduction_workflow(
    tmp_path: Path,
) -> None:
    target = tmp_path / "dataset" / "tiny.csv"
    target.parent.mkdir(parents=True)
    target.write_text("x,y\n1,2\n", encoding="utf-8")
    spec = ExperimentSpec(
        experiment_name="tiny demo",
        image_tag="paper2run-demo:latest",
        dataset_request=DatasetRequest(
            name="tiny",
            target_relative_path="dataset/tiny.csv",
        ),
        smoke_commands=["python -c \"print('ok')\""],
    )

    with DefaultDatasetProvider() as provider:
        workflow = ReproductionWorkflow(
            ReproductionModules(dataset=provider)
        )
        result: ReproductionResult = workflow.run(
            spec=spec,
            workspace=tmp_path,
        )

    statuses = {stage.stage: stage.status for stage in result.stages}
    assert statuses["dataset"] == "completed"
    assert statuses["smoke_test"] == "not_configured"
    assert result.status == "incomplete"
    assert result.dataset is not None
    assert result.dataset.status == "available"
    assert result.dataset.rows == 1
