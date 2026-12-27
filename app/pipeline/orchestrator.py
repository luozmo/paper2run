"""Compose independent Paper2Run services into one pipeline."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from app.interfaces import (
    RepoDiscoveryService,
    RepoInspectionService,
    ReportRenderer,
)
from app.approval import HumanReviewCancelled
from app.models import CodeAvailability, PaperReport, RepoCandidate, RepoInspectionResult
from app.progress import ProgressCallback


RepoSelector = Callable[[list[RepoCandidate], str], str | None]


@dataclass(frozen=True, slots=True)
class PipelineRunContext:
    """Completed analysis with the acquired repository path."""

    report: PaperReport
    repository_path: Path | None
    report_paths: list[Path]


class Paper2RunPipeline:
    """Orchestrate repository discovery, inspection and rendering."""

    def __init__(
        self,
        *,
        discovery: RepoDiscoveryService,
        inspector: RepoInspectionService,
        renderer: ReportRenderer,
        progress: ProgressCallback | None = None,
        repo_selector: RepoSelector | None = None,
        inspection_loader: (
            Callable[[str, Path], RepoInspectionResult | None] | None
        ) = None,
    ) -> None:
        self.discovery = discovery
        self.inspector = inspector
        self.renderer = renderer
        self._progress = progress
        self._repo_selector = repo_selector
        self._inspection_loader = inspection_loader

    def run(
        self,
        *,
        paper: PaperReport,
        paper_text: str,
        output_dir: Path,
    ) -> tuple[PaperReport, list[Path]]:
        """Run all post-extraction stages and render the final report."""
        context = self.run_with_context(
            paper=paper,
            paper_text=paper_text,
            output_dir=output_dir,
        )
        return context.report, context.report_paths

    def run_with_context(
        self,
        *,
        paper: PaperReport,
        paper_text: str,
        output_dir: Path,
    ) -> PipelineRunContext:
        """Run the pipeline and retain the acquired repository path."""
        self._emit("仓库发现", "正在检索并排序 GitHub 候选仓库...")
        candidates = self.discovery.discover(
            paper=paper.paper,
            paper_text=paper_text,
        )

        selected_repo_url = paper.selected_repo_url
        if selected_repo_url is None and candidates:
            selected_repo_url = candidates[0].url
            if self._repo_selector is not None:
                chosen_url = self._repo_selector(candidates, selected_repo_url)
                if chosen_url is None:
                    raise HumanReviewCancelled("用户未确认仓库选择")
                candidate_urls = {candidate.url for candidate in candidates}
                if chosen_url not in candidate_urls:
                    raise HumanReviewCancelled(
                        "选择的仓库不在候选列表中，流程已停止"
                    )
                selected_repo_url = chosen_url
                source = f"人工确认（候选 {len(candidates)} 个）"
            else:
                source = f"自动选择（候选 {len(candidates)} 个）"
        elif selected_repo_url is not None:
            source = f"使用指定仓库（候选 {len(candidates)} 个）"
        else:
            source = "未找到可用仓库"

        report = paper.model_copy(
            update={
                "repo_candidates": candidates,
                "selected_repo_url": selected_repo_url,
            }
        )

        if selected_repo_url is None:
            self._emit("仓库发现", "未找到可用仓库，跳过获取与检查")
            self._emit("报告", "正在生成仅基于论文的分析报告（Markdown/Word）...")
            outputs = self.renderer.render(
                report=report,
                output_dir=output_dir,
            )
            self._emit("报告", "分析报告已生成")
            return PipelineRunContext(
                report=report,
                repository_path=None,
                report_paths=outputs,
            )

        self._emit("仓库发现", f"{source}：{selected_repo_url}")
        self._emit("仓库获取", "正在获取仓库（已有本地缓存时直接复用）...")
        repository_path = self.discovery.acquire(
            repo_url=selected_repo_url,
        )
        self._emit("仓库获取", f"仓库已就绪：{repository_path}")

        inspection = (
            self._inspection_loader(selected_repo_url, repository_path)
            if self._inspection_loader is not None
            else None
        )
        if inspection is not None:
            self._emit("仓库检查", "复用已缓存仓库检查结果")
        else:
            self._emit("仓库检查", "正在解析依赖、入口与运行命令...")
            inspection = self.inspector.inspect(
                repo_url=selected_repo_url,
                repository_path=repository_path,
            )
            self._emit(
                "仓库检查",
                f"检查完成：{len(inspection.dependencies)} 个依赖，"
                f"{len(inspection.run_commands)} 条运行命令",
            )

        self._emit("实验比较", "正在比较论文与仓库的实验条件...")
        comparison = self.inspector.compare(
            paper=report,
            repository=inspection,
        )
        matched = sum(
            1 for item in comparison.items if item.status == "match"
        )
        mismatched = sum(
            1 for item in comparison.items if item.status == "mismatch"
        )
        unparsed = sum(
            1
            for item in comparison.items
            if item.status == "present_but_unparsed"
        )
        self._emit(
            "实验比较",
            f"比较完成：{len(comparison.items)} 项"
            f"（一致 {matched}，不一致 {mismatched}，"
            f"未解析 {unparsed}，缺失 {len(comparison.missing_items)}）",
        )

        report = report.model_copy(
            update={
                "code_availability": CodeAvailability.FOUND.value,
                "repo_inspection": inspection,
                "experiment_comparison": comparison,
            }
        )
        self._emit("报告", "正在生成分析报告（Markdown/Word）...")
        outputs = self.renderer.render(
            report=report,
            output_dir=output_dir,
        )
        self._emit("报告", "分析报告已生成")
        return PipelineRunContext(
            report=report,
            repository_path=repository_path,
            report_paths=outputs,
        )

    def _emit(self, stage: str, message: str) -> None:
        if self._progress is not None:
            self._progress(stage, message)