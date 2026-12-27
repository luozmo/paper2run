"""Orchestrate dataset preparation, execution, metrics and reporting."""

from __future__ import annotations

import shlex
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.interfaces import (
        DatasetProvider, ExperimentSpecBuilder, MetricExtractor, ReproductionEvaluator,
        ReproductionReportRenderer, SandboxRunner,
    )
from app.models import RepoInspectionResult
from app.reproduction.commands import replace_option
from app.reproduction.models import (
    DatasetResult,
    EnvironmentPlan,
    ExperimentSpec,
    MetricObservation,
    MountSpec,
    ReproductionPlan,
    ReproductionResult,
    ReproductionVerdict,
    RunRequest,
    RunResult,
    SmokeCheck,
    StageResult,
)
from app.reproduction.outputs import route_outputs

_GPU_PROBE = [
    "python", "-I", "-c",
    "import ctypes, importlib.util\n"
    "driver = ctypes.CDLL('libcuda.so.1')\n"
    "count = ctypes.c_int()\n"
    "if driver.cuInit(0) or driver.cuDeviceGetCount(ctypes.byref(count)) or count.value < 1:\n"
    "    raise RuntimeError('GPU unavailable')\n"
    "if importlib.util.find_spec('torch'):\n"
    "    import torch\n"
    "    torch.ones(1, device='cuda').cpu()\n"
    "print('GPU ready')",
]


@dataclass(frozen=True, slots=True)
class ReproductionModules:
    """Optional implementations injected into the reproduction workflow."""

    spec_builder: ExperimentSpecBuilder | None = None
    dataset: DatasetProvider | None = None
    runner: SandboxRunner | None = None
    metric_extractor: MetricExtractor | None = None
    evaluator: ReproductionEvaluator | None = None
    report_renderer: ReproductionReportRenderer | None = None


class ReproductionWorkflow:
    """Run the fixed reproduction stages against pluggable modules."""

    def __init__(self, modules: ReproductionModules) -> None:
        self.modules = modules

    def build_experiment_spec(
        self,
        *,
        reproduction_plan: ReproductionPlan,
        repository_inspection: RepoInspectionResult,
        environment_plan: EnvironmentPlan,
        image_tag: str,
        repository_path: Path,
    ) -> ExperimentSpec | None:
        """Delegate executable spec construction to an injected module."""
        if self.modules.spec_builder is None:
            return None
        return self.modules.spec_builder.build(
            reproduction_plan=reproduction_plan,
            repository_inspection=repository_inspection,
            environment_plan=environment_plan,
            image_tag=image_tag,
            repository_path=repository_path,
        )

    def run(
        self,
        *,
        spec: ExperimentSpec,
        workspace: Path,
    ) -> ReproductionResult:
        root = Path(workspace).resolve()
        root.mkdir(parents=True, exist_ok=True)

        stages: list[StageResult] = []
        dataset_result: DatasetResult | None = None
        dataset_ready = True
        smoke_runs: list[RunResult] = []
        smoke_ok = True
        experiment_run: RunResult | None = None
        experiment_ok = False
        observations: list[MetricObservation] = []
        verdict: ReproductionVerdict | None = None

        # 1. Dataset preparation
        started = time.monotonic()
        if spec.dataset_request is None:
            stages.append(
                _stage(
                    "dataset",
                    "skipped",
                    "实验未要求额外数据集",
                    started,
                )
            )
        elif self.modules.dataset is None:
            stages.append(
                _stage(
                    "dataset",
                    "not_configured",
                    "DatasetProvider 尚未接入",
                    started,
                )
            )
            dataset_ready = False
        else:
            try:
                dataset_result = self.modules.dataset.prepare(
                    request=spec.dataset_request,
                    workspace=root,
                )
                if dataset_result.status in {"available", "downloaded"}:
                    stages.append(
                        _stage(
                            "dataset",
                            "completed",
                            f"数据集已就绪：{dataset_result.name}",
                            started,
                        )
                    )
                else:
                    dataset_ready = False
                    stages.append(
                        _stage(
                            "dataset",
                            "failed",
                            dataset_result.error_summary or "数据集准备失败",
                            started,
                        )
                    )
            except Exception as exc:
                dataset_ready = False
                dataset_result = DatasetResult(
                    status="failed",
                    name=spec.dataset_request.name,
                    error_summary=str(exc),
                )
                stages.append(
                    _stage(
                        "dataset",
                        "failed",
                        f"数据集准备异常：{exc}",
                        started,
                    )
                )

        # 2. Smoke tests
        probe = None
        smoke_started = time.monotonic()
        if self.modules.runner and dataset_ready and spec.device != "cpu":
            mode = spec.device
            spec = spec.model_copy(deep=True)
            spec.device = "cuda"
            probe = _execute(self.modules.runner, spec, _GPU_PROBE, dataset_result,
                             smoke=True, previous=[], probing=True)
            if probe.status != "success":
                if mode == "auto" and probe.status not in {"cancelled", "timeout"}:
                    spec.device = "cpu"
                    spec.warnings.append("GPU 检查失败，自动回退到 CPU")
                else:
                    smoke_ok = False
        if self.modules.runner is None:
            smoke_ok = False
            stages.append(
                _stage(
                    "smoke_test",
                    "not_configured",
                    "SandboxRunner 尚未接入",
                    time.monotonic(),
                )
            )
        elif not dataset_ready:
            smoke_ok = False
            stages.append(
                _stage(
                    "smoke_test",
                    "skipped",
                    "数据集未准备完成，跳过 smoke test",
                    time.monotonic(),
                )
            )
        elif not smoke_ok:
            stages.append(_stage("smoke_test", "failed",
                                 f"GPU 检查失败，停止实验。{probe.error_summary}", smoke_started))
        elif not spec.smoke_commands:
            stages.append(
                _stage(
                    "smoke_test",
                    "skipped",
                    "未提供 smoke command",
                    time.monotonic(),
                )
            )
        else:
            for command in spec.smoke_commands:
                try:
                    argv = _split_command(command)
                except ValueError as exc:
                    smoke_ok = False
                    stages.append(
                        _stage(
                            "smoke_test",
                            "failed",
                            f"smoke command 无法解析：{exc}",
                            smoke_started,
                        )
                    )
                    break
                run = _execute(
                    self.modules.runner, spec, argv, dataset_result,
                    smoke=True, previous=smoke_runs, probe=probe,
                )
                smoke_runs.append(run)
                if run.status != "success":
                    smoke_ok = False
                    stages.append(
                        _stage(
                            "smoke_test",
                            "failed",
                            f"smoke test 失败：{run.error_summary or run.status}",
                            smoke_started,
                        )
                    )
                    break
            else:
                stages.append(
                    _stage(
                        "smoke_test",
                        "completed",
                        f"{len(spec.smoke_commands)} 条 smoke test 全部通过",
                        smoke_started,
                    )
                )

        # 3. Minimal experiment
        if self.modules.runner is None:
            stages.append(
                _stage(
                    "experiment",
                    "not_configured",
                    "SandboxRunner 尚未接入",
                    time.monotonic(),
                )
            )
        elif not dataset_ready:
            stages.append(
                _stage(
                    "experiment",
                    "skipped",
                    "数据集未准备完成，跳过实验",
                    time.monotonic(),
                )
            )
        elif not smoke_ok:
            stages.append(
                _stage(
                    "experiment",
                    "skipped",
                    "smoke test 未通过，跳过实验",
                    time.monotonic(),
                )
            )
        elif not spec.experiment_command:
            stages.append(
                _stage(
                    "experiment",
                    "skipped",
                    "；".join(spec.warnings) or "尚未提供可执行实验命令",
                    time.monotonic(),
                )
            )
        else:
            experiment_started = time.monotonic()
            experiment_run = _execute(
                self.modules.runner, spec, spec.experiment_command, dataset_result,
                previous=smoke_runs, probe=probe,
            )
            if experiment_run.status == "success":
                experiment_ok = True
                stages.append(
                    _stage(
                        "experiment",
                        "completed",
                        "最小实验执行成功",
                        experiment_started,
                    )
                )
            else:
                stages.append(
                    _stage(
                        "experiment",
                        "failed",
                        f"实验执行失败：{experiment_run.error_summary or experiment_run.status}",
                        experiment_started,
                    )
                )

        # 4. Metric extraction
        if self.modules.metric_extractor is None:
            stages.append(
                _stage(
                    "metrics",
                    "not_configured",
                    "MetricExtractor 尚未接入",
                    time.monotonic(),
                )
            )
        elif not experiment_ok or experiment_run is None:
            stages.append(
                _stage(
                    "metrics",
                    "skipped",
                    "实验未成功完成，跳过指标提取",
                    time.monotonic(),
                )
            )
        elif not spec.metric_targets:
            stages.append(
                _stage(
                    "metrics",
                    "skipped",
                    "复现计划未提供指标目标",
                    time.monotonic(),
                )
            )
        else:
            metrics_started = time.monotonic()
            for target in spec.metric_targets:
                observation = self.modules.metric_extractor.extract(
                    target=target,
                    run=experiment_run,
                )
                if observation is not None:
                    observations.append(observation)
            if observations:
                stages.append(
                    _stage(
                        "metrics",
                        "completed",
                        f"已提取 {len(observations)} 项指标",
                        metrics_started,
                    )
                )
            else:
                stages.append(
                    _stage(
                        "metrics",
                        "failed",
                        "未能从运行结果中提取指标",
                        metrics_started,
                    )
                )

        # 5. Compare metrics against paper targets
        if self.modules.evaluator is None:
            stages.append(
                _stage(
                    "evaluation",
                    "not_configured",
                    "ReproductionEvaluator 尚未接入",
                    time.monotonic(),
                )
            )
        elif experiment_run and getattr(experiment_run, "patch_paths", None):
            stages.append(_stage("evaluation", "skipped", "本次使用修复副本，保留测量值，暂不自动判定。", time.monotonic()))
        elif not observations or not spec.metric_targets:
            stages.append(
                _stage(
                    "evaluation",
                    "skipped",
                    "缺少可比较的本地指标",
                    time.monotonic(),
                )
            )
        else:
            evaluation_started = time.monotonic()
            verdict = self.modules.evaluator.evaluate(
                targets=spec.metric_targets,
                observations=observations,
            )
            stages.append(
                _stage(
                    "evaluation",
                    "completed",
                    f"判定完成：{verdict.status}",
                    evaluation_started,
                )
            )

        preliminary_status = _overall_status(stages, verdict)
        preliminary = ReproductionResult(
            experiment_name=spec.experiment_name,
            warnings=spec.warnings,
            status=preliminary_status,
            stages=list(stages),
            dataset=dataset_result,
            smoke_runs=smoke_runs,
            device_probe=probe,
            experiment_run=experiment_run,
            observations=observations,
            verdict=verdict,
        )

        # 6. Reproduction report
        report_paths: list[Path] = []
        if self.modules.report_renderer is None:
            stages.append(
                _stage(
                    "report",
                    "not_configured",
                    "ReproductionReportRenderer 尚未接入",
                    time.monotonic(),
                )
            )
        else:
            report_started = time.monotonic()
            try:
                report_paths = self.modules.report_renderer.render(
                    result=preliminary,
                    output_dir=root / "reproduction",
                )
                stages.append(
                    _stage(
                        "report",
                        "completed",
                        f"已生成 {len(report_paths)} 个报告文件",
                        report_started,
                    )
                )
            except Exception as exc:
                stages.append(
                    _stage(
                        "report",
                        "failed",
                        f"复现报告生成失败：{exc}",
                        report_started,
                    )
                )

        return preliminary.model_copy(
            update={
                "status": _overall_status(stages, verdict),
                "stages": stages,
                "report_paths": [str(path) for path in report_paths],
            }
        )


def _stage(
    stage: str,
    status: str,
    message: str,
    started: float,
) -> StageResult:
    return StageResult(
        stage=stage,
        status=status,
        message=message,
        duration_seconds=round(time.monotonic() - started, 3),
    )


def _split_command(command: str) -> list[str]:
    try:
        parts = shlex.split(command, posix=True)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc
    if not parts:
        raise ValueError("命令为空")
    return parts


def _execute(
    runner: SandboxRunner, spec: ExperimentSpec, command: list[str],
    dataset: DatasetResult | None, *, previous: list[RunResult], smoke: bool = False,
    probing: bool = False, probe: RunResult | None = None,
) -> RunResult:
    mounts = list(spec.mounts)
    env = dict(spec.environment)
    pipeline = None if smoke else spec.pipeline
    if pipeline and (pipeline.before or pipeline.after):
        pipeline = pipeline.model_copy(deep=True)
    else:
        pipeline = None
    if dataset and dataset.local_path:
        local = Path(dataset.local_path)
        directory = local.is_dir()
        dest = "/datasets" if directory else f"/datasets/{local.name}"
        mounts.append(MountSpec(host_path=str(local), container_path=dest, read_only=True))
        env["PAPER2RUN_DATASET"] = dest
        # Preserve intermediate paths consumed by subsequent steps.
        first = pipeline.before[0] if pipeline and pipeline.before else command
        first = replace_option(
            first, {"--data-path", "--data_path", "--dataset-path", "--dataset_path"}, dest,
        ) or first
        first = replace_option(
            first, {"--data-dir", "--data_dir", "--root_path", "--root-path"}, "/datasets",
        ) or first
        if pipeline and pipeline.before:
            pipeline.before[0] = first
        else:
            command = first
    if probe and probe.status == "success":
        previous = [probe, *previous]
    if not smoke:
        def adapt_device(args: list[str]) -> list[str]:
            for i, arg in enumerate(args):
                flag, sep, value = arg.partition("=")
                if flag == "--device":
                    if not sep and i + 1 < len(args):
                        value = args[i + 1]
                    if value in {"cpu", "cuda", "cuda:0"}:
                        return replace_option(args, {"--device"}, spec.device) or args
            return args

        command = adapt_device(command)
        if pipeline:
            pipeline.before = [adapt_device(c) for c in pipeline.before]
            pipeline.after = [adapt_device(c) for c in pipeline.after]
    if smoke:
        command = replace_option(command, {"--output-dir", "--output_dir"}, "/outputs") or command
    elif not pipeline:
        command = route_outputs(command)
    try:
        result = runner.run(request=RunRequest(
            purpose="device" if probing else "smoke" if smoke else "experiment",
            image_tag=spec.image_tag, command=command, workdir=spec.workdir,
            previous_checks=[
                SmokeCheck(command=run.command, writable_copy=run.writable_copy)
                for run in previous
            ],
            subdir="." if smoke else spec.experiment_subdir,
            writable_copy=not smoke and (spec.writable_copy or pipeline is not None),
            pipeline=pipeline, device=spec.device, probing=probing,
            mounts=mounts, environment=env,
            timeout_seconds=min(60, spec.timeout_seconds) if smoke else spec.timeout_seconds,
        ))
        if not result.command:
            result.command = list(command)
        result.device = spec.device
        return result
    except Exception as exc:
        return RunResult(status="failed", command=command, error_summary=str(exc))


def _overall_status(
    stages: list[StageResult],
    verdict: ReproductionVerdict | None,
) -> str:
    if any(stage.status == "failed" for stage in stages):
        return "failed"
    if verdict is not None:
        if verdict.status == "reproduced":
            return "reproduced"
        if verdict.status == "not_reproduced":
            return "not_reproduced"
        return "incomplete"
    return "incomplete"
