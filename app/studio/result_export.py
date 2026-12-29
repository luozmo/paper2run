"""Snapshot downloads for the paper workspace. Never export prompts or credentials."""

import csv
import io
import json
import re
import zipfile

from docx import Document
from docx.shared import Pt, RGBColor, Inches
from docx.oxml.ns import qn

from . import findings, queueing
from .reader import plain


def _text(value):
    return re.sub(
        r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value if value is not None else "")
    )


def _cell(value):
    v = _text(value)
    if isinstance(value, str) and v.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + v
    return v


def _table(doc, headers, rows):
    t = doc.add_table(rows=0, cols=len(headers))
    t.style = "Light Shading Accent 1"
    for values in [headers, *rows]:
        cells = t.add_row().cells
        for cell, value in zip(cells, values):
            cell.text = _text(value)
    return t


def export(job, mode):
    state = job.snapshot()
    queue = queueing.view(state, job)
    if not queue:
        raise KeyError()
    candidates = queueing.items(state["plan"])
    title = plain(state.get("title") or state["plan"].get("paper_title"), 300)
    doc = Document()
    for style in ("Normal", "Title", "Heading 1", "Heading 2"):
        font = doc.styles[style].font
        font.name = "Calibri"
        doc.styles[style]._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
        if style == "Normal":
            font.size = Pt(10)
        else:
            font.color.rgb = RGBColor.from_string("095C4C")
    doc.add_heading("论文复现报告", 0)
    doc.add_paragraph(title)
    doc.add_paragraph("记录更新于 " + _text(state.get("updated")))
    completed = sum(row["status"] == "done" for row in queue["rows"])
    count = sum(len(row["runs"]) for row in queue["rows"])
    doc.add_paragraph(
        f"共 {len(queue['rows'])} 项实验，已完成 {completed} 项，当前各组共保存 {count} 次运行。"
    )
    checkout = state.get("checkout") or {}
    if checkout.get("project"):
        doc.add_paragraph(
            "代码仓库  "
            + _text(checkout["project"])
            + "    版本  "
            + _text(checkout.get("revision", ""))[:12]
        )
    doc.add_paragraph(
        "单次结果与多次平均值分开记录。运行完成表示取得了实验产出，数值差异按相同单位计算。"
    )
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(
        [
            "分组",
            "实验",
            "数据集",
            "运行序号",
            "随机种子",
            "运行方案",
            "指标",
            "实测值",
            "单位",
            "论文值",
            "备注",
        ]
    )
    labels = {
        "done": "已完成",
        "paused": "已暂停",
        "pending": "排队中",
        "running": "运行中",
        "failed": "未完成",
        "new": "未运行",
        "saved": "已保留进度",
    }
    entries = []
    files = []
    for number, row in enumerate(queue["rows"] + queue["history"], 1):
        item = candidates.get(row["id"], {})
        name = plain(item.get("experiment_name") or row["id"], 180)
        group = "历史" if number > len(queue["rows"]) else "当前"
        status = labels.get(row["status"], "已记录")
        if (
            status == "未完成"
            and not row["runs"]
            and "可复用配置" in row.get("reason", "")
        ):
            status = "待运行"
        rule = row["policy"]
        times = len(row["runs"])
        measures = row.get("measurements", findings.legacy_measurements(row, item))
        note = (
            findings.comparisons({**row, "measurements": measures}, item)
            if times
            else ""
        )
        if group == "历史" and number == len(queue["rows"]) + 1:
            doc.add_heading("历史运行", 1)
        doc.add_heading(str(number) + "  " + name, 1)
        dataset = plain(item.get("dataset") or "未指定")
        doc.add_paragraph(f"{status}    数据集  {dataset}    已记录 {times} 次运行")
        desc = state.get("experiment_notes", {}).get(row["id"], {})
        for text in (
            desc.get("task"),
            item.get("configuration"),
            desc.get("location"),
            *(item.get("expected_outputs") or []),
        ):
            if text and plain(text, 250):
                doc.add_paragraph(plain(text, 250))
        if rule["known"] and rule["count"] > 1:
            doc.add_paragraph(
                f"参考方案为 {rule['count']} 次运行。"
                + ("本组仅先运行一次。" if row.get("quick") else "")
            )
        if note:
            doc.add_paragraph(note)
        if row.get("reason") and status not in {"待运行", "已完成"}:
            doc.add_paragraph(plain(row["reason"], 240))
        for block in row.get("sections", []):
            doc.add_heading("AI 解读 · " + _text(block["title"]), 2)
            doc.add_paragraph(_text(block["body"]))
        if measures:
            name_of_stat = {
                "mean": "均值",
                "median": "中位数",
                "max": "最大值",
                "min": "最小值",
            }.get(rule.get("aggregate"), "实测")
            if times == 1:
                name_of_stat = "实测"

            def fmt(v):
                return "未记录" if v is None else f"{v:.6g}"

            _table(
                doc,
                ["测量项目", "单位", "论文值", name_of_stat, "标准差"],
                [
                    (
                        m["name"],
                        m["unit"] or "—",
                        fmt(m.get("reference")),
                        fmt(m.get("value")),
                        fmt(m.get("spread")),
                    )
                    for m in measures
                ],
            )
        targets = ([item["metric"]] if item.get("metric") else []) + item.get(
            "metrics", []
        )
        for target in targets:
            if not any(
                m["name"] == target["name"] and m["unit"] == (target.get("unit") or "")
                for m in measures
            ):
                doc.add_paragraph(
                    f"论文参考  {_text(target['name'])}  {target['paper_value']}{_text(target.get('unit'))}，未记录对应实测值。"
                )
        records = []
        for index, run in enumerate(row["runs"]):
            seed = run.get("seed")
            for m in measures or [None]:
                value = m["values"][index] if m else None
                label = m["name"] if m else "文件产出"
                unit = m["unit"] if m else ""
                writer.writerow(
                    [
                        _cell(x)
                        for x in [
                            group + "-" + str(number),
                            name,
                            dataset,
                            index + 1,
                            seed,
                            run.get("method", ""),
                            label,
                            value,
                            unit,
                            m.get("reference") if m else None,
                            "单次" if row.get("quick") else status,
                        ]
                    ]
                )
                records.append(
                    (
                        index + 1,
                        seed if seed is not None else "—",
                        run.get("method", "—"),
                        label,
                        _text(value) + unit if value is not None else "—",
                    )
                )
            for i, f in enumerate(run.get("files", [])):
                path = f"outputs/{number}/{index + 1}/{i + 1}-" + re.sub(
                    r"[^\w.-]", "_", f["name"]
                )
                try:
                    content, mime, _ = findings.attachment(job, row["batch"], index, i)
                    if mode == "data":
                        files.append((path, content))
                    doc.add_paragraph(f"第 {index + 1} 次运行 · {_text(f['name'])}")
                    if mime.startswith("image/") and mode == "report":
                        try:
                            doc.add_picture(io.BytesIO(content), width=Inches(5.4))
                        except Exception:
                            doc.add_paragraph("图像请在数据包中查看。")
                except (KeyError, OSError, ValueError):
                    doc.add_paragraph("文件缺失或内容已变化，未收录。")
        if records:
            doc.add_heading("逐次运行记录", 2)
            _table(doc, ["序号", "种子", "运行方案", "测量项目", "结果"], records)
        entries.append(
            dict(
                group=group,
                experiment=name,
                dataset=dataset,
                status=status,
                requested=rule["count"] if rule["known"] else None,
                quick=row.get("quick", False),
                runs=times,
                methods=[r.get("method") for r in row["runs"]],
                metrics=measures,
                references=[
                    {k: m.get(k) for k in ("name", "paper_value", "unit")}
                    for m in targets
                ],
                notes=note,
                interpretation=row.get("sections", []),
            )
        )
    out = io.BytesIO()
    if mode == "report":
        doc.save(out)
        return (
            out.getvalue(),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "reproduction.docx",
        )
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("measurements.csv", stream.getvalue().encode("utf-8-sig"))
        z.writestr(
            "experiments.json",
            json.dumps(
                dict(title=title, experiments=entries), ensure_ascii=False, indent=2
            ),
        )
        z.writestr(
            "说明.txt",
            "measurements.csv 逐次测量及随机种子，每次运行的不同指标分别占一行。\nexperiments.json 实验方案、参考值、汇总和解读。\noutputs 按实验和运行序号收录已保存的输出文件。原始训练数据不重复打包。",
        )
        for path, content in files:
            z.writestr(path, content)
    return out.getvalue(), "application/zip", "reproduction-data.zip"
