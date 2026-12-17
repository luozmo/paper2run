from __future__ import annotations

from pathlib import Path

from app.models import Evidence, RepoInspectionResult
from app.reproduction.models import (
    DatasetRequest,
    EnvironmentPlan,
    DatasetResult,
    ExperimentSpec,
    MetricComparison,
    MetricObservation,
    MetricTarget,
    ReproductionPlan,
    ReproductionVerdict,
    RunRequest,
    RunResult,
)
from app.reproduction.workflow import ReproductionModules, ReproductionWorkflow


def _target() -> MetricTarget:
    return MetricTarget(
        name="mse",
        paper_value=0.056,
        paper_value_text="0.056",
        unit="MSE",
        evidence=[{"locator": "Table 9", "quote": "0.056", "page": 11}],
    )


def _spec() -> ExperimentSpec:
    return ExperimentSpec(
        experiment_name="minimal demo",
        image_tag="paper2run-demo:latest",
        dataset_request=DatasetRequest(
            name="tiny",
            target_relative_path="dataset/tiny.csv",
        ),
        smoke_commands=["python -c \"print('ok')\""],
        experiment_command=["python", "train.py"],
        metric_targets=[_target()],
    )


def test_workflow_marks_unconfigured_modules_as_incomplete(
    tmp_path: Path,
) -> None:
    workflow = ReproductionWorkflow(ReproductionModules())

    result = workflow.run(spec=_spec(), workspace=tmp_path)

    assert result.status == "incomplete"
    statuses = {stage.stage: stage.status for stage in result.stages}
    assert statuses == {
        "dataset": "not_configured",
        "smoke_test": "not_configured",
        "experiment": "not_configured",
        "metrics": "not_configured",
        "evaluation": "not_configured",
        "report": "not_configured",
    }
    assert result.report_paths == []


def test_workflow_runs_pluggable_modules_in_fixed_order(
    tmp_path: Path,
) -> None:
    events: list[str] = []
    target = _target()

    class FakeDatasetProvider:
        def prepare(
            self,
            *,
            request: DatasetRequest,
            workspace: Path,
        ) -> DatasetResult:
            events.append("dataset")
            return DatasetResult(
                status="available",
                name=request.name,
                local_path=str(workspace / request.target_relative_path),
            )

    class FakeRunner:
        def run(self, *, request: RunRequest) -> RunResult:
            events.append("run:" + " ".join(request.command))
            return RunResult(
                status="success",
                exit_code=0,
                duration_seconds=0.1,
                log_path="run.log",
            )

    observation = MetricObservation(
        name="mse",
        value=0.056,
        unit="MSE",
        raw_text="mse=0.056",
        source=Evidence(
            kind="run_log",
            locator="run.log",
            quote="mse=0.056",
        ),
    )

    class FakeMetricExtractor:
        def extract(
            self,
            *,
            target: MetricTarget,
            run: RunResult,
        ) -> MetricObservation | None:
            events.append("metric")
            assert target.name == "mse"
            assert run.status == "success"
            return observation

    class FakeEvaluator:
        def evaluate(
            self,
            *,
            targets: list[MetricTarget],
            observations: list[MetricObservation],
        ) -> ReproductionVerdict:
            events.append("evaluate")
            assert targets == [target]
            assert observations == [observation]
            return ReproductionVerdict(
                status="reproduced",
                comparisons=[
                    MetricComparison(
                        target=target,
                        observation=observation,
                        relative_error=0.0,
                        within_tolerance=True,
                        status="match",
                        reason="within tolerance",
                    )
                ],
                summary="reproduced",
            )

    class FakeRenderer:
        def render(self, *, result, output_dir: Path) -> list[Path]:
            events.append("report")
            output_dir.mkdir(parents=True, exist_ok=True)
            path = output_dir / "reproduction_report.md"
            path.write_text("report", encoding="utf-8")
            return [path]

    workflow = ReproductionWorkflow(
        ReproductionModules(
            dataset=FakeDatasetProvider(),
            runner=FakeRunner(),
            metric_extractor=FakeMetricExtractor(),
            evaluator=FakeEvaluator(),
            report_renderer=FakeRenderer(),
        )
    )

    result = workflow.run(spec=_spec(), workspace=tmp_path)

    assert events == [
        "dataset",
        "run:python -c print('ok')",
        "run:python train.py",
        "metric",
        "evaluate",
        "report",
    ]
    assert result.status == "reproduced"
    assert len(result.smoke_runs) == 1
    assert result.experiment_run is not None
    assert result.experiment_run.status == "success"
    assert result.observations == [observation]
    assert result.verdict is not None
    assert result.verdict.status == "reproduced"
    assert result.report_paths == [
        str(tmp_path / "reproduction" / "reproduction_report.md")
    ]
    assert all(stage.status == "completed" for stage in result.stages)


def test_workflow_stops_experiment_after_failed_smoke_test(
    tmp_path: Path,
) -> None:
    calls: list[str] = []

    class FakeDatasetProvider:
        def prepare(self, *, request, workspace) -> DatasetResult:
            return DatasetResult(status="available", name=request.name)

    class FailingRunner:
        def run(self, *, request: RunRequest) -> RunResult:
            calls.append(" ".join(request.command))
            return RunResult(
                status="failed",
                exit_code=1,
                error_summary="smoke failure",
            )

    class NoopExtractor:
        def extract(self, *, target, run):
            calls.append("metric")
            return None

    class NoopEvaluator:
        def evaluate(self, *, targets, observations):
            calls.append("evaluate")
            raise AssertionError("evaluator should not be called")

    workflow = ReproductionWorkflow(
        ReproductionModules(
            dataset=FakeDatasetProvider(),
            runner=FailingRunner(),
            metric_extractor=NoopExtractor(),
            evaluator=NoopEvaluator(),
        )
    )

    result = workflow.run(spec=_spec(), workspace=tmp_path)

    assert result.status == "failed"
    assert calls == ["python -c print('ok')"]
    statuses = {stage.stage: stage.status for stage in result.stages}
    assert statuses["smoke_test"] == "failed"
    assert statuses["experiment"] == "skipped"
    assert statuses["metrics"] == "skipped"
    assert statuses["evaluation"] == "skipped"

def test_workflow_delegates_spec_building_to_injected_builder(
    tmp_path: Path,
) -> None:
    plan = ReproductionPlan(
        paper_title="Demo Paper",
        repository_url="https://github.com/example/repo",
        repository_status="official",
        experiment_name="minimal demo",
        selection_reason="smallest experiment",
        metric=_target(),
        tolerance_relative=0.1,
        tolerance_reason="test tolerance",
        success_definition="run demo",
        steps=[{"id": "S1", "goal": "run demo"}],
    )
    inspection = RepoInspectionResult(
        repo_url="https://github.com/example/repo",
        run_commands=["python train.py"],
    )
    environment = EnvironmentPlan(
        base_image="python:3.11-slim",
        workdir="/workspace",
        build_context=".",
        smoke_commands=["python -V"],
    )
    captured: dict[str, object] = {}

    class FakeBuilder:
        def build(
            self,
            *,
            reproduction_plan: ReproductionPlan,
            repository_inspection: RepoInspectionResult,
            environment_plan: EnvironmentPlan,
            image_tag: str,
            repository_path: Path,
        ) -> ExperimentSpec:
            captured.update(
                {
                    "plan": reproduction_plan,
                    "inspection": repository_inspection,
                    "environment": environment_plan,
                    "image_tag": image_tag,
                    "repository_path": repository_path,
                }
            )
            return ExperimentSpec(
                experiment_name="built demo",
                image_tag=image_tag,
                experiment_command=["python", "train.py"],
            )

    workflow = ReproductionWorkflow(
        ReproductionModules(spec_builder=FakeBuilder())
    )
    spec = workflow.build_experiment_spec(
        reproduction_plan=plan,
        repository_inspection=inspection,
        environment_plan=environment,
        image_tag="demo:latest",
        repository_path=tmp_path,
    )

    assert spec is not None
    assert spec.experiment_name == "built demo"
    assert spec.experiment_command == ["python", "train.py"]
    assert captured["plan"] is plan
    assert captured["inspection"] is inspection
    assert captured["environment"] is environment
    assert captured["image_tag"] == "demo:latest"
    assert captured["repository_path"] == tmp_path

    empty = ReproductionWorkflow(ReproductionModules()).build_experiment_spec(
        reproduction_plan=plan,
        repository_inspection=inspection,
        environment_plan=environment,
        image_tag="demo:latest",
        repository_path=tmp_path,
    )
    assert empty is None
