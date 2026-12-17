"""Independent checks for reproduction artifacts."""

from __future__ import annotations

import subprocess
from pathlib import Path

from app.reproduction.models import EnvironmentBuildResult


class ReproductionVerificationError(RuntimeError):
    """Raised when an Agent-produced artifact fails independent verification."""


def verify_environment_build(
    environment_dir: Path,
    result: EnvironmentBuildResult,
    *,
    docker_bin: str = "docker",
) -> None:
    """Verify build logs and an independently reported successful image."""
    root = Path(environment_dir).resolve()
    log_path = (root / result.log_path).resolve()
    if root not in log_path.parents:
        raise ReproductionVerificationError("Build log path escapes environment")
    if not log_path.is_file():
        raise ReproductionVerificationError(f"Missing build log: {log_path}")

    if result.status != "success":
        return

    try:
        completed = subprocess.run(
            [docker_bin, "image", "inspect", result.image_tag],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ReproductionVerificationError(
            f"Unable to inspect built image: {exc}"
        ) from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise ReproductionVerificationError(
            f"Agent reported success but image is missing: {detail}"
        )
