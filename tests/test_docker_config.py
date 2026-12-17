from __future__ import annotations

import json
from pathlib import Path

from app.reproduction.docker_config import prepare_workspace_docker_config


def test_prepare_workspace_docker_config_excludes_credentials(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source-docker"
    source.mkdir()
    (source / "config.json").write_text(
        json.dumps(
            {
                "auths": {"registry.example": {"auth": "secret"}},
                "currentContext": "desktop-linux",
            }
        ),
        encoding="utf-8",
    )
    meta = source / "contexts" / "meta" / "abc"
    meta.mkdir(parents=True)
    (meta / "meta.json").write_text("{}", encoding="utf-8")
    (source / ".token_seed").write_text("secret", encoding="utf-8")

    destination = prepare_workspace_docker_config(
        tmp_path / "environment",
        source_home=source,
    )

    assert json.loads(
        (destination / "config.json").read_text(encoding="utf-8")
    ) == {"currentContext": "desktop-linux"}
    assert (destination / "contexts" / "meta" / "abc" / "meta.json").is_file()
    assert not (destination / ".token_seed").exists()
    assert "secret" not in (destination / "config.json").read_text(
        encoding="utf-8"
    )


def test_prepare_workspace_docker_config_uses_docker_config_env(
    tmp_path: Path,
    monkeypatch,
) -> None:
    source = tmp_path / "custom-docker"
    source.mkdir()
    (source / "config.json").write_text(
        json.dumps({"currentContext": "custom-context"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("DOCKER_CONFIG", str(source))

    destination = prepare_workspace_docker_config(tmp_path / "environment")

    assert json.loads(
        (destination / "config.json").read_text(encoding="utf-8")
    ) == {"currentContext": "custom-context"}
