"""Content-addressed caches for paper analysis and reproduction planning."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from app.config import CACHE_DIR, GIT_BIN
from app.models import PaperReport, PdfDocument, RepoInspectionResult
from app.prompt_loader import PromptLoader
from app.reproduction.models import EnvironmentPlan, ReproductionPlan

CACHE_VERSION = 1
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
ModelT = TypeVar("ModelT", bound=BaseModel)


@dataclass(frozen=True, slots=True)
class CachedPaper:
    """Loaded paper extraction cache entry."""

    report: PaperReport
    pdf_document: PdfDocument
    paper_text: str


def task_fingerprint(
    prompt_loader: PromptLoader,
    task_name: str,
    schema: type[BaseModel],
    *,
    model: str,
    max_tokens: int,
    provider: str = "",
    extra: dict[str, Any] | None = None,
) -> str:
    """Fingerprint a prompt, schema, model, and optional stage settings."""
    material = {
        "cache_version": CACHE_VERSION,
        "base_rules": prompt_loader.load("base_rules"),
        "task_prompt": prompt_loader.load(task_name),
        "output_schema": schema.model_json_schema(),
        "model": model,
        "provider": provider,
        "max_tokens": max_tokens,
        "extra": extra or {},
    }
    return _sha256_json(material)


def content_fingerprint(value: Any) -> str:
    """Fingerprint a JSON-compatible value or Pydantic model."""
    payload = value.model_dump(mode="json") if isinstance(value, BaseModel) else value
    return _sha256_json(payload)


def repository_commit(repository_path: Path) -> str | None:
    """Return the checked-out Git commit, or None when it is unavailable."""
    try:
        completed = subprocess.run(
            [GIT_BIN, "-C", str(Path(repository_path).resolve()), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    commit = completed.stdout.strip()
    return commit or None


class PaperCache:
    """Store reusable artifacts under the project cache directory."""

    def __init__(self, root: Path | None = None) -> None:
        selected = (
            root
            if root is not None
            else (os.getenv("PAPER2RUN_CACHE_DIR") or CACHE_DIR)
        )
        self.root = Path(selected).expanduser().resolve()

    def file_sha256(self, path: Path) -> str:
        digest = hashlib.sha256()
        with Path(path).expanduser().resolve().open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def load_paper(
        self,
        pdf_sha256: str,
        *,
        extraction_fingerprint: str,
    ) -> CachedPaper | None:
        directory = self._paper_dir(pdf_sha256)
        meta = _read_json(directory / "meta.json")
        if not _meta_matches(
            meta,
            {
                "cache_version": CACHE_VERSION,
                "pdf_sha256": pdf_sha256,
                "extraction_fingerprint": extraction_fingerprint,
            },
        ):
            return None
        pdf_document = _read_model(
            directory / "paper_text.json",
            PdfDocument,
        )
        report = _read_model(directory / "paper_report.json", PaperReport)
        if pdf_document is None or report is None:
            return None
        paper_text = "\n\n".join(
            page.text for page in pdf_document.pages
        )
        return CachedPaper(
            report=report,
            pdf_document=pdf_document,
            paper_text=paper_text,
        )

    def save_paper(
        self,
        pdf_sha256: str,
        *,
        extraction_fingerprint: str,
        pdf_document: PdfDocument,
        report: PaperReport,
    ) -> None:
        directory = self._paper_dir(pdf_sha256)
        directory.mkdir(parents=True, exist_ok=True)
        _write_text(
            directory / "paper_text.json",
            pdf_document.model_dump_json(indent=2),
        )
        _write_text(
            directory / "paper_report.json",
            report.model_dump_json(indent=2),
        )
        _write_json(
            directory / "meta.json",
            {
                "cache_version": CACHE_VERSION,
                "pdf_sha256": pdf_sha256,
                "extraction_fingerprint": extraction_fingerprint,
                "created_at": _timestamp(),
            },
        )

    def load_repo_inspection(
        self,
        *,
        repo_url: str,
        repository_path: Path,
    ) -> RepoInspectionResult | None:
        commit = repository_commit(repository_path)
        if commit is None:
            return None
        directory = self._repo_dir(repo_url, commit)
        meta = _read_json(directory / "meta.json")
        if not _meta_matches(
            meta,
            {
                "cache_version": CACHE_VERSION,
                "repo_url": repo_url,
                "repository_commit": commit,
            },
        ):
            return None
        return _read_model(
            directory / "inspection.json",
            RepoInspectionResult,
        )

    def save_repo_inspection(
        self,
        *,
        repo_url: str,
        repository_path: Path,
        inspection: RepoInspectionResult,
    ) -> None:
        commit = repository_commit(repository_path)
        if commit is None:
            return
        directory = self._repo_dir(repo_url, commit)
        directory.mkdir(parents=True, exist_ok=True)
        _write_text(
            directory / "inspection.json",
            inspection.model_dump_json(indent=2),
        )
        _write_json(
            directory / "meta.json",
            {
                "cache_version": CACHE_VERSION,
                "repo_url": repo_url,
                "repository_commit": commit,
                "created_at": _timestamp(),
            },
        )

    def load_plan(
        self,
        pdf_sha256: str,
        *,
        plan_fingerprint: str,
        extraction_fingerprint: str,
        repository_url: str,
        repository_commit: str,
        repository_inspection: RepoInspectionResult,
    ) -> ReproductionPlan | None:
        directory = self._paper_dir(pdf_sha256)
        meta = _read_json(directory / "plan_meta.json")
        if not _meta_matches(
            meta,
            {
                "cache_version": CACHE_VERSION,
                "pdf_sha256": pdf_sha256,
                "extraction_fingerprint": extraction_fingerprint,
                "plan_fingerprint": plan_fingerprint,
                "repository_url": repository_url,
                "repository_commit": repository_commit,
                "repository_inspection_sha256": content_fingerprint(
                    repository_inspection
                ),
            },
        ):
            return None
        return _read_model(
            directory / "reproduction_plan.json",
            ReproductionPlan,
        )

    def save_plan(
        self,
        pdf_sha256: str,
        *,
        plan_fingerprint: str,
        extraction_fingerprint: str,
        repository_url: str,
        repository_commit: str,
        repository_inspection: RepoInspectionResult,
        plan: ReproductionPlan,
    ) -> None:
        directory = self._paper_dir(pdf_sha256)
        directory.mkdir(parents=True, exist_ok=True)
        _write_text(
            directory / "reproduction_plan.json",
            plan.model_dump_json(indent=2),
        )
        _write_json(
            directory / "plan_meta.json",
            {
                "cache_version": CACHE_VERSION,
                "pdf_sha256": pdf_sha256,
                "extraction_fingerprint": extraction_fingerprint,
                "plan_fingerprint": plan_fingerprint,
                "repository_url": repository_url,
                "repository_commit": repository_commit,
                "repository_inspection_sha256": content_fingerprint(
                    repository_inspection
                ),
                "created_at": _timestamp(),
            },
        )

    def load_environment(
        self,
        fingerprint: str,
    ) -> tuple[EnvironmentPlan, str] | None:
        directory = self._environment_dir(fingerprint)
        meta = _read_json(directory / "meta.json")
        if not _meta_matches(
            meta,
            {
                "cache_version": CACHE_VERSION,
                "fingerprint": fingerprint,
            },
        ):
            return None
        plan = _read_model(
            directory / "environment_plan.json",
            EnvironmentPlan,
        )
        dockerfile = directory / "Dockerfile"
        if plan is None or not dockerfile.is_file():
            return None
        try:
            dockerfile_text = dockerfile.read_text(encoding="utf-8")
        except OSError:
            return None
        return plan, dockerfile_text

    def save_environment(
        self,
        fingerprint: str,
        *,
        plan: EnvironmentPlan,
        dockerfile: str,
    ) -> None:
        directory = self._environment_dir(fingerprint)
        directory.mkdir(parents=True, exist_ok=True)
        _write_text(
            directory / "environment_plan.json",
            plan.model_dump_json(indent=2),
        )
        _write_text(directory / "Dockerfile", dockerfile)
        _write_json(
            directory / "meta.json",
            {
                "cache_version": CACHE_VERSION,
                "fingerprint": fingerprint,
                "created_at": _timestamp(),
            },
        )

    def _paper_dir(self, pdf_sha256: str) -> Path:
        if not _SHA256_PATTERN.fullmatch(pdf_sha256):
            raise ValueError("Invalid PDF SHA256 cache key")
        return self.root / "papers" / pdf_sha256

    def _repo_dir(self, repo_url: str, commit: str) -> Path:
        key = content_fingerprint(
            {"repo_url": repo_url, "repository_commit": commit}
        )
        return self.root / "repositories" / key

    def _environment_dir(self, fingerprint: str) -> Path:
        if not _SHA256_PATTERN.fullmatch(fingerprint):
            raise ValueError("Invalid environment cache key")
        return self.root / "environments" / fingerprint


def _sha256_json(value: Any) -> str:
    serialized = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _read_json(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _read_model(path: Path, model: type[ModelT]) -> ModelT | None:
    if not path.is_file():
        return None
    try:
        return model.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_json(path: Path, payload: Any) -> None:
    _write_text(
        path,
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
    )


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=path.name + ".",
        suffix=".tmp",
        dir=path.parent,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _meta_matches(meta: Any, expected: dict[str, Any]) -> bool:
    return isinstance(meta, dict) and all(
        meta.get(key) == value for key, value in expected.items()
    )


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()
