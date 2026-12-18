from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.models import RepoInspectionResult, RepositoryEntryPoint
from app.repo_inspection import RepositoryInspector
from app.reproduction.models import (
    DatasetPlan,
    EnvironmentPlan,
    ReproductionPlan,
)
from app.reproduction.spec_builder import DefaultExperimentSpecBuilder
from app.reproduction.commands import limit_epochs, rank_commands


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


def _script_spec(root, script, documented="bash launch.sh"):
    (root / "launch.sh").write_text(script, encoding="utf-8")
    (root / "README.md").write_text(documented, encoding="utf-8")
    inspection = RepositoryInspector().inspect(repo_url="test", repository_path=root)
    return DefaultExperimentSpecBuilder(None if documented else "launch.sh").build(
        reproduction_plan=_plan(), repository_inspection=inspection,
        environment_plan=_environment(), image_tag="sample", repository_path=root,
    )


@pytest.mark.parametrize("doc", ["bash launch.sh", "sh launch.sh", "./launch.sh", ""])
def test_script_selects_primary_training_and_keeps_side_steps(tmp_path, doc):
    src = tmp_path / "src"
    src.mkdir()
    for name in ("preprocess.py", "train.py", "test.py"):
        (src / name).touch()
    spec = _script_spec(tmp_path, (
        "#!/bin/bash\nset -euo pipefail\nDATA=ETTh1\ncd src\n"
        "python preprocess.py --dataset $DATA\n"
        "python train.py --dataset $DATA \\\n  --epochs 5\npython test.py\n"
    ), doc)
    assert spec.experiment_command == ["python", "train.py", "--dataset", "ETTh1", "--epochs", "5"]
    assert spec.experiment_subdir == "src"
    assert spec.pipeline.before == [["python", "preprocess.py", "--dataset", "ETTh1"]]
    assert spec.pipeline.after == [["python", "test.py"]]


def test_documented_pipeline_without_shell_script(tmp_path):
    for name in ("prepare.py", "main.py", "evaluate.py"):
        (tmp_path / name).touch()
    spec = _script_spec(tmp_path, "", "python prepare.py && python main.py --epochs 8 && python evaluate.py")
    assert spec.experiment_command == ["python", "main.py", "--epochs", "8"]
    assert spec.pipeline.before == [["python", "prepare.py"]]
    assert spec.pipeline.after == [["python", "evaluate.py"]]


@pytest.mark.parametrize("other", [
    "echo hello", "python -c 'print(1)'", "python nope.py", "python train.py --epochs $N",
    "python train.py > out", "cd ..", "python train.py | sort", "python train.py $(date)",
    "python ../train.py", "python train.py --epochs 99", "python eval.py --dataset other",
    "python3 eval.py", "python eval.py --config missing.json", "python eval.py &",
    "python eval.py &&", "python eval.py --device cuda; echo x",
])
def test_script_rejected_as_a_whole(tmp_path, other):
    (tmp_path / "train.py").touch()
    (tmp_path / "eval.py").touch()
    spec = _script_spec(tmp_path, "python train.py --epochs 2\n" + other)
    assert not spec.experiment_command and not spec.command_candidates
    assert spec.warnings


def test_rank_uses_selected_task_dataset_model_and_configuration(tmp_path):
    plan = _plan(dataset="CIFAR-10")
    plan = ReproductionPlan.model_validate({
        **plan.model_dump(),
        "selected_experiment_id": "e1",
        "experiment_candidates": [{
            "candidate_id": "e1", "experiment_name": "CIFAR-10 evaluation",
            "dataset": "CIFAR-10", "model": "ResNet-18", "configuration": "size=32",
            "metric": plan.metric, "recommendation_score": 1, "recommendation_reason": "small",
        }],
    })
    for name in ("train", "evaluate", "demo"):
        (tmp_path / f"{name}.py").touch()
    expected = "python evaluate.py --dataset cifar10 --model resnet18 --size 32"
    candidates = [
        "pip install -r requirements.txt", "python demo.py", "python train.py",
        "python evaluate.py", expected.replace("32", "64"), expected.replace("18", "50"),
        expected.replace("cifar10", "mnist"), expected, expected,
    ]
    assert rank_commands(plan, candidates, tmp_path) == [expected.split()]


def test_equal_scores_leave_experiment_unset(tmp_path):
    (tmp_path / "train.py").touch()
    commands = ["python train.py --seed 1", "python train.py --seed 2"]
    spec = DefaultExperimentSpecBuilder().build(
        reproduction_plan=_plan(),
        repository_inspection=RepoInspectionResult(repo_url="test", run_commands=commands),
        environment_plan=_environment(), image_tag="local", repository_path=tmp_path,
    )
    assert spec.experiment_command is None and spec.warnings
    assert spec.command_candidates == [cmd.split() for cmd in commands]
    assert spec.mounts[0].read_only


@pytest.mark.parametrize("line", [
    "`python train.py`", "``python train.py``", "```python train.py```",
    "> - `$ python train.py`", "运行命令：`python train.py`。", "1. Run `python train.py`.",
])
def test_inline_run_commands_keep_source_location(tmp_path, line):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/train.py").touch()
    (tmp_path / "README.md").write_text(
        f"```python setup.py install```\n* Python 2.7 or 3.6\n{line}\n", encoding="utf-8",
    )
    inspection = RepositoryInspector().inspect(repository_path=tmp_path, repo_url="test")
    assert inspection.run_commands == ["python setup.py install", "python train.py"]
    assert inspection.entry_points[0].evidence[0].locator == "README.md:3"
    spec = DefaultExperimentSpecBuilder().build(
        reproduction_plan=_plan(), repository_inspection=inspection,
        environment_plan=_environment(), image_tag="local", repository_path=tmp_path,
    )
    assert spec.experiment_command == ["python", "train.py"] and spec.experiment_subdir == "src"


def test_unsupported_markup_does_not_become_executable(tmp_path):
    from app.repo_inspection.entrypoints import extract_run_commands

    (tmp_path / "train.py").touch()
    commands = extract_run_commands(
        "Avoid `python train.py`\n`python train.py` && echo done\n"
        "```python train.py | sh```\n`python train.py``\n"
        "Never use `train.py` for this experiment.\n"
    )
    assert not rank_commands(_plan(), [cmd for _, cmd in commands], tmp_path)


def test_qualified_nonstandard_script_and_training_reference(tmp_path):
    for name in ("citation", "download", "execute"):
        (tmp_path / f"{name}.py").touch()
    assert rank_commands(_plan(), [
        "python citation.py --dataset wrong", "python citation.py",
        "python download.py --dataset ETTh1", "python citation.py --dataset ETTh1",
    ], tmp_path) == [["python", "citation.py", "--dataset", "ETTh1"]]
    (tmp_path / "README.md").write_text(
        "Finally, `execute.py` may be used to execute a full training run.", encoding="utf-8",
    )
    inspection = RepositoryInspector().inspect(repository_path=tmp_path, repo_url="test")
    assert rank_commands(_plan(), inspection.run_commands, tmp_path) == [["python", "execute.py"]]
    script = next(e for e in inspection.entry_points if e.path == "execute.py")
    assert script.evidence[0].quote == (tmp_path / "README.md").read_text(encoding="utf-8")


def test_plan_can_prioritize_a_documented_command_but_cannot_supply_one(tmp_path):
    (tmp_path / "encoder.py").touch()
    plan = _plan()
    plan = ReproductionPlan.model_validate({
        **plan.model_dump(), "selected_experiment_id": "e",
        "experiment_candidates": [{
            "candidate_id": "e", "experiment_name": "node embedding",
            "model": "Encoder（CPU version）", "configuration":
                "dimensions=32, features=wl, run `python encoder.py --dimensions 32`",
            "metric": plan.metric, "recommendation_score": 1, "recommendation_reason": "fast",
        }],
    })
    options = ["python encoder.py --features wl", "python encoder.py --dimensions 32"]
    assert rank_commands(plan, options, tmp_path) == [options[1].split()]
    assert rank_commands(plan, [], tmp_path) == []
    plan.experiment_candidates[0].configuration = "dimensions=32, features=wl"
    assert rank_commands(plan, options, tmp_path) == [cmd.split() for cmd in options]


def test_multiline_readme_matches_task_and_keeps_arguments(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/run.py").touch()
    (tmp_path / "README.md").write_text(
        "cd src\n$ python -u run.py \\\n"
        "  --dataset ETTh1 --is_training 1 \\\n"
        "  --num_train_epochs=80\n"
        "cd src && python -u run.py --dataset ETTh1 --is_training 0\n",
        encoding="utf-8",
    )
    plan = _plan().model_copy(update={"experiment_name": "ETTh1 training"})
    inspection = RepositoryInspector().inspect(repository_path=tmp_path, repo_url="test")
    spec = DefaultExperimentSpecBuilder().build(
        reproduction_plan=plan, repository_inspection=inspection,
        environment_plan=_environment(), image_tag="local", repository_path=tmp_path,
    )
    assert spec.experiment_subdir == "src"
    assert spec.experiment_command == [
        "python", "-u", "run.py", "--dataset", "ETTh1", "--is_training", "1",
        "--num_train_epochs=80",
    ]
    assert limit_epochs(spec.experiment_command)[0][-1] == "--num_train_epochs=1"
    assert spec.experiment_command[-1] == "--num_train_epochs=80"


def test_never_use_truncated_or_conflicting_launch(tmp_path):
    (tmp_path / "train.py").write_text("if __name__ == '__main__': pass\n", encoding="utf-8")
    for command in ("python train.py \\", "python train.py \\\n\n--epochs 10"):
        (tmp_path / "README.md").write_text(command, encoding="utf-8")
        inspection = RepositoryInspector().inspect(repository_path=tmp_path, repo_url="test")
        assert not rank_commands(_plan(), inspection.run_commands, tmp_path)
    assert rank_commands(_plan(), [
        "python train.py --epochs 1 --epochs 100",
        "python train.py --task train --eval",
        "python train.py \\\n  --epochs 100 && echo done",
        "python -u -c 'print(1)'",
        "python train.py [--config FILE]",
    ], tmp_path) == []


@pytest.mark.parametrize("options", [
    ["--", "--epochs", "200"], ["--epochs", "2", "--max-epochs", "10"],
    ["--num_train_epochs=1.2"], ["--epochs"], ["--max_epochs", "-5"],
])
def test_minimal_never_guesses_epoch_count(options):
    assert limit_epochs(["python", "train.py", *options])[0] is None


@pytest.mark.parametrize("readme", [
    "Move to src folder\n> $ python main.py <optional command line arguements>",
    "$ cd src\n$ python main.py",
    "cd src && python main.py",
])
def test_documented_subdirectory_is_separate_from_mount(tmp_path, readme):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/main.py").touch()
    (tmp_path / "README.md").write_text(readme, encoding="utf-8")
    inspection = RepositoryInspector().inspect(repository_path=tmp_path, repo_url="test")
    spec = DefaultExperimentSpecBuilder().build(
        reproduction_plan=_plan(), repository_inspection=inspection,
        environment_plan=_environment(), image_tag="demo", repository_path=tmp_path,
    )
    assert spec.experiment_command == ["python", "main.py"]
    assert spec.experiment_subdir == "src"
    assert spec.workdir == spec.mounts[0].container_path == "/workspace"


def test_identical_commands_in_different_dirs_remain_ambiguous(tmp_path):
    entries = []
    for folder in ("a", "b"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "main.py").touch()
        entries.append(RepositoryEntryPoint(path=f"{folder}/main.py"))
    inspection = RepoInspectionResult(
        repo_url="test", run_commands=["$ python main.py <optional args>"], entry_points=entries,
    )
    spec = DefaultExperimentSpecBuilder().build(
        reproduction_plan=_plan(), repository_inspection=inspection,
        environment_plan=_environment(), image_tag="demo", repository_path=tmp_path,
    )
    assert spec.experiment_command is None
    assert spec.candidate_subdirs == ["a", "b"]


def test_configuration_is_resolved_from_execution_directory(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/train.py").touch()
    (tmp_path / "small.yaml").touch()
    (tmp_path / "large.yaml").touch()
    plan = _plan()
    plan = ReproductionPlan.model_validate({
        **plan.model_dump(), "selected_experiment_id": "e",
        "experiment_candidates": [{
            "candidate_id": "e", "experiment_name": "train", "configuration": "small.yaml",
            "metric": plan.metric, "recommendation_score": 1, "recommendation_reason": "fast",
        }],
    })
    prefix = "cd src && python train.py --config "
    assert rank_commands(plan, [prefix + v for v in (
        "../small.yaml", "../large.yaml", "missing.yaml", "../../other.yaml",
    )], tmp_path) == [["python", "train.py", "--config", "../small.yaml"]]


def test_subdirectory_syntax_never_runs_shell_or_drops_required_input(tmp_path):
    (tmp_path / "main.py").touch()
    assert not rank_commands(_plan(), [
        "cd ../outside && python main.py", "cd /tmp && python main.py",
        "cd . && python main.py && echo done", "python main.py <dataset>",
        "python main.py --config absent.json", "python main.py --config ../missing.yml",
        "python main.py <optional args> | sh",
    ], tmp_path)


def test_missing_and_unsafe_commands(tmp_path):
    (tmp_path / "train.py").touch()
    (tmp_path / "setup.py").touch()
    commands = [
        "python train.py | sh", "python ../train.py", "python train.py --token secret",
        "python train.py --help", "python -m pip install test", "python setup.py install",
        "python missing.py", "python train.py --dataset MNIST", "python -c 'print(1)'",
        "python train.py && python other.py", "python train.py --name '",
    ]
    assert rank_commands(_plan(), commands, tmp_path) == []
    assert rank_commands(_plan(), ["python -m train"], tmp_path) == [["python", "-m", "train"]]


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



def test_rank_matches_descriptive_dataset_and_model_with_data_option(
    tmp_path: Path,
) -> None:
    (tmp_path / "main").mkdir()
    (tmp_path / "main" / "1d_regression.py").touch()
    plan = _plan(dataset="1D Sines（合成数据）")
    plan = ReproductionPlan.model_validate({
        **plan.model_dump(),
        "selected_experiment_id": "e1",
        "experiment_candidates": [{
            "candidate_id": "e1",
            "experiment_name": "1D Sines 上 NDP 的 1D 回归复现",
            "dataset": "1D Sines（合成数据）",
            "model": "NDP（--model ndp）",
            "configuration": "1D 回归；30 epochs；batch size 5",
            "metric": plan.metric,
            "recommendation_score": 1,
            "recommendation_reason": "smallest reproducible experiment",
        }],
    })
    expected = (
        "python -m main.1d_regression --model ndp "
        "--exp_name ndp_sine --data sine --epochs 30"
    )
    commands = [
        "python -m main.1d_regression --model ndp --data linear --epochs 30",
        "python -m main.1d_regression --model np --data sine --epochs 30",
        expected,
    ]

    assert rank_commands(plan, commands, tmp_path) == [expected.split()]
