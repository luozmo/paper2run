"""Human-readable evidence from the team's paper, link and inspection models."""

from __future__ import annotations

import os
import re
from pathlib import Path

from app.models import Evidence, RepoManifest
from app.repo_discovery import urls
from app.repo_inspection import RepositoryInspector
from app.repo_inspection.manifests import SKIP_DIRECTORIES, classify_manifest


def _excerpt(clause: str) -> str:
    text = " ".join(clause.split()).strip(" ,:;，：；")
    # Prefer the actual code statement to a window through equations and citations.
    starts = list(
        re.finditer(
            r"\b(?:our|we|the|source|implementation|code|software|repository)\b|代码|实现",
            text,
            re.IGNORECASE,
        )
    )
    if starts and any(c in text[: starts[0].start()] for c in "=∑∏∂\\{}∫"):
        text = text[starts[0].start() :]
    return text[:170]


def link_index(doc, annotations=()):
    result = {}
    for page in doc.pages:
        classifier = getattr(urls, "paper_link_contexts", None)
        context = classifier(page.text) if classifier else {}
        for url, _ in urls.extract_github_repo_urls(page.text):
            match = context.get(url.casefold())
            purpose, quote = "reference", ""
            if match:
                purpose, quote = match.role, match.quote
            else:
                position = page.text.casefold().find(url.casefold())
                if position >= 0:
                    before = page.text[max(position - 150, 0) : position]
                    clause = re.split(r"[.?!;。；]|\n\s*\n", before)[-1]
                    if not re.search(
                        r"\b(?:unofficial|not|without|baseline|unavailable)\b|非官方|并非",
                        clause,
                        re.IGNORECASE,
                    ) and re.search(
                        r"\b(?:our (?:source )?(?:code|implementation)|we (?:release|provide).{0,35}code)\b|我们的代码|本文代码",
                        clause,
                        re.IGNORECASE,
                    ):
                        purpose, quote = "code", clause
                    elif re.search(
                        r"\b(?:library|framework|baseline|depend(?:s|ency))\b|框架|依赖|基线",
                        clause,
                        re.IGNORECASE,
                    ):
                        purpose, quote = "support", clause
            entry = {
                "page": page.page_number,
                "purpose": purpose,
                "quote": _excerpt(quote),
                "origin": "正文链接",
            }
            previous = result.get(url.casefold())
            if (
                not previous
                or (purpose == "code" and previous["purpose"] != "code")
                or previous["purpose"] == "reference"
            ):
                result[url.casefold()] = entry
    for number, link in annotations:
        if url := urls.canonical_github_repo_url(link):
            result.setdefault(
                url.casefold(),
                {
                    "page": number,
                    "purpose": "reference",
                    "quote": "",
                    "origin": "页面超链接",
                },
            )
    return result


def describe(item, index):
    manual = item.notes == "手动指定，未核实来源"
    info = index.get(item.url.casefold(), {})
    notes = item.notes or ""
    page = info.get("page")
    proof = info.get("quote", "")
    if not proof:
        proof = next(
            (
                _excerpt(e.quote)
                for e in item.evidence
                if e.quote and e.kind == "web" and "README" in e.locator
            ),
            "",
        )
    if manual:
        role, rank = "手动指定", 0
    elif item.official_status == "third_party":
        role, rank = "第三方实现", 3
    elif re.search(r"资料清单|论文清单|论文列表|资料集合|资源列表", notes) or re.search(
        r"/(?:awesome-|must-read-)", item.url, re.IGNORECASE
    ):
        role, rank = "资料清单", 6
    elif info.get("purpose") == "support" or "通用框架" in notes:
        role, rank = "依赖、框架或参考代码", 5
    elif info.get("purpose") == "code" and re.search(
        r"\b(?:our|we)\b|本文|我们", proof, re.IGNORECASE
    ):
        role, rank = "论文作者提供的代码", 1
    elif info.get("purpose") == "code" or item.official_status in (
        "official",
        "likely_official",
    ):
        role, rank = "可能的论文实现", 2
    elif page:
        role, rank = "论文引用，尚未确认用途", 4
    else:
        role, rank = "搜索候选，来源待核对", 4
    return {
        "role": role,
        "rank": rank,
        "page": page,
        "quote": proof,
        "origin": info.get("origin") or ("用户指定" if manual else "GitHub 检索"),
    }


def present(options, index):
    items = []
    for item in options:
        meta = describe(item, index)
        items.append({**item.model_dump(mode="json"), "link": meta})
    return sorted(items, key=lambda item: item["link"]["rank"])


def with_evidence(options, index):
    enriched = []
    for candidate in options:
        info = index.get(candidate.url.casefold())
        if not info:
            enriched.append(candidate)
            continue
        evidence = Evidence(
            kind="paper",
            locator=f"论文第 {info['page']} 页 · {info['origin']}",
            quote=info["quote"] or None,
            url=candidate.url,
            page=info["page"],
        )
        enriched.append(
            candidate.model_copy(
                update={
                    "evidence": [
                        evidence,
                        *(e for e in candidate.evidence if e.kind != "paper"),
                    ]
                }
            )
        )
    return enriched


class StudyInspector(RepositoryInspector):
    """Index additional manifests without treating all examples as one installation."""

    def inspect(self, *, repo_url, repository_path):
        result = super().inspect(repo_url=repo_url, repository_path=repository_path)
        root = repository_path.resolve()
        known = {m.path for m in result.manifests}
        more = []
        excluded = SKIP_DIRECTORIES - {"example", "examples"}
        for visited, (folder, dirs, files) in enumerate(os.walk(root)):
            if visited >= 2000 or len(more) >= 60:
                break
            here = Path(folder)
            dirs[:] = (
                []
                if len(here.relative_to(root).parts) >= 7
                else sorted(
                    d
                    for d in dirs
                    if not d.startswith(".")
                    and d.lower() not in excluded
                    and (here / d).resolve() == here / d
                )
            )
            for name in sorted(files):
                kind = classify_manifest(name)
                if not kind:
                    continue
                candidate = here / name
                relative = candidate.relative_to(root).as_posix()
                if (
                    relative in known
                    or candidate.resolve() != candidate
                    or not candidate.is_file()
                ):
                    continue
                more.append(
                    RepoManifest(
                        path=relative,
                        kind=kind,
                        evidence=Evidence(
                            kind="repo_file",
                            locator=relative,
                            quote="子项目清单，尚未核对是否适用于所选实验。",
                        ),
                    )
                )
                if len(more) >= 60:
                    break
        if not more:
            return result
        return result.model_copy(
            update={
                "manifests": [*result.manifests, *more],
                "warnings": [
                    *result.warnings,
                    f"另发现 {len(more)} 份子项目依赖清单，未将这些依赖合并到当前实验。",
                ],
            }
        )


def coverage(inspection):
    if inspection is None:
        return "仓库依赖尚未检查。"
    count = len(inspection.dependencies)
    files = len(inspection.manifests)
    statement = (
        f"仓库声明 {count} 项依赖。" if count else "常规检查未提取到具体依赖项。"
    )
    if files:
        statement += f"已定位 {files} 份环境清单。"
    return statement + "当前实验实际需要的依赖尚待核实。"


def _replace(line, report, local):
    inspection = report.repo_inspection
    if line.startswith("本报告文档整理已有分析数据"):
        return (
            "已完成基础读取，尚未调用模型提取实验参数。"
            if local
            else "本地分析报告，尚未运行实验。"
        )
    if line.startswith("上游仓库可用状态"):
        return "已获取并检查仓库。" if inspection else "尚未获取仓库。"
    if line.startswith("已提供候选仓库"):
        return (
            f"共发现 {len(report.repo_candidates)} 个候选仓库。"
            + coverage(inspection)
            + (
                f"论文提取了 {len(report.dependencies)} 项依赖。"
                if report.dependencies
                else ""
            )
        )
    if line.startswith("仓库检查结果"):
        return (
            "下一步可生成复现计划，确认实验和数据条件。"
            if inspection
            else "下一步可选择代码仓库。"
        )
    if line.startswith("参数对照结果"):
        count = (
            len(report.experiment_comparison.items)
            if report.experiment_comparison
            else 0
        )
        return (
            f"共有 {count} 条参数对照。"
            if count
            else (
                "暂无可对照的参数条目。"
                if inspection
                else "未选仓库，暂不适用代码参数对照。"
            )
        )
    if line.startswith("仓库可用状态"):
        return "仓库来源由下方证据说明。"
    if line.startswith("选中仓库"):
        return (
            "代码来源（公开仓库） " + report.selected_repo_url
            if report.selected_repo_url
            else "尚未选择代码仓库。"
        )
    if line.startswith("未提供仓库检查依赖"):
        return "常规检查未提取到具体依赖项。"
    if line.startswith("未提供汇总依赖"):
        return "本次未提取论文中的依赖。" if local else "未提取到论文依赖。"
    if line.startswith("未提供论文实验条件"):
        return "本次未提取实验条件。" if local else "暂无已提取的论文实验条件。"
    if line in ("汇总依赖", "仓库检查依赖"):
        return "论文提取的依赖" if line == "汇总依赖" else "仓库声明的依赖"
    if line.startswith("检查仓库：") and inspection:
        return "检查范围 " + inspection.repo_url
    if line.endswith("：未提供") and local:
        return line.removesuffix("未提供") + "本次未提取"
    return None


class WorkbenchRenderer:
    """Use team exports, adapting only generated display labels in the new files."""

    def __init__(self, local):
        self.local = local

    def render(self, report, output_dir):
        from docx import Document

        from app.reporting import PaperReportRenderer, _literal

        # Keep ranking evidence intact in result.json, omit internal scores in reader copies.
        clean = report.model_copy(
            update={
                "repo_candidates": [
                    c.model_copy(
                        update={
                            "notes": re.sub(r"^排序分\s+[^｜]*｜", "", c.notes or "")
                            or None
                        }
                    )
                    for c in report.repo_candidates
                ]
            }
        )
        result = PaperReportRenderer().render(report=clean, output_dir=output_dir)
        md = output_dir / "report.md"
        new_lines = []
        for line in md.read_text(encoding="utf-8").splitlines():
            label = _replace(line, report, self.local)
            new_lines.append(_literal(label) if label else line)
        md.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        file = output_dir / "report.docx"
        document = Document(file)
        for paragraph in document.paragraphs:
            label = _replace(paragraph.text, report, self.local)
            if label:
                paragraph.text = label
        document.save(file)
        return result
