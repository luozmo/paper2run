from __future__ import annotations

from pathlib import Path

from app import config


def test_env_path_uses_non_empty_override(
    tmp_path: Path,
    monkeypatch,
) -> None:
    custom = tmp_path / "custom-runtime"
    monkeypatch.setenv("PAPER2RUN_TEST_PATH", str(custom))

    result = config._env_path(
        "PAPER2RUN_TEST_PATH",
        tmp_path / "default-runtime",
    )

    assert result == custom.resolve()


def test_env_path_falls_back_when_override_is_empty(
    tmp_path: Path,
    monkeypatch,
) -> None:
    default = tmp_path / "default-runtime"
    monkeypatch.setenv("PAPER2RUN_TEST_PATH", "")

    result = config._env_path("PAPER2RUN_TEST_PATH", default)

    assert result == default.resolve()


def test_discover_docker_bin_prefers_path(monkeypatch) -> None:
    monkeypatch.setattr(config.shutil, "which", lambda _: "/custom/docker")

    assert config._discover_docker_bin() == "/custom/docker"
