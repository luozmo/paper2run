from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.models import RepoInspectionResult
from app.reproduction.models import (
    DatasetPlan,
    EnvironmentPlan,
    ReproductionPlan,
)
from app.reproduction.spec_builder import DefaultExperimentSpecBuilder


def _plan(
    *,
    dataset: str | None = "ETTh1",
    dataset_plan: DatasetPlan | None = None,
) -> ReproductionPlan:
    return ReproductionPlan(
        paper_title="Test Paper",
        repository_url="https://github.com/example/repo",
        repository_status="likely_official",
        experiment_name="DLinear ETTh1 T=96",
        dataset=dataset,
        dataset_plan=dataset_plan,
        selection_reason="smallest experiment",
        metric={
            "name": "MSE",
            "paper_value": 0.056,
            "paper_value_text": "0.056",
            "evidence": [
                {
                    "locator": "Table 9",
                    "quote": "0.056",
                    "page": 11,
                }
            ],
        },
        tolerance_relative=0.05,
        tolerance_reason="Seed variance",
        success_definition="Run the smallest experiment",
        steps=[{"id": "S1", "goal": "prepare environment"}],
    )


def _environment() -> EnvironmentPlan:
    return EnvironmentPlan(
        base_image="python:3.10-slim",
        workdir="/workspace",
        build_context=".",
        smoke_commands=["python -V"],
        environment_variables={"PYTHONUNBUFFERED": "1"},
    )


def _build(plan: ReproductionPlan, tmp_path: Path):
    return DefaultExperimentSpecBuilder().build(
        reproduction_plan=plan,
        repository_inspection=RepoInspectionResult(
            repo_url="https://github.com/example/repo"
        ),
        environment_plan=_environment(),
        image_tag="paper2run-test:latest",
        repository_path=tmp_path,
    )


def test_build_maps_download_plan_to_dataset_request(
    tmp_path: Path,
) -> None:
    plan = _plan(
        dataset_plan=DatasetPlan(
            mode="download",
            source_url="https://example.test/raw/ETTh1.csv",
            filename="ETTh1.csv",
            expected_sha256="A" * 64,
        )
    )

    spec = _build(plan, tmp_path)

    request = spec.dataset_request
    assert request is not None
    assert request.name == "ETTh1"
    assert request.source_url == "https://example.test/raw/ETTh1.csv"
    assert request.target_relative_path == "dataset/ETTh1.csv"
    assert request.expected_files == []
    assert request.expected_sha256 == "a" * 64


def test_build_derives_download_filename_from_url(tmp_path: Path) -> None:
    plan = _plan(
        dataset_plan=DatasetPlan(
            mode="download",
            source_url="https://example.test/data/ETTh1.csv?download=1",
        )
    )

    spec = _build(plan, tmp_path)

    assert spec.dataset_request is not None
    assert spec.dataset_request.target_relative_path == (
        "dataset/ETTh1.csv"
    )


def test_build_maps_local_directory_plan(tmp_path: Path) -> None:
    plan = _plan(
        dataset_plan=DatasetPlan(
            mode="local",
            expected_files=["train.csv", "sub/val.csv"],
        )
    )

    spec = _build(plan, tmp_path)

    request = spec.dataset_request
    assert request is not None
    assert request.source_url is None
    assert request.target_relative_path == "dataset/ETTh1"
    assert request.expected_files == ["train.csv", "sub/val.csv"]


def test_build_maps_local_single_file_plan(tmp_path: Path) -> None:
    plan = _plan(
        dataset_plan=DatasetPlan(
            mode="local",
            filename="ETTh1.csv",
        )
    )

    spec = _build(plan, tmp_path)

    assert spec.dataset_request is not None
    assert spec.dataset_request.target_relative_path == (
        "dataset/ETTh1.csv"
    )
    assert spec.dataset_request.expected_files == []


def test_build_skips_repository_generated_dataset(tmp_path: Path) -> None:
    plan = _plan(
        dataset="sine",
        dataset_plan=DatasetPlan(mode="repository"),
    )

    spec = _build(plan, tmp_path)

    assert spec.dataset_request is None


def test_build_preserves_legacy_dataset_without_plan(
    tmp_path: Path,
) -> None:
    spec = _build(_plan(dataset="tiny"), tmp_path)

    request = spec.dataset_request
    assert request is not None
    assert request.name == "tiny"
    assert request.target_relative_path == "dataset/tiny"
    assert request.source_url is None


def test_build_omits_dataset_request_when_no_dataset(
    tmp_path: Path,
) -> None:
    spec = _build(_plan(dataset=None), tmp_path)

    assert spec.dataset_request is None


def test_build_preserves_environment_and_repository_mount(
    tmp_path: Path,
) -> None:
    plan = _plan(dataset_plan=DatasetPlan(mode="repository"))
    repository = tmp_path / "repository"
    repository.mkdir()

    spec = DefaultExperimentSpecBuilder().build(
        reproduction_plan=plan,
        repository_inspection=RepoInspectionResult(
            repo_url="https://github.com/example/repo"
        ),
        environment_plan=_environment(),
        image_tag="paper2run-test:latest",
        repository_path=repository,
    )

    assert spec.experiment_name == "DLinear ETTh1 T=96"
    assert spec.image_tag == "paper2run-test:latest"
    assert spec.workdir == "/workspace"
    assert spec.smoke_commands == ["python -V"]
    assert spec.experiment_command is None
    assert [target.name for target in spec.metric_targets] == ["MSE"]
    assert spec.environment == {"PYTHONUNBUFFERED": "1"}
    assert len(spec.mounts) == 1
    assert spec.mounts[0].host_path == str(repository.resolve())
    assert spec.mounts[0].container_path == "/workspace"


def test_build_sanitizes_unsafe_dataset_name(tmp_path: Path) -> None:
    spec = _build(_plan(dataset="../../ETTh1"), tmp_path)

    assert spec.dataset_request is not None
    assert spec.dataset_request.target_relative_path == (
        "dataset/ETTh1"
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"mode": "download"},
        {
            "mode": "download",
            "source_url": "file:///C:/secret.csv",
        },
        {
            "mode": "download",
            "source_url": "https://example.test/ETTh1.csv",
            "filename": "../outside.csv",
        },
        {
            "mode": "download",
            "source_url": "https://example.test/ETTh1.csv",
            "expected_files": ["ETTh1.csv"],
        },
        {
            "mode": "download",
            "source_url": "https://example.test/ETTh1.csv",
            "expected_sha256": "abc",
        },
        {
            "mode": "local",
            "source_url": "https://example.test/ETTh1.csv",
        },
        {
            "mode": "local",
            "expected_files": ["../outside.csv"],
        },
        {
            "mode": "local",
            "filename": "ETTh1.csv",
            "expected_files": ["ETTh1.csv"],
        },
        {
            "mode": "repository",
            "source_url": "https://example.test/ETTh1.csv",
        },
    ],
)
def test_dataset_plan_rejects_unsafe_or_inconsistent_values(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        DatasetPlan.model_validate(payload)
