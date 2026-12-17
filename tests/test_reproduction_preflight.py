from __future__ import annotations

import subprocess
from pathlib import Path

from app.reproduction import preflight as preflight_module
from app.reproduction.preflight import preflight_base_image


def test_preflight_uses_local_image_without_pulling(
    tmp_path: Path,
    monkeypatch,
) -> None:
    environment_dir = tmp_path / "environment"
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(
        preflight_module,
        "prepare_workspace_docker_config",
        lambda root: environment_dir / "docker-config",
    )
    monkeypatch.setattr(preflight_module.subprocess, "run", fake_run)

    result = preflight_base_image(
        base_image="python:3.8.5-slim",
        environment_dir=environment_dir,
        docker_bin="docker-test",
    )

    assert result.status == "local"
    assert calls == [["docker-test", "image", "inspect", "python:3.8.5-slim"]]
    assert not (environment_dir / "preflight_pull.log").exists()
    assert (environment_dir / "preflight.json").is_file()


def test_preflight_pulls_missing_image(
    tmp_path: Path,
    monkeypatch,
) -> None:
    environment_dir = tmp_path / "environment"
    responses = iter([1, 0])
    calls: list[list[str]] = []
    progress_messages: list[str] = []

    def fake_run(command, **kwargs):
        calls.append(command)
        returncode = next(responses)
        return subprocess.CompletedProcess(command, returncode)

    monkeypatch.setattr(
        preflight_module,
        "prepare_workspace_docker_config",
        lambda root: environment_dir / "docker-config",
    )
    monkeypatch.setattr(preflight_module.subprocess, "run", fake_run)

    result = preflight_base_image(
        base_image="python:3.8.5-slim",
        environment_dir=environment_dir,
        docker_bin="docker-test",
        progress=progress_messages.append,
    )

    assert result.status == "pulled"
    assert result.log_path == "preflight_pull.log"
    assert calls == [
        ["docker-test", "image", "inspect", "python:3.8.5-slim"],
        ["docker-test", "pull", "python:3.8.5-slim"],
    ]
    assert any("docker pull" in message for message in progress_messages)
    assert (environment_dir / "preflight_pull.log").is_file()
    assert (environment_dir / "preflight.json").is_file()


def test_preflight_reports_unavailable_when_pull_fails(
    tmp_path: Path,
    monkeypatch,
) -> None:
    environment_dir = tmp_path / "environment"

    def fake_run(command, **kwargs):
        if command[1] == "image":
            return subprocess.CompletedProcess(command, 1)
        stream = kwargs.get("stdout")
        if stream is not None:
            stream.write(
                "Error response from daemon: Get https://registry-1.docker.io/v2/: timeout\n"
            )
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(
        preflight_module,
        "prepare_workspace_docker_config",
        lambda root: environment_dir / "docker-config",
    )
    monkeypatch.setattr(preflight_module.subprocess, "run", fake_run)

    result = preflight_base_image(
        base_image="python:3.8.5-slim",
        environment_dir=environment_dir,
        docker_bin="docker-test",
    )

    assert result.status == "unavailable"
    assert "无法拉取基础镜像" in result.detail
    assert "timeout" in result.detail
    assert result.log_path == "preflight_pull.log"
    assert "timeout" in (
        environment_dir / "preflight_pull.log"
    ).read_text(encoding="utf-8")