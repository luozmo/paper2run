"""Local paper reading and optional network analysis through the project services."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from types import SimpleNamespace

import httpx
import pymupdf

from app.models import PaperMetadata, PaperReport, RepoCandidate
from app.pdf_loader import load_pdf

# isort: split
# Initialize the shared workflow before pipeline imports its protocols.
from app.reproduction import ReproductionPlan, ReproductionResult, RunResult

# isort: split
from app.pipeline import Paper2RunPipeline
from app.repo_discovery import (
    GitHubApiError,
    GitHubRepoDiscovery,
    RepositoryAcquisitionError,
    RepositoryDiscoveryError,
)
from app.repo_inspection import RepositoryInspector
from scripts import run_paper

from . import experiments, reading
from .evaluation.cases import CASES, ROOT, SAMPLES
from .evaluation.materials import sha256
from .jobs import Job, save_json
from .sources import archive_source, fetch, materialize


class PaperLinks:
    """Let discovery rank paper URLs using its existing offline fallback."""

    def get_repository(self, owner, name):
        raise GitHubApiError("本地模式")

    def search_repositories(self, query, *, limit):
        return []


def _join_title(lines, body):
    """Join only line-end word breaks, preserving genuine hyphens."""
    words = {x.casefold() for x in re.findall(r"[a-zA-Z]{4,}", body)}

    def join(match):
        whole = match[1] + match[2]
        return whole if whole.casefold() in words else match[1] + "-" + match[2]

    return re.sub(r"([a-zA-Z]+)-\n([a-zA-Z]+)", join, "\n".join(lines)).replace(
        "\n", " "
    )


def printed_title(page):
    # Keep large horizontal text near the top, including wrapped titles and small caps.
    lines = []
    for block in page.get_text("dict", flags=0)["blocks"]:
        for line in block.get("lines", []):
            if line["dir"][0] < 0.95 or line["bbox"][1] > page.rect.height * 0.48:
                continue
            text = "".join(s["text"] for s in line["spans"]).strip()
            if len(text) > 3:
                lines.append(
                    (max(s["size"] for s in line["spans"]), line["bbox"][1], text)
                )
    if not lines:
        return ""
    size, top, _ = max(lines, key=lambda item: item[0])
    return (
        _join_title(
            [s for fs, y, s in lines if fs >= size * 0.93 and abs(top - y) < size * 4],
            page.get_text("text"),
        )
        if size >= 12
        else ""
    )


def cover_png(first: pymupdf.Page) -> bytes:
    ratio = min(1, 500 / max(first.rect.width, first.rect.height, 1))
    return first.get_pixmap(
        matrix=pymupdf.Matrix(ratio, ratio), alpha=False
    ).tobytes("png")


def read_paper(path: Path):
    with pymupdf.open(path) as pdf:
        if pdf.needs_pass:
            raise ValueError("PDF 已加密，请先在本地解锁。")
        if not pdf.is_pdf or not 0 < len(pdf) <= 250:
            raise ValueError("请选择 1 至 250 页的 PDF。")
        first = pdf[0]
        heading = printed_title(first)
        path.with_name("cover.png").write_bytes(cover_png(first))
        # Hidden hyperlink targets are common in papers with "Code" links.
        links = [
            (p.number + 1, entry.get("uri", ""))
            for p in pdf
            for entry in p.get_links()
            if "github.com/" in entry.get("uri", "").lower()
        ]
    doc = load_pdf(path)
    text = "\n\n".join(p.text for p in doc.pages)
    title = doc.metadata.get("title", "").strip()
    if not title or title.casefold() in {"untitled", "anonymous", "paper"}:
        title = heading or next(
            (
                s.strip()
                for s in doc.pages[0].text.splitlines()
                if len(s.strip()) >= 10
                and not s.lower().startswith(
                    ("arxiv:", "preprint", "http", "published as")
                )
            ),
            "",
        )
    paper = PaperMetadata(title=title[:320] or "未识别标题")
    if not text.strip():
        raise ValueError(
            "没有可提取的文字，可能是扫描件。请先做 OCR 或选择有文字层的版本。"
        )
    return (
        paper,
        text + "\n" + "\n".join(dict.fromkeys(link for _, link in links)),
        doc,
        reading.link_index(doc, links),
    )


def offline_candidates(paper, text):
    return GitHubRepoDiscovery(client=PaperLinks()).discover(
        paper=paper, paper_text=text
    )


def render(job, report):
    reading.publish(job, report)
    save_json(job.workspace / "result.json", report.model_dump(mode="json"))


class ReviewedDiscovery:
    """Feed exactly the candidate set the person reviewed into the pipeline."""

    def __init__(self, service, candidates, job=None):
        self.service = service
        self.candidates = candidates
        self.job = job

    def discover(self, *, paper, paper_text):
        return self.candidates

    def acquire(self, *, repo_url):
        try:
            return self.service.acquire(repo_url=repo_url)
        except RepositoryAcquisitionError:
            if self.job is None:
                raise
            self.job.log("仓库获取", "Git 获取未完成，尝试同一公开仓库的固定版本归档。")
            return archive_source(
                self.job.directory / "repositories", repo_url, progress=self.job.log
            )


def example(job, case, root):
    path = case.pdf(root)
    job.log("论文", "准备示例论文", sample=case.id, checkpoint="example")
    if not path.is_file() or sha256(path) != case.pdf_hash:
        job.log("论文", "正在从 arXiv 下载公开论文")
        try:
            fetch(case.paper_url, path, limit=32 * 1024 * 1024, expected=case.pdf_hash)
        except httpx.HTTPError as exc:
            raise ValueError(
                "示例下载中断。请恢复网络后重试，也可以上传自己的 PDF。"
            ) from exc
    if sha256(path) != case.pdf_hash:
        raise ValueError("示例论文版本不符，请核对本地资料。")
    analyze(job, path.read_bytes(), evaluation=root)


def authorize(job, agent):
    from .provision import model

    runner = getattr(agent, "_runner", None)
    revision = getattr(runner, "revision", None)
    if not revision:
        return (
            job.ask("论文", "向已配置的模型服务发送论文内容，可能收费。", ["send"])[
                "action"
            ]
            == "send"
        )
    if job.state.get("consent") == revision:
        return True
    connection = model.probe().get("connection", {})
    label = connection.get("label") or getattr(runner, "label", "已配置的模型服务")
    message = f"将使用 {label} 分析论文、核对数据和处理运行问题。可能发送论文内容、代码、配置、目录片段与错误摘要，并向公开目录查询数据集名称。服务商可能按用量收费。可随时停止，已发请求仍可能计费。"
    action = "plan" if job.state.get("checkpoint") == "analysis" else "send"
    if (
        job.ask("使用 AI 服务", message, [action, "finish"], kind="consent")["action"]
        != action
    ):
        return False
    job.update(consent=revision, service_label=label)
    return True


def analyze(job: Job, content: bytes, *, dsh=False, evaluation=ROOT, restore=None):
    path = job.directory / "paper.pdf"
    path.write_bytes(content)
    job.log("论文", "正在本地读取 PDF")
    try:
        paper, text, doc, links = read_paper(path)
    except (pymupdf.FileDataError, RuntimeError) as exc:
        raise ValueError("无法打开 PDF，请检查文件是否完整。") from exc
    save_json(job.workspace / "paper_text.json", doc.model_dump(mode="json"))
    job.log(
        "论文",
        f"已读取 {doc.page_count} 页",
        title=paper.title,
        pages=doc.page_count,
        excerpt=text[:900],
        has_cover=True,
        checkpoint="paper",
    )
    agent = None
    if restore:
        paper = paper.model_copy(update={"title": restore["title"]})
    if dsh and not restore:
        from .provision import model

        agent = run_paper.PaperAnalysisAgent(
            job_root=job.directory.parent, **model.agent_kwargs()
        )
        if not authorize(job, agent):
            return
        job.log("论文", "正在通过模型服务提取论文信息")
        analyzed = agent.analyze_pdf_with_context(path, job_id=job.directory.name)
        report = analyzed.report.model_copy(update={"selected_repo_url": None})
        paper = report.paper
    elif dsh and restore:
        from .provision import model

        agent = run_paper.PaperAnalysisAgent(
            job_root=job.directory.parent, **model.agent_kwargs()
        )
        report = PaperReport.model_validate_json(
            (job.workspace / "result.json").read_bytes()
        ).model_copy(update={"paper": paper})
    else:
        report = PaperReport(
            paper=paper,
            warnings=["本地读取仅提取标题、页面和仓库链接，未调用模型抽取参数。"],
        )
    discovery = GitHubRepoDiscovery(repository_root=job.directory / "repositories")
    options = offline_candidates(paper, text)
    automatic = list(options)
    if restore and "candidates" in restore:
        options = [RepoCandidate.model_validate(c) for c in restore["candidates"]]
        ranking = job.workspace / "discovery.json"
        if ranking.is_file():
            automatic = [
                RepoCandidate.model_validate(c)
                for c in json.loads(ranking.read_text(encoding="utf-8"))
            ]

    def save_ranking():
        save_json(
            job.workspace / "discovery.json",
            [c.model_dump(mode="json") for c in automatic],
        )

    save_ranking()
    search_done = False
    pinned = {
        c.repo_url.lower(): c
        for c in SAMPLES
        if not dsh
        and (c.archive(evaluation).is_file() or c.id == job.state.get("sample"))
    }
    while True:
        actions = (
            ["finish", "manual", "rename"]
            + (["choose"] if options else [])
            + ([] if search_done else ["search"])
        )
        presented = reading.present(options, links)
        response = job.ask(
            "仓库选择",
            "核对论文与代码仓库",
            actions,
            options=[item.url for item in options],
            title=paper.title,
            cached={
                o.url: pinned[o.url.lower()].commit
                for o in options
                if o.url.lower() in pinned
                and pinned[o.url.lower()].archive(evaluation).is_file()
            },
            candidates=[o.model_dump(mode="json") for o in options],
            candidate_links={o["url"]: o["link"] for o in presented},
            display_order=[o["url"] for o in presented],
        )
        action = response["action"]
        if action == "rename" and response["value"]:
            paper = paper.model_copy(update={"title": response["value"][:320]})
            report = report.model_copy(update={"paper": paper})
            search_done = False
            job.log("论文", "已更新论文标题", title=paper.title)
            continue
        if action == "search":
            if response["value"]:
                paper = paper.model_copy(update={"title": response["value"][:320]})
                report = report.model_copy(update={"paper": paper})
            job.log("仓库发现", "正在查询 GitHub", repo_warning="")
            try:
                options = discovery.discover(paper=paper, paper_text=text)
                automatic = list(options)
                save_ranking()
                search_done = True
            except RepositoryDiscoveryError:
                job.log(
                    "仓库发现",
                    "查询未完成",
                    repo_warning="GitHub 暂不可用。可重试、指定公开仓库或仅保留论文分析。",
                )
            continue
        if action == "manual":
            url = response["value"].strip().rstrip("/")
            if not re.fullmatch(
                r"https://github\.com/[a-zA-Z0-9-]+/[a-zA-Z0-9_][\w.-]*", url
            ):
                job.update(
                    repo_warning="请提供完整的 https://github.com/作者/项目 地址。"
                )
                continue
            options = [RepoCandidate(url=url, notes="手动指定，未核实来源")] + [
                i for i in options if i.url != url
            ]
            job.update(repo_warning="")
            continue
        if action == "finish":
            report = report.model_copy(
                update={"repo_candidates": reading.with_evidence(automatic, links)}
            )
            render(job, report)
            job.log("分析报告", "已生成论文分析报告，未下载仓库", analysis=True)
            return
        selected = response["value"]
        break
    job.log("仓库获取", f"已确认 {selected}", repository=selected)
    # The approved URL and the untouched discovery ranking serve different purposes.
    report = report.model_copy(update={"selected_repo_url": selected})
    automatic = reading.with_evidence(automatic, links)
    service = ReviewedDiscovery(discovery, automatic, job)
    from .evaluation.benchmark import PinnedSource

    if (case := pinned.get(selected.lower())) is not None:
        if not case.archive(evaluation).is_file():
            job.log("仓库获取", "正在获取作者的公开仓库")
            try:
                fetch(
                    f"https://codeload.github.com/{case.repository}/zip/{case.commit}",
                    case.archive(evaluation),
                )
            except httpx.HTTPError as exc:
                raise ValueError("未能下载仓库，请检查网络或更换候选。") from exc
        job.log("仓库获取", f"已固定仓库版本 {case.commit[:8]}", commit=case.commit)
        folder = materialize(job.directory / "repositories", case, evaluation)
        service = PinnedSource(automatic, selected, folder)
    elif not shutil.which("git") and not dsh:
        folder = archive_source(
            job.directory / "repositories", selected, progress=job.log
        )
        service = PinnedSource(automatic, selected, folder)
    pipeline = Paper2RunPipeline(
        discovery=service,
        inspector=reading.StudyInspector(),
        renderer=reading.WorkbenchRenderer(not dsh),
        progress=job.log,
    )
    context = pipeline.run_with_context(
        paper=report, paper_text=text, output_dir=job.workspace / "report"
    )
    report = context.report
    reading.publish(job, report)
    from . import repository

    _, checkout = repository.verify(
        job, selected=selected, expected=context.repository_path
    )
    save_json(job.workspace / "result.json", report.model_dump(mode="json"))
    info = report.repo_inspection
    job.log(
        "分析报告",
        "已完成仓库检查",
        analysis=True,
        checkpoint="analysis",
        folder=context.repository_path.name,
        checkout=checkout,
        reference=next(
            (
                {
                    "experiment": c.experiment,
                    "dataset": c.dataset,
                    "metric": c.metric,
                    "target": c.target,
                    "source": c.locator,
                }
                for c in CASES
                if c.id == job.state.get("sample")
                and c.repo_url.lower() == selected.lower()
            ),
            None,
        ),
        inspection={
            "dependencies": len(info.dependencies),
            "manifests": len(info.manifests),
            "entries": [e.path for e in info.entry_points][:20],
            "commands": info.run_commands[:20],
            "warnings": info.warnings[:10],
        },
    )
    if agent:
        from .team import plan_and_run

        plan_and_run(job, agent, context, text)


def resume(job, root, setup):
    """Recover only server-produced checkpoints, never commands from imported files."""
    from . import team
    from .provision import model

    state = job.snapshot()
    phase = state["checkpoint"]
    if phase == "example":
        return example(job, next(c for c in SAMPLES if c.id == state["sample"]), root)
    pdf = job.directory / "paper.pdf"
    if phase == "paper":
        return analyze(
            job,
            pdf.read_bytes(),
            evaluation=root,
            restore=state,
            dsh=state["source"] == "dsh" and (job.workspace / "result.json").exists(),
        )
    if phase not in {
        "analysis",
        "review",
        "environment",
        "build",
        "execution",
    } or state["source"] not in {"pdf", "dsh"}:
        raise ValueError("无法继续这份记录。")
    from . import recovery, repository

    try:
        repo, checkout = repository.verify(job)
    except repository.RepositoryProblem:
        job.update(blocker="repository")
        raise
    job.update(checkout=checkout, folder=repo.name, blocker=None)
    settings = setup.view(refresh=True)
    if not settings["model"]["ready"] and phase not in {"build", "execution"}:
        job.log("等待准备", "生成计划需要模型服务，已保存当前步骤。")
        return
    if phase == "execution" and not recovery.local_ready(job, setup):
        return
    agent = (
        run_paper.PaperAnalysisAgent(
            job_root=job.directory.parent, **model.agent_kwargs()
        )
        if settings["model"]["ready"]
        else None
    )
    local = PaperReport.model_validate_json(
        (job.workspace / "result.json").read_bytes()
    )
    file = job.workspace / "reviewed.json"
    if agent and phase != "execution" and getattr(agent._runner, "revision", None):
        if not authorize(job, agent):
            return
    if phase == "analysis" and not job.state.get("consent"):
        connection = settings["model"].get("connection")
        label = (
            "将论文正文和仓库分析发送给"
            + (connection["label"] if connection else "已配置的模型服务")
            + "。"
        )
        if file.is_file():
            label += "复用已提取的信息，" + (
                "发送 1 次请求生成计划。" if connection else "调用模型生成计划。"
            )
        elif connection:
            label += "发送 2 次请求，先提取实验信息，再生成计划。"
        label += "模型服务可能收费。"
        choice = job.ask("复现计划", label, ["plan", "finish"])
        if choice["action"] == "finish":
            return
    if phase == "analysis" and not file.is_file():
        job.log("复现计划", "正在提取论文实验信息")
        try:
            parsed = agent.analyze_pdf_with_context(pdf, job_id=job.directory.name)
        finally:
            save_json(job.workspace / "result.json", local.model_dump(mode="json"))
        reviewed = parsed.report.model_copy(
            update={
                "selected_repo_url": local.selected_repo_url,
                "repo_inspection": local.repo_inspection,
                "repo_candidates": local.repo_candidates,
            }
        )
        comparison = RepositoryInspector().compare(
            paper=reviewed, repository=local.repo_inspection
        )
        reviewed = reviewed.model_copy(update={"experiment_comparison": comparison})
        save_json(file, reviewed.model_dump(mode="json"))
    report = (
        PaperReport.model_validate_json(file.read_bytes()) if file.is_file() else local
    )
    context = SimpleNamespace(report=report, repository_path=repo)
    text = (
        "\n\n".join(page.text for page in load_pdf(pdf).pages)
        if phase in {"analysis", "review"}
        else ""
    )
    team.plan_and_run(job, agent, context, text, resuming=phase, setup=setup)


def compatible_result(raw):
    # Older checkouts know the common fields. Preserve newer fields in import.json.
    top = {"warnings", "device_probe"} - ReproductionResult.model_fields.keys()
    extra = {
        "command",
        "writable_copy",
        "subdir",
        "pipeline",
        "device",
        "patch_paths",
        "failed_step",
        "output_dir",
        "repairs",
        "rechecks",
    } - RunResult.model_fields.keys()
    doc = {k: v for k, v in raw.items() if k not in top}

    def core(run):
        return (
            {k: v for k, v in run.items() if k not in extra}
            if isinstance(run, dict)
            else run
        )

    if isinstance(doc.get("smoke_runs"), list):
        doc["smoke_runs"] = [core(r) for r in doc["smoke_runs"]]
    doc["experiment_run"] = core(doc.get("experiment_run"))
    return ReproductionResult.model_validate(doc)


def review_file(job: Job, data: bytes):
    """Imported records never trigger an external call or run their commands."""
    raw = json.loads(data)
    if not isinstance(raw, dict):
        raise TypeError("请选择单份 Paper2Run 计划或结果 JSON。")
    if "stages" in raw:
        result = compatible_result(raw)
        doc = result.model_dump(mode="json")
        (job.workspace / "import.json").write_bytes(data)
        if isinstance(raw.get("warnings"), list):
            doc["warnings"] = [s for s in raw["warnings"] if isinstance(s, str)]
        job.log(
            "结果",
            "已读取外部复现结果，未在本机重新运行",
            title=result.experiment_name,
            result=doc,
        )
    elif "paper_title" in raw:
        plan = ReproductionPlan.model_validate(raw)
        if len({c.candidate_id for c in plan.experiment_candidates}) != len(
            plan.experiment_candidates
        ):
            raise ValueError("计划含重复候选编号，请核对。")
        (job.workspace / "import.json").write_bytes(data)
        answer = job.ask(
            "复现计划",
            "选择要保留的实验",
            ["approve"],
            options=[c.candidate_id for c in plan.experiment_candidates] or ["default"],
            plan=plan.model_dump(mode="json"),
            experiment_notes=experiments.overview(plan),
            title=plan.paper_title,
        )
        if plan.experiment_candidates:
            plan = run_paper._select_reproduction_candidate(plan, answer["value"])
        folder = job.workspace / "planning"
        folder.mkdir(exist_ok=True)
        doc = plan.model_dump(mode="json")
        save_json(folder / "reproduction_plan.json", doc)
        reading.publish(
            job,
            PaperReport(paper=PaperMetadata(title=plan.paper_title)),
            plan,
            job.state["experiment_notes"],
        )
        job.log("复现计划", "已保存选定的计划，未启动实验", plan=doc)
    else:
        report = PaperReport.model_validate(raw)
        (job.workspace / "import.json").write_bytes(data)
        render(job, report)
        job.log(
            "分析报告",
            "已重新导出分析报告",
            title=report.paper.title,
            analysis=True,
            repository=report.selected_repo_url,
        )
