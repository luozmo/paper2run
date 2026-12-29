"""Render the reviewed manuscript and its evidence without contacting a provider."""
import csv
import io
import json
import re
import zipfile

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

from . import findings, manuscript
from .jobs import Conflict


def _text(value):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value))


def _cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + _text(value)
    return "" if value is None else _text(value)


def _value(point):
    if not point or point.get("value") is None:
        return "—"
    unit = {"s": "秒", "x": "倍"}.get(point.get("unit"), point.get("unit") or "")
    value = point["value"]
    shown = f"{value:.4f}".rstrip("0").rstrip(".") if abs(value) >= .0001 else f"{value:.4g}"
    return shown + unit


def _table(doc, headers, rows, widths, numeric=True):
    table = doc.add_table(rows=0, cols=len(headers))
    table.autofit = False
    table.style = "Light Shading Accent 1"
    for column, width in zip(table.columns, widths):
        column.width = Inches(width)
    for n, values in enumerate([headers, *rows]):
        row = table.add_row()
        props = row._tr.get_or_add_trPr()
        props.append(OxmlElement("w:cantSplit"))
        if not n:
            props.append(OxmlElement("w:tblHeader"))
        for col, (cell, value, width) in enumerate(zip(row.cells, values, widths)):
            cell.width = Inches(width)
            p = cell.paragraphs[0]
            p.paragraph_format.keep_with_next = n == 0
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.space_after = Pt(4)
            if col and numeric:
                p.alignment = 2
            p.add_run(_text(value)).font.size = Pt(10)


def _document():
    doc = Document()
    page = doc.sections[0]
    page.left_margin = page.right_margin = Inches(1)
    page.top_margin = page.bottom_margin = Inches(.9)
    for name, size in (("Normal", 11), ("Title", 19), ("Heading 1", 15), ("Caption", 10)):
        style = doc.styles[name]
        style.font.name = "Calibri"
        style.font.size = Pt(size)
        fonts = style._element.rPr.rFonts
        fonts.set(qn("w:eastAsia"), "Microsoft YaHei")
        fonts.attrib.pop(qn("w:eastAsiaTheme"), None)
        style.font.color.rgb = RGBColor.from_string("163F38" if name != "Normal" else "192A30")
        style.paragraph_format.widow_control = True
    doc.styles["Normal"].paragraph_format.line_spacing = 1.14
    doc.styles["Normal"].paragraph_format.space_after = Pt(6)
    footer = page.footer.paragraphs[0]
    footer.alignment = 2
    footer.add_run("Paper2Run    ").font.size = Pt(9)
    number = OxmlElement("w:fldSimple")
    number.set(qn("w:instr"), "PAGE")
    footer._p.append(number)
    return doc


def _report(state, groups, draft, attachments):
    doc = _document()
    values, pictures = manuscript.catalog(groups)
    heading = _text(draft["title"])
    if len(heading) > 24 and "：" in heading:
        heading = heading.replace("：", "\n", 1)
    doc.add_heading(heading, 0)
    doc.add_paragraph(_text(state["title"])).paragraph_format.keep_with_next = True
    doc.add_paragraph(_text(draft["abstract"]))
    figure = 0
    for section in draft["sections"]:
        doc.add_heading(_text(section["heading"]), 1)
        for paragraph in section["paragraphs"]:
            doc.add_paragraph(_text(paragraph))
        if section["table"]:
            rows = []
            for label, actual, ref in section["table"]:
                key, index, _ = actual.split(".")
                run = groups[key]["runs"][int(index[1:])-1]
                condition = groups[key]["conditions"].get(run["condition"])
                if condition and condition not in label:
                    label = f"{condition} · {label}"
                rows.append((label, _value(values[actual]), _value(values.get(ref))))
            _table(doc, ["测量项目", "本次实测", "论文报告值"], rows, [3.8, 1.35, 1.35])
        for key, caption in section["figures"]:
            locator = pictures.get(key)
            if locator is None or locator not in attachments:
                raise Conflict("报告引用的图片已缺失或发生变化，请核对实验数据。")
            content = attachments[locator]
            try:
                shape = doc.add_picture(io.BytesIO(content), width=Inches(5.9))
            except Exception:
                raise Conflict("实验图片无法嵌入 Word，请核对实验数据包。") from None
            if shape.height > Inches(3.5):
                shape.width = int(shape.width * Inches(3.5) / shape.height)
                shape.height = Inches(3.5)
            p = doc.paragraphs[-1]
            p.alignment = 1
            p.paragraph_format.keep_with_next = True
            figure += 1
            doc.add_paragraph(f"图 {figure}　{_text(caption)}", "Caption").alignment = 1
    doc.add_heading("综合结论", 1)
    doc.add_paragraph(_text(draft["conclusion"]))
    doc.add_heading("运行证据索引", 1)
    checkout = state.get("checkout") or {}
    if checkout.get("project"):
        doc.add_paragraph(f'{checkout["project"]}　{checkout.get("revision", "")[:12]}')
    rows = []
    for key, group in groups.items():
        files = [f for run in group["runs"] for f in run["files"]]
        available = sum(not f.get("missing") for f in files)
        name = group["experiment"]
        if group["group"] == "历史":
            name += "（历史）"
        rows.append((key, name, len(group["runs"]), f"{available}/{len(files)}" if files else "—"))
    _table(doc, ["组别", "实验", "记录数", "附件收录"], rows, [.65, 3.85, .9, 1.1], False)
    for key, group in groups.items():
        for note in dict.fromkeys(r["deviation"] for r in group["runs"] if r.get("deviation")):
            doc.add_paragraph(f"{key} 近似实验　{_text(note)}")
    missing = [f"{key}/{f['name']}" for key, group in groups.items()
               for run in group["runs"] for f in run["files"] if f.get("missing")]
    if missing:
        doc.add_paragraph("未收录的附件包括 " + "、".join(missing))
    stream = io.BytesIO()
    doc.save(stream)
    return stream.getvalue()


def _bundle(state, groups, draft, attachments):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(["组别", "实验", "数据集", "配置", "配置内重复序号", "记录序号", "随机种子", "运行方案", "指标", "实测值", "单位", "证据编号", "与论文条件的差异"])
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for key, group in groups.items():
            for i, run in enumerate(group["runs"]):
                for n, point in enumerate(run["points"], 1):
                    writer.writerow([_cell(x) for x in [
                        key, group["experiment"], group["dataset"], group["conditions"].get(run["condition"]),
                        run["repetition"] or i+1, i + 1, run["seed"],
                        run["method"], point["name"], point["value"], point["unit"],
                        f"{key}.R{i+1}.M{n}", run.get("deviation") or "",
                    ]])
                for j, file in enumerate(run["files"]):
                    if (key, i, j) in attachments:
                        name = re.sub(r"[^\w.-]", "_", file["name"])
                        file["path"] = f"outputs/{key}/{i+1}/{j+1}-{name}"
                        z.writestr(file["path"], attachments[key, i, j])
        z.writestr("measurements.csv", stream.getvalue().encode("utf-8-sig"))
        z.writestr("experiments.json", json.dumps(dict(
            title=state.get("title"), revision=(state.get("checkout") or {}).get("revision"),
            experiments=groups, manuscript=draft,
        ), ensure_ascii=False, indent=2))
        z.writestr("说明.txt", "组别对应报告末尾的运行证据索引。measurements.csv 保存逐次实测值。"
                   "experiments.json 保存论文参考、方法、证据、附件校验值和报告原稿。"
                   "R 表示运行序号，M 表示测量序号，P 表示论文指标，F 表示附件，均从 1 开始。"
                   "outputs 收录校验通过的实验产出，missing 标记缺失或校验失败。原始数据集不重复打包。")
    return out.getvalue()


def export(job, mode):
    state = job.snapshot()
    draft = manuscript.current(state)
    if mode == "report" and not draft:
        raise Conflict("复现报告尚未生成，可先下载实验数据。")
    groups = manuscript.evidence(job, state)
    if not groups:
        raise KeyError()
    attachments = {}
    for key, (_, row) in zip(groups, manuscript.records(state)):
        for i, run in enumerate(groups[key]["runs"]):
            for j, file in enumerate(run["files"]):
                if file.get("missing") or mode == "report" and not file.get("image"):
                    continue
                attachments[key, i, j] = findings.attachment(job, row["batch"], i, j)[0]
    if mode == "report":
        return (_report(state, groups, draft, attachments),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "reproduction.docx")
    return _bundle(state, groups, draft, attachments), "application/zip", "reproduction-data.zip"
