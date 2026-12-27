"""Project-wide configuration.

Secrets are intentionally not defined here.
DeepSeek credentials are loaded by DSH from its DSH_HOME.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS_DIR = PROJECT_ROOT / "artifacts"
JOBS_DIR = ARTIFACTS_DIR / "dsh-workspace" / "jobs"


def _env_path(name: str, default: Path) -> Path:
    raw_value = os.getenv(name)
    value = raw_value if raw_value else default
    return Path(value).expanduser().resolve()


CACHE_DIR = _env_path("PAPER2RUN_CACHE_DIR", ARTIFACTS_DIR / "cache")


def _discover_docker_bin() -> str:
    in_path = shutil.which("docker")
    if in_path:
        return in_path
    if os.name == "nt":
        program_files = os.getenv("ProgramFiles")
        if program_files:
            candidate = (
                Path(program_files)
                / "Docker"
                / "Docker"
                / "resources"
                / "bin"
                / "docker.exe"
            )
            if candidate.is_file():
                return str(candidate)
    return "docker"


DEFAULT_DSH_BIN = (
    ARTIFACTS_DIR
    / "dsh-runtime"
    / "node_modules"
    / ".bin"
    / ("dsh.cmd" if os.name == "nt" else "dsh")
)

DSH_BIN = _env_path("PAPER2RUN_DSH_BIN", DEFAULT_DSH_BIN)

DEFAULT_NODE_DIR = ARTIFACTS_DIR / "dsh-runtime" / "node"
DEFAULT_NODE_BIN = (
    DEFAULT_NODE_DIR / "node.exe"
    if os.name == "nt"
    else DEFAULT_NODE_DIR / "bin" / "node"
)
NODE_BIN = _env_path("PAPER2RUN_NODE_BIN", DEFAULT_NODE_BIN)

DSH_HOME = _env_path(
    "PAPER2RUN_DSH_HOME",
    ARTIFACTS_DIR / "dsh-home-sdk",
)

DSH_PROVIDER = (
    os.getenv("PAPER2RUN_DSH_PROVIDER") or "deepseek-official"
)
DSH_MODEL = os.getenv("PAPER2RUN_DSH_MODEL") or "deepseek-v4-flash"
DSH_PROFILE = os.getenv("PAPER2RUN_DSH_PROFILE") or "sdk"
DSH_MAX_TOKENS = int(os.getenv("PAPER2RUN_DSH_MAX_TOKENS", "32768"))

REQUEST_TIMEOUT_SECONDS = float(
    os.getenv("PAPER2RUN_REQUEST_TIMEOUT_SECONDS", "300")
)

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
GITHUB_API_URL = (
    os.getenv("PAPER2RUN_GITHUB_API_URL") or "https://api.github.com"
)
GIT_BIN = os.getenv("PAPER2RUN_GIT_BIN") or "git"
DEFAULT_DOCKER_BIN = _discover_docker_bin()
DOCKER_BIN = os.getenv("PAPER2RUN_DOCKER_BIN") or DEFAULT_DOCKER_BIN


def ensure_runtime_directories() -> None:
    """Create runtime directories that are ignored by Git."""
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    DSH_HOME.mkdir(parents=True, exist_ok=True)
