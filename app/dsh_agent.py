"""DSH-backed paper analysis agent."""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from deepseek_harness import DeepSeekHarness

from app.config import (
    DSH_BIN,
    DSH_HOME,
    DSH_MAX_TOKENS,
    DSH_MODEL,
    DSH_PROFILE,
    DSH_PROVIDER,
    JOBS_DIR,
    NODE_BIN,
)
from app.models import PaperReport, PdfDocument, RepoInspectionResult
from app.pdf_loader import load_pdf
from app.prompt_loader import PromptLoader
from app.reproduction.models import (
    EnvironmentPlan,
    ReproductionPlan,
)

Runner = Callable[[str, Path, str], str]
SAFE_JOB_ID = re.compile(r"^[A-Za-z0-9._-]+$")


@dataclass(frozen=True, slots=True)
class PaperAnalysisRun:
    """One completed paper extraction with reusable pipeline context."""

    report: PaperReport
    paper_text: str
    workspace: Path
    pdf_document: PdfDocument | None = None


class DshAgentError(RuntimeError):
    """Raised when DSH cannot complete or return a valid report."""


class PaperAnalysisAgent:
    """Run paper extraction through DeepSeek Harness."""

    def __init__(
        self,
        *,
        model: str = DSH_MODEL,
        provider: str = DSH_PROVIDER,
        profile: str = DSH_PROFILE,
        dsh_bin: Path = DSH_BIN,
        dsh_home: Path = DSH_HOME,
        max_tokens: int = DSH_MAX_TOKENS,
        job_root: Path = JOBS_DIR,
        prompt_loader: PromptLoader | None = None,
        runner: Runner | None = None,
        node_bin: Path = NODE_BIN,
    ) -> None:
        self.model = model
        self.provider = provider
        self.profile = profile
        self.dsh_bin = Path(dsh_bin).resolve()
        self.dsh_home = Path(dsh_home).resolve()
        self.max_tokens = max_tokens
        self.job_root = Path(job_root).resolve()
        self.node_bin = Path(node_bin).resolve()
        self.prompt_loader = prompt_loader or PromptLoader()
        self._runner = runner or self._run_dsh

    def analyze_pdf(
        self,
        pdf_path: str | Path,
        *,
        job_id: str | None = None,
        session_id: str | None = None,
    ) -> PaperReport:
        """Extract a PaperReport from one PDF."""
        return self.analyze_pdf_with_context(
            pdf_path,
            job_id=job_id,
            session_id=session_id,
        ).report

    def resolve_job_id(self, job_id: str | None = None) -> str:
        """Resolve and validate a job ID without creating a workspace."""
        job = job_id or f"paper-{uuid.uuid4().hex[:12]}"
        self._validate_job_id(job)
        return job

    def create_workspace(self, job_id: str | None = None) -> tuple[str, Path]:
        """Create and return a validated job ID and workspace."""
        job = self.resolve_job_id(job_id)
        workspace = self.job_root / job / "workspace"
        workspace.mkdir(parents=True, exist_ok=True)
        return job, workspace

    def analyze_pdf_with_context(
        self,
        pdf_path: str | Path,
        *,
        job_id: str | None = None,
        session_id: str | None = None,
    ) -> PaperAnalysisRun:
        """Analyze a PDF and return the report plus pipeline context."""
        job, workspace = self.create_workspace(job_id)

        pdf = load_pdf(pdf_path)
        paper_text = "\n\n".join(page.text for page in pdf.pages)
        paper_text_path = workspace / "paper_text.json"
        paper_text_path.write_text(
            pdf.model_dump_json(indent=2),
            encoding="utf-8",
        )

        prompt = self.prompt_loader.render_task(
            "extract_paper",
            paper_metadata=pdf.metadata,
            paper_pages=[
                page.model_dump(mode="json") for page in pdf.pages
            ],
            output_schema=PaperReport.model_json_schema(),
        )
        (workspace / "prompt.md").write_text(prompt, encoding="utf-8")

        response = self._runner(
            prompt,
            workspace,
            session_id or job,
        )
        payload = extract_json_object(response)
        report = PaperReport.model_validate(payload)

        (workspace / "result.json").write_text(
            report.model_dump_json(indent=2),
            encoding="utf-8",
        )
        return PaperAnalysisRun(
            report=report,
            paper_text=paper_text,
            workspace=workspace,
            pdf_document=pdf,
        )

    def _run_dsh(
        self,
        prompt: str,
        workspace: Path,
        session_id: str,
        *,
        env_overrides: dict[str, str] | None = None,
    ) -> str:
        """Execute one prompt through the configured DSH profile."""
        if not self.node_bin.is_file():
            raise DshAgentError(
                f"Configured Node runtime not found: {self.node_bin}. "
                "Run scripts/setup_runtime.ps1 or set "
                "PAPER2RUN_NODE_BIN."
            )
        env = dict(env_overrides or {})
        env["PATH"] = (
            str(self.node_bin.parent)
            + os.pathsep
            + env.get("PATH", os.environ.get("PATH", ""))
        )
        with DeepSeekHarness(
            provider=self.provider,
            model=self.model,
            max_tokens=self.max_tokens,
            cwd=str(workspace),
            dsh_home=str(self.dsh_home),
            dsh_bin=str(self.dsh_bin),
            profile=self.profile,
            env=env,
            initialize_timeout_seconds=90,
        ) as harness:
            result = harness.run(prompt, session_id=session_id)

        if result.finish_reason != "completed":
            raise DshAgentError(
                f"DSH did not complete: {result.finish_reason}"
            )

        if not result.final_response.strip():
            raise DshAgentError("DSH returned an empty response")

        return result.final_response

    def plan_reproduction(
        self,
        *,
        paper_report: PaperReport,
        paper_text: str,
        repository_path: Path,
        repository_inspection: RepoInspectionResult,
        output_dir: Path,
        session_id: str | None = None,
        human_feedback: str | None = None,
        previous_plan: ReproductionPlan | None = None,
    ) -> ReproductionPlan:
        """Ask the DSH agent to produce a machine-readable reproduction plan."""
        output_dir = Path(output_dir).resolve()
        output_dir.mkdir(parents=True, exist_ok=True)

        prompt = self.prompt_loader.render_task(
            "plan_reproduction",
            paper_report=paper_report.model_dump(mode="json"),
            paper_text=paper_text,
            repository_path=str(repository_path),
            repository_inspection=repository_inspection.model_dump(
                mode="json"
            ),
            human_feedback=human_feedback or "无",
            previous_plan=(
                previous_plan.model_dump(mode="json")
                if previous_plan is not None
                else None
            ),
            output_schema=ReproductionPlan.model_json_schema(),
        )
        (output_dir / "prompt.md").write_text(
            prompt,
            encoding="utf-8",
        )

        response = self._runner(
            prompt,
            output_dir,
            session_id or f"plan-{uuid.uuid4().hex[:12]}",
        )
        payload = extract_json_object(response)
        plan = ReproductionPlan.model_validate(payload)
        if plan.experiment_candidates:
            ordered = sorted(
                plan.experiment_candidates,
                key=lambda item: item.recommendation_score,
                reverse=True,
            )
            candidate_ids = {item.candidate_id for item in ordered}
            selected_id = (
                plan.selected_experiment_id
                if plan.selected_experiment_id in candidate_ids
                else ordered[0].candidate_id
            )
            selected = next(
                item for item in ordered if item.candidate_id == selected_id
            )
            selected_dataset_plan = selected.dataset_plan
            if (
                selected_dataset_plan is None
                and plan.dataset_plan is not None
                and selected.dataset == plan.dataset
            ):
                selected_dataset_plan = plan.dataset_plan
                ordered = [
                    item.model_copy(
                        update={"dataset_plan": selected_dataset_plan}
                    )
                    if item.candidate_id == selected_id
                    else item
                    for item in ordered
                ]
            update: dict[str, object] = {
                "experiment_candidates": ordered,
                "selected_experiment_id": selected_id,
                "experiment_name": selected.experiment_name,
                "dataset": selected.dataset,
                "dataset_plan": selected_dataset_plan,
                "selection_reason": selected.recommendation_reason,
                "metric": selected.metric,
            }
            if selected.risks:
                update["risks"] = list(
                    dict.fromkeys([*selected.risks, *plan.risks])
                )
            plan = plan.model_copy(update=update)

        (output_dir / "reproduction_plan.json").write_text(
            plan.model_dump_json(indent=2),
            encoding="utf-8",
        )
        return plan

    def plan_environment(
        self,
        *,
        reproduction_plan: ReproductionPlan,
        repository_path: Path,
        repository_inspection: RepoInspectionResult,
        output_dir: Path,
        session_id: str | None = None,
        device: str = "cpu",
    ) -> EnvironmentPlan:
        """Ask the DSH agent to write a Dockerfile and environment plan."""
        output_dir = Path(output_dir).resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        repository_root = Path(repository_path).resolve()
        try:
            expected_build_context = os.path.relpath(
                repository_root,
                output_dir,
            ).replace("\\", "/")
        except ValueError as exc:
            raise DshAgentError(
                "仓库目录与环境目录位于不同磁盘，"
                "无法生成相对 build_context"
            ) from exc

        prompt = self.prompt_loader.render_task(
            "plan_environment",
            reproduction_plan=reproduction_plan.model_dump(
                mode="json",
                exclude={"experiment_candidates"},
            ),
            repository_path=str(repository_root),
            repository_inspection=repository_inspection.model_dump(
                mode="json"
            ),
            environment_dir=str(output_dir),
            expected_build_context=expected_build_context,
            output_schema=EnvironmentPlan.model_json_schema(),
        )
        if device in {"cuda", "auto"}:
            prompt += (
                "\n本次需支持单卡 NVIDIA GPU。选择与仓库兼容的 CUDA 依赖，"
                "不要安装宿主机驱动或设置设备可见性。构建阶段无 GPU。"
                + ("保留 CPU 回退能力，预检不要强制 CUDA。" if device == "auto"
                   else "在运行时预检中验证框架可使用 CUDA。")
            )
        (output_dir / "prompt.md").write_text(
            prompt,
            encoding="utf-8",
        )

        response = self._runner(
            prompt,
            output_dir,
            session_id or f"env-plan-{uuid.uuid4().hex[:12]}",
        )
        payload = extract_json_object(response)
        environment_plan = EnvironmentPlan.model_validate(payload)
        environment_plan = environment_plan.model_copy(
            update={"build_context": expected_build_context}
        )

        dockerfile = output_dir / "Dockerfile"
        if not dockerfile.is_file():
            raise DshAgentError(
                "DSH did not create Dockerfile in the environment workspace"
            )

        (output_dir / "environment_plan.json").write_text(
            environment_plan.model_dump_json(indent=2),
            encoding="utf-8",
        )
        return environment_plan

    def run_agent_turn(
        self,
        prompt: str,
        workspace: Path,
        session_id: str | None = None,
    ) -> str:
        """Run one DSH turn for an orchestrator-managed tool loop."""
        return self._runner(
            prompt,
            Path(workspace),
            session_id or f"agent-{uuid.uuid4().hex[:12]}",
        )

    @staticmethod
    def _validate_job_id(job_id: str) -> None:
        if not SAFE_JOB_ID.fullmatch(job_id):
            raise ValueError(
                "job_id may only contain letters, digits, '.', '_' and '-'"
            )


def extract_json_object(text: str) -> dict[str, Any]:
    """Extract one JSON object from a model response."""
    start = text.find("{")
    if start < 0:
        raise DshAgentError("No JSON object found in DSH response")

    try:
        value, _ = json.JSONDecoder().raw_decode(text[start:])
    except json.JSONDecodeError as exc:
        raise DshAgentError(f"Invalid JSON returned by DSH: {exc}") from exc

    if not isinstance(value, dict):
        raise DshAgentError("DSH response JSON must be an object")

    return value
