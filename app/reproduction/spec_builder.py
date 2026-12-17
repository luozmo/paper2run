"""Default conversion from reproduction plans to experiment specs."""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from app.models import RepoInspectionResult
from app.reproduction.models import (
    DatasetPlan,
    DatasetRequest,
    EnvironmentPlan,
    ExperimentSpec,
    MountSpec,
    ReproductionPlan,
)

_UNSAFE_FILENAME = re.compile(r"[^\w.-]+", re.UNICODE)


class DefaultExperimentSpecBuilder:
    """Build a controlled ExperimentSpec from planning artifacts."""

    def build(
        self,
        *,
        reproduction_plan: ReproductionPlan,
        repository_inspection: RepoInspectionResult,
        environment_plan: EnvironmentPlan,
        image_tag: str,
        repository_path: Path,
    ) -> ExperimentSpec:
        """Convert one selected reproduction plan into an executable spec.

        Experiment command selection is intentionally left unset here and
        remains a separate planning concern; guessing a command could run an
        unrelated script from the repository.
        """
        return ExperimentSpec(
            experiment_name=reproduction_plan.experiment_name,
            image_tag=image_tag,
            workdir=environment_plan.workdir,
            dataset_request=_build_dataset_request(reproduction_plan),
            smoke_commands=list(environment_plan.smoke_commands),
            experiment_command=None,
            metric_targets=[reproduction_plan.metric],
            mounts=[
                MountSpec(
                    host_path=str(repository_path.resolve()),
                    container_path=environment_plan.workdir,
                )
            ],
            environment=dict(environment_plan.environment_variables),
        )


def _build_dataset_request(
    plan: ReproductionPlan,
) -> DatasetRequest | None:
    dataset_name = (plan.dataset or "").strip()
    dataset_plan = plan.dataset_plan

    if not dataset_name and dataset_plan is None:
        return None

    if dataset_plan is None:
        name = dataset_name or "dataset"
        return DatasetRequest(
            name=name,
            target_relative_path=f"dataset/{_safe_segment(name) or 'dataset'}",
        )

    if dataset_plan.mode == "repository":
        return None

    name = dataset_name or _fallback_dataset_name(dataset_plan)
    safe_dataset_name = _safe_segment(name) or "dataset"

    if dataset_plan.mode == "download":
        filename = (
            _safe_segment(dataset_plan.filename)
            if dataset_plan.filename
            else None
        )
        filename = filename or _filename_from_url(dataset_plan.source_url)
        filename = filename or safe_dataset_name
        return DatasetRequest(
            name=name,
            source_url=dataset_plan.source_url,
            target_relative_path=f"dataset/{filename}",
            expected_files=[],
            expected_sha256=dataset_plan.expected_sha256,
        )

    if dataset_plan.expected_files:
        target_path = f"dataset/{safe_dataset_name}"
        expected_files = list(dataset_plan.expected_files)
    else:
        filename = safe_dataset_name
        if dataset_plan.filename:
            filename = (
                _safe_segment(dataset_plan.filename)
                or safe_dataset_name
            )
        target_path = f"dataset/{filename}"
        expected_files = []

    return DatasetRequest(
        name=name,
        source_url=None,
        target_relative_path=target_path,
        expected_files=expected_files,
        expected_sha256=dataset_plan.expected_sha256,
    )


def _fallback_dataset_name(dataset_plan: DatasetPlan) -> str:
    if dataset_plan.filename:
        return _safe_segment(dataset_plan.filename) or "dataset"
    if dataset_plan.source_url:
        from_url = _filename_from_url(dataset_plan.source_url)
        if from_url:
            return from_url
    if dataset_plan.expected_files:
        first_path = PurePosixPath(dataset_plan.expected_files[0])
        if first_path.stem:
            return _safe_segment(first_path.stem) or "dataset"
    return "dataset"


def _filename_from_url(url: str | None) -> str | None:
    if not url:
        return None
    path = unquote(urlsplit(url).path)
    parts = PurePosixPath(path).parts
    if not parts:
        return None
    candidate = parts[-1].strip()
    if not candidate or candidate in {".", ".."}:
        return None
    sanitized = _safe_segment(candidate)
    return sanitized or None


def _safe_segment(value: str | None) -> str:
    if not value:
        return ""
    sanitized = _UNSAFE_FILENAME.sub("_", value.strip())
    sanitized = sanitized.strip("._-")
    return sanitized
