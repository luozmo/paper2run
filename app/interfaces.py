"""Cross-module service contracts for Paper2Run."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from app.models import (
    ExperimentComparison,
    PaperMetadata,
    PaperReport,
    RepoCandidate,
    RepoInspectionResult,
)
from app.reproduction.models import (
    DatasetRequest,
    DatasetResult,
    EnvironmentPlan,
    ExperimentSpec,
    MetricObservation,
    MetricTarget,
    ReproductionPlan,
    ReproductionResult,
    ReproductionVerdict,
    RunRequest,
    RunResult,
)


class RepoDiscoveryService(Protocol):
    """Find, rank and acquire repository candidates for one paper."""

    def discover(
        self,
        *,
        paper: PaperMetadata,
        paper_text: str,
    ) -> list[RepoCandidate]:
        ...

    def acquire(self, *, repo_url: str) -> Path:
        ...


class RepoInspectionService(Protocol):
    """Inspect repositories and compare reproduction conditions."""

    def inspect(
        self,
        *,
        repo_url: str,
        repository_path: Path,
    ) -> RepoInspectionResult:
        ...

    def compare(
        self,
        *,
        paper: PaperReport,
        repository: RepoInspectionResult,
    ) -> ExperimentComparison:
        ...


class ReportRenderer(Protocol):
    """Render the final report into one or more output files."""

    def render(
        self,
        *,
        report: PaperReport,
        output_dir: Path,
    ) -> list[Path]:
        ...


class ExperimentSpecBuilder(Protocol):
    """Convert planning artifacts into an executable experiment specification."""

    def build(
        self,
        *,
        reproduction_plan: ReproductionPlan,
        repository_inspection: RepoInspectionResult,
        environment_plan: EnvironmentPlan,
        image_tag: str,
        repository_path: Path,
    ) -> ExperimentSpec:
        ...


class DatasetProvider(Protocol):
    """Prepare and validate a dataset required by an experiment."""

    def prepare(
        self,
        *,
        request: DatasetRequest,
        workspace: Path,
    ) -> DatasetResult:
        ...


class SandboxRunner(Protocol):
    """Execute one controlled command inside an isolated sandbox."""

    def run(self, *, request: RunRequest) -> RunResult:
        ...


class MetricExtractor(Protocol):
    """Extract one comparable metric from an experiment run result."""

    def extract(
        self,
        *,
        target: MetricTarget,
        run: RunResult,
    ) -> MetricObservation | None:
        ...


class ReproductionEvaluator(Protocol):
    """Compare observed metrics with paper targets and tolerance."""

    def evaluate(
        self,
        *,
        targets: list[MetricTarget],
        observations: list[MetricObservation],
    ) -> ReproductionVerdict:
        ...


class ReproductionReportRenderer(Protocol):
    """Export a reproduction result as human-readable and structured files."""

    def render(
        self,
        *,
        result: ReproductionResult,
        output_dir: Path,
    ) -> list[Path]:
        ...
