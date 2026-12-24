"""Repeat observable stages without giving reference answers to discovery."""

from __future__ import annotations

import platform
from datetime import datetime, timezone
from pathlib import Path
from zipfile import BadZipFile

import pymupdf

from app.models import PaperReport
from app.studio import papers
from app.studio.jobs import save_json

from .cases import CASES, STAGES, Case
from .materials import sha256, snapshot


class PinnedSource:
    """Only the verified snapshot belonging to the user's selection is available."""

    def __init__(self, candidates, url: str, source: Path):
        self.candidates = candidates
        self.url = url
        self.source = source

    def discover(self, *, paper, paper_text):
        return self.candidates

    def acquire(self, *, repo_url):
        if repo_url != self.url:
            raise ValueError("候选与参考代码快照不一致。")
        return self.source


def outcome(status: str, reason: str, value=None):
    return {"status": status, "reason": reason, "value": value}


def discovery_score(case, candidates):
    urls = [item.url for item in candidates]
    matches = [
        idx
        for idx, url in enumerate(urls, 1)
        if url.casefold() == case.repo_url.casefold()
    ]
    rank = matches[0] if matches else None
    reason = (
        f"作者仓库排第 {rank} 位，共 {len(urls)} 个候选。"
        if rank
        else "候选中没有作者仓库。"
    )
    return rank, outcome("correct" if rank == 1 else "incorrect", reason, urls)


def inspect_source(case, directory, paper, text, candidates, root):
    with snapshot(case, root) as source:
        pipeline = papers.Paper2RunPipeline(
            discovery=PinnedSource(candidates, case.repo_url, source),
            inspector=papers.RepositoryInspector(),
            renderer=papers.PaperReportRenderer(),
            repo_selector=lambda options, default: case.repo_url,
        )
        context = pipeline.run_with_context(
            paper=PaperReport(
                paper=paper,
                warnings=["离线评测。只读取 PDF 标题及链接，未抽取论文超参数。"],
            ),
            paper_text=text,
            output_dir=directory / "report",
        )
        report = context.report
        info = report.repo_inspection
        save_json(directory / "result.json", report.model_dump(mode="json"))
        return {
            "dependencies": len(info.dependencies),
            "commands": len(info.run_commands),
            "entries": len(info.entry_points),
            "reports": [path.name for path in context.report_paths],
        }


def offline_round(case, directory, root):
    directory.mkdir(exist_ok=True, parents=True)
    paper, text, doc = papers.read_paper(case.pdf(root))
    candidates = papers.offline_candidates(paper, text)
    save_json(
        directory / "candidates.json", [c.model_dump(mode="json") for c in candidates]
    )
    rank, score = discovery_score(case, candidates)
    if not rank and not case.source_page:
        score["reason"] = (
            "原文未附作者仓库地址，离线未命中。参考仓库由作者项目说明核对。"
        )
    inspection = None
    info = ""
    if rank:
        try:
            inspection = inspect_source(case, directory, paper, text, candidates, root)
        except (BadZipFile, OSError, RuntimeError, ValueError) as exc:
            info = f"候选已记录，静态检查未完成。{type(exc).__name__}: {exc}"
    else:
        info = "未找到对应候选，未强行指定参考仓库。"
    return {
        "pages": doc.page_count,
        "extracted_title": paper.title,
        "rank": rank,
        "top_url": candidates[0].url if candidates else None,
        "inspection": inspection,
        "inspection_error": info,
        "stages": {
            "discovery": score,
            "dataset": outcome("uncovered", "离线读取未生成数据集计划。"),
            "experiment": outcome(
                "uncovered", "只做静态仓库检查，未运行训练或评估命令。"
            ),
            "metrics": outcome("uncovered", "无对应真实实验日志及指标提取输出。"),
            "evaluation": outcome("uncovered", "无对应实测值及团队判定输出。"),
        },
    }


def combine(rounds: list[dict]) -> dict:
    """Conservatively count a case as correct only when every trial was correct."""
    combined = {}
    for key in STAGES:
        scores = [item["stages"][key] for item in rounds]
        repeated = len(scores) > 1 and all(
            s["status"] in ("correct", "incorrect") for s in scores
        )
        statuses = {s["status"] for s in scores}
        if len(statuses) == 1:
            status = scores[0]["status"]
        elif "incorrect" in statuses:
            status = "incorrect"
        else:
            status = "uncertain"
        reason = " ".join(dict.fromkeys(score["reason"] for score in scores))
        stable = repeated and all(
            s["value"] == scores[0]["value"] and s["status"] == scores[0]["status"]
            for s in scores
        )
        combined[key] = {
            "status": status,
            "reason": reason,
            "stable": stable if repeated else None,
        }
    return combined


def aggregate(cases: list[dict]) -> list[dict]:
    counts = []
    for key, label in STAGES.items():
        rows = [case["stages"][key] for case in cases]
        counts.append(
            {
                "id": key,
                "label": label,
                "planned": len(rows),
                "judged": sum(r["status"] in ("correct", "incorrect") for r in rows),
                "correct": sum(r["status"] == "correct" for r in rows),
                "stable": sum(r["stable"] is True for r in rows),
                "repeated": sum(r["stable"] is not None for r in rows),
            }
        )
    return counts


def metadata(case: Case):
    return {
        "id": case.id,
        "title": case.title,
        "paper_url": case.paper_url,
        "repo_url": case.repo_url,
        "experiment": case.experiment,
        "dataset": case.dataset,
        "metric": case.metric,
        "target": case.target,
        "target_source": case.locator,
        "repo_page": case.source_page,
        "commit": case.commit,
        "pdf_hash": case.pdf_hash,
    }


def benchmark(root: Path, repeats: int = 3):
    root.mkdir(parents=True, exist_ok=True)
    batch = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    cases = []
    for case in CASES:
        print(case.id, flush=True)
        if not case.pdf(root).exists() or not case.archive(root).exists():
            raise FileNotFoundError(
                "缺少论文或代码快照。请先运行 python -m app.studio.evaluation --fetch"
            )
        if sha256(case.pdf(root)) != case.pdf_hash:
            raise ValueError(f"{case.id} 论文与指定版本不符。")
        rounds = []
        for attempt in range(1, repeats + 1):
            directory = root / "batches" / batch / case.id / str(attempt)
            result = offline_round(case, directory, root)
            result.update(
                attempt=attempt, evidence=directory.relative_to(root).as_posix()
            )
            save_json(directory / "check.json", result)
            rounds.append(result)
        row = metadata(case)
        row.update(
            rounds[0],
            rounds=rounds,
            archive_hash=sha256(case.archive(root)),
            stages=combine(rounds),
        )
        cases.append(row)
    summary = make_summary(cases, "offline", repeats)
    save_json(root / "batches" / batch / "summary.json", summary)
    save_json(root / "summary.json", summary)
    return summary


def make_summary(cases, mode, repeats):
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "mode": mode,
        "sources": {
            p.name: sha256(p)
            for p in [
                Path(papers.__file__),
                *sorted(Path(__file__).parent.glob("*.py")),
            ]
        },
        "python": platform.python_version(),
        "pymupdf": pymupdf.VersionBind,
        "repeats": repeats,
        "cases": cases,
        "stages": aggregate(cases),
    }
