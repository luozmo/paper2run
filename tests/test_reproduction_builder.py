from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from app.reproduction import builder as builder_module
from app.reproduction.builder import build_docker_image


def _prepare_layout(tmp_path: Path) -> tuple[Path, Path]:
    environment_dir = (
        tmp_path / "jobs" / "job-1" / "workspace" / "environment"
    )
    repository_dir = (
        tmp_path / "jobs" / "job-1" / "repositories" / "owner--repo"
    )
    environment_dir.mkdir(parents=True)
    repository_dir.mkdir(parents=True)
    (environment_dir / "Dockerfile").write_text(
        "FROM scratch\nCOPY requirements.txt ./\n",
        encoding="utf-8",
    )
    (environment_dir / "environment_plan.json").write_text(
        json.dumps(
            {"build_context": "../../repositories/owner--repo"},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (repository_dir / "requirements.txt").write_text(
        "torch==1.8.0\n",
        encoding="utf-8",
    )
    return environment_dir, repository_dir


@pytest.mark.parametrize("same_job", [True, False])
def test_queue_build_context(tmp_path, same_job):
    base, repo = _prepare_layout(tmp_path)
    root = base.parent / "runs" / "0123456789ab" / "environment"
    root.mkdir(parents=True)
    if not same_job:
        repo = tmp_path / "jobs" / "job-2" / "repositories" / "other"
        repo.mkdir(parents=True)
    (root / "environment_plan.json").write_text(
        json.dumps({"build_context": os.path.relpath(repo, root)}),
        encoding="utf-8",
    )
    if same_job:
        assert builder_module._resolve_build_context(root) == repo
    else:
        with pytest.raises(ValueError, match="Build context must stay"):
            builder_module._resolve_build_context(root)


def test_build_uses_repository_root_as_context(
    tmp_path: Path,
    monkeypatch,
) -> None:
    environment_dir, repository_dir = _prepare_layout(tmp_path)
    captured: dict[str, object] = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["cwd"] = kwargs["cwd"]
        captured["env"] = kwargs["env"]
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(
        builder_module,
        "prepare_workspace_docker_config",
        lambda root: environment_dir / "docker-config",
    )
    monkeypatch.setattr(builder_module.subprocess, "run", fake_run)

    result = build_docker_image(
        environment_dir,
        "paper2run-test:latest",
        docker_bin="docker-test",
    )

    dockerfile = (environment_dir / "Dockerfile").resolve()
    assert result.status == "success"
    assert captured["command"] == [
        "docker-test",
        "build",
        "--file",
        str(dockerfile),
        "-t",
        "paper2run-test:latest",
        str(repository_dir.resolve()),
    ]
    assert Path(captured["cwd"]) == environment_dir.resolve()
    log_text = (environment_dir / "build.log").read_text(encoding="utf-8")
    assert f"# Dockerfile: {dockerfile}" in log_text
    assert f"# Build context: {repository_dir.resolve()}" in log_text


def test_build_rejects_context_outside_workspace(
    tmp_path: Path,
    monkeypatch,
) -> None:
    environment_dir = tmp_path / "environment"
    outside_dir = tmp_path / "outside"
    environment_dir.mkdir()
    outside_dir.mkdir()
    (environment_dir / "Dockerfile").write_text(
        "FROM scratch\n",
        encoding="utf-8",
    )
    (environment_dir / "environment_plan.json").write_text(
        json.dumps({"build_context": "../outside"}),
        encoding="utf-8",
    )

    called = False

    def fake_run(command, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("docker should not be invoked")

    monkeypatch.setattr(
        builder_module,
        "prepare_workspace_docker_config",
        lambda root: environment_dir / "docker-config",
    )
    monkeypatch.setattr(builder_module.subprocess, "run", fake_run)

    result = build_docker_image(
        environment_dir,
        "paper2run-test:latest",
        docker_bin="docker-test",
    )

    assert result.status == "failed"
    assert result.exit_code == 2
    assert "must stay inside" in (result.error_summary or "")
    assert called is False
    assert "Invalid build context" in (
        environment_dir / "build.log"
    ).read_text(encoding="utf-8")


def test_build_requires_context_in_existing_plan(
    tmp_path: Path,
    monkeypatch,
) -> None:
    environment_dir = tmp_path / "environment"
    environment_dir.mkdir()
    (environment_dir / "Dockerfile").write_text(
        "FROM scratch\n",
        encoding="utf-8",
    )
    (environment_dir / "environment_plan.json").write_text(
        json.dumps({}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        builder_module,
        "prepare_workspace_docker_config",
        lambda root: environment_dir / "docker-config",
    )
    monkeypatch.setattr(
        builder_module.subprocess,
        "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("docker should not be invoked")
        ),
    )

    result = build_docker_image(
        environment_dir,
        "paper2run-test:latest",
        docker_bin="docker-test",
    )

    assert result.status == "failed"
    assert "requires a non-empty build_context" in (
        result.error_summary or ""
    )
