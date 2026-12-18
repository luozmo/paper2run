from __future__ import annotations

from pathlib import Path

from app import cache as cache_module
from app.cache import PaperCache, task_fingerprint
from app.models import (
    PaperMetadata,
    PaperReport,
    PdfDocument,
    PdfPage,
    RepoInspectionResult,
)
from app.prompt_loader import PromptLoader
from app.reproduction.models import EnvironmentPlan, ReproductionPlan


def _report() -> PaperReport:
    return PaperReport(paper=PaperMetadata(title="Example Paper"))


def _pdf() -> PdfDocument:
    return PdfDocument(
        path="paper.pdf",
        page_count=1,
        pages=[PdfPage(page_number=1, text="Full paper text")],
    )


def _inspection() -> RepoInspectionResult:
    return RepoInspectionResult(
        repo_url="https://github.com/example/repo",
        run_commands=["python train.py"],
    )


def _plan() -> ReproductionPlan:
    return ReproductionPlan(
        paper_title="Example Paper",
        repository_url="https://github.com/example/repo",
        repository_status="likely_official",
        experiment_name="Example experiment",
        dataset="Example dataset",
        selection_reason="smallest experiment",
        metric={
            "name": "MSE",
            "paper_value": 0.1,
            "paper_value_text": "0.1",
            "evidence": [{"locator": "Table 1", "quote": "0.1"}],
        },
        tolerance_relative=0.1,
        tolerance_reason="test tolerance",
        success_definition="obtain metric",
        steps=[{"id": "S1", "goal": "run experiment"}],
    )


def test_paper_cache_round_trip_and_fingerprint_invalidation(
    tmp_path: Path,
) -> None:
    cache = PaperCache(root=tmp_path / "cache")
    pdf_sha = "a" * 64

    cache.save_paper(
        pdf_sha,
        extraction_fingerprint="extract-v1",
        pdf_document=_pdf(),
        report=_report(),
    )

    loaded = cache.load_paper(
        pdf_sha,
        extraction_fingerprint="extract-v1",
    )
    assert loaded is not None
    assert loaded.paper_text == "Full paper text"
    assert loaded.report.paper.title == "Example Paper"
    assert cache.load_paper(
        pdf_sha,
        extraction_fingerprint="extract-v2",
    ) is None


def test_repo_inspection_cache_round_trip_and_commit_invalidation(
    tmp_path: Path,
    monkeypatch,
) -> None:
    cache = PaperCache(root=tmp_path / "cache")
    monkeypatch.setattr(cache_module, "repository_commit", lambda _: "commit-a")
    repo_path = tmp_path / "repo"
    repo_path.mkdir()

    cache.save_repo_inspection(
        repo_url="https://github.com/example/repo",
        repository_path=repo_path,
        inspection=_inspection(),
    )

    loaded = cache.load_repo_inspection(
        repo_url="https://github.com/example/repo",
        repository_path=repo_path,
    )
    assert loaded is not None
    assert loaded.run_commands == ["python train.py"]

    monkeypatch.setattr(cache_module, "repository_commit", lambda _: "commit-b")
    assert cache.load_repo_inspection(
        repo_url="https://github.com/example/repo",
        repository_path=repo_path,
    ) is None


def test_plan_cache_round_trip_and_plan_invalidation(tmp_path: Path) -> None:
    cache = PaperCache(root=tmp_path / "cache")
    pdf_sha = "b" * 64
    inspection = _inspection()
    plan = _plan()

    cache.save_plan(
        pdf_sha,
        plan_fingerprint="plan-v1",
        extraction_fingerprint="extract-v1",
        repository_url="https://github.com/example/repo",
        repository_commit="commit-a",
        repository_inspection=inspection,
        plan=plan,
    )

    loaded = cache.load_plan(
        pdf_sha,
        plan_fingerprint="plan-v1",
        extraction_fingerprint="extract-v1",
        repository_url="https://github.com/example/repo",
        repository_commit="commit-a",
        repository_inspection=inspection,
    )
    assert loaded is not None
    assert loaded.experiment_name == "Example experiment"
    assert cache.load_plan(
        pdf_sha,
        plan_fingerprint="plan-v2",
        extraction_fingerprint="extract-v1",
        repository_url="https://github.com/example/repo",
        repository_commit="commit-a",
        repository_inspection=inspection,
    ) is None


def test_environment_cache_round_trip(tmp_path: Path) -> None:
    cache = PaperCache(root=tmp_path / "cache")
    fingerprint = "c" * 64
    environment = EnvironmentPlan(
        base_image="python:3.10-slim",
        workdir="/workspace",
        build_context="../../repositories/example--repo",
        smoke_commands=["python -V"],
    )

    cache.save_environment(
        fingerprint,
        plan=environment,
        dockerfile="FROM python:3.10-slim\n",
    )

    loaded = cache.load_environment(fingerprint)
    assert loaded is not None
    plan, dockerfile = loaded
    assert plan.base_image == "python:3.10-slim"
    assert dockerfile == "FROM python:3.10-slim\n"


def test_task_fingerprint_changes_with_model_and_prompt_schema() -> None:
    loader = PromptLoader()
    first = task_fingerprint(
        loader,
        "extract_paper",
        PaperReport,
        model="model-a",
        max_tokens=1024,
        provider="provider-a",
    )
    second = task_fingerprint(
        loader,
        "extract_paper",
        PaperReport,
        model="model-b",
        max_tokens=1024,
        provider="provider-a",
    )

    assert first != second
