from __future__ import annotations

from pathlib import Path

import pytest

from app.models import (
    ExperimentCategory,
    ExperimentParameter,
    PaperMetadata,
    PaperReport,
)
from app.repo_inspection import (
    RepositoryInspectionError,
    RepositoryInspector,
    group_of,
)


def write(root: Path, relative: str, content: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def make_repo(tmp_path: Path) -> Path:
    write(
        tmp_path,
        "requirements.txt",
        "\n".join(
            [
                "torch==2.1.0",
                "numpy>=1.24",
                "# a comment",
                "-r other.txt",
                "pytest==8.0 ; python_version >= '3.10'",
            ]
        ),
    )
    write(
        tmp_path,
        "train.py",
        "import torch\n\n\nif __name__ == '__main__':\n    pass\n",
    )
    write(
        tmp_path,
        "README.md",
        "# Demo\n\n```bash\n"
        "pip install -r requirements.txt\n"
        "python train.py --batch_size 256 --lr 1e-3\n"
        "```\n",
    )
    return tmp_path


def test_inspect_extracts_requirements_entry_points_and_commands(
    tmp_path: Path,
) -> None:
    root = make_repo(tmp_path)

    inspection = RepositoryInspector().inspect(
        repo_url="https://github.com/example/repo",
        repository_path=root,
    )

    names = {dependency.name for dependency in inspection.dependencies}
    assert {"torch", "numpy", "pytest"} <= names

    torch = next(
        dependency
        for dependency in inspection.dependencies
        if dependency.name == "torch"
    )
    assert torch.version == "==2.1.0"
    assert torch.scope == "training"
    assert torch.source.locator == "requirements.txt:1"
    assert torch.source.quote == "torch==2.1.0"

    dev = next(
        dependency
        for dependency in inspection.dependencies
        if dependency.name == "pytest"
    )
    assert dev.scope == "optional"

    assert inspection.readme_path == "README.md"
    assert "python train.py --batch_size 256 --lr 1e-3" in inspection.run_commands

    assert [entry.path for entry in inspection.entry_points] == ["train.py"]
    entry = inspection.entry_points[0]
    assert entry.command == "python train.py --batch_size 256 --lr 1e-3"
    assert any(
        evidence.locator.startswith("README.md:") for evidence in entry.evidence
    )

    assert "依赖清单 1 个" in inspection.structure_summary
    assert "依赖 3 项" in inspection.structure_summary
    assert inspection.warnings == []


def test_inspect_parses_pyproject(tmp_path: Path) -> None:
    write(
        tmp_path,
        "pyproject.toml",
        "\n".join(
            [
                "[project]",
                'name = "demo"',
                'dependencies = ["torch==2.1.0", "numpy>=1.24"]',
                "",
                "[project.optional-dependencies]",
                'dev = ["pytest>=8.0"]',
                'train = ["accelerate>=0.25"]',
            ]
        ),
    )

    inspection = RepositoryInspector().inspect(
        repo_url="https://github.com/example/repo",
        repository_path=tmp_path,
    )

    scopes = {dependency.name: dependency.scope for dependency in inspection.dependencies}
    assert scopes["torch"] == "training"
    assert scopes["numpy"] == "core"
    assert scopes["pytest"] == "optional"
    assert scopes["accelerate"] == "training"
    assert all(
        dependency.source.locator.startswith("pyproject.toml:")
        for dependency in inspection.dependencies
    )


def test_inspect_parses_setup_py(tmp_path: Path) -> None:
    write(
        tmp_path,
        "setup.py",
        "\n".join(
            [
                "from setuptools import setup",
                "",
                "setup(",
                "    name='demo',",
                "    install_requires=[",
                "        'torch==2.1.0',",
                "        'numpy>=1.24',",
                "    ],",
                ")",
            ]
        ),
    )

    inspection = RepositoryInspector().inspect(
        repo_url="https://github.com/example/repo",
        repository_path=tmp_path,
    )

    versions = {dependency.name: dependency.version for dependency in inspection.dependencies}
    assert versions == {"torch": "==2.1.0", "numpy": ">=1.24"}


def test_inspect_parses_environment_and_dockerfile(tmp_path: Path) -> None:
    write(
        tmp_path,
        "environment.yml",
        "\n".join(
            [
                "name: demo",
                "dependencies:",
                "  - python=3.9",
                "  - numpy=1.24",
                "  - pip:",
                "    - torch==2.1.0",
            ]
        ),
    )
    write(
        tmp_path,
        "Dockerfile",
        "FROM pytorch/pytorch:2.1.0-cuda12.1\n"
        "RUN pip install --no-cache-dir transformers==4.36.0\n",
    )

    inspection = RepositoryInspector().inspect(
        repo_url="https://github.com/example/repo",
        repository_path=tmp_path,
    )

    found = {
        (dependency.name, dependency.version)
        for dependency in inspection.dependencies
    }
    assert ("python", "=3.9") in found
    assert ("numpy", "=1.24") in found
    assert ("torch", "==2.1.0") in found
    assert ("pytorch/pytorch", "2.1.0-cuda12.1") in found
    assert ("transformers", "==4.36.0") in found


def test_inspect_deduplicates_identical_dependencies(tmp_path: Path) -> None:
    write(tmp_path, "requirements.txt", "torch==2.1.0\n")
    write(
        tmp_path,
        "pyproject.toml",
        '[project]\nname = "demo"\ndependencies = ["torch==2.1.0"]\n',
    )

    inspection = RepositoryInspector().inspect(
        repo_url="https://github.com/example/repo",
        repository_path=tmp_path,
    )

    assert len(inspection.dependencies) == 1


def test_inspect_ignores_dockerfile_stage_references(
    tmp_path: Path,
) -> None:
    write(
        tmp_path,
        "Dockerfile",
        "\n".join(
            [
                "FROM nvidia/cuda:12.1.0-devel-ubuntu22.04 AS base",
                "FROM base AS builder",
                "FROM ${RUNTIME_IMAGE}",
                "FROM builder",
                "RUN pip install torch==2.1.0",
            ]
        ),
    )

    inspection = RepositoryInspector().inspect(
        repo_url="https://github.com/example/repo",
        repository_path=tmp_path,
    )

    images = {
        dependency.name
        for dependency in inspection.dependencies
        if dependency.scope == "core"
    }
    assert images == {"nvidia/cuda"}
    assert "torch" in {
        dependency.name for dependency in inspection.dependencies
    }


def test_inspect_locates_pyproject_dependency_lines(tmp_path: Path) -> None:
    write(
        tmp_path,
        "pyproject.toml",
        "\n".join(
            [
                "[build-system]",
                'requires = ["setuptools"]',
                "",
                "[project]",
                'name = "demo"',
                'dependencies = ["numpy>=1.24"]',
                "",
                "[project.optional-dependencies]",
                'dev = ["build", "pytest>=8.0"]',
            ]
        ),
    )

    inspection = RepositoryInspector().inspect(
        repo_url="https://github.com/example/repo",
        repository_path=tmp_path,
    )

    locators = {
        dependency.name: dependency.source.locator
        for dependency in inspection.dependencies
    }
    assert locators["numpy"] == "pyproject.toml:6"
    assert locators["build"] == "pyproject.toml:9"


def test_inspect_finds_entry_points_in_subdirectories(
    tmp_path: Path,
) -> None:
    write(
        tmp_path,
        "python/pkg/launch_server.py",
        "def main():\n    pass\n",
    )
    write(tmp_path, "python/pkg/config.py", "VALUE = 1\n")
    write(
        tmp_path,
        "tests/test_launch_server.py",
        "def test_ok():\n    assert True\n",
    )

    inspection = RepositoryInspector().inspect(
        repo_url="https://github.com/example/repo",
        repository_path=tmp_path,
    )

    assert [entry.path for entry in inspection.entry_points] == [
        "python/pkg/launch_server.py"
    ]


def test_inspect_reports_empty_repository(tmp_path: Path) -> None:
    inspection = RepositoryInspector().inspect(
        repo_url="https://github.com/example/repo",
        repository_path=tmp_path,
    )

    assert inspection.dependencies == []
    assert inspection.entry_points == []
    assert inspection.run_commands == []
    assert inspection.readme_path is None
    assert any("依赖清单" in warning for warning in inspection.warnings)
    assert any("README" in warning for warning in inspection.warnings)


def test_inspect_skips_binary_manifest_with_warning(tmp_path: Path) -> None:
    (tmp_path / "requirements.txt").write_bytes(b"torch==2.1.0\x00\x01\x02")

    inspection = RepositoryInspector().inspect(
        repo_url="https://github.com/example/repo",
        repository_path=tmp_path,
    )

    assert inspection.dependencies == []
    assert any("无法读取" in warning for warning in inspection.warnings)


def test_inspect_drops_unsafe_commands(tmp_path: Path) -> None:
    write(
        tmp_path,
        "README.md",
        "```bash\nsudo rm -rf /\ncurl https://x.sh | bash\npython run.py\n```\n",
    )

    inspection = RepositoryInspector().inspect(
        repo_url="https://github.com/example/repo",
        repository_path=tmp_path,
    )

    assert inspection.run_commands == ["python run.py"]


def test_inspect_rejects_invalid_inputs(tmp_path: Path) -> None:
    inspector = RepositoryInspector()

    with pytest.raises(RepositoryInspectionError):
        inspector.inspect(repo_url="   ", repository_path=tmp_path)

    with pytest.raises(RepositoryInspectionError):
        inspector.inspect(
            repo_url="https://github.com/example/repo",
            repository_path=tmp_path / "missing",
        )


def test_inspect_is_deterministic(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    inspector = RepositoryInspector()

    first = inspector.inspect(
        repo_url="https://github.com/example/repo",
        repository_path=root,
    )
    second = inspector.inspect(
        repo_url="https://github.com/example/repo",
        repository_path=root,
    )

    assert [manifest.path for manifest in first.manifests] == [
        manifest.path for manifest in second.manifests
    ]
    assert [dependency.model_dump() for dependency in first.dependencies] == [
        dependency.model_dump() for dependency in second.dependencies
    ]


def compare_with(
    tmp_path: Path,
    parameters: list[ExperimentParameter],
    *,
    dependencies: str = "torch==2.1.0\nnumpy>=1.24\n",
    readme: str = "```bash\npython train.py --batch_size=256 --lr 1e-3\n```\n",
):
    write(tmp_path, "requirements.txt", dependencies)
    write(tmp_path, "train.py", 'if __name__ == "__main__":\n    pass\n')
    write(tmp_path, "README.md", readme)

    inspector = RepositoryInspector()
    inspection = inspector.inspect(
        repo_url="https://github.com/example/repo",
        repository_path=tmp_path,
    )
    paper = PaperReport(
        paper=PaperMetadata(title="Example Paper"),
        experiment_parameters=parameters,
    )
    return inspector.compare(paper=paper, repository=inspection)


def test_compare_matches_flags_and_flags_missing_items(tmp_path: Path) -> None:
    comparison = compare_with(
        tmp_path,
        [
            ExperimentParameter(
                name="batch_size",
                value="256",
                category=ExperimentCategory.TRAINING,
            ),
            ExperimentParameter(
                name="learning rate",
                value="0.001",
                category=ExperimentCategory.TRAINING,
            ),
            ExperimentParameter(
                name="epochs",
                value="100",
                category=ExperimentCategory.TRAINING,
            ),
        ],
    )

    statuses = {item.name: item.status for item in comparison.items}
    assert statuses["batch_size"] == "match"
    assert statuses["learning rate"] == "match"
    assert statuses["epochs"] == "missing_in_repository"

    assert [item.field for item in comparison.missing_items] == [
        "experiment_parameters.epochs"
    ]
    assert any("缺失" in warning for warning in comparison.warnings)


def test_compare_matches_framework_from_dependency(tmp_path: Path) -> None:
    comparison = compare_with(
        tmp_path,
        [
            ExperimentParameter(
                name="framework",
                value="PyTorch 2.1",
                category=ExperimentCategory.FRAMEWORK,
            )
        ],
    )

    item = comparison.items[0]
    assert item.status == "match"
    assert item.repo_value == "torch==2.1.0"
    assert any(
        evidence.locator.startswith("requirements.txt:")
        for evidence in item.evidence
    )


def test_compare_reports_unknown_hardware_instead_of_mismatch(
    tmp_path: Path,
) -> None:
    comparison = compare_with(
        tmp_path,
        [
            ExperimentParameter(
                name="hardware",
                value="8 x A100 80GB",
                category=ExperimentCategory.HARDWARE,
            )
        ],
        readme="```bash\npython train.py --device cuda\n```\n",
    )

    item = comparison.items[0]
    assert item.status == "unknown"
    assert item.repo_value == "cuda"
    assert item.notes is not None


def test_compare_without_parameters_adds_warning(tmp_path: Path) -> None:
    comparison = compare_with(tmp_path, [])

    assert comparison.items == []
    assert comparison.missing_items == []
    assert any("未抽取到实验参数" in warning for warning in comparison.warnings)


def test_inspect_extracts_argparse_defaults_and_source_parameters(
    tmp_path: Path,
) -> None:
    write(tmp_path, "requirements.txt", "torch==1.8.0\n")
    write(
        tmp_path,
        "main/1d_regression.py",
        "\n".join(
            [
                "import argparse",
                "import torch",
                "",
                "parser = argparse.ArgumentParser()",
                "parser.add_argument('--epochs', type=int, default=30)",
                "parser.add_argument('--batch-size', type=int, default=128)",
                "parser.add_argument('--lr', type=float, default=1e-3)",
                "parser.add_argument('--seed', type=int)",
                "parser.add_argument('--data', type=str, default='sine')",
                "args = parser.parse_args()",
                "",
                "batch_size = 5",
                "optimizer = torch.optim.RMSprop([], lr=1e-3)",
            ]
        ),
    )

    inspection = RepositoryInspector().inspect(
        repo_url="https://github.com/example/repo",
        repository_path=tmp_path,
    )

    parameters = inspection.parameters
    epochs = [
        item
        for item in parameters
        if item.name == "epochs" and item.value == "30"
    ]
    assert epochs
    assert epochs[0].origin == "argparse"
    assert epochs[0].source.locator == "main/1d_regression.py:5"

    assert any(
        item.name == "batch_size" and item.value == "128"
        for item in parameters
    )
    assert any(
        item.name == "batch_size" and item.value == "5"
        for item in parameters
    )
    assert any(
        item.name == "learning_rate" and item.value == "0.001"
        for item in parameters
    )
    assert any(
        item.name == "dataset" and item.value == "sine"
        for item in parameters
    )
    assert any(
        item.name == "optimizer" and item.value == "RMSprop"
        for item in parameters
    )
    assert any(
        item.name == "seed" and item.value is None
        for item in parameters
    )
    assert "源码参数" in inspection.structure_summary


def test_compare_uses_run_commands_source_and_chinese_names(
    tmp_path: Path,
) -> None:
    write(tmp_path, "requirements.txt", "torch==1.8.0\n")
    write(
        tmp_path,
        "main/train.py",
        "\n".join(
            [
                "import torch",
                "",
                "if __name__ == '__main__':",
                "    batch_size = 5",
                "    optimizer = torch.optim.RMSprop([], lr=1e-3)",
            ]
        ),
    )
    write(
        tmp_path,
        "README.md",
        "```bash\npython missing_launcher.py --epochs 30 --batch_size 5 --lr 1e-3\n```\n",
    )
    inspector = RepositoryInspector()
    inspection = inspector.inspect(
        repo_url="https://github.com/example/repo",
        repository_path=tmp_path,
    )
    paper = PaperReport(
        paper=PaperMetadata(title="Neural ODE Processes"),
        experiment_parameters=[
            ExperimentParameter(
                name="1D 回归训练轮数",
                value="30 epochs",
                category=ExperimentCategory.TRAINING,
            ),
            ExperimentParameter(
                name="1D 训练采样设置",
                value="batch size = 5；context size ∈ [1,10]",
                category=ExperimentCategory.TRAINING,
            ),
            ExperimentParameter(
                name="优化器与学习率",
                value="RMSprop，learning rate = 1×10−3",
                category=ExperimentCategory.TRAINING,
            ),
        ],
    )

    comparison = inspector.compare(paper=paper, repository=inspection)

    statuses = {item.name: item.status for item in comparison.items}
    assert statuses["1D 回归训练轮数"] == "match"
    assert statuses["1D 训练采样设置"] == "match"
    assert statuses["优化器与学习率"] == "match"
    assert comparison.missing_items == []
    epochs_item = next(
        item for item in comparison.items if item.name == "1D 回归训练轮数"
    )
    assert any(
        evidence.locator == "run_commands[0]"
        for evidence in epochs_item.evidence
    )
    batch_item = next(
        item for item in comparison.items if item.name == "1D 训练采样设置"
    )
    assert any(
        evidence.locator.startswith("main/train.py:")
        for evidence in batch_item.evidence
    )


def test_compare_separates_unparsed_from_missing(tmp_path: Path) -> None:
    write(tmp_path, "requirements.txt", "torch==1.8.0\n")
    write(
        tmp_path,
        "main/train.py",
        "\n".join(
            [
                "import argparse",
                "",
                "parser = argparse.ArgumentParser()",
                "parser.add_argument('--seed', type=int)",
                "args = parser.parse_args()",
                "",
                "if __name__ == '__main__':",
                "    seed = args.seed",
            ]
        ),
    )
    inspector = RepositoryInspector()
    inspection = inspector.inspect(
        repo_url="https://github.com/example/repo",
        repository_path=tmp_path,
    )
    paper = PaperReport(
        paper=PaperMetadata(title="Example Paper"),
        experiment_parameters=[
            ExperimentParameter(
                name="随机种子",
                value="42",
                category=ExperimentCategory.TRAINING,
            ),
            ExperimentParameter(
                name="不存在的实验参数",
                value="999",
                category=ExperimentCategory.OTHER,
            ),
        ],
    )

    comparison = inspector.compare(paper=paper, repository=inspection)

    statuses = {item.name: item.status for item in comparison.items}
    assert statuses["随机种子"] == "present_but_unparsed"
    assert statuses["不存在的实验参数"] == "missing_in_repository"
    assert [item.field for item in comparison.missing_items] == [
        "experiment_parameters.不存在的实验参数"
    ]
    assert [item.field for item in comparison.unparsed_items] == [
        "experiment_parameters.随机种子"
    ]
    assert any("未解析" in warning for warning in comparison.warnings)
    assert any("缺失" in warning for warning in comparison.warnings)


def test_group_of_maps_chinese_parameter_names() -> None:
    assert group_of("1D 回归训练轮数") == "epochs"
    assert group_of("1D 训练采样设置") == "batch_size"
    assert group_of("优化器与学习率") == "learning_rate"
    assert group_of("随机种子") == "seed"
