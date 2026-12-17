"""Create an isolated, writable Docker CLI config for a workspace."""

from __future__ import annotations

import json
import shutil
from pathlib import Path


def prepare_workspace_docker_config(
    environment_dir: Path,
    *,
    source_home: Path | None = None,
) -> Path:
    """Copy only Docker context metadata, never host credentials."""
    root = Path(environment_dir).resolve()
    destination = root / "docker-config"
    destination.mkdir(parents=True, exist_ok=True)

    source = (
        Path(source_home).resolve()
        if source_home is not None
        else (Path.home() / ".docker").resolve()
    )
    context_name = "default"
    source_config = source / "config.json"
    if source_config.is_file():
        try:
            payload = json.loads(source_config.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        if isinstance(payload, dict) and isinstance(
            payload.get("currentContext"), str
        ):
            context_name = payload["currentContext"]

    source_contexts = source / "contexts"
    if source_contexts.is_dir():
        shutil.copytree(
            source_contexts,
            destination / "contexts",
            dirs_exist_ok=True,
        )

    (destination / "config.json").write_text(
        json.dumps({"currentContext": context_name}, indent=2) + "\n",
        encoding="utf-8",
    )
    return destination
