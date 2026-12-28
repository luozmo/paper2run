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


class WorkbenchRenderer:
    """Produce both reader formats from the same bounded facts."""

    def __init__(self, local):
        self.local = local

    def render(
        self, report, output_dir, *, plan=None, notes=None, result=None, data=None, queue=None
    ):
        from docx import Document
        from .reader import plain
        from app.reporting import _literal

        output_dir.mkdir(parents=True, exist_ok=True)
        doc = Document()
        lines = []

        def section(title, body):
            doc.add_heading(title, level=2)
            lines.extend(["## " + title, ""])
            for text in body:
                if text:
                    doc.add_paragraph(text)
                    lines.extend([_literal(text), ""])

        title = plain(report.paper.title, 320) or "论文分析"
        doc.add_heading(title, level=1)
        lines.extend(["# " + _literal(title), ""])
        section(
            "概览",
            [
                "已完成基础读取，尚未调用模型提取实验参数。"
                if self.local
                else "已整理论文信息。",
                "代码来源 " + report.selected_repo_url
                if report.selected_repo_url
                and re.fullmatch(
                    r"https://github.com/[\w.-]+/[\w.-]+", report.selected_repo_url
                )
                else "",
                coverage(report.repo_inspection),
                "暂无可对照的参数条目"
                if not report.experiment_comparison
                or not report.experiment_comparison.items
                else "",
            ],
        )
        if plan:
            item = (notes or {}).get(plan.selected_experiment_id or "default", {})
            section(
                "已选实验",
                [
                    plain(plan.experiment_name),
                    plain(item.get("task")),
                    plain(item.get("difference")),
                    *[f"论文报告值 {plain(m.name)} {m.paper_value} {plain(m.unit)}" for m in plan.targets],
                    *[plain(label) for label in plan.expected_outputs],
                    plain(item.get("meaning")),
                    plain(item.get("location")),
                ],
            )
        if data and data.get("license") in {"CC BY 4.0", "CC0 1.0"}:
            section(
                "数据来源",
                [
                    plain(data.get("publisher") or "UCI Machine Learning Repository")
                    + " "
                    + plain(data.get("name")),
                    plain(data.get("license")),
                    plain(data.get("version")),
                    plain(", ".join(data.get("authors", []))),
                    "DOI " + str(data["doi"]) if data.get("doi") else "",
                ],
            )
        if result:
            trial = (data or {}).get("observation", {}).get("trial", {})
            if trial.get("measurements"):
                section(
                    "试跑记录",
                    [
                        plain(o["name"]) + " " + str(o["value"]) + " " + plain(o.get("unit"))
                        for o in trial["measurements"]
                    ],
                )
            section(
                "本次测量",
                [
                    plain(o.name) + " " + str(o.value) + " " + plain(o.unit)
                    for o in result.observations
                ]
                or ["没有取得可靠的测量值。"],
            )
            if result.verdict:
                section(
                    "结果对比",
                    [result.verdict.summary]
                    + [
                        f"{plain(c.target.name)} 论文目标 {c.target.paper_value}，本次测量 {c.observation.value}"
                        for c in result.verdict.comparisons
                        if c.observation
                    ],
                )
            elif (data or {}).get("usage") == "unproven":
                section("结果对比", ["数据使用条件仍待核实，暂不比较。"])
        if queue:
            from .queueing import items
            candidates = items(plan.model_dump(mode="json"))
            for key, item in candidates.items():
                row = queue["rows"].get(key, {})
                values = row.get("runs", [])
                stats = row.get("summary", {})
                if "measurements" in row:
                    body = []
                    for block in row.get("sections", []):
                        body.extend([plain(block["title"]),plain(block["body"])])
                    for point in row["measurements"]:
                        unit = plain(point["unit"])
                        body.append(plain(point["name"]))
                        if point.get("reference") is not None:
                            body.append(f"论文报告值 {point['reference']}{unit}")
                        if point["value"] is not None:
                            body.append(f"本次汇总 {point['value']:.6g}{unit}")
                        if point["spread"] is not None:
                            body.append(f"标准差 {point['spread']:.6g}")
                        body.append("各次记录 " + "，".join("未记录" if v is None else f"{v:.6g}{unit}" for v in point["values"]))
                    for i,run in enumerate(values,1):
                        if run.get("files"):
                            body.append(f"第 {i} 次产出 " + "、".join(plain(f["name"]) for f in run["files"]))
                    body.append(row.get("verdict") or row.get("reason") or "已保存进度")
                    section(plain(item["experiment_name"]),body)
                    continue
                metric = item.get("metric") or {}
                if not metric or any("value" not in v for v in values):
                    section(plain(item["experiment_name"]),[row.get("reason") or ("已保存进度" if row else "未运行")])
                    continue
                unit = metric.get("unit") or ""
                body = [f"论文报告 · {plain(metric['name'])} {metric['paper_value']}{unit}"]
                if stats.get("value") is not None:
                    rule = row["policy"]
                    label = {"mean":"平均值", "median":"中位数", "min":"最小值", "max":"最大值"}.get(rule["aggregate"],"实测值")
                    count = rule["count"] if rule["internal"] else len(values)
                    body.append(f"{count} 次运行的{label} {stats['value']:.6g}{values[0].get('unit') or ''}")
                    if any(v.get("seed") is not None for v in values) and not rule.get("seeds"):
                        body.append("本次使用 Paper2Run 选取的随机种子。")
                if stats.get("spread") is not None:
                    body.append(f"标准差 {stats['spread']:.6g}")
                if values:
                    body.append("实测记录 · " + "，".join(f"{v['value']:.6g}{v.get('unit') or ''}" for v in values))
                body.append(row.get("verdict") or row.get("reason") or ("尚未完成" if row else "未运行"))
                section(plain(item["experiment_name"]), body)
        md = output_dir / "report.md"
        word = output_dir / "report.docx"
        md.write_text("\n".join(lines), encoding="utf-8")
        doc.save(word)
        return [md, word]


def publish(job, report, plan=None, notes=None, result=None):
    import tempfile
    from .jobs import save_json
    from .data_inputs import checksum

    folder = job.workspace / "report"
    folder.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        paths = WorkbenchRenderer(job.state.get("source") == "pdf" and not plan).render(
            report,
            Path(tmp),
            plan=plan,
            notes=notes,
            result=result,
            data=(job.state.get("execution") or {}).get("data_check"),
            queue=job.state.get("queue"),
        )
        for file in paths:
            file.replace(folder / file.name)
        save_json(
            folder / "reader.json", {p.name: checksum(folder / p.name) for p in paths}
        )
    return [folder / p.name for p in paths]
