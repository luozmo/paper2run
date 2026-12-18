from __future__ import annotations

from pathlib import Path

import pytest

from app.approval import HumanReviewCancelled
from app.models import (
    ExperimentComparison,
    ExperimentComparisonItem,
    PaperMetadata,
    PaperReport,
    RepoCandidate,
    RepoInspectionResult,
    RepoOfficialStatus,
)
from app.pipeline import Paper2RunPipeline


class FakeDiscovery:
    def discover(self, *, paper: PaperMetadata, paper_text: str):
        assert paper.title == "Example Paper"
        assert paper_text == "Full paper text"
        return [
            RepoCandidate(
                url="https://github.com/example/repo",
                owner="example",
                name="repo",
                official_status=RepoOfficialStatus.LIKELY_OFFICIAL,
                confidence=0.9,
            )
        ]

    def acquire(self, *, repo_url: str) -> Path:
        assert repo_url == "https://github.com/example/repo"
        return Path("example-repo")


class FakeInspector:
    def __init__(
        self,
        *,
        expected_repo_url: str = "https://github.com/example/repo",
        expected_repository_path: Path = Path("example-repo"),
    ) -> None:
        self.expected_repo_url = expected_repo_url
        self.expected_repository_path = expected_repository_path

    def inspect(
        self,
        *,
        repo_url: str,
        repository_path: Path,
    ) -> RepoInspectionResult:
        assert repo_url == self.expected_repo_url
        assert repository_path == self.expected_repository_path
        return RepoInspectionResult(
            repo_url=repo_url,
            run_commands=["python train.py"],
        )

    def compare(
        self,
        *,
        paper: PaperReport,
        repository: RepoInspectionResult,
    ) -> ExperimentComparison:
        assert paper.paper.title == "Example Paper"
        assert repository.repo_url == self.expected_repo_url
        return ExperimentComparison(
            items=[
                ExperimentComparisonItem(
                    name="batch_size",
                    paper_value="256",
                    repo_value="256",
                    status="match",
                )
            ]
        )


class FakeRenderer:
    def __init__(self) -> None:
        self.report: PaperReport | None = None

    def render(
        self,
        *,
        report: PaperReport,
        output_dir: Path,
    ) -> list[Path]:
        self.report = report
        return [output_dir / "report.md"]


def test_pipeline_connects_all_service_boundaries(tmp_path: Path) -> None:
    renderer = FakeRenderer()
    messages: list[tuple[str, str]] = []
    pipeline = Paper2RunPipeline(
        discovery=FakeDiscovery(),
        inspector=FakeInspector(),
        renderer=renderer,
        progress=lambda stage, message: messages.append((stage, message)),
    )
    paper = PaperReport(
        paper=PaperMetadata(
            title="Example Paper",
            authors=["Alice"],
        )
    )

    report, outputs = pipeline.run(
        paper=paper,
        paper_text="Full paper text",
        output_dir=tmp_path,
    )

    assert report.selected_repo_url == "https://github.com/example/repo"
    assert report.code_availability == "found"
    assert report.repo_inspection is not None
    assert report.experiment_comparison is not None
    assert report.experiment_comparison.items[0].status == "match"
    assert renderer.report == report
    assert outputs == [tmp_path / "report.md"]
    assert ("仓库发现", "正在检索并排序 GitHub 候选仓库...") in messages
    assert ("仓库获取", "正在获取仓库（已有本地缓存时直接复用）...") in messages
    assert ("仓库检查", "正在解析依赖、入口与运行命令...") in messages
    assert ("实验比较", "正在比较论文与仓库的实验条件...") in messages
    assert any(
        stage == "实验比较" and "一致 1" in message and "未解析" in message
        for stage, message in messages
    )
    assert ("报告", "分析报告已生成") in messages


def test_pipeline_run_with_context_returns_repository_path(
    tmp_path: Path,
) -> None:
    pipeline = Paper2RunPipeline(
        discovery=FakeDiscovery(),
        inspector=FakeInspector(),
        renderer=FakeRenderer(),
    )
    paper = PaperReport(
        paper=PaperMetadata(title="Example Paper"),
    )

    context = pipeline.run_with_context(
        paper=paper,
        paper_text="Full paper text",
        output_dir=tmp_path,
    )

    assert context.repository_path == Path("example-repo")
    assert context.report.selected_repo_url == (
        "https://github.com/example/repo"
    )
    assert context.report_paths == [tmp_path / "report.md"]


class AlternativeDiscovery(FakeDiscovery):
    def discover(self, *, paper: PaperMetadata, paper_text: str):
        return [
            RepoCandidate(
                url="https://github.com/example/repo",
                owner="example",
                name="repo",
                confidence=0.9,
            ),
            RepoCandidate(
                url="https://github.com/example/alt",
                owner="example",
                name="alt",
                confidence=0.8,
            ),
        ]

    def acquire(self, *, repo_url: str) -> Path:
        assert repo_url == "https://github.com/example/alt"
        return Path("alt-repo")


def test_pipeline_uses_human_selected_repository(tmp_path: Path) -> None:
    selected: list[tuple[list[RepoCandidate], str]] = []

    def choose(
        candidates: list[RepoCandidate],
        default_url: str,
    ) -> str:
        selected.append((candidates, default_url))
        return candidates[1].url

    pipeline = Paper2RunPipeline(
        discovery=AlternativeDiscovery(),
        inspector=FakeInspector(
            expected_repo_url="https://github.com/example/alt",
            expected_repository_path=Path("alt-repo"),
        ),
        renderer=FakeRenderer(),
        repo_selector=choose,
    )

    context = pipeline.run_with_context(
        paper=PaperReport(paper=PaperMetadata(title="Example Paper")),
        paper_text="Full paper text",
        output_dir=tmp_path,
    )

    assert selected
    assert selected[0][1] == "https://github.com/example/repo"
    assert context.report.selected_repo_url == "https://github.com/example/alt"
    assert context.repository_path == Path("alt-repo")


def test_pipeline_stops_when_repository_selection_is_cancelled(
    tmp_path: Path,
) -> None:
    pipeline = Paper2RunPipeline(
        discovery=FakeDiscovery(),
        inspector=FakeInspector(),
        renderer=FakeRenderer(),
        repo_selector=lambda candidates, default_url: None,
    )

    with pytest.raises(HumanReviewCancelled, match="仓库选择"):
        pipeline.run_with_context(
            paper=PaperReport(paper=PaperMetadata(title="Example Paper")),
            paper_text="Full paper text",
            output_dir=tmp_path,
        )



def test_pipeline_reuses_cached_repository_inspection(tmp_path: Path) -> None:
    cached = RepoInspectionResult(
        repo_url="https://github.com/example/repo",
        run_commands=["python cached.py"],
    )

    class NoInspectInspector(FakeInspector):
        def inspect(self, *, repo_url: str, repository_path: Path):
            raise AssertionError("inspector should not be called on cache hit")

    pipeline = Paper2RunPipeline(
        discovery=FakeDiscovery(),
        inspector=NoInspectInspector(),
        renderer=FakeRenderer(),
        inspection_loader=lambda repo_url, repository_path: cached,
    )

    report, _ = pipeline.run(
        paper=PaperReport(paper=PaperMetadata(title="Example Paper")),
        paper_text="Full paper text",
        output_dir=tmp_path,
    )

    assert report.repo_inspection is cached
    assert report.repo_inspection.run_commands == ["python cached.py"]
