"""Machine-readable reproduction plan models."""

from __future__ import annotations

import re
from enum import Enum
from pathlib import PurePosixPath
from typing import Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.models import Evidence, RepoOfficialStatus


class PlanStepStatus(str, Enum):
    PENDING = "pending"


class PlanEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    locator: str = Field(min_length=1)
    quote: str | None = None
    page: int | None = Field(default=None, ge=1)


class MetricTarget(BaseModel):
    model_config = ConfigDict(extra="forbid", use_enum_values=True)

    name: str = Field(min_length=1)
    paper_value: float
    paper_value_text: str = Field(min_length=1)
    unit: str | None = None
    evidence: list[PlanEvidence] = Field(min_length=1)


class PlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid", use_enum_values=True)

    id: str = Field(min_length=1)
    goal: str = Field(min_length=1)
    status: PlanStepStatus = PlanStepStatus.PENDING


_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def _normalize_dataset_relative_path(value: str) -> str:
    normalized = value.strip().replace("\\", "/")
    if not normalized:
        raise ValueError("expected_files 不能包含空路径")
    if (
        normalized.startswith("/")
        or _DRIVE_PREFIX.match(normalized)
        or ":" in normalized
    ):
        raise ValueError(
            "expected_files 必须是数据集目录内的相对路径"
        )
    path = PurePosixPath(normalized)
    if ".." in path.parts:
        raise ValueError("expected_files 不能包含上级目录")
    normalized = str(path)
    if not normalized or normalized == ".":
        raise ValueError(
            "expected_files 必须是文件或子目录路径"
        )
    return normalized


class DatasetPlan(BaseModel):
    """Declare how the selected dataset should be prepared."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["download", "local", "repository"]
    source_url: str | None = None
    filename: str | None = None
    expected_files: list[str] = Field(default_factory=list)
    expected_sha256: str | None = None

    @field_validator("source_url")
    @classmethod
    def validate_source_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            return None
        parsed = urlsplit(normalized)
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.netloc
        ):
            raise ValueError(
                "source_url 必须是有效的 HTTP/HTTPS 地址"
            )
        return normalized

    @field_validator("filename")
    @classmethod
    def validate_filename(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            return None
        if (
            "/" in normalized
            or "\\" in normalized
            or ":" in normalized
            or normalized in {".", ".."}
        ):
            raise ValueError(
                "filename 只能是单个文件名，不能包含路径"
            )
        return normalized

    @field_validator("expected_files")
    @classmethod
    def validate_expected_files(cls, value: list[str]) -> list[str]:
        normalized_files: list[str] = []
        for item in value:
            normalized = _normalize_dataset_relative_path(item)
            if normalized not in normalized_files:
                normalized_files.append(normalized)
        return normalized_files

    @field_validator("expected_sha256")
    @classmethod
    def validate_expected_sha256(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().lower()
        if not normalized:
            return None
        if not _SHA256_PATTERN.fullmatch(normalized):
            raise ValueError(
                "expected_sha256 必须是 64 位十六进制 SHA256"
            )
        return normalized

    @model_validator(mode="after")
    def validate_mode_consistency(self) -> DatasetPlan:
        if self.mode == "download":
            if self.source_url is None:
                raise ValueError(
                    "download 模式必须提供 source_url"
                )
            if self.expected_files:
                raise ValueError(
                    "download 模式仅支持单文件，expected_files 必须为空"
                )
        elif self.mode == "local":
            if self.source_url is not None:
                raise ValueError(
                    "local 模式不能提供 source_url"
                )
            if self.filename and self.expected_files:
                raise ValueError(
                    "local 模式不能同时指定 filename 和 expected_files"
                )
        else:
            if (
                self.source_url is not None
                or self.filename is not None
                or self.expected_files
                or self.expected_sha256 is not None
            ):
                raise ValueError(
                    "repository 模式不能填写下载或文件校验字段"
                )
        return self

class ExperimentOutputs(BaseModel):
    # Keep old single-target plans readable without requiring a score.
    metric: MetricTarget | None = None
    metrics: list[MetricTarget] = Field(default_factory=list)
    expected_outputs: list[str] = Field(default_factory=list)

    @property
    def targets(self) -> list[MetricTarget]:
        return ([self.metric] if self.metric else []) + [
            m for m in self.metrics if m != self.metric
        ]


class ExperimentCandidate(ExperimentOutputs):
    model_config = ConfigDict(extra="forbid", use_enum_values=True)

    candidate_id: str = Field(min_length=1)
    experiment_name: str = Field(min_length=1)
    dataset: str | None = None
    dataset_plan: DatasetPlan | None = None
    model: str | None = None
    configuration: str | None = None
    recommendation_score: float = Field(ge=0.0, le=1.0)
    recommendation_reason: str = Field(min_length=1)
    risks: list[str] = Field(default_factory=list)


class ReproductionPlan(ExperimentOutputs):
    model_config = ConfigDict(extra="forbid", use_enum_values=True)

    schema_version: Literal["1.0"] = "1.0"
    paper_title: str = Field(min_length=1)
    paper_url: str | None = None
    repository_url: str = Field(min_length=1)
    repository_status: RepoOfficialStatus
    experiment_name: str = Field(min_length=1)
    dataset: str | None = None
    dataset_plan: DatasetPlan | None = None
    selection_reason: str = Field(min_length=1)
    experiment_candidates: list[ExperimentCandidate] = Field(
        default_factory=list
    )
    selected_experiment_id: str | None = None
    tolerance_relative: float = Field(gt=0, le=0.25)
    tolerance_reason: str = Field(min_length=1)
    success_definition: str = Field(min_length=1)
    steps: list[PlanStep] = Field(min_length=1)
    risks: list[str] = Field(default_factory=list)
    requires_human_approval: list[str] = Field(default_factory=list)


class EnvironmentPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = "1.0"
    base_image: str = Field(min_length=1)
    workdir: str = Field(min_length=1)
    python_version: str | None = None
    system_packages: list[str] = Field(default_factory=list)
    python_requirements_file: str | None = None
    environment_variables: dict[str, str] = Field(default_factory=dict)
    build_context: str = Field(min_length=1)
    smoke_commands: list[str] = Field(min_length=1)
    risks: list[str] = Field(default_factory=list)
    requires_human_approval: list[str] = Field(default_factory=list)


class BaseImagePreflightResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_image: str = Field(min_length=1)
    status: Literal["local", "pulled", "unavailable"]
    detail: str = Field(min_length=1)
    duration_seconds: float | None = Field(default=None, ge=0)
    log_path: str | None = None


class EnvironmentBuildResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["success", "failed"]
    image_tag: str = Field(min_length=1)
    exit_code: int
    duration_seconds: float | None = Field(default=None, ge=0)
    log_path: str = Field(min_length=1)
    error_summary: str | None = None


class ReproductionAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal[
        "read_file",
        "write_file",
        "docker_build",
        "ask_human",
        "finish",
    ]
    reason: str = Field(min_length=1)
    path: str | None = None
    content: str | None = None
    question: str | None = Field(default=None, min_length=1)
    status: Literal["success", "failed", "needs_human"] | None = None
    summary: str | None = None


class EnvironmentRepairResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["success", "failed", "needs_human"]
    steps: int = Field(ge=0)
    build_attempts: int = Field(ge=0)
    summary: str = Field(min_length=1)
    final_build: EnvironmentBuildResult | None = None


class DatasetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    source_url: str | None = None
    target_relative_path: str = Field(min_length=1)
    expected_files: list[str] = Field(default_factory=list)
    expected_sha256: str | None = None


class DatasetResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["available", "downloaded", "failed"]
    name: str = Field(min_length=1)
    local_path: str | None = None
    source: str | None = None
    sha256: str | None = None
    rows: int | None = Field(default=None, ge=0)
    columns: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    error_summary: str | None = None


class MountSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host_path: str = Field(min_length=1)
    container_path: str = Field(min_length=1)
    read_only: bool = False


class SmokeCheck(BaseModel):
    """A previously successful check to replay after an image change."""

    model_config = ConfigDict(extra="forbid")
    command: list[str] = Field(min_length=1)
    writable_copy: bool = False


class PipelineSteps(BaseModel):
    """Ordered Python argv around the selected training command."""
    model_config = ConfigDict(extra="forbid")
    before: list[list[str]] = Field(default_factory=list, max_length=4)
    after: list[list[str]] = Field(default_factory=list, max_length=4)
    source: str = ""


class SourceEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str
    digest: str
    replacements: list[tuple[int, int, str]]


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    purpose: Literal["device", "smoke", "experiment", "trial", "check", "recheck"] | None = None
    image_tag: str = Field(min_length=1)
    command: list[str] = Field(min_length=1)
    workdir: str = Field(min_length=1, default="/workspace")
    mounts: list[MountSpec] = Field(default_factory=list)
    environment: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: int = Field(default=3600, ge=1)
    network_enabled: bool = False
    probing: bool = False
    writable_copy: bool = False
    subdir: str = "."
    previous_checks: list[SmokeCheck] = Field(default_factory=list)
    pipeline: PipelineSteps | None = None
    patches: list[SourceEdit] = Field(default_factory=list)
    device: Literal["cpu", "cuda"] = "cpu"


class RunResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command: list[str] = Field(default_factory=list)
    writable_copy: bool = False
    subdir: str = "."
    pipeline: PipelineSteps | None = None
    device: Literal["cpu", "cuda"] = "cpu"
    patch_paths: list[str] = Field(default_factory=list)
    failed_step: int | None = Field(default=None, ge=1)
    output_dir: str | None = None
    repairs: list[str] = Field(default_factory=list)
    rechecks: list[RunResult] = Field(default_factory=list)
    status: Literal["success", "failed", "timeout", "cancelled"]
    exit_code: int | None = None
    duration_seconds: float | None = Field(default=None, ge=0)
    stdout_path: str | None = None
    stderr_path: str | None = None
    log_path: str | None = None
    error_summary: str | None = None


class MetricObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    value: float
    unit: str | None = None
    raw_text: str = Field(min_length=1)
    source: Evidence
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)


class MetricComparison(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: MetricTarget
    observation: MetricObservation | None = None
    relative_error: float | None = Field(default=None, ge=0)
    within_tolerance: bool | None = None
    status: Literal["match", "mismatch", "missing", "inconclusive"]
    reason: str = Field(min_length=1)


class ReproductionVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal[
        "reproduced",
        "not_reproduced",
        "inconclusive",
        "needs_human",
    ]
    comparisons: list[MetricComparison] = Field(default_factory=list)
    summary: str = Field(min_length=1)


class ExperimentSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    experiment_name: str = Field(min_length=1)
    image_tag: str = Field(min_length=1)
    workdir: str = Field(min_length=1, default="/workspace")
    dataset_request: DatasetRequest | None = None
    smoke_commands: list[str] = Field(default_factory=list)
    experiment_command: list[str] | None = None
    command_candidates: list[list[str]] = Field(default_factory=list)
    # Working directories are relative to the unchanged repository mount.
    candidate_subdirs: list[str] = Field(default_factory=list)
    candidate_pipelines: list[PipelineSteps | None] = Field(default_factory=list)
    pipeline: PipelineSteps | None = None
    device: Literal["cpu", "auto", "cuda"] = "cpu"
    experiment_subdir: str = "."
    writable_copy: bool = False
    metric_targets: list[MetricTarget] = Field(default_factory=list)
    mounts: list[MountSpec] = Field(default_factory=list)
    environment: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: int = Field(default=3600, ge=1)
    warnings: list[str] = Field(default_factory=list)


class StageResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage: Literal[
        "dataset",
        "smoke_test",
        "experiment",
        "metrics",
        "evaluation",
        "report",
    ]
    status: Literal[
        "completed",
        "skipped",
        "not_configured",
        "failed",
    ]
    message: str = Field(min_length=1)
    duration_seconds: float | None = Field(default=None, ge=0)


class ReproductionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    experiment_name: str = Field(min_length=1)
    status: Literal[
        "reproduced",
        "not_reproduced",
        "incomplete",
        "failed",
    ]
    stages: list[StageResult] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    dataset: DatasetResult | None = None
    smoke_runs: list[RunResult] = Field(default_factory=list)
    device_probe: RunResult | None = None
    experiment_run: RunResult | None = None
    observations: list[MetricObservation] = Field(default_factory=list)
    verdict: ReproductionVerdict | None = None
    report_paths: list[str] = Field(default_factory=list)
